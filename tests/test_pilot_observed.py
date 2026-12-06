import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from clapperboard import headless, pilot_observed, storyboard_renderer
from clapperboard.produce import ProduceError, sha256, write_json


class PilotObservedTests(unittest.TestCase):
    def test_single_bounded_morph_uses_both_shapes_for_camera_clearance(self):
        from test_work_delivery import local_blender

        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        modules = Path(pilot_observed.__file__).parent
        script = f"""
import bpy, sys
from bpy_extras.anim_utils import action_get_channelbag_for_slot
sys.path.insert(0,{str(modules)!r})
from observed_index_pass import _linear_shape_envelope, _static_asset
obj = bpy.context.active_object
shell = obj.modifiers.new('Physical wall thickness','SOLIDIFY')
assert _static_asset([obj],bpy.app.handlers,{{}})
shell.keyframe_insert('thickness',frame=1)
assert not _static_asset([obj],bpy.app.handlers,{{}})
obj.animation_data_clear()
obj.modifiers.remove(shell)
obj.shape_key_add(name='base')
k = obj.shape_key_add(name='second')
for v in k.data:
    v.co.x += 5
for frame,value in ((1,0),(15,1)):
    k.value=value
    k.keyframe_insert('value',frame=frame)
anim=obj.data.shape_keys.animation_data
c=action_get_channelbag_for_slot(anim.action,anim.action_slot).fcurves[0]
for p in c.keyframe_points:
    p.interpolation='LINEAR'
box=_linear_shape_envelope(obj.data)
assert min(p[0] for p in box)==-1 and max(p[0] for p in box)==6, box
c.keyframe_points[0].interpolation='BEZIER'
assert _linear_shape_envelope(obj.data) is None
"""
        proc = subprocess.run(headless.command([str(blender), "-b", "--factory-startup", "--python-exit-code", "1",
            "--python-expr", script], blender=str(blender)), capture_output=True, timeout=45,
            env=headless.environment(), **headless.options())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_surface_id_pass_keeps_opaque_occluders_and_cutouts_inside_a_volume(self):
        from PIL import Image
        from test_work_delivery import local_blender

        blender = str(local_blender())
        if not Path(blender).is_file():
            self.skipTest("Local Blender is required")
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary).resolve()
            scene = run / "source.blend"
            script = run / "stage.py"
            script.write_text("""
import bpy, sys
bpy.ops.wm.read_factory_settings(use_empty=True)
s = bpy.context.scene
bpy.ops.object.camera_add(location=(0,0,5))
s.camera = bpy.context.object
s.camera.rotation_euler = (0,0,0)
s.camera.data.type = 'ORTHO'
s.camera.data.ortho_scale = 4
bpy.ops.mesh.primitive_plane_add(size=2)
bpy.context.object.name = 'Mesh:panel'
panel = bpy.context.object
bpy.ops.object.armature_add(location=(0,0,0))
bpy.context.object.parent = panel
bpy.ops.mesh.primitive_plane_add(size=2, location=(0,0,1))
front = bpy.context.object
mat = bpy.data.materials.new('Cutout')
mat.use_nodes = True
front.data.materials.append(mat)
nodes, links = mat.node_tree.nodes, mat.node_tree.links
xyz = nodes.new('ShaderNodeSeparateXYZ')
links.new(nodes.new('ShaderNodeNewGeometry').outputs['Position'], xyz.inputs[0])
clip = nodes.new('ShaderNodeMath')
clip.operation = 'GREATER_THAN'
clip.inputs[1].default_value = 0
links.new(xyz.outputs['X'], clip.inputs[0])
links.new(clip.outputs[0], nodes.get('Principled BSDF').inputs['Alpha'])
bpy.ops.mesh.primitive_cube_add(size=12)
medium = bpy.data.materials.new('Fog')
medium.use_nodes = True
tree = medium.node_tree
tree.nodes.remove(tree.nodes.get('Principled BSDF'))
scatter = tree.nodes.new('ShaderNodeVolumeScatter')
scatter.inputs['Density'].default_value = 1
tree.links.new(scatter.outputs[0],tree.nodes.get('Material Output').inputs['Volume'])
bpy.context.object.data.materials.append(medium)
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
""", encoding="utf-8")
            subprocess.run([blender, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                            "--python", str(script), "--", str(scene)], check=True, capture_output=True,
                           timeout=60, env=headless.environment(), **headless.options())
            scene_plan = run / "plan.json"
            write_json(scene_plan, {"objects": [{"id": "panel"}]})
            shot = {"id": "detail", "camera": "Camera", "start_frame": 1, "end_frame": 1, "cache_key": "example"}
            identity = {"scene_plan": {"path": str(scene_plan), "sha256": sha256(scene_plan)},
                        "scene": {"path": str(scene), "sha256": sha256(scene)},
                        "blender": storyboard_renderer.version(blender), "shots": [shot]}
            config = {"plugins": {"renderer": identity}, "settings": {"width": 64, "height": 64}}
            write_json(run / "render_config.json", config)
            output = run / "renderer-work"
            still = output / "pilot" / "shot_0000.png"
            still.parent.mkdir(parents=True)
            rgb = Image.new("RGB", (64, 64))
            rgb.paste("white", (16, 16, 32, 48))
            rgb.save(still)
            cache = output / "cache" / "example" / "1.png"
            cache.parent.mkdir(parents=True)
            cache.write_bytes(still.read_bytes())
            cache.with_suffix(".png.sha256").write_text(sha256(still), encoding="utf-8")
            rows = [{"shot": "detail", "frame": 1, "path": str(still),
                     "sha256": sha256(still), "subjects": {"panel": ["panel"]}}]
            actual = pilot_observed.measure(run, config, rows, blender)["detail"]["panel"]
            self.assertEqual((actual["full_pixels"], actual["boundary_samples"]), (512, 96))
            self.assertEqual(actual["contrast"], 1)
            passes = {}
            pilot_observed.measure(run, config, rows, blender, passes=passes, depth_range=[1, 10])
            evidence = passes["detail"]
            self.assertEqual(evidence["objects"]["panel"]["cryptomatte_names"], ["Mesh:panel"])
            self.assertEqual(evidence["objects"]["panel"]["ray_visible_fraction"], 0)
            with Image.open(evidence["depth"]["path"]) as picture:
                self.assertEqual(picture.size, (64, 64))
                self.assertEqual(picture.getextrema(), (0, 43690))
            with Image.open(evidence["normal"]["path"]) as picture:
                self.assertEqual(picture.size, (64, 64))
                self.assertEqual(picture.getpixel((39, 32)), (128, 128, 255))
            native = Path(evidence["native"]["path"]).read_bytes()
            for marker in (b"CryptoObject00", b"cryptomatte", b"Normal", b"Depth", b"Mesh:panel"):
                self.assertIn(marker, native)
            joint = json.loads(Path(evidence["pose"]["path"]).read_bytes())["panel"]["Armature"]["Bone"]
            self.assertEqual(joint["head"]["xy"], [0.5, 0.5])
            with Image.open(evidence["masks"]["panel"]["path"]) as matte:
                self.assertGreater(matte.histogram()[255], 0)
                self.assertEqual(matte.getpixel((39, 32)), 0)
            self.assertEqual(pilot_observed.read_geometry(run, config, "detail", {"frame": 1, "sha256": sha256(still)}),
                             evidence)
            path = Path(evidence["pose"]["path"])
            original = path.read_bytes()
            try:
                path.write_bytes(b"tampered")
                self.assertIsNone(pilot_observed.read_geometry(run, config, "detail", {"frame": 1, "sha256": sha256(still)}))
            finally:
                path.write_bytes(original)

    def test_area_and_local_contrast(self):
        import numpy as np

        mask = np.zeros((12, 20), dtype=bool)
        mask[3:9, 5:15] = True
        bright = mask.astype(np.float32)
        metrics = pilot_observed._metrics(mask, bright)
        self.assertEqual((metrics["area_fraction"], metrics["contrast"]), (0.25, 1))
        self.assertEqual(metrics["centroid_xy"], [0.5, 0.5])
        self.assertEqual(metrics["box_xyxy"], [0.25, 0.25, 0.75, 0.75])
        self.assertEqual(pilot_observed._metrics(mask, bright * 0.0)["contrast"], 0)
        invisible = pilot_observed._metrics(mask & False, bright)
        self.assertEqual((invisible["area_fraction"], invisible["contrast"]), (0, 0))
        self.assertNotIn("centroid_xy", invisible)

    def test_cached_measurement_binds_frame_subjects_mask_and_world(self):
        import numpy as np
        from PIL import Image
        from subprocess import CompletedProcess

        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary).resolve()
            scene_plan = run / "plan.json"
            write_json(scene_plan, {"objects": [{"id": "body"}, {"id": "background"}]})
            blender = str(run / "blender")
            shot = {"id": "one", "cache_key": "test-key", "start_frame": 0, "end_frame": 9}
            identity = {"scene_plan": {"path": str(scene_plan), "sha256": sha256(scene_plan)},
                        "blender": {"path": blender}, "shots": [shot]}
            config = {"plugins": {"renderer": identity}, "settings": {"width": 20, "height": 12}}
            write_json(run / "render_config.json", config)
            output = run / "renderer-work"
            still = output / "pilot" / "shot_0000.png"
            still.parent.mkdir(parents=True)
            labels = np.zeros((12, 20), dtype=np.uint8)
            labels[3:9, 5:15] = 1
            Image.fromarray(labels * 255).convert("RGB").save(still)
            cache = output / "cache" / "test-key" / "4.png"
            cache.parent.mkdir(parents=True)
            cache.write_bytes(still.read_bytes())
            cache.with_suffix(".png.sha256").write_text(sha256(cache), encoding="utf-8")
            rows = [{"shot": "one", "frame": 4, "path": str(still), "sha256": sha256(still),
                     "subjects": {"hero": ["body"]}}]

            def index_pass(command, **_):
                worker = Path(command[command.index("--python") + 1])
                config_path, manifest, directory, _ = map(Path, command[command.index("--") + 1:])
                directory.mkdir()
                mask = directory / "one-0004.png"
                Image.fromarray(labels).save(mask)
                write_json(directory / "frames.index.json", {
                    "config_sha256": sha256(config_path), "frames_sha256": sha256(manifest),
                    "worker_sha256": sha256(worker), "object_ids": {"body": 1}, "camera_visible_subset": [],
                    "records": [{"shot": "one", "frame": 4, "rgb_sha256": sha256(still), "mask": mask.name,
                                 "mask_sha256": sha256(mask), "static_asset_bounds_world": {},
                                 "subject_bounds_world": {"hero": [[0, 1, 2], [2, 3, 4]]}}]})
                return CompletedProcess(command, 0)

            with (patch.object(pilot_observed.storyboard_renderer, "verify_inputs"),
                  patch.object(pilot_observed.subprocess, "run", side_effect=index_pass) as worker):
                with self.assertRaises(ProduceError):
                    pilot_observed.measure(run, config, rows, blender, cached_only=True)
                observed = pilot_observed.measure(run, config, rows, blender)
                self.assertEqual(observed["one"]["hero"]["center_world"], [1, 2, 3])
                self.assertEqual(observed["one"]["hero"]["full_pixels"], 60)
                self.assertEqual(pilot_observed.measure(run, config, rows, blender, cached_only=True), observed)
                root = run / "review" / "observed"
                index = next(root.glob("*/frames.index.json"))
                manifest = json.loads(index.read_bytes())
                for worker_sha in pilot_observed.LEGACY_INDEX_WORKERS:
                    manifest["worker_sha256"] = worker_sha
                    write_json(index, manifest)
                    (index.parent / "index.sha256").write_text(sha256(index), encoding="utf-8")
                    cache_key = pilot_observed.digest({key: value for key, value in manifest.items() if key != "records"})
                    index = index.parent.rename(root / cache_key) / index.name
                    self.assertEqual(pilot_observed.measure(run, config, rows, blender, cached_only=True), observed)
                invalid = [rows[0] | {"subjects": {"hero": ["absent"]}}]
                with self.assertRaises(ProduceError):
                    pilot_observed.measure(run, config, invalid, blender)
                invalid_frame = [rows[0] | {"frame": 6}]
                with self.assertRaises(ProduceError):
                    pilot_observed.measure(run, config, invalid_frame, blender)
                mask = next((run / "review" / "observed").glob("*/one-0004.png"))
                mask.write_bytes(b"damaged")
                with self.assertRaisesRegex(ValueError, "Mask digest"):
                    pilot_observed.measure(run, config, rows, blender, cached_only=True)
                self.assertEqual(worker.call_count, 1)
