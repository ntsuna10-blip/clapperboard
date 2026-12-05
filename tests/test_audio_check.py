import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import audio_check, edit, produce
from clapperboard.__main__ import main


class TestAudioCheck(unittest.TestCase):
    def test_beat_offsets_keep_signed_errors_and_unresolved_cues(self):
        levels = [0.] * 40
        levels[9:12] = [900., 900., 200.]
        levels[23:26] = [1100., 1000., 180.]
        matches = audio_check.match_beats(levels, [10, 20, 35], radius=4, tolerance=1)
        self.assertEqual([row["offset_frames"] for row in matches], [-1, 3, None])
        self.assertEqual([row["status"] for row in matches],
                         ["WITHIN_TOLERANCE", "OUTSIDE_TOLERANCE", "UNRESOLVED"])

    def setUp(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg runtime missing")
        temp = tempfile.TemporaryDirectory(prefix="audio-check-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cut = self.root / "cut.json"
        self.music = self.tone("music.wav", 440, 4)
        self.voice = self.tone("voice.wav", 880, 2)
        self.tracks = [
            {"role": "music", "path": self.music.name, "sha256": produce.sha256(self.music)},
            {"role": "dialogue", "path": self.voice.name, "sha256": produce.sha256(self.voice),
             "at_frame": 24, "out_frame": 48},
        ]

    def tone(self, name, frequency, seconds):
        path = self.root / name
        subprocess.run([str(produce.FFMPEG), "-v", "error", "-f", "lavfi", "-i",
                        f"sine=frequency={frequency}:sample_rate=48000:duration={seconds}", str(path)],
                       check=True, capture_output=True)
        return path

    def write_cut(self, duck):
        cut = {"schema": edit.SCHEMA, "fps": 24, "width": 64, "height": 48,
               "clips": [{"source": {"take": "unused-picture"}, "range": {"in": 0, "out": 96}}],
               "audio_tracks": self.tracks}
        if duck:
            cut["ducking"] = edit.DUCKING
        produce.write_json(self.cut, cut)

    def test_cut_measures_ducking_during_dialogue_without_writing(self):
        self.write_cut(duck=True)
        before = {file.name: (file.read_bytes(), file.stat().st_mtime_ns) for file in self.root.iterdir()}
        report = audio_check.measure(self.cut)
        self.assertEqual(report["basis"], "cut_mix_before_encoding")
        self.assertLess(report["true_peak_dbtp"], 0)
        self.assertLess(report["integrated_lufs"], -16)
        duck = report["ducking"]
        self.assertEqual(duck["status"], "measured")
        self.assertAlmostEqual(duck["dialogue"]["duration_s"], 2)
        self.assertAlmostEqual(duck["non_dialogue"]["duration_s"], 2)
        self.assertGreater(duck["music_difference_db"], 6)
        self.assertGreater(duck["relative_attenuation_db"], 6)
        self.assertEqual({file.name: (file.read_bytes(), file.stat().st_mtime_ns) for file in self.root.iterdir()},
                         before)
        self.write_cut(duck=False)
        baseline = audio_check.measure(self.cut)["ducking"]
        self.assertEqual(baseline["status"], "measured")
        self.assertAlmostEqual(baseline["music_difference_db"], 0, delta=0.2)
        self.assertAlmostEqual(baseline["relative_attenuation_db"], 0, delta=0.2)

    def test_decoded_mp4_and_optional_cut_have_separate_measurement_bases(self):
        master = self.root / "master.mp4"
        subprocess.run([str(produce.FFMPEG), "-v", "error", "-i", str(self.music), "-c:a", "aac", str(master)],
                       check=True, capture_output=True)
        with redirect_stdout(io.StringIO()) as output:
            code = main(["audio-check", str(master), "--lufs-min", "-24", "--lufs-max", "-20"])
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["schema"], "clapperboard-audio-check/1")
        self.assertEqual(report["basis"], "decoded_delivery")
        self.assertEqual(report["source_sha256"], produce.sha256(master))
        self.assertEqual(report["ducking"]["status"], "unavailable")
        self.assertAlmostEqual(report["integrated_lufs"], -21.8, delta=0.7)
        self.assertEqual(report["warnings"], [])
        self.write_cut(duck=True)
        related = audio_check.measure(master, cut=self.cut)
        self.assertEqual(related["integrated_lufs"], report["integrated_lufs"])
        self.assertGreater(related["ducking"]["relative_attenuation_db"], 6)

    def test_decoded_measure_retains_snapshot_when_source_changes_during_ffmpeg(self):
        baseline = audio_check.measure(self.music)
        real_tools = audio_check.tools

        def replace_source(command):
            self.music.write_bytes(b"replacement")
            return real_tools(command)

        with patch.object(audio_check, "tools", side_effect=replace_source):
            self.assertEqual(audio_check.measure(self.music), baseline)
        self.assertNotEqual(produce.sha256(self.music), baseline["source_sha256"])

    def video_mixes(self):
        master = self.root / "master.mp4"
        quiet = self.root / "quiet.mp4"
        for filters, path in (("volume=1", master), ("volume=0.1,adelay=500:all=1", quiet)):
            subprocess.run([str(produce.FFMPEG), "-v", "error", "-f", "lavfi", "-i",
                            "color=s=64x48:r=24:d=2", "-i", str(self.music), "-shortest",
                            "-c:v", "mpeg4", "-c:a", "aac", "-af", filters, str(path)],
                           check=True, capture_output=True)
        return master, quiet

    def test_decoded_measure_uses_captured_bytes_during_temporary_replacement(self):
        master, quiet = self.video_mixes()
        original = master.read_bytes()
        baseline = audio_check.measure(master)
        self.assertGreater(baseline["integrated_lufs"] - audio_check.measure(quiet)["integrated_lufs"], 15)
        real_tools = audio_check.tools

        def replace_during_decode(command):
            master.write_bytes(quiet.read_bytes())
            try:
                return real_tools(command)
            finally:
                master.write_bytes(original)

        with (patch.object(audio_check, "tools", side_effect=replace_during_decode),
              patch.object(produce, "sha256", wraps=produce.sha256) as digest):
            report = audio_check.measure(master)
        digest.assert_called_once()
        self.assertNotEqual(digest.call_args.args[0], master)
        self.assertEqual(report, baseline)
        self.assertEqual(report["source"], str(master))

    def test_cli_shares_a_single_video_snapshot_between_passes(self):
        master, quiet = self.video_mixes()
        self.write_cut(duck=True)
        args = ["audio-check", str(master), "--cut", str(self.cut), "--beat-frame", "12"]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(args), 0)
        baseline = json.loads(output.getvalue())
        self.assertEqual(baseline["source_sha256"], produce.sha256(master))
        self.assertEqual(output.getvalue().count('_sha256"'), 1)
        self.assertNotEqual(baseline["beat_offsets"]["beats"], audio_check.beat_offsets(quiet, [12])["beats"])
        real_beats = audio_check.beat_offsets

        def replace_before_beats(*args, **kwargs):
            master.write_bytes(quiet.read_bytes())
            return real_beats(*args, **kwargs)

        with (patch.object(audio_check, "beat_offsets", side_effect=replace_before_beats) as beats,
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(args), 0)
        beats.assert_called_once()
        self.assertEqual(json.loads(output.getvalue()), baseline)
        self.assertEqual(produce.sha256(master), produce.sha256(quiet))

    def test_cut_rejects_stale_audio_pin(self):
        self.write_cut(duck=True)
        self.voice.write_bytes(b"changed after cutting")
        with self.assertRaisesRegex(produce.ProduceError, "SHA-256"):
            audio_check.measure(self.cut)


if __name__ == "__main__":
    unittest.main()
