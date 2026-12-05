import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from clapperboard import assemble, audit, edit, produce, subtitles, work


def srt(*cues):
    blocks = []
    for index, (start, end, text) in enumerate(cues, 1):
        blocks.append(f"{index}\n{start} --> {end}\n{text}")
    return "\n\n".join(blocks) + "\n"


class TestSubtitleParsing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="clapperboard-subs-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, text, encoding="utf-8"):
        path = self.root / name
        path.write_text(text, encoding=encoding)
        return path

    def test_srt_is_aligned_to_frames_and_hashed(self):
        path = self.write("captions.srt", srt(
            ("00:00:00,500", "00:00:01,000", "Hello"),
            ("00:00:01,000", "00:00:01,500", "World"),
        ))
        sub = subtitles.load(path, 25, 50)
        self.assertEqual(sub.format, "srt")
        self.assertEqual([(cue.start_frame, cue.end_frame) for cue in sub.cues], [(13, 25), (25, 38)])
        self.assertEqual(sub.sha256, produce.sha256(path))
        self.assertEqual(sub.cues[0].text, "Hello")

    def test_vtt_supports_hours_and_short_timestamps(self):
        path = self.write("captions.vtt", """WEBVTT

00:00:00.500 --> 00:00:01.000
Hello

00:01.000 --> 00:01.500
World
""")
        sub = subtitles.load(path, 24, 48)
        self.assertEqual(sub.format, "vtt")
        self.assertEqual([(cue.start_frame, cue.end_frame) for cue in sub.cues], [(12, 24), (24, 36)])

    def test_sidecars_use_aligned_frame_timecodes(self):
        path = self.write("captions.srt", srt(("00:00:00,500", "00:00:01,000", "Hello")))
        sub = subtitles.load(path, 24, 48)
        paths = subtitles.write_sidecars(sub, self.root / "out", "video")
        self.assertEqual(paths["srt"].read_text(encoding="utf-8"),
                         "1\n00:00:00,500 --> 00:00:01,000\nHello\n")
        self.assertIn("WEBVTT\n\n00:00:00.500 --> 00:00:01.000\nHello", paths["vtt"].read_text(encoding="utf-8"))
        self.assertEqual(subtitles.render(sub, "srt"), paths["srt"].read_text(encoding="utf-8"))

    def test_burn_filter_names_a_font_directory(self):
        path = self.write("captions.srt", srt(("00:00:00,500", "00:00:01,000", "Hello")))
        sub = subtitles.load(path, 24, 48)
        font = self.write("My Font.ttf", "not-a-real-font")
        value = subtitles.burn_filter(sub, self.root / "sub dir" / "video.srt", font)
        self.assertIn("subtitles=filename=", value)
        self.assertIn("fontsdir=", value)
        self.assertIn("FontName=My Font", value)
        self.assertIn("\\:", value)

    def test_overlap_after_frame_rounding_is_rejected(self):
        path = self.write("bad.srt", srt(
            ("00:00:00,000", "00:00:01,000", "one"),
            ("00:00:00,900", "00:00:01,500", "two"),
        ))
        with self.assertRaisesRegex(produce.ProduceError, "overlaps"):
            subtitles.load(path, 24, 48)

    def test_out_of_range_empty_and_non_utf8_are_rejected(self):
        cases = {
            "range.srt": (srt(("00:00:00,000", "00:00:03,000", "late")), "after frame"),
            "empty.srt": ("1\n00:00:00,000 --> 00:00:01,000\n", "no text"),
            "bad.srt": ("1\nnot-a-time --> 00:00:01,000\nx\n", "timestamp"),
        }
        for name, (text, message) in cases.items():
            with self.subTest(name=name):
                path = self.write(name, text)
                with self.assertRaisesRegex(produce.ProduceError, message):
                    subtitles.load(path, 24, 48)
        path = self.root / "latin.srt"
        path.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\n\xff\n")
        with self.assertRaisesRegex(produce.ProduceError, "UTF-8"):
            subtitles.load(path, 24, 48)


