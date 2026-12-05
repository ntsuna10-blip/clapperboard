import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from clapperboard import diagnose, work


class RunStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name)

    def record(self, name, data):
        (self.run / name).write_text(json.dumps(data), encoding="utf-8")

    def test_workflow_receipts_and_missing_output(self):
        self.record("receipt.json", {"kind": "comfy-workflow-run",
                    "binding": {"target": "local", "count": 1}, "outputs": [{"path": "clip.mp4",
                    "sha256": hashlib.sha256(b"video").hexdigest()}]})
        self.assertEqual(work.run_status(self.run)["state"], "MISSING")
        (self.run / "clip.mp4").write_bytes(b"video")
        result = diagnose.probe_render(self.run)
        self.assertEqual(result["status_state"], "COMPLETED")
        self.assertEqual(result["status_progress"], {"outputs": [1, 1]})
        self.assertNotIn("frames_done", result)

    def test_workflow_counts_only_intact_outputs(self):
        digest = hashlib.sha256(b"video").hexdigest()
        outputs = [{"path": name, "sha256": digest} for name in ("a.mp4", "b.mp4")]
        record = {"kind": "comfy-workflow-run", "binding": {"target": "local", "count": 2},
                  "outputs": outputs}
        self.record("receipt.json", record)
        (self.run / "a.mp4").write_bytes(b"video")
        for payload in (b"", b"wrong"):
            (self.run / "b.mp4").write_bytes(payload)
            result = work.run_status(self.run)
            self.assertEqual(result["state"], "CORRUPT")
            self.assertEqual(result["progress"]["outputs"], [1, 2])
            self.assertIn("b.mp4", result["first_error"])
            issue, = result["integrity_errors"]
            self.assertEqual(issue["expected_sha256"], digest)
            self.assertEqual(issue["actual_sha256"], hashlib.sha256(payload).hexdigest())
        (self.run / "b.mp4").write_bytes(b"video")
        del outputs[1]["sha256"]
        self.record("receipt.json", record)
        self.assertEqual(diagnose.probe_render(self.run)["status_state"], "FAILED")

    def test_size_pin_and_multiple_failures(self):
        path = self.run / "clip.mp4"
        path.write_bytes(b"video")
        digest = hashlib.sha256(b"video").hexdigest()
        outputs = [{"path": path.name, "sha256": digest, "size_bytes": 4},
                   {"path": "missing.mp4", "sha256": digest}]
        self.record("receipt.json", {"kind": "comfy-workflow-run",
                    "binding": {"target": "local", "count": 2}, "outputs": outputs})
        result = diagnose.probe_render(self.run)
        self.assertEqual(result["status_state"], "CORRUPT")
        corrupt, missing = result["integrity_errors"]
        self.assertEqual((corrupt["expected_sha256"], corrupt["actual_sha256"]), (digest, digest))
        self.assertIn("size expected 4, actual 5", corrupt["reason"])
        self.assertEqual((missing["state"], missing["actual_sha256"]), ("MISSING", None))

    def test_equal_size_and_timestamp_still_check_current_bytes(self):
        path = self.run / "clip.mp4"
        path.write_bytes(b"video")
        timestamp = path.stat().st_mtime_ns
        self.record("receipt.json", {"kind": "comfy-workflow-run", "binding": {"target": "local", "count": 1},
                    "outputs": [{"path": path.name, "sha256": hashlib.sha256(b"video").hexdigest()}]})
        self.assertEqual(work.run_status(self.run)["state"], "COMPLETED")
        path.write_bytes(b"vIdeo")
        os.utime(path, ns=(timestamp, timestamp))
        self.assertEqual(work.run_status(self.run)["state"], "CORRUPT")

    def test_delivery_verifies_local_copy_of_every_recorded_output(self):
        original = self.run / "original"
        original.mkdir()
        outputs = {}
        for kind, name in (("video", "film.mp4"), ("cover", "cover.jpg")):
            (original / name).write_bytes(b"valid")
            (self.run / name).write_bytes(b"valid")
            outputs[kind] = {"path": str(original / name), "sha256": hashlib.sha256(b"valid").hexdigest()}
        copy = self.run / "copy"
        copy.mkdir()
        for name in ("film.mp4", "cover.jpg"):
            (self.run / name).rename(copy / name)
        receipt = {"schema": "clapperboard-receipt/1", "outputs": outputs,
                   "technical_qc": {"pass": True}, "stages": {"encode": "done", "cover": "done"}}
        (copy / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
        self.assertEqual(work.run_status(copy)["state"], "COMPLETED")
        for payload in (b"wrong", b"", None):
            cover = copy / "cover.jpg"
            if payload is None:
                cover.unlink()
            else:
                cover.write_bytes(payload)
            status = work.run_status(copy)
            self.assertEqual(status["state"], "MISSING" if payload is None else "CORRUPT")
            self.assertEqual(status["progress"]["outputs"], [1, 2])
            self.assertIn("cover.jpg", status["first_error"])
            self.assertEqual(diagnose.probe_render(copy)["first_error"], status["first_error"])

        del outputs["cover"]
        (copy / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
        self.assertEqual(work.run_status(copy)["state"], "FAILED")

    def test_only_the_current_attempt_supplies_the_first_error(self):
        self.record("timeline.json", {"count": 2})
        (self.run / "render-console.log").write_text(
            "Traceback\nKeyError: stale\nRENDER START\nSTAGE encode\n"
            "Traceback\nValueError: first\nTraceback\nRuntimeError: second\n")
        (self.run / "plates" / "bird").mkdir(parents=True)
        spec = {"production": {"render_adapter": "frame_render"}}
        result = work.run_status(self.run, spec=spec)
        self.assertEqual((result["state"], result["first_error"]), ("FAILED", "ValueError: first"))
        self.assertNotIn("plates_bird", result["progress"])

    def test_receipted_image_first_frames(self):
        self.record("render_config.json", {"plugins": {"renderer": {"name": "comfyui-image-first"}},
                                           "image_first": {}})
        self.record("timeline.json", {"count": 2})
        self.record("image-first.receipt.json", {"take": "alternate"})
        frames = self.run / "renderer-work" / "frames"
        frames.mkdir(parents=True)
        (frames / "0000.png").touch()
        self.assertEqual(work.run_status(self.run)["state"], "PARTIAL")
        (frames / "0001.png").touch()
        self.assertEqual(diagnose.probe_render(self.run)["status_state"], "REVIEW_REQUIRED")

    def test_missing_selection(self):
        self.assertIn("--run", diagnose.probe_render()["reason"])
