import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import visual, work, workflow_commands


class WorkflowCommandTests(unittest.TestCase):
    def test_routes_report_a_default_and_lower_cost_baseline_without_starting_an_engine(self):
        result = workflow_commands.routes("video_upscale")
        entries = {row["id"]: row for row in result["video_upscale"]}
        self.assertEqual(entries["relayvsr-2x"]["status"], "default")
        self.assertEqual(entries["lanczos"]["status"], "baseline")
        self.assertTrue(entries["relayvsr-2x"]["slots"]["unet"])

    def test_select_keeps_resolver_and_budget_as_authorities(self):
        args = argparse.Namespace(work="sample", capability="video_flf", candidate=None,
                                  allow_paid=True, allow_large=False, noncommercial=False)
        spec = {"work": "sample"}
        with (patch.object(work, "manifest", return_value=spec),
              patch("clapperboard.dependencies.resolve", return_value={
                  "id": "wan2.2-14b-flf", "ready": True,
              }) as resolve):
            result = workflow_commands.select_route(args)
        resolve.assert_called_once_with("video_flf", preferred=None, allow_paid=True, allow_large=False,
                                        accept_license=False, _spec=spec)
        self.assertEqual(result["route"]["command"][:2], ["visual", "shot-video"])

    def test_native_routes_share_guarded_execution_and_pin_control_purpose(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            work.new("sample", "Sample", "1", "64x48", 24)
            image = work.manifest_path("sample").parent / "source.png"
            image.write_bytes(b"fixture")
            for capability, model, kind, end in (
                ("background_removal", "birefnet", "image", "SaveImage"),
                ("depth_control", "da3-small", "image", "SaveImage"),
                ("audio_sfx", "stable-audio-3-sfx", "audio", "SaveAudioAdvanced"),
            ):
                with self.subTest(capability=capability):
                    audio = kind == "audio"
                    args = argparse.Namespace(work="sample", capability=capability, run_id=model, python=None,
                                              timeout=90, model_root=Path(temporary), allow_large=False,
                                              seed=42, source=None if audio else "source.png",
                                              prompt="rain" if audio else None, seconds=4.0, accept_license=True)
                    resources = {"id": model, "files": {
                        "checkpoint": "checkpoint.bin", "clip": "clip.bin", "model": "control.bin"}}

                    def fake_execute(args, run, models, refs, build, params, **kwargs):
                        graph, output = build(["reference-00.png"] if refs else [])
                        self.assertEqual(graph[output]["class_type"], end)
                        self.assertEqual(kwargs["kind"], kind)
                        run.mkdir(parents=True)
                        return {"outputs": [{"path": "outfile", "sha256": "f" * 64}]}

                    with (patch("clapperboard.dependencies.require", return_value=resources),
                          patch("clapperboard.dependencies.models_root", return_value=Path(temporary)),
                          patch("clapperboard.image_first.execute", side_effect=fake_execute)):
                        result = workflow_commands.execute_native(args)
                    self.assertEqual(result["binding"]["candidate"], model)
                    self.assertEqual(result["decision"]["state"], "PENDING")
                    if not audio:
                        self.assertEqual(result["purpose"], visual.CONTROL_VISUAL)

    def test_stable_audio_history_exports_and_hashes_the_flac(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            media = b"fLaC audio fixture"
            (root / "output/source.flac").write_bytes(media)
            response = {"job": {"status": {"status_str": "success"}, "outputs": {
                "out": {"audio": [{"filename": "source.flac", "subfolder": ""}]},
            }}}
            with patch.object(visual, "request_json", side_effect=[{"prompt_id": "job"}, response]):
                self.assertEqual(visual.run_workflow("fixture", {}, root, 1, 5, output="out", kind="audio"),
                                 [{"path": "audio-01.flac", "sha256": visual.digest(media)}])
            self.assertEqual((root / "audio-01.flac").read_bytes(), media)

    def test_foley_requires_and_binds_a_locked_frame_interval(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            root = Path(temporary)
            work.new("sample", "Sample", "2", "64x48", 24)
            args = argparse.Namespace(work="sample", capability="audio_foley", run_id="cue",
                                      python=None, timeout=90, model_root=root, allow_large=False,
                                      seed=42, source=None, prompt="metal latch", seconds=None,
                                      accept_license=True, at_frame=20, cue_frames=12)
            resources = {"id": "stable-audio-3-sfx", "files": {"checkpoint": "a.bin", "clip": "b.bin"}}

            def fake_execute(args, run, models, refs, build, params, **kwargs):
                self.assertEqual(params["seconds"], 1)
                run.mkdir(parents=True)
                return {"outputs": [{"path": "raw.flac", "sha256": "0" * 64}]}

            with (patch("clapperboard.dependencies.require", return_value=resources),
                  patch("clapperboard.dependencies.models_root", return_value=root),
                  patch("clapperboard.image_first.execute", side_effect=fake_execute),
                  patch("clapperboard.sound.format_score", return_value={"path": "foley.wav"}) as conform):
                result = workflow_commands.execute_native(args)
                self.assertEqual(result["binding"]["cue"], {"start": 20, "end": 32, "fps": 24})
                self.assertEqual(result["outputs"], [{"path": "foley.wav"}])
                self.assertEqual(result["raw_output"]["path"], "raw.flac")
                conform.assert_called_once_with(
                    workflow_commands._run_directory("sample", "cue"),
                    workflow_commands._run_directory("sample", "cue") / "raw.flac",
                    48, 24, start_frame=20, cue_frames=12, name="foley.wav",
                )
                args.cue_frames = 29
                with self.assertRaisesRegex(ValueError, "locked timeline"):
                    workflow_commands.execute_native(args)

    def test_workflow_vision_adopts_only_verified_single_image_with_provider_provenance(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            work.new("sample", "Sample", "1", "64x48", 24)
            run = workflow_commands._run_directory("sample", "opening")
            run.mkdir(parents=True)
            image = run / "image.png"
            image.write_bytes(b"visual")
            binding = {"work": "sample", "count": 1, "kind": "image"}
            visual.save(run / "receipt.json", {"kind": "comfy-workflow-run", "binding": binding,
                        "binding_sha256": workflow_commands.digest(binding), "decision": {"state": "PENDING", "locks": {}},
                        "outputs": [{"path": "image.png", "sha256": visual.digest(b"visual")}]})
            args = argparse.Namespace(work="sample", run_id="opening", note="Review continuity", timeout=90)
            with patch.object(workflow_commands, "_review_candidate", return_value=(
                {"decision": "ADOPT", "note": "Matches"}, {"provider": "local-qwen4-basalt", "key": "receipt-key"},
            )):
                result = workflow_commands.review_run(args)
            self.assertEqual(result["state"], "ADOPT")
            self.assertEqual(result["provenance"], "local-qwen4-basalt")
            image.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Workflow output"):
                workflow_commands.review_run(args)

    def test_local_object_info_uses_only_loopback_and_selected_classes(self):
        for url in ("http://example.com:8188", "http://127.0.0.1@example.com", "http://127.0.0.1:8188/prompt"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                workflow_commands.read_object_info("local", url)
        with patch("clapperboard.visual.request_json", return_value={"SaveImage": {}}) as request:
            self.assertEqual(workflow_commands.read_object_info("local", classes=["SaveImage"]), {"SaveImage": {}})
            request.assert_called_once_with("http://127.0.0.1:8188/object_info/SaveImage")

    def test_catalogue_can_use_a_configured_loopback_runtime(self):
        with (patch.dict("os.environ", {"CLAPPERBOARD_COMFYUI_URL": "http://localhost:9072"}),
              patch("clapperboard.visual.request_json", return_value={}) as request):
            workflow_commands.read_object_info("local", classes=["SaveImage"])
            request.assert_called_once_with("http://127.0.0.1:9072/object_info/SaveImage")

    def test_director_operations_are_decoded_as_json_not_executed(self):
        result = {"operations": [{"op": "set", "id": "5", "input": "denoise", "value": "0.4"},
                                 {"op": "add", "id": "6", "class_type": "PreviewImage", "inputs": "{}"}]}
        operations = workflow_commands._planner_operations(result)
        self.assertEqual(operations[0]["value"], 0.4)
        self.assertEqual(operations[1]["inputs"], {})
        self.assertEqual(result["operations"][0]["value"], "0.4")

    def test_local_cancel_is_scoped_to_the_run_and_never_submits_to_comfy(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            work.new("sample", "Sample", "1", "64x48", 24)
            run = workflow_commands._run_directory("sample", "opening")
            run.mkdir(parents=True)
            visual.save(run / "binding.json", {"work": "sample", "target": "local"})
            visual.save(run / "local-state.json", {"state": "RUNNING"})
            args = argparse.Namespace(work="sample", run_id="opening", workflow_action="cancel")
            result = workflow_commands.run_control(args)
            self.assertEqual(result["state"], "CANCEL_REQUESTED")
            with patch("clapperboard.visual.request_json") as request:
                with self.assertRaises(visual.WorkflowCancelled):
                    visual.run_workflow("http://127.0.0.1:8188", {}, run, 1, 10,
                                        cancelled=(run / "cancel.request").is_file)
                request.assert_not_called()

    def test_graph_edit_uses_validated_operations_before_saving(self):
        graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "old"}}}
        operations = [{"op": "set", "id": "1", "input": "filename_prefix", "value": "new"}]
        with (patch("clapperboard.workflow_commands.read_object_info", return_value={}),
              patch("clapperboard.workflow.apply", side_effect=ValueError("unsupported")),
              patch("clapperboard.workflow.save") as save):
            with self.assertRaisesRegex(ValueError, "unsupported"):
                workflow_commands.commit_operations("sample", graph, operations, "local")
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
