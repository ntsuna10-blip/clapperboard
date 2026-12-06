from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from clapperboard import ai_review, dependencies, produce, strata_runtime
from clapperboard import director_providers as providers


class StrataRoutingTests(TestCase):
    def test_basalt_remains_active_without_an_explicit_alias(self):
        legacy = {"director": {"provider": providers.BASALT}}
        with patch.object(strata_runtime, "selected_provider", return_value=providers.BASALT):
            self.assertEqual(providers.stage_provider(legacy, "plan")["provider"], providers.BASALT)
            self.assertEqual(providers.stage_provider(legacy, "shot_review", tier="T1")["provider"],
                             providers.BASALT)

    def test_explicit_legacy_alias_uses_strata_for_both_tiers_and_storyboards(self):
        legacy = {"director": {"provider": providers.BASALT, "providers": {
            providers.BASALT: {"alias_to": "local-qwen4-strata"},
        }}}
        for stage, tier in (("shot_review", "T1"), ("shot_review", "T2"), ("staged_direction", None)):
            with self.subTest(stage=stage, tier=tier):
                route = providers.stage_provider(legacy, stage, tier=tier)
                self.assertEqual(route["provider"], "local-qwen4-strata")
        self.assertEqual(legacy["director"]["provider"], providers.BASALT)

    def test_explicit_strata_provider_is_image_capable(self):
        spec = {"director": {"provider": "local-qwen4-strata"}}
        route = providers.stage_provider(spec, "art_review", tier="T2")
        self.assertEqual(route, {"provider": "local-qwen4-strata", "reason": "primary_final_review"})

    def test_install_switch_routes_legacy_and_tiers_without_changing_work(self):
        settings = {"local_qwen4_provider": providers.STRATA}
        legacy = {"director": {"provider": providers.BASALT}}
        remote = {"director": {"provider": "claude"}}
        with patch.object(strata_runtime.tool_paths, "settings", return_value=settings):
            self.assertEqual(providers.Session(legacy).route("plan")["provider"], providers.STRATA)
            self.assertEqual(providers.Session({}).route("plan")["provider"], providers.STRATA)
            self.assertEqual(providers.stage_provider(remote, "shot_review", tier="T1")["provider"], providers.STRATA)
            self.assertEqual(providers.stage_provider(remote, "plan")["provider"], "claude")
            self.assertEqual(providers.Session({}, endpoint="http://127.0.0.1:8000").route("plan")["provider"],
                             providers.HTTP)
            in_flight = providers.Session(legacy)
            settings["local_qwen4_provider"] = providers.BASALT
            self.assertEqual(providers.Session(legacy).route("plan")["provider"], providers.BASALT)
            self.assertEqual(in_flight.route("plan")["provider"], providers.STRATA)
        self.assertEqual(legacy, {"director": {"provider": providers.BASALT}})

    def test_resolver_does_not_silently_roll_back_a_missing_strata_runtime(self):
        with TemporaryDirectory() as temp, patch.object(
            strata_runtime, "selected_provider", return_value=providers.STRATA,
        ), patch.object(strata_runtime, "runtime_root", return_value=Path(temp)):
            result = dependencies.resolve("vision_review", hw={}, _roots=[Path(temp)])
        self.assertEqual(result["id"], "strata-qwen4-35b")
        self.assertFalse(result["ready"])



class StrataIntegrityTests(TestCase):
    def test_staged_config_remains_immutable_and_profile_enables_mtp(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "strata.json"
            base = {field: ["--prefill", "4096", "--kv", "int8"] for field in ("args", "user_args", "args_written")}
            produce.write_json(path, base | {"drafting": "off", "vision": {"gpu": False}})
            before = path.read_bytes()
            tuned = strata_runtime.production_config(path)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual((tuned["reasoning_effort"], tuned["drafting"], tuned["vision"]["gpu"]),
                             ("off", "mtp", False))
            for field in base:
                self.assertEqual(tuned[field], ["--prefill", str(strata_runtime.PREFILL), "--kv", "int8"])

    def test_preflight_reuses_existing_hash_receipts_and_refuses_changed_model(self):
        with TemporaryDirectory() as temp, patch.object(strata_runtime.tool_paths, "models_root", return_value=Path(temp)):
            root = Path(temp) / "runtime"
            config = root / "install/run.json"
            config.parent.mkdir(parents=True)
            config.write_text("{}", encoding="utf-8")
            model = Path(temp) / "Qwen/Qwen4-35B-A3B-Strata/weight.gguf"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"GGUFverified")
            produce.write_json(config.with_name("integrity.json"), {
                "schema": "clapperboard-strata-stage-integrity/1", "work_config_sha256": produce.sha256(config),
                "models": {model.name: produce.sha256(model)}})
            self.assertEqual(strata_runtime.preflight(root, config)[model.name]["mode"], "full")
            self.assertEqual(strata_runtime.preflight(root, config)[model.name]["mode"], "sampled-cache")
            model.write_bytes(b"GGUFmodified")
            with self.assertRaisesRegex(produce.ProduceError, "MODEL_SHA256_MISMATCH"):
                strata_runtime.preflight(root, config)

    def test_native_strata_schema_rejection_enters_existing_validation_retry(self):
        detail = 'Strata returned {"error":{"type":"structured_output_failed","message":"schema at /shots/0/description"}}'
        error = produce.ProduceError(detail)
        error.__cause__ = HTTPError("http://127.0.0.1:18089", 502, "Bad Gateway", {}, None)
        context = {"messages": [{"role": "user", "content": "Generate a draft"}]}
        options = {"model": strata_runtime.MODEL, "endpoint": "http://127.0.0.1:18089", "timeout": 1}
        with patch.object(ai_review, "post_chat", side_effect=error):
            with self.assertRaisesRegex(ValueError, "/shots/0/description"):
                providers.openai_plan("direct", context, {"type": "object"}, options | {"strata_schema": True})
            with self.assertRaises(providers.ProviderUnavailable):
                providers.openai_plan("direct", context, {"type": "object"}, options)

    def test_strata_reasoning_is_off_except_for_the_explicit_low_retry(self):
        context = {"messages": [{"role": "user", "content": "Generate a draft"}], "legacy_text": True}
        options = {"model": strata_runtime.MODEL, "endpoint": "http://127.0.0.1:18089",
                   "timeout": 1, "strata_schema": True}
        reply = {"model": strata_runtime.MODEL, "choices": [{"message": {"content": "OK"}}]}
        for requested, expected in (({"no_thinking": True}, "none"), ({"strata_reasoning_effort": "low"}, "low")):
            with patch.object(ai_review, "post_chat", return_value=reply) as post:
                providers.openai_plan("direct", context | requested, None, options)
                body = post.call_args.args[1]
                self.assertEqual(body["reasoning_effort"], expected)
                self.assertEqual(body.get("reasoning_budget_tokens"), 768 if expected == "low" else None)
