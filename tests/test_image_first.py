import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

from clapperboard import art_direction, comfy_locate, visual


class LocalModelProvenanceTests(unittest.TestCase):
    def test_execute_hashes_bytes_from_resolved_local_variant(self):
        from hashlib import sha256
        from clapperboard import dependencies, image_first

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").touch()
            payload = b"distinct local VAE"
            vae = root / "flux2-vae.safetensors"
            vae.write_bytes(payload)
            args = Namespace(python=Path(__file__), model_root=root, timeout=1)
            resources = {
                "runtime_flags": {"ram_mib": None},
                "model_artifacts": {"vae": {"source": "local_variant", "size": len(payload)}},
            }
            with (
                patch.object(visual, "RUNTIME", root),
                patch.object(dependencies, "models_root", return_value=root),
                patch.object(visual, "check_model_source"),
                patch.object(visual, "comfy_server", return_value=nullcontext("fixture")) as server,
                patch.object(visual, "run_workflow", return_value=[]),
            ):
                receipt = image_first.execute(
                    args, root / "run", {"vae": str(vae)}, [], lambda inputs: ({}, "out"),
                    {"seed": 42}, resources=resources,
                )
            self.assertEqual(server.call_args.kwargs["model_files"]["vae"], vae)
            self.assertEqual(receipt["model_artifacts"]["vae"]["source"], "local_variant")
            self.assertEqual(receipt["model_artifacts"]["vae"]["sha256"], sha256(payload).hexdigest())
            self.assertEqual(receipt["model_sha256"]["vae"], sha256(payload).hexdigest())


class MotionControlAdmissionTests(unittest.TestCase):
    def test_authored_engine_selects_guard_and_records_released_lease(self):
        from clapperboard import motion_controls

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = root / "scene.json"
            receipt = root / "receipt.json"
            proc = Mock()
            proc.popen.return_value.wait.return_value = 0

            @contextmanager
            def admitted(engine, *, metrics):
                self.assertEqual(engine, "blender")
                yield proc
                metrics.update(wait_s=2, peak_vram_mib=128, peak_ram_mib=256)

            for engine in ("CYCLES", "BLENDER_EEVEE"):
                with (self.subTest(engine=engine), patch("subprocess.run") as direct,
                      patch("clapperboard.gpu.gpu_lease", side_effect=admitted) as guard):
                    visual.save(plan, {"engine": engine})
                    visual.save(receipt, {"shot": "wide"})
                    motion_controls.launch("blender", "scene.blend", plan, "wide", root, 8, 8)
                    if engine == "CYCLES":
                        guard.assert_not_called()
                        direct.assert_called_once()
                        self.assertNotIn("resources", visual.load(receipt))
                    else:
                        direct.assert_not_called()
                        self.assertIn("--gpu-admitted", proc.popen.call_args.args[0])
                        self.assertEqual(visual.load(receipt)["resources"]["peak_ram_mib"], 256)


class VisualPurposeTests(unittest.TestCase):
    def test_legacy_procedural_receipt_requires_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            image = run / "frame.png"
            image.write_bytes(b"frame")
            visual.save(run / "receipt.json", {
                "engine": "blender", "outputs": [{"path": image.name, "sha256": visual.digest(b"frame")}],
                "decision": {"state": "PENDING", "locks": {}},
            })
            args = Namespace(run=run, decision="adopt", note="", lock=[])
            with self.assertRaisesRegex(ValueError, "CONTROL_VISUAL"):
                visual.decide(args, {})
            self.assertEqual(visual.load(run / "receipt.json")["decision"]["state"], "PENDING")

    def test_purpose_inference(self):
        self.assertEqual(visual.visual_purpose({"engine": "programmatic"}), "CONTROL_VISUAL")
        self.assertEqual(visual.visual_purpose({"engine": "comfyui"}), "FORMAL_VISUAL")
        with self.assertRaises(ValueError):
            visual.visual_purpose({"purpose": "unknown"})


