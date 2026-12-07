import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from clapperboard import headless, object_continuity, produce, retained_shots, work
from test_storyboard_renderer import SCENE
from test_work_delivery import local_blender


class RetainedShotTests(unittest.TestCase):
    def test_retained_cache_preserves_and_validates_object_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source, staged, published = (root / name for name in ("source", "staged", "published"))
            shot = {"id": "wide", "cache_key": "key", "object_continuity": {
                "prop": {"base": {"visible": True}, "asset_sha256": "a" * 64, "changes": []},
            }}
            image = source / "cache/key/4.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"fixture")
            checksum = produce.sha256(image)
            image.with_suffix(".png.sha256").write_text(checksum, encoding="utf-8")
            proof = object_continuity.frame_record(shot["object_continuity"], 4, checksum)
            produce.write_json(image.with_suffix(".png.objects.json"), proof)
            ref = {"still": str(source / "pilot/shot_0000.png"), "still_sha256": checksum}
            cached = retained_shots._cache(staged, shot, 4, ref)
            self.assertTrue(object_continuity.verify_frame(cached, shot["object_continuity"], 4, checksum))
            target = published / "cache/key/4.png"
            retained_shots._publish_cache(cached, target, shot, 4, checksum)
            self.assertTrue(object_continuity.verify_frame(target, shot["object_continuity"], 4, checksum))
            produce.write_json(cached.with_suffix(".png.objects.json"), proof | {"frame": 5})
            with self.assertRaisesRegex(ValueError, "object evidence differs"):
                retained_shots._publish_cache(cached, target, shot, 4, checksum)

    def test_retained_pilot_and_uncached_frames_use_original_scene(self):
        blender = local_blender()
        if not all(Path(p).is_file() for p in (blender, produce.FFMPEG, produce.FFPROBE)):
            self.skipTest("Local Blender and FFmpeg are required")
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            root = Path(temp)
            (root / "config").mkdir()
            produce.write_json(root / "config/tools.json", {"blender": str(blender)})
            work_id = "changed-set"
            created = work.new(work_id, "Two camera positions", "1", "96x64", 4)
            manifest = Path(created["manifest"])
            board = Path(created["storyboard"])
            shots = [{"id": "left", "camera": "First", "start_frame": 1, "end_frame": 2},
                     {"id": "right", "camera": "Second", "start_frame": 3, "end_frame": 4}]
            produce.write_json(board, {"shots": shots})
            spec = json.loads(manifest.read_bytes())
            spec["render_quality"] = {"device": "CPU", "samples": 1, "denoise": False}
            spec["production"] = {"renderer": "blender-storyboard", "scene": "first.blend"}
            produce.write_json(manifest, spec)
            script = root / "scenes.py"
            script.write_text(SCENE + f"""
bpy.ops.wm.save_as_mainfile(filepath={str(manifest.with_name("first.blend"))!r})
for color in ('First', 'Second'):
    node = bpy.data.materials[color].node_tree.nodes.get('Principled BSDF')
    node.inputs['Emission Color'].default_value = (0, 1, 0, 1)
bpy.ops.wm.save_as_mainfile(filepath={str(manifest.with_name("next.blend"))!r})
""", encoding="utf-8")
            subprocess.run([str(blender), "--background", "--factory-startup", "--disable-autoexec",
                            "--python-exit-code", "1", "--python", str(script)],
                           capture_output=True, check=True, timeout=60, **headless.options())
            first = Path(work.pilot(work_id, "first")["run"])
            original_image = first / "renderer-work/pilot/shot_0000.png"
            old_hash = produce.sha256(original_image)
            spec["production"]["scene"] = "next.blend"
            produce.write_json(manifest, spec)
            second = work.run_dir(work_id, "next")
            try:
                work.pilot(work_id, "next", retain_from="first", retain_shots=["left"])
            except produce.ProduceError as exc:
                self.fail(f"{exc}\n{(second / 'pilot-console.log').read_text(encoding='utf-8')[-4000:]}")
            second_plot = second / "renderer-work"
            self.assertEqual(produce.sha256(second_plot / "pilot/shot_0000.png"), old_hash)
            log = (second / "pilot-console.log").read_text(encoding="utf-8")
            self.assertIn("STAGE reused left 1", log)
            self.assertNotIn("STAGE rendered left", log)
            self.assertIn("STAGE rendered right 3", log)
            config = json.loads((second / "render_config.json").read_bytes())
            selection = config["plugins"]["renderer"]["retained"]
            self.assertEqual(selection["shots"]["left"]["still_sha256"], old_hash)
            with self.assertRaisesRegex(produce.ProduceError, "apply the frame patch to its source take"):
                work.external_plan(second, spec, "render", work.tools(work_id),
                                   work_path=manifest.parent.resolve(), frame_range=(2, 3))
            self.assertEqual(json.loads((second / "render_config.json").read_bytes()), config)
            # Exercise the real render worker, without a detached process or GPU.
            _, plan = work.external_plan(second, spec, "render", work.tools(work_id),
                                         work_path=manifest.parent.resolve())
            subprocess.run(plan.cmd, cwd=plan.cwd, env=headless.environment(plan.env),
                           capture_output=True, check=True, timeout=60, **headless.options())
            for index, channel in [(1, 0), (3, 1)]:
                with Image.open(second_plot / "frames" / f"{index:04}.png") as im:
                    pixel = im.convert("RGB").getpixel((48, 32))
                self.assertGreater(pixel[channel], max(pixel[c] for c in range(3) if c != channel))
            self.assertEqual(produce.sha256(original_image), old_hash)
            original_image.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "retained frame"):
                retained_shots.verify_inputs(config["plugins"]["renderer"])
