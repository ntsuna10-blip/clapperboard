import tempfile
from urllib.error import HTTPError
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import dependencies


class DependenciesTest(unittest.TestCase):
    def test_hardware_picks_wheels_not_newer_than_driver(self):
        result = type("R", (), {"stdout": "Product Name : NVIDIA GeForce RTX 5070\nCUDA Version : 12.8\n"})()
        with patch.object(dependencies.shutil, "which", return_value="nvidia-smi"), \
                patch.object(dependencies.subprocess, "run", return_value=result):
            hw = dependencies.hardware()
        self.assertEqual(hw["torch_indexes"], ["cu128", "cu126", "cpu"])
        with patch.object(dependencies.shutil, "which", return_value=None):
            self.assertEqual(dependencies.hardware()["torch_indexes"], ["cpu"])

    def test_hardware_reports_gpu_and_host_memory_without_engine(self):
        from types import SimpleNamespace

        responses = [
            SimpleNamespace(stdout="Product Name : RTX 5070\nCUDA Version : 12.9", returncode=0),
            SimpleNamespace(stdout="12227, 10923, 12.0\n", returncode=0),
        ]
        with (
            patch.object(dependencies, "physical_memory", return_value=(65536, 44100)),
            patch.object(dependencies.shutil, "which", return_value="nvidia-smi"),
            patch.object(dependencies.subprocess, "run", side_effect=responses) as run,
        ):
            actual = dependencies.hardware()
        self.assertEqual(
            (actual["vram_total_mib"], actual["vram_free_mib"], actual["compute_cap"]), (12227, 10923, "12.0")
        )
        self.assertEqual((actual["ram_total_mib"], actual["ram_free_mib"]), (65536, 44100))
        self.assertTrue(actual["blackwell"])
        self.assertEqual(actual["torch_indexes"], ["cu129", "cu128", "cu126", "cpu"])
        self.assertIn("--query-gpu=memory.total,memory.free,compute_cap", run.call_args.args[0])

    def test_root_refuses_retired_directories_without_probing_them(self):
        for path in ("D:/LS5/models", "D:/OTHER/models", "D:/OTHER/models/child"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "Unsupported model root"):
                dependencies.safe_model_path(Path(path))

    def test_ltx_prefers_installed_conv_or_reports_gated_fallback(self):
        hardware = {"vram_total_mib": 12227, "ram_total_mib": 65536}
        pins = {
            key: pin | {"size": 1}
            for key, pin in dependencies.UPSTREAM_PINS.items()
            if key[0] == "ltx25"
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_evidence_for", return_value=[]),
            patch("clapperboard.visual.check_model_source") as source_guard,
            patch.dict(dependencies.UPSTREAM_PINS, pins),
        ):
            root = Path(tmp)
            shared = root / "shared"
            comfy = root / "comfy/models"
            options = dependencies.candidate_slots(dependencies.LTX)
            for slot in ("unet", "clip", "audio_vae", "video_vae"):
                path = (comfy if slot == "audio_vae" else shared) / options[slot][-1]["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")
            kwargs = {"preferred": "ltx-2.5-22b-distilled", "hw": hardware, "_roots": [shared, comfy]}
            with patch.object(dependencies, "_token", return_value=None):
                fallback = dependencies.resolve("video_flf", **kwargs)
            self.assertEqual(fallback["runtime_flags"]["decoder"], "VAEDecodeTiled")
            self.assertEqual(fallback["interventions"][0]["reason"], "needs_hf_token")
            self.assertTrue(fallback["ready"])
            self.assertTrue(Path(fallback["files"]["audio_vae"]).is_relative_to(comfy))
            self.assertTrue(source_guard.called)
            with (
                patch.object(dependencies, "_token", return_value="dummy-token"),
                patch.object(
                    dependencies,
                    "_download_file",
                    side_effect=HTTPError("https://huggingface.co", 401, "gated", {}, None),
                ),
            ):
                waiting = dependencies.resolve("video_flf", accept_license=True, **kwargs)
                self.assertTrue(waiting["ready"])
                self.assertEqual(waiting["runtime_flags"]["vae_mode"], "tiled_diffusion")
                denied = dependencies.ensure("video_flf", accept_license=True, **kwargs)
            self.assertTrue(denied["ready"])
            self.assertEqual(denied["interventions"][0]["reason"], "gated_access_denied")
            self.assertEqual(denied["runtime_flags"]["vae_mode"], "tiled_diffusion")
            conv = shared / options["video_vae"][0]["path"]
            conv.write_bytes(b"x")
            selected = dependencies.resolve("video_flf", **kwargs)
            self.assertEqual(selected["runtime_flags"]["vae_mode"], "conv")
            self.assertEqual(selected["interventions"], [])

    def test_upstream_pins_keep_identically_named_vae_sources_separate(self):
        klein, flux3 = dependencies.IMAGE[:2]
        apache = dependencies.candidate_slots(klein)["vae"][0]
        gated = dependencies.candidate_slots(flux3)["vae"][0]
        self.assertEqual(apache["path"], gated["path"])
        self.assertNotEqual(apache["repository"], gated["repository"])
        self.assertRegex(apache["sha256"], r"^[a-f0-9]{64}$")
        self.assertIsNone(gated["sha256"])
        self.assertTrue(gated["gated"])
        conv, tiled = dependencies.candidate_slots(dependencies.LTX)["video_vae"]
        self.assertEqual(conv["size"], 1452269922)
        self.assertEqual(tiled["size"], 1472223346)
        self.assertEqual(
            conv["url"],
            "https://huggingface.co/Lightricks/LTX-2.5/resolve/"
            "69ecadd4932572caf956135d41cbcdbd697aa442/vae/ltx-2.5-video-vae-conv-bf16.safetensors",
        )
        self.assertEqual(conv["sha256"], "685b06ee3d9b2039647698fc4ea33175112462fc374e2777312c907897dfce8d")
        self.assertTrue(conv["gated"])
        self.assertFalse(conv["lfs"])
        self.assertEqual(conv["pin_status"], "GATED_AUTHORIZED_ARTIFACT")

    def test_flux3_can_use_the_distinct_local_vae_without_downloading(self):
        pins = {
            key: pin | {"size": 1} if key[1] != "vae/flux2-vae.safetensors" else pin
            for key, pin in dependencies.UPSTREAM_PINS.items()
            if key[0] == "flux3"
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(dependencies.UPSTREAM_PINS, pins),
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_evidence_for", return_value=[]),
            patch.object(dependencies, "_download_file") as download,
            patch("clapperboard.visual.check_model_source"),
        ):
            root = Path(tmp)
            for slot in ("unet", "clip", "vae"):
                path = root / dependencies.candidate_slots(dependencies.IMAGE[1])[slot][0]["path"]
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"fixture" if slot == "vae" else b"x")
            with patch.object(Path, "stat", autospec=True, side_effect=self._fixture_stat(Path.stat, path)):
                r = dependencies.ensure("image_edit", preferred="flux3-klein-distilled", hw={}, _roots=[root])
            self.assertTrue(r["ready"])
            self.assertEqual(r["model_artifacts"]["vae"]["size"], 336213556)
            self.assertEqual(r["model_artifacts"]["vae"]["source"], "local_variant")
            download.assert_not_called()

    def test_flux2_can_use_the_distinct_local_vae_without_downloading(self):
        pins = {key: pin | {"size": 1} for key, pin in dependencies.UPSTREAM_PINS.items()
                if key[0] == "flux2" and key[1] != "vae/flux2-vae.safetensors"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(dependencies.UPSTREAM_PINS, pins),
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_evidence_for", return_value=[]),
            patch.object(dependencies, "_download_file") as download,
            patch("clapperboard.visual.check_model_source"),
        ):
            root = Path(tmp)
            slots = dependencies.candidate_slots(dependencies.IMAGE[0])
            for slot in ("unet", "clip", "vae"):
                path = root / slots[slot][0]["path"]
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"x")
            with patch.object(Path, "stat", autospec=True, side_effect=self._fixture_stat(Path.stat, path)):
                r = dependencies.resolve("image_edit", preferred="flux2-klein-4b", hw={}, _roots=[root])
            self.assertTrue(r["ready"])
            self.assertEqual(r["model_artifacts"]["vae"]["source"], "local_variant")
            self.assertEqual(r["model_artifacts"]["vae"]["size"], 336213556)
            self.assertNotIn("expected_sha256", r["model_artifacts"]["vae"])
            self.assertEqual(r["model_artifacts"]["vae"]["license_status"], "UNRESOLVED")
            download.assert_not_called()

    def test_wave2_defaults_precede_evidence_rank_and_keep_explicit_choice(self):
        defaults = {
            "video_upscale": ("relayvsr-2x", "lanczos"),
            "image_edit": ("flux2-klein-4b", "flux3-klein-distilled"),
            "keyframe_render": ("flux2-klein-4b", "flux3-klein-distilled"),
            "video_flf": ("wan2.2-14b-flf", "ltx-2.5-22b-distilled"),
        }

        def evaluate(candidate, *args, **kwargs):
            identifier = candidate["id"]
            return {"id": identifier, "ready": True, "cost": {"paid": candidate["paid"]},
                    "blockers": [], "interventions": [], "runtime_flags": {},
                    "quality": {"verified_evidence": [1] if identifier not in preferred else [],
                                "rank": candidate["quality_rank"]}}

        preferred = {row[0] for row in defaults.values()}
        with patch.object(dependencies, "_evaluate", side_effect=evaluate):
            for capability, (default, explicit) in defaults.items():
                with self.subTest(capability=capability):
                    self.assertEqual(dependencies.resolve(capability, hw={}, _roots=[])["id"], default)
                    self.assertEqual(dependencies.resolve(capability, hw={}, _roots=[], preferred=explicit)["id"],
                                     explicit)

    @staticmethod
    def _fixture_stat(stat, vae):
        from types import SimpleNamespace

        def measured(path, *args, **kwargs):
            result = stat(path, *args, **kwargs)
            if path == vae:
                return SimpleNamespace(st_mode=result.st_mode, st_size=336213556)
            return result

        return measured

    def test_unresolved_foley_component_license_blocks_download_with_consent(self):
        with (
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_download_file") as download,
        ):
            result = dependencies.ensure("audio_foley", preferred="hunyuanvideo-foley-xl",
                                         accept_license=True, hw={}, _roots=[])
        self.assertFalse(result["ready"])
        self.assertEqual(
            {item["slot"] for item in result["blockers"] if item["code"] == "component_license_unresolved"},
            {"sync", "vae"},
        )
        self.assertEqual(result["model_pins"]["sync"][0]["pin_status"], "UNRESOLVED_COMPONENT_LICENSE")
        download.assert_not_called()

    def test_missing_pinned_stack_obeys_capacity_before_downloading(self):
        model = {"path": "a.bin", "size": dependencies.REGULAR_WEIGHTS + 1}
        candidate = dependencies._candidate(
            "mock", "offline", "MIT", "https://example.invalid", {"model": model}
        )
        with (
            patch.dict(dependencies.CAPABILITIES, {"mock": (candidate,)}),
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_download_file") as transfer,
        ):
            result = dependencies.ensure("mock", accept_license=True, hw={}, _roots=[])
        self.assertFalse(result["ready"])
        self.assertIn("requires_allow_large", {entry["code"] for entry in result["interventions"]})
        transfer.assert_not_called()

    def test_qwen_research_candidate_requires_noncommercial_evaluation_consent(self):
        with patch.object(dependencies, "_runtime_missing", return_value=[]):
            result = dependencies.resolve(
                "image_edit", preferred="qwen-image-2.1-turbo", hw={}, _roots=[],
            )
        self.assertEqual(result["license"]["commercial_gate"], "TEST_ONLY")
        self.assertIn("test_only_noncommercial", {item["code"] for item in result["blockers"]})

    def test_large_stack_reserves_ram_and_paid_does_not_silently_run(self):
        candidate = dependencies._candidate("mock", "offline", "MIT", "https://example.invalid", {"model": "a.bin"})
        with (
            patch.dict(dependencies.CAPABILITIES, {"mock": (candidate, dependencies.CLOUD)}),
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_evidence_for", return_value=[]),
            patch.object(dependencies, "_model_file", return_value=(Path("a.bin"), 64 * 10**9 + 1)),
        ):
            options = {"hw": {"ram_total_mib": 65536}, "_roots": [], "preferred": "mock"}
            self.assertFalse(dependencies.resolve("mock", **options)["ready"])
            approved = dependencies.resolve("mock", allow_large=True, **options)
            self.assertEqual(approved["runtime_flags"]["ram_mib"], 32768)
            self.assertEqual(
                {key for key in ("hardware", "compatibility", "license", "quality", "cost") if key in approved},
                {"hardware", "compatibility", "license", "quality", "cost"},
            )
            paid = dependencies.resolve("mock", hw={}, _roots=[], preferred="comfy-cloud")
            self.assertFalse(paid["ready"])
            self.assertEqual(paid["interventions"][0]["code"], "paid_confirmation_required")

    def test_paid_requires_existing_work_budget_even_with_allow_paid(self):
        fixture = {"work_id": "fixture"}
        with (
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch("clapperboard.external_budget.require", return_value={}) as budget,
        ):
            blocked = dependencies.resolve("director_llm", preferred="deepseek", allow_paid=True, hw={}, _roots=[])
            self.assertFalse(blocked["ready"])
            budget.assert_not_called()
            enabled = dependencies.resolve("director_llm", preferred="deepseek", allow_paid=True, hw={},
                                           _roots=[], _spec=fixture)
            budget.assert_called_once_with(fixture, "deepseek")
            self.assertEqual(enabled["cost"], {"paid": True, "authorized": True})
            self.assertTrue(enabled["ready"])

    def test_ensure_verifies_missing_weights_before_installing(self):
        from hashlib import sha256

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(dependencies, "_runtime_missing", return_value=[]),
            patch.object(dependencies, "_evidence_for", return_value=[]),
            patch("clapperboard.visual.check_model_source") as guard,
        ):
            root = Path(tmp)
            weight = b"pinned"
            model = {
                "path": "a.safetensors",
                "url": "https://huggingface.co/demo/pinned",
                "sha256": sha256(weight).hexdigest(),
                "size": len(weight),
            }
            candidate = dependencies._candidate(
                "mock", "offline", "MIT", "https://example.invalid", {"unet": model, "clip": "ready.bin"}
            )
            (root / "ready.bin").write_bytes(b"existing")

            def fake_download(url, path):
                path.write_bytes(payload)

            with (
                patch.dict(dependencies.CAPABILITIES, {"mock": (candidate,)}),
                patch.object(dependencies, "_download", side_effect=fake_download) as transfer,
            ):
                blocked = dependencies.ensure("mock", hw={}, _roots=[root])
                self.assertFalse(blocked["ready"])
                transfer.assert_not_called()
                for payload in (weight + b"x", b"x" * len(weight)):
                    rejected = dependencies.ensure("mock", accept_license=True, hw={}, _roots=[root])
                    self.assertFalse(rejected["ready"])
                    self.assertFalse((root / "a.safetensors").exists())
                    guard.assert_not_called()
                payload = weight
                result = dependencies.ensure("mock", accept_license=True, hw={}, _roots=[root])
                self.assertTrue(result["ready"])
                self.assertEqual(transfer.call_count, 3)
                self.assertEqual((root / "a.safetensors").read_bytes(), weight)
                self.assertEqual((root / "ready.bin").read_bytes(), b"existing")
                self.assertTrue(guard.called)

    def test_install_refuses_when_comfyui_already_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            comfy = Path(tmp)
            (comfy / "main.py").write_text("", encoding="utf-8")
            python = comfy / "python.exe"
            python.write_bytes(b"")
            with patch.object(dependencies.comfy_locate, "configured", return_value=(comfy, python)):
                with self.assertRaisesRegex(ValueError, "已有可用"):
                    dependencies.install_comfyui()

    def test_manual_path_requires_comfyui_and_rejects_ls5(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "main.py"):
                dependencies.set_comfyui(tmp)
        with patch.object(dependencies.comfy_locate, "_excluded", return_value=True), \
                tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "main.py").write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "LS5"):
                dependencies.set_comfyui(tmp)

    def test_pinned_models_have_license_and_checksums(self):
        for model in dependencies.pinned_models().values():
            self.assertRegex(model["sha256"], "^[0-9a-f]{64}$")
            self.assertRegex(model["license_sha256"], "^[0-9a-f]{64}$")
            self.assertTrue(model["url"].startswith("https://huggingface.co/"))


if __name__ == "__main__":
    unittest.main()
