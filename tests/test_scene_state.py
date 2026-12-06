import unittest

from clapperboard import scene_plan
from test_scene_plan import sample_plan


class TestSceneState(unittest.TestCase):
    def test_shot_strategy_and_declared_object_scope(self):
        plan = sample_plan()
        shot = plan["shots"][0]
        shot["production_strategy"] = {
            "mode": "hybrid",
            "allow": [{"object": "hero", "region": [0.1, 0.2, 0.5, 0.5], "attributes": ["appearance"]}],
        }
        scene_plan.validate(plan)
        self.assertEqual(scene_plan.storyboard(plan)["shots"][0]["production_strategy"],
                         shot["production_strategy"])
        self.assertIn("production_strategy",
                      scene_plan.response_schema(dict.fromkeys(scene_plan.SHOT_FIXED), shot_only=True)["properties"])
        shot["production_strategy"]["allow"][0]["object"] = "unknown"
        with self.assertRaisesRegex(ValueError, "unknown object"):
            scene_plan.validate(plan)

    def test_hierarchy_and_rigid_body_pin_in_the_existing_plan(self):
        plan = sample_plan()
        parent = plan["objects"][0]
        child = dict(parent, id="child", parent="hero", physics={"collision": "BOX", "mass_kg": 1})
        plan["objects"].append(child)
        scene_plan.validate(plan)
        parent["parent"] = "child"
        with self.assertRaisesRegex(ValueError, "cycle"):
            scene_plan.validate(plan)

    def test_hybrid_changes_are_limited_to_rectangles_intersected_with_object_masks(self):
        from clapperboard import scene_state

        scope = {"mode": "hybrid", "allow": [
            {"object": "hero", "region": [0.0, 0.0, 0.5, 1.0], "attributes": ["appearance"]},
        ]}
        mask = scene_state.scope_mask(scope, 2, 2, {"hero": bytes((255, 255, 0, 255))})
        self.assertEqual(mask, bytes((255, 0, 0, 0)))
        result, proof = scene_state.composite(bytes(12), bytes([255] * 12), mask)
        self.assertEqual(result, bytes([255, 255, 255]) + bytes(9))
        self.assertEqual(proof, {"authorized_pixels": 1, "candidate_changes_outside_scope": 3,
                                 "output_changes_outside_scope": 0})

    def test_through_surface_masks_can_protect_but_never_grant_pixels(self):
        from clapperboard import scene_state

        scope = {"mode": "hybrid", "allow": [{"object": "pane", "attributes": ["appearance"]}]}
        front = {"pane": bytes((255, 255)), "content": bytes((0, 0))}
        through = {"content": bytes((255, 0))}
        self.assertEqual(scene_state.scope_mask(scope, 2, 1, front, ["content"], through), bytes((0, 255)))
        unauthorized = {"mode": "hybrid", "allow": [{"object": "content", "attributes": ["appearance"]}]}
        with self.assertRaisesRegex(ValueError, "no authorized visible pixels"):
            scene_state.scope_mask(unauthorized, 2, 1, front, ["content"], through)

    def test_explicit_object_scope_cannot_replace_a_persistent_prop(self):
        from clapperboard import scene_state

        scope = {"mode": "hybrid", "allow": [
            {"object": "can", "attributes": ["appearance"]},
            {"object": "shelf", "attributes": ["appearance"]},
        ]}
        masks = {"can": bytes((255, 0)), "shelf": bytes((0, 255))}
        self.assertEqual(scene_state.scope_mask(scope, 2, 1, masks, ["can"]), bytes((0, 255)))
        self.assertEqual(scene_state.scope_mask(scope, 2, 1, masks, ["can", "shelf"], allow_empty=True), b"\0\0")

    def test_protecting_an_assembly_also_protects_descendants_in_later_shots(self):
        from clapperboard import scene_state

        plan = {"objects": [{"id": "shelf"}, {"id": "can", "parent": "shelf"},
                            {"id": "lid", "parent": "can"}, {"id": "background"}],
                "object_continuity": {"objects": [{"id": "shelf", "shots": ["shot_1"]}]}}
        self.assertEqual(scene_state.persistent_ids(plan), ["can", "lid", "shelf"])

    def test_t0_counts_appearance_drift_without_changing_protected_pixels(self):
        from clapperboard import scene_state

        base = bytes([0, 0, 0, 5, 5, 5, 0, 0, 0])
        candidate = bytes([255] * 9)
        out, proof = scene_state.composite(base, candidate, bytes((0, 0, 255)),
                                           {"can": bytes((255, 255, 0))})
        self.assertEqual(out, base[:6] + candidate[6:])
        self.assertEqual(proof["protected_objects"]["can"], {"candidate_changed_pixels": 2,
                                                              "output_changed_pixels": 0})

    def test_storyboard_patch_never_rerenders_frames_outside_range(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from clapperboard import storyboard_renderer
        from clapperboard.produce import sha256

        with TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            root, base = folder / "new", folder / "base"
            image = base / "cache-key/10.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"verified frame")
            checksum = sha256(image)
            image.with_name("10.png.sha256").write_text(checksum, encoding="ascii")
            shot = {"id": "shot_1", "cache_key": "cache-key"}
            copy, actual = storyboard_renderer.shot_frame(None, None, root, base, shot, 10, allow_render=False)
            self.assertEqual(actual, checksum)
            self.assertEqual(copy.read_bytes(), image.read_bytes())
            with self.assertRaisesRegex(ValueError, "outside the requested range"):
                storyboard_renderer.shot_frame(None, None, root, base, shot, 11, allow_render=False)
