import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce


class TestProduceResume(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        spec = root / "spec.json"
        produce.write_json(spec, {"locked": {
            "fps": 24, "width": 32, "height": 32, "pixel_format": "yuv420p",
            "video_codec": "h264", "audio_codec": "aac", "audio_rate": 48000,
            "audio_channels": 2, "cover": {"width": 32, "height": 32},
        }})
        frame = root / "frame.png"
        frame.write_bytes(b"frame")
        self.cover_source = root / "source.jpg"
        self.cover_source.write_bytes(b"cover")
        self.job_path = root / "job.json"
        self.job = {
            "schema": "clapperboard-job/1", "job_id": "resume-test",
            "production_spec": {"path": str(spec), "sha256": produce.sha256(spec)},
            "frames": {"files": [str(frame)], "hold": 1},
            "cover": {"file": str(self.cover_source), "passthrough": True},
            "outputs": {"video": "video.mp4", "cover": "cover.jpg"},
        }
        produce.write_json(self.job_path, self.job)
        self.run_dir = root / "run"
        self.calls = []
        self.fail = None
        self.cover_width = 32
        mock_run = patch.object(produce, "run", side_effect=self.fake_tool)
        mock_run.start()
        self.addCleanup(mock_run.stop)

    def fake_tool(self, cmd, log):
        if "-q:v" in cmd:
            self.calls.append("cover")
            source = Path(cmd[cmd.index("-i") + 1])
            cmd[-1].write_bytes(source.read_bytes() + f" {self.cover_width}x32".encode())
            return ""
        if "-y" in cmd:
            self.calls.append("encode")
            cmd[-1].write_bytes(b"video")
            return ""
        if "-xerror" in cmd:
            action, result = "decode", ""
        elif "-count_frames" in cmd:
            action, result = "video probe", json.dumps({"streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 32, "height": 32,
                 "pix_fmt": "yuv420p", "r_frame_rate": "24/1", "nb_read_frames": "1"},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2},
            ]})
        elif cmd[0] == produce.FFPROBE:
            action = "cover probe"
            result = json.dumps({"streams": [{"width": self.cover_width, "height": 32, "codec_name": "mjpeg"}]})
        else:
            action, result = "version", "ffmpeg test"
        self.calls.append(action)
        if self.fail == action:
            raise produce.ProduceError(f"{action} failed")
        return result

    def run_job(self):
        return produce.Run(self.job_path, self.run_dir).produce()

    def test_matching_receipt_short_circuits_even_for_legacy_receipt(self):
        path = self.run_job()
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    saved = json.loads(path.read_bytes())
                    del saved["inputs"]["cover_sha256"]
                    produce.write_json(path, saved)
                before = path.read_bytes(), path.stat().st_mtime_ns
                self.calls.clear()
                self.assertEqual(self.run_job(), path)
                self.assertEqual(self.calls, [])
                self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_changed_job_with_same_id_cannot_overwrite_accepted_delivery(self):
        path = self.run_job()
        saved = json.loads(path.read_bytes())
        saved["user_acceptance"] = {
            "status": "ACCEPTED", "video_sha256": saved["outputs"]["video"]["sha256"],
            "cover_sha256": saved["outputs"]["cover"]["sha256"],
        }
        produce.write_json(path, saved)
        artifacts = [path, self.run_dir / "video.mp4", self.run_dir / "cover.jpg"]
        before = [file.read_bytes() for file in artifacts]
        self.job["x264"] = {"preset": "fast", "crf": 22}
        produce.write_json(self.job_path, self.job)

        self.calls.clear()
        with self.assertRaisesRegex(produce.ProduceError, "accepted delivery has different job or inputs"):
            self.run_job()
        self.assertEqual(self.calls, [])
        self.assertEqual([file.read_bytes() for file in artifacts], before)

    def test_changed_output_is_not_reused(self):
        self.run_job()
        (self.run_dir / "video.mp4").write_bytes(b"corrupt video")

        self.calls.clear()
        self.run_job()
        self.assertIn("encode", self.calls)
        self.assertIn("decode", self.calls)

    def test_cover_only_changes_keep_the_encoded_video(self):
        self.job["cover"]["passthrough"] = False
        produce.write_json(self.job_path, self.job)
        path = self.run_job()
        video = self.run_dir / "video.mp4"
        video_before = video.stat().st_mtime_ns, produce.sha256(video)

        def assert_cover_rebuilt(expected_bytes):
            self.calls.clear()
            previous = path.read_bytes()
            self.assertEqual(self.run_job(), path)
            self.assertEqual(self.calls, ["cover", "decode", "video probe", "cover probe", "version"])
            self.assertEqual((video.stat().st_mtime_ns, produce.sha256(video)), video_before)
            self.assertNotEqual(path.read_bytes(), previous)
            updated = json.loads(path.read_bytes())
            self.assertEqual(updated["stages"]["encode"], "skipped")
            cover = self.run_dir / self.job["outputs"]["cover"]
            self.assertEqual(cover.read_bytes(), expected_bytes)
            self.assertEqual(updated["outputs"]["cover"]["sha256"], produce.sha256(cover))

        self.cover_source.write_bytes(b"new source")
        assert_cover_rebuilt(b"new source 32x32")

        spec_path = Path(self.job["production_spec"]["path"])
        spec = json.loads(spec_path.read_bytes())
        self.cover_width = 48
        spec["locked"]["cover"]["width"] = self.cover_width
        produce.write_json(spec_path, spec)
        self.job["production_spec"]["sha256"] = produce.sha256(spec_path)
        produce.write_json(self.job_path, self.job)
        assert_cover_rebuilt(b"new source 48x32")

        self.job["outputs"]["cover"] = "new-cover.jpg"
        produce.write_json(self.job_path, self.job)
        assert_cover_rebuilt(b"new source 48x32")

    def test_dead_pid_lock_is_recovered_and_logged(self):
        with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
            child.wait(timeout=10)
            pid = child.pid
        self.run_dir.mkdir()
        lock = self.run_dir / ".lock"
        lock.write_text(str(pid), encoding="ascii")

        self.assertTrue(self.run_job().is_file())
        self.assertFalse(lock.exists())
        self.assertIn(f"Recovered stale lock for PID {pid}",
                      (self.run_dir / "produce.log").read_text(encoding="utf-8"))

    def test_live_pid_lock_is_preserved(self):
        self.run_dir.mkdir()
        lock = self.run_dir / ".lock"
        lock.write_text(str(os.getpid()), encoding="ascii")

        with self.assertRaisesRegex(produce.ProduceError, "run is locked by another process"):
            self.run_job()
        self.assertEqual(lock.read_text(encoding="ascii"), str(os.getpid()))
        self.assertEqual(self.calls, [])

    def test_guard_serializes_lock_claims(self):
        self.run_dir.mkdir()
        with (self.run_dir / ".lock.guard").open("a+b") as guard:
            produce._lock_guard(guard)
            with self.assertRaisesRegex(produce.ProduceError, "run is locked by another process"):
                self.run_job()
        self.assertFalse((self.run_dir / ".lock").exists())
        self.assertTrue(self.run_job().is_file())

    def test_qc_tool_failure_forces_reencode_on_retry(self):
        for failure in ("decode", "video probe", "cover probe"):
            with self.subTest(failure=failure):
                self.run_dir = self.job_path.parent / failure
                self.run_job()
                report = self.run_dir / "technical_qc.json"
                self.assertTrue(json.loads(report.read_bytes())["pass"])
                (self.run_dir / "video.mp4").write_bytes(b"stale video")
                self.calls.clear()
                self.fail = failure
                with self.assertRaisesRegex(produce.ProduceError, f"{failure} failed"):
                    self.run_job()
                self.assertEqual(json.loads(report.read_bytes()), {"pass": False, "error": f"{failure} failed"})
                state = json.loads((self.run_dir / "state.json").read_bytes())
                self.assertNotIn("encode", state["stages"])

                self.fail = None
                self.assertTrue(self.run_job().is_file())
                self.assertEqual(self.calls.count("encode"), 2)
