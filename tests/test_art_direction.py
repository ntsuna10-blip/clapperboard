import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import ai_review, art_direction, director, produce, scene_plan, visual, work
from clapperboard.__main__ import main
from test_work_delivery import local_blender


def lantern_direction():
    return {"theme": "A lantern holds its light through the night", "visual_language": "Red reflection on dark water",
            "color_script": {"look": "AgX - Punchy", "exposure_ev": -0.7, "palette_hex": ["#110022", "#D9381E"]},
            "camera_style": "Patient, water-level framing", "lighting_motivation": "Lantern as practical key",
            "emotional_arc": [{"frame": 0, "emotion": "Apprehension"}], "locks": {"framing": True},
            "questions": ["Is the lantern rim lighting clear?"]}


class TestArtDirection(unittest.TestCase):
    def command(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(args)
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(work, "ROOT", self.root))
        self.library = self.root / "library"
        self.command("new", "lantern", "--premise", "A lantern on water", "--fps", "24",
                     "--duration", "5", "--size", "320x180")

    def adopt(self, content):
        path = self.root / "proposal.json"
        produce.write_json(path, content)
        return self.command("art-direction", "adopt", "lantern", str(path),
                            "--proposed-by", "Director", "--adopted-by", "Editor")

    def test_provider_uses_frame_only_before_storyboard_and_adoption_rejects_both_positions(self):
        original = lantern_direction() | {"locks": {}}
        dual = original | {"emotional_arc": [{"emotion": "Apprehension", "frame": 0, "shot": "wide"}]}

        def provider(task, request, schema, *, validate, stage):
            self.assertEqual(task, "art_direction")
            self.assertEqual(stage, "plan")
            with self.assertRaises(ValueError):
                scene_plan._validate_shape(dual, schema, task)
            return validate(original)

        with patch.object(art_direction.director_providers.Session, "perform", side_effect=provider):
            self.command("art-direction", "propose", "lantern")
        with self.assertRaises(ValueError):
            scene_plan._validate_shape(dual, art_direction.DIRECTION, "art_direction")
        self.assertNotIn("art_direction", work.manifest("lantern"))

    def test_quality_fields_are_adopted_and_exposed(self):
        moment = {"moment": "The flame crosses the water surface", "plot_turn": "The lantern finally answers",
                  "state_event": "hero~12"}
        content = lantern_direction() | {
            "impossible_moment": [moment], "signature_detail": "A hairline crack in the rim light"}
        with self.assertRaisesRegex(ValueError, "theater state event"):
            art_direction.adopt("lantern", content, "Director", "Editor")
        from clapperboard import context_compile, director_receipts, visual
        from test_scene_plan import sample_plan

        manifest = work.manifest_path("lantern")
        spec = work.manifest("lantern")
        plan = sample_plan()
        event = {"id": "hero", "frame": 12, "visible": False}
        event_digest = scene_plan.checksum(event)
        key = director_receipts.key("lantern", "art_review", event)
        director_receipts.save("lantern", key, "art_review", {"continuity": {"decision": "ADOPT"}},
                               {"object_change_sha256": event_digest})
        receipt = director_receipts.attempt_directory("lantern", key) / "receipt.json"
        event["approval"] = {"key": key, "sha256": produce.sha256(receipt)}
        plan["object_continuity"] = {"objects": [{"id": "hero", "shots": ["shot_1", "shot_2"]}], "changes": [event]}
        visual.save(manifest.with_name("scene_plan.json"), plan)
        visual.save(manifest, spec | {"locked": spec["locked"] | {"frames": 24},
                                     "production": spec["production"] | {"scene_plan": "scene_plan.json"}})
        approved = self.adopt(content)
        revealed = art_direction.context(approved)["adopted_art_direction"]
        self.assertEqual(revealed["impossible_moment"], [moment])
        self.assertEqual(revealed["signature_detail"], "A hairline crack in the rim light")
        self.assertEqual(art_direction.quality_moments("lantern", work.manifest("lantern"), approved),
                         {"shot_2": [moment | {"frame": 12, "state_event_sha256": scene_plan.checksum(event)}]})
        packet = context_compile.compile_context("lantern", "shot_2", "review")
        self.assertEqual(packet["context"]["adopted_art_direction"]["impossible_moment"], [moment])

    def test_impossible_moments_must_be_one_or_two_distinct(self):
        moment = {"moment": "Same trick", "plot_turn": "Turn", "state_event": "event"}
        duplicate = lantern_direction() | {"impossible_moment": [moment, moment]}
        with self.assertRaisesRegex(ValueError, "distinct"):
            art_direction.validate_content(duplicate, work.manifest("lantern"))
        stacked = lantern_direction() | {"impossible_moment": [moment] * 3}
        with self.assertRaises(ValueError):
            scene_plan._validate_shape(stacked, art_direction.DIRECTION, "art_direction")

    def test_adopted_version_prompt_revise_and_leaf_locks(self):
        content = lantern_direction()
        approved = self.adopt(content)
        self.command("director", "use", "lantern", "openai-compatible")
        spec = work.manifest("lantern")
        self.assertEqual(approved, self.adopt(content))
        self.assertIsNone(art_direction.active(spec | {"art_direction": {"status": "DRAFT"}}))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            art_direction.active(spec | {"art_direction": approved | {"theme": "Edited in place"}})
        with (patch.object(director, "_model", wraps=director._model) as model,
              patch.object(ai_review, "post_chat", side_effect=produce.ProduceError("offline fixture"))):
            plan, report = director.draft(spec, [], None, 5, allow_fallback=True)
            self.assertEqual(model.call_args.args[0]["adopted_art_direction"]["theme"], content["theme"])
            shot = plan["shots"][0]
            revised, _ = director.revise(spec, plan, shot["id"], "wider", [], None, 5, allow_fallback=True)
            payload = model.call_args.args[0]
        self.assertEqual(report["status"], "FALLBACK")
        self.assertEqual(plan["art_direction_sha256"], approved["source"]["sha256"])
        self.assertEqual(plan["color_script"], content["color_script"])
        self.assertEqual(payload["adopted_art_direction"]["emotional_arc"], content["emotional_arc"])
        self.assertIn("keyframes", payload["protected_fields"])
        self.assertEqual(revised["shots"][0]["keyframes"], shot["keyframes"])
        self.assertEqual(revised["shots"][0]["lens_mm"], shot["lens_mm"])
        self.assertEqual(scene_plan.canonical(revised["shots"][1:]), scene_plan.canonical(plan["shots"][1:]))

    def test_lesson_uses_existing_shot_brief_index(self):
        spec_path = work.manifest_path("lantern")
        frame = self.root / "still.png"
        frame.write_bytes(b"temporary evidence")
        args = ("art-lesson", "add", "lantern", "--note", "Lantern rim lighting with water reflections",
                "--evidence", str(frame), "--library", str(self.library), "--license", "CC0-1.0")
        result = self.command(*args)
        index = Path(result["index"])
        raw = index.read_bytes()
        self.assertEqual(self.command(*args), result)
        self.assertEqual(index.read_bytes(), raw)
        self.assertEqual(result["evidence"]["sha256"], produce.sha256(frame))
        self.assertEqual(result["evidence"]["license"], "CC0-1.0")
        board = spec_path.with_name("storyboard.json")
        produce.write_json(board, {"shots": [{"id": "shot_1", "description": "lantern rim lighting"}]})
        with redirect_stdout(io.StringIO()) as out:
            visual.cli(["--library", str(self.library), "shot-brief", str(board), "--shot", "shot_1"])
        brief = json.loads(out.getvalue())
        self.assertTrue(any(hit["id"] == result["id"] and hit["sources"] == [result["evidence"]]
                            for hits in brief["facets"].values() for hit in hits))

    def test_director_keeps_curated_art_lesson_text(self):
        frame = self.root / "sample.png"
        frame.write_bytes(b"reference")
        note = "Use shallow depth of field to separate the subject from the background."
        lesson = self.command("art-lesson", "add", "lantern", "--note", note,
                              "--evidence", str(frame), "--library", str(self.library))
        records = visual.library(self.library)
        facets = visual.shot_facets(note, records, 2)
        references = visual.director_references(facets)
        self.assertTrue(any(hit["id"] == lesson["id"] and "separate the subject" in hit["lesson"]
                            for hits in references.values() for hit in hits))

    def test_optional_audience_brief_and_director_context(self):
        self.assertNotIn("audience_brief", self.adopt(lantern_direction()))
        self.assertEqual(self.command("art-brief", "lantern")["audience_brief"], {"evidence": "UNKNOWN"})
        audience = {"promise": "A quiet night on the water", "evidence": {"rounds": ["R19"]}}
        self.assertEqual(self.adopt(lantern_direction() | {"audience_brief": audience})["audience_brief"],
                         audience)
        expected = {**audience, "evidence": {"rounds": ["R19"], "authorized_feedback": "UNKNOWN"}}
        brief = self.command("art-brief", "lantern", "--audience-query", "R19")
        self.assertEqual(brief["audience_brief"], expected)
        self.assertEqual([hit["fragment"].split()[0] for hit in brief["audience_research"]], ["R19"])
        self.assertNotIn("六十輪逐題研究", json.dumps(brief, ensure_ascii=False))
        with patch.object(director, "_model") as model:
            director.draft(work.manifest("lantern"), [], None, 5)
        self.assertEqual(model.call_args.args[0]["adopted_art_direction"]["audience_brief"], expected)

    def test_audience_research_provenance_and_shot_brief(self):
        sha = "0e0849f8bef3fb1e15c4409f0cadaf656edf9fc0f04f67b3e61ee4f511eba630"
        self.assertEqual(produce.sha256(visual.AUDIENCE_REPORT), sha)
        records = visual.read_records(visual.AUDIENCE_INDEX)
        self.assertEqual(len(records), 60)
        self.assertEqual({row["prompt"].split()[0] for row in records}, {f"R{i:02}" for i in range(1, 61)})
        for row in records:
            source, = row["sources"]
            self.assertEqual(source, {"path": visual.AUDIENCE_REPORT.name, "origin": visual.AUDIENCE_REPORT.name,
                                      "sha256": sha, "version": "2026-12-05", "license": "使用者提供研究"})
        board = work.manifest_path("lantern").with_name("storyboard.json")
        produce.write_json(board, {"shots": [{"id": "shot_1", "description": "lantern"}]})
        for checksum, status in [(sha, "VERIFIED"), ("0" * 64, "UNVERIFIED")]:
            with patch.object(visual, "sha256", return_value=checksum), redirect_stdout(io.StringIO()) as out:
                visual.cli(["shot-brief", str(board), "--shot", "shot_1", "--audience-query", "開頭 留存"])
            hits = json.loads(out.getvalue())["audience_research"]
            self.assertLessEqual(len(hits), 5)
            self.assertTrue({"R19", "R21"} <= {hit["fragment"].split()[0] for hit in hits})
            self.assertEqual({hit["sources"][0]["verification"] for hit in hits}, {status})
        with patch.object(visual, "sha256", side_effect=FileNotFoundError):
            self.assertEqual(visual.audience_matches("R21")[0]["sources"][0]["verification"], "UNVERIFIED")

    def test_lantern_pilot_reuses_palette_only_and_recomputes_exposure(self):
        blender = local_blender()
        if not all(Path(tool).is_file() for tool in (blender, produce.FFMPEG, produce.FFPROBE)):
            self.skipTest("Local Blender, FFmpeg and ffprobe are required")
        config = self.root / "config"
        config.mkdir()
        produce.write_json(config / "tools.json", {"blender": str(blender)})
        manifest = work.manifest("lantern")
        manifest["render_quality"] = {"device": "CPU"}
        produce.write_json(work.manifest_path("lantern"), manifest)
        fixture = Path(__file__).with_name("fixtures") / "lantern_scene_plan.json"
        base = json.loads(fixture.read_bytes())
        content = lantern_direction()
        approved = self.adopt(content)
        direct = ("direct", "lantern", "--library", str(self.library))
        self.command("director", "use", "lantern", "openai-compatible")
        with (patch.object(director, "template", return_value=copy.deepcopy(base)),
              patch.object(ai_review, "post_chat", side_effect=produce.ProduceError("offline fixture"))):
            first = self.command(*direct, "--allow-fallback")
        self.assertEqual(first["status"], "FALLBACK")
        first_plan = json.loads(Path(first["plan"]).read_bytes())
        self.assertEqual(first_plan["color_script"], content["color_script"])
        self.assertEqual(first_plan["art_direction_sha256"], approved["source"]["sha256"])

        def pilot(take, *options):
            result = self.command("pilot", "lantern", "--take", take, *options)
            log = Path(result["contact_sheet"]).with_name("pilot-console.log")
            stages = [line.split()[1] for line in log.read_text(encoding="utf-8").splitlines()
                      if line.startswith("STAGE ")]
            receipt = Path(result["reel_receipt"])
            return stages, receipt

        stages, receipt = pilot("take-001")
        self.assertEqual(stages, ["rendered"] * 3)
        original_receipt = receipt.read_bytes()
        quality = json.loads(original_receipt)["plugins"]["renderer"]["render_quality"]
        self.assertEqual((quality["samples"], quality["denoiser"]), (32, "OPENIMAGEDENOISE"))
        self.assertEqual(quality["effective_device"], "CPU")
        self.assertEqual(json.loads(original_receipt)["plugins"]["renderer"]["art_direction_sha256"],
                         approved["source"]["sha256"])
        before = {path: path.stat().st_mtime_ns for path in self.root.rglob("*") if path.is_file()}
        brief = self.command("art-brief", "lantern", "--shot", "shot_2")
        self.assertNotIn(".log", json.dumps(brief))
        self.assertEqual(brief["open_questions"], content["questions"])
        self.assertEqual([item["id"] for item in brief["shots"]], ["shot_2"])
        still = brief["shots"][0]["representative"]
        self.assertEqual(still["sha256"], produce.sha256(Path(still["path"])))
        self.assertEqual(before, {path: path.stat().st_mtime_ns for path in self.root.rglob("*") if path.is_file()})

        content["color_script"]["palette_hex"] = ["#200020", "#BB1122"]
        palette = self.adopt(content)
        archive = work.manifest_path("lantern").with_name(palette["supersedes"]["path"])
        self.assertEqual(json.loads(archive.read_bytes()), approved)
        self.assertEqual(produce.sha256(archive), palette["supersedes"]["sha256"])
        self.assertIsNone(self.command("art-brief", "lantern", "--shot", "shot_2")["shots"][0]["representative"])
        self.command(*direct, "--refresh-art")
        stages, palette_receipt = pilot("take-002", "--assets-from", "take-001")
        self.assertEqual(stages, ["reused"] * 3)
        self.assertEqual(json.loads(palette_receipt.read_bytes())["plugins"]["renderer"]["art_direction_sha256"],
                         palette["source"]["sha256"])

        content["color_script"]["exposure_ev"] = -0.2
        self.adopt(content)
        refreshed = self.command(*direct, "--refresh-art")
        updated = json.loads(Path(refreshed["plan"]).read_bytes())
        self.assertEqual(scene_plan.canonical(updated["shots"]), scene_plan.canonical(first_plan["shots"]))
        self.assertEqual(updated["color_script"], content["color_script"])
        self.assertEqual(updated["director"], first_plan["director"])
        provenance = work.manifest("lantern")["director_provenance"]
        self.assertEqual(provenance["plan_sha256"], scene_plan.checksum(updated))
        self.assertEqual(provenance["result"], "FALLBACK")
        self.assertEqual(pilot("take-003", "--assets-from", "take-002")[0], ["rendered"] * 3)
        self.assertEqual(receipt.read_bytes(), original_receipt)
