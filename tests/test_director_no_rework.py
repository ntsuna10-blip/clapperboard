"""D1-D5 director no-rework contracts: specs, theater gate, candidates, codes and experience."""
import hashlib
import json
import tempfile
from argparse import Namespace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from clapperboard import (art_direction, director_providers, director_receipts, failure_codes, image_first,
                          operational_knowledge, plan_fit, produce, review_cascade, scene_plan, visual, work,
                          workflow_commands)


def png(path, color):
    from PIL import Image

    Image.new("RGB", (16, 16), color).save(path)
    return path


class Fixture(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scope = patch.object(work, "ROOT", self.root)
        scope.start()
        self.addCleanup(scope.stop)
        work.new("lantern", "A lantern on water", "5", "320x180", 24)
        self.folder = work.manifest_path("lantern").parent
        runtime = self.root / "runs" / "operational" / "records.jsonl"
        for name, value in (("INDEX", self.root / "knowledge" / "operational" / "records.jsonl"),
                            ("RUNTIME_INDEX", runtime)):
            scope = patch.object(operational_knowledge, name, value)
            scope.start()
            self.addCleanup(scope.stop)

    def reference(self):
        card = png(self.folder / "card.png", (217, 56, 30))
        receipt = self.folder / "receipt.json"
        produce.write_json(receipt, {"purpose": "FORMAL_VISUAL", "decision": {"state": "ADOPT"},
                                     "outputs": [{"path": "card.png", "sha256": produce.sha256(card)}]})
        return {"receipt": "receipt.json", "sha256": produce.sha256(receipt)}

    def specs(self, *, drop_surface=False):
        reference = self.reference()
        material = {"id": "lantern_brass", "kind": "material", "element": "Rusted brass lantern body",
                    "reference": reference, "surface": "oxidised metal, fine pitting",
                    "color": {"hex": ["#D9381E", "#8A4B2A"]}}
        if drop_surface:
            del material["surface"]
        return [material,
                {"id": "key_light", "kind": "light", "element": "Lantern practical key",
                 "light": {"source": "lantern flame", "direction": "screen-left, low"}},
                {"id": "lantern_prop", "kind": "prop", "element": "Hero lantern", "prop": "lantern",
                 "reference": reference},
                {"id": "water_low", "kind": "composition", "element": "Water-level frame",
                 "composition": {"rule": "right third, low horizon"}}]

    def direction(self, **content):
        return {"theme": "Held light", "visual_language": "Red on black water",
                "color_script": {"look": "AgX - Punchy", "exposure_ev": -0.7, "palette_hex": ["#110022", "#D9381E"]},
                "camera_style": "Patient", "lighting_motivation": "Practical key",
                "emotional_arc": [{"frame": 0, "emotion": "Apprehension"}], "locks": {}} | content

    def adopt(self, **content):
        content.setdefault("element_specs", self.specs())
        return art_direction.adopt("lantern", self.direction(**content), "Director", "Editor")


class ArtSpecTests(Fixture):
    def test_complete_specs_gate_generation_and_measure_color(self):
        self.adopt(element_specs=self.specs())
        spec = work.manifest("lantern")
        self.assertEqual([row["id"] for row in art_direction.require_generation_spec(spec)],
                         ["lantern_brass", "key_light", "lantern_prop", "water_low"])
        measured = art_direction.measure(self.folder / "card.png", self.specs())
        self.assertGreater(measured["brightness_l"], 0)
        brass = next(row for row in measured["elements"] if row["id"] == "lantern_brass")
        self.assertTrue(brass["within"])
        self.assertEqual(brass["delta_e"], 0.0)

    def test_incomplete_spec_blocks_generation_with_the_missing_contract(self):
        self.adopt(element_specs=self.specs(drop_surface=True))
        with self.assertRaisesRegex(produce.ProduceError, "缺表面質感詞"):
            art_direction.require_generation_spec(work.manifest("lantern"))

    def test_missing_reference_receipt_is_rejected_at_adoption(self):
        specs = self.specs()
        specs[0]["reference"] = {"receipt": "missing.json", "sha256": "a" * 64}
        with self.assertRaises(FileNotFoundError):
            self.adopt(element_specs=specs)
        self.assertNotIn("art_direction", work.manifest("lantern"))

    def test_region_measurement_uses_the_declared_pixels(self):
        image = self.folder / "split.png"
        from PIL import Image

        frame = Image.new("RGB", (32, 8), (217, 56, 30))
        for x in range(16, 32):
            for y in range(8):
                frame.putpixel((x, y), (17, 34, 221))
        frame.save(image)
        specs = [{"id": "blue", "kind": "material", "element": "Blue sky", "surface": "matte",
                  "color": {"hex": ["#1122DD"], "region": {"x": 0.5, "y": 0, "width": 0.5, "height": 1}}}]
        measured = art_direction.measure(image, specs)
        self.assertTrue(measured["elements"][0]["within"])
        self.assertLess(measured["elements"][0]["delta_e"], 1)

    def test_context_carries_the_specs_and_brief_reports_gaps(self):
        self.adopt(element_specs=self.specs())
        direction = art_direction.active(work.manifest("lantern"))
        self.assertEqual(len(art_direction.context(direction)["adopted_art_direction"]["element_specs"]), 4)


class FailureCodeTests(Fixture):
    def row(self, **fields):
        return {"code": "spatial", "action": "fix_layout", "element": "brass", "shot": "s1",
                "frame": 4, "input": "scene layout block"} | fields

    def test_prompt_only_and_unknown_corrections_are_refused(self):
        for broken in (self.row(action="rewrite_prompt"), self.row(code="vibes"), self.row(frame=99),
                       self.row(element="unknown_spec")):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                failure_codes.validate([broken], spec_ids=["brass"], shot_ids=["s1"], frames=36)

    def test_valid_failure_keeps_the_input_change(self):
        checked = failure_codes.validate([self.row()], spec_ids=["brass"], shot_ids=["s1"], frames=36)
        self.assertEqual(checked[0]["action"], "fix_layout")
        self.assertEqual(failure_codes.summary(checked)[0].split("@")[0], "spatial:fix_layout")

    def test_dense_sampling_spans_the_whole_clip(self):
        self.assertEqual(review_cascade._dense_indexes(3), [0, 1, 2])
        points = review_cascade._dense_indexes(120)
        self.assertEqual((len(points), points[0], points[-1]), (8, 0, 119))
        self.assertEqual(points, sorted(set(points)))
        row = {"metrics": {"frames": 120}, "quality_evidence": {"shot_start": 0},
               "impossible_moment": [{"frame": 5}]}
        samples = review_cascade._review_samples(row)
        self.assertEqual(len(set(points) & set(samples)), 8)
        self.assertIn(5, samples)

    def test_redo_budget_counts_completed_final_reviews(self):
        for index in range(3):
            director_receipts.save("lantern", f"{index:064x}", "candidate_review_t2",
                                   {"decisions": [{"id": "c1", "shot": "s1", "decision": "REVISE"}]},
                                   {"provider": {"name": "local-qwen4-basalt"}})
        self.assertEqual(failure_codes.redo_count("lantern", "s1"), 3)
        self.assertEqual(failure_codes.redo_count("lantern", "s2"), 0)
        with self.assertRaisesRegex(produce.ProduceError, "回報 Claude"):
            failure_codes.require_redo_budget("lantern", "s1")


class TheaterGateTests(Fixture):
    def test_preview_must_be_adopted_against_the_current_specs(self):
        direction = self.adopt()
        spec = work.manifest("lantern")
        plan = self.folder / "plan.json"
        produce.write_json(plan, {"shots": []})
        spec["production"] = {"scene_plan": "plan.json"}
        renderer = {"plugins": {"renderer": {"scene_plan": {"sha256": produce.sha256(plan)}}}}
        (self.root / "run" / "render").mkdir(parents=True)
        produce.write_json(self.root / "run" / "render" / "render_config.json", renderer)
        adopted = {"key": "a" * 64, "task": "art_review",
                   "plan": {"fit": {"decision": "ADOPT", "reason": "Layout and light hold."}},
                   "report": {"take": "take-001", "art_direction_sha256": direction["source"]["sha256"],
                              "work": "lantern"}}
        revise = {"key": "b" * 64, "task": "art_review",
                  "plan": {"fit": {"decision": "REVISE"}},
                  "report": {"take": "take-001", "art_direction_sha256": direction["source"]["sha256"]}}
        with (patch.object(director_receipts, "for_tasks", return_value=[revise]),):
            with self.assertRaisesRegex(produce.ProduceError, "劇場預演"):
                plan_fit.theater_clearance("lantern", spec)
        with (patch.object(director_receipts, "for_tasks", return_value=[revise, adopted]),
              patch.object(work, "run_dir", return_value=self.root / "run"),
              patch.object(plan_fit.visual, "load", return_value=renderer)):
            self.assertEqual(plan_fit.theater_clearance("lantern", spec)["take"], "take-001")
            # Diffusion after the adopted preview stays unblocked.
            image_first.require_picture_spec("lantern", spec)

    def test_legacy_work_without_specs_keeps_the_old_path(self):
        spec = work.manifest("lantern")
        self.assertIsNone(plan_fit.theater_clearance("lantern", spec))
        image_first.require_picture_spec("lantern", spec)


class KeyframeCandidateTests(Fixture):
    def args(self):
        return Namespace(work="lantern", shot="s1", run_id="kf", version=None, output="9",
                         input=[], layer_run=None, candidates=3, seed=1701, note="Hold the brief",
                         top_k=None, timeout=60, review_timeout=30, python=None,
                         model_root=self.root / "models", cpu=True, target="local")

    def test_default_three_candidates_share_one_note_and_review(self):
        runs = []
        with (patch.object(workflow_commands.workflow, "current", return_value="v1"),
              patch.object(workflow_commands, "execute_version", side_effect=lambda args: runs.append(args) or {}),
              patch.object(workflow_commands, "review_run", return_value={"status": "COMPLETE"}) as review):
            result = workflow_commands.keyframe_candidates(self.args())
        self.assertEqual([run.run_id for run in runs], ["kf-1", "kf-2", "kf-3"])
        self.assertEqual([run.seed for run in runs], [1701, 1702, 1703])
        self.assertEqual({run.kind for run in runs}, {"image"})
        self.assertEqual(result["candidates"], ["kf-1", "kf-2", "kf-3"])
        options = review.call_args.args[0]
        self.assertTrue(options.tiered)
        self.assertEqual((options.keyframe_shot, options.run_id), ("s1", ["kf-1", "kf-2", "kf-3"]))
        self.assertEqual(options.top_k, 3)

    def test_redo_limit_stops_candidate_generation(self):
        with (patch.object(failure_codes, "require_redo_budget", side_effect=produce.ProduceError("上限")),
              patch.object(workflow_commands, "execute_version") as execute):
            with self.assertRaises(produce.ProduceError):
                workflow_commands.keyframe_candidates(self.args())
        execute.assert_not_called()

    def test_seed_variants_touch_only_integer_seed_inputs(self):
        graph = {"1": {"class_type": "KSampler", "inputs": {"seed": 7, "steps": 8}},
                 "2": {"class_type": "LoadImage", "inputs": {"image": "a.png"}}}
        patched = workflow_commands._with_seed(graph, 42)
        self.assertEqual(patched["1"]["inputs"]["seed"], 42)
        self.assertEqual(patched["1"]["inputs"]["steps"], 8)
        self.assertEqual(graph["1"]["inputs"]["seed"], 7)
        with self.assertRaisesRegex(ValueError, "seed"):
            workflow_commands._with_seed({"2": {"inputs": {"image": "a.png"}}}, 1)


class ExperienceTests(Fixture):
    def test_identical_outcomes_aggregate_instead_of_concluding_from_one_failure(self):
        for _ in range(2):
            operational_knowledge.record_experience(
                work_id="lantern", model="flux2-klein-4b/image", mode="keyframe", shot_type="CU/static",
                control_signals=["control"], outcome="REVISE", failure_codes=["material"],
                fix_actions=["replace_material_reference"], cost={"tokens": 10}, receipt="a" * 64)
        operational_knowledge.record_experience(
            work_id="lantern", model="flux2-klein-4b/image", mode="keyframe", shot_type="CU/static",
            control_signals=["control"], outcome="ADOPT", cost={"tokens": 5}, receipt="b" * 64)
        rows = operational_knowledge.experience(model="flux2-klein-4b/image", shot_type="CU/static")
        self.assertEqual([row["outcome"] for row in rows], ["ADOPT", "REVISE"])
        revise = rows[1]
        self.assertEqual(revise["observations"], 2)
        self.assertEqual(revise["failure_codes"], ["material"])
        self.assertEqual(revise["cost"]["tokens"], 20)
        self.assertEqual(revise["status"], "OK")
        self.assertEqual(operational_knowledge.experience(model="other", shot_type="CU/static"), [])
        self.assertEqual(len(operational_knowledge.experience_for_shots(["CU/static"])), 2)

    def test_adopted_cases_collapse_into_one_recipe_with_differences(self):
        for receipt, tokens, controls in (("a" * 64, 10, ["control"]), ("b" * 64, 20, ["control", "depth"])):
            operational_knowledge.record_experience(
                work_id="lantern", model="flux2-klein-4b/image", mode="keyframe", shot_type="CU/static",
                control_signals=controls, outcome="ADOPT", cost={"tokens": tokens}, receipt=receipt)
        recipes = operational_knowledge.experience_recipes(["CU/static"])
        self.assertEqual(len(recipes), 1)
        recipe = recipes[0]
        self.assertTrue(recipe["lossless"])
        self.assertEqual(recipe["recipe"]["mode"], "keyframe")
        self.assertEqual(recipe["recipe"]["shot_type"], "CU/static")
        self.assertEqual(len(recipe["cases"]), 2)
        self.assertEqual(len(recipe["refs"]), 2)
        self.assertTrue(all(case["diff"] for case in recipe["cases"]))

    def test_salvage_outcomes_and_details_stay_separate_and_searchable(self):
        for ladder, outcome in (("L1", "REPAIRED"), ("L2", "REPAIRED"), ("L3", "UNUSABLE")):
            operational_knowledge.record_experience(
                work_id="lantern", model="ffmpeg", mode="salvage", shot_type="CU/static", outcome=outcome,
                failure_codes=["temporal"], details={"ladder": ladder, "repair": "deflicker"},
                cost={"gpu_seconds": 0})
        rows = operational_knowledge.experience(shot_type="CU/static")
        self.assertEqual({row["details"]["ladder"] for row in rows}, {"L1", "L2", "L3"})
        self.assertEqual(rows[0]["outcome"], "REPAIRED")  # usable outcomes sort first
        self.assertEqual(operational_knowledge.experience(outcome="UNUSABLE")[0]["details"]["ladder"], "L3")
        recipes = operational_knowledge.experience_recipes(["CU/static"])
        self.assertEqual(len(recipes), 1)
        self.assertEqual(recipes[0]["recipe"]["details"], {"repair": "deflicker"})
        with self.assertRaises(ValueError):
            operational_knowledge.record_experience(
                work_id="lantern", model="ffmpeg", mode="salvage", shot_type="CU/static",
                outcome="REPAIRED", details=["not", "an", "object"])


class CompressionTests(Fixture):
    def plan(self, continuity=False, light_energy=10):
        plan = {"shots": [{"id": "s01", "shot_size": "WS", "framing": {"rule": "right third"},
                           "movement": {"type": "static", "motivation": "hold"}}],
                "objects": [{"id": "hero_machine"}], "materials": [{"id": "metal"}],
                "lights": [{"id": "key", "energy": light_energy}]}
        if continuity:
            plan["object_continuity"] = {"objects": [{"id": "hero_machine"}]}
        return plan

    def repair(self, identity, prompt, symptom, sources=("a.json",)):
        row = operational_knowledge.record(
            "repair", identity, prompt, commit=None, cause="UNKNOWN", cause_status="UNKNOWN",
            symptom=symptom, conditions="fixture", tasks=["review"], result="OBSERVED",
            sources=[{"kind": "file", "path": sources[0], "sha256": "0" * 64}])
        return row

    def test_near_duplicates_merge_into_one_rule_with_counts_and_sources(self):
        rows = [self.repair("dup-a", "Same fix wording for the same failure", "Worker timeout"),
                self.repair("dup-b", "Same fix wording for the same failure", "Worker timeout", ("b.json",)),
                {"id": "capability:triposg", "prompt": "TripoSG image to 3D", "negative": "", "tags": [],
                 "facets": {}, "models": [], "sources": [{"kind": "file", "path": "c.json", "sha256": "1" * 64}]},
                {"id": "capability:triposr", "prompt": "TripoSR image to 3D", "negative": "", "tags": [],
                 "facets": {}, "models": [], "sources": [{"kind": "file", "path": "d.json", "sha256": "2" * 64}]}]
        self.assertLess(operational_knowledge.ncd("same wording", "same wording"), 0.25)
        self.assertGreater(operational_knowledge.ncd("same wording", "unrelated galaxy nebula"),
                           operational_knowledge.ncd("same wording", "same wording"))
        collapsed = operational_knowledge.collapse_duplicates(rows)
        merged = next(row for row in collapsed if row.get("occurrences"))
        self.assertEqual((merged["occurrences"], merged["merged_ids"][0]), (2, "repair:dup-a"))
        self.assertEqual({source["path"] for source in merged["sources"]}, {"a.json", "b.json"})
        self.assertEqual({row["id"] for row in collapsed}, {"repair:dup-a", "capability:triposg", "capability:triposr"})

    def test_recipe_keeps_common_fields_and_losslessly_stores_differences(self):
        items = [{"mode": "keyframe", "shot_type": "CU/static", "control_signals": ["control"],
                  "outcome": "ADOPT", "failure_codes": [], "fix_actions": [], "cost": {"tokens": 10}},
                 {"mode": "keyframe", "shot_type": "CU/static", "control_signals": ["control"],
                  "outcome": "ADOPT", "failure_codes": [], "fix_actions": [], "cost": {"tokens": 20}}]
        distilled = operational_knowledge.distill_recipe(items, ids=["a", "b"])
        self.assertTrue(distilled["lossless"])
        self.assertEqual(distilled["recipe"]["mode"], "keyframe")
        self.assertEqual(distilled["recipe"]["shot_type"], "CU/static")
        self.assertTrue(all(case["diff"] for case in distilled["cases"]))
        self.assertLess(distilled["recipe_bytes"] + distilled["case_bytes"],
                        sum(len(visual.stable_json(item).encode()) for item in items))

    def test_mdl_prefers_the_spec_clean_plan(self):
        dirty, clean = self.plan(), self.plan(continuity=True)
        spec = {"id": "hero", "kind": "prop", "element": "Hero", "prop": "hero_machine"}
        scores = scene_plan.mdl_scores([dirty, clean], [spec])
        self.assertTrue(scores[0]["violations"])
        self.assertEqual(scores[1]["violations"], [])
        self.assertLess(scores[1]["score"], scores[0]["score"])
        self.assertEqual(scene_plan.mdl_choice([dirty, clean], [spec])["index"], 1)
        # The signature is deliberately structural: parameter-only edits tie, so a director
        # must never rely on MDL alone to choose between two spec-clean variants.
        self.assertEqual(scene_plan.mdl_scores([clean], [spec])[0]["score"],
                         scene_plan.mdl_scores([self.plan(continuity=True, light_energy=99)], [spec])[0]["score"])

    def test_residual_payload_keeps_all_specs_and_full_contract_only_when_failing(self):
        specs = [{"id": "brass", "kind": "material", "element": "Brass", "surface": "oxidised",
                  "color": {"hex": ["#D9381E"]}},
                 {"id": "key", "kind": "light", "element": "Practical", "light": {"source": "lamp",
                                                                                 "direction": "left"}}]
        measurements = {"brightness_l": 40, "elements": [{"id": "brass", "within": False, "delta_e": 30,
                                                          "lab": [50, 60, 40], "target_lab": [49, 61, 52]}]}
        residual = review_cascade._spec_residuals(specs, measurements)
        self.assertEqual([row["id"] for row in residual["elements"]], ["brass", "key"])
        self.assertEqual(residual["elements"][0]["spec"]["surface"], "oxidised")
        # An unmeasured spec carries its contract too: T2 has no pixels to judge otherwise.
        self.assertIn("spec", residual["elements"][1])
        self.assertEqual(residual["elements"][1]["within"], None)

    def test_t2_prompt_carries_residuals_instead_of_full_specs(self):
        direction = {"theme": "t", "visual_language": "v", "locks": {},
                     "element_specs": [{"id": "brass", "kind": "material", "element": "Brass lamp",
                                        "surface": "oxidised brass", "color": {"hex": ["#D9381E"]}}]}
        rows = [{"id": "c1", "path": str(self.root / "a.png"), "kind": "image", "shot": "s1"}]
        (self.root / "a.png").write_bytes(b"a")
        rows[0]["sha256"] = hashlib.sha256(b"a").hexdigest()
        bodies = []

        def call(session, task, context, schema, *, tier, **kwargs):
            session.last_provider = {"name": director_providers.BASALT, "usage": {"total_tokens": 10},
                                     "resources": {"gpu_seconds": 1}}
            ids = list(context["review_images"])
            bodies.append(json.loads(context["messages"][-1]["content"]))
            if tier == "T1":
                return {"ranking": [{"id": item, "verdict": "PASS", "confidence": 0.95, "note": "clear"}
                                    for item in ids]}
            return {"decisions": [{"id": item, "decision": "ADOPT", "note": "ok",
                                   "elements": [{"id": "brass", "status": "PASS", "note": "warm"}]}
                                  for item in ids]}

        with (patch.object(review_cascade.art_direction, "active", return_value=direction),
              patch.object(review_cascade, "technical_gate", return_value={"decoded": True, "frames": 1}),
              patch.object(review_cascade, "_measure_candidate",
                           return_value={"brightness_l": 30, "elements": [{"id": "brass", "within": True,
                                                                           "delta_e": 2}]}),
              patch.object(director_providers.Session, "perform", autospec=True, side_effect=call)):
            review_cascade.review("lantern", work.manifest("lantern"), rows, "Hold spec", top_k=1)
        prompt = bodies[0]["instruction"]
        self.assertEqual(prompt["element_specs"], [{"id": "brass", "kind": "material", "element": "Brass lamp"}])
        candidate = next(iter(bodies[0]["candidates"].values()))
        self.assertEqual(candidate["spec_residuals"]["elements"][0]["id"], "brass")
        self.assertNotIn("surface", json.dumps(bodies))


class SpecReviewTests(Fixture):
    def setUp(self):
        super().setUp()
        self.direction = {"theme": "t", "visual_language": "v", "locks": {},
                          "element_specs": [{"id": "brass", "kind": "material", "element": "Brass lamp",
                                             "surface": "metal", "color": {"hex": ["#D9381E"]}}]}
        self.rows = []
        for name in ("first", "second"):
            path = self.root / f"{name}.png"
            path.write_bytes(name.encode())
            self.rows.append({"id": name, "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                              "kind": "image", "shot": "s1", "mode": "keyframe"})
        self.spec = work.manifest("lantern")

    def elements(self, status="PASS"):
        return [{"id": "brass", "status": status, "note": "warm metal"}]

    def run_review(self, decisions, *, rows=None):
        def call(session, task, context, schema, *, tier, **kwargs):
            session.last_provider = {"name": director_providers.BASALT,
                                     "usage": {"prompt_tokens": 40, "completion_tokens": 10},
                                     "resources": {"gpu_seconds": 2}}
            ids = list(context["review_images"])
            if tier == "T1":
                return {"ranking": [{"id": item, "verdict": "PASS", "confidence": 0.95, "note": "clear"}
                                    for item in ids]}
            return {"decisions": [{"id": item, "craft": 0.9, "ai_native": None, **decision}
                                  for item, decision in zip(ids, decisions, strict=True)]}

        with (patch.object(review_cascade.art_direction, "active", return_value=self.direction),
              patch.object(review_cascade, "technical_gate", return_value={"decoded": True, "frames": 24}),
              patch.object(review_cascade, "_measure_candidate",
                           return_value={"brightness_l": 40, "elements": [{"id": "brass", "within": True}]}),
              patch.object(director_providers.Session, "perform", autospec=True, side_effect=call) as model):
            report = review_cascade.review("lantern", self.spec, rows or self.rows, "Hold the spec",
                                           top_k=2)
        return report, model

    def test_t2_scores_every_spec_and_revise_carries_input_codes(self):
        adopted = {"decision": "ADOPT", "note": "Matches brass", "elements": self.elements()}
        revised = {"decision": "REVISE", "note": "Brass reads plastic", "elements": self.elements("REVISE"),
                   "failures": [{"code": "material", "action": "replace_material_reference", "element": "brass",
                                 "shot": "s1", "frame": 3, "input": "new brass plate receipt"}]}
        report, _ = self.run_review([adopted, revised])
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(report["T0"][0]["spec_measurements"]["brightness_l"], 40)
        self.assertEqual({row["shot"] for row in report["decisions"]}, {"s1"})
        failure = next(row for row in report["decisions"] if row["decision"] == "REVISE")
        self.assertEqual(failure["failures"][0]["action"], "replace_material_reference")
        self.assertEqual(operational_knowledge.experience(shot_type="unknown")[0]["mode"], "keyframe")

    def test_adopt_cannot_ignore_a_failing_spec_and_revise_needs_codes(self):
        bad_adopt = {"decision": "ADOPT", "note": "Looks fine", "elements": self.elements("REVISE")}
        report, model = self.run_review([bad_adopt, {"decision": "ADOPT", "note": "ok",
                                                     "elements": self.elements()}])
        self.assertEqual(report["status"], "PROVIDER_PENDING")
        self.assertEqual(model.call_count, 2)
        plain = {"decision": "REVISE", "note": "Wrong", "elements": self.elements("REVISE")}
        report, _ = self.run_review([plain, {"decision": "ADOPT", "note": "ok", "elements": self.elements()}])
        self.assertEqual(report["status"], "PROVIDER_PENDING")

    def test_shot_with_three_revisions_stops_before_any_model_call(self):
        for index in range(3):
            director_receipts.save("lantern", f"{index:064x}", "candidate_review_t2",
                                   {"decisions": [{"id": "c1", "shot": "s1", "decision": "REVISE"}]},
                                   {"provider": {"name": "local-qwen4-basalt"}})
        report, model = self.run_review([{"decision": "ADOPT", "note": "ok", "elements": self.elements()},
                                         {"decision": "ADOPT", "note": "ok", "elements": self.elements()}])
        self.assertEqual(report["status"], "REDO_LIMIT")
        self.assertTrue(report["requires_claude"])
        model.assert_not_called()
