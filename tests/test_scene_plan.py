import copy
import subprocess
import tempfile
import unittest
from pathlib import Path

from clapperboard import director_providers, scene_builder, scene_plan
from test_work_delivery import local_blender


def sample_plan():
    return {
        "schema": scene_plan.SCHEMA, "revision": 1, "title": "Two shots", "fps": 24,
        "resolution": [320, 180], "total_frames": 24, "engine": "CYCLES",
        "world": {"bg_rgb": [0.4, 0.5, 0.7], "bg_strength": 0.3},
        "materials": [{"id": "blue", "base_rgb": [0.2, 0.4, 0.7], "roughness": 0.4,
                       "metallic": 0, "emission_rgb": [0, 0, 0], "emission_strength": 0}],
        "objects": [{"id": "hero", "primitive": "cube", "location": [0, 0, 0],
                     "rotation_deg": [0, 0, 10], "scale": [1, 1, 1], "material_id": "blue",
                     "ground_snap": True}],
        "lights": [{"id": "key", "kind": "AREA", "location": [2, -3, 5], "target": [0, 0, 1],
                    "color_rgb": [1, 1, 1], "energy": 300, "size": 3}],
        "shots": [
            {"id": f"shot_{i}", "description": f"Angle {i}", "start": start, "end": start + 12,
             "camera_name": f"Camera {i}", "lens_mm": 40, "locked": i == 1,
             "keyframes": [{"frame": start, "location": [3, -6, 3], "target": [0, 0, 1]}]}
            for i, start in enumerate((0, 12), 1)
        ],
    }


