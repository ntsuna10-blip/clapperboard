import copy
import math
import unittest

from test_scene_plan import sample_plan

from clapperboard import geometry_visibility, plan_fit, scene_plan


def scene():
    plan = sample_plan()
    shell = plan["objects"][0]
    shell.update(ground_snap=False, rotation_deg=[0, 0, 0], camera_space="exterior")
    for shot in plan["shots"]:
        shot.update(locked=False)
    return plan


class GeometryVisibilityTests(unittest.TestCase):
    def test_optional_frame_margin_checks_all_four_observed_mask_edges(self):
        from clapperboard import pilot_visibility

        target = {"id": "hero", "min_area": 0.1, "min_contrast": 0.2}
        metrics = {"area_fraction": 0.2, "contrast": 0.3}

        def passes(box, **contract):
            bounds = {"xyxy": [round(100 * v) for v in box], "size": [100, 100]} if box else None
            return pilot_visibility.passed({"hero": metrics | {"pixel_bounds": bounds}}, [target | contract])

        for i, edge in enumerate([0, 0, 1, 1]):
            box = [0.1, 0.1, 0.9, 0.9]
            box[i] = edge
            self.assertTrue(passes(box))
            self.assertFalse(passes(box, min_frame_margin=0))
        self.assertTrue(passes([0.1, 0.1, 0.9, 0.9], min_frame_margin=0.1))
        for box in (None, [], [0.09, 0.1, 0.9, 0.9], [0.5, 0.2, 0.5, 0.3]):
            self.assertFalse(passes(box, min_frame_margin=0.1))

    def test_fit_clipped_subject_even_when_area_and_contrast_pass(self):
        p = scene()
        shot = p["shots"][0]
        shot["keyframes"][0].update(location=[0, -2, 0], target=[0, 0, 0])
        target = {"id": "hero", "min_area": 0.01, "min_contrast": 0.1, "min_frame_margin": 0.04}
        shot["visible_subjects"] = [target]
        observed = {"center_world": [0, 0, 0], "bbox_world": [[-1, -1, -1], [1, 1, 1]],
                    "box_xyxy": [0.05, 0.15, 0.8, 1], "area_fraction": 0.3, "contrast": 0.2}
        observed["pixel_bounds"] = {"xyxy": [5, 15, 80, 100], "size": [100, 100]}
        scene_plan.validate(p)
        edits = plan_fit.fit_observed(p, {shot["id"]: {"hero": observed}})
        self.assertTrue(any("after" in change for change in edits), edits)
        self.assertEqual(edits[0]["frame_margin_violations"]["hero"]["box_xyxy"], observed["box_xyxy"])
        pos, aim, lens = plan_fit._pilot_camera(shot)
        project, *_ = plan_fit._projector(shot, p["resolution"][0] / p["resolution"][1],
                                          pos, plan_fit._difference(aim, pos), lens)
        for corner in plan_fit._world_corners(observed):
            self.assertTrue(all(0.04 <= axis <= 0.96 for axis in project(corner)))
        observed["box_xyxy"] = [0.1, 0.2, 0.6, 0.9]
        observed["pixel_bounds"]["xyxy"] = [10, 20, 60, 90]
        self.assertEqual(plan_fit.fit_observed(p, {shot["id"]: {"hero": observed}}), [])

    def test_exact_seven_percent_inset_from_measured_pixels(self):
        import numpy as np
        from clapperboard import pilot_observed, pilot_visibility

        mask = np.zeros((100, 200), dtype=bool)
        mask[7:93, 14:186] = True
        target = {"id": "subject", "min_area": 0.1, "min_contrast": 0.1, "min_frame_margin": 0.07}

        def check():
            metrics = pilot_observed._metrics(mask, mask.astype(float))
            # The rounded display coordinates must never decide the gate.
            metrics["box_xyxy"] = [0.07, 0.07, 0.93, 0.93]
            return pilot_visibility.passed({"subject": metrics}, [target])

        self.assertTrue(check())
        for pixel in [(6, 100), (93, 100), (50, 13), (50, 186)]:
            mask[pixel] = True
            self.assertFalse(check(), pixel)
            mask[pixel] = False

    def test_integer_clearance_uses_ceiling_per_axis_and_strict_zero(self):
        from clapperboard import pilot_visibility

        def measured(width, height, inset_x, inset_y, margin):
            metrics = {"area_fraction": 0.5, "contrast": 0.3,
                       "pixel_bounds": {"size": [width, height],
                                        "xyxy": [inset_x, inset_y, width - inset_x, height - inset_y]}}
            target = {"id": "subject", "min_area": 0.1, "min_contrast": 0.1, "min_frame_margin": margin}
            return pilot_visibility.passed({"subject": metrics}, [target])

        self.assertTrue(measured(1000, 600, 70, 42, 0.07))
        self.assertFalse(measured(1000, 600, 70, 42, math.nextafter(0.07, 1)))
        self.assertTrue(measured(601, 1003, 43, 71, 0.07))
        self.assertFalse(measured(601, 1003, 42, 71, 0.07))
        self.assertFalse(measured(601, 1003, 43, 70, 0.07))
        self.assertFalse(measured(101, 53, 1, 0, 0))
        self.assertTrue(measured(101, 53, 1, 1, 0))

    def test_low_contrast_alone_can_fit_aperture_without_changing_camera_or_focus_target(self):
        p = scene()
        p["resolution"] = [1920, 1080]
        shot = p["shots"][0]
        shot["lens_mm"] = 135
        shot["keyframes"][0].update(location=[0, 0, 0], target=[0, 1, 0])
        shot["dof"] = {"enabled": True, "focus_target": [0, 1, 0], "fstop": 1.4}
        shot["visible_subjects"] = [{"id": "hero", "min_area": 0.03, "min_contrast": 0.2}]
        before = copy.deepcopy(shot["keyframes"])
        measurement = {
            "area_fraction": 0.04,
            "contrast": 0.02,
            "center_world": [0, 10, 0],
            "bbox_world": [[-0.5, 9, -0.5], [0.5, 11, 0.5]],
        }
        records = plan_fit.fit_observed(p, {shot["id"]: {"hero": measurement}})
        self.assertEqual(len(records), 1)
        self.assertGreater(records[0]["after"]["fstop"], 1.4)
        self.assertEqual(shot["keyframes"], before)
        self.assertEqual(shot["dof"]["focus_target"], [0, 1, 0])

    def test_timed_opaque_object_checked_only_on_its_active_interval(self):
        from importlib.util import find_spec

        if find_spec("clapperboard.object_continuity") is None:
            self.skipTest("Object continuity is available from the integration base c3a6290")
        p = scene()
        obj = p["objects"][0]
        obj.update(location=[8, 0, 0], scale=[0.45] * 3)
        shot = p["shots"][0]
        p["shots"] = [shot]
        shot["keyframes"] = [
            {"frame": 0, "location": [-1, 0, 0], "target": [-1, 3, 0]},
            {"frame": 10, "location": [1, 0, 0], "target": [1, 3, 0]},
        ]
        shot["movement"] = {"type": "truck", "easing": "linear", "motivation": "cross the aisle"}
        p["object_continuity"] = {
            "objects": [{"id": "hero", "shots": [shot["id"]]}],
            "changes": [{"id": "hero", "frame": 5, "location": [0, 0, 0]}],
        }
        with self.assertRaisesRegex(ValueError, "camera path in hero"):
            geometry_visibility.require_geometry(p)
        p["object_continuity"]["changes"][0]["frame"] = 10
        geometry_visibility.require_geometry(p)

    def test_rotated_open_recess_preserves_free_camera_travel_and_inner_wall_anchors(self):
        p = scene()
        cube = p["objects"][0]
        cube.update(
            recess={"x": [-0.4, 0.4], "z": [-0.5, 0.4], "back_y": 0.25}, rotation_deg=[0, 0, 90], scale=[2, 3, 1]
        )
        second = cube | {
            "id": "badge",
            "location": [-0.75, 0, 0],
            "surface_of": "hero",
            "camera_space": "visible_interior",
        }
        p["objects"].append(second)
        shot = p["shots"][0]
        shot["keyframes"] = [
            {"frame": frame, "location": [x, 0.05, 0], "target": [-1, 0, 0]} for frame, x in ((0, 4), (4, 2), (11, 0))
        ]
        candidate = p | {"shots": [shot]}
        self.assertEqual(geometry_visibility.fit_geometry(candidate), [])
        shot["keyframes"][-1]["location"] = [-1.5, 0, 0]
        with self.assertRaisesRegex(ValueError, "camera path in hero"):
            geometry_visibility.require_geometry(candidate)

    def test_imported_shell_uses_observed_bounds_and_distinguishes_inconclusive_overlap(self):
        p = scene()
        p["objects"] = [{"id": "shell", "asset": {"path": "test.glb"}, "scale": [0.05] * 3, "location": [0, 0, 0]}]
        s = p["shots"][0]
        s["keyframes"] = [{"frame": 0, "location": [-4, 0, 0]}, {"frame": 11, "location": [4, 0, 0]}]
        with self.assertRaisesRegex(ValueError, "sealed evaluated"):
            geometry_visibility.require_asset_clearance(p, s, {})
        with self.assertRaisesRegex(ValueError, "verify mesh clearance"):
            geometry_visibility.require_asset_clearance(p, s, {"shell": [[-1, -1, -1], [1, 1, 1]]})
        geometry_visibility.require_asset_clearance(p, s, {"shell": [[5, -1, -1], [6, 1, 1]]})
        p["objects"][0]["camera_space"] = "visible_interior"
        geometry_visibility.require_asset_clearance(p, s, {})

    def test_two_depths_recover_directed_screen_positions_from_measured_instance_bounds(self):
        p = scene()
        p["objects"] = [
            {"id": name, "asset": {}, "location": pos, "scale": [1, 1, 1], "rotation_deg": [0, 0, 0]}
            for name, pos in (("near", [0, 0, 0]), ("far", [0, 0, -50]))
        ]
        shot = p["shots"][0]
        shot["framing"] = {"rule": "thirds", "screen_offset": [0, 0], "roll_deg": 0}
        shot["keyframes"][0].update(location=[1.5, 1, 7], target=[0, 0, 0])
        shot["visible_subjects"] = [
            {"id": "near", "min_area": 0.01, "min_contrast": 0.1, "target_area": 0.04, "screen_center": [0.2, 0.75]},
            {"id": "far", "min_area": 0.2, "min_contrast": 0.1, "target_area": 0.5, "screen_center": [0.65, 0.4]},
        ]
        measured = {
            "near": {
                "area_fraction": 0.01,
                "centroid_xy": [0.5, 0.4],
                "contrast": 0.2,
                "center_world": [0, 0, 0],
                "bbox_world": [[-1, -1, -0.4], [1, 1, 0.4]],
            },
            "far": {
                "area_fraction": 0.0,
                "contrast": 0.0,
                "center_world": [0, 0, -50],
                "bbox_world": [[-13, -13, -63], [13, 13, -37]],
            },
        }
        records = plan_fit.fit_observed(p, {shot["id"]: measured})
        self.assertTrue(all("after" in record for record in records))
        eye, target, lens = plan_fit._pilot_camera(shot)
        project, *_ = plan_fit._projector(shot, 16 / 9, eye, plan_fit._difference(target, eye), lens)
        for subject in shot["visible_subjects"]:
            self.assertLess(
                math.dist(project(measured[subject["id"]]["center_world"]), subject["screen_center"]), 1e-7
            )

    def test_rack_focus_requires_positive_depth_for_named_origin_and_final_world_coordinate(self):
        p = scene()
        shot = p["shots"][0]
        shot["dof"] = {"enabled": True, "focus_target": "hero", "rack_to": [0, 3, 0], "fstop": 2}
        shot["keyframes"] = [
            {"frame": 0, "location": [0, -1, 0], "target": [0, 0, 0]},
            {"frame": 11, "location": [0, 2, 0], "target": [0, 4, 0]},
        ]
        self.assertTrue(plan_fit._focus_in_front(p, shot))
        shot["dof"]["rack_to"] = [0, 1, 0]
        self.assertFalse(plan_fit._focus_in_front(p, shot))
        shot["dof"]["rack_to"] = [0, 3, 0]
        p["objects"][0]["location"] = [0, -2, 0]
        self.assertFalse(plan_fit._focus_in_front(p, shot))

    def test_projector_matches_blender_horizontal_sensor_shift_roll_and_top_left_pixels(self):
        shot = {"sensor_width_mm": 36, "framing": {"screen_offset": [0.1, -0.1], "roll_deg": 0}}
        project, *_ = plan_fit._projector(shot, 2, [0, 0, 0], [0, 1, 0], 36)
        self.assertEqual(project([0, 10, 0]), (0.4, 0.6))
        self.assertEqual(project([1, 10, 0]), (0.5, 0.6))
        self.assertAlmostEqual(project([0, 10, 1])[1], 0.4)
        shot["framing"]["roll_deg"] = 45
        project, *_ = plan_fit._projector(shot, 2, [0, 0, 0], [0, 1, 0], 36)
        u, v = project([0, 10, 1])
        self.assertAlmostEqual(u, 0.4 + math.sqrt(0.5) / 10)
        self.assertAlmostEqual(v, 0.6 - math.sqrt(0.5) / 5)

    def test_nested_shells_and_authored_camera_ray(self):
        p = scene()
        shell = p["objects"][0]
        p["objects"].append(shell | {"id": "outer", "scale": [4, 4, 4]})
        key = p["shots"][0]["keyframes"][0]
        key.update(location=[0, -0.5, 0], target=[0, 0, 0])
        with self.assertRaisesRegex(ValueError, "shot_1"):
            geometry_visibility.require_geometry(p)
        result, edits = plan_fit.fit(p)
        new = result["shots"][0]["keyframes"][0]
        self.assertLess(new["location"][1], -4)
        self.assertAlmostEqual(new["location"][1], -4, places=3)
        self.assertEqual(new["target"], key["target"])
        self.assertEqual(key["location"], [0, -0.5, 0])
        self.assertIn("reason", edits[0])
        self.assertEqual(plan_fit.fit(result)[1], [])
        p["shots"][0]["locked"] = True
        with self.assertRaisesRegex(ValueError, "locked"):
            plan_fit.fit(p)

    def test_rotated_surface_attachment_and_visible_interior(self):
        p = scene()
        shell = p["objects"][0]
        shell.update(camera_space="visible_interior", scale=[3, 1, 1], rotation_deg=[0, 0, 90])
        detail = shell | {"id": "chip", "surface_of": "hero", "location": [0, 0.3, 0], "scale": [0.2] * 3}
        p["objects"].append(detail)
        p["shots"][0]["keyframes"][0].update(location=[0, -0.5, 0], target=[0, 0, 0])
        result, edits = plan_fit.fit(p)
        self.assertAlmostEqual(result["objects"][-1]["location"][1], 3, places=3)
        self.assertEqual(result["shots"], p["shots"])
        self.assertEqual(edits[0]["object"], "chip")
        self.assertEqual(plan_fit.fit(result)[1], [])

    def test_travel_between_clear_keys_still_intersects_shell(self):
        p = scene()
        shot = p["shots"][0]
        shot["keyframes"] = [
            {"frame": 0, "location": [-2, 0, 0], "target": [-2, 1, 0]},
            {"frame": 10, "location": [2, 0, 0], "target": [2, 1, 0]},
        ]
        with self.assertRaisesRegex(ValueError, "shot_1"):
            geometry_visibility.require_geometry(p)
        result, _ = plan_fit.fit(p)
        for k in result["shots"][0]["keyframes"]:
            self.assertLess(k["location"][1], -1)
        geometry_visibility.require_geometry(result)

    def test_visible_contract_rejects_invalid_threshold_member_and_duplicates(self):
        p = scene()
        s = p["shots"][0]
        row = {"id": "hero", "min_area": 1e-6, "min_contrast": 0.02}
        s["visible_subjects"] = [row]
        scene_plan.validate(p)
        for invalid in (
            [row, row],
            [row | {"members": ["absent"]}],
            [row | {"members": ["hero", "hero"]}],
            [row | {"min_area": 0}],
            [row | {"min_contrast": math.nan}],
            [row | {"min_frame_margin": -0.1}],
            [row | {"min_frame_margin": 0.5}],
        ):
            s["visible_subjects"] = invalid
            with self.subTest(subjects=invalid), self.assertRaises(ValueError):
                scene_plan.validate(p)

    def test_blender_collection_bounds_direct_a_missing_subject_and_keep_other_shot(self):
        p = scene()
        # The origin of a collection instance may be far outside its actual mesh.
        p["objects"] = [
            {
                "id": "hero",
                "asset": {"path": "hero.blend", "collection": "hero", "source": "local", "license": "local"},
                "location": [0, 0, 0],
                "scale": [1, 1, 1],
                "rotation_deg": [0, 0, 0],
            }
        ]
        shot = p["shots"][0]
        shot["keyframes"][0].update(location=[0, -8, 0], target=[0, 0, 0])
        shot["visible_subjects"] = [{"id": "hero", "min_area": 0.02, "min_contrast": 0.05}]
        other = copy.deepcopy(p["shots"][1])
        rows = {
            "shot_1": {
                "hero": {
                    "area_fraction": 0.0,
                    "contrast": 0.0,
                    "bbox_world": [[7, -0.5, -0.5], [9, 0.5, 0.5]],
                    "center_world": [8, 0, 0],
                }
            }
        }
        edits = plan_fit.fit_observed(p, rows)
        self.assertIn("before", edits[0])
        self.assertGreater(shot["keyframes"][0]["target"][0], 1)
        self.assertEqual(p["shots"][1], other)
        scene_plan.validate(p)

    def test_per_shot_contrast_failure_requires_director_and_locks_are_preserved(self):
        p = scene()
        p["shots"][0]["visible_subjects"] = [{"id": "hero", "min_area": 0.05, "min_contrast": 0.2}]
        previous = copy.deepcopy(p)
        measured = {"shot_1": {"hero": {"area_fraction": 0.06, "contrast": 0.01}}}
        (change,) = plan_fit.fit_observed(p, measured)
        self.assertEqual(change["needs"], "director_lighting_or_material")
        self.assertEqual(p, previous)
        p["shots"][0]["locked"] = True
        measured["shot_1"]["hero"].update(area_fraction=0.001, contrast=0.25)
        (change,) = plan_fit.fit_observed(p, measured)
        self.assertEqual(change["needs"], "director_framing")
        self.assertEqual(p["shots"][0]["keyframes"], previous["shots"][0]["keyframes"])

    def test_unannotated_opaque_primitive_and_swept_motion(self):
        p = scene()
        obj = p["objects"][0]
        obj.pop("camera_space")
        obj["motion"] = {"kind": "drift", "amplitude": 4, "period_frames": 20}
        p["shots"][0]["keyframes"][0].update(location=[3, 0, 0], target=[3, 1, 0])
        with self.assertRaisesRegex(ValueError, "shot_1"):
            geometry_visibility.require_geometry(p)
        result, _ = plan_fit.fit(p)
        geometry_visibility.require_geometry(result)