class AnchorTests(unittest.TestCase):
    def test_anchor_checks_receipt_and_image_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt = root / "receipt.json"
            still = root / "frame.png"
            still.write_bytes(b"anchor")
            visual.save(receipt, {"engine": "comfyui", "decision": {"state": "ADOPT"},
                                  "outputs": [{"path": still.name, "sha256": visual.digest(b"anchor")}]})
            direction = {"anchors": [{"kind": "prop", "receipt": receipt.name,
                                      "sha256": visual.digest(receipt.read_bytes())}]}
            self.assertEqual(art_direction.anchor_references(direction, root)[0]["outputs"][0]["path"], str(still))
            still.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                art_direction.anchor_references(direction, root)


class KleinWorkflowTests(unittest.TestCase):
    def test_graph_chains_control_and_anchors(self):
        from clapperboard.image_first import klein_workflow

        graph, output = klein_workflow(["control.png", "anchor.png"], "Brief", 320, 192, 42)
        self.assertEqual(graph[output]["class_type"], "SaveImage")
        references = [node["inputs"] for node in graph.values() if node["class_type"] == "ReferenceLatent"]
        self.assertEqual(len(references), 2)
        self.assertEqual(graph[references[1]["conditioning"][0]]["class_type"], "ReferenceLatent")
        self.assertTrue(any(n["inputs"].get("noise_seed") == 42 for n in graph.values()))


class WanWorkflowTests(unittest.TestCase):
    def test_hd_delivery_profiles_keep_locked_size_and_conditioning_mode(self):
        from clapperboard.image_first import resolution_profile

        hd = resolution_profile({"width": 1280, "height": 720})
        full_hd = resolution_profile({"width": 1920, "height": 1080})
        self.assertEqual(hd["i2v"], (1280, 704))
        self.assertEqual(hd["flf2v"], (1280, 720))
        self.assertEqual(full_hd["flf2v"], hd["flf2v"])
        self.assertEqual(full_hd["still"], (1280, 720))
        self.assertEqual(full_hd["output"], (1920, 1080))
        self.assertEqual(full_hd["segment_limit"], 32)
        self.assertEqual(full_hd["scale"], "lanczos")
        with self.assertRaisesRegex(ValueError, "2048x1080"):
            resolution_profile({"width": 2048, "height": 1080})

    def test_wan_pads_for_latent_alignment_then_emits_exact_count(self):
        from clapperboard.image_first import wan_sample_size, wan_workflow

        graph, output = wan_workflow("still.png", "Motion", 320, 192, 32, 123)
        by_type = {node["class_type"]: node["inputs"] for node in graph.values()}
        self.assertEqual(by_type["Wan22ImageToVideoLatent"]["length"], 33)
        self.assertIn("VAEDecode", by_type)
        self.assertEqual(wan_sample_size({"width": 320, "height": 180}), (640, 384))
        self.assertEqual(wan_sample_size({"width": 1280, "height": 704}), (1280, 704))
        self.assertEqual(by_type["ImageFromBatch"]["length"], 32)
        self.assertEqual(graph[output]["class_type"], "SaveImage")
        with self.assertRaisesRegex(ValueError, "121"):
            wan_workflow("still.png", "Motion", 320, 192, 122, 123)


