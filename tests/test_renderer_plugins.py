import json
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from clapperboard import gpu, mesh, plugins, produce, work


MODULE = """\
import os
import shutil
import sys
from contextlib import ExitStack
from pathlib import Path

API_VERSION = 1


def plan(spec, run_dir, action, tools):
    return {
        "cmd": [tools["python"], __file__, str(run_dir), action, str(spec["locked"]["frames"])],
        "cwd": Path(__file__).parent,
        "env": {"TEST_RENDERER": "ready"},
        "progress_spec": {"stage_prefix": "PLUGIN STAGE"},
    }


if __name__ == "__main__":
    assert os.environ["TEST_RENDERER"] == "ready"
    run, action, count = sys.argv[1:]
    run = Path(run)
    print("PLUGIN STAGE", action, flush=True)
    if action == "pilot":
        shutil.copyfile("source.png", run / "pilot/shot_0000.png")
    else:
        for n in range(int(count)):
            shutil.copyfile("source.png", run / f"frames/{n:04}.png")
        shutil.copyfile("cover.jpg", run / "delivery/cover_1600x1200.jpg")
        shutil.copyfile("cover.jpg", run / "review/film.jpg")
        print("REVIEW REQUIRED", flush=True)
        if Path("fail").exists():
            print("CANCELLED", flush=True)
            sys.exit(7)
"""


class TestRendererPlugins(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="clapperboard-plugin-")))
        stack.enter_context(patch.object(work, "ROOT", self.root))
        stack.enter_context(patch.object(sys, "path", [str(self.root), *sys.path]))
        self.module = self.root / "clapperboard_test_renderer.py"
        self.module.write_text(MODULE, encoding="utf-8")
        self.addCleanup(sys.modules.pop, self.module.stem, None)

    def install(self, distribution, name):
        info = self.root / f"{distribution}-1.2.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Name: {distribution}\nVersion: 1.2\n", encoding="utf-8")
        (info / "entry_points.txt").write_text(
            f"[clapperboard.renderers]\n{name} = {self.module.stem}:plan\n", encoding="utf-8")

    def test_gpu_render_supervisor_respects_existing_lease(self):
        lock = self.root / "gpu.guard"
        result = self.root / "result.json"
        with (
            patch.object(mesh, "system_guard", side_effect=lambda: lock.open("a+b")),
            patch.object(plugins.subprocess, "run") as launch,
            patch("sys.stderr"),
            gpu.gpu_lease("blender"),
        ):
            plugins.supervise(str(result), str(self.root), "blender", timeout=0)
            launch.assert_not_called()
        self.assertIn("GPU lease is busy", json.loads(result.read_bytes())["error"])

    def test_legacy_storyboard_and_custom_blender_plans_select_the_guard(self):
        config = {"plugins": {"renderer": {}}}
        spec = {"production": {"renderer": plugins.STORYBOARD}}
        self.assertTrue(work._render_uses_gpu(spec, config, {}, "script"))
        config["plugins"]["renderer"]["render_quality"] = {"effective_device": "CPU"}
        self.assertFalse(work._render_uses_gpu(spec, config, {}, "blender"))
        custom = {"production": {"renderer": "custom"}}
        self.assertTrue(work._render_uses_gpu(custom, {}, {}, r"C:\tools\blender.exe"))
        self.assertTrue(work._render_uses_gpu(custom, {}, {"blender": "custom-blender"}, "custom-blender"))
        self.assertFalse(work._render_uses_gpu(custom, {}, {}, "python"))

    def test_default_does_not_discover_plugins_and_explicit_duplicates_fail(self):
        self.install("first", "fixture")
        self.install("second", "fixture")
        self.install("collision", "blender")
        self.assertEqual(work.renderer_name({"production": {}}), "blender")
        for name in ("fixture", "blender"):
            with self.subTest(name=name), self.assertRaisesRegex(produce.ProduceError, "Multiple renderer"):
                plugins.entry_point(name)
        self.assertNotIn(self.module.stem, sys.modules)

    def make_image(self, name, size):
        subprocess.run([produce.FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", f"color=red:s={size}", "-frames:v", "1", "-threads", "1",
                        "-y", str(self.root / name)], check=True)

    def render_and_wait(self, work_id, take):
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=ResourceWarning, message=r"subprocess .* is still running")
            work.render(work_id, take)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            current = work.status(work_id, take)
            if current["state"] != "RUNNING":
                return current
            time.sleep(0.05)
        work.cancel(work_id, take)
        self.fail("External renderer did not exit")

    def test_installed_entry_point_pilot_render_failure_resume_and_delivery(self):
        if not all(p.is_file() for p in (produce.FFMPEG, produce.FFPROBE)):
            self.skipTest("Local FFmpeg and ffprobe are required")
        self.install("fixture_renderer", "fixture")
        self.make_image("source.png", "320x180")
        self.make_image("cover.jpg", "1600x1200")
        work_id, take = "fixture-film", "take-001"
        created = work.new(work_id, "A red screen", "1", "320x180", 4)
        path = Path(created["manifest"])
        spec = json.loads(path.read_bytes())
        spec["production"] = {"renderer": "fixture", "options": {"test": True}}
        produce.write_json(path, spec)

        pilot = work.pilot(work_id, take)
        self.assertEqual(pilot["stills"], 1)
        run = Path(pilot["run"])
        self.assertTrue((run / "renderer-work/pilot/shot_0000.png").is_file())
        self.assertFalse((run / "renderer-work/render_config.json").exists())
        config = json.loads((run / "render_config.json").read_bytes())
        expected = {"group": "clapperboard.renderers", "name": "fixture",
                    "entry_point": f"{self.module.stem}:plan",
                    "dist_name": "fixture_renderer", "dist_version": "1.2", "api_version": 1,
                    "module_sha256": produce.sha256(self.module),
                    "options_sha256": produce.digest({"test": True})}
        self.assertEqual(config["plugins"]["renderer"], expected)
        self.assertEqual(json.loads(Path(pilot["reel_receipt"]).read_bytes())["plugins"], config["plugins"])

        # Edited plugin source requires a new take even if its distribution version is unchanged.
        self.module.write_text(MODULE + "\n# changed\n", encoding="utf-8")
        with self.assertRaisesRegex(produce.ProduceError, "module changed"):
            work.render(work_id, take)
        self.module.write_text(MODULE, encoding="utf-8")

        fail = self.root / "fail"
        fail.touch()
        status = self.render_and_wait(work_id, take)
        self.assertEqual((status["state"], status["first_error"]), ("FAILED", "Renderer exit: 7"))
        with self.assertRaisesRegex(produce.ProduceError, "not completed"):
            work.review(work_id, take)
        fail.unlink()
        status = self.render_and_wait(work_id, take)
        self.assertEqual((status["state"], status["last_stage"]), ("REVIEW_REQUIRED", "PLUGIN STAGE render"))
        with self.assertRaises(produce.ProduceError):
            work.approve(work_id, take)
        produce.write_json(run / "review/visual_review.json",
                           {"reviewer": "Test reviewer", "status_by_level": {"film": "PASS"}})
        self.assertTrue(work.approve(work_id, take)["approved"])
        delivery = work.deliver(work_id, take)
        self.assertTrue(delivery["technical_qc"])
        receipt = json.loads(Path(delivery["receipt"]).read_bytes())
        self.assertEqual(receipt["plugins"], config["plugins"])
        self.assertEqual(receipt["user_acceptance"], "PENDING")
