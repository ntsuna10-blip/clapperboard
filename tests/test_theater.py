import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import (context_compile, context_refs, delivery, director_providers, director_receipts,
                         object_continuity, plugins, scene_builder, scene_plan, shot_review, storyboard_renderer, story_events,
                         theater, theater_semantics, visual, work)
from clapperboard.produce import ProduceError, sha256, write_json
from scripts.validate_theater_sale import sale_request
from test_scene_plan import sample_plan


class TheaterOperationsTests(unittest.TestCase):
    name = "stage"
    blender = {"path": "fixture", "version": "fixture"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(work, "ROOT", Path(directory.name)))
        self.enterContext(patch.object(storyboard_renderer, "version", return_value=self.blender))
        work.new(self.name, "A quiet scene", "1", "320x180", 24, local=True)
        self.path = work.manifest_path(self.name)
        self.plan = sample_plan()
        self.plan["object_continuity"] = {
            "objects": [{"id": "hero", "shots": ["shot_1", "shot_2"]}], "changes": [],
        }
        self.original = self.bundle("original", self.plan)
        spec = work.manifest(self.name)
        write_json(self.path, spec | {"production": spec["production"] | self.original})

    def bundle(self, name, plan, *, scene_bytes=b"fixture blend"):
        folder = self.path.parent / "scene-builds" / name
        folder.mkdir(parents=True)
        work_root = self.path.parent
        write_json(folder / scene_builder.PLAN, plan)
        write_json(folder / scene_builder.STORYBOARD, scene_plan.storyboard(plan))
        (folder / scene_builder.SCENE).write_bytes(scene_bytes)
        write_json(folder / scene_builder.BUILD, {
            "schema": "clapperboard-scene-build/1", "plan_sha256": scene_plan.checksum(plan),
            "files": {name: sha256(folder / name)
                      for name in (scene_builder.PLAN, scene_builder.STORYBOARD, scene_builder.SCENE)},
            "blender": self.blender, "builder_sha256": "a" * 64,
        })
        write_json(folder / "work.json", work.manifest(self.name))
        return theater._publication_path(work_root, f"scene-builds/{name}")

    def take(self, take, production, plan, *, accepted=True):
        run = work.run_dir(self.name, take)
        run.mkdir(parents=True)
        root = self.path.parent
        files = {key: {"path": str(root / production[key]), "sha256": sha256(root / production[key])}
                 for key in ("scene", "storyboard", "scene_plan")}
        build = Path(files["scene_plan"]["path"]).with_name(scene_builder.BUILD)
        files["scene_build"] = {"path": str(build), "sha256": sha256(build)}
        config = {"plugins": {"renderer": {
            "name": plugins.STORYBOARD, "plan_sha256": scene_plan.checksum(plan), "blender": self.blender, **files,
            "shared_sha256": scene_plan.shared_checksum(plan),
            "shots": [{"id": shot["id"], "start_frame": shot["start"], "end_frame": shot["end"] - 1,
                       "plan_sha256": scene_plan.checksum(shot), "cache_key": shot["id"],
                       "object_continuity": object_continuity.for_shot(plan, shot["id"]),
                       "object_continuity_implementation_sha256": sha256(Path(object_continuity.__file__))}
                      for shot in plan["shots"]],
        }}}
        write_json(run / "render_config.json", config)
        job = run / "delivery.job.json"
        approval = {"reviewer": "director", "status_by_level": {"film": "PASS"}}
        write_json(job, {"approval": approval, **config})
        folder = run.parent / "delivery"
        folder.mkdir()
        results = {}
        for kind, filename in (("video", "cut.mp4"), ("cover", "cover.jpg")):
            path = folder / filename
            path.write_bytes(kind.encode())
            results[kind] = {"path": str(path), "sha256": sha256(path)}
        receipt = folder / "receipt.json"
        write_json(receipt, {
            "schema": "clapperboard-receipt/1", "work": self.name,
            "operation_id": work.manifest(self.name)["operation_id"],
            "job_id": f"{self.name}-{take}-delivery", "job_sha256": sha256(job),
            "created_at": "2026-12-06T00:00:00Z",
            **config, "approval": approval, "technical_qc": {"pass": True}, "outputs": results,
            "user_acceptance": {"status": "ACCEPTED",
                                **{f"{key}_sha256": value["sha256"] for key, value in results.items()}}
            if accepted else "PENDING",
        })
        return receipt

    def revised(self):
        plan = copy.deepcopy(self.plan)
        plan["revision"] = 2
        plan["shots"][1]["description"] = "A modest change to the view"
        return plan

    def test_prop_adoption_preserves_reviewed_events_and_checks_shot_evidence(self):
        spec = work.manifest(self.name)
        plan_path = self.path.parent / self.original["scene_plan"]
        media = self.path.with_name("proof.png")
        media.write_bytes(b"reference")
        hashes = {path.name: {"path": str(path), "sha256": sha256(path)} for path in (media, self.path, plan_path)}
        hero = next(row for row in self.plan["objects"] if row["id"] == "hero")
        draft = self.path.with_name("props.json")
        write_json(draft, {"work": self.name, "baseline": hashes["work.json"], "scene_plan": hashes[plan_path.name],
                           "timing": {row["id"]: [row["start"], row["end"]] for row in self.plan["shots"]},
                           "sources": {"portrait": hashes[media.name]}, "groups": [{
                               "id": "hero", "parent": hero.get("parent"), "shots": ["shot_1", "shot_2"],
                               "anchor": {"world_location": hero["location"]}, "references": ["portrait"],
                           }], "events": [{"id": "exit", "object": "hero", "shot": "shot_1", "frame": 1,
                                          "state": "offscreen_retain_identity"},
                                         {"id": "unproven", "object": "hero", "shot": "shot_2", "frame": 12,
                                          "state": "changed"}]})
        provider = director_providers.selection(spec)["provider"]
        report = {"tier": "T2", "route": {"provider": provider}, "draft_sha256": sha256(draft),
                  "provider": {"name": provider, "sent_images": {"evidence": {"source_sha256": sha256(media)}}},
                  "evidence": {"evidence": hashes[media.name]}}
        decisions = {"groups": [{"id": "hero", "decision": "ADOPT", "note": "identity"}],
                     "events": [{"id": "exit", "decision": "ADOPT", "note": "offscreen"},
                                {"id": "unproven", "decision": "REVISE", "note": "unseen"}]}
        key = director_receipts.key(self.name, theater_semantics.PROP_REVIEW, report)
        director_receipts.save(self.name, key, theater_semantics.PROP_REVIEW, decisions, report)
        accepted = theater_semantics.adopt_props(self.name, draft, key)
        self.assertEqual(theater_semantics.adopt_props(self.name, draft, key), accepted)
        scope = theater_semantics.prop_scope(self.name, "shot_2")
        self.assertEqual(scope["review_key"], key)
        self.assertEqual(scope["prior_events"]["hero"]["state"], "offscreen_retain_identity")
        self.assertEqual(scope["events"], [])
        self.assertEqual(scope["pending"]["events"], ["unproven"])
        with self.assertRaisesRegex(ProduceError, "unproven"):
            theater_semantics.prop_scope(self.name, "shot_2", verify=True)
        self.assertEqual(sha256(self.path), hashes["work.json"]["sha256"])
        media.write_bytes(b"different")
        with self.assertRaisesRegex(ProduceError, "evidence changed"):
            theater_semantics.prop_scope(self.name, "shot_1", verify=True)
        review_path = director_receipts.attempt_directory(self.name, key) / "receipt.json"
        review_path.unlink()
        with self.assertRaisesRegex(ProduceError, "T2 receipt is missing"):
            theater_semantics.prop_scope(self.name, "shot_1", verify=True)

    def test_automatic_prop_migration_adopts_identity_but_blocks_proxy_before_pilot(self):
        provider = director_providers.selection(work.manifest(self.name))["provider"]
        media = self.path.with_name("evidence.png")
        media.write_bytes(b"adopted reference bytes")
        proof = {"path": str(media), "sha256": sha256(media)}
        take = work.run_dir(self.name, "adopted")
        take.mkdir(parents=True)
        write_json(take / "render_config.json", {})
        inventory = {"groups": [{"id": "hero", "name": "a traveling object", "reason": "recurring",
                                  "quantity": 1, "shots": ["shot_1", "shot_2"]}], "events": []}
        with patch.object(shot_review, "configuration", return_value={}), \
             patch.object(shot_review, "accepted", return_value={"status": "ADOPTED"}), \
             patch.object(shot_review, "evidence", return_value=(proof, media)), \
             patch.object(director_providers, "Session") as factory:
            session = factory.return_value
            session.current = {"provider": provider}
            session.receipt_selection.return_value = {"provider": provider}
            session.receipt.return_value = {"provider": {"name": provider}}
            session.route.return_value = {"provider": provider}
            session.last_provider = {"name": provider}
            session.timeout = 60

            def perform(task, request, schema, *, validate, **options):
                if task == "direct":
                    self.assertIn("shot_2", request["messages"][1]["content"])
                    return validate(inventory)
                self.assertEqual(options["tier"], "T2")
                self.assertEqual(request["review_images"], {"shot-shot_1": proof, "shot-shot_2": proof})
                session.last_provider["sent_images"] = {name: {"source_sha256": proof["sha256"]}
                                                        for name in request["review_images"]}
                return validate({"groups": [{"id": "hero", "decision": "ADOPT", "note": "stable appearance"}],
                                 "events": []})

            session.perform.side_effect = perform
            report = theater_semantics.prepare_props(self.name, timeout=60)
            self.assertEqual(theater_semantics.prepare_props(self.name, timeout=60), report)
            self.assertEqual(session.perform.call_count, 2)
            self.assertEqual(report["groups"], 1)
            self.assertEqual(theater_semantics.prop_scope(self.name, "shot_1", verify=True)["extraction"],
                             report["extraction"])
            with patch.object(work, "tools") as tools:
                with self.assertRaisesRegex(ProduceError, "production mesh.*hero"):
                    work.pilot(self.name, "blocked")
                tools.assert_not_called()

            plan_path = self.path.parent / self.original["scene_plan"]
            asset = {"path": "hero.blend", "sha256": visual.digest(b"approved mesh")}
            mesh = scene_builder.asset_snapshot(plan_path.parent, "hero", asset)
            mesh.parent.mkdir(parents=True)
            mesh.write_bytes(b"approved mesh")
            hero = next(row for row in self.plan["objects"] if row["id"] == "hero")
            hero["asset"] = asset
            write_json(plan_path, self.plan)
            with self.assertRaisesRegex(ProduceError, "active scene"):
                theater_semantics.generation_props(self.name, "shot_1")
            current = theater_semantics.prepare_props(self.name, timeout=60)
            self.assertEqual(theater_semantics.generation_props(self.name, "shot_1")["shot_1"]["authority_key"],
                             current["authority"])
            spec = work.manifest(self.name)
            strategy = {"mode": "hybrid", "allow": [{"region": [0, 0, 1, 1], "attributes": ["appearance"]}]}
            versions = []
            for shot in self.plan["shots"]:
                bound = theater_semantics.h3_prop_authority(
                    self.name, spec, self.plan, shot | {"production_strategy": strategy}, mode="fl2va")
                self.assertEqual(bound["scope"]["authority_key"], current["authority"])
                versions.append(bound["objects"]["hero"]["asset_version"])
            self.assertEqual(versions[0], versions[1])
            with self.assertRaisesRegex(ValueError, "T2-approved reference view"):
                theater_semantics.h3_prop_authority(self.name, spec, self.plan,
                    self.plan["shots"][0] | {"production_strategy": strategy}, mode="ref2va")
            with self.assertRaisesRegex(ProduceError, "layer-scoped generation"):
                theater_semantics.generation_props(self.name, "shot_1", unscoped=True)
        self.assertFalse(work.run_dir(self.name, "blocked").exists())

    def test_screenplay_only_prop_blocks_its_shots_without_creating_a_proxy(self):
        script = self.path.with_name("screenplay.txt")
        script.write_text("The courier hands over a brass compass.", encoding="utf-8")
        spec = work.manifest(self.name)
        plan = {key: value for key, value in self.plan.items() if key != "object_continuity"}
        write_json(self.path, spec | {"production": spec["production"] | self.bundle("screenplay", plan),
                                     "sources": [{"role": "screenplay", "path": script.name,
                                                  "sha256": sha256(script)}]})
        provider = director_providers.selection(spec)["provider"]
        with patch.object(director_providers, "Session") as factory:
            session = factory.return_value
            session.receipt_selection.return_value = {"provider": provider}
            session.last_provider = {"name": provider}
            def perform(task, request, schema, *, validate, **kwargs):
                self.assertIn("brass compass", request["messages"][1]["content"])
                return validate({"groups": [], "events": [], "unbound": [
                    {"name": "brass compass", "shots": ["shot_2"], "reason": "held"}]})
            session.perform.side_effect = perform
            draft = theater_semantics.prepare_props(self.name)
        self.assertEqual(draft["status"], "AWAITING_PROP_BINDING")
        self.assertEqual(theater_semantics.generation_props(self.name, "shot_1"), {})
        with self.assertRaisesRegex(ProduceError, "shot_2.*brass compass"):
            theater_semantics.generation_props(self.name, "shot_2")
        with patch.object(work, "tools", side_effect=AssertionError("Continuity T0 must run before renderer setup")):
            for entry in (work.pilot, work.render):
                with self.subTest(entry=entry.__name__), self.assertRaisesRegex(ProduceError, "brass compass"):
                    entry(self.name, "blocked-screenplay")
        self.assertFalse(work.run_dir(self.name, "blocked-screenplay").exists())
        script.write_text("A revised story.", encoding="utf-8")
        with self.assertRaisesRegex(ProduceError, "Screenplay source changed"):
            theater_semantics.generation_props(self.name, "shot_2")

    def test_snapshot_is_stable_under_provider_selection_and_context_compilation(self):
        first = theater.snapshot(self.name, save=True)
        director_providers.use(self.name, "openai-compatible")
        director_providers.use(self.name, "deepseek")
        packet = context_compile.compile_context(self.name, "shot_2", "revise")
        request = context_compile.director_request(packet, "revise only the selected shot", {})
        self.assertEqual(request["context_provenance"]["theater"]["snapshot_sha256"], first["sha256"])
        self.assertEqual(request["context_provenance"]["theater"]["diff"]["changed"], [])
        self.assertEqual(packet["context"]["persistent_object_state"]["protected"],
                         [{"objects": ["hero"], "shots": ["shot_2"]}])
        self.assertEqual(context_refs.resolve("object:stage/hero")["status"], "OK")
        self.assertEqual(theater.read("state:stage/hero", frame=14)["value"]["visible"], True)
        self.assertEqual(theater.search(self.name, kind="object")[0]["ref"], "object:stage/hero")
        self.assertEqual(theater.snapshot(self.name, save=True), first)

    def test_locked_sale_links_story_to_edit_without_inferring_cognition(self):
        hero = self.plan["objects"][0]
        self.plan["objects"] += [dict(hero, id="spare", location=[2, 0, 0]),
                                 dict(hero, id="shelf", location=[0, 2, 0])]
        packaging = object_continuity.asset_version(hero, {"blue": self.plan["materials"][0]})
        product = {"sku": "drink", "packaging_sha256": packaging, "stock_location": "shelf"}
        self.plan["object_continuity"]["objects"] = [
            {"id": "hero", "shots": ["shot_2"], "product": product},
            {"id": "spare", "shots": ["shot_1"], "product": product},
        ]
        self.plan["shots"][1]["beats"] = [{"frame": 13, "note": "A drink can rolls out past the flap."}]
        write_json(self.path.parent / self.original["scene_plan"], self.plan)
        sale = {"id": "hero", "frame": 13, "event": {"id": "sold", "kind": "sale"}}
        base = theater.snapshot(self.name)["sha256"]
        action = {"object": "hero", "frame": 13, "requires": {"product": product}, "set": {"event": sale["event"]}}
        rehearsal = theater_semantics.rehearse(self.name, {"base": base, "actions": [action]})
        self.assertFalse(rehearsal["approved"])
        self.assertEqual(rehearsal["transitions"][0]["inventory"]["stock_at_frame"][0]["quantity"], 1)
        self.assertEqual(theater.snapshot(self.name)["sha256"], base)
        approval = story_events.authorize_sale(self.name, self.plan, sale, "shot_2")
        self.plan["object_continuity"]["changes"].append(sale | {"approval": approval})
        publication = self.bundle("sale", self.plan)
        spec = work.manifest(self.name)
        write_json(self.path, spec | {"production": spec["production"] | publication})

        before = theater_semantics.understand(self.name, shot="shot_2", frame=12)
        after = theater_semantics.understand(self.name, shot="shot_2", frame=13)
        def stock(view):
            return view["layers"]["Expected"]["shots"]["shot_2"]["inventory"][0]
        self.assertEqual(stock(before)["quantity"], 2)
        self.assertEqual(stock(after)["units"], ["spare"])
        self.assertEqual(stock(after)["packaging_sha256"], packaging)
        self.assertEqual(after["time"]["story"]["events"][0]["id"], "sold")
        self.assertEqual(after["time"]["story"]["clock"], {"status": "UNKNOWN"})
        self.assertEqual(after["epistemics"]["characters"], {"status": "UNKNOWN"})
        self.assertEqual(after["epistemics"]["audience"]["status"], "UNKNOWN")
        self.assertIn("object:stage/spare", after["layers"]["Expected"]["facts"])
        packet = context_compile.compile_context(self.name, "shot_2", "revise")
        state = packet["context"]["persistent_object_state"]
        self.assertEqual(state["inventory_events"][0]["inventory"]["stock_at_frame"][0]["quantity"], 1)
        self.assertEqual(state["inventory_at_shot_start"]["shot_2"][0]["quantity"], 2)
        request = sale_request(packet)
        body = json.loads(request["messages"][1]["content"])
        self.assertEqual(set(body), {"locked_sale"})
        sale = body["locked_sale"]
        self.assertEqual(sale["stock_before_frame"][0]["quantity"], 2)
        self.assertEqual(sale["stock_at_frame"][0]["quantity"], 1)
        self.assertEqual(sale["stock"]["packaging_sha256"], packaging)

    def test_candidate_requires_pinned_adoption_and_acceptance_and_restore_reuses_bundle(self):
        self.take("initial", self.original, self.plan)
        base = theater.snapshot(self.name, save=True)
        candidate = self.revised()
        production = self.bundle("candidate", candidate)
        receipt = self.take("candidate", production, candidate, accepted=False)
        proposal = theater.propose(self.name, "scene-builds/candidate", theater.snapshot(self.name)["sha256"],
                                   "candidate")
        manifest = self.path.read_bytes()
        with self.assertRaisesRegex(ProduceError, "user-accepted"):
            theater.commit(self.name, proposal["receipt"])
        self.assertEqual(manifest, self.path.read_bytes())
        row = visual.load(receipt)
        row["user_acceptance"] = {"status": "ACCEPTED", **{
            f"{key}_sha256": value["sha256"] for key, value in row["outputs"].items()
        }}
        write_json(receipt, row)
        committed = theater.commit(self.name, proposal["receipt"])
        self.assertEqual(theater.commit(self.name, proposal["receipt"]), committed)
        self.assertEqual(theater.diff(self.name, base["sha256"])["changed"], ["plan:stage", "shot:stage/shot_2"])
        restored = theater.restore(self.name, base["sha256"], theater.snapshot(self.name)["sha256"], "initial")
        self.assertEqual(restored["status"], "COMMITTED")
        self.assertEqual(work.manifest(self.name)["production"]["scene_plan"], self.original["scene_plan"])

    def test_world_retains_unlisted_prop_and_resolves_its_assembly(self):
        self.plan["object_continuity"]["objects"][0]["shots"] = ["shot_1"]
        self.plan["objects"][0]["parent"] = "carrier"
        self.plan["objects"].append(dict(self.plan["objects"][0], id="carrier", parent=None))
        del self.plan["objects"][-1]["parent"]
        write_json(self.path.parent / self.original["scene_plan"], self.plan)

        report = theater_semantics.understand(self.name, shot="shot_2", frame=14)
        authority = report["authority"]
        self.assertEqual(authority["objects"]["hero"]["state"]["location"], [0, 0, 0])
        self.assertEqual(authority["objects"]["hero"]["parent"], "carrier")
        self.assertEqual(authority["objects"]["hero"]["material"]["ref"], "material:stage/blue")
        self.assertEqual(report["visibility"]["shot_2"]["objects"]["hero"]["status"], "UNMEASURED")
        self.assertEqual(report["layers"]["Observed"], [])

    def test_locked_shot_rejects_carried_prop_change_from_another_shot(self):
        self.plan["object_continuity"]["objects"][0]["shots"] = ["shot_2"]
        candidate = copy.deepcopy(self.plan)
        candidate["object_continuity"]["changes"] = [{"id": "hero", "frame": 2, "visible": False}]
        with self.assertRaisesRegex(ProduceError, "locked.*shot_1"):
            theater._protect(self.name, work.manifest(self.name), self.plan, candidate)

    def test_prop_reference_view_resolves_the_adopted_payload_and_rejects_drift(self):
        from clapperboard import art_direction
        from test_art_direction import lantern_direction

        reference = self.path.parent / "front.png"
        reference.write_bytes(b"front of canonical prop")
        receipt = self.path.parent / "front.receipt.json"
        write_json(receipt, {"purpose": visual.FORMAL_VISUAL, "decision": {"state": "ADOPT"},
                             "outputs": [{"path": reference.name, "sha256": sha256(reference)}]})
        pin = sha256(receipt)
        art_direction.adopt(self.name, lantern_direction() | {"anchors": [
            {"kind": "prop", "name": "same-can", "receipt": receipt.name, "sha256": pin},
        ]}, "Director", "Reviewer")
        self.plan["object_continuity"]["objects"][0]["reference_views"] = [
            {"view": "front", "anchor": "same-can", "sha256": pin},
        ]
        scene_plan.validate(self.plan)
        write_json(self.path.parent / self.original["scene_plan"], self.plan)
        view = theater_semantics.understand(self.name, "shot_2")
        self.assertEqual(view["authority"]["objects"]["hero"]["reference_views"],
                         {"front": {"ref": "anchor:stage/same-can", "sha256": pin}})
        reference.write_bytes(b"a different prop")
        with self.assertRaisesRegex(ProduceError, "anchor evidence changed"):
            theater_semantics.understand(self.name, "shot_2")

    def test_publication_honors_the_latest_receipt_bound_user_review(self):
        candidate = self.revised()
        production = self.bundle("candidate", candidate)
        receipt = self.take("candidate", production, candidate)
        checksum = sha256(receipt)
        proposal = theater.propose(self.name, "scene-builds/candidate", theater.snapshot(self.name)["sha256"], "candidate")
        delivery.review(checksum, "REJECT", "Fixture user", "Requires another pass")
        self.assertEqual(theater.read("acceptance:stage/candidate")["value"]["status"], "REJECTED")
        with self.assertRaisesRegex(ProduceError, "user-accepted"):
            theater.commit(self.name, proposal["receipt"])

        decision = delivery.review(checksum, "ACCEPT", "Fixture user", "Ready")
        result = theater.commit(self.name, proposal["receipt"])
        self.assertEqual(result["status"], "COMMITTED")
        self.assertEqual(result["proof"]["receipt_sha256"], checksum)
        self.assertEqual(result["proof"]["user_review"],
                         {"field": "/history/1", "sha256": scene_plan.checksum(decision)})
        self.assertEqual(sha256(receipt), checksum)

    def test_restore_uses_the_requested_takes_exact_build(self):
        self.take("initial", self.original, self.plan)
        target = theater.snapshot(self.name, save=True)["sha256"]
        self.bundle("aaa-second-build", self.plan, scene_bytes=b"second blend for the same plan")
        candidate = self.revised()
        production = self.bundle("candidate", candidate)
        self.take("candidate", production, candidate)
        proposal = theater.propose(self.name, "scene-builds/candidate", theater.snapshot(self.name)["sha256"], "candidate")
        theater.commit(self.name, proposal["receipt"])
        base = theater.snapshot(self.name)["sha256"]

        result = theater.restore(self.name, target, base, "initial")
        self.assertEqual(result["status"], "COMMITTED")
        self.assertEqual(work.manifest(self.name)["production"]["scene"], self.original["scene"])
        self.assertEqual(theater.restore(self.name, target, base, "initial"), result)
        with self.assertRaisesRegex(ProduceError, "Take does not match the saved snapshot"):
            theater.restore(self.name, target, theater.snapshot(self.name)["sha256"], "candidate")

    def test_restore_rejects_a_scene_pin_outside_the_takes_plan_bundle(self):
        receipt = self.take("initial", self.original, self.plan)
        other = self.bundle("second-build", self.plan)
        run = work.run_dir(self.name, "initial")
        config_path, job_path = run / "render_config.json", run / "delivery.job.json"
        config = visual.load(config_path)
        scene = config["plugins"]["renderer"]["scene"]
        scene["path"] = str(self.path.parent / other["scene"])
        self.assertEqual(sha256(Path(scene["path"])), scene["sha256"])
        write_json(config_path, config)
        write_json(job_path, visual.load(job_path) | config)
        write_json(receipt, visual.load(receipt) | config | {"job_sha256": sha256(job_path)})
        target = theater.snapshot(self.name, save=True)["sha256"]
        manifest = self.path.read_bytes()

        with self.assertRaisesRegex(ProduceError, "Take scene pin does not match its plan bundle"):
            theater.restore(self.name, target, target, "initial")
        self.assertEqual(self.path.read_bytes(), manifest)

    def test_drift_and_locks_reject_candidate_without_publishing(self):
        candidate = self.revised()
        production = self.bundle("candidate", candidate)
        self.take("candidate", production, candidate)
        proposal = theater.propose(self.name, "scene-builds/candidate", theater.snapshot(self.name)["sha256"],
                                   "candidate")
        spec = work.manifest(self.name)
        write_json(self.path, spec | {"premise": "A new premise"})
        with self.assertRaisesRegex(ProduceError, "Snapshot changed"):
            theater.commit(self.name, proposal["receipt"])
        write_json(self.path, spec)
        candidate = self.revised()
        candidate["shots"][0]["description"] = "Change to a locked shot"
        production = self.bundle("locked", candidate)
        self.take("locked", production, candidate)
        proposal = theater.propose(self.name, "scene-builds/locked", theater.snapshot(self.name)["sha256"], "locked")
        with self.assertRaisesRegex(ProduceError, "Shot is locked"):
            theater.commit(self.name, proposal["receipt"])

    def test_approved_timed_event_is_read_at_exact_frame_and_cannot_be_rewritten(self):
        event = {"id": "hero", "frame": 14, "visible": False}
        key = director_receipts.key(self.name, "art_review", event)
        director_receipts.save(self.name, key, "art_review", {"continuity": {"decision": "ADOPT"}},
                               {"object_change_sha256": scene_plan.checksum(event)})
        receipt = director_receipts.attempt_directory(self.name, key) / "receipt.json"
        event["approval"] = {"key": key, "sha256": sha256(receipt)}
        candidate = self.revised()
        candidate["object_continuity"]["changes"].append(event)
        production = self.bundle("event", candidate)
        self.take("event", production, candidate)
        proposal = theater.propose(self.name, "scene-builds/event", theater.snapshot(self.name)["sha256"], "event")
        theater.commit(self.name, proposal["receipt"])
        self.assertTrue(theater.read("state:stage/hero", frame=13)["value"]["visible"])
        self.assertFalse(theater.read("state:stage/hero", frame=14)["value"]["visible"])
        self.assertEqual(theater.read("event:stage/hero~14")["value"], event)
        receipt.write_bytes(b"{}")
        self.assertEqual(context_refs.resolve("event:stage/hero~14")["status"], "STALE")

    def test_semantic_projection_deduplicates_states_and_refuses_stale_expansion(self):
        whole = theater_semantics.understand(self.name)
        expected = whole["layers"]["Expected"]
        self.assertEqual(list(whole["layers"]), ["Intended", "Expected", "Observed", "Accepted"])
        self.assertEqual(len(expected["states"]), 1)
        self.assertEqual(expected["shots"]["shot_1"]["expected_state_sha256"],
                         expected["shots"]["shot_2"]["expected_state_sha256"])
        self.assertEqual(whole["time"]["story"], {"status": "UNKNOWN"})
        target = theater_semantics.understand(self.name, "shot_2")
        base = theater.snapshot(self.name, save=True)
        changed = copy.deepcopy(self.plan)
        changed["materials"][0]["metallic"] = .25
        write_json(self.path.parent / self.original["scene_plan"], changed)
        impact = theater_semantics.affected(self.name, base["sha256"])
        self.assertEqual(impact["shot_working_sets"], ["shot:stage/shot_1", "shot:stage/shot_2"])
        with self.assertRaisesRegex(ProduceError, "source, evidence or working set changed"):
            theater_semantics.understand(self.name, "shot_2", expect=target["sha256"])

    def test_unused_geometry_does_not_invalidate_shot_summaries(self):
        baseline = theater_semantics.understand(self.name, "shot_2")
        base = theater.snapshot(self.name, save=True)
        changed = copy.deepcopy(self.plan)
        changed["objects"].append(changed["objects"][0] | {"id": "unused_prop"})
        write_json(self.path.parent / self.original["scene_plan"], changed)
        impact = theater_semantics.affected(self.name, base["sha256"])
        self.assertIn("object:stage/unused_prop", impact["added"])
        self.assertEqual(impact["shot_working_sets"], [])
        self.assertEqual(theater_semantics.understand(self.name, "shot_2", expect=baseline["sha256"]), baseline)

    def test_rehearsal_evaluates_exact_preconditions_without_writing(self):
        base = theater.snapshot(self.name)
        hide = {"object": "hero", "frame": 14, "requires": {"visible": True}, "set": {"visible": False}}
        restore = {"object": "hero", "frame": 16, "requires": {"visible": False}, "set": {"visible": True}}
        valid = {"base": base["sha256"], "actions": [hide, restore]}
        invalid = valid | {"actions": [restore]}
        draft = theater_semantics.rehearse(self.name, valid)
        self.assertEqual(draft["outcome"], "EXPECTED")
        self.assertFalse(draft["approved"])
        self.assertEqual(draft["transitions"][0]["result"], {"visible": False})
        self.assertEqual(draft["causal_order"], [
            {"from": "action-1", "to": "action-2", "relation": "reads_prior_state"}])
        self.assertEqual(draft["affected"][0]["shots"], ["shot_2"])
        results = theater_semantics.compare(self.name, [valid, invalid])
        self.assertEqual([row["outcome"] for row in results["options"]], ["EXPECTED", "REJECTED"])
        with self.assertRaisesRegex(ProduceError, "Shot is locked"):
            theater_semantics.rehearse(self.name, valid | {"actions": [hide | {"frame": 5}]})
        qty = hide | {"requires": {"quantity": 3}, "set": {"quantity": 2}}
        with self.assertRaisesRegex(ProduceError, "supported preconditions"):
            theater_semantics.rehearse(self.name, valid | {"actions": [qty]})
        self.assertEqual(theater.snapshot(self.name), base)

    def test_delivery_evidence_requires_matching_bytes_and_acceptance(self):
        receipt = self.take("first", self.original, self.plan)
        entry = visual.load(receipt)
        audio = receipt.parent / "source.wav"
        audio.write_bytes(b"approved audio fixture")
        entry["inputs"] = {"audio": {"path": str(audio), "sha256": sha256(audio)}}
        write_json(receipt, entry)
        view = theater_semantics.understand(self.name, "shot_1", take="first")
        evidence_snapshot = theater.snapshot(self.name, take="first", save=True)
        observed = view["layers"]["Observed"]
        self.assertEqual({row["modality"] for row in observed}, {"image", "video", "audio"})
        self.assertTrue(any(row["scope"] == "delivery" for row in view["layers"]["Accepted"]))
        Path(entry["outputs"]["video"]["path"]).write_bytes(b"modified")
        with self.assertRaisesRegex(ProduceError, "source, evidence or working set changed"):
            theater_semantics.understand(self.name, "shot_1", take="first", expect=view["sha256"])
        self.assertEqual(theater_semantics.understand(self.name, "shot_1", take="first")["layers"]["Accepted"], [])
        affected = theater_semantics.affected(self.name, evidence_snapshot["sha256"])
        self.assertEqual(affected["shot_working_sets"], [])
        self.assertIn("evidence:stage/first/whole/video", affected["removed"])

    def test_geometry_evidence_links_shot_and_semantic_objects_without_approving(self):
        from PIL import Image

        self.take("geometry", self.original, self.plan, accepted=False)
        sample = {"path": "fixture", "sha256": "1" * 64}
        image = self.path.parent / "outside.png"
        Image.new("L", (2, 2)).save(image)
        mask = {"path": str(image), "sha256": sha256(image), "members": ["hero"]}
        geometry = {"native": sample, "depth": sample, "normal": sample, "pose": sample,
                    "masks": {"hero": mask}, "objects": {"hero": {"ray_visible_fraction": 0,
                                                                  "bounds_xyxy": [1.1, 0.2, 1.6, 0.8]}}}
        target = "evidence:stage/geometry/shot_1/geometry"
        with (patch("clapperboard.pilot_observed.read_geometry", return_value=geometry) as read,
              patch("clapperboard.shot_review.evidence", return_value=({"sha256": "2" * 64, "frame": 5}, self.path)),
              patch("clapperboard.shot_review.accepted", return_value=None)):
            observation = theater.read(target)
            self.assertEqual(observation["status"], "OK")
            self.assertIn("object:stage/hero", observation["relations"])
            self.assertIn("shot:stage/shot_1", observation["relations"])
            understood = theater_semantics.understand(self.name, "shot_1", take="geometry")
            self.assertEqual(understood["layers"]["Accepted"], [])
            self.assertTrue(any(item["modality"] == "geometry" for item in understood["layers"]["Observed"]))
            self.assertEqual(understood["visibility"]["shot_1"]["objects"]["hero"]["status"], "OUT_OF_FRAME")
            self.assertTrue(understood["authority"]["objects"]["hero"]["state"]["visible"])
            read.reset_mock()
            changed = copy.deepcopy(self.plan)
            changed["shots"][0]["description"] = "A different composition."
            write_json(self.path.parent / self.original["scene_plan"], changed)
            self.assertEqual(theater.read(target)["status"], "MISSING")
            read.assert_not_called()

    def test_semantic_delivery_acceptance_uses_latest_review_bound_to_receipt(self):
        first = self.take("previous", self.original, self.plan)
        first_sha = sha256(first)
        delivery.review(first_sha, "REJECT", "Fixture user", "Reject formerly accepted media")
        view = theater_semantics.understand(self.name, "shot_1", take="previous")
        self.assertEqual(theater.read("acceptance:stage/previous")["value"]["status"], "REJECTED")
        self.assertFalse(any(row["scope"] == "delivery" for row in view["layers"]["Accepted"]))
        self.assertTrue(any(row.get("slot") == "video" for row in view["layers"]["Observed"]))
        review_path = delivery.review_path(delivery.find(first_sha))
        write_json(review_path, visual.load(review_path) | {"receipt_sha256": "0" * 64})
        stale = theater_semantics.understand(self.name, "shot_1", take="previous")["layers"]
        self.assertFalse(any(row["scope"] == "delivery" for row in stale["Accepted"]))
        self.assertTrue(any(row.get("slot") == "video" for row in stale["Observed"]))

        pending = self.take("pending", self.original, self.plan, accepted=False)
        pending_sha = sha256(pending)
        decision = delivery.review(pending_sha, "ACCEPT", "Fixture user", "Approve the exact delivery")
        view = theater_semantics.understand(self.name, "shot_1", take="pending")
        accepted, = [row for row in view["layers"]["Accepted"] if row["scope"] == "delivery"]
        self.assertEqual(accepted["source_sha256"], pending_sha)
        self.assertEqual(accepted["user_review"], {"field": "/history/0", "sha256": scene_plan.checksum(decision)})

    def test_mismatched_legacy_acceptance_pin_is_pending_in_all_read_paths(self):
        receipt = self.take("legacy", self.original, self.plan)
        record = visual.load(receipt)
        record["user_acceptance"]["video_sha256"] = "0" * 64
        write_json(receipt, record)

        self.assertEqual(delivery.find(sha256(receipt))["acceptance"]["status"], "PENDING")
        self.assertEqual(theater.read("acceptance:stage/legacy")["value"]["status"], "PENDING")
        layers = theater_semantics.understand(self.name, "shot_1", take="legacy")["layers"]
        self.assertFalse(any(row["scope"] == "delivery" for row in layers["Accepted"]))

    def test_unexpected_asset_bytes_invalidate_dependent_working_sets(self):
        plan = copy.deepcopy(self.plan)
        hero = plan["objects"][0]
        hero.pop("material_id")
        hero.pop("primitive")
        hero.pop("ground_snap")
        directory = self.path.parent / "scene-builds" / "asset-version"
        directory.mkdir(parents=True)
        asset_path = directory / "assets" / "hero.blend"
        asset_path.parent.mkdir()
        asset_path.write_bytes(b"locked costume")
        hero["asset"] = {"path": "artist/hero.blend", "collection": "Hero", "source": "artist",
                         "license": "CC0-1.0", "sha256": sha256(asset_path)}
        write_json(directory / scene_builder.PLAN, plan)
        write_json(directory / scene_builder.BUILD, {"assets": {"hero": hero["asset"]}})
        spec = work.manifest(self.name)
        write_json(self.path, spec | {"production": spec["production"] | {
            "scene_plan": "scene-builds/asset-version/scene_plan.json"}})
        initial = theater_semantics.understand(self.name, "shot_2")
        saved = theater.snapshot(self.name, save=True)
        asset_path.write_bytes(b"modified costume")
        changes = theater_semantics.affected(self.name, saved["sha256"])
        self.assertEqual(changes["shot_working_sets"], ["shot:stage/shot_1", "shot:stage/shot_2"])
        self.assertIn("asset:" + hero["asset"]["sha256"], changes["changed"])
        with self.assertRaisesRegex(ProduceError, "source, evidence or working set changed"):
            theater_semantics.understand(self.name, "shot_2", expect=initial["sha256"])

    def test_observed_defect_receipt_is_pinned_and_cannot_adopt(self):
        self.take("sample", self.original, self.plan, accepted=False)
        run = work.run_dir(self.name, "sample")
        config_path = run / "render_config.json"
        renderer = visual.load(config_path)["plugins"]["renderer"]
        folder = run.parent / "observed"
        folder.mkdir()
        image = folder / "frame.png"
        image.write_bytes(b"pilot bytes")
        pin = {"path": str(image.relative_to(work.ROOT)), "sha256": sha256(image)}
        target = renderer["shots"][1]
        path = folder / "receipt.json"
        write_json(path, {
            "schema": "clapperboard-observed-review/1", "layer": "Observed", "work": self.name,
            "authority": {
                "render_config": {"path": str(config_path.relative_to(work.ROOT)), "sha256": sha256(config_path)},
                "shared_sha256": renderer["shared_sha256"],
                "shots": {row["id"]: {k: row[k] for k in ("cache_key", "plan_sha256", "start_frame", "end_frame")}
                          for row in renderer["shots"]},
                **{k: renderer[k] for k in ("scene", "scene_plan", "scene_build")},
            },
            "evidence": {"frame": pin},
            "observations": [{"id": "occlusion", "shot": "shot_2", "status": "defect",
                              "measured": [{"frame": 14, "rgb": pin, "full_pixels": 0}]}],
            "repair_targets": [{
                "shot_id": "shot_2", "reason_id": "occlusion", "expected_cache_key": target["cache_key"],
                "expected_shared_sha256": renderer["shared_sha256"], "expected_plan_sha256": target["plan_sha256"],
                "frames_inclusive": [12, 23],
            }],
        })
        relative = str(path.relative_to(work.ROOT))
        d = theater_semantics.understand(self.name, "shot_2", observation=relative)
        self.assertEqual(d["layers"]["Observed"][0]["repair_targets"][0]["shot_id"], "shot_2")
        self.assertEqual(d["layers"]["Accepted"], [])
        image.write_bytes(b"tampered")
        with self.assertRaisesRegex(ProduceError, "Observed evidence changed"):
            theater_semantics.understand(self.name, "shot_2", observation=relative)

    def test_migrate_preserves_snapshot_and_uses_cross_projection_identity(self):
        current = theater.snapshot(self.name)
        old = {key: value for key, value in current.items() if key not in ("sha256", "source_fingerprint")}
        old["entries"] = {ref: {k: v for k, v in info.items() if k in ("sha256", "relations")}
                          for ref, info in current["entries"].items()}
        old["sha256"] = scene_plan.checksum(old)
        key = director_receipts.key(self.name, theater.SNAPSHOT, {"sha256": old["sha256"]})
        director_receipts.save(self.name, key, theater.SNAPSHOT, old, {})
        path = director_receipts.attempt_directory(self.name, key) / "receipt.json"
        before = path.read_bytes()
        migrated = theater.migrate(self.name, old["sha256"], save=True)
        self.assertEqual(migrated["source_fingerprint"], current["source_fingerprint"])
        self.assertEqual(theater.migrate(self.name, old["sha256"], save=True), migrated)
        self.assertEqual(before, path.read_bytes())
