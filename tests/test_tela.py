import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import tela


class TelaPromptTest(unittest.TestCase):
    def test_native_frames_follow_h3_grid(self):
        self.assertEqual(tela.native_frames(48), 107)
        self.assertEqual((tela.native_frames(200) - 5) % 17, 0)
        with self.assertRaises(ValueError):
            tela.native_frames(400)

    def test_structured_sections_match_mode(self):
        fl = tela.h3_prompt("flf", scene="orbit", action="ship turns", frames=96)
        self.assertEqual(re.findall(r"^([a-z_]+):$", fl, re.M), list(tela.FL_FIELDS))
        self.assertIn("<Picture 2>", fl)
        ref = tela.h3_prompt("ref", action="walks", references=[("identity", "a pilot"), ("setting", "a hangar")])
        self.assertEqual(re.findall(r"^([a-z_]+):$", ref, re.M), list(tela.REF_FIELDS))
        with self.assertRaises(ValueError):
            tela.h3_prompt("ref", action="x", references=[("face", "y")])

    def test_command_requires_mode_inputs(self):
        with self.assertRaises(ValueError):
            tela.command("i2v", "p", "out.mp4")
        argv = tela.command("flf", "p", "out.mp4", first="a.png", last="b.png", frames=97)
        self.assertIn("--last-frame", argv)

    def test_command_discovers_complete_tokenizer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "runtime/tela"
            models = root / "models"
            comfy = root / "comfy"
            incomplete = runtime / "qwen2-tokenizer"
            complete = comfy / "comfy/text_encoders/qwen25_tokenizer"
            for path in (incomplete, complete):
                path.mkdir(parents=True)
                (path / "vocab.json").write_text("{}", encoding="utf-8")
            (complete / "merges.txt").write_text("#version: 0.2", encoding="utf-8")
            with (patch.object(tela, "RUNTIME", runtime), patch.object(tela, "models_root", return_value=models),
                  patch("clapperboard.comfy_locate.configured", return_value=(comfy, root / "python.exe")),
                  patch("clapperboard.comfy_locate.DEFAULT_RUNTIME", root / "default-comfy")):
                argv = tela.command("t2v", "p", "out.mp4")
                idx = argv.index("--tokenizer")
                self.assertEqual(argv[idx + 1], str(complete.resolve()))
                (incomplete / "merges.txt").write_text("#version: 0.2", encoding="utf-8")
                argv = tela.command("t2v", "p", "out.mp4")
                self.assertEqual(argv[argv.index("--tokenizer") + 1], str(incomplete.resolve()))

    def test_command_preserves_explicit_tokenizer(self):
        for flags in (("--tokenizer", "custom"), ("--tokenizer=custom",)):
            with self.subTest(flags=flags), patch.object(tela, "tokenizer_path", side_effect=AssertionError):
                argv = tela.command("t2v", "p", "out.mp4", extra=iter(flags))
                self.assertEqual(argv[-len(flags):], list(flags))

    def test_conform_keeps_both_anchors(self):
        kept = tela.conform_indices(121, 48)
        self.assertEqual((kept[0], kept[-1], len(kept)), (0, 120, 48))
        self.assertEqual(tela.conform_indices(107, 48), list(range(48)))
        with self.assertRaises(ValueError):
            tela.conform_indices(50, 60)
        self.assertEqual(tela.conform_indices(121, 48, "head"), list(range(48)))
        self.assertEqual(tela.conform_indices(121, 48, "tail"), list(range(73, 121)))

    def test_dialogue_window_is_inline(self):
        prompt = tela.h3_prompt("i2v", action="the pilot speaks", dialogue="我們回家了")
        self.assertIn("<d>[zh] 我們回家了</d>", prompt)
        with self.assertRaises(ValueError):
            tela.h3_prompt("t2v", action="x", dialogue="a\nb")


    def test_large_stack_needs_explicit_opt_in(self):
        large = {"modes": {"t2v": {"available": True, "missing": [], "weights_gb": 80.0, "tier": "large"}}}
        with patch.object(tela, "status", return_value=large):
            with self.assertRaisesRegex(ValueError, "allow-large"):
                tela.render("t2v", "p", "out.mp4")

    def test_every_mode_weight_is_pinned_to_its_upstream_bytes(self):
        for mode in tela.MODES.values():
            for relative in (*mode["base"], mode["checkpoint"]):
                self.assertIn(relative, tela.MODE_WEIGHTS, relative)
        for relative, (url, checksum, size) in tela.MODE_WEIGHTS.items():
            self.assertTrue(url.startswith("https://huggingface.co/"), relative)
            self.assertRegex(checksum, r"^[0-9a-f]{64}$")
            self.assertGreater(size, 0)
            self.assertTrue(relative.endswith(".safetensors"))

    def test_fetch_weights_refuses_a_second_downloader(self):
        from clapperboard.produce import _lock_guard

        kept = b"kept"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diffusion_models").mkdir()
            (root / "diffusion_models/kept.safetensors").write_bytes(kept)
            pins = {"diffusion_models/kept.safetensors": (
                "https://example.invalid/kept", hashlib.sha256(kept).hexdigest(), len(kept))}
            with (patch.object(tela, "MODE_WEIGHTS", pins),
                  patch.object(tela, "models_root", return_value=root)):
                with (root / ".fetch-weights.guard").open("a+b") as guard:
                    _lock_guard(guard)
                    with self.assertRaisesRegex(ValueError, "只允許一個下載器"):
                        tela.fetch_weights()

    def test_fetch_weights_skips_verified_files_and_checks_new_ones(self):
        kept, fresh = b"kept", b"fresh bytes"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diffusion_models").mkdir(parents=True)
            (root / "diffusion_models/kept.safetensors").write_bytes(kept)
            pins = {
                "diffusion_models/kept.safetensors": (
                    "https://example.invalid/kept", hashlib.sha256(kept).hexdigest(), len(kept)),
                "vae/fresh.safetensors": (
                    "https://example.invalid/fresh", hashlib.sha256(fresh).hexdigest(), len(fresh)),
            }

            def fake_download(url, target, **kwargs):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(fresh)
                return target

            with (patch.object(tela, "MODE_WEIGHTS", pins),
                  patch.object(tela, "models_root", return_value=root),
                  patch("clapperboard.dependencies._download", side_effect=fake_download) as download):
                done = tela.fetch_weights()
        self.assertEqual(download.call_count, 1)
        self.assertEqual(done, {relative: checksum for relative, (_, checksum, _) in pins.items()})


if __name__ == "__main__":
    unittest.main()
