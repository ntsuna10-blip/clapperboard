import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import audit, diagnose


class TestReadonlyTools(unittest.TestCase):
    def test_audit_detects_changed_frame_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, video, frame = root / "job.json", root / "video.mp4", root / "0000.png"
            for path in (job, video, frame):
                path.write_bytes(path.name.encode())
            receipt = root / "receipt.json"
            receipt.write_text(json.dumps({
                "schema": "clapperboard-receipt/1", "job_id": "demo",
                "job_path": str(job), "job_sha256": audit.sha256(job),
                "outputs": {"video": {"file": video.name, "path": str(video),
                                      "sha256": audit.sha256(video)}},
                "inputs": {"frames": {"dir": str(root), "pattern": "{:04d}.png",
                                      "start": 0, "end": 1, "digest": audit.digest([
                                          {"frame": 0, "sha256": audit.sha256(frame)}])}},
            }), encoding="utf8")
            for verdict in ("verified", "tampered"):
                before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.iterdir()}
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    code = audit.main(["--run", str(root), "--json"])
                self.assertEqual(code, int(verdict != "verified"))
                self.assertEqual(json.loads(out.getvalue())["receipts"][0]["verdict"], verdict)
                self.assertEqual(before, {p.name: (p.stat().st_mtime_ns, p.read_bytes())
                                          for p in root.iterdir()})
                if verdict == "verified":
                    frame.write_bytes(b"changed")

    def test_diagnose_reports_malformed_launch_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launch = root / "render.launch.json"
            launch.write_text('{"pid": 1, "started_epoch": "invalid"}', encoding="utf8")
            before = launch.stat().st_mtime_ns
            with (patch.object(diagnose, "probe_gpu", return_value={"available": False}),
                  patch.object(diagnose, "probe_display", return_value={}),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                code = diagnose.main(["--run", str(root), "--tools", str(root / "missing"),
                                      "--json"])
            self.assertEqual(code, 0)
            result = json.loads(out.getvalue())
            self.assertFalse(result["blender"]["available"])
            self.assertIn("unreadable", result["render"]["pid_reason"])
            self.assertEqual(result["render"]["frames_done"]["frames"], 0)
            self.assertEqual(list(root.iterdir()), [launch])
            self.assertEqual(launch.stat().st_mtime_ns, before)
