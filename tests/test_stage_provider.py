import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from clapperboard import director_providers as providers, local_art_review, staged_direction, workflow_commands, work


class TestStageProvider(TestCase):
    def test_primary_routes_every_supported_stage_without_starting_basalt(self):
        spec = {"director": providers.initial("antigravity")}
        context = {"messages": [], "review_images": {"pilot": {"sha256": "test"}}}
        with (patch.object(providers.Session, "_adapter", return_value=(
                lambda *args: {"answer": "ok"}, {}, {"name": "antigravity"})) as adapter,
              patch.object(local_art_review, "BasaltBatch") as batching,
              patch.object(staged_direction, "_draft", return_value=({}, {}))):
            for stage, task in (("plan", "scene_plan"), ("shot_review", "vision"),
                                ("art_review", "art_review"), ("consult", "chat")):
                request = {} if stage in ("plan", "consult") else context
                session = providers.Session(spec)
                session.perform(task, request, {}, stage=stage)
                self.assertEqual(session.receipt()["stage_providers"][stage]["provider"], "antigravity")
            staged_direction.draft(spec, {}, {}, providers.Session(spec), "direct")
            self.assertTrue(all(call.args[0] == "antigravity" for call in adapter.call_args_list))
            batching.assert_not_called()

    def test_capability_fallback_and_explicit_basalt_primary(self):
        spec = {"director": providers.initial("claude")}
        request = {"messages": [], "review_images": {"pilot": {"sha256": "test"}}}
        with patch.object(local_art_review, "plan", return_value={}) as model:
            session = providers.Session(spec)
            session.perform("vision", request, {}, stage="shot_review")
            self.assertEqual(session.receipt()["stage_providers"]["shot_review"],
                             {"provider": providers.BASALT, "reason": "missing_image_capability"})
            local = providers.Session({"director": {"provider": providers.BASALT}})
            local.perform("direct", {"messages": []}, {}, stage="plan")
            self.assertEqual(local.receipt()["stage_providers"]["plan"]["reason"], "primary_director")
            self.assertEqual(model.call_count, 2)

    def test_local_fallback_only_before_inference_and_with_consent(self):
        spec = {"director": {"provider": "claude", "allow_local_fallback": True}}
        with patch.object(local_art_review, "plan", return_value={}) as local:
            session = providers.Session(spec)
            session.perform("direct", {"messages": []}, {}, stage="plan")
            self.assertEqual(session.last_stage_route["reason"], "primary_not_authorized_local_fallback")
            local.assert_called_once()
        spec["director"]["providers"] = {"claude": {"enabled": True}}
        with (patch.object(providers, "agent_command", return_value=["fixture"]),
              patch.object(providers, "cli_run", return_value="fixture-version"),
              patch.object(providers, "agent_plan", side_effect=providers.ProviderUnavailable("timeout", reason="timeout")),
              patch.object(local_art_review, "plan") as local):
            with self.assertRaises(providers.ProviderUnavailable):
                providers.Session(spec).perform("direct", {"messages": []}, {}, stage="plan")
            local.assert_not_called()

    def test_workflow_review_uses_authorized_primary_and_status_records_it(self):
        with TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)):
            work.new("film", "A lantern", "1", "32x32", 24, provider="antigravity")
            providers.use("film", "antigravity", enable=True)
            providers.authorize_review_read("film", "fixture")
            image = work.ROOT / "runs/works/film/render.png"
            image.parent.mkdir(parents=True, exist_ok=True)
            image.write_bytes(b"fixture image")
            pin = hashlib.sha256(image.read_bytes()).hexdigest()
            args = SimpleNamespace(work="film", note="Lantern", timeout=30, run_id="fixture")
            with (patch.object(providers, "agent_command", return_value=["fixture-agy"]),
                  patch.object(providers, "cli_run", return_value="fixture-version"),
                  patch.object(providers, "agent_plan", return_value={"decision": "ADOPT", "note": "Visible"}) as model,
                  patch.object(local_art_review, "plan") as local):
                decision, report = workflow_commands._review_candidate(args.work, args, image, pin)
            self.assertEqual(decision["decision"], "ADOPT")
            self.assertEqual(model.call_args.args[1]["review_images"]["workflow_output"]["sha256"], pin)
            local.assert_not_called()
            self.assertEqual(report["stage_providers"]["shot_review"]["provider"], "antigravity")
            self.assertEqual(providers.status("film")["last_stage_providers"]["shot_review"]["reason"], "primary_director")

    def test_deepseek_visual_route_uses_pinned_model_modalities(self):
        spec = {"director": {"provider": "deepseek"}}
        self.assertEqual(providers.stage_provider(spec, "shot_review")["provider"], "deepseek")
        spec["external_providers"] = {"deepseek": {"model": "deepseek-v4-pro"}}
        self.assertEqual(providers.stage_provider(spec, "shot_review"),
                         {"provider": providers.BASALT, "reason": "missing_image_capability"})
