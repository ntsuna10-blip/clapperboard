import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from clapperboard import produce, sound


class TestSound(unittest.TestCase):
    def test_failed_guard_open_and_busy_gpu_have_distinct_receipt_states(self):
        from clapperboard import visual

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = {"locked": {"frames": 120, "fps": 24}, "production": {"scene_plan": "plan.json"}}
            produce.write_json(root / "plan.json", {
                "total_frames": 120, "fps": 24,
                "audio_cues": [{"frame": 0, "kind": "music", "note": "piano"}],
            })
            runtime = root / "runtime"
            with patch.object(sound.work, "ROOT", root), patch.object(sound.work, "manifest", return_value=spec), \
                    patch.object(sound.work, "manifest_path", return_value=root / "work.json"), \
                    patch.object(visual, "RUNTIME", runtime):
                with self.assertRaises(FileNotFoundError):
                    sound.run_score("film", "missing", 1, 0)
                self.assertEqual(sound.receipt("film", "missing")["status"], "FAILED")
                runtime.mkdir()
                with (runtime / ".clapperboard-gpu.guard").open("a+b") as guard:
                    produce._lock_guard(guard)
                    with self.assertRaises(sound.GPUQueueTimeout) as raised:
                        sound.run_score("film", "busy", 1, 0)
                    self.assertEqual(raised.exception.reason, "busy")
                record = sound.receipt("film", "busy")
                self.assertEqual(record["status"], "QUEUED")
                self.assertEqual(record["resources"]["reason"], "busy")
                self.assertGreaterEqual(record["resources"]["wait_s"], 0)

    def test_adopted_cues_keep_frames_and_artistic_notes(self):
        cues = [
            {"frame": 0, "kind": "ambience", "note": "soft water"},
            {"frame": 20, "kind": "silence", "note": "hold breath"},
            {"frame": 80, "kind": "music_hit", "note": "one low tone"},
        ]
        prompt = sound.score_prompt(cues, 120, 24)
        self.assertIn("0.000s (ambience): soft water", prompt)
        self.assertIn("0.833s (silence): hold breath", prompt)
        self.assertIn("3.333s (music_hit): one low tone", prompt)
        with self.assertRaisesRegex(ValueError, "music or ambience"):
            sound.score_prompt(cues[1:2], 120, 24)

    def test_generated_track_requires_matching_timing_intent_and_hash(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            score = root / "score.wav"
            score.write_bytes(b"fixture")
            cues = [{"frame": 0, "kind": "music", "note": "piano"}]
            record = {"schema": sound.SCHEMA, "work": "test", "run": "score",
                      "status": "OUTPUT_PRODUCED", "frames": 120, "fps": 24, "cues": cues,
                      "output": {"sha256": produce.sha256(score)}}
            produce.write_json(root / "receipt.json", record)
            with patch.object(sound, "directory", return_value=root):
                self.assertEqual(sound.pinned_track("test", "score", 120, 24, cues)[0], score)
                with self.assertRaisesRegex(ValueError, "frame lock"):
                    sound.pinned_track("test", "score", 121, 24, cues)
                with self.assertRaisesRegex(ValueError, "audio intent"):
                    sound.pinned_track("test", "score", 120, 24, [])
                score.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "changed"):
                    sound.pinned_track("test", "score", 120, 24, cues)

class TestDeliveryMix(unittest.TestCase):
    def test_mix_preserves_picture_verifies_decode_and_pins_output(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / "source.mp4"
            wav = root / "score.wav"
            video.write_bytes(b"video")
            wav.write_bytes(b"audio")
            stream = {"width": 320, "height": 180, "codec_name": "h264", "nb_read_frames": "24"}

            def transcode(argv, **kwargs):
                if argv[-1].endswith(".mp4"):
                    Path(argv[-1]).write_bytes(b"muxed")
                return SimpleNamespace(returncode=0)

            with (
                patch("clapperboard.upscale._video_probe", return_value=stream),
                patch.object(sound.audio_check, "has_audio", return_value=True),
                patch.object(sound.audio_check, "measure", return_value={"integrated_lufs": -18.0}),
                patch.object(sound.subprocess, "run", side_effect=transcode) as proc,
            ):
                receipt = sound.mix_delivery(video, wav, root / "mix")
            self.assertEqual(receipt["frames"], 24)
            self.assertEqual(receipt["full_decode"], "PASS")
            self.assertIn("-xerror", proc.call_args.args[0])
            self.assertEqual(receipt["output"]["sha256"], produce.sha256(root / "mix/video.mp4"))
