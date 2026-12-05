import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from clapperboard import scene_plan
from test_scene_plan import sample_plan


class TestObjectContinuity(unittest.TestCase):
    def setUp(self):
        self.plan = sample_plan()
        self.plan["object_continuity"] = {
            "objects": [{"id": "hero", "shots": ["shot_1", "shot_2"]}],
            "changes": [],
        }

    def test_verified_storyboard_upgrade_preserves_only_known_source_pins(self):
        from clapperboard import plugins, storyboard_renderer

        old_source = "0ab81acc40884950b8c41acc9b46edaa96194bfc4718f34623dc8f4e9d74b29d"
        observed_source = "ce5dbb07506fc65a3e754ae69086ad44a74abdf337c6d595b2e9b688bb9c2ad4"
        current = Path(storyboard_renderer.__file__)
        for pinned in (old_source, observed_source):
            self.assertEqual(plugins.render_source_hash(current, pinned), pinned)

        with TemporaryDirectory() as temp:
            edited = Path(temp) / current.name
            edited.write_bytes(current.read_bytes() + b"# different renderer")
            self.assertNotEqual(plugins.render_source_hash(edited, old_source), old_source)

    def test_same_asset_identity_across_shots_and_frames(self):
        from clapperboard import object_continuity

        scene_plan.validate(self.plan)
        first = object_continuity.for_shot(self.plan, "shot_1")
        second = object_continuity.for_shot(self.plan, "shot_2")
        self.assertEqual(first, second)
        self.assertEqual(list(object_continuity.at_frame(first, 0)), ["hero"])
        self.assertEqual(object_continuity.at_frame(first, 0), object_continuity.at_frame(second, 23))
        self.plan["materials"][0]["base_rgb"] = [0.8, 0.1, 0.1]
        self.assertNotEqual(first, object_continuity.for_shot(self.plan, "shot_1"))

    def test_reject_unknown_duplicate_or_unapproved_properties(self):
        entry = self.plan["object_continuity"]["objects"][0]
        entry["shots"] = ["shot_7"]
        with self.assertRaisesRegex(ValueError, "unknown shot"):
            scene_plan.validate(self.plan)
        entry["shots"] = ["shot_1"]
        self.plan["object_continuity"]["objects"].append(entry.copy())
        with self.assertRaisesRegex(ValueError, "duplicate object"):
            scene_plan.validate(self.plan)
        self.plan["object_continuity"]["objects"].pop()
        self.plan["object_continuity"]["changes"] = [{"id": "hero", "frame": 12, "visible": False}]
        with self.assertRaisesRegex(ValueError, "approval"):
            scene_plan.validate(self.plan)

    def test_generated_protected_shot_cannot_be_published(self):
        from clapperboard import object_continuity

        protected = object_continuity.for_shot(self.plan, "shot_1")
        config = {"name": "blender-storyboard", "shots": [{"id": "shot_1", "object_continuity": protected}]}
        with self.assertRaisesRegex(ValueError, "deterministic"):
            object_continuity.require_generation(config, "shot_1")
        object_continuity.require_generation(config, "unprotected")

    def test_frame_evidence_is_bound_to_frame_number_and_pixels(self):
        from clapperboard import object_continuity

        contract = object_continuity.for_shot(self.plan, "shot_1")
        with TemporaryDirectory() as directory:
            frame = Path(directory) / "5.png"
            proof = frame.with_name(frame.name + ".objects.json")
            proof.write_text(json.dumps(object_continuity.frame_record(contract, 5, "abc")), encoding="utf-8")
            self.assertTrue(object_continuity.verify_frame(frame, contract, 5, "abc"))
            self.assertFalse(object_continuity.verify_frame(frame, contract, 5, "changed"))
            self.assertFalse(object_continuity.verify_frame(frame, contract, 6, "abc"))

    def test_authored_blender_asset_can_pin_its_collection(self):
        from clapperboard import object_continuity

        obj = self.plan["objects"][0]
        for key in ("ground_snap", "primitive", "material_id"):
            obj.pop(key)
        obj["asset"] = {"path": "wardrobe/costume.blend", "collection": "Costume",
                        "source": "production", "license": "user-provided", "sha256": "a" * 64}
        scene_plan.validate(self.plan)
        self.assertEqual(object_continuity.for_shot(self.plan, "shot_1")["hero"]["asset_sha256"],
                         object_continuity.checksum(obj["asset"]))
        obj["asset"].pop("sha256")
        with self.assertRaisesRegex(ValueError, "pinned asset version"):
            scene_plan.validate(self.plan)
