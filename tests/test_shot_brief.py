import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from clapperboard import ai_review, director_providers as providers, director_receipts, plugins, visual, work
from clapperboard.produce import ProduceError


class TestShotBrief(unittest.TestCase):
    def test_cli_retrieves_three_facets_with_sources_for_selected_shot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root / "board.json"
            shots = [{"id": "A", "description": "neon"},
                     {"id": "B", "description": "景深、留白、側光"}]
            visual.save(board, {"shots": shots})
            index = root / "sources" / "test" / "records.jsonl"
            index.parent.mkdir(parents=True)
            source = {"origin": "https://example.invalid/source", "path": "README.md",
                      "version": "revision", "license": "MIT", "sha256": "a" * 64}
            records = [
                {"id": f"test:{i}", "sha256": str(i), "prompt": phrase, "tags": [],
                 "models": ["different-engine"], "sources": [source], "facets": {facet: [phrase]}}
                for i, (facet, phrase) in enumerate(
                    zip(visual.SHOT_FACETS, ("shallow depth of field", "negative space", "warm side light"))
                )
            ]
            original = "".join(json.dumps(record) + "\n" for record in records).encode()
            index.write_bytes(original)
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                visual.cli(["--library", str(root / "sources"), "shot-brief", str(board), "--shot", "B"])
            brief = json.loads(stdout.getvalue())
            self.assertEqual(brief["mode"], "retrieval")
            self.assertEqual(brief["shot"], shots[1])
            self.assertEqual(brief["storyboard"]["sha256"], visual.digest(board.read_bytes()))
            for facet, row in zip(visual.SHOT_FACETS, records):
                match, = brief["facets"][facet]
                self.assertEqual(match["id"], row["id"])
                self.assertEqual(match["sources"], [source])
                self.assertGreater(match["score"], 0)
            self.assertEqual(index.read_bytes(), original)
            self.assertEqual(list(index.parent.iterdir()), [index])
            with self.assertRaisesRegex(ValueError, "鏡頭 ID"):
                visual.shot_brief(board, "C", records, 3)

    def test_local_model_keeps_citations_and_fails_when_art_is_unavailable(self):
        brief = {
            "shot": {"id": "B", "description": "側光"},
            "mode": "retrieval",
            "facets": {"攝影": [], "構圖": [], "燈光": [{"fragment": "side light", "sources": ["source"]}]},
        }
        endpoint = ai_review.DEFAULT_BASALT_ENDPOINT
        directions = {"攝影": "", "構圖": "", "燈光": "使用側光勾勒輪廓。"}
        reply = {"choices": [{"message": {"content": json.dumps(directions)}}]}
        with patch.object(ai_review, "post_chat", return_value=reply) as call:
            enriched = visual.enrich_shot_brief(brief, endpoint, 2)
            self.assertEqual(enriched["mode"], "model")
            self.assertEqual(enriched["directions"], directions)
            self.assertEqual(enriched["facets"], brief["facets"])
            url, payload = call.call_args.args
            self.assertEqual(url, endpoint + "/v1/chat/completions")
            self.assertEqual(payload["model"], ai_review.DEFAULT_MODEL_ALIAS)
            with self.assertRaises(ProduceError):
                visual.enrich_shot_brief(brief, "https://example.invalid", 2)
            call.assert_called_once()
        with patch.object(ai_review, "post_chat", side_effect=ProduceError("offline")):
            with self.assertRaises(ProduceError):
                visual.enrich_shot_brief(brief, endpoint, 2)
        with patch.object(ai_review, "post_chat", return_value={"choices": []}):
            with self.assertRaises(ProduceError):
                visual.enrich_shot_brief(brief, endpoint, 2)

    def test_hybrid_primary_authors_shot_suggestions_despite_vision_delegate(self):
        brief = {
            "shot": {"id": "B", "description": "側光"},
            "mode": "retrieval",
            "facets": {"攝影": [], "構圖": [], "燈光": [{"fragment": "side light"}]},
        }
        spec = {"director": {"mode": "hybrid", "provider": "fixture",
                             "providers": {"fixture": {"enabled": True}},
                             "delegates": [{"provider": providers.HTTP, "tasks": ["vision"]}]}}
        suggestions = {"攝影": "", "構圖": "", "燈光": "以側光勾勒剪影。"}

        def plan(task, context, schema, options):
            self.assertEqual(task, "art_brief_answer")
            return suggestions

        delegated = {"攝影": "", "構圖": "", "燈光": "這是輔助模型的選擇。"}
        reply = {"choices": [{"message": {"content": json.dumps(delegated)}}]}
        with (patch.object(providers, "entry", side_effect=lambda name: object() if name == "fixture" else None),
              patch.object(plugins, "load", return_value=(plan, {"dist_version": "2.3"})),
              patch.object(ai_review, "post_chat", return_value=reply)):
            self.assertEqual(visual.enrich_shot_brief(brief, None, 2, spec=spec)["directions"], suggestions)

    def test_creative_compose_does_not_return_rules_when_model_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "SKILL.md"
            skill.write_text("Rewrite the prompt", encoding="utf-8")
            skill.with_name("LICENSE").write_text("MIT License", encoding="utf-8")
            args = SimpleNamespace(intent="side light", model="krea2", from_run=None,
                                   lock=[], select=[], output=None, endpoint=ai_review.DEFAULT_BASALT_ENDPOINT,
                                   rewrite_skill=skill, rewrite_model=None)
            facets = visual.load(visual.CONFIG / "facets.json")
            profiles = visual.load(visual.CONFIG / "models.json")
            with patch.object(ai_review, "post_chat", side_effect=ProduceError("offline")):
                with self.assertRaises(ProduceError):
                    visual.compose(args, facets, profiles, [])

    def test_convert_only_changes_whitespace_and_preserves_locked_text(self):
        args = ["--library", "missing-test-library", "compose", "side light", "--model", "sdxl",
                "--lock", "燈光=warm amber", "--endpoint", ai_review.DEFAULT_BASALT_ENDPOINT,
                "--rewrite-model", "fixture-formatting-model", "--convert"]
        formatted = "side light,\nwarm amber"
        reply = {"choices": [{"message": {"content": json.dumps({"positive": formatted})}}]}
        with patch.object(ai_review, "post_chat", return_value=reply) as call:
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                visual.cli(args)
            result = json.loads(stdout.getvalue())
        self.assertEqual(result["positive"], formatted)
        self.assertEqual(result["locks"], {"燈光": "warm amber"})
        self.assertEqual(result["rewrite"]["model"], "fixture-formatting-model")
        self.assertEqual(call.call_args.args[1]["response_format"]["json_schema"]["name"], "prompt_conversion")

        reply["choices"][0]["message"]["content"] = '{"positive":"replace side light, warm amber"}'
        with patch.object(ai_review, "post_chat", return_value=reply):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failed:
                visual.cli(args)
        self.assertEqual(failed.exception.code, 1)

    def test_hybrid_compose_delegates_only_faithful_formatting(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)):
            root = Path(tmp)
            manifest = work.manifest_path("lantern")
            manifest.parent.mkdir(parents=True)
            visual.save(manifest, {"schema": work.SPEC_SCHEMA, "director": {
                "mode": "hybrid", "provider": "fixture", "providers": {"fixture": {"enabled": True}},
                "delegates": [{"provider": providers.HTTP, "tasks": ["formatting"]}],
            }})
            skill = root / "SKILL.md"
            skill.write_text("Choose creative lighting.", encoding="utf-8")
            skill.with_name("LICENSE").write_text("MIT License", encoding="utf-8")
            argv = ["--library", str(root / "sources"), "compose", "side light", "--model", "sdxl",
                    "--work", "lantern", "--lock", "燈光=warm amber"]

            def plan(task, context, schema, options):
                self.assertEqual(task, "art_brief_answer")
                return {"positive": "A silhouette with warm amber on the edge."}

            reply = {"choices": [{"message": {"content": '{"positive":"side light,\\nwarm amber"}'}}]}
            with (patch.object(providers, "entry", side_effect=lambda name: object() if name == "fixture" else None),
                  patch.object(plugins, "load", return_value=(plan, {"dist_version": "2.3"})),
                  patch.object(ai_review, "post_chat", return_value=reply)):
                with contextlib.redirect_stdout(io.StringIO()) as creative:
                    visual.cli([*argv, "--rewrite-skill", str(skill)])
                with contextlib.redirect_stdout(io.StringIO()) as formatted:
                    visual.cli([*argv, "--convert"])
            creative_result = json.loads(creative.getvalue())
            converted_result = json.loads(formatted.getvalue())
            self.assertEqual(creative_result["positive"], "A silhouette with warm amber on the edge.")
            self.assertEqual(converted_result["positive"], "side light,\nwarm amber")
            self.assertEqual(converted_result["rewrite"]["director"]["delegates"][0]["task"], "prompt_conversion")

    def test_registered_shot_records_quota_then_replays_completed_art(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)):
            root = Path(tmp)
            manifest = work.manifest_path("lantern")
            manifest.parent.mkdir(parents=True)
            visual.save(manifest, {"schema": work.SPEC_SCHEMA, "director": {"mode": "local", "provider": providers.HTTP}})
            board = root / "board.json"
            visual.save(board, {"shots": [{"id": "A", "description": "A lantern"}]})
            argv = ["--library", str(root / "sources"), "shot-brief", str(board), "--shot", "A", "--work", "lantern"]
            failure = providers.ProviderUnavailable("private diagnostic", reason="quota")
            with (patch.object(ai_review, "post_chat", side_effect=failure),
                  contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failed):
                visual.cli(argv)
            self.assertEqual(failed.exception.code, 1)
            pending = director_receipts.statistics("lantern")["tasks"]["art_brief_answer"]["recent"][0]
            self.assertEqual(pending["status"], "pending")
            self.assertEqual(pending["reason"], "quota")
            self.assertIn(str(board), pending["retry_command"])
            self.assertNotIn("private diagnostic", str(pending))

            directions = {facet: "" for facet in visual.SHOT_FACETS}
            reply = {"choices": [{"message": {"content": json.dumps(directions)}}]}
            with patch.object(ai_review, "post_chat", return_value=reply) as transport:
                with contextlib.redirect_stdout(io.StringIO()) as first:
                    visual.cli(pending["retry_command"][3:])
                with contextlib.redirect_stdout(io.StringIO()) as again:
                    visual.cli(argv)
            transport.assert_called_once()
            self.assertEqual(json.loads(first.getvalue()), json.loads(again.getvalue()))
            self.assertEqual(json.loads(again.getvalue())["directions"], directions)
            stats = director_receipts.statistics("lantern")
            self.assertEqual((stats["completed"], stats["pending"], stats["reused"]), (1, 0, 1))
