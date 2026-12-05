import io
import json
import os
import shutil
import tempfile
import time
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce, work


def local_blender():
    configured = os.environ.get("CLAPPERBOARD_TEST_BLENDER") or shutil.which("blender")
    if configured:
        return Path(configured)
    program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    return program_files / "Blender Foundation/Blender 5.3/blender.exe"


class TestWorkDelivery(unittest.TestCase):
    def command(self, *args, error=None):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = produce.main(args)
        if error:
            self.assertEqual(result, 1)
            self.assertIn(error, err.getvalue())
            return
        self.assertEqual(result, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_new_work_renders_and_delivers_using_blender(self):
        blender = local_blender()
        if not all(Path(tool).is_file() for tool in (blender, produce.FFMPEG, produce.FFPROBE)):
            self.skipTest("Local Blender, FFmpeg and ffprobe are required")
        env = {"CLAPPERBOARD_TEST_BLENDER": str(blender), "CLAPPERBOARD_TEST_FFMPEG": str(produce.FFMPEG)}
        work_id = "shadow-city"
        target = [work_id, "--take", "take-001"]
        with (tempfile.TemporaryDirectory(prefix="clapperboard-work-") as temp,
              patch.object(work, "ROOT", Path(temp)), patch.dict(os.environ, env)):
            created = self.command("new", work_id, "--premise", "A city loses its shadow",
                                   "--duration", "2", "--size", "320x180", "--fps", "24")
            source = Path(__file__).with_name("fixtures") / "work_smoke_production.py"
            shutil.copyfile(source, Path(created["manifest"]).with_name("production.py"))
            pilot = self.command("pilot", *target)
            self.assertEqual(pilot["stills"], 1)
            self.assertTrue(Path(pilot["reel_receipt"]).is_file())
            run = Path(pilot["run"])

            with warnings.catch_warnings():
                # render intentionally returns while its detached child remains alive.
                warnings.filterwarnings("ignore", category=ResourceWarning, message=r"subprocess .* is still running")
                self.command("render", *target)
            deadline = time.monotonic() + 100
            while True:
                status = self.command("status", *target)
                if status["state"] == "REVIEW_REQUIRED":
                    break
                if status["state"] != "RUNNING" or time.monotonic() >= deadline:
                    if status["state"] == "RUNNING":
                        self.command("cancel", *target)
                    self.fail(Path(status["log"]).read_text(encoding="utf-8", errors="replace")[-5000:])
                time.sleep(0.2)
            self.assertEqual(status["progress"]["frames"], [48, 48])
            self.assertNotEqual(produce.sha256(run / "frames" / "0000.png"),
                                produce.sha256(run / "frames" / "0047.png"))

            prepared = self.command("review", *target, "--prepare")
            level, = prepared["levels"]
            self.assertEqual((level["name"], level["start_frame"], level["end_frame_exclusive"]),
                             ("opening", 0, 48))
            self.assertEqual(level["sha256"], produce.sha256(Path(level["contact_sheet"])))
            self.command("approve", *target, error="record PASS")
            self.command("deliver", *target, error="approve")
            reviewer = "smoke-test reviewer"
            produce.write_json(run / "review" / "visual_review.json",
                               {"reviewer": reviewer, "status_by_level": {"opening": "PASS"}})
            approval = self.command("approve", *target)
            delivered = self.command("deliver", *target)
            receipt = json.loads(Path(delivered["receipt"]).read_text(encoding="utf-8"))
            self.assertEqual(receipt["work"], work_id)
            self.assertTrue(receipt["technical_qc"]["pass"])
            self.assertEqual(receipt["inputs"]["frames"]["count"], 48)
            self.assertEqual(receipt["user_acceptance"], "PENDING")
            self.assertEqual(receipt["approval"]["reviewer"], reviewer)
            self.assertEqual(receipt["approval"]["frame_manifest_sha256"], approval["frame_manifest_sha256"])
            self.assertEqual(receipt["outputs"]["cover"]["sha256"], approval["cover_sha256"])
            for artifact in receipt["outputs"].values():
                self.assertEqual(artifact["sha256"], produce.sha256(Path(artifact["path"])))
            film = Path(receipt["outputs"]["video"]["path"])
            film.write_bytes(b"")
            self.command("deliver", *target, error="CORRUPT")
            self.assertEqual(film.read_bytes(), b"")
            film.unlink()
            self.command("deliver", *target, error="MISSING")
