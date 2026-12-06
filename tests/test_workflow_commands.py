import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import scene_state, visual, work, workflow_commands
from clapperboard.produce import ProduceError, sha256
from test_scene_plan import sample_plan


class WorkflowCommandTests(unittest.TestCase):
    def test_persistent_edit_only_submits_when_the_graph_reads_the_pinned_plate_and_mask(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            plan = sample_plan()
            plan["object_continuity"] = {"objects": [{"id": "hero", "shots": ["shot_1"]}], "changes": []}
            source = work.manifest_path("sample")
            spec = work.manifest("sample")
            visual.save(source, spec | {"production": spec["production"] | {"scene_plan": "scene_plan.json"}})
            visual.save(source.with_name("scene_plan.json"), plan)
            visual.save(source.with_name("storyboard.json"), {"shots": [{"id": "shot_2"}]})
            layer = workflow_commands._run_directory("sample", "layers")
            layer.mkdir(parents=True)
            (layer / "control.png").write_bytes(b"plate")
            (layer / "edit-mask.png").write_bytes(b"mask")
            record = {"kind": "blender-scene-layers", "binding": {"work": "sample", "shot": "shot_2",
                      "world_state_sha256": scene_state.authority(plan)}, "base": {
                          "path": "control.png", "sha256": sha256(layer / "control.png")},
                      "edit_mask": {"path": "edit-mask.png", "sha256": sha256(layer / "edit-mask.png")}}
            visual.save(layer / "receipt.json", record)
            graph = {"plate": {"class_type": "LoadImage", "inputs": {"image": "plate.png"}},
                     "mask": {"class_type": "LoadImage", "inputs": {"image": "mask.png"}},
                     "out": {"class_type": "SaveImage", "inputs": {"images": ["plate", 0]}}}
            args = argparse.Namespace(work="sample", run_id="edit", version="registered", kind="image",
                                      output="out", target="local", shot="shot_2", count=1, layer_run="layers",
                                      input=["plate.png=@base", "mask.png=@edit-mask"])
            with (patch("clapperboard.workflow.load", return_value=graph),
                  patch.object(workflow_commands, "_run_local", return_value={"outputs": []}) as worker):
                with self.assertRaisesRegex(ValueError, "exact edit-mask.png"):
                    workflow_commands.execute_version(args)
                worker.assert_not_called()
                graph["edit"] = {"class_type": "Filter", "inputs": {"image": ["plate", 0], "mask": ["mask", 0]}}
                graph["out"]["inputs"]["images"] = ["edit", 0]
                result = workflow_commands.execute_version(args)
                self.assertTrue(result["requires_scoped_compositing"])
                self.assertEqual(result["binding"]["layer"]["sha256"], sha256(layer / "receipt.json"))
                worker.assert_called_once()

    def test_routes_report_a_default_and_lower_cost_baseline_without_starting_an_engine(self):
        result = workflow_commands.routes("video_upscale")
        entries = {row["id"]: row for row in result["video_upscale"]}
        self.assertEqual(entries["relayvsr-2x"]["status"], "default")
        self.assertEqual(entries["lanczos"]["status"], "baseline")
        self.assertTrue(entries["relayvsr-2x"]["slots"]["unet"])

    def test_image_routes_keep_flux_and_publish_tela_still_for_keyframes(self):
        image_rows = workflow_commands.routes("image_edit")["image_edit"]
        image_default = next(row for row in image_rows if row["status"] == "default")
        self.assertEqual(image_default["id"], "flux2-klein-4b")
        key_rows = workflow_commands.routes("keyframe_render")["keyframe_render"]
        key_default = next(row for row in key_rows if row["status"] == "default")
        self.assertEqual(key_default["id"], "tela-h3-still")
        self.assertEqual(key_default["command"][:3], ["tela", "render", "still"])
        self.assertEqual({row["id"]: row["status"] for row in key_rows}["flux2-klein-4b"], "candidate")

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

    def test_video_foley_selects_pinned_video_graph_and_binds_the_clip(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            root = Path(temporary)
            work.new("sample", "Sample", "2", "64x48", 24)
            clip = work.manifest_path("sample").parent / "effect.mp4"
            clip.write_bytes(b"video fixture")
            args = argparse.Namespace(work="sample", capability="audio_foley", run_id="video-cue",
                                      timeout=90, model_root=root, allow_large=False, seed=42,
                                      source=None, video=clip.name, prompt="metal latch", seconds=None,
                                      accept_license=True, at_frame=12, cue_frames=24)
            resources = {"id": "hunyuanvideo-foley-xl",
                         "files": {"checkpoint": "xl.pth", "sync": "sync.pth", "vae": "vae.pth"}}

            def fake_execute(args, run, models, refs, build, params, **kwargs):
                self.assertTrue(kwargs["require_pins"])
                self.assertEqual(refs[0]["sha256"], visual.digest(clip.read_bytes()))
                graph, node = build(["reference-00.mp4"])
                sampler = next(row for row in graph.values() if row["class_type"] == "HunyuanFoleySampler")
                self.assertEqual(sampler["inputs"]["frame_rate"], 24.0)
                self.assertEqual(sampler["inputs"]["duration"], 1.0)
                self.assertEqual(graph[sampler["inputs"]["image"][0]]["class_type"], "GetVideoComponents")
                self.assertEqual(graph[node]["class_type"], "SaveAudioAdvanced")
                run.mkdir(parents=True)
                return {"outputs": [{"path": "raw.flac"}]}

            with (patch("clapperboard.dependencies.require", return_value=resources) as resolve,
                  patch("clapperboard.sound.foley_video_source") as verify,
                  patch("clapperboard.sound.checked_foley_node"),
                  patch("clapperboard.sound.foley_environment", return_value={"HF_HUB_OFFLINE": "1"}),
                  patch("clapperboard.image_first.execute", side_effect=fake_execute),
                  patch("clapperboard.sound.format_score", return_value={"path": "foley.wav"})):
                result = workflow_commands.execute_native(args)
                verify.assert_called_once_with(clip, 24, 24, 90)
                self.assertEqual(resolve.call_args.kwargs["preferred"], "hunyuanvideo-foley-xl")
                self.assertEqual(result["binding"]["video_sha256"], visual.digest(clip.read_bytes()))
                self.assertEqual(result["usage"], "TEST_ONLY")
                self.assertEqual(result["binding"]["cue"], {"start": 12, "end": 36, "fps": 24})
                args.video = "../escape.mp4"
                with self.assertRaises(ProduceError):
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
            with (patch("clapperboard.review_cascade.technical_gate", return_value={"decoded": True}),
                  patch.object(workflow_commands, "_review_candidate", return_value=(
                      {"decision": "ADOPT", "note": "Matches"},
                      {"provider": "local-qwen4-basalt", "key": "receipt-key"}))):
                result = workflow_commands.review_run(args)
            self.assertEqual(result["state"], "ADOPT")
            self.assertEqual(result["provenance"], "local-qwen4-basalt")
            image.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Workflow output"):
                workflow_commands.review_run(args)

    def test_tiered_workflow_keyframe_binds_current_shot_for_motion(self):
        from clapperboard import image_first, object_continuity, review_cascade

        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            work.new("sample", "Sample", "1", "64x48", 24)
            run = workflow_commands._run_directory("sample", "opening")
            run.mkdir(parents=True)
            image = run / "image.png"
            image.write_bytes(b"visual")
            binding = {"work": "sample", "shot": "s1", "count": 1, "kind": "image"}
            receipt = run / "receipt.json"
            visual.save(receipt, {"kind": "comfy-workflow-run", "binding": binding,
                        "binding_sha256": workflow_commands.digest(binding), "decision": {"state": "PENDING", "locks": {}},
                        "outputs": [{"path": "image.png", "sha256": visual.digest(b"visual")}]})
            args = argparse.Namespace(work="sample", run_id=["opening"], note="Check the final position", timeout=90,
                                      keyframe_shot="s1")
            shot = {"id": "s1", "description": "A photo leaves the shot"}
            verdict = {"status": "COMPLETE", "decisions": [{"id": "opening", "decision": "ADOPT", "note": "Matches"}],
                       "T2": {"provider": "local-qwen4-basalt", "key": "vision"}}
            with (patch.object(object_continuity, "current_plan", return_value={"shots": [shot]}),
                  patch.object(review_cascade, "review", return_value=verdict) as review):
                workflow_commands.review_run(args)
                self.assertTrue(review.call_args.args[2][0]["critical"])
                self.assertEqual(image_first.motion_reference(receipt, "sample", "s1", None)["path"], str(image))
                shot["description"] = "The photo remains"
                with self.assertRaisesRegex(ValueError, "current authored shot"):
                    image_first.motion_reference(receipt, "sample", "s1", None)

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
