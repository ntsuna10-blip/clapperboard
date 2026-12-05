import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from clapperboard import audit, edit, produce


class TestAudioCues(unittest.TestCase):
    def test_validate_audio_cue_bounds_fades_and_gain(self):
        self.assertEqual(edit.audio_cues({}, 24), {})
        self.assertEqual(edit.audio_cues({"in_frame": 5, "at_frame": 4}, 24)["out_frame"], 25)
        for cue, message in (
            ({"in_frame": 5, "out_frame": 5}, "positive duration"),
            ({"at_frame": 22, "out_frame": 3}, "fit inside the cut"),
            ({"out_frame": 4, "fade_in_frames": 2, "fade_out_frames": 3}, "exceed the cue duration"),
            ({"gain_db": float("nan")}, "gain_db"),
        ):
            with self.subTest(cue=cue), self.assertRaisesRegex(produce.ProduceError, message):
                edit.audio_cues(cue, 24)


class TestEdit(unittest.TestCase):
    def setUp(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg runtime missing (set CLAPPERBOARD_FFMPEG_DIR)")
        temp = tempfile.TemporaryDirectory(prefix="clapperboard-edit-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cut_path = self.root / "cut.json"

    def tool(self, executable, *args):
        proc = subprocess.run([str(executable), "-v", "error", *map(str, args)],
                              capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        return proc.stdout

    def make_mp4(self, name, video="testsrc", audio=True):
        path = self.root / name
        separator = ":" if "=" in video else "="
        args = ["-f", "lavfi", "-i", f"{video}{separator}size=64x48:rate=24:duration=2"]
        if audio:
            args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2"]
        self.tool(produce.FFMPEG, "-y", *args, "-c:v", "libx264", "-pix_fmt", "yuv420p", path)
        return path

    def set_cut(self, *clips):
        produce.write_json(self.cut_path, {"schema": edit.SCHEMA, "fps": 24,
                                           "width": 64, "height": 48, "clips": clips})

    @staticmethod
    def clip(name, start, end, **settings):
        return {"source": {"mp4": name}, "range": {"in": start, "out": end}, **settings}

    def read_receipt(self, path, expected_frames):
        receipt = json.loads(path.read_bytes())
        checks = receipt["technical_qc"]["checks"]
        self.assertTrue(receipt["technical_qc"]["pass"], checks)
        self.assertTrue(checks["audio_duration"])
        self.assertEqual(receipt["inputs"]["frames"]["count"], expected_frames)
        self.assertEqual(audit.audit_receipt(path)["verdict"], "verified")
        video = Path(receipt["outputs"]["video"]["path"])
        streams = json.loads(self.tool(produce.FFPROBE, "-count_frames", "-show_streams",
                                       "-of", "json", video))["streams"]
        self.assertEqual(int(streams[0]["nb_read_frames"]), expected_frames)
        self.assertAlmostEqual(float(streams[0]["duration"]), expected_frames / 24, delta=0.00001)
        self.assertAlmostEqual(float(streams[1]["duration"]), expected_frames / 24, delta=0.001)
        return video

    def test_cli_hard_cut_and_idempotent_reuse(self):
        source = self.make_mp4("source.mp4")
        other = self.make_mp4("other.mp4", audio=False)
        self.set_cut(self.clip(source.name, 5, 29, audio={"volume": 0.5}),
                     self.clip(other.name, 9, 33, transition={"type": "cut"}))
        source_bytes = [file.read_bytes() for file in (source, other)]
        proc = subprocess.run([sys.executable, "-B", "-m", "clapperboard", "edit", self.cut_path],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        path = Path(json.loads(proc.stdout)["receipt"])
        video = self.read_receipt(path, 48)
        artifacts = [path, video, path.parent / "cover.jpg", path.parent / "technical_qc.json"]
        before = [(file.read_bytes(), file.stat().st_mtime_ns) for file in artifacts]
        with patch.object(produce, "run", side_effect=AssertionError("reused edit invoked FFmpeg")):
            self.assertEqual(edit.assemble(self.cut_path), path)
        self.assertEqual([(file.read_bytes(), file.stat().st_mtime_ns) for file in artifacts], before)
        self.assertEqual([file.read_bytes() for file in (source, other)], source_bytes)

        self.make_mp4("source.mp4", "color=red")
        revised = edit.assemble(self.cut_path)
        self.assertNotEqual(path, revised)
        self.read_receipt(revised, 48)
        self.assertEqual(video.read_bytes(), before[1][0])

    def test_dissolves_have_exact_length_and_blend_the_expected_frames(self):
        left = self.make_mp4("black.mp4", "color=black")
        center = self.make_mp4("white.mp4", "color=white")
        right = self.make_mp4("other-black.mp4", "color=black", audio=False)
        self.set_cut(self.clip(left.name, 4, 16),
                     self.clip(center.name, 10, 17, transition={"type": "dissolve", "frames": 4}),
                     self.clip(right.name, 5, 17, transition={"type": "dissolve", "frames": 3}))
        video = self.read_receipt(edit.assemble(self.cut_path), 24)
        gray = self.tool(produce.FFMPEG, "-i", video, "-an", "-pix_fmt", "gray", "-f", "rawvideo", "-")
        levels = gray[::64 * 48]
        self.assertEqual(len(levels), 24)
        self.assertEqual(list(levels[:8]), [0] * 8)
        for level, expected in zip(levels[8:15], [51, 102, 153, 204, 191, 128, 64]):
            self.assertAlmostEqual(level, expected, delta=4)
        self.assertEqual(list(levels[15:]), [0] * 9)

    def test_motion_graphic_fades_only_inside_locked_frame_range(self):
        source = self.make_mp4("black.mp4", "color=black")
        artwork = self.root / "graphic.png"
        self.tool(produce.FFMPEG, "-f", "lavfi", "-i", "color=white:size=64x48",
                  "-frames:v", 1, artwork)
        self.set_cut(self.clip(source.name, 0, 24))
        cut = json.loads(self.cut_path.read_bytes())
        cut["motion_graphic"] = {
            "artwork": {"source": artwork.name, "sha256": produce.sha256(artwork), "license": "test fixture"},
            "cue": {"start": 4, "end": 20, "fade_frames": 4},
        }
        produce.write_json(self.cut_path, cut)
        receipt_path = edit.assemble(self.cut_path)
        video = self.read_receipt(receipt_path, 24)
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(receipt["motion_graphic"]["cue"], cut["motion_graphic"]["cue"])
        self.assertEqual(receipt["motion_graphic"]["artwork"]["sha256"], produce.sha256(artwork))
        levels = self.tool(produce.FFMPEG, "-i", video, "-an", "-pix_fmt", "gray",
                           "-f", "rawvideo", "-")[::64 * 48]
        self.assertLess(max(levels[:4] + levels[20:]), 6)
        self.assertTrue(5 < levels[6] < levels[8])
        self.assertTrue(5 < levels[18] < levels[16])
        self.assertGreater(min(levels[8:16]), 240)
        cut["motion_graphic"]["cue"]["end"] = 25
        produce.write_json(self.cut_path, cut)
        with self.assertRaisesRegex(ValueError, "fit the locked cut"):
            edit.assemble(self.cut_path)

    def test_authored_transitions_preserve_timing_and_audio_cues(self):
        left = self.make_mp4("black.mp4", "color=black")
        right = self.make_mp4("white.mp4", "color=white")
        dissolve = {"type": "dissolve", "duration_frames": 3}
        fade = {"type": "fade_black", "duration_frames": 4}
        self.set_cut(self.clip(left.name, 0, 8, transition_out=dissolve),
                     self.clip(right.name, 0, 12, transition_out=fade))
        cut = json.loads(self.cut_path.read_bytes())
        cues = [{"frame": 8, "kind": "dialogue", "note": "Voice enters on the second shot"}]
        cut["audio_cues"] = cues
        produce.write_json(self.cut_path, cut)
        receipt_path = edit.assemble(self.cut_path)
        video = self.read_receipt(receipt_path, 20)
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(receipt["audio_cues"], cues)
        self.assertEqual(receipt["transitions"], [{"clip": 0} | dissolve, {"clip": 1} | fade])
        gray = self.tool(produce.FFMPEG, "-i", video, "-an", "-pix_fmt", "gray", "-f", "rawvideo", "-")
        levels = gray[::64 * 48]
        self.assertEqual(list(levels[:8]), [0] * 8)
        for measured, expected in zip(levels[8:], [64, 128, 191, 255, 255, 255, 255, 255, 255, 170, 85, 0]):
            self.assertAlmostEqual(measured, expected, delta=5)

    def test_take_frame_range_and_external_audio_gain(self):
        take = self.root / "take-001"
        frames = take / "frames"
        frames.mkdir(parents=True)
        produce.write_json(take / "timeline.json", {"fps": 24, "count": 8})
        self.tool(produce.FFMPEG, "-f", "lavfi", "-i", "testsrc=size=64x48:rate=24",
                  "-frames:v", 8, "-start_number", 0, frames / "%04d.png")
        self.tool(produce.FFMPEG, "-f", "lavfi", "-i", "sine=duration=0.15:sample_rate=48000",
                  self.root / "score.wav")
        self.set_cut({"source": {"take": take.name}, "range": {"in": 2, "out": 8},
                      "audio": {"source": "score.wav", "start_frame": 0, "volume": 0}})
        video = self.read_receipt(edit.assemble(self.cut_path), 6)
        audio = self.tool(produce.FFMPEG, "-i", video, "-vn", "-f", "s16le", "-")
        self.assertTrue(audio)
        self.assertFalse(any(audio))

    def test_out_of_range_and_overlapping_dissolves_fail(self):
        source = self.make_mp4("source.mp4", audio=False)
        self.set_cut(self.clip(source.name, 0, 49))
        with self.assertRaisesRegex(produce.ProduceError, "technical QC failed"):
            edit.assemble(self.cut_path)
        transition = {"type": "dissolve", "frames": 3}
        self.set_cut(self.clip(source.name, 0, 6),
                     self.clip(source.name, 6, 10, transition=transition),
                     self.clip(source.name, 10, 16, transition=transition))
        with self.assertRaisesRegex(produce.ProduceError, "exceed the length of clip 2"):
            edit.assemble(self.cut_path)

    def test_pinned_mp4_rejects_mismatch_before_encoding_and_preserves_delivery(self):
        source = self.make_mp4("pinned.mp4", audio=False)
        digest = produce.sha256(source)
        clip = self.clip(source.name, 0, 12)
        clip["source"]["sha256"] = "0" * 64
        self.set_cut(clip)
        with patch.object(produce, "run", side_effect=AssertionError("must not run FFmpeg")):
            with self.assertRaisesRegex(produce.ProduceError, "source SHA-256 mismatch"):
                edit.assemble(self.cut_path)
        self.assertFalse(self.cut_path.with_suffix(".edit").exists())

        clip["source"]["sha256"] = digest
        self.set_cut(clip)
        receipt = edit.assemble(self.cut_path)
        video = self.read_receipt(receipt, 12)
        self.assertEqual(video.parent, receipt.parent)
        published = {path: path.read_bytes() for path in (receipt, video)}
        with patch.object(produce, "run", side_effect=AssertionError("must reuse pinned edit")):
            self.assertEqual(edit.assemble(self.cut_path), receipt)
            source.write_bytes(b"modified after delivery")
            with self.assertRaisesRegex(produce.ProduceError, "source SHA-256 mismatch"):
                edit.assemble(self.cut_path)
        self.assertEqual({path: path.read_bytes() for path in published}, published)
        self.assertEqual(list(self.cut_path.with_suffix(".edit").iterdir()), [receipt.parent])

    def test_pinned_edit_stages_media_and_discards_output_if_source_changes(self):
        source = self.make_mp4("pinned.mp4", audio=False)
        clip = self.clip(source.name, 0, 12)
        clip["source"]["sha256"] = produce.sha256(source)
        self.set_cut(clip)
        actual_run = produce.run

        def mutate_while_encoding(cmd, log):
            if "-/filter_complex" in cmd:
                self.assertNotIn(source, cmd)
                self.assertFalse(self.cut_path.with_suffix(".edit").exists())
                source.write_bytes(b"changed during staging")
            return actual_run(cmd, log)

        with patch.object(produce, "run", side_effect=mutate_while_encoding):
            with self.assertRaisesRegex(produce.ProduceError, "source SHA-256 mismatch"):
                edit.assemble(self.cut_path)
        self.assertFalse(self.cut_path.with_suffix(".edit").exists())
        self.assertFalse(list(self.root.glob(".edit-*")))


if __name__ == "__main__":
    unittest.main()