class TestEditSubtitles(unittest.TestCase):
    def setUp(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg runtime missing (set CLAPPERBOARD_FFMPEG_DIR)")
        temp = tempfile.TemporaryDirectory(prefix="clapperboard-edit-subs-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cut_path = self.root / "cut.json"

    def tool(self, executable, *args):
        proc = subprocess.run([str(executable), "-v", "error", *map(str, args)], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        return proc.stdout

    def make_mp4(self, name="source.mp4"):
        path = self.root / name
        self.tool(produce.FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=24:duration=2",
                  "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                  "-c:v", "libx264", "-pix_fmt", "yuv420p", path)
        return path

    def make_wav(self, name="dialogue.wav", duration=0.5):
        path = self.root / name
        self.tool(produce.FFMPEG, "-y", "-f", "lavfi", "-i", f"sine=sample_rate=48000:duration={duration}", path)
        return path

    def set_cut(self, subtitles_value, **extra):
        produce.write_json(self.cut_path, {
            "schema": edit.SCHEMA, "fps": 24, "width": 64, "height": 48,
            "clips": [{"source": {"mp4": "source.mp4"}, "range": {"in": 0, "out": 48}}],
            "subtitles": subtitles_value, **extra,
        })

    def streams(self, video):
        return json.loads(self.tool(produce.FFPROBE, "-show_streams", "-of", "json", video))["streams"]

    def test_soft_track_sidecars_receipt_and_reuse(self):
        self.make_mp4()
        caption = self.root / "captions.srt"
        caption.write_text(srt(
            ("00:00:00,500", "00:00:01,000", "Hello"),
            ("00:00:01,000", "00:00:01,500", "World"),
        ), encoding="utf-8")
        transition = {"type": "dissolve", "duration_frames": 3}
        cues = [{"frame": 24, "kind": "dialogue", "note": "Second shot entry"}]
        self.set_cut({"source": caption.name, "soft": True}, audio_cues=cues, clips=[
            {"source": {"mp4": "source.mp4"}, "range": {"in": 0, "out": 24},
             "transition_out": transition},
            {"source": {"mp4": "source.mp4"}, "range": {"in": 24, "out": 48}},
        ])
        receipt_path = edit.assemble(self.cut_path)
        receipt = json.loads(receipt_path.read_bytes())
        self.assertTrue(receipt["technical_qc"]["pass"], receipt["technical_qc"])
        self.assertTrue(receipt["technical_qc"]["checks"]["subtitle_track"])
        self.assertEqual(audit.audit_receipt(receipt_path)["verdict"], "verified")
        self.assertEqual(receipt["subtitles"]["sha256"], produce.sha256(caption))
        self.assertEqual(receipt["inputs"]["subtitles"]["sha256"], produce.sha256(caption))
        self.assertEqual(receipt["production_spec"]["sha256"], produce.sha256(self.cut_path))
        self.assertEqual(receipt["transitions"], [{"clip": 0, **transition}])
        self.assertEqual(receipt["audio_cues"], cues)
        self.assertEqual(receipt["outputs"]["subtitles_srt"]["sha256"], produce.sha256(receipt_path.parent / "video.srt"))
        video = Path(receipt["outputs"]["video"]["path"])
        streams = self.streams(video)
        self.assertEqual([s["codec_type"] for s in streams], ["video", "audio", "subtitle"])
        self.assertEqual(int(streams[0]["nb_frames"]), 48)
        self.assertEqual(streams[2]["codec_name"], "mov_text")
        self.assertEqual((receipt_path.parent / "video.srt").read_text(encoding="utf-8"),
                         "1\n00:00:00,500 --> 00:00:01,000\nHello\n\n"
                         "2\n00:00:01,000 --> 00:00:01,500\nWorld\n")
        self.assertTrue((receipt_path.parent / "video.vtt").read_text(encoding="utf-8").startswith("WEBVTT"))
        extracted = self.tool(produce.FFMPEG, "-i", video, "-map", "0:s:0", "-f", "srt", "-")
        self.assertIn(b"Hello", extracted)
        before = [(p.read_bytes(), p.stat().st_mtime_ns)
                  for p in (receipt_path, video, receipt_path.parent / "video.srt", receipt_path.parent / "video.vtt")]
        with patch.object(produce, "run", side_effect=AssertionError("reused subtitle edit invoked FFmpeg")):
            self.assertEqual(edit.assemble(self.cut_path), receipt_path)
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns)
                          for p in (receipt_path, video, receipt_path.parent / "video.srt",
                                    receipt_path.parent / "video.vtt")], before)

    def test_dialogue_window_mismatch_only_warns_and_does_not_move_cues(self):
        self.make_mp4()
        dialogue = self.make_wav()
        caption = self.root / "captions.srt"
        caption.write_text(srt(("00:00:00,500", "00:00:01,000", "Outside")), encoding="utf-8")
        self.set_cut({"source": caption.name}, audio_tracks=[{
            "role": "dialogue", "path": dialogue.name, "sha256": produce.sha256(dialogue),
            "in_frame": 0, "out_frame": 12, "at_frame": 0,
        }])
        receipt = json.loads(edit.assemble(self.cut_path).read_bytes())
        self.assertTrue(receipt["technical_qc"]["pass"])
        self.assertEqual(receipt["subtitles"]["first_frame"], 12)
        self.assertEqual(receipt["subtitles"]["last_frame"], 24)
        self.assertTrue(receipt["subtitles"]["warnings"])
        self.assertIn("dialogue window", receipt["subtitles"]["warnings"][0])
        self.assertIn("00:00:00,500 --> 00:00:01,000",
                      (Path(receipt["outputs"]["subtitles_srt"]["path"]).read_text(encoding="utf-8")))

    def test_burn_in_changes_neither_frame_count_nor_audio_duration(self):
        self.make_mp4()
        caption = self.root / "captions.srt"
        caption.write_text(srt(("00:00:00,250", "00:00:01,750", "Burned")), encoding="utf-8")
        self.set_cut({"source": caption.name, "soft": False, "sidecar": False, "burn_in": True})
        receipt_path = edit.assemble(self.cut_path)
        receipt = json.loads(receipt_path.read_bytes())
        self.assertTrue(receipt["technical_qc"]["pass"], receipt["technical_qc"])
        video = Path(receipt["outputs"]["video"]["path"])
        info = json.loads(self.tool(produce.FFPROBE, "-count_frames", "-show_streams", "-of", "json", video))
        streams = info["streams"]
        self.assertEqual(int(streams[0]["nb_read_frames"]), 48)
        self.assertAlmostEqual(float(streams[1]["duration"]), 2.0, delta=0.01)
        self.assertFalse(any(s["codec_type"] == "subtitle" for s in streams))
        self.assertFalse((receipt_path.parent / "video.srt").exists())
        self.assertFalse((receipt_path.parent / "video.vtt").exists())

    def test_pinned_subtitle_is_staged_and_delivered(self):
        self.make_mp4()
        caption = self.root / "captions.srt"
        caption.write_text(srt(("00:00:00,500", "00:00:01,000", "Pinned")), encoding="utf-8")
        self.set_cut({"source": caption.name, "sha256": produce.sha256(caption)})
        receipt = json.loads(edit.assemble(self.cut_path).read_bytes())
        self.assertTrue(receipt["technical_qc"]["pass"])
        self.assertEqual(receipt["subtitles"]["sha256"], produce.sha256(caption))
        self.assertTrue((Path(receipt["outputs"]["video"]["path"]).parent / "video.srt").is_file())

    def test_invalid_subtitle_is_rejected_before_encoding(self):
        self.make_mp4()
        caption = self.root / "captions.srt"
        caption.write_text(srt(
            ("00:00:00,000", "00:00:01,000", "one"),
            ("00:00:00,500", "00:00:01,500", "two"),
        ), encoding="utf-8")
        self.set_cut({"source": caption.name})
        with patch.object(produce, "run", side_effect=AssertionError("must not encode invalid subtitles")):
            with self.assertRaisesRegex(produce.ProduceError, "overlaps"):
                edit.assemble(self.cut_path)


class TestAssembleSubtitles(unittest.TestCase):
    work_id = "shadow-city"

    def setUp(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg runtime missing (set CLAPPERBOARD_FFMPEG_DIR)")
        temp = tempfile.TemporaryDirectory(prefix="clapperboard-assemble-subs-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scope = patch.object(work, "ROOT", self.root)
        scope.start()
        self.addCleanup(scope.stop)
        work.new(self.work_id, "A city loses its shadow", "0.5", "64x48", 24)
        self.storyboard = work.manifest_path(self.work_id).with_name("storyboard.json")
        shutil.copyfile(Path(__file__).with_name("fixtures") / "work_smoke_production.py",
                        self.storyboard.with_name("production.py"))

    def ffmpeg(self, *args):
        return subprocess.run([str(produce.FFMPEG), "-hide_banner", "-v", "error", *map(str, args)],
                              check=True, capture_output=True).stdout

    def approved_take(self):
        take = work.run_dir(self.work_id, "take-001")
        for subdir in ("frames", "delivery", "review"):
            (take / subdir).mkdir(parents=True)
        produce.write_json(take / "timeline.json", {
            "fps": 24, "count": 12, "levels": [{"name": "opening", "start": 0, "end": 12}],
        })
        self.ffmpeg("-f", "lavfi", "-i", "color=white:size=64x48:rate=24",
                    "-frames:v", 12, "-start_number", 0, take / "frames" / "%04d.png")
        self.ffmpeg("-i", take / "frames" / "0000.png", "-frames:v", 1,
                    take / "delivery" / work.cover_name(work.manifest(self.work_id)))
        produce.write_json(take / "review" / "visual_review.json",
                           {"reviewer": "fixture reviewer", "status_by_level": {"opening": "PASS"}})
        work.approve(self.work_id, "take-001")
        return take

    def test_prepare_carries_work_subtitle_into_cut_and_report(self):
        self.approved_take()
        produce.write_json(self.storyboard, {"shots": [{"id": "only", "take": "take-001"}]})
        caption = self.root / "works" / "shadow_city" / "subtitles.srt"
        caption.write_text(srt(("00:00:00,000", "00:00:00,500", "Hi")), encoding="utf-8")
        report, cut, expected = assemble.prepare(self.work_id)
        self.assertTrue(report["ready"], report)
        self.assertEqual(cut["subtitles"]["source"], str(caption.resolve()))
        self.assertEqual(cut["subtitles"]["sha256"], produce.sha256(caption))
        self.assertEqual(report["subtitles"]["cue_count"], 1)
        result = assemble.deliver(self.work_id, cut, expected)
        delivered = json.loads(Path(result["cut"]).read_bytes())
        self.assertEqual(delivered["subtitles"]["sha256"], produce.sha256(caption))
        receipt = json.loads(Path(result["receipt"]).read_bytes())
        self.assertTrue(receipt["technical_qc"]["pass"])
        self.assertEqual(receipt["subtitles"]["sha256"], produce.sha256(caption))


if __name__ == "__main__":
    unittest.main()