class TestScenePlan(unittest.TestCase):
    def test_authored_coverage_for_uncalibrated_size(self):
        from clapperboard import plan_fit

        plan = sample_plan()
        shot = plan["shots"][1]
        shot.update(shot_size="MCU", subject_id="hero", subject_height_range=[0.32, 0.38])
        fitted, changes = plan_fit.fit(plan)
        self.assertTrue(changes)
        measured, = scene_plan.optical_report(fitted)["measurements"]
        self.assertEqual(measured["expected"], [0.32, 0.38])
        self.assertTrue(0.32 <= measured["height_ratio"] <= 0.38)
        shot["shot_size"] = "WS"
        with self.assertRaisesRegex(ValueError, "calibrated"):
            scene_plan.validate(plan)

    def test_motion_graphic_is_available_only_with_pinned_artwork(self):
        fixed = dict.fromkeys(scene_plan.DRAFT_FIXED)
        self.assertNotIn("motion_graphic", scene_plan.response_schema(fixed)["properties"])
        shape = scene_plan.response_schema(fixed, motion_artwork=True)["properties"]["motion_graphic"]
        cue = {"start": 1, "end": 22, "fade_frames": 4}
        director_providers.check_shape(cue, shape)
        self.assertEqual(scene_plan.motion_graphic(cue, 24), cue)
        with self.assertRaisesRegex(ValueError, "fully visible"):
            scene_plan.motion_graphic(cue | {"fade_frames": 11}, 24)

    def test_fit_review_contract_requires_specific_revision(self):
        from clapperboard import plan_fit

        schema = plan_fit.review_schema(("fit",), ("shot_8",))
        for decision in ({"decision": "ADOPT", "reason": "The framing reads clearly."},
                         {"decision": "REVISE", "reason": "The fox is clipped.", "shot": "shot_8",
                          "region": "right edge", "change": "Move the fox left.",
                          "failures": [{"code": "spatial", "action": "fix_layout", "element": "fox",
                                        "shot": "shot_8", "frame": 0, "input": "scene layout block"}]}):
            director_providers.check_shape({"fit": decision}, schema)
            scene_plan._validate_shape({"fit": decision}, schema, "review")
        with self.assertRaises(ValueError):
            director_providers.check_shape({"fit": {"decision": "REVISE", "reason": "The fox is clipped."}}, schema)

    def test_saved_spot_and_wide_shot_fit_keeps_director_intent(self):
        from clapperboard import plan_fit

        plan = sample_plan()
        shot = plan["shots"][0]
        for row in plan["shots"]:
            row.update(shot_size="ECU", framing={"rule": "center", "screen_offset": [0.0, 0.0], "roll_deg": 0},
                       dof={"enabled": False, "fstop": 4, "focus_target": "hero"},
                       movement={"type": "static", "motivation": "Keep the viewpoint", "easing": "linear"})
        shot.update(shot_size="WS", subject_id="hero", locked=False,
                    framing={"rule": "right thirds", "screen_offset": [0.17, 0.0], "roll_deg": 0})
        shot["keyframes"][0].update(location=[0, -3, 0], target=[0, 0, 0])
        light = plan["lights"][0]
        light.update(kind="SPOT", spread_deg=68)
        source = scene_plan.canonical(plan)
        result, changes = plan_fit.fit(plan)
        self.assertEqual(scene_plan.canonical(plan), source)
        self.assertEqual(len(changes), 2)
        self.assertEqual(result["lights"][0]["spot_size_deg"], 68)
        self.assertEqual(result["shots"][0]["framing"], shot["framing"])
        self.assertEqual(result["shots"][0]["lens_mm"], shot["lens_mm"])
        fixed = {key: plan[key] for key in scene_plan.DRAFT_FIXED}
        provider_schema = scene_plan.response_schema(fixed)
        locked = {"fps": 24, "frames": 24, "width": 320, "height": 180}
        with self.assertRaises(ValueError):
            director_providers.check_shape(plan, provider_schema)
        director_providers.check_shape(result, provider_schema)
        self.assertEqual(scene_plan.validate_director_draft(result, locked, fixed), result)

    def test_provider_spread_is_limited_to_area_lights(self):
        plan = sample_plan()
        fixed = {key: plan[key] for key in scene_plan.DRAFT_FIXED}
        rule = scene_plan.response_schema(fixed)["properties"]["lights"]["items"]
        light = plan["lights"][0]
        light["spread_deg"] = 45
        director_providers.check_shape(light, rule)
        scene_plan.validate(plan)
        light["kind"] = "SPOT"
        with self.assertRaises(ValueError):
            director_providers.check_shape(light, rule)
        with self.assertRaises(ValueError):
            scene_plan.validate(plan)
        del light["spread_deg"]
        director_providers.check_shape(light, rule)
        scene_plan.validate(plan)
        light["spot_size_deg"] = 68
        director_providers.check_shape(light, rule)
        scene_plan.validate(plan)
        light["spot_blend"] = 0.68
        director_providers.check_shape(light, rule)
        scene_plan.validate(plan)
        with self.assertRaises(ValueError):
            scene_plan.validate(plan | {"lights": [light | {"spot_blend": 1.01}]})
        with self.assertRaises(ValueError):
            director_providers.check_shape({key: value for key, value in (light | {"kind": "AREA"}).items()
                                            if key != "spot_size_deg"}, rule)

    def test_native_spot_edge_and_cone_are_independent(self):
        plan = sample_plan()
        light = plan["lights"][0]
        light.update(kind="SPOT", spot_size_deg=110, spot_blend=0.68)
        self.inspect_blend(plan, f"import bpy, math; lamp=bpy.data.lights[{('Light:'+light['id'])!r}]; "
                                "assert abs(math.degrees(lamp.spot_size)-110)<0.01; "
                                "assert abs(lamp.spot_blend-.68)<.001")

    def inspect_blend(self, plan, script):
        blender = local_blender()
        if not Path(blender).is_file():
            self.skipTest("Local Blender required")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scene_builder.build(plan, {"fps": 24, "frames": 24, "width": 320, "height": 180}, root, str(blender))
            result = subprocess.run([str(blender), "-b", str(root / "scene.blend"), "--python-exit-code", "1",
                                     "--python-expr", script], capture_output=True, encoding="utf-8",
                                    errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_native_lighting_and_color(self):
        plan = sample_plan()
        original = scene_plan.shared_checksum(plan)
        plan["world"]["fog"] = {"density": 0.015, "anisotropy": 0.25}
        plan["lights"][0]["spread_deg"] = 45
        plan["lighting_design"] = {"setup": "low_key", "key_fill_ratio": "4:1", "motivated_by": "Moon"}
        plan["color_script"] = {"look": "AgX - Punchy", "exposure_ev": -0.5,
                                "white_balance_k": 4400, "palette_hex": ["#807090"]}
        self.assertNotEqual(scene_plan.shared_checksum(plan), original)
        self.inspect_blend(plan, "\n".join((
            "import bpy, math",
            "v=bpy.context.scene.view_settings",
            "assert v.view_transform=='AgX' and v.look=='AgX - Punchy' and v.exposure==-0.5",
            "assert v.use_white_balance and v.white_balance_temperature==4400",
            "assert math.isclose(bpy.data.lights['Light:key'].spread,math.pi/4,abs_tol=1e-6)",
            "n=bpy.data.materials['Plan Atmosphere'].node_tree.nodes.get('Volume Scatter')",
            "assert math.isclose(n.inputs['Density'].default_value,0.015,abs_tol=1e-6)",
        )))

    def test_water_surface_and_deterministic_bob(self):
        plan = sample_plan()
        material = plan["materials"][0]
        material["surface"] = {"ior": 1.333, "transmission": 0.9, "subsurface": 0.1,
                               "bump": "water_ripples", "bump_scale": 6, "bump_strength": 0.08}
        plan["objects"][0]["motion"] = {"kind": "bob_float", "amplitude": 0.5, "period_frames": 16}
        material["metallic"] = 0.1
        with self.assertRaisesRegex(ValueError, "metallic 0"):
            scene_plan.validate(plan)
        material["metallic"] = 0
        self.inspect_blend(plan, "\n".join((
            "import bpy, math",
            "m=bpy.data.materials['blue']; p=m.node_tree.nodes.get('Principled BSDF')",
            "assert math.isclose(p.inputs['IOR'].default_value,1.333,abs_tol=1e-6)",
            "assert math.isclose(p.inputs['Transmission Weight'].default_value,0.9,abs_tol=1e-6)",
            "assert p.inputs['Normal'].links[0].from_node.type=='BUMP'",
            "assert m.node_tree.nodes.get('Wave Texture').inputs['Scale'].default_value==6",
            "s=bpy.context.scene; o=bpy.data.objects['Mesh:hero']",
            "s.frame_set(0); base=o.location.z",
            "s.frame_set(4); assert math.isclose(o.location.z,base+0.5,abs_tol=1e-6)",
            "s.frame_set(12); assert math.isclose(o.location.z,base-0.5,abs_tol=1e-6)",
        )))

    def test_camera_controls_and_legacy_plan(self):
        plan = sample_plan()
        legacy = copy.deepcopy(plan)
        legacy["schema"] = scene_plan.LEGACY_SCHEMA
        self.assertEqual(scene_plan.validate(legacy), legacy)
        shot = plan["shots"][0]
        shot.update(shot_size="CU", sensor_width_mm=32, shutter_angle_deg=144,
                    framing={"rule": "thirds", "screen_offset": [0.12, -0.08], "roll_deg": 8},
                    movement={"type": "dolly_in", "motivation": "Reveal the cube", "easing": "ease_in_out"},
                    dof={"enabled": True, "fstop": 2.4, "focus_target": [1, -2, 2], "rack_to": "hero"})
        shot["keyframes"].append({"frame": 11, "location": [2, -5, 3], "target": [0, 0, 1]})
        self.assertEqual(scene_plan.shared_checksum(plan), scene_plan.shared_checksum(legacy))
        self.assertNotEqual(scene_plan.checksum(shot), scene_plan.checksum(legacy["shots"][0]))
        shot["dof"]["rack_to"] = "absent"
        with self.assertRaisesRegex(ValueError, "unknown object"):
            scene_plan.validate(plan)
        shot["dof"]["rack_to"] = "hero"
        plan["shots"][1]["movement"] = {"type": "handheld_subtle", "motivation": "Unsettle", "easing": "linear"}
        blender = local_blender()
        if not Path(blender).is_file():
            self.skipTest("Local Blender required")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scene_builder.build(plan, {"fps": 24, "frames": 24, "width": 320, "height": 180}, root, str(blender))
            script = (
                "import bpy, math; "
                "s=bpy.context.scene; c=s.timeline_markers['shot_1'].camera; "
                "assert math.isclose(c.data.shift_x,0.12,abs_tol=1e-6); "
                "assert math.isclose(c.rotation_euler.z,math.radians(8),abs_tol=1e-6); "
                "assert c.data.sensor_width==32 and c['clapperboard_shutter_angle']==144; "
                "assert c.data.dof.use_dof and math.isclose(c.data.dof.aperture_fstop,2.4,abs_tol=1e-6); "
                "s.frame_set(0); near=c.data.dof.focus_distance; "
                "s.frame_set(11); assert c.data.dof.focus_distance>near; "
                "from bpy_extras.anim_utils import action_get_channelbag_for_slot; "
                "a=c.parent.animation_data; f=action_get_channelbag_for_slot(a.action,a.action_slot).fcurves[0]; "
                "assert f.keyframe_points[0].interpolation=='SINE' and f.keyframe_points[0].easing=='EASE_IN_OUT'; "
                "handheld=s.timeline_markers['shot_2'].camera; "
                "s.frame_set(12); first=tuple(handheld.rotation_euler); "
                "s.frame_set(19); assert tuple(handheld.rotation_euler)!=first; "
                "s.frame_set(12); assert tuple(handheld.rotation_euler)==first and max(map(abs,first))<0.005"
            )
            result = subprocess.run([str(blender), "-b", str(root / "scene.blend"), "--python-exit-code", "1",
                                     "--python-expr", script], capture_output=True, encoding="utf-8",
                                    errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_response_schema_preserves_optional_fields_and_validator_limits(self):
        plan = sample_plan()
        schema = scene_plan.response_schema(plan)
        world = schema["properties"]["world"]
        self.assertIn("sun_elevation_deg", world["properties"])
        self.assertNotIn("sun_elevation_deg", world["required"])
        keyframes = schema["properties"]["shots"]["items"]["properties"]["keyframes"]
        plan["shots"][0]["keyframes"] *= keyframes["maxItems"] + 1
        with self.assertRaisesRegex(ValueError, "keyframes: expected an array"):
            scene_plan.validate(plan)

    def test_ranges_and_render_fingerprints(self):
        plan = scene_plan.validate(sample_plan(), {"fps": 24, "frames": 24, "width": 320, "height": 180})
        shots = scene_plan.storyboard(plan)["shots"]
        self.assertEqual([(s["start_frame"], s["end_frame"]) for s in shots], [(0, 11), (12, 23)])
        changed = copy.deepcopy(plan)
        changed["shots"][1]["lens_mm"] = 60
        self.assertEqual(scene_plan.shared_checksum(plan), scene_plan.shared_checksum(changed))
        self.assertNotEqual(scene_plan.checksum(plan["shots"][1]), scene_plan.checksum(changed["shots"][1]))
        changed["shots"][0]["end"] = changed["shots"][1]["start"] = 10
        self.assertNotEqual(scene_plan.shared_checksum(plan), scene_plan.shared_checksum(changed))

    def test_rejects_unknown_fields_and_invalid_values(self):
        edits = [
            ("unknown", lambda p: p["world"].update(script="import bpy")),
            ("nan", lambda p: p["world"].update(bg_strength=float("nan"))),
            ("bool", lambda p: p.update(fps=True)),
            ("limit", lambda p: p.update(objects=p["objects"] * 65)),
            ("primitive", lambda p: p["objects"][0].update(primitive="file")),
            ("foreign key", lambda p: p["objects"][0].update(material_id="missing")),
            ("gap", lambda p: p["shots"][1].update(start=13)),
            ("duplicate camera", lambda p: p["shots"][1].update(camera_name="Camera 1")),
            ("keyframe out of shot", lambda p: p["shots"][0]["keyframes"][0].update(frame=12)),
            ("camera target", lambda p: p["shots"][0]["keyframes"][0].update(target=[3, -6, 3])),
        ]
        for name, edit in edits:
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan = sample_plan()
                edit(plan)
                scene_plan.validate(plan)
        with self.assertRaisesRegex(ValueError, "locked"):
            scene_plan.validate(sample_plan(), {"fps": 25, "frames": 25, "width": 320, "height": 180})
