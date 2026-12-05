import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from clapperboard import geometry_visibility, headless, pilot_observed, shot_bounds, storyboard_renderer
from clapperboard.produce import ProduceError, sha256
from test_work_delivery import local_blender


class ShotBoundsTests(unittest.TestCase):
    def test_retimed_cube_blocks_camera_inside_subframe_peak(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("local Blender required")
        scene = Path(__file__).parent / "fixtures" / "retimed_cube.blend"
        source = {"scene": {"path": str(scene), "sha256": sha256(scene)},
                  "blender": storyboard_renderer.version(str(blender))}
        shot = {"id": "remap", "start_frame": 2, "end_frame": 8}
        with tempfile.TemporaryDirectory() as tmp:
            boxes = shot_bounds.measure(Path(tmp), source, shot, ["hero"], str(blender), cached_only=False)
        # At output 3.5 the cube reaches X=[19, 21] on action frame 1.75.
        # A larger action peak at 6.5 is outside this cut (output frame 13).
        plan = {"objects": [{"id": "hero", "asset": {}}]}
        camera = {"id": "remap", "start": 2, "end": 9, "keyframes": [{"location": [20.5, 0, 0]}]}
        with self.assertRaises(geometry_visibility.AssetBoundsOverlap):
            geometry_visibility.require_asset_clearance(plan, camera, boxes)
        self.assertEqual(boxes["hero"]["bbox_world"], [[-1, -1, -1], [21, 1, 1]])
        camera["keyframes"][0]["location"] = [22, 0, 0]
        geometry_visibility.require_asset_clearance(plan, camera, boxes)

    def test_uncertifiable_scene_mapping_and_knot_leave_no_sealed_bounds(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("local Blender required")
        fixture = Path(__file__).parent / "fixtures" / "retimed_cube.blend"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = folder / "vary_mapping.py"
            script.write_text("""
import bpy, sys
from pathlib import Path

out = Path(sys.argv[-1])
scene = bpy.context.scene
# At 17:23 the evaluated time misses the cube's action knot at 1.75.
scene.render.frame_map_old = 17
scene.render.frame_map_new = 23
bpy.ops.wm.save_as_mainfile(filepath=str(out / 'inexact.blend'))
# Isolate the unsupported scene action from subframe precision.
scene.render.frame_map_old, scene.render.frame_map_new = 100, 200
scene.keyframe_insert(data_path='gravity', index=2, frame=2)
bpy.ops.wm.save_as_mainfile(filepath=str(out / 'animated.blend'))
""", encoding="utf-8")
            command = [str(blender), "-b", "--factory-startup", "--disable-autoexec", str(fixture),
                       "--python-exit-code", "1", "--python", str(script), "--", str(folder)]
            result = subprocess.run(headless.command(command, blender=str(blender)), capture_output=True,
                                    timeout=45, env=headless.environment(), **headless.options())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            version = storyboard_renderer.version(str(blender))
            shot = {"id": "remap", "start_frame": 2, "end_frame": 8}
            for name, reason in [("inexact", "knot cannot be evaluated exactly"),
                                 ("animated", "Animated scene settings")]:
                with self.subTest(mapping=name):
                    scene = folder / (name + ".blend")
                    source = {"scene": {"path": str(scene), "sha256": sha256(scene)}, "blender": version}
                    args = folder, source, shot, ["hero"], str(blender)
                    with self.assertRaisesRegex(ProduceError, reason):
                        shot_bounds.measure(*args, cached_only=False)
                    with self.assertRaises(pilot_observed.MissingObservation):
                        shot_bounds.measure(*args, cached_only=True)

    def test_native_rig_fractional_extremum_nested_instances_cache_and_clearance(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("local Blender required")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            scene = folder / "rig.blend"
            script = folder / "build.py"
            script.write_text("""
import bpy, sys
from bpy_extras.anim_utils import action_get_channelbag_for_slot
bpy.ops.wm.read_factory_settings(use_empty=True)
s=bpy.context.scene
inner=bpy.data.collections.new('Geometry')
inner.instance_offset.x=1
bpy.ops.mesh.primitive_cube_add(size=2)
mesh=bpy.context.object
s.collection.objects.unlink(mesh)
inner.objects.link(mesh)
for t,x in [(2,0),(3.25,7),(5,0),(8,100)]:
    mesh.location.x=x
    mesh.keyframe_insert('location',frame=t)
anim=mesh.animation_data
bag=action_get_channelbag_for_slot(anim.action, anim.action_slot)
for curve in bag.fcurves:
    for k in curve.keyframe_points: k.interpolation='LINEAR'
for t,hidden in [(2,False),(3,True),(4,False)]:
    mesh.hide_render=hidden
    mesh.keyframe_insert('hide_render',frame=t)
lamp=bpy.data.objects.new('Practical',bpy.data.lights.new('Lamp','POINT'))
lamp.location.x=200
lamp.data.keyframe_insert('energy',frame=3)
inner.objects.link(lamp)
outer=bpy.data.collections.new('Assembly')
inst=bpy.data.objects.new('Assembly part',None)
inst.instance_type='COLLECTION'
inst.instance_collection=inner
inst.location.x=2
outer.objects.link(inst)
root=bpy.data.objects.new('Asset:hero',None)
root.instance_type='COLLECTION'
root.instance_collection=outer
root.location.x=10
s.collection.objects.link(root)
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
s.render.frame_map_old=100
s.render.frame_map_new=200
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1]+'.retimed.blend')
# A rotating mesh can exceed the endpoint boxes between shutter times.
mesh.rotation_euler.z=.8
mesh.keyframe_insert('rotation_euler',frame=4)
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1]+'.rotating.blend')
""", encoding="utf-8")
            result = subprocess.run(headless.command([str(blender), "-b", "--factory-startup", "--python-exit-code", "1",
                                      "--python", str(script), "--", str(scene)], blender=str(blender)),
                                    capture_output=True, timeout=45, env=headless.environment(), **headless.options())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            source = {"scene": {"path": str(scene), "sha256": sha256(scene)}, "blender": storyboard_renderer.version(str(blender))}
            shot = {"id": "cut", "start_frame": 2, "end_frame": 5}
            params = folder, source, shot, ["hero"], str(blender)
            with self.assertRaises(pilot_observed.MissingObservation):
                shot_bounds.measure(*params, cached_only=True)
            boxes = shot_bounds.measure(*params, cached_only=False)
            self.assertEqual(boxes["hero"]["bbox_world"], [[10, -1, -1], [19, 1, 1]])
            self.assertEqual(shot_bounds.measure(*params, cached_only=True), boxes)
            authored = {"id": "cut", "start": 2, "end": 6, "keyframes": [{"location": [18.5, 0, 0]}]}
            plan = {"objects": [{"id": "hero", "asset": {}, "motion": {"kind": "drift", "amplitude": 1}}]}
            with self.assertRaises(geometry_visibility.AssetBoundsOverlap):
                geometry_visibility.require_asset_clearance(plan, authored, boxes)
            authored["keyframes"][0]["location"] = [0, 0, 0]
            geometry_visibility.require_asset_clearance(plan, authored, boxes)
            with self.assertRaisesRegex(ValueError, "another shot"):
                geometry_visibility.require_asset_clearance(plan, {**authored, "end": 7}, boxes)
            # At half speed the action's 3.25 key occurs at output frame 6.5.
            # With an off-grid key its peak can be missed by every integer frame.
            retimed_scene = Path(str(scene) + ".retimed.blend")
            retimed = {**source, "scene": {"path": str(retimed_scene), "sha256": sha256(retimed_scene)}}
            retimed_cut = {**shot, "start_frame": 6, "end_frame": 8}
            mapped = shot_bounds.measure(folder, retimed, retimed_cut, ["hero"], str(blender), cached_only=False)
            self.assertEqual(mapped["hero"]["bbox_world"][1][0], 19)
            moving_scene = Path(str(scene) + ".rotating.blend")
            unsupported = {**source, "scene": {"path": str(moving_scene), "sha256": sha256(moving_scene)}}
            with self.assertRaisesRegex(ProduceError, "unsupported spatial curve"):
                shot_bounds.measure(folder, unsupported, shot, ["hero"], str(blender), cached_only=False)
            receipt = next(p for p in folder.glob("review/asset-bounds/*/receipt.json")
                           if json.loads(p.read_bytes())["request"]["source"] == source)
            raw = json.loads(receipt.read_bytes())
            raw["boxes"]["hero"][1][0] = 12
            receipt.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ProduceError, "receipt changed"):
                shot_bounds.measure(*params, cached_only=True)
