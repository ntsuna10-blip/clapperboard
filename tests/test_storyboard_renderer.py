import io
import json
import subprocess
import tempfile
import time
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce, storyboard_renderer, work
from test_work_delivery import local_blender


SCENE = """
import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 1
scene.cycles.use_denoising = False
scene.render.threads_mode = "FIXED"
scene.render.threads = 2
scene.render.resolution_x = 320
scene.render.resolution_y = 180
for name, x, color in [("First", -3, (1, 0, 0, 1)), ("Second", 3, (0, 0, 1, 1))]:
    bpy.ops.mesh.primitive_cube_add(size=4, location=(x, 0, 0))
    cube = bpy.context.object
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Emission Color"].default_value = color
    shader.inputs["Emission Strength"].default_value = 1
    cube.data.materials.append(material)
    bpy.ops.object.camera_add(location=(x, 0, 7), rotation=(0, 0, 0))
    camera = bpy.context.object
    camera.name = name
    marker = scene.timeline_markers.new(name + " Cut", frame=13 if x > 0 else 1)
    marker.camera = camera
scene.camera = bpy.data.objects["First"]
"""


class StoryboardRendererTests(unittest.TestCase):
    def test_cross_shot_cache_keys_follow_persistent_pixel_changes(self):
        shot = {"id": "shot_2", "start_frame": 13, "end_frame": 24}
        def pin(*changes):
            return storyboard_renderer.cross_shot_state_sha256(shot, {"hero": {"changes": changes}})

        self.assertIsNone(pin())
        self.assertIsNone(pin({"frame": 25, "visible": False}))
        self.assertIsNone(pin({"frame": 5, "event": {"action": "sell"}}))
        hidden = pin({"frame": 5, "visible": False})
        self.assertIsNotNone(hidden)
        self.assertEqual(hidden, pin({"frame": 13, "visible": False, "approval": {"key": "new"}}))
        self.assertNotEqual(hidden, pin({"frame": 14, "visible": False}))
        self.assertNotEqual(hidden, pin({"frame": 5, "visible": False}, {"frame": 24, "visible": True}))
        self.assertNotEqual(hidden, pin({"frame": 5, "visible": False}, {"frame": 15, "location": [1, 2, 3]}))
        scoped = shot | {"object_continuity": {"hero": {}}}
        self.assertIsNone(storyboard_renderer.cross_shot_state_sha256(scoped, {
            "hero": {"changes": [{"frame": 5, "visible": False}]},
        }))
        self.assertIsNotNone(storyboard_renderer.cross_shot_state_sha256(shot, {"hero": {
            "base": {"motion": {"kind": "sway", "amplitude": 1}},
            "changes": [{"frame": 25, "rotation_deg": [0, 1, 0]}],
        }}))

    def test_legacy_affected_configuration_is_rejected_before_cache_read(self):
        shot = {"id": "shot_2", "start_frame": 13, "end_frame": 24}
        contract = {"hero": {"changes": [{"frame": 5, "visible": False}]}}
        blender = {"path": "blender"}
        with patch.object(storyboard_renderer, "version", return_value=blender):
            identity = {"blender": blender, "object_continuity": contract, "shots": [shot]}
            with self.assertRaisesRegex(ValueError, "shot_2: cross-shot render state"):
                storyboard_renderer.verify_inputs(identity)
            shot["cross_shot_state_sha256"] = storyboard_renderer.cross_shot_state_sha256(shot, contract)
            storyboard_renderer.verify_inputs(identity)

    def command(self, *args, error=None):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = produce.main(args)
        if error:
            self.assertEqual(code, 1)
            self.assertIn(error, err.getvalue())
            return
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def render(self, target, *options):
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=ResourceWarning, message=r"subprocess .* is still running")
            self.command("render", *target, *options)
        deadline = time.monotonic() + 120
        while True:
            status = self.command("status", *target)
            if status["state"] == "REVIEW_REQUIRED":
                return Path(status["log"]).read_text(encoding="utf-8", errors="replace").rsplit("RENDER START", 1)[1]
            if status["state"] != "RUNNING" or time.monotonic() > deadline:
                if status["state"] == "RUNNING":
                    self.command("cancel", *target)
                self.fail(Path(status["log"]).read_text(encoding="utf-8", errors="replace")[-6000:])
            time.sleep(0.2)

    def test_frame_ranges_validate_locked_length_and_camera_selection(self):
        shot = {"id": "opening", "camera": "Camera", "start_frame": 10, "end_frame": 21}
        self.assertEqual(storyboard_renderer.shot_ranges({"shots": [shot]}, 12), [shot])
        for invalid, count in (([shot], 11), ([shot, shot], 24), ([shot | {"marker": "Cut"}], 12),
                               ([shot | {"start_frame": True}], 21)):
            with self.subTest(shots=invalid, count=count), self.assertRaises(ValueError):
                storyboard_renderer.shot_ranges({"shots": invalid}, count)

    def test_blender_delivers_and_rerenders_only_revised_shot(self):
        blender = local_blender()
        if not all(Path(tool).is_file() for tool in (blender, produce.FFMPEG, produce.FFPROBE)):
            self.skipTest("Local Blender, FFmpeg and ffprobe are required")

        with tempfile.TemporaryDirectory(prefix="clapperboard-storyboard-") as temp, patch.object(work, "ROOT", Path(temp)):
            root = Path(temp)
            (root / "config").mkdir()
            produce.write_json(root / "config" / "tools.json", {"blender": str(blender)})
            name = "two-shots"
            created = self.command("new", name, "--premise", "A red room meets a blue room",
                                   "--duration", "1", "--size", "320x180", "--fps", "24")
            manifest_path = Path(created["manifest"])
            storyboard_path = Path(created["storyboard"])
            spec = json.loads(manifest_path.read_bytes())
            spec["production"] = {"renderer": "blender-storyboard", "scene": "scene.blend"}
            spec["render_quality"] = {"device": "CPU", "samples": 1, "denoise": False}
            produce.write_json(manifest_path, spec)
            board = json.loads(storyboard_path.read_bytes())
            board["shots"] = [
                {"id": "red", "description": "Red room", "camera": "First", "start_frame": 1, "end_frame": 12},
                {"id": "blue", "description": "Blue room", "marker": "Second Cut", "start_frame": 13, "end_frame": 24},
            ]
            produce.write_json(storyboard_path, board)
            blend = manifest_path.with_name("scene.blend")
            script = root / "make_scene.py"
            script.write_text(SCENE + f"\nbpy.ops.wm.save_as_mainfile(filepath={str(blend)!r})\n", encoding="utf-8")
            subprocess.run([str(blender), "--background", "--factory-startup", "--python-exit-code", "1",
                            "--python", str(script)], capture_output=True, check=True, timeout=45)

            first = [name, "--take", "take-001"]
            pilot = self.command("pilot", *first)
            self.assertEqual(pilot["stills"], 2)
            run = Path(pilot["run"])
            pilot_log = (run / "pilot-console.log").read_text(encoding="utf-8")
            self.assertEqual([line for line in pilot_log.splitlines() if line.startswith("STAGE rendered")],
                             ["STAGE rendered red 6", "STAGE rendered blue 18"])
            log = self.render(first)
            self.assertEqual(log.count("STAGE rendered"), 22)
            self.assertEqual(log.count("STAGE reused"), 2)
            output = run / "renderer-work"
            frames = [produce.sha256(output / "frames" / f"{n:04}.png") for n in range(24)]
            self.assertNotEqual(frames[5], frames[17])
            config_hash = produce.sha256(run / "render_config.json")
            config = json.loads((run / "render_config.json").read_bytes())
            identity = config["plugins"]["renderer"]
            self.assertEqual(identity["scene"]["sha256"], produce.sha256(blend))
            self.assertEqual(identity["storyboard"]["sha256"], produce.sha256(storyboard_path))
            self.assertTrue(identity["blender"]["version"].startswith("Blender "))
            prepared = self.command("review", *first, "--prepare")
            self.assertEqual(prepared["plugins"], config["plugins"])
            decision = run / "review" / "visual_review.json"
            produce.write_json(decision, {"reviewer": "Temporary test reviewer", "status_by_level": {"film": "PASS"}})
            self.command("approve", *first)
            self.assertEqual(json.loads(decision.read_bytes())["render_config_sha256"], config_hash)
            delivered = self.command("deliver", *first)
            receipt = Path(delivered["receipt"])
            receipt_hash = produce.sha256(receipt)
            record = json.loads(receipt.read_bytes())
            self.assertEqual(record["plugins"], config["plugins"])
            self.assertTrue(record["technical_qc"]["pass"])
            self.assertEqual(record["inputs"]["frames"]["count"], 24)

            board["shots"][1].update(start_frame=25, end_frame=36)
            produce.write_json(storyboard_path, board)
            self.command("review", *first, "--prepare", error="storyboard changed")
            self.command("render", *first, error="already delivered")
            second = [name, "--take", "take-002"]
            revised = self.command("pilot", *second, "--assets-from", "take-001")
            revised_run = Path(revised["run"])
            pilot_log = (revised_run / "pilot-console.log").read_text(encoding="utf-8")
            self.assertIn("STAGE reused red 6", pilot_log)
            self.assertNotIn("STAGE rendered red", pilot_log)
            self.assertIn("STAGE rendered blue 30", pilot_log)
            started = time.monotonic()
            log = self.render(second, "--from-take", "take-001", "--frames", "12-23")
            selective_seconds = time.monotonic() - started
            self.assertEqual([line for line in log.splitlines() if line.startswith("STAGE rendered")],
                             [f"STAGE rendered blue {frame}" for frame in range(25, 37) if frame != 30])
            self.assertEqual(log.count("STAGE reused red"), 12)
            revised_output = revised_run / "renderer-work"
            self.assertEqual([produce.sha256(revised_output / "frames" / f"{n:04}.png") for n in range(12)], frames[:12])
            same_pixels = [produce.sha256(path) for path in sorted((revised_output / "frames").glob("*.png"))]
            started = time.monotonic()
            log = self.render(second)
            repeat_seconds = time.monotonic() - started
            replay_launch = json.loads((revised_run / "render.launch.json").read_bytes())
            self.assertIn("--cache-only", replay_launch["cmd"])
            self.assertEqual(same_pixels, [produce.sha256(path) for path in
                             sorted((revised_output / "frames").glob("*.png"))])
            self.assertEqual(record["cost"]["qualified_seconds"], 1)
            print(f"W1 real 1s clip: selective 13/24 hits in {selective_seconds:.3f}s, "
                  f"repeat 24/24 hits in {repeat_seconds:.3f}s with exact frame hashes and no render")
            self.assertEqual(log.count("STAGE reused"), 24)
            self.assertNotIn("STAGE rendered", log)
            revised_config = json.loads((revised_run / "render_config.json").read_bytes())
            key = revised_config["plugins"]["renderer"]["shots"][1]["cache_key"]
            (revised_output / "cache" / key / "25.png").write_bytes(b"incomplete frame")
            (revised_output / "frames" / "0012.png").unlink()
            log = self.render(second)
            self.assertEqual(log.count("STAGE reused"), 23)
            self.assertEqual([line for line in log.splitlines() if line.startswith("STAGE rendered")],
                             ["STAGE rendered blue 25"])
            self.assertEqual(produce.sha256(receipt), receipt_hash)
            self.assertEqual(produce.sha256(run / "render_config.json"), config_hash)
            self.assertEqual([produce.sha256(output / "frames" / f"{n:04}.png") for n in range(24)], frames)

    def test_shared_scene_and_version_changes_invalidate_both_shots(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(storyboard_renderer, "version") as version:
            directory = Path(temp)
            scene = directory / "scene.blend"
            scene.write_bytes(b"original")
            board = {"shots": [
                {"id": str(n), "camera": "Camera", "start_frame": n, "end_frame": n}
                for n in (1, 2)
            ]}
            produce.write_json(directory / "storyboard.json", board)
            spec = {"production": {"scene": scene.name},
                    "locked": {"frames": 2, "width": 320, "height": 180, "fps": 24, "cover": {}}}
            identity = {"module_sha256": "module"}

            def keys():
                config = storyboard_renderer.configuration(spec, directory, "blender.exe", identity)
                return {shot["cache_key"] for shot in config["plugins"]["renderer"]["shots"]}

            version.return_value = {"version": "Blender original"}
            original = keys()
            board["shots"][0]["description"] = "Editorial notes only"
            produce.write_json(directory / "storyboard.json", board)
            self.assertEqual(keys(), original)
            scene.write_bytes(b"revised")
            revised = keys()
            self.assertTrue(original.isdisjoint(revised))
            version.return_value = {"version": "Blender updated"}
            self.assertTrue(revised.isdisjoint(keys()))