class MotionTakeTests(unittest.TestCase):
    def test_review_and_assembly_gate_generated_frames_and_reject_tampering(self):
        from unittest.mock import patch

        from clapperboard import assemble, image_first, shot_review, studio, work
        from clapperboard.produce import sha256

        with tempfile.TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            created = work.new("lantern", "Night", "0.5", "64x48", 4)
            board = Path(created["storyboard"])
            visual.save(board, {"shots": [{"id": "wide", "start_frame": 8, "end_frame": 9}]})
            spec = work.manifest("lantern")
            config = image_first.motion_configuration("lantern", spec)
            generation = Path(directory) / "generated"
            generation.mkdir()
            outputs = []
            for name in ("one.png", "two.png"):
                frame = generation / name
                frame.write_bytes(name.encode())
                outputs.append({"path": name, "sha256": sha256(frame)})
            result = {"shot": "wide", "purpose": visual.FORMAL_VISUAL, "outputs": outputs,
                      "motion_framing": {"warnings": ["Subject touches the frame edge"]}}
            visual.save(generation / "receipt.json", result)
            take = work.run_dir("lantern", "motion")
            frames = image_first.publish_motion_take(take, spec, config, result, generation)
            self.assertEqual(sorted(p.name for p in frames.iterdir()), ["0000.png", "0001.png"])
            with self.assertRaisesRegex(ValueError, "Take already exists"):
                image_first.publish_motion_take(take, spec, config, result, generation)
            self.assertFalse(assemble.prepare_shots("lantern", "motion", None, None)[0]["ready"])
            decision = shot_review.review("lantern", "motion", "wide", "Director", "adopt")
            self.assertEqual(decision["purpose"], visual.FORMAL_VISUAL)
            self.assertEqual(decision["warnings"], result["motion_framing"]["warnings"])
            published = shot_review.configuration(take)
            shot = published["plugins"]["renderer"]["shots"][0]
            page, _ = studio.shot_card("lantern", shot, "", (take, published), None, "motion", "",
                                       "token", "Director", {}, published["settings"]["fps"])
            self.assertIn('動態構圖 · 自動檢核 · Subject touches the frame edge', page)
            self.assertTrue(assemble.prepare_shots("lantern", "motion", None, None)[0]["ready"])
            (frames / "0001.png").write_bytes(b"changed")
            self.assertFalse(assemble.prepare_shots("lantern", "motion", None, None)[0]["ready"])


