import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import __main__ as entry
from clapperboard import ai_review, diagnose, tool_paths


def _listener():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    return srv, srv.getsockname()[1]


class TestDoctorProbes(unittest.TestCase):
    def test_optional_models_prefer_shared_bundles_and_keep_legacy_readable(self):
        from clapperboard import ace_step, dependencies, observed_worker, visual
        from clapperboard.produce import sha256

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runtime = root / "runtime"
            primary = root / "models"
            ace = runtime / "ace-step-1.5"
            run = root / "run"
            run.mkdir()

            def file(path, data=b"fixture"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                return path

            for relative in ace_step.RUNTIME_FILES:
                file(ace / relative)
            python = file(runtime / "observed-python/python.exe")
            weights = {"model/weights.safetensors": sha256(file(ace / "checkpoints/model/weights.safetensors"))}
            name = "sam2.1-hiera-tiny"
            legacy = runtime / "observed-models"
            relative = "sam2.1-hiera-tiny/model.safetensors"
            observed_weight = file(legacy / relative)
            manifest = json.dumps({"files": {observed_weight.name: sha256(observed_weight)}}).encode()
            pin = sha256(file(legacy / name / "provenance.json", manifest))

            with (patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(primary)}),
                  patch.object(visual, "RUNTIME", runtime / "comfy"),
                  patch.object(ace_step, "RUNTIME", ace),
                  patch.object(ace_step, "WEIGHTS", weights),
                  patch.object(observed_worker, "PINS", {name: pin})):
                self.assertEqual(dependencies.observed_runtime(visual.RUNTIME), (python, legacy))
                self.assertEqual(ace_step.checkpoint_root(), ace / "checkpoints")
                self.assertTrue(diagnose.probe_observed(verify_weights=True)["available"])
                self.assertFalse(primary.exists())
                shared_ace = primary / "ace-step"
                shared_observed = primary / "observed"
                shared_ace.mkdir(parents=True)
                self.assertEqual(ace_step.checkpoint_root(), ace / "checkpoints")
                file(shared_ace / next(iter(weights)))
                file(shared_observed / relative)
                file(shared_observed / name / "provenance.json", manifest)
                self.assertEqual(dependencies.observed_runtime(visual.RUNTIME), (python, shared_observed))
                self.assertEqual(ace_step.verify()["checkpoint_root"], str(shared_ace))
                self.assertEqual(Path(dependencies._ace_slots()["weight_0"]["root"]), shared_ace)
                self.assertTrue(diagnose.probe_sound(verify_weights=True)["available"])
                self.assertTrue(diagnose.probe_observed(verify_weights=True)["available"])
                plan = ace_step.plan({}, run, "generate", {"prompt": "fixture", "duration": 10, "seed": 1})
                self.assertEqual(plan["env"]["ACESTEP_CHECKPOINTS_DIR"], str(shared_ace))
                self.assertIn(shared_ace.as_posix(), (run / "cue.toml").read_text(encoding="utf-8"))
                file(shared_ace / next(iter(weights)), b"tampered")
                file(shared_observed / relative, b"tampered")
                self.assertFalse(diagnose.probe_sound(verify_weights=True)["available"])
                self.assertFalse(diagnose.probe_observed(verify_weights=True)["available"])

    def test_paths_use_checkout_defaults_and_explicit_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            tools = root / "config/tools.json"
            tools.write_text('{"models":"my-models","blender":"tools/blender.exe"}', encoding="utf-8")
            with patch.dict(os.environ, clear=True):
                self.assertEqual(tool_paths.models_root(tools, root), root / "my-models")
                self.assertEqual(tool_paths.blender_path(tools, root), root / "tools/blender.exe")
                with patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(root / "other"),
                                             "CLAPPERBOARD_BLENDER": str(root / "portable.exe")}):
                    self.assertEqual(tool_paths.models_root(tools, root), root / "other")
                    self.assertEqual(ai_review.default_model_path(tools, root),
                                     root / "other" / ai_review.MODEL_RELATIVE_PATH)
                    self.assertEqual(tool_paths.blender_path(tools, root), root / "portable.exe")
                (root / "config/tools.local.json").write_text('{"models":"local-models"}', encoding="utf-8")
                self.assertEqual(tool_paths.models_root(tools, root), root / "local-models")
                self.assertEqual(tool_paths.blender_path(tools, root), root / "tools/blender.exe")

    def test_test_runs_do_not_read_the_machine_local_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config/tools.json"
            config.parent.mkdir()
            config.write_text('{"models":"tracked-models"}', encoding="utf-8")
            local = config.with_name("tools.local.json")
            local.write_text('{"local_qwen4_provider":"local-qwen4-strata"}', encoding="utf-8")
            stand_in = root / "test-settings.json"
            stand_in.write_text('{"models":"test-models"}', encoding="utf-8")
            with (patch.dict(os.environ, clear=True),
                  patch.object(tool_paths, "DEFAULT_CONFIG", config)):
                with patch.object(tool_paths, "_in_test_run", return_value=True):
                    self.assertIsNone(tool_paths._local_settings(config))
                    self.assertEqual(tool_paths.settings(config), {"models": "tracked-models"})
                with patch.object(tool_paths, "_in_test_run", return_value=False):
                    self.assertEqual(tool_paths._local_settings(config), local)
                with patch.dict(os.environ, {tool_paths.TEST_SETTINGS_ENV: str(stand_in)}):
                    self.assertEqual(tool_paths.settings(config), {"models": "test-models"})

    def test_weight_checks_verify_known_hash_and_do_not_claim_unpinned_weight_is_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = root / ai_review.MODEL_RELATIVE_PATH
            model.parent.mkdir(parents=True)
            model.write_bytes(b"weights")
            image_weight = root / "diffusion_models/local-unpinned.safetensors"
            image_weight.parent.mkdir()
            image_weight.write_bytes(b"untrusted baseline")
            with (patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(root)}),
                  patch.object(ai_review, "DEFAULT_MODEL_SHA256", ai_review.sha256(model)),
                  patch.object(ai_review, "DEFAULT_MODEL_SIZE", model.stat().st_size),
                  patch.dict("clapperboard.visual.MODEL_FILES", {"unet_name": "diffusion_models/local-unpinned.safetensors"}),
                  patch("clapperboard.comfy_locate.configured", return_value=(root / "unused-comfy", root / "python")),
                  patch("clapperboard.ace_step.RUNTIME", root / "unused-ace")):
                cheap = diagnose.probe_models(verify_hash=False)
                verified = diagnose.probe_models(verify_hash=True)
                model.write_bytes(b"tamper!")
                tampered = diagnose.probe_models(verify_hash=True)
            basalt = ai_review.MODEL_RELATIVE_PATH.as_posix()
            self.assertEqual(cheap["weights"][basalt]["sha256_status"], "not_checked")
            self.assertEqual(verified["weights"][basalt]["sha256_status"], "verified")
            self.assertEqual(tampered["weights"][basalt]["sha256_status"], "mismatch")
            self.assertFalse(tampered["profiles"]["basalt"]["available"])
            self.assertEqual(verified["weights"][image_weight.relative_to(root).as_posix()]["sha256_status"],
                             "computed_unpinned")
            self.assertFalse(verified["profiles"]["krea2"]["available"])

    def test_doctor_accepts_the_same_local_variant_as_the_resolver(self):
        from clapperboard import dependencies

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            comfy = root / "comfy"
            comfy.mkdir()
            (comfy / "main.py").write_text("", encoding="utf-8")
            python = root / "python"
            python.write_bytes(b"")
            weight = root / "diffusion_models/variant.safetensors"
            weight.parent.mkdir(parents=True)
            weight.write_bytes(b"variant!!")
            candidate = dependencies._candidate(
                "probe-local-variant", "comfyui", "test", "https://example.invalid",
                lambda: {"unet": [
                    {"path": "diffusion_models/variant.safetensors", "size": 8, "sha256": "0" * 64},
                    {"path": "diffusion_models/variant.safetensors", "size": 9, "local_only": True,
                     "license_status": "UNRESOLVED"},
                ]})
            capabilities = {**dependencies.CAPABILITIES, "probe_local": (candidate,)}
            hw = {"vram_total_mib": 99999, "ram_total_mib": 99999}
            with (patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(root)}),
                  patch.object(dependencies, "CAPABILITIES", capabilities),
                  patch("clapperboard.comfy_locate.configured", return_value=(comfy, python)),
                  patch("clapperboard.ace_step.RUNTIME", root / "ace")):
                doctor = diagnose.probe_models(verify_hash=True, hw=hw)
                resolved = dependencies.resolve("probe_local", hw=hw, _check_sources=False)
            entry = doctor["weights"]["diffusion_models/variant.safetensors"]
            self.assertTrue(resolved["ready"])
            self.assertEqual(doctor["profiles"]["probe-local-variant"]["available"], resolved["ready"])
            self.assertEqual(doctor["capabilities"]["probe_local"]["status"], "READY")
            self.assertEqual(entry["source"], "local_variant")
            self.assertIsNone(entry["expected_sha256"])
            self.assertEqual(entry["sha256_status"], "computed_unpinned")
            self.assertEqual(entry["license_status"], "UNRESOLVED")
            self.assertEqual(resolved["files"]["unet"], str(weight))
            self.assertEqual(resolved["model_artifacts"]["unet"]["source"], "local_variant")

    def test_probe_models_accepts_flux2_local_variant_and_rejects_unknown_size(self):
        import hashlib
        from types import SimpleNamespace
        from clapperboard import dependencies

        payload = b"x"
        x_sha = hashlib.sha256(payload).hexdigest()
        pins = {
            key: (
                pin | {"size": len(payload), "sha256": x_sha if pin.get("sha256") else None}
                if key[0] in ("flux2", "flux3") and key[1] != "vae/flux2-vae.safetensors"
                else pin
            )
            for key, pin in dependencies.UPSTREAM_PINS.items()
        }
        with (tempfile.TemporaryDirectory() as tmp,
              patch.dict(dependencies.UPSTREAM_PINS, pins),
              patch.object(dependencies, "_evidence_for", return_value=[]),
              patch("clapperboard.visual.check_model_source")):
            root = Path(tmp)
            comfy = root / "comfy"
            comfy.mkdir()
            (comfy / "main.py").write_text("", encoding="utf-8")
            python = root / "python.exe"
            python.write_bytes(b"")
            for cid in ("flux2-klein-4b", "flux3-klein-distilled"):
                cand = next(c for c in dependencies.CAPABILITIES["image_edit"] if c["id"] == cid)
                for slot, alts in dependencies.candidate_slots(cand).items():
                    if all(a.get("optional") for a in alts):
                        continue
                    target = root / alts[0]["path"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(payload)
            vae_path = root / "vae/flux2-vae.safetensors"
            orig_stat = Path.stat

            def variant_stat(path, *args, **kwargs):
                st = orig_stat(path, *args, **kwargs)
                if path == vae_path:
                    return SimpleNamespace(st_mode=st.st_mode, st_size=336213556)
                return st

            hw = {"vram_total_mib": 12227, "ram_total_mib": 65536}
            with (patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(root)}),
                  patch("clapperboard.comfy_locate.configured", return_value=(comfy, python)),
                  patch("clapperboard.ace_step.RUNTIME", root / "ace")):
                with patch.object(Path, "stat", autospec=True, side_effect=variant_stat):
                    cheap = diagnose.probe_models(verify_hash=False, hw=hw)
                    verified = diagnose.probe_models(verify_hash=True, hw=hw)
                for report in (cheap, verified):
                    for key in ("flux_klein", "flux2-klein-4b", "flux3-klein-distilled"):
                        self.assertTrue(report["profiles"][key]["available"], key)
                        self.assertEqual(report["profiles"][key]["status"], "READY", key)
                        self.assertEqual(report["profiles"][key]["missing_or_invalid"], [], key)
                vae_entry = verified["weights"]["vae/flux2-vae.safetensors"]
                self.assertTrue(vae_entry["available"])
                self.assertEqual(vae_entry["source"], "local_variant")
                self.assertEqual(vae_entry["license_status"], "UNRESOLVED")
                self.assertEqual(vae_entry["sha256_status"], "computed_unpinned")

                wrong_doctor = diagnose.probe_models(verify_hash=False, hw=hw)
                wrong_resolved = dependencies.resolve(
                    "image_edit", preferred="flux2-klein-4b", hw=hw, _roots=[root], _check_sources=False,
                )
            self.assertFalse(wrong_resolved["ready"])
            self.assertFalse(wrong_doctor["profiles"]["flux_klein"]["available"])
            self.assertEqual(wrong_doctor["profiles"]["flux_klein"]["status"], "BLOCKED")
            self.assertIn("vae/flux2-vae.safetensors", wrong_doctor["profiles"]["flux_klein"]["missing_or_invalid"])
            self.assertEqual(
                wrong_doctor["profiles"]["flux2-klein-4b"]["missing_or_invalid"],
                list(wrong_resolved["missing"].values()),
            )

    def test_doctor_studio_cli_and_capability_index_share_resolver_authority(self):
        import hashlib
        from types import SimpleNamespace
        from clapperboard import dependencies, operational_knowledge, studio_api, workflow_commands

        payload = b"x"
        x_sha = hashlib.sha256(payload).hexdigest()
        pins = {
            key: (
                pin | {"size": len(payload), "sha256": x_sha if pin.get("sha256") else None}
                if key[0] in ("flux2", "flux3", "qwen21") and key[1] != "vae/flux2-vae.safetensors"
                else pin
            )
            for key, pin in dependencies.UPSTREAM_PINS.items()
        }
        with (tempfile.TemporaryDirectory() as tmp,
              patch.dict(dependencies.UPSTREAM_PINS, pins),
              patch.object(dependencies, "_evidence_for", return_value=[]),
              patch("clapperboard.visual.check_model_source")):
            root = Path(tmp)
            comfy = root / "comfy"
            comfy.mkdir()
            (comfy / "main.py").write_text("", encoding="utf-8")
            python = root / "python.exe"
            python.write_bytes(b"")
            for cid in ("flux2-klein-4b", "flux3-klein-distilled", "qwen-image-2.1-turbo"):
                cand = next(c for c in dependencies.CAPABILITIES["image_edit"] if c["id"] == cid)
                for alts in dependencies.candidate_slots(cand).values():
                    if all(a.get("optional") for a in alts):
                        continue
                    target = root / alts[0]["path"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(payload)
            vae_path = root / "vae/flux2-vae.safetensors"
            orig_stat = Path.stat

            def variant_stat(path, *args, **kwargs):
                st = orig_stat(path, *args, **kwargs)
                if path == vae_path:
                    return SimpleNamespace(st_mode=st.st_mode, st_size=336213556)
                return st

            hw = {"gpu": "RTX 5070", "cuda": "13.0", "vram_total_mib": 12227, "ram_total_mib": 65536,
                  "torch_indexes": ["cu130"]}
            tela_stub = {"installed": False, "version": "v0.4.11", "binary": "tela.exe", "license": "Tela",
                         "license_url": "https://example.invalid", "modes": {}}
            cap_out = io.StringIO()
            with (patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(root)}),
                  patch.object(dependencies, "hardware", return_value=hw),
                  patch("clapperboard.comfy_locate.configured", return_value=(comfy, python)),
                  patch("clapperboard.comfy_locate.locate", return_value=[]),
                  patch("clapperboard.tela.status", return_value=tela_stub),
                  patch("clapperboard.ace_step.RUNTIME", root / "ace"),
                  patch.object(Path, "stat", autospec=True, side_effect=variant_stat)):
                resolved = {
                    cid: dependencies.resolve("image_edit", preferred=cid, hw=hw, _roots=[root], _check_sources=False)
                    for cid in ("flux2-klein-4b", "flux3-klein-distilled", "qwen-image-2.1-turbo")
                }
                doctor = diagnose.probe_models(hw=hw)
                dep_status = dependencies.status()
                setup = studio_api.setup_payload()
                cli_routes = workflow_commands.resolved_routes("image_edit", hw=hw, _roots=[root])["image_edit"]
                with contextlib.redirect_stdout(cap_out):
                    operational_knowledge.main("capability", ["show", "workflow-wave2-image"])
            cap_record = json.loads(cap_out.getvalue())

            self.assertEqual(doctor["capabilities"]["image_edit"]["id"], "flux2-klein-4b")
            self.assertEqual(doctor["capabilities"]["image_edit"]["status"], "READY")
            self.assertEqual(dep_status["profiles"], doctor["profiles"])
            self.assertEqual(dep_status["capabilities"], doctor["capabilities"])
            for cid, res in resolved.items():
                self.assertEqual(doctor["profiles"][cid]["available"], res["ready"], cid)
                self.assertEqual(cap_record["resolver"][cid]["ready"], res["ready"], cid)
                route = next(r for r in cli_routes if r["id"] == cid)
                self.assertEqual(route["resolver"]["ready"], res["ready"], cid)
            self.assertEqual(doctor["profiles"]["flux_klein"]["available"], resolved["flux2-klein-4b"]["ready"])
            self.assertEqual(doctor["profiles"]["qwen-image-2.1-turbo"]["missing_or_invalid"], [])
            self.assertIn("test_only_noncommercial",
                          [b["code"] for b in doctor["profiles"]["qwen-image-2.1-turbo"]["blockers"]])
            self.assertEqual(setup["capabilities"]["image_edit"]["id"], "flux2-klein-4b")
            self.assertEqual(setup["capabilities"]["image_edit"]["status_label"], "就緒（含本機異版）")
            self.assertEqual(setup["profiles"]["flux2-klein-4b"]["status_label"], "齊全（含本機異版）")
            self.assertNotIn("缺 0 個權重", json.dumps(setup, ensure_ascii=False))

    def test_comfyui_checks_the_runtime_files_without_launching(self):
        from clapperboard import visual

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            comfy = root / "ComfyUI"
            comfy.mkdir()
            python = root / "python.exe"
            with patch.multiple(visual, RUNTIME=comfy, DEFAULT_PYTHON=python):
                self.assertFalse(diagnose.probe_comfyui()["available"])
                python.touch()
                (comfy / "main.py").touch()
                self.assertTrue(diagnose.probe_comfyui()["available"])

    def test_ffmpeg_reports_missing_binaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = diagnose.probe_ffmpeg(Path(tmp))
            self.assertFalse(res["available"])
            self.assertEqual(res["missing"], ["ffmpeg", "ffprobe"])

    def test_ffmpeg_complete_from_environment_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            ffdir = Path(tmp)
            for name in ("ffmpeg", "ffprobe"):
                diagnose._binary(ffdir, name).write_bytes(b"fixture")
            with patch.dict(os.environ, {"CLAPPERBOARD_FFMPEG_DIR": str(ffdir)}), \
                    patch.object(diagnose, "_version", return_value=(True, "ffmpeg version fixture", None)):
                res = diagnose.probe_ffmpeg()
            self.assertTrue(res["available"])
            self.assertEqual(res["ffmpeg_version"], "ffmpeg version fixture")
            self.assertEqual(res["dir"], str(ffdir))

    def test_git_missing_and_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(diagnose.probe_git(root / "git.exe")["available"])
            git = root / "git.exe"
            git.write_bytes(b"fixture")
            with patch.object(diagnose, "_version", return_value=(True, "git version fixture", None)):
                res = diagnose.probe_git(git)
            self.assertTrue(res["available"])
            self.assertEqual(res["version"], "git version fixture")

    def test_runs_missing_is_ok_when_parent_is_writable(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = diagnose.probe_runs(Path(tmp) / "runs")
            self.assertTrue(res["available"])
            self.assertFalse(res["exists"])

    def test_runs_existing_is_writable(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "runs"
            runs.mkdir()
            res = diagnose.probe_runs(runs)
            self.assertTrue(res["available"])
            self.assertTrue(res["exists"])

    def test_runs_blocked_by_file_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_bytes(b"not a directory")
            res = diagnose.probe_runs(blocker / "runs")
            self.assertFalse(res["available"])
            self.assertFalse(res["exists"])

    def test_knowledge_index_missing_and_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "INDEX.md"
            self.assertFalse(diagnose.probe_knowledge(index)["available"])
            index.write_text("# index\n", encoding="utf8")
            self.assertTrue(diagnose.probe_knowledge(index)["available"])

    def test_model_endpoint_reachable_and_unreachable(self):
        srv, port = _listener()
        try:
            res = diagnose.probe_model_endpoint(f"http://127.0.0.1:{port}", timeout_s=1.0)
        finally:
            srv.close()
        self.assertTrue(res["available"])
        self.assertTrue(res["reachable"])

        res = diagnose.probe_model_endpoint("http://127.0.0.1:9", timeout_s=0.2)
        self.assertFalse(res["available"])
        self.assertFalse(res["reachable"])

    def test_model_endpoint_rejects_invalid_url(self):
        res = diagnose.probe_model_endpoint("file:///tmp/model", timeout_s=0.2)
        self.assertFalse(res["available"])
        self.assertFalse(res["reachable"])

    def test_unreachable_default_endpoint_reports_checked_startup_command(self):
        from clapperboard import ai_review

        startup = {"status": "READY", "blockers": [], "serve_cwd": "basalt-runtime",
                   "serve_command": ["python", "-B", "-E", "-m", "serve.server"]}
        with (patch.object(diagnose.socket, "create_connection", side_effect=ConnectionRefusedError),
              patch.object(ai_review, "preflight", return_value=startup) as preflight):
            res = diagnose.probe_model_endpoint(ai_review.DEFAULT_BASALT_ENDPOINT)
        preflight.assert_called_once_with(basalt_dir=diagnose.ROOT / "runtime" / "basalt-640211b")
        self.assertFalse(res["reachable"])
        self.assertEqual(res["basalt_preflight"], {"status": "READY", "blockers": []})
        self.assertEqual(res["serve_command"], startup["serve_command"])
        self.assertEqual(res["serve_cwd"], startup["serve_cwd"])


class TestOptionalInstallDiagnostics(unittest.TestCase):
    def test_missing_optional_runtimes_are_reported_without_provisioning(self):
        from clapperboard import ace_step, visual

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(visual, "RUNTIME", root / "comfy"), patch.object(ace_step, "RUNTIME", root / "ace"):
                observed = diagnose.probe_observed()
                sound = diagnose.probe_sound()
            self.assertFalse(observed["available"])
            self.assertIn(str(root / "observed-python/python.exe"), observed["missing"])
            self.assertEqual(set(observed["models"]), {"grounding-dino-tiny", "sam2.1-hiera-tiny"})
            self.assertFalse(sound["available"])
            self.assertIn(str(root / "ace/python/python.exe"), sound["missing"])
            self.assertEqual(list(root.iterdir()), [])

    def test_image_analysis_reports_missing_modules_without_importing_them(self):
        with patch.object(diagnose, "find_spec", side_effect=[None, object()]) as find:
            result = diagnose.probe_image_analysis()
        self.assertFalse(result["available"])
        self.assertEqual(result["missing"], ["numpy"])
        self.assertEqual([call.args[0] for call in find.call_args_list], ["numpy", "PIL"])

    def test_observed_checks_pinned_manifests_and_optionally_hashes_weights(self):
        from clapperboard import observed_worker, visual
        from clapperboard.produce import sha256

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            python = root / "observed-python/python.exe"
            python.parent.mkdir()
            python.touch()
            pins = {}
            for name in observed_worker.PINS:
                model = root / "observed-models" / name
                model.mkdir(parents=True)
                weight = model / "model.safetensors"
                weight.write_bytes(b"original")
                manifest = model / "provenance.json"
                manifest.write_text(json.dumps({"files": {weight.name: sha256(weight)}}), encoding="utf-8")
                pins[name] = sha256(manifest)
            with patch.object(visual, "RUNTIME", root / "comfy"), patch.object(observed_worker, "PINS", pins):
                self.assertTrue(diagnose.probe_observed(verify_weights=True)["available"])
                weight.write_bytes(b"tampered")
                self.assertTrue(diagnose.probe_observed()["available"])
                self.assertFalse(diagnose.probe_observed(verify_weights=True)["models"][name]["available"])
                weight.unlink()
                self.assertFalse(diagnose.probe_observed()["available"])


class TestDoctorCommand(unittest.TestCase):
    def test_cli_json_preserves_chinese_optional_repair_hints(self):
        from clapperboard import ace_step, visual

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = io.StringIO()
            with (
                patch.object(visual, "RUNTIME", root / "comfy"),
                patch.object(ace_step, "RUNTIME", root / "ace"),
                patch.object(diagnose, "find_spec", return_value=None),
                contextlib.redirect_stdout(output),
            ):
                code = entry.main(["doctor", "--ffmpeg-dir", str(root),
                                   "--endpoint", "http://127.0.0.1:9", "--timeout", "0.1", "--json"])
            self.assertEqual(code, 1)
        repairs = json.loads(output.getvalue())["result"]["repairs"]
        self.assertNotIn("??", "\n".join(repairs))
        self.assertIn("如需 SAM2／GroundingDINO，依 checks.observed 補齊獨立 Python 與已授權的模型，"
                      "再執行 clapperboard doctor --verify-weights。", repairs)
        self.assertIn("如需 ACE-Step 配樂，依 checks.sound 補齊獨立執行環境與已授權的權重，"
                      "再執行 clapperboard doctor --verify-weights。", repairs)
        self.assertIn("如需遮罩比對或可見性量測，在拍板的 Python 環境安裝選配套件 "
                      "python -m pip install -e '.[analysis]'。", repairs)

    def test_complete_install_reports_ok_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ffdir = root / "ffmpeg"
            ffdir.mkdir()
            for name in ("ffmpeg", "ffprobe"):
                diagnose._binary(ffdir, name).write_bytes(b"fixture")
            git = root / "git.exe"
            git.write_bytes(b"fixture")
            runs = root / "runs"
            runs.mkdir()
            index = root / "INDEX.md"
            index.write_text("# index\n", encoding="utf8")
            srv, port = _listener()
            try:
                with patch.object(diagnose, "_version", return_value=(True, "tool version fixture", None)), \
                        patch.object(diagnose.shutil, "which", return_value=str(git)), \
                        patch.object(diagnose, "probe_blender",
                                     return_value={"available": True, "path": "blender.exe"}):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = diagnose.doctor(["--ffmpeg-dir", str(ffdir), "--runs", str(runs),
                                                "--knowledge", str(index),
                                                "--endpoint", f"http://127.0.0.1:{port}",
                                                "--timeout", "1"])
            finally:
                srv.close()
            lines = out.getvalue().splitlines()
            self.assertEqual(code, 0)
            self.assertEqual(len(lines), 2)
            res = json.loads(lines[0])
            self.assertEqual(res["schema"], "clapperboard-doctor/1")
            self.assertTrue(res["ok"])
            self.assertEqual(res["missing"], [])
            self.assertEqual(set(res["checks"]),
                             {"ffmpeg", "blender", "git", "runs", "knowledge",
                              "model_endpoint", "comfyui", "models", "observed", "sound", "image_analysis"})
            self.assertIn("doctor: OK", lines[1])

    def test_missing_components_exit_nonzero_and_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blocker = root / "blocker"
            blocker.write_bytes(b"not a directory")
            before = {p: p.stat().st_mtime_ns for p in root.iterdir()}
            with patch.object(diagnose.shutil, "which", return_value=None):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = diagnose.doctor(["--ffmpeg-dir", str(root / "no-ffmpeg"),
                                            "--tools", str(root / "no-tools.json"),
                                            "--runs", str(blocker / "runs"),
                                            "--knowledge", str(root / "no-index.md"),
                                            "--endpoint", "http://127.0.0.1:9",
                                            "--timeout", "0.2"])
            self.assertEqual(code, 1)
            res = json.loads(out.getvalue().splitlines()[0])
            self.assertFalse(res["ok"])
            self.assertEqual(res["missing"], list(diagnose.DOCTOR_REQUIRED))
            self.assertTrue(any("CLAPPERBOARD_BLENDER" in hint for hint in res["repairs"]))
            self.assertEqual({p: p.stat().st_mtime_ns for p in root.iterdir()}, before)

    def test_cli_dispatches_doctor(self):
        with patch.object(diagnose, "doctor", return_value=0) as doctor:
            self.assertEqual(entry.main(["doctor", "--timeout", "0.1"]), 0)
        doctor.assert_called_once_with(["--timeout", "0.1"])


if __name__ == "__main__":
    unittest.main()
