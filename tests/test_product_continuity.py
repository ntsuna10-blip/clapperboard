import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from clapperboard import director_receipts, object_continuity, produce, scene_plan, story_events, work
from test_scene_plan import sample_plan


class ProductContinuityTests(unittest.TestCase):
    def setUp(self):
        self.plan = sample_plan()
        first = self.plan["objects"][0]
        self.plan["objects"] += [dict(first, id="second", location=[2, 0, 0]),
                                 dict(first, id="shelf", location=[0, 2, 0])]
        packaging = object_continuity.asset_version(first, {"blue": self.plan["materials"][0]})
        self.plan["object_continuity"] = {
            "objects": [{"id": unit, "shots": ["shot_1", "shot_2"], "product": {
                "sku": "packaged_item", "packaging_sha256": packaging, "stock_location": "shelf"}}
                for unit in ("hero", "second")],
            "changes": [],
        }
        self.sale = {"id": "hero", "frame": 12, "location": [4, 0, 0],
                     "event": {"id": "unit_sold", "kind": "sale"},
                     "approval": {"key": "a" * 64, "sha256": "b" * 64}}

    def test_approval_uses_manifest_identity_for_local_and_tracked_works(self):
        self.plan["object_continuity"]["changes"] = [self.sale]
        scene_plan.validate(self.plan)
        event_sha = scene_plan.checksum({key: value for key, value in self.sale.items() if key != "approval"})
        with TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            key = self.sale["approval"]["key"]
            work_id = "sample-work"
            director_receipts.save(work_id, key, "art_review", {"continuity": {"decision": "ADOPT"}},
                                   {"object_change_sha256": event_sha})
            receipt = director_receipts.attempt_directory(work_id, key) / "receipt.json"
            self.sale["approval"]["sha256"] = sha256(receipt.read_bytes()).hexdigest()
            roots = ((work.local_manifest(work_id).parent, work_id),
                     (Path(temp) / "works" / "sample_work", "Sample_Work"))
            for source, manifest_id in roots:
                with self.subTest(manifest=manifest_id):
                    source.mkdir(parents=True)
                    produce.write_json(source / "work.json", {"schema": work.SPEC_SCHEMA, "work_id": manifest_id})
                    object_continuity.verify_approvals(self.plan, source)
                    self.sale["location"][0] = 5
                    with self.assertRaisesRegex(ValueError, "matching director ADOPT"):
                        object_continuity.verify_approvals(self.plan, source)
                    self.sale["location"][0] = 4

    def test_sale_projection_keeps_package_and_decrements_stock_once(self):
        self.plan["object_continuity"]["changes"] = [self.sale]
        scene_plan.validate(self.plan)
        resolved = object_continuity.for_shot(self.plan)
        self.assertEqual(object_continuity.inventory_at_frame(resolved, 11)[0]["quantity"], 2)
        for frame in (12, 23):
            state = object_continuity.at_frame(resolved, frame)
            self.assertEqual(state["hero"]["location"], [4, 0, 0])
            self.assertIsNone(state["hero"]["product"]["stock_location"])
            self.assertEqual(state["hero"]["product"]["packaging_sha256"],
                             state["second"]["product"]["packaging_sha256"])
            self.assertEqual(object_continuity.inventory_at_frame(resolved, frame)[0]["units"], ["second"])

    def test_locked_sale_receipt_binds_exact_beat_and_quantity(self):
        self.plan["shots"][1]["beats"] = [{"frame": 12, "note": "A drink can rolls out past the flap."}]
        locked = {"fps": self.plan["fps"], "frames": self.plan["total_frames"],
                  "width": self.plan["resolution"][0], "height": self.plan["resolution"][1]}
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            manifest = work.local_manifest("sample")
            manifest.parent.mkdir(parents=True)
            produce.write_json(manifest, {"schema": work.SPEC_SCHEMA, "work_id": "sample", "locked": locked,
                                          "production": {"scene_plan": "scene_plan.json"}})
            source = manifest.with_name("scene_plan.json")
            produce.write_json(source, self.plan)
            event = {key: value for key, value in self.sale.items() if key != "approval"}
            self.sale["approval"] = story_events.authorize_sale("sample", self.plan, event, "shot_2")
            self.plan["object_continuity"]["changes"].append(self.sale)
            object_continuity.verify_approvals(self.plan, manifest.parent)
            receipt = director_receipts.load("sample", self.sale["approval"]["key"])
            self.assertEqual(receipt["report"]["quantity"], {"before": 2, "after": 1})
            self.plan["shots"][1]["beats"][0]["note"] = "The flap stays closed."
            with self.assertRaisesRegex(ValueError, "locked.*beat"):
                object_continuity.verify_approvals(self.plan, manifest.parent)

    def test_reject_changed_packaging_and_double_sale(self):
        self.plan["object_continuity"]["changes"] = [
            self.sale, self.sale | {"frame": 13, "event": {"id": "duplicate_sale", "kind": "sale"}}]
        with self.assertRaisesRegex(ValueError, "not in stock"):
            scene_plan.validate(self.plan)
        self.plan["object_continuity"]["changes"].clear()
        self.plan["materials"][0]["base_rgb"] = [1, 0, 0]
        with self.assertRaisesRegex(ValueError, "packaging"):
            scene_plan.validate(self.plan)

    def test_stock_is_independent_of_camera_visibility(self):
        self.plan["object_continuity"]["changes"] = [{"id": "hero", "frame": 1, "visible": False,
                                                      "approval": self.sale["approval"]}]
        scene_plan.validate(self.plan)
        resolved = object_continuity.for_shot(self.plan)
        self.assertFalse(object_continuity.at_frame(resolved, 5)["hero"]["visible"])
        self.assertEqual(object_continuity.inventory_at_frame(resolved, 5)[0]["quantity"], 2)

    def test_sale_does_not_allow_unapproved_render_visibility_change(self):
        self.plan["object_continuity"]["changes"] = [self.sale]
        hero = object_continuity.for_shot(self.plan)["hero"]
        obj = SimpleNamespace(scale=hero["base"]["scale"], location=hero["base"]["location"],
                              hide_render=True, rotation_euler=[0, 0, 0])
        class SceneObject(dict):
            def __getattr__(self, name):
                return getattr(obj, name)

        scene_obj = SceneObject(clapperboard_asset_version=hero["asset_sha256"],
                               clapperboard_base_location=obj.location)
        scene = SimpleNamespace(objects={"Mesh:hero": scene_obj})
        with self.assertRaisesRegex(ValueError, "without director approval"):
            object_continuity.apply_frame(scene, {"hero": hero}, 12)