class MotionEndpointsTests(unittest.TestCase):
    def test_full_hd_long_shot_uses_verified_canvases_and_keeps_timeline(self):
        from unittest.mock import patch

        from clapperboard import image_first, work

        with tempfile.TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            created = work.new("lantern", "Night", "2", "1920x1080", 24)
            visual.save(Path(created["storyboard"]), {
                "shots": [{"id": "wide", "start_frame": 0, "end_frame": 47}],
            })
            run = Path(directory) / "render"
            calls = []

            def output(args, target, models, refs, graph_builder, params, *, count):
                images = [f"reference-{i}.png" for i in range(len(refs))]
                graph, _ = graph_builder(images)
                calls.append((models, refs, graph, count))
                target.mkdir()
                return {
                    "outputs": [{"path": f"{i}.png", "sha256": str(i)} for i in range(count)],
                    "workflow_sha256": "test", "metrics": {
                        "elapsed_seconds": 1, "gpu_baseline_mib": 1, "peak_gpu_used_mib": 2,
                    },
                }

            args = Namespace(work="lantern", shot="wide", take="draft", control_take=None,
                             image_receipt="start", end_image_receipt="end", prompt="Arc",
                             steps=20, seed=1701, run=run)
            with (patch.object(image_first, "execute", side_effect=output),
                  patch.object(image_first, "motion_reference", side_effect=lambda ref, *_: {"sha256": ref}),
                  patch("clapperboard.motion_measure.rgb_preview", side_effect=ValueError("no test pixels"))):
                result = image_first.generate_shot_video(args, publish=False)
            self.assertEqual(len(result["outputs"]), 48)
            self.assertEqual(result["params"]["fps"], 24)
            self.assertEqual([(segment["first_frame"], segment["last_frame"]) for segment in result["segments"]],
                             [(0, 31), (31, 47)])
            self.assertEqual(calls[1][1][0]["path"], str(run / "segment-1" / "31.png"))
            for (model, _, graph, count), expected in zip(calls, [
                    (image_first.WAN, "Wan22ImageToVideoLatent", 704, 32),
                    (image_first.WAN_FLF, "WanFirstLastFrameToVideo", 720, 17)]):
                weights, latent_node, height, frames = expected
                by_type = {node["class_type"]: node["inputs"] for node in graph.values()}
                self.assertEqual((model, count), (weights, frames))
                self.assertEqual((by_type[latent_node]["width"], by_type[latent_node]["height"]), (1280, height))
                scale = by_type["ImageScale"]
                self.assertEqual((scale["width"], scale["height"], scale["upscale_method"]),
                                 (1920, 1080, "lanczos"))

    def test_two_experts_share_conditioned_latent_and_keep_both_temporal_endpoints(self):
        from clapperboard.image_first import retained_ranges, wan_flf_workflow

        graph, output = wan_flf_workflow(["start.png", "end.png"], "Arc", 640, 384, 32, 1701)
        conditioning, = [key for key, node in graph.items() if node["class_type"] == "WanFirstLastFrameToVideo"]
        first, last = (node["inputs"] for node in graph.values() if node["class_type"] == "KSamplerAdvanced")
        self.assertEqual(first["latent_image"], [conditioning, 2])
        self.assertEqual(first["positive"], [conditioning, 0])
        self.assertEqual(last["negative"], [conditioning, 1])
        self.assertEqual(first["end_at_step"], last["start_at_step"])
        self.assertEqual(last["add_noise"], "disable")
        self.assertEqual(graph[output]["class_type"], "SaveImage")
        for frames in range(2, 122):
            aligned = ((frames + 2) // 4) * 4 + 1
            segments = retained_ranges(aligned, frames)
            self.assertEqual(sum(end - start + 1 for start, end in segments), frames)
            self.assertEqual((segments[0][0], segments[-1][1]), (0, aligned - 1))

    def test_motion_plan_emits_camera_and_bob_cues(self):
        from clapperboard.image_first import scene_motion

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            visual.save(path, {
                "fps": 24, "shots": [{"id": "wide", "start": 48, "end": 80, "subject_id": "lantern",
                                      "movement": {"type": "arc"}}],
                "objects": [{"id": "lantern", "motion": {"kind": "bob_float", "amplitude": 0.03,
                                                        "period_frames": 72}}],
            })
            prompt, source = scene_motion(path, "wide", 32, 24)
            self.assertIn("parallax", prompt)
            self.assertIn("0.03 m from rest with a 3 second period", prompt)
            self.assertIn("full silhouette", prompt)
            self.assertEqual(source["sha256"], visual.digest(path.read_bytes()))
            with self.assertRaisesRegex(ValueError, "timing"):
                scene_motion(path, "wide", 30, 24)

    def test_displacement_is_signed_and_flat_patches_are_unavailable(self):
        from random import Random
        from clapperboard.motion_measure import track_patch

        rng = Random(9)
        width, height = 40, 32
        source = bytearray(width * height)
        target = bytearray(width * height)
        for y in range(10, 20):
            for x in range(12, 22):
                value = rng.randrange(50, 235)
                source[y * width + x] = value
                target[(y + 3) * width + x - 3] = value
        self.assertEqual(track_patch(source, target, width, height, (12, 10, 10, 10)),
                         {"dx": -3, "dy": 3, "correlation": 1.0})
        self.assertIsNone(track_patch(source, target, width, height, (0, 0, 3, 3))["dx"])


class IntegratedArtDirectionTests(unittest.TestCase):
    def test_audience_brief_coexists_with_formal_anchors(self):
        from clapperboard import scene_plan
        from test_art_direction import lantern_direction

        direction = lantern_direction() | {
            "procedural_formal": True,
            "anchors": [{"kind": "prop", "receipt": "receipt.json", "sha256": "a" * 64}],
            "audience_brief": {"audience": "Short-film viewers", "evidence": "UNKNOWN"},
        }
        scene_plan._validate_shape(direction, art_direction.DIRECTION, "art_direction")
        context = art_direction.context(direction)["adopted_art_direction"]
        self.assertEqual(context["anchors"], direction["anchors"])
        self.assertEqual(context["audience_brief"], direction["audience_brief"])


class MultiShotMotionTests(unittest.TestCase):
    def test_batch_timeline_uses_one_take_and_requires_three_adoptions(self):
        from unittest.mock import patch
        from clapperboard import assemble, image_first, shot_review, work
        from clapperboard.produce import sha256

        with tempfile.TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            created = work.new("multipart", "Night", "1.5", "64x48", 4)
            shot_ids = ("wide", "arc", "close")
            board = Path(created["storyboard"])
            visual.save(board, {"shots": [{"id": shot, "start_frame": i*2, "end_frame": i*2+1}
                                         for i, shot in enumerate(shot_ids)]})
            spec = work.manifest("multipart")
            config = image_first.motion_configuration("multipart", spec)
            renders = []
            for shot in shot_ids:
                folder = Path(directory) / shot
                folder.mkdir()
                outputs = []
                for index in range(2):
                    path = folder / f"{index}.png"
                    path.write_bytes(f"{shot}/{index}".encode())
                    outputs.append({"path": path.name, "sha256": sha256(path)})
                renders.append(({"shot": shot, "outputs": outputs}, folder))
            receipt = Path(directory) / "source-receipt.json"
            visual.save(receipt, {"purpose": visual.FORMAL_VISUAL})
            target = work.run_dir("multipart", "first")
            frames = image_first.publish_motion_batch(target, spec, config, renders, receipt)
            self.assertEqual(len(list(frames.glob("*.png"))), 6)
            for shot in shot_ids[:2]:
                shot_review.review("multipart", "first", shot, "director", "adopt")
            self.assertFalse(assemble.prepare_shots("multipart", "first", None, None)[0]["ready"])
            shot_review.review("multipart", "first", "close", "director", "adopt")
            report, cut, _ = assemble.prepare_shots("multipart", "first", None, None)
            self.assertTrue(report["ready"])
            self.assertEqual([clip["range"] for clip in cut["clips"]],
                             [{"in": 0, "out": 2}, {"in": 2, "out": 4}, {"in": 4, "out": 6}])
            replacement = work.run_dir("multipart", "replacement")
            replacement_receipt = Path(directory) / "replacement-receipt.json"
            visual.save(replacement_receipt, {"purpose": visual.FORMAL_VISUAL, "source": "replacement"})
            image_first.publish_motion_batch(replacement, spec, config, renders[:1], replacement_receipt)
            shot_review.review("multipart", "replacement", "wide", "director", "adopt")
            override = {"wide": "replacement"}
            damaged = frames / "0001.png"
            intact = damaged.read_bytes()
            for state, contents in (("CORRUPT", intact[:-1] + bytes([intact[-1] ^ 1])), ("MISSING", None)):
                with self.subTest(state=state):
                    if contents is None:
                        damaged.unlink()
                    else:
                        damaged.write_bytes(contents)
                    report, _, _ = assemble.prepare_shots("multipart", "first", None, None)
                    self.assertEqual([row["status"] for row in report["shots"]], [state, "APPROVED", "APPROVED"])
                    self.assertFalse(report["ready"])
                    report, cut, expected = assemble.prepare_shots("multipart", "first", None, None, shot_takes=override)
                    self.assertTrue(report["ready"])
                    self.assertEqual([Path(clip["source"]["take"]).parent.name for clip in cut["clips"]],
                                     ["replacement", "first", "first"])
                    self.assertEqual(expected[target / "image-first.receipt.json"], sha256(receipt))
                    self.assertEqual(expected[replacement / "image-first.receipt.json"], sha256(replacement_receipt))
            damaged.write_bytes(intact)

            (target / "image-first.receipt.json").write_bytes(b"tampered source receipt")
            report, _, _ = assemble.prepare_shots("multipart", "first", None, None, shot_takes=override)
            self.assertFalse(report["ready"])
            self.assertEqual([row["status"] for row in report["shots"]], ["APPROVED", "CORRUPT", "CORRUPT"])



class CroppedAnchorTests(unittest.TestCase):
    def test_only_the_appearance_reference_is_cropped(self):
        from clapperboard.image_first import klein_workflow

        crop = {"x": 140, "y": 40, "width": 150, "height": 200}
        graph, _ = klein_workflow(["composition.png", "appearance.png"], "Keep composition", 640, 368,
                                  1701, crops=[None, crop])
        node, = [row["inputs"] for row in graph.values() if row["class_type"] == "ImageCropV2"]
        self.assertEqual(node["crop_region"], crop)
        self.assertEqual(graph[node["image"][0]]["inputs"]["image"], "appearance.png")

class AutomaticProductionTests(unittest.TestCase):
    def test_missing_art_and_assets_prepares_reviewed_keyframe_once(self):
        from clapperboard import art_direction, director, image_first, review_cascade, visual, work

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run = root / "render"
            batch = root / "image-first"
            shot = {"id": "s1", "description": "A woman leaves a photo on the board"}
            inputs = {"route": "generated-keyframes", "anchors": [],
                      "config": {"plugins": {"renderer": {"shots": [shot]}}}}
            direction = {"theme": "Memory", "visual_language": "Photographic", "camera_style": "Locked",
                         "lighting_motivation": "Dusk", "source": {"sha256": "direction"}}
            spec = {"locked": {"width": 640, "height": 360}}

            def generate(work_id, spec, shot, destination, inputs, description, references):
                self.assertIn("Photographic", description)
                self.assertEqual(references, [])
                self.assertTrue(adopt.called)
                self.assertTrue(authorize.called)
                image = destination / "frame.png"
                image.write_bytes(b"candidate")
                receipt = destination / "receipt.json"
                visual.save(receipt, {"work": work_id, "shot": "s1", "art_direction_sha256": "direction",
                                      "purpose": visual.FORMAL_VISUAL, "outputs": [
                                          {"path": image.name, "sha256": image_first.sha256(image)}],
                                      "decision": {"state": "PENDING"}})
                return receipt

            with (patch.object(work, "manifest", return_value=spec),
                  patch.object(work, "manifest_path", return_value=root / "work.json"),
                  patch.object(work, "run_dir", return_value=run),
                  patch.object(image_first.object_continuity, "current_plan", return_value={"objects": [{}]}),
                  patch.object(art_direction, "active", side_effect=lambda _: direction if adopt.called else None),
                  patch.object(art_direction, "advise", return_value={"result": direction, "key": "proposal"}),
                  patch.object(art_direction, "adopt") as adopt,
                  patch.object(director, "authorize_generated_production") as authorize,
                  patch.object(image_first, "_production_inputs", return_value=inputs),
                  patch.object(image_first, "_production_still", side_effect=generate) as still,
                  patch.object(review_cascade, "review", return_value={
                      "decisions": [{"id": "s1", "decision": "ADOPT", "note": "Photo is visible"}],
                      "T2": {"provider": {"name": "local-qwen4-basalt"}, "key": "vision"},
                  }) as review,
                  patch.object(work, "pilot") as native):
                self.assertTrue(image_first.prepare_production("film", "take-001"))
                self.assertTrue(image_first.prepare_production("film", "take-001"))
                native.assert_not_called()
                still.assert_called_once()
                review.assert_called_once()
            pilot = visual.load(batch / "pilot.json")
            evidence = visual.load(Path(pilot["shots"][0]["endpoints"]["start"]))
            self.assertEqual(evidence["decision"]["director_receipt"], "vision")
            self.assertEqual(evidence["decision"]["provenance"], "local-qwen4-basalt")

    def test_asset_backed_and_art_directed_scene_keeps_native_route(self):
        from clapperboard import art_direction, image_first, work

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (patch.object(work, "manifest", return_value={}),
                  patch.object(work, "manifest_path", return_value=root / "work.json"),
                  patch.object(work, "run_dir", return_value=root / "render"),
                  patch.object(image_first.object_continuity, "current_plan",
                               return_value={"objects": [{"asset": {"sha256": "asset"}}]}),
                  patch.object(image_first, "_has_production_assets", return_value=True),
                  patch.object(art_direction, "active", return_value={"source": {"adopted_by": "user"}}),
                  patch.object(art_direction, "advise") as advise):
                self.assertFalse(image_first.prepare_production("film", "take-001"))
                advise.assert_not_called()
                self.assertFalse((root / "image-first").exists())

    def test_tiered_review_does_not_adopt_pending_or_rejected_motion(self):
        from clapperboard import image_first, review_cascade

        for report in ({"status": "DIRECTOR_PENDING", "key": "pending"},
                       {"status": "COMPLETE", "key": "rejected",
                        "decisions": [{"id": "s1", "decision": "REVISE", "note": "Photo is missing"}]}):
            with self.subTest(status=report["status"]), patch.object(review_cascade, "review", return_value=report):
                with self.assertRaisesRegex(image_first.ProduceError, report["key"]):
                    image_first._production_review("film", {}, {"id": "s1"}, Path("actual.mp4"), "sha",
                                                   "video", "The photo stays visible.", {"frames": 36})


class NativeGraphSchemaTests(unittest.TestCase):
    def test_vace_performance_uses_a_separate_identity_anchor(self):
        from clapperboard import image_first

        graph, output = image_first.wan_vace_patch_workflow(
            "guide.mp4", "mask.mp4", "raise left hand", 640, 352, 9, 42,
            models={"unet": "wan", "clip": "clip", "vae": "vae"}, reference="identity.png",
        )
        inputs = next(node["inputs"] for node in graph.values() if node["class_type"] == "WanVaceToVideo")
        self.assertEqual(graph[inputs["reference_image"][0]]["inputs"]["image"], "identity.png")
        self.assertIn("control_video", inputs)
        self.assertIn("control_masks", inputs)
        self.assertEqual(graph[output]["class_type"], "SaveImage")

    def test_flux_and_qwen_dynamic_reference_keys_match_installed_schema(self):
        from clapperboard import image_first

        models = {"unet": "model.safetensors", "clip": "encoder.safetensors", "vae": "vae.safetensors"}
        flux, _ = image_first.flux3_klein_workflow(["a.png", "b.png"], "frame", 640, 384, 1, models=models)
        qwen, _ = image_first.qwen_image_21_workflow(["a.png", "b.png"], "frame", 640, 384, 1, models=models)
        flux_node = next(node for node in flux.values() if node["class_type"] == "ReferenceMultiLatent")
        qwen_node = next(node for node in qwen.values() if node["class_type"] == "TextEncodeQwenImage21")
        self.assertEqual(
            [k for k in flux_node["inputs"] if k.startswith("images.")], ["images.image0", "images.image1"]
        )
        self.assertEqual(
            [k for k in qwen_node["inputs"] if k.startswith("images.")], ["images.image_1", "images.image_2"]
        )
        self.assertIn("negative", flux_node["inputs"])
        runtime = comfy_locate.DEFAULT_RUNTIME
        self.assertIn(
            'names = [f"{prefix}{i}" for i in range(max)]',
            (runtime / "comfy_api/latest/_io.py").read_text(encoding="utf-8"),
        )
        self.assertIn('prefix="image"', (runtime / "comfy_extras/nodes_edit_model.py").read_text(encoding="utf-8"))
        self.assertIn('f"image_{i}"', (runtime / "comfy_extras/nodes_qwen.py").read_text(encoding="utf-8"))

    def test_vace_and_ltx_use_native_ports_and_required_output(self):
        from clapperboard import image_first

        models = {
            "unet": "model.safetensors",
            "clip": "encoder.safetensors",
            "vae": "vae.safetensors",
            "video_vae": "video.safetensors",
            "audio_vae": "audio.safetensors",
        }
        vace, output = image_first.wan_vace_patch_workflow(
            "source.mp4", "masks.mp4", "patch", 640, 384, 32, 1, models=models
        )
        nodes = {node["class_type"]: node["inputs"] for node in vace.values()}
        self.assertIn("control_video", nodes["WanVaceToVideo"])
        self.assertIn("control_masks", nodes["WanVaceToVideo"])
        self.assertIn("trim_amount", nodes["TrimVideoLatent"])
        self.assertEqual(nodes["ImageFromBatch"]["length"], 32)
        self.assertEqual(vace[output]["class_type"], "SaveImage")
        for mode in ("conv", "tiled_diffusion"):
            graph, output = image_first.ltx25_flf_av_workflow(
                ["first.png", "last.png"], "motion", 640, 384, 33, 24, 1, models=models, vae_mode=mode
            )
            nodes = {node["class_type"]: node["inputs"] for node in graph.values()}
            self.assertEqual(
                [node["inputs"]["frame_idx"] for node in graph.values() if node["class_type"] == "LTXVAddGuide"],
                [0, -1],
            )
            self.assertIn("audio_vae", nodes["LTXVAudioVAEDecode"])
            self.assertIn("audio", nodes["CreateVideo"])
            self.assertEqual(graph[output]["inputs"]["format.codec"], "h264")
            self.assertEqual("VAEDecodeTiled" in nodes, mode == "tiled_diffusion")
            if mode == "tiled_diffusion":
                self.assertEqual(nodes["VAEDecodeTiled"]["temporal_overlap"], 16)
