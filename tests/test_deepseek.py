import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from clapperboard import director_providers as providers, work


SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}},
          "required": ["answer"], "additionalProperties": False}
CONTEXT = {"messages": [{"role": "user", "content": "A lighthouse waits."}], "max_tokens": 100}
USAGE = {"prompt_tokens": 100, "prompt_cache_hit_tokens": 40, "prompt_cache_miss_tokens": 60,
         "completion_tokens": 20, "completion_tokens_details": {"reasoning_tokens": 4},
         "total_tokens": 120}


def response(content='{"answer":"Beacon"}'):
    return {"id": "test-response", "model": "deepseek-flash", "usage": USAGE,
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for setting in (patch.object(work, "ROOT", Path(folder.name)),
                        patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fake-key-for-unit-test"})):
            setting.start()
            self.addCleanup(setting.stop)

    def spec(self, *, delegate=False, **settings):
        director = {"mode": "hybrid", "provider": "deepseek"}
        if delegate:
            director = {"mode": "hybrid", "provider": "antigravity",
                        "delegates": [{"provider": "deepseek", "tasks": ["scene_plan"]}]}
        return {"work_id": "test-work", "director": director, "external_providers": {
            "deepseek": {"enabled": True, "allow_transfer": True, "work_limit": "2",
                         "day_limit": "2", **settings}}}

    def test_principal_uses_openai_transport_with_deepseek_format_and_records_usage(self):
        with patch.object(providers.ai_review, "post_chat", return_value=response()) as post:
            session = providers.Session(self.spec())
            result = session.perform("direct", CONTEXT, SCHEMA)
        self.assertEqual(result, {"answer": "Beacon"})
        url, body = post.call_args.args
        self.assertEqual(url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertIn("JSON", " ".join(message["content"] for message in body["messages"]))
        self.assertEqual(body["max_tokens"], 100)
        self.assertEqual(post.call_args.kwargs["api_key"], "fake-key-for-unit-test")
        receipt = session.receipt()
        self.assertEqual(receipt["provider"]["name"], "deepseek")
        charge = receipt["external_requests"][0]
        self.assertEqual(charge["usage"]["reasoning_tokens"], 4)
        self.assertEqual(charge["usage"]["prompt_cache_hit_tokens"], 40)
        self.assertEqual(charge["estimated_cost_usd"], "0.00004224")
        self.assertNotIn("fake-key-for-unit-test", repr(receipt))

    def test_hybrid_delegate_never_uses_generic_model_override(self):
        with patch.object(providers.ai_review, "post_chat", return_value=response()) as post:
            session = providers.Session(self.spec(delegate=True))
            self.assertEqual(session.perform("scene_plan", CONTEXT, SCHEMA, model="local-model"),
                             {"answer": "Beacon"})
        self.assertEqual(post.call_args.args[1]["model"], "deepseek-flash")
        self.assertEqual(session.receipt()["delegates"][0]["provider"]["name"], "deepseek")
        self.assertEqual(session.task_provider("art_direction"), "antigravity")

    def test_director_use_enable_changes_only_the_explicit_permission(self):
        work.new("test-work", "A lighthouse waits", "1", "64x48", 24)
        with patch.object(providers.ai_review, "post_chat") as post:
            providers.use("test-work", "deepseek", enable=True)
        post.assert_not_called()
        spec = work.manifest("test-work")
        self.assertEqual(spec["external_providers"]["deepseek"],
                         {"enabled": True, "allow_transfer": False, "work_limit": "0", "day_limit": "0"})
        self.assertEqual(spec["director"]["provider"], "deepseek")

    def test_consent_budget_and_local_mode_block_before_transport(self):
        specs = [self.spec(allow_transfer=False), self.spec(enabled=False), self.spec(work_limit="0.001"),
                 self.spec(day_limit="0.001")]
        local = self.spec()
        local["director"]["mode"] = "local"
        specs.append(local)
        for spec in specs:
            with self.subTest(spec=spec), patch.object(providers.ai_review, "post_chat") as post:
                session = providers.Session(spec)
                with self.assertRaises(providers.ProviderPolicyError):
                    session.perform("direct", CONTEXT, SCHEMA)
                post.assert_not_called()

    def test_ambiguous_and_invalid_outputs_have_distinct_budget_treatment(self):
        spec = self.spec(work_limit="0.4")
        with patch.object(providers.ai_review, "post_chat", return_value=response("not JSON")) as post:
            session = providers.Session(spec)
            with self.assertRaises(ValueError):
                session.perform("direct", CONTEXT, SCHEMA)
            self.assertEqual(session.receipt()["external_requests"][0]["estimated_cost_usd"], "0.00004224")
            post.side_effect = TimeoutError("fake-key-for-unit-test")
            with self.assertRaisesRegex(providers.ProviderUnavailable, "DeepSeek") as failure:
                session.perform("direct", CONTEXT, SCHEMA)
            self.assertNotIn("fake-key-for-unit-test", str(failure.exception))
            with self.assertRaises(providers.ProviderPolicyError):
                session.perform("direct", CONTEXT, SCHEMA)
        self.assertEqual(post.call_count, 2)

    def test_confirmed_quota_rejection_releases_budget_and_hides_error_body(self):
        spec = self.spec(work_limit="0.4")
        for _ in range(2):
            error = HTTPError("https://api.deepseek.com/chat/completions", 402, "balance", None,
                              io.BytesIO(b"fake-key-for-unit-test"))
            error.close()
            wrapped = providers.ProduceError("fake-key-for-unit-test")
            wrapped.__cause__ = error
            with patch.object(providers.ai_review, "post_chat", side_effect=wrapped):
                session = providers.Session(spec)
                with self.assertRaises(providers.ProviderUnavailable) as failure:
                    session.perform("direct", CONTEXT, SCHEMA)
                self.assertEqual(failure.exception.reason, "quota")
                self.assertNotIn("fake-key-for-unit-test", str(failure.exception))
                self.assertEqual(session.receipt()["external_requests"][0]["billing_status"], "rejected")

    def test_catalogue_changes_invalidate_receipt_identity(self):
        path = work.ROOT / "models.json"
        catalogue = providers.deepseek.catalogue()
        path.write_text(json.dumps(catalogue), encoding="utf-8")
        spec = self.spec(catalog_path=str(path))
        before = providers.receipt_selection(spec)
        catalogue["models"]["deepseek-flash"]["prices"]["peak"]["output"] = "1.30"
        path.write_text(json.dumps(catalogue), encoding="utf-8")
        after = providers.receipt_selection(spec)
        self.assertNotEqual(before["deepseek"]["catalogue_sha256"], after["deepseek"]["catalogue_sha256"])

    def test_credential_echo_is_rejected_even_with_json_escapes(self):
        content = '{"answer":"fake\\u002dkey-for-unit-test"}'
        with patch.object(providers.ai_review, "post_chat", return_value=response(content)):
            session = providers.Session(self.spec())
            with self.assertRaisesRegex(ValueError, "credential") as failure:
                session.perform("direct", CONTEXT, SCHEMA)
        self.assertNotIn("fake-key-for-unit-test", str(failure.exception))
        self.assertIsNone(session.last_candidate)

    def test_optional_live_catalogue_only_gets_model_ids(self):
        result = io.BytesIO(b'{"data":[{"id":"deepseek-flash"},{"id":"deepseek-v4-pro"}]}')
        with patch.object(providers.deepseek, "build_opener") as build:
            build.return_value.open.return_value = result
            self.assertEqual(providers.deepseek.live_models(), ["deepseek-flash", "deepseek-v4-pro"])
        request, = build.return_value.open.call_args.args
        self.assertEqual((request.get_method(), request.full_url, request.data),
                         ("GET", "https://api.deepseek.com/models", None))

    def test_deepseek_delegate_timeout_does_not_invoke_primary(self):
        session = providers.Session(self.spec(delegate=True))
        with patch.object(providers.ai_review, "post_chat", side_effect=TimeoutError), \
                patch.object(providers, "agent_command") as agent:
            with self.assertRaises(providers.ProviderUnavailable):
                session.perform("scene_plan", CONTEXT, SCHEMA)
        agent.assert_not_called()

    def test_only_vision_model_accepts_embedded_image_input(self):
        parts = [{"type": "text", "text": "Read this image"},
                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1hZ2U="}}]
        context = {"messages": [{"role": "user", "content": parts}], "max_tokens": 100}
        with patch.object(providers.ai_review, "post_chat", return_value=response()) as post:
            vision = providers.Session(self.spec())
            self.assertEqual(vision.perform("vision", context, SCHEMA), {"answer": "Beacon"})
            self.assertEqual(post.call_args.args[1]["messages"][-1]["content"], parts)
            text = providers.Session(self.spec(model="deepseek-v4-pro"))
            with self.assertRaises(providers.ProviderPolicyError):
                text.perform("vision", context, SCHEMA)
            post.assert_called_once()

    def test_request_blocks_other_external_credentials_before_transfer(self):
        context = {"messages": [{"role": "user", "content": "Found fake-comfy-unit-key in input."}]}
        with patch.dict(os.environ, {"COMFY_CLOUD_API_KEY": "fake-comfy-unit-key"}), \
                patch.object(providers.ai_review, "post_chat") as post:
            session = providers.Session(self.spec())
            with self.assertRaises(providers.ProviderPolicyError) as failure:
                session.perform("direct", context, SCHEMA)
        self.assertNotIn("fake-comfy-unit-key", str(failure.exception))
        self.assertEqual(session.receipt().get("external_requests"), None)
        post.assert_not_called()
