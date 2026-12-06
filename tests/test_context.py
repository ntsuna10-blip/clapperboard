import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import scene_plan, visual, work


class ContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = patch.object(work, "ROOT", Path(folder.name))
        root.start()
        self.addCleanup(root.stop)
        paths = work.new("lantern", "Quiet red lantern, hold the reflection", "1", "64x48", 24)
        self.board = Path(paths["storyboard"])
        self.shots = [{"id": "wide", "start_frame": 0, "end_frame": 11, "description": "Keep the cool rim."},
                      {"id": "close", "start_frame": 12, "end_frame": 23, "description": "Match the warm practical."}]
        visual.save(self.board, {"shots": self.shots})

    def test_reference_reports_stale_version_and_handles_missing(self):
        from clapperboard import context_refs

        ref = f"shot:lantern/wide@{scene_plan.checksum(self.shots[0])[:8]}"
        resolved = context_refs.resolve(ref)
        self.assertEqual((resolved["status"], resolved["path"], resolved["field"]),
                         ("OK", str(self.board), "/shots/0"))
        self.shots[0]["description"] = "The note changed."
        visual.save(self.board, {"shots": self.shots})
        self.assertEqual(context_refs.resolve(ref)["status"], "STALE")
        self.assertEqual(context_refs.resolve("shot:lantern/missing") ["status"], "MISSING")
        self.assertEqual(context_refs.resolve("research:R19")["status"], "OK")

    def test_revision_uses_only_current_shot_bound_geometry(self):
        from clapperboard import context_compile, theater
        from clapperboard.produce import ProduceError

        pin = "1" * 64
        ref = "evidence:lantern/take-001/wide/geometry"
        proof = {"status": "CURRENT", "edit_frame": 5, "source_rgb_sha256": "2" * 64,
                 "objects": {"board": {"bounds_xyxy": [0.1, 0.2, 0.8, 0.9], "in_frustum_vertices": 20,
                                       "ray_visible_fraction": 0.25}},
                 "controls": {"masks": {"board": {"path": "private.png", "sha256": "3" * 64}}}}
        self.shots[0]["subject_id"] = "board"
        visual.save(self.board, {"shots": self.shots})
        with patch.object(theater, "read", return_value={"status": "OK", "sha256": pin, "value": proof}) as read:
            packet = context_compile.compile_context("lantern", "wide", "revise", evidence_take="take-001")
            read.assert_called_once_with(ref)
            self.assertIn(f"{ref}@{pin}", packet["references"])
            evidence = packet["context"]["geometry_evidence"]
            self.assertEqual(evidence["objects"]["board"]["ray_visible_fraction"], 0.25)
            self.assertTrue(evidence["objects"]["board"]["has_cryptomatte"])
            self.assertNotIn("private.png", json.dumps(evidence))
            proof["status"] = "STALE"
            with self.assertRaisesRegex(ProduceError, "no current geometry evidence"):
                context_compile.compile_context("lantern", "wide", "revise", evidence_take="take-001")

    def test_lesson_verification_requires_matching_unicode_data(self):
        import unicodedata
        from clapperboard import context_compile, context_refs

        note = "camera angle 鏡頭 " + chr(0x2EBF0) + " 車站"
        fixture = {"kind": "fixture"}
        library = work.ROOT / "knowledge" / "sources"
        first = visual.add_art_lesson(library, note, fixture)
        index = Path(first["index"])
        saved = index.read_bytes()
        row = visual.read_records(index)[0]
        ref = context_refs.reference("lesson", row["sha256"])
        self.assertEqual(row["unidata_version"], unicodedata.unidata_version)

        with patch.object(visual, "ROOT", work.ROOT):
            self.assertEqual(context_refs.resolve(ref)["status"], "OK")
            self.assertEqual(len(list(context_compile._lessons("camera angle", [row], "revise"))), 1)
            with patch.object(unicodedata, "unidata_version", "0.0.0"):
                result = context_refs.resolve(ref)
                self.assertEqual(result["status"], "UNVERIFIABLE_UNICODE")
                self.assertEqual(result["unidata_version"], row["unidata_version"])
                self.assertEqual(result["runtime_unidata_version"], "0.0.0")
                self.assertEqual(list(context_compile._lessons("camera angle", [row], "revise")), [])
                self.assertEqual(visual.search([row], "camera angle", None, None, 2), [])
                self.assertEqual(index.read_bytes(), saved)

            changed = {**row, "prompt": "different camera angle"}
            index.write_text(visual.stable_json(changed), encoding="utf-8")
            self.assertEqual(context_refs.resolve(ref)["status"], "STALE")
            self.assertEqual(list(context_compile._lessons("camera angle", [changed], "revise")), [])

            row.pop("unidata_version")
            index.write_text(visual.stable_json(row), encoding="utf-8")
            self.assertEqual(context_refs.resolve(ref)["status"], "OK")
            visual.add_art_lesson(library, note, fixture)
            self.assertNotIn("unidata_version", visual.read_records(index)[0])

    def test_legacy_lesson_search_matches_reference_verification(self):
        from clapperboard import context_refs

        library = work.ROOT / "knowledge" / "sources"
        created = visual.add_art_lesson(library, "camera angle at the station", {"kind": "fixture"})
        index = Path(created["index"])
        row = visual.read_records(index)[0]
        row.pop("unidata_version")
        ref = context_refs.reference("lesson", row["sha256"])
        with patch.object(visual, "ROOT", work.ROOT):
            index.write_text(visual.stable_json(row), encoding="utf-8")
            self.assertEqual(context_refs.resolve(ref)["status"], "OK")
            self.assertEqual(len(visual.search([row], "camera angle", None, None, 2)), 1)

            stale = {**row, "prompt": "camera angle at a different station"}
            index.write_text(visual.stable_json(stale), encoding="utf-8")
            self.assertEqual(context_refs.resolve(ref)["status"], "STALE")
            self.assertEqual(visual.search([stale], "camera angle", None, None, 2), [])

    def test_budget_does_not_truncate_selected_shot_or_adjacent_continuity(self):
        from clapperboard import context_compile

        packet = context_compile.compile_context("lantern", "close", "revise", 0)
        self.assertEqual(packet, context_compile.compile_context("lantern", "close", "revise", 0))
        self.assertEqual(packet["context"]["intent"], "Quiet red lantern, hold the reflection")
        self.assertEqual(packet["context"]["locked"]["frames"], 24)
        self.assertEqual(packet["context"]["shot"]["description"], "Match the warm practical.")
        self.assertEqual(packet["context"]["read_only_continuity"]["previous"]["description"], "Keep the cool rim.")
        self.assertTrue(packet["budget"]["mandatory_exceeds_budget"])
        self.assertTrue(all(row["ref"].startswith(("capability:", "repair:")) for row in packet["context"]["evidence"]))

    def test_style_research_uses_existing_director_budget_and_source_pins(self):
        from clapperboard import context_compile, context_refs

        packet = context_compile.compile_context("lantern", task="art", query="風格 導演卡 輪廓 材質 筆觸")
        entries = [row for row in packet["context"]["evidence"] if row["ref"].startswith("research:Q")]
        self.assertTrue(entries)
        request = context_compile.director_request(packet, "Propose a look.", {})
        wire = json.loads(request["messages"][1]["content"])
        for row in (row for row in wire["evidence"] if row["ref"].startswith("research:Q")):
            self.assertEqual(set(row), {"ref", "status", "conclusion"})
        self.assertTrue(any(row["ref"].startswith("research:Q") for row in wire["evidence"]))
        self.assertLessEqual(request["context_provenance"]["budget"]["estimated_tokens"], 1600)
        self.assertEqual(context_refs.resolve(entries[0]["ref"])["status"], "OK")
        self.assertEqual(context_refs.resolve("research:Q01")["merged_into"], "research:R01")
        self.assertEqual(context_refs.resolve("research:QS01")["level"], "CANDIDATE")
        self.assertEqual(context_refs.resolve("research:Q01@00000000")["status"], "STALE")
        self.assertEqual(context_refs.resolve("research:R01")["status"], "OK")
        tight = context_compile.compile_context("lantern", task="art", budget=0, query="風格 導演卡")
        self.assertFalse(any(row["ref"].startswith("research:Q") for row in tight["context"]["evidence"]))

    def test_verified_art_rubric_survives_request_budget_by_task(self):
        from clapperboard import context_compile, context_refs

        for task in ("art", "direct", "review", "assemble"):
            with self.subTest(task=task):
                packet = context_compile.compile_context("lantern", task=task, budget=0)
                rubric = [row for row in packet["context"]["evidence"] if row.get("status") == "VERIFIED_RUBRIC"]
                self.assertTrue(rubric)
                self.assertTrue(all(row["ref"] in packet["required_evidence"] for row in rubric))
                request = context_compile.director_request(packet, "Review the evidence.", {})
                sent = json.loads(request["messages"][1]["content"])["evidence"]
                self.assertEqual([row["conclusion"] for row in sent if row.get("status") == "VERIFIED_RUBRIC"],
                                 [row["conclusion"] for row in rubric])
                self.assertTrue(all(context_refs.resolve(row["ref"])["status"] == "OK" for row in rubric))
                self.assertFalse(any("HYPOTHESIS" in row["conclusion"] for row in sent))
        self.assertFalse(any(row.get("status") == "VERIFIED_RUBRIC" for row in
                             context_compile.compile_context("lantern", task="revise", budget=0)["context"]["evidence"]))

    def test_style_registry_has_unique_source_locators_and_opt_in_candidates(self):
        from clapperboard import context_refs, style_research

        rows = list(style_research.pointers())
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        self.assertEqual(len(rows), len({(row["section"], row["index"]) for row in rows}))
        for row in rows:
            self.assertEqual(context_refs.resolve(row["id"])["status"], "OK")
        self.assertEqual(next(style_research.context_entries("art", "", rounds=["R01"]))["ref"].split("@")[0],
                         "research:Q01")
        self.assertFalse(any(row["ref"].startswith("research:QC08") for row in
                             style_research.context_entries("art", "模型授權")))
        self.assertTrue(any(row["ref"].startswith("research:QC08") for row in
                            style_research.context_entries("art", "LTX-2.5")))
        with patch.object(style_research, "SOURCE_SHA", "0" * 64):
            self.assertEqual(context_refs.resolve("research:Q07")["status"], "STALE")
            self.assertEqual(list(style_research.context_entries("art", "風格 導演卡")), [])

    def test_director_gets_image_first_resolution_limits_from_lock(self):
        from clapperboard import context_compile

        spec = work.manifest("lantern")
        spec["locked"].update(width=1920, height=1080)
        packet = context_compile.compile_context("lantern", task="direct", budget=0, spec=spec)
        request = context_compile.director_request(packet, "Follow the locked plan.", {})
        sent = json.loads(request["messages"][1]["content"])
        self.assertEqual(sent["locked"]["height"], 1080)
        self.assertEqual(sent["image_first_delivery"]["flf2v"], [1280, 720])
        self.assertEqual(sent["image_first_delivery"]["segment_limit"], 32)
        spec["locked"]["width"] = 2048
        packet = context_compile.compile_context("lantern", task="direct", budget=0, spec=spec)
        self.assertIn("2048x1080", packet["context"]["image_first_delivery"]["limit"])

    def test_request_budget_includes_system_note_and_mandatory_overrun(self):
        from clapperboard import context_compile

        packet = context_compile.compile_context("lantern", "close", "revise", 0)
        request = context_compile.director_request(packet, "Follow the locked plan.", {"note": "Hold the rim."})
        sent = json.loads(request["messages"][1]["content"])
        budget = request["context_provenance"]["budget"]
        self.assertEqual(sent["locked"]["frames"], 24)
        self.assertEqual(sent["shot"]["description"], self.shots[1]["description"])
        self.assertEqual(sent["note"], "Hold the rim.")
        self.assertEqual(budget["requested_tokens"], 0)
        self.assertEqual(budget["estimated_tokens"], context_compile.size("\n".join(
            item["content"] for item in request["messages"]))["estimated_tokens"])
        self.assertTrue(budget["mandatory_exceeds_budget"])

    def test_review_preserves_locks_but_does_not_send_other_camera_paths(self):
        from clapperboard import context_compile

        frame = {"frame": 0, "location": [0, -3, 1], "target": [0, 0, 1]}
        self.shots[0].update(keyframes=[frame], locks={"framing": True})
        self.shots[1]["keyframes"] = [frame]
        visual.save(self.board, {"shots": self.shots})
        packet = context_compile.compile_context("lantern", task="review")
        self.assertEqual(packet["budget"]["requested_tokens"], 1004)
        original, other = packet["context"]["shots"]
        self.assertEqual(original["keyframes"], [frame])
        self.assertEqual(original["locks"], {"framing": True})
        self.assertNotIn("keyframes", other)
        self.assertTrue(any(ref.startswith("shot:lantern/close@") for ref in packet["references"]))

    def test_review_sends_shared_note_once_and_keeps_both_receipt_pins(self):
        from clapperboard import context_compile

        packet = context_compile.compile_context("lantern", task="review", budget=0)
        note = "Adopted for the local technical assembly and director review."
        reviews = {shot: {"status": "ADOPTED", "note": note, "ref": f"review:lantern/take/{shot}@{digest * 64}"}
                   for shot, digest in (("wide", "a"), ("close", "b"))}
        packet["context"]["shot_review"] = reviews
        packet["references"].extend(row["ref"] for row in reviews.values())
        request = context_compile.director_request(packet, "Review the takes.", {})
        sent = json.loads(request["messages"][1]["content"])["shot_review"]
        self.assertEqual(sent["close"]["note"], note)
        self.assertEqual(sent["wide"]["same_note_as"], "close")
        self.assertNotIn("note", sent["wide"])
        self.assertEqual(sent["wide"]["status"], "ADOPTED")
        self.assertEqual(sent["wide"]["ref"], "review:lantern/take/wide@" + "a" * 12)
        self.assertEqual(reviews["wide"]["note"], note)
        self.assertTrue(all(row["ref"] in request["context_provenance"]["references"] for row in reviews.values()))

    def test_follow_up_preserves_required_evidence_and_removes_optional_pins(self):
        from clapperboard import context_compile

        packet = context_compile.compile_context("lantern", "close", "revise", 0)
        required = {"ref": "research:R01", "conclusion": "Keep this audience commitment."}
        optional = {"ref": "lesson:" + "a" * 64, "conclusion": "Consider another technique."}
        packet["context"]["evidence"] = [required, optional]
        packet["required_evidence"] = [required["ref"]]
        packet["references"].extend([required["ref"], optional["ref"]])
        followup = {"role": "user", "content": "Fix the invalid frame range."}
        request = context_compile.director_request(packet, "Use JSON.", {}, [followup])
        self.assertEqual(request["messages"][-1], followup)
        self.assertEqual(json.loads(request["messages"][1]["content"])["evidence"], [required])
        self.assertIn(required["ref"], request["context_provenance"]["references"])
        self.assertNotIn(optional["ref"], request["context_provenance"]["references"])
        self.assertTrue(request["context_provenance"]["budget"]["mandatory_exceeds_budget"])

    def test_lighting_lock_keeps_concrete_light_settings(self):
        from clapperboard import context_compile

        plan = {"world": {"bg_strength": 0.14}, "lights": [{"id": "rim", "power": 280}], "objects": [], "materials": []}
        art = {"locks": {"lighting_setup": True}, "lighting_motivation": "Moon rim."}
        actual = context_compile._scene(plan, [], art, "review")
        self.assertEqual(actual["world"], plan["world"])
        self.assertEqual(actual["lights"], plan["lights"])

    def test_impact_keeps_shot_local_and_traces_assembly_source(self):
        from clapperboard import context_impact

        take = work.run_dir("lantern", "take-001")
        take.mkdir(parents=True)
        visual.save(take / "render_config.json", {"plugins": {"renderer": {"name": "blender-storyboard",
            "storyboard": {"path": str(self.board), "sha256": visual.digest(self.board.read_bytes())},
            "shots": self.shots}}})
        cut = take.parent.parent / "assembly" / "a" / "cut.json"
        cut.parent.mkdir(parents=True)
        visual.save(cut, {"clips": [{"range": {"in": start, "out": end}, "source": {"take": str(take)}}
                                    for start, end in [(0, 12), (12, 24)]]})
        result = context_impact.impact("shot:lantern/wide")
        self.assertEqual(result["works"][0]["shots"], ["wide"])
        self.assertEqual(result["works"][0]["takes"], {"take-001": ["wide"]})
        self.assertEqual(result["works"][0]["cuts"], [{"path": str(cut), "clips": [0]}])
