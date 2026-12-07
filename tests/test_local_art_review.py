import base64
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from clapperboard import ai_review, art_direction, context_compile, director_providers as providers
from clapperboard import director_receipts, local_art_review, plan_fit, produce, scene_plan, work

# A 1x1 PNG suffices to verify that the payload carries actual image bytes.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+b6iQAAAAASUVORK5CYII=")


class LocalArtReviewTest(unittest.TestCase):
    def setUp(self):
        self.spec = {"director": {"mode": "hybrid", "provider": "antigravity",
                                  "delegates": [{"provider": providers.BASALT, "tasks": ["art_review"]}]}}
        self.schema = plan_fit.review_schema(("fit", "character"), ("s01",))
        self.result = {"fit": {"decision": "ADOPT", "reason": "Lights hold the right third."},
                       "character": {"decision": "REVISE", "reason": "Eye detail obscured.",
                                     "shot": "anchor", "region": "upper right eye",
                                     "change": "Lift the eyelid catchlight.",
                                     "failures": [{"code": "identity", "action": "add_identity_anchor",
                                                   "element": "anchor", "shot": "anchor", "frame": 0,
                                                   "input": "new character anchor receipt"}]}}

    @unittest.skipUnless(produce.FFMPEG.is_file() and produce.FFPROBE.is_file(), "FFmpeg and ffprobe required")
    def test_hash_checked_pictures_and_validated_review_use_only_local_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.png"
            path.write_bytes(PNG)
            image = {"path": str(path), "sha256": produce.sha256(path)}
            request = {"messages": [{"role": "user", "content": "Review the actual images"}],
                       "schema_name": "fitted_pilot_art_review",
                       "review_images": {name: image for name in ("pilot", "character", "color_card")}}
            session = providers.Session(self.spec, progress_dir=Path(tmp))
            response = {"model": ai_review.DEFAULT_MODEL_ALIAS,
                        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(self.result)}}]}
            def vision_server(directory, provenance, **kwargs):
                provenance["vision_enabled"] = True
                return nullcontext("token")

            with patch.object(local_art_review, "_basalt", side_effect=vision_server) as runtime, \
                    patch.object(ai_review, "post_chat", return_value=response) as post, \
                    patch.object(providers, "agent_plan", side_effect=AssertionError("must not invoke primary")):
                self.assertEqual(session.perform("art_review", request, self.schema), self.result)
                payload = post.call_args.args[1]
                compact = payload["response_format"]["json_schema"]["schema"]
                self.assertLess(len(json.dumps(compact)), len(json.dumps(self.schema)))

                def expand(value):
                    if isinstance(value, list):
                        return [expand(item) for item in value]
                    if isinstance(value, dict):
                        if "$ref" in value:
                            return expand(compact["$defs"][value["$ref"].rsplit("/", 1)[-1]])
                        return {key: expand(item) for key, item in value.items() if key != "$defs"}
                    return value

                self.assertEqual(expand(compact), self.schema)
                self.assertEqual((payload["temperature"], payload["seed"]), (0, 42))
                self.assertEqual(payload["messages"][-1]["content"][0],
                                 {"type": "text", "text": "Review the actual images"})
                sent = session.receipt()["delegates"][0]["provider"]["sent_images"]
                for label, part in zip(request["review_images"], payload["messages"][-1]["content"][2::2], strict=True):
                    data = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
                    self.assertEqual(sent[label]["sha256"], hashlib.sha256(data).hexdigest())
                    self.assertEqual((sent[label]["width"], sent[label]["height"]), (1, 1))
                self.assertEqual(session.receipt()["provider"]["name"], "antigravity")
                post.reset_mock()
                runtime.reset_mock()
                path.write_bytes(b"changed")
                with self.assertRaisesRegex(produce.ProduceError, "hash mismatch"):
                    session.perform("art_review", request, self.schema)
                post.assert_not_called()
                runtime.assert_not_called()

    def test_staged_requests_reuse_one_private_basalt_server(self):
        schema = scene_plan._object({"answer": scene_plan._string(100)})
        response = {"model": ai_review.DEFAULT_MODEL_ALIAS, "usage": {"prompt_tokens": 20,
                    "prompt_tokens_details": {"cached_tokens": 12}},
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"ok"}'}}]}
        context = {"messages": [{"role": "system", "content": "Shared system policy."},
                                {"role": "user", "content": "Continue the next shot."}]}
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(local_art_review, "_basalt", return_value=nullcontext("private-token")) as start,
              patch.object(ai_review, "post_chat", return_value=response) as post,
              local_art_review.BasaltBatch() as batch):
            start.assert_not_called()
            for _ in range(2):
                session = providers.Session({"director": providers.initial()}, progress_dir=Path(tmp),
                                            basalt_batch=batch)
                self.assertEqual(session.perform("direct", context, schema), {"answer": "ok"})
                report = session.last_provider
                self.assertEqual(report["request_profile"]["schema"]["prompt_tokens"], 0)
                self.assertEqual(report["usage"]["prompt_tokens_details"]["cached_tokens"], 12)
            start.assert_called_once()
            self.assertEqual([call.args[1]["session_id"] for call in post.call_args_list],
                             ["clapperboard-staged"] * 2)

    def test_motion_review_inlines_sampled_frames_once(self):
        schema = scene_plan._object({"answer": scene_plan._string(100)})
        answer = {"answer": "REVISE: the photo remains in the frame."}
        response = {"model": ai_review.DEFAULT_MODEL_ALIAS,
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
        labels = ("opening", "final")
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}
        context = {"messages": [{"role": "user", "content": "Review the actual shot."}],
                   "review_images": {label: {"time": index, "video_sha256": "source"}
                                     for index, label in enumerate(labels)}}

        def server(directory, provenance, **kwargs):
            # Health and execution provenance do not configure chat serialization.
            provenance.update(vision_enabled=True, encode_review_images=True)
            return nullcontext("token")

        for stage, tier in (("consult", None), ("shot_review", "T1"), ("shot_review", "T2")):
            with (self.subTest(stage=stage, tier=tier),
                  patch.object(local_art_review, "_basalt", side_effect=server),
                  patch.object(local_art_review, "_image", return_value=(image, {})) as prepare,
                  patch.object(ai_review, "post_chat", return_value=response) as post):
                session = providers.Session({"director": providers.initial()})
                self.assertEqual(session.perform("vision", context, schema, stage=stage, tier=tier), answer)
                self.assertEqual(prepare.call_count, len(labels))
                parts = post.call_args.args[1]["messages"][-1]["content"]
                self.assertEqual(parts[0], {"type": "text", "text": "Review the actual shot."})
                self.assertEqual(parts[2::2], [image, image])
                self.assertEqual(session.last_provider["input_mode"], "video_frames")

    def test_policy_and_no_fallback_after_delegate_failure(self):
        self.assertTrue(providers.Session(self.spec).has_delegate("art_review"))
        dormant = {"director": self.spec["director"] | {"mode": "cinematic"}}
        self.assertFalse(providers.Session(dormant).has_delegate("art_review"))
        invalid = {"director": {"provider": "antigravity",
                                "delegates": [{"provider": providers.HTTP, "tasks": ["art_review"]}]}}
        with self.assertRaises(providers.ProviderPolicyError):
            providers.Session(invalid)
        with patch.object(local_art_review, "plan", side_effect=providers.ProviderUnavailable("fixture")), \
                patch.object(providers, "agent_command", side_effect=AssertionError("must not invoke primary")):
            with self.assertRaisesRegex(providers.ProviderUnavailable, "fixture"):
                providers.Session(self.spec).perform("art_review", {}, self.schema)

    def test_explicit_primary_binds_the_model_and_records_text_resources(self):
        spec = {"director": providers.initial(providers.BASALT)}
        self.assertEqual(providers.initial(), providers.initial(providers.BASALT))
        with tempfile.TemporaryDirectory() as tmp:
            session = providers.Session(spec, progress_dir=Path(tmp))
            schema = {"type": "object", "required": ["answer"], "additionalProperties": False,
                      "properties": {"answer": {"type": "string"}}}
            context = {"messages": [{"role": "user", "content": "What is the locked timeline?"}]}
            response = {"model": ai_review.DEFAULT_MODEL_ALIAS, "usage": {"prompt_tokens": 8},
                        "choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"Five seconds."}'}}]}
            def fake_basalt(directory, provenance, **kwargs):
                provenance["resources"] = {"peak_vram_mib": 400}
                return nullcontext("token")

            with (
                patch.object(local_art_review, "_basalt", side_effect=fake_basalt),
                patch.object(ai_review, "post_chat", return_value=response) as post,
            ):
                self.assertEqual(session.perform("chat", context, schema, model="other"),
                                 {"answer": "Five seconds."})
            self.assertEqual(post.call_args.args[1]["model"], ai_review.DEFAULT_MODEL_ALIAS)
            identity = session.receipt()["provider"]
            self.assertEqual((identity["name"], identity["input_mode"]), (providers.BASALT, "text"))
            self.assertEqual(identity["usage"], response["usage"])
            self.assertEqual(identity["resources"]["peak_vram_mib"], 400)
            checked = providers.plan_provenance(session.receipt())
            scene_plan._validate_director_provenance(checked | {"result": "OK"})
            self.assertEqual(checked["provider"]["name"], providers.BASALT)
            self.assertNotIn("resources", checked["provider"])

    def test_revise_requires_region_and_known_shot(self):
        for bad in ({"shot": "unknown"}, {"region": None}):
            invalid = self.result | {"character": self.result["character"] | bad}
            with self.assertRaises(ValueError):
                providers.check_shape(invalid, self.schema)

    def test_fit_review_binds_previous_verdict_to_request_receipt_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)):
            root = Path(tmp)
            manifest = root / "work.json"
            spec = self.spec | {"title": "Lantern", "locked": {}, "production": {"scene_plan": "plan.json"}}
            produce.write_json(manifest, spec)
            direction = dict.fromkeys(("theme", "visual_language", "color_script", "camera_style",
                                       "lighting_motivation", "locks"), "fixture")
            direction["source"] = {"sha256": "e" * 64}
            fit = root / "fit.json"
            produce.write_json(fit, {"adjustments": [], "art_direction_sha256": art_direction.version_hash(direction)})
            plan = root / "plan.json"
            produce.write_json(plan, {"intent_fit": {"receipt": str(fit), "sha256": produce.sha256(fit)},
                                      "shots": [{"id": "s01"}]})
            pilot = root / "pilot_contact.jpg"
            pilot.write_bytes(PNG)
            produce.write_json(root / "render_config.json", {
                "plugins": {"renderer": {"scene_plan": {"sha256": produce.sha256(plan)}}}})
            previous_key = "b" * 64
            previous = {"fit": {"decision": "REVISE", "reason": "The warm spill clips the subject.",
                                "shot": "s01", "region": "warm spill", "change": "Widen the cone."}}
            rubric = {"status": "VERIFIED_RUBRIC", "ref": "lesson:fixture", "conclusion": "Check the spill."}

            def perform(session, task, request, schema, **options):
                session.last_provider = {"sent_images": {"pilot": {"source_sha256": produce.sha256(pilot)}}}
                options["validate"]({"fit": self.result["fit"]})
                return {"fit": self.result["fit"]}

            with (patch.object(work, "manifest", return_value=spec),
                  patch.object(work, "manifest_path", return_value=manifest),
                  patch.object(work, "run_dir", return_value=root),
                  patch.object(scene_plan, "validate", side_effect=lambda value, locked: value),
                  patch.object(art_direction, "active", return_value=direction),
                  patch.object(art_direction, "anchor_references", return_value=[]),
                  patch.object(plan_fit, "_review_sheet", return_value=pilot) as prepare,
                  patch.object(plan_fit, "_review_anchors", return_value=({}, {})),
                  patch.object(context_compile, "compile_context", return_value={"context": {"evidence": [rubric]}}),
                  patch.object(providers.Session, "perform", autospec=True, side_effect=perform) as model):
                receipt = director_receipts.save("lantern", previous_key, "art_review", previous, {
                    "take": "old", "fit_sha256": "a" * 64, "source_contact": {"sha256": "c" * 64},
                    "provenance": {"name": providers.BASALT}})
                with patch.object(director_receipts, "key", wraps=director_receipts.key) as key:
                    report = plan_fit.review("lantern", "new", previous_review=previous_key)
                review_inputs = key.call_args_list[0].args[2]
                prompt = model.call_args.args[2]["messages"]
                self.assertIn("visible evidence", prompt[0]["content"])
                body = json.loads(prompt[1]["content"])
                self.assertEqual(body["previous_fit_review"], report["previous_fit_review"])
                self.assertEqual(body["previous_fit_review"]["verdict"], previous["fit"])
                self.assertEqual(body["previous_fit_review"]["result_sha256"], receipt["result_sha256"])
                self.assertEqual(body["verified_review_rubric"], [rubric])
                self.assertEqual(plan_fit.review("lantern", "new", previous_review=previous_key), report)
                self.assertEqual(model.call_count, 1)
                with self.assertRaisesRegex(produce.ProduceError, "completed.*Qwen4"):
                    plan_fit.review("lantern", "new", previous_review="d" * 64)
                self.assertEqual(model.call_count, 1)

                legacy_key = director_receipts.key(
                    "lantern", "art_review", review_inputs | {"images": report["evidence"]})
                legacy_report = {key: value for key, value in report.items() if key != "result"}
                legacy_report["key"] = legacy_key
                director_receipts.save("lantern", legacy_key, "art_review", report["result"], legacy_report)
                legacy_file = director_receipts.attempt_directory("lantern", legacy_key) / "receipt.json"
                legacy_bytes = legacy_file.read_bytes()

                relocated = root / "other-checkout" / "contact.png"
                relocated.parent.mkdir()
                relocated.write_bytes(pilot.read_bytes())
                prepare.return_value = relocated
                self.assertEqual(plan_fit.review("lantern", "new", previous_review=previous_key)["key"], report["key"])
                self.assertEqual(model.call_count, 1)
                self.assertNotEqual(legacy_key, report["key"])

                current_file = director_receipts.attempt_directory("lantern", report["key"]) / "receipt.json"
                current_file.unlink()
                cached = plan_fit.review("lantern", "new", previous_review=previous_key)
                self.assertEqual(cached["key"], legacy_key)
                self.assertEqual(cached["result"], report["result"])
                self.assertEqual(model.call_count, 1)
                self.assertEqual(legacy_file.read_bytes(), legacy_bytes)
                self.assertFalse(current_file.exists())
