import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from clapperboard import assemble, produce, work
from clapperboard.__main__ import main


class TestAssemble(unittest.TestCase):
    work_id = "shadow-city"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="clapperboard-assemble-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scope = patch.object(work, "ROOT", self.root)
        scope.start()
        self.addCleanup(scope.stop)
        created = work.new(self.work_id, "A city loses its shadow", "0.5", "64x48", 24)
        self.storyboard = Path(created["storyboard"])

    def command(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            result = main(["assemble", self.work_id, *args])
        self.assertEqual(result, code, stderr.getvalue())
        return json.loads(stdout.getvalue())

    def board(self, *shots):
        produce.write_json(self.storyboard, {"shots": shots})

    def ffmpeg(self, *args):
        return subprocess.run(
            [str(produce.FFMPEG), "-hide_banner", "-v", "error", *map(str, args)],
            check=True, capture_output=True,
        ).stdout

    def make_take(self, name, color):
        path = work.run_dir(self.work_id, name)
        for subdir in ("frames", "delivery", "review"):
            (path / subdir).mkdir(parents=True)
        produce.write_json(path / "timeline.json", {
            "fps": 24, "count": 12, "levels": [{"name": "opening", "start": 0, "end": 12}],
        })
        self.ffmpeg("-f", "lavfi", "-i", f"color={color}:size=64x48:rate=24",
                    "-frames:v", 12, "-start_number", 0, path / "frames" / "%04d.png")
        self.ffmpeg("-i", path / "frames" / "0000.png", "-frames:v", 1,
                    path / "delivery" / work.cover_name(work.manifest(self.work_id)))
        decision = path / "review" / "visual_review.json"
        produce.write_json(decision, {"reviewer": "fixture reviewer", "status_by_level": {"opening": "PASS"}})
        return path

    def require_runtime(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg and ffprobe required")

    def test_empty_and_missing_storyboard_takes_are_read_only(self):
        empty = self.command("--status")
        self.assertFalse(empty["ready"])
        self.assertEqual(empty["shots"], [])
        self.board({"id": "unset", "description": "No take"}, {"id": "missing", "take": "take-09"})
        before = self.storyboard.read_bytes(), self.storyboard.stat().st_mtime_ns
        with patch.object(assemble.edit, "assemble", side_effect=AssertionError("must not encode")):
            status = self.command("--status")
            self.assertEqual(self.command(code=1), status)
        self.assertEqual([row["status"] for row in status["shots"]], ["NO_TAKE", "NO_TAKE"])
        self.assertTrue(all(row["issues"] for row in status["shots"]))
        self.assertFalse((self.root / "runs").exists())
        self.assertEqual((self.storyboard.read_bytes(), self.storyboard.stat().st_mtime_ns), before)

    def test_rendering_pending_and_stale_approvals_block_together(self):
        self.require_runtime()
        fixture = Path(__file__).with_name("fixtures") / "work_smoke_production.py"
        shutil.copyfile(fixture, self.storyboard.with_name("production.py"))
        pending = self.make_take("pending", "red")
        stale = self.make_take("stale", "green")
        work.approve(self.work_id, "stale")
        (stale / "frames" / "0000.png").write_bytes(b"changed after approve")
        rendering = work.run_dir(self.work_id, "rendering")
        rendering.mkdir(parents=True)
        produce.write_json(rendering / "render.launch.json", {"pid": 900, "started_epoch": 100})
        self.board(*({"id": name, "take": name}
                     for name in ("rendering", "pending", "stale", "missing")))
        with patch.object(work, "process_started", return_value=100):
            status = self.command("--status")
            with patch.object(assemble.edit, "assemble", side_effect=AssertionError("must not encode")):
                self.assertEqual(self.command(code=1), status)
        self.assertEqual([row["status"] for row in status["shots"]],
                         ["RENDERING", "PENDING_REVIEW", "CORRUPT", "NO_TAKE"])
        self.assertIn("approve", status["shots"][1]["issues"][0])
        self.assertIn("雜湊", status["shots"][2]["issues"][0])
        (pending / "frames" / "0001.png").unlink()
        with patch.object(work, "process_started", return_value=100):
            self.assertIn("0001.png", self.command("--status")["shots"][1]["issues"][0])
        self.assertFalse(list(self.root.rglob("cut.json")))

    def test_approved_storyboard_delivers_in_order_and_reuses_edit(self):
        self.require_runtime()
        fixture = Path(__file__).with_name("fixtures") / "work_smoke_production.py"
        shutil.copyfile(fixture, self.storyboard.with_name("production.py"))
        manifest_path = work.manifest_path(self.work_id)
        spec = work.manifest(self.work_id)
        spec["production"]["audio"] = "sound.wav"
        produce.write_json(manifest_path, spec)
        for take, color in (("a", "white"), ("z", "black")):
            path = self.make_take(take, color)
            self.ffmpeg("-f", "lavfi", "-i", "sine=sample_rate=48000:duration=0.5", path / "sound.wav")
            produce.write_json(path / "audio_qc.json", {"status": "PASS"})
            work.approve(self.work_id, take)
        self.board({"id": "first", "take": "z", "range": {"in": 4, "out": 12}},
                   {"id": "second", "take": "a", "transition": {"type": "dissolve", "frames": 2}})
        self.assertTrue(self.command("--status")["ready"])
        self.assertFalse(list(self.root.rglob("cut.json")))

        report, prepared, evidence = assemble.prepare(self.work_id)
        self.assertTrue(report["ready"])
        first_take = work.run_dir(self.work_id, "z")
        frame = first_take / "frames" / "0004.png"
        frame_bytes = frame.read_bytes()
        frame.write_bytes(b"changed after approval check")
        with patch.object(produce, "run", side_effect=AssertionError("must not run FFmpeg")):
            with self.assertRaisesRegex(produce.ProduceError, "source SHA-256 mismatch"):
                assemble.deliver(self.work_id, prepared, evidence)
        self.assertFalse((self.root / "runs" / "works" / self.work_id / "assembly").exists())
        frame.write_bytes(frame_bytes)

        actual_run = produce.run
        decision = first_take / "review" / "visual_review.json"
        decision_bytes = decision.read_bytes()

        def revoke_while_encoding(cmd, log):
            if "-/filter_complex" in cmd:
                decision.write_bytes(b"approval changed while encoding")
            return actual_run(cmd, log)

        with patch.object(produce, "run", side_effect=revoke_while_encoding):
            with self.assertRaisesRegex(produce.ProduceError, "source SHA-256 mismatch"):
                assemble.deliver(self.work_id, prepared, evidence)
        decision.write_bytes(decision_bytes)
        self.assertEqual(list((self.root / "runs" / "works" / self.work_id / "assembly").iterdir()), [])

        result = self.command()
        cut = json.loads(Path(result["cut"]).read_bytes())
        self.assertEqual([Path(clip["source"]["take"]).parent.name for clip in cut["clips"]], ["z", "a"])
        self.assertEqual([clip["range"] for clip in cut["clips"]], [{"in": 4, "out": 12}, {"in": 0, "out": 12}])
        self.assertEqual([Path(clip["audio"]["source"]).name for clip in cut["clips"]], ["sound.wav"] * 2)
        first = cut["clips"][0]
        self.assertEqual(first["source"]["sha256"]["frames/0004.png"], produce.sha256(frame))
        self.assertNotIn("frames/0003.png", first["source"]["sha256"])
        self.assertEqual(first["audio"]["sha256"], produce.sha256(first_take / "sound.wav"))
        receipt_path = Path(result["receipt"])
        receipt = json.loads(receipt_path.read_bytes())
        self.assertTrue(receipt["technical_qc"]["pass"])
        self.assertEqual(receipt["inputs"]["frames"]["count"], 18)
        video = result["outputs"]["video"]["path"]
        levels = self.ffmpeg("-i", video, "-an", "-pix_fmt", "gray", "-f", "rawvideo", "-")[::64 * 48]
        self.assertEqual((len(levels), levels[0], levels[-1]), (18, 0, 255))
        before = receipt_path.stat().st_mtime_ns
        with patch.object(produce, "run", side_effect=AssertionError("reused edit invoked FFmpeg")):
            self.assertEqual(self.command(), result)
        self.assertEqual(receipt_path.stat().st_mtime_ns, before)

        Path(video).write_bytes(b"")
        with self.assertRaisesRegex(produce.ProduceError, "CORRUPT"):
            assemble.deliver(self.work_id, prepared, evidence)
        self.assertEqual(Path(video).read_bytes(), b"")

        self.board({"id": "invalid-range", "take": "z", "range": {"out": 13}},
                   {"id": "overlap", "take": "a", "transition": {"type": "dissolve", "frames": 13}})
        refused = self.command(code=1)
        self.assertFalse(refused["ready"])
        self.assertTrue(all(row["issues"] for row in refused["shots"]))
        self.assertEqual(list(self.root.rglob("cut.json")), [Path(result["cut"])])


if __name__ == "__main__":
    unittest.main()
