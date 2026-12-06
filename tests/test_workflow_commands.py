import argparse
import os
from shutil import which
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import director_receipts, scene_state, scoped_visual, theater_semantics, visual, work, workflow_commands
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, sha256
from test_scene_plan import sample_plan


class WorkflowCommandTests(unittest.TestCase):
    def test_work_bound_unscoped_entries_cannot_omit_the_continuity_gate(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            source = work.manifest_path("sample")
            spec = work.manifest("sample")
            visual.save(source, spec | {"continuity_review_required": True,
                        "production": spec["production"] | {"scene_plan": "scene_plan.json"}})
            visual.save(source.with_name("scene_plan.json"), sample_plan())
            graph = {"out": {"class_type": "SaveImage", "inputs": {}}}
            brief = source.with_name("brief.json")
            visual.save(brief, {"model": "krea2"})
            workflow = argparse.Namespace(work="sample", run_id="blocked", version="v1", kind="image",
                                          output="out", target="local", shot=None, count=1)
            image = argparse.Namespace(work="sample", brief=brief, width=64, height=64, steps=8,
                                       timeout=60, seed=1)
            with (patch("clapperboard.workflow.load", return_value=graph),
                  patch("clapperboard.dependencies.require") as require):
                for fn, args in ((workflow_commands.execute_version, workflow), (visual.generate, image)):
                    with self.subTest(entry=fn.__name__), self.assertRaisesRegex(ProduceError, "prop-prepare"):
                        fn(args)
                require.assert_not_called()

    def test_h3_modes_bind_authoritative_views_or_exact_shot_anchors(self):
        first = {"path": "first.png", "sha256": "1" * 64}
        last = {"path": "last.png", "sha256": "2" * 64}
        view = {"path": "front.png", "sha256": "3" * 64}
        authority = {"objects": {"hero": {"quantity": 1}}, "views": {"hero": {"front": view}},
                     "prior_events": {}, "events": []}
        for mode, expected in (("i2va", {"first": first}), ("l2va", {"last": last}),
                               ("fl2va", {"first": first, "last": last}), ("ref2va", {"references": [view]})):
            with self.subTest(mode=mode):
                payload = {"mode": mode, "prompt": "The hero crosses the frame."}
                refs = theater_semantics.bind_h3_props(payload, authority, first, last)
                self.assertEqual(refs, expected)
                self.assertIn("hero", payload["prompt"])
                self.assertIn("do not recreate", payload["prompt"].lower())
        for payload in ({"mode": "t2va"}, {"mode": "fl2va", "first": "unreviewed.png"},
                        {"mode": "ref2va", "references": ["unreviewed.png"]}):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "protected|authority"):
                theater_semantics.bind_h3_props(payload | {"prompt": "crosses"}, authority, first, last)

    def test_h3_control_readback_rejects_reordered_frames_and_changed_plates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            props = {"objects": {"hero": {}}}
            shot = {"id": "shot_1", "start": 3, "end": 5,
                    "production_strategy": {"mode": "hybrid", "allow": [
                        {"region": [0, 0, 1, 1], "attributes": ["appearance"]}]}}
            plan = sample_plan()
            dirs = [root / str(frame) for frame in range(3, 5)]
            for frame, directory in enumerate(dirs, 3):
                directory.mkdir()
                def make(name):
                    path = directory / name
                    path.write_bytes(name.encode("ascii"))
                    return {"path": name, "sha256": sha256(path)}
                visual.save(directory / "receipt.json", {
                    "kind": "blender-scene-layers",
                    "binding": {"work": "sample", "shot": "shot_1", "frame": frame,
                                "dimensions": [320, 180], "world_state_sha256": scene_state.authority(plan),
                                "scene_sha256": "a" * 64, "prop_constraints": props},
                    "base": make("base.png"), "depth": make("depth.exr"), "masks": {"hero": make("mask.png")},
                })
            controls = scoped_visual.motion_layers("sample", shot, plan, props, (320, 180), dirs)
            self.assertEqual([row["frame"] for row in controls], [3, 4])
            with self.assertRaisesRegex(ValueError, "frame 3"):
                scoped_visual.motion_layers("sample", shot, plan, props, (320, 180), dirs[::-1])
            (dirs[-1] / "base.png").write_bytes(b"switched")
            with self.assertRaisesRegex(ValueError, "evidence changed"):
                scoped_visual.motion_layers("sample", shot, plan, props, (320, 180), dirs)

    @unittest.skipUnless(which(str(FFMPEG)) and which(str(FFPROBE)), "requires FFmpeg")
    def test_h3_composite_preserves_protected_pixels_in_each_frame_and_keeps_generated_audio(self):
        from clapperboard import upscale

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            size = (8, 8)
            controls = []
            for frame, left in enumerate((0, 4)):
                directory = root / str(frame)
                directory.mkdir()
                def image(name, data, fmt):
                    path = directory / name
                    path.write_bytes(scoped_visual._encode_png(data, *size, fmt))
                    return {"path": name, "sha256": sha256(path)}
                base = image("base.png", bytes((20 + frame, 45, 80)) * 64, "rgb24")
                mask = image("mask.png", bytes(255 if i % 8 == left else 0 for i in range(64)), "gray")
                (directory / "depth.exr").write_bytes(b"depth")
                receipt = directory / "receipt.json"
                visual.save(receipt, {"binding": {"dimensions": list(size)}, "base": base, "masks": {"hero": mask},
                                      "depth": {"path": "depth.exr", "sha256": sha256(directory / "depth.exr")}})
                controls.append({"path": str(receipt), "sha256": sha256(receipt)})
                (root / f"source-{frame}.png").write_bytes(
                    scoped_visual._encode_png(bytes((200, 100, 50)) * 64, *size, "rgb24"))
            raw = root / "candidate.mp4"
            upscale._ffmpeg("-framerate", 24, "-i", root / "source-%d.png", "-f", "lavfi",
                            "-i", "sine=frequency=660:duration=0.083333", "-c:v", "libx264rgb", "-crf", 0,
                            "-c:a", "aac", raw, timeout=30)
            output = root / "scoped.mp4"
            proof = scoped_visual.composite_motion(raw, output, controls, size, {
                "mode": "hybrid", "allow": [{"region": [0, 0, 1, 1], "attributes": ["appearance"]}]
            }, ["hero"], timeout=30)
            self.assertEqual(proof["protected_objects"]["hero"],
                             {"candidate_changed_pixels": 16, "output_changed_pixels": 0})
            actual = upscale._ffmpeg("-i", output, "-map", "0:v:0", "-pix_fmt", "rgb24", "-f", "rawvideo",
                                     "-", timeout=30)
            expected = [bytes((20 + frame, 45, 80)) if i % 8 == left else bytes((200, 100, 50))
                        for frame, left in enumerate((0, 4)) for i in range(64)]
            self.assertEqual(actual, b"".join(expected))
            stream = ("-map", "0:a:0", "-c:a", "copy", "-f", "adts", "-")
            self.assertEqual(upscale._ffmpeg("-i", output, *stream, timeout=30),
                             upscale._ffmpeg("-i", raw, *stream, timeout=30))

    @unittest.skipUnless(which(str(FFMPEG)) and which(str(FFPROBE)), "requires FFmpeg")
    def test_protected_h3_publishes_only_the_reviewed_composite(self):
        from clapperboard import assemble, image_first, scene_plan, shot_review, upscale

        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            manifest = work.manifest_path("sample")
            source = manifest.parent
            spec = work.manifest("sample")
            visual.save(manifest, spec | {"production": spec["production"] | {
                "scene": "scene.blend", "scene_plan": "scene_plan.json"}})
            scene = source / "scene.blend"
            scene.write_bytes(b"pinned native scene fixture")
            plan = sample_plan()
            plan["shots"][0].update(locked=False, production_strategy={
                "mode": "hybrid", "allow": [{"region": [0, 0, 1, 1], "attributes": ["appearance"]}]})
            plan["object_continuity"] = {"objects": [{"id": "hero", "shots": ["shot_1", "shot_2"]}], "changes": []}
            plan = scene_plan.validate(plan, spec["locked"])
            visual.save(source / "scene_plan.json", plan)
            visual.save(source / "storyboard.json", scene_plan.storyboard(plan))
            scope = {"authority_key": "sample-t2", "objects": {"hero": {
                "parent": None, "anchor": {"world_location": [0, 0, 0]}, "quantity": 1, "shots": ["shot_1", "shot_2"],
                "references": {}}}, "edit_range": [0, 12], "prior_events": {}, "events": []}
            art = work.ROOT / "art"
            art.mkdir()
            for name, data, fmt in (("base.png", bytes((80, 100, 150)) * (320 * 180), "rgb24"),
                                    ("mask.png", bytes([255, 0] * (160 * 180)), "gray")):
                (art / name).write_bytes(scoped_visual._encode_png(data, 320, 180, fmt))
            (art / "depth.exr").write_bytes(b"depth")
            pins = {name: {"path": name, "sha256": sha256(art / name)}
                    for name in ("base.png", "mask.png", "depth.exr")}
            layer_ids = [f"prop-{frame:04d}" for frame in range(12)]
            for frame, run_id in enumerate(layer_ids):
                directory = workflow_commands._run_directory("sample", run_id)
                directory.mkdir(parents=True)
                for name in pins:
                    (directory / name).write_bytes((art / name).read_bytes())
                visual.save(directory / "receipt.json", {"kind": "blender-scene-layers",
                    "binding": {"work": "sample", "shot": "shot_1", "frame": frame, "dimensions": [320, 180],
                                "world_state_sha256": scene_state.authority(plan), "scene_sha256": sha256(scene),
                                "prop_constraints": scope},
                    "base": pins["base.png"], "masks": {"hero": pins["mask.png"]}, "depth": pins["depth.exr"]})
            request = source / "request.json"
            visual.save(request, {"mode": "fl2va", "prompt": "A passing reflection", "prop_layers": layer_ids})
            args = argparse.Namespace(work="sample", shot="shot_1", run_id="film", request=request, backend="tela",
                                      allow_large=False, model_root=art, timeout=60, take="published")

            def render(mode, prompt, path, **options):
                self.assertEqual(sha256(Path(options["first"])), pins["base.png"]["sha256"])
                self.assertEqual(sha256(Path(options["last"])), pins["base.png"]["sha256"])
                self.assertIn("Do not recreate", prompt)
                path.parent.mkdir(parents=True)
                upscale._ffmpeg("-f", "lavfi", "-i", "color=c=red:s=320x180:r=24", "-t", "4.5",
                                "-c:v", "libx264", path, timeout=30)
                return {}

            candidate = "h3-tela-fl2va"
            with (patch.object(theater_semantics, "generation_props", return_value={"shot_1": scope}),
                  patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(art)}),
                  patch("clapperboard.dependencies.require", return_value={"id": candidate}),
                  patch("clapperboard.tela.render", side_effect=render) as engine):
                record = workflow_commands.execute_h3(args)
                self.assertEqual(workflow_commands.execute_h3(args), record)
                engine.assert_called_once()
                self.assertEqual(record["scope_qc"]["protected_objects"]["hero"]["output_changed_pixels"], 0)
                with self.assertRaisesRegex(ValueError, "tiered director ADOPT"):
                    workflow_commands.publish_h3(args)
                checksum = record["outputs"][0]["sha256"]
                t2 = "2" * 64
                signature = {"note": workflow_commands._H3_PROP_REVIEW, "top_k": 1,
                             "candidates": [{"id": "film", "sha256": checksum}]}
                key = director_receipts.key("sample", "review_cascade", signature)
                director_receipts.save("sample", key, "review_cascade", {"status": "COMPLETE"},
                    {"status": "COMPLETE", "T0": [{"id": "film", "status": "PASS"}], "T2": {"key": t2},
                     "decisions": [{"id": "film", "decision": "ADOPT"}]})
                record["decision"] = {"state": "ADOPT", "director_receipt": t2, "provenance": "test-director", "note": "adopt"}
                record["cascade"] = {"key": key, "signature": signature}
                path = workflow_commands._run_directory("sample", "film") / "receipt.json"
                visual.save(path, record)
                published = workflow_commands.publish_h3(args)
                take = Path(published["render"])
                config = shot_review.configuration(take)
                self.assertEqual(config["prop_constraints"]["shot_1"], scope)
                self.assertIsNone(image_first.published_integrity(take, config, shot_id="shot_1")[1]["first_error"])
                cut_report, _, evidence = assemble.prepare_shots("sample", "published", None, None)
                self.assertEqual(cut_report["shots"][0]["status"], "APPROVED", cut_report["shots"][0])
                self.assertEqual(evidence[path], sha256(path))
                layer = workflow_commands._run_directory("sample", layer_ids[0])
                (layer / "base.png").write_bytes(b"replaced")
                with self.assertRaisesRegex(ValueError, "evidence changed"):
                    workflow_commands.publish_h3(args)
                changed, _, _ = assemble.prepare_shots("sample", "published", None, None)
                self.assertEqual(changed["shots"][0]["status"], "PENDING_SOURCE")

    def test_h3_shot_key_ignores_unrelated_shot_revision_and_tracks_local_cues(self):
        plan = {"shots": [{"id": "a", "start": 0, "end": 12}, {"id": "b", "start": 12, "end": 24}],
                "audio_cues": [{"frame": 12, "kind": "beat"}], "world": {"light": "blue"}}
        before = scene_state.h3_shot_pins(plan, plan["shots"][0])
        legacy = {"world_state_sha256": scene_state.authority(plan)}
        plan["shots"][1]["description"] = "Move the other camera"
        plan["audio_cues"][0]["note"] = "Replace the other shot's onset"
        self.assertEqual(scene_state.h3_shot_pins(plan, plan["shots"][0]), before)
        self.assertTrue(workflow_commands._h3_matches_shot(before, plan, plan["shots"][0]))
        self.assertFalse(workflow_commands._h3_matches_shot(legacy, plan, plan["shots"][0]))
        plan["audio_cues"][0]["frame"] = 11
        after = scene_state.h3_shot_pins(plan, plan["shots"][0])
        self.assertEqual(after["h3_shared_sha256"], before["h3_shared_sha256"])
        self.assertNotEqual(after["shot_sha256"], before["shot_sha256"])
        self.assertFalse(workflow_commands._h3_matches_shot(before, plan, plan["shots"][0]))
        plan["world"]["light"] = "red"
        self.assertNotEqual(scene_state.h3_shot_pins(plan, plan["shots"][0])["h3_shared_sha256"],
                            after["h3_shared_sha256"])

    def test_h3_patch_ingress_accepts_current_shot_pins_and_refuses_changed_scene(self):
        from clapperboard import object_continuity, upscale

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            plan = {"shots": [{"id": "a", "start": 0, "end": 1}], "world": {"light": "blue"}}
            binding = {"shot": "a", "frames": 1, "request": {"scope": [0, 0, 1, 1]},
                       **scene_state.h3_shot_pins(plan, plan["shots"][0])}
            video, receipt = root / "clip.mp4", root / "receipt.json"
            video.write_bytes(b"video")
            receipt.write_bytes(b"receipt")
            record = {"kind": "h3-workflow-run", "requires_scoped_compositing": True, "binding": binding}
            args = argparse.Namespace(work="sample", shot="a", h3_run="h3")

            def extract(*args, **kwargs):
                args[-1].with_name("0000.png").write_bytes(b"image")

            with (patch.object(work, "manifest_path", return_value=root / "work.json"),
                  patch.object(work, "manifest", return_value={}),
                  patch.object(object_continuity, "current_plan", return_value=plan),
                  patch.object(workflow_commands, "_review_input", return_value=(receipt, record, video, sha256(video))),
                  patch.object(upscale, "_ffmpeg", side_effect=extract) as decode):
                workflow_commands._stage_h3_patch(args, root)
                workflow_commands._stage_h3_patch(args, root)
                decode.assert_called_once()
                plan["world"]["light"] = "red"
                with self.assertRaisesRegex(ValueError, "scene state"):
                    workflow_commands._stage_h3_patch(args, root)
                decode.assert_called_once()

    def test_h3_mixed_clip_gets_t0_evidence_from_its_verified_shot_binding(self):
        from clapperboard import review_cascade, scene_plan
        from clapperboard.produce import digest

        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            source = work.manifest_path("sample")
            spec = work.manifest("sample")
            visual.save(source, spec | {"production": spec["production"] | {"scene_plan": "scene_plan.json"}})
            plan = sample_plan() | {"audio_cues": [{"frame": 15, "kind": "foley", "note": "Hand touches the table"}]}
            plan = scene_plan.validate(plan, spec["locked"])
            visual.save(source.with_name("scene_plan.json"), plan)
            run = workflow_commands._run_directory("sample", "h3")
            clip = run / "mix" / "video.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"candidate bytes for the boundary test")
            binding = {"work": "sample", "shot": "shot_2", "kind": "video", "count": 1,
                       "world_state_sha256": scene_state.authority(plan), "request": {"mode": "t2va"}}
            visual.save(run / "receipt.json", {"kind": "h3-workflow-run", "binding": binding,
                        "binding_sha256": digest(binding),
                        "outputs": [{"path": "mix/video.mp4", "sha256": sha256(clip)}]})
            args = argparse.Namespace(work="sample", run_id="h3", tiered=True, note="Review the touch", timeout=5)
            with patch.object(review_cascade, "technical_gate", side_effect=ValueError("test media")) as gate:
                result = workflow_commands.review_run(args)
            row = gate.call_args.args[0]
            self.assertEqual(result["status"], "T0_REJECTED")
            self.assertEqual(Path(row["path"]), clip)
            self.assertEqual(row["quality_evidence"]["foley_frames"], [3])
            self.assertEqual(row["quality_evidence"]["lighting"]["status"], "PASS")

    def test_h3_publication_requires_review_of_the_exact_clip(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            checksum = "1" * 64
            signature = {"note": "review", "top_k": 1, "candidates": [{"id": "h3", "sha256": checksum}]}
            key = director_receipts.key("sample", "review_cascade", signature)
            report = {"status": "COMPLETE", "T0": [{"id": "h3", "status": "PASS"}],
                      "T2": {"key": "2" * 64}, "decisions": [{"id": "h3", "decision": "ADOPT"}]}
            director_receipts.save("sample", key, "review_cascade", {"status": "COMPLETE"}, report)
            record = {"decision": {"state": "ADOPT", "director_receipt": "2" * 64},
                      "cascade": {"key": key, "signature": signature}}
            self.assertEqual(workflow_commands._h3_approval("sample", "h3", record, checksum), record["decision"])
            with self.assertRaisesRegex(ValueError, "different video bytes"):
                workflow_commands._h3_approval("sample", "h3", record, "3" * 64)

    def test_h3_does_not_submit_unscoped_generation_for_protected_props(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            source = work.manifest_path("sample")
            spec = work.manifest("sample")
            visual.save(source, spec | {"production": spec["production"] | {"scene_plan": "scene_plan.json"}})
            plan = sample_plan()
            plan["object_continuity"] = {"objects": [{"id": "hero", "shots": ["shot_1"]}], "changes": []}
            visual.save(source.with_name("scene_plan.json"), plan)
            request = source.with_name("request.json")
            visual.save(request, {"mode": "t2va", "prompt": "a pilot turns"})
            args = argparse.Namespace(work="sample", run_id="h3", shot="shot_1", request=request, backend="tela")
            with patch("clapperboard.dependencies.require") as resolve:
                with self.assertRaisesRegex(ValueError, "protected"):
                    workflow_commands.execute_h3(args)
                resolve.assert_not_called()
            self.assertFalse(workflow_commands._run_directory("sample", "h3").exists())

    def test_blockcache_is_refused_before_submitting_to_an_incompatible_runtime(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            source = work.manifest_path("sample")
            spec = work.manifest("sample")
            visual.save(source, spec | {"production": spec["production"] | {"scene_plan": "scene_plan.json"}})
            visual.save(source.with_name("scene_plan.json"), sample_plan())
            request = source.with_name("request.json")
            visual.save(request, {"mode": "t2va", "prompt": "a pilot turns", "acceleration": "blockcache"})
            args = argparse.Namespace(work="sample", run_id="h3", shot="shot_1", request=request, backend="comfy")
            with patch("clapperboard.dependencies.require") as resolve, \
                 patch("clapperboard.tela.blockcache_compatible", return_value=False):
                with self.assertRaisesRegex(ValueError, "prefetch"):
                    workflow_commands.execute_h3(args)
                resolve.assert_not_called()

    def test_scoped_h3_still_obeys_the_protected_prop_authority(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary).resolve()):
            work.new("sample", "Sample", "1", "320x180", 24)
            source = work.manifest_path("sample")
            spec = work.manifest("sample")
            visual.save(source, spec | {"production": spec["production"] | {"scene_plan": "scene_plan.json"}})
            plan = sample_plan()
            plan["object_continuity"] = {"objects": [{"id": "hero", "shots": ["shot_1"]}], "changes": []}
            plan["shots"][0]["production_strategy"] = {
                "mode": "hybrid", "allow": [{"region": [0, 0, 1, 1], "attributes": ["appearance"]}]}
            visual.save(source.with_name("scene_plan.json"), plan)
            request = source.with_name("request.json")
            visual.save(request, {"mode": "t2va", "prompt": "a pilot turns", "scope": [0, 0, 64, 64]})
            args = argparse.Namespace(work="sample", run_id="h3", shot="shot_1", request=request, backend="tela")
            with patch("clapperboard.dependencies.require") as resolve:
                with self.assertRaisesRegex(ValueError, "protected H3 props need context prop-prepare"):
                    workflow_commands.execute_h3(args)
                resolve.assert_not_called()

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

                scope = {"authority_key": "verified", "objects": {"hero": {}}}
                args.run_id = "edit-with-props"
                with patch("clapperboard.theater_semantics.generation_props", return_value={"shot_2": scope}):
                    with self.assertRaisesRegex(ValueError, "fresh Blender layers"):
                        workflow_commands.execute_version(args)
                    record["binding"]["prop_constraints"] = scope
                    record["masks"] = {"hero": record["edit_mask"]}
                    depth = layer / "depth.exr"
                    depth.write_bytes(b"depth")
                    record["depth"] = {"path": depth.name, "sha256": sha256(depth)}
                    visual.save(layer / "receipt.json", record)
                    depth.write_bytes(b"unbound depth")
                    with self.assertRaisesRegex(ValueError, "Layer or candidate evidence changed"):
                        workflow_commands.execute_version(args)
                    worker.assert_called_once()
                    depth.write_bytes(b"depth")
                    result = workflow_commands.execute_version(args)
                    self.assertEqual(result["binding"]["layer"]["sha256"], sha256(layer / "receipt.json"))
                    self.assertEqual(worker.call_count, 2)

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
