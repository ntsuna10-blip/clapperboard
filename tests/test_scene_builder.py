import base64
import copy
import hashlib
import json
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from clapperboard import scene_builder, scene_plan, storyboard_renderer
from test_scene_plan import sample_plan
from test_work_delivery import local_blender


def write_glb(path, document, binary=b""):
    payload = json.dumps({"asset": {"version": "2.0"}, **document}).encode()
    payload += b" " * (-len(payload) % 4)
    chunks = struct.pack("<I4s", len(payload), b"JSON") + payload
    if binary:
        chunks += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks)


def glb_plan(path="colored.glb"):
    plan = sample_plan()
    plan["objects"] = [{"id": "prop", "asset": {"path": path, "source": "Test artist", "license": "Owned"},
                        "location": [1, 2, 3], "rotation_deg": [0, 0, 90], "scale": [2, 2, 2]}]
    return plan


class TestSceneBuilder(unittest.TestCase):
    def test_lens_streaks_follow_the_authored_cut_boundary(self):
        from clapperboard import headless

        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        plan = sample_plan()
        start = plan["shots"][1]["start"]
        plan["shots"][1]["lens_streaks"] = {"threshold": 1.5, "strength": 0.75, "angle_deg": 0, "dispersion": 0.25}
        script = f"""
import bpy
s=bpy.context.scene
t=s.compositing_node_group
n=next(n for n in t.nodes if n.type=='GLARE')
assert n.inputs['Image'].is_linked and n.inputs['Streaks'].default_value==2
for frame, strength in (({start-1},0),({start},.75)):
    s.frame_set(frame)
    assert n.inputs['Strength'].default_value==strength
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scene_builder.build(plan, dict(fps=24, frames=24, width=320, height=180), root, str(blender))
            result = subprocess.run(headless.command([str(blender), "-b", str(root / "scene.blend"),
                "--python-exit-code", "1", "--python-expr", script], blender=str(blender)),
                env=headless.environment(), **headless.options(), capture_output=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_glb_rejects_declared_checksum_mismatch(self):
        locked = dict(fps=24, frames=24, width=320, height=180)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            write_glb(root / "colored.glb", {})
            plan = glb_plan()
            plan["objects"][0]["asset"]["sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "Asset checksum mismatch"):
                scene_builder.build(plan, locked, root, "unused")

    def test_glb_rejects_external_buffers_and_images_before_blender(self):
        locked = dict(fps=24, frames=24, width=320, height=180)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            for document in ({"buffers": [{"byteLength": 36, "uri": "geometry.bin"}]},
                             {"images": [{"uri": "../texture.png"}]},
                             {"images": [{"uri": "https://example.com/texture.png"}]}):
                with self.subTest(document=document):
                    write_glb(root / "colored.glb", document)
                    with self.assertRaisesRegex(ValueError, "external.*URI"):
                        scene_builder.build(glb_plan(), locked, root, "unused")

    def test_glb_import_preserves_material_and_pinned_snapshot(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        locked = dict(fps=24, frames=24, width=320, height=180, cover={})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nG"
                                     "NIMRcBAAGyALBxKLBrAAAAAElFTkSuQmCC")
            triangle = struct.pack("<24f", 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1,
                                   0, 0, 1, 0, 0, 1)
            write_glb(root / "colored.glb", {
                "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
                "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "COLOR_0": 1, "TEXCOORD_0": 2},
                                            "material": 0}]}],
                "materials": [{"name": "Copper", "pbrMetallicRoughness": {
                    "baseColorFactor": [0.4, 0.2, 0.1, 1], "baseColorTexture": {"index": 0},
                }}],
                "textures": [{"source": 0}],
                "images": [{"bufferView": 3, "mimeType": "image/png", "name": "CopperPixel"}],
                "buffers": [{"byteLength": len(triangle) + len(pixel)}],
                "bufferViews": [{"buffer": 0, "byteOffset": offset, "byteLength": length}
                                for offset, length in ((0, 36), (36, 36), (72, 24), (96, len(pixel)))],
                "accessors": [
                    {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                     "min": [0, 0, 0], "max": [1, 1, 0]},
                    {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"},
                    {"bufferView": 2, "componentType": 5126, "count": 3, "type": "VEC2"},
                ],
            }, triangle + pixel + b"\0" * (-len(pixel) % 4))
            first = root / "first"
            first.mkdir()
            plan = glb_plan()
            checksum = hashlib.sha256((root / "colored.glb").read_bytes()).hexdigest()
            plan["objects"][0]["asset"]["sha256"] = checksum
            record = scene_builder.build(plan, locked, first, str(blender), root)
            (root / "colored.glb").unlink()
            second = root / "second"
            second.mkdir()
            pinned = scene_builder.build(plan, locked, second, str(blender), root, pinned_assets=first)
            self.assertEqual(record["assets"], pinned["assets"])
            self.assertEqual(record["assets"]["prop"]["sha256"], checksum)
            spec = {"locked": locked, "production": {
                "scene": "second/scene.blend", "storyboard": "second/storyboard.json",
                "scene_plan": "second/scene_plan.json",
            }}
            provenance = storyboard_renderer.configuration(spec, root, str(blender), {
                "module_sha256": "renderer",
            })["plugins"]["renderer"]
            storyboard_renderer.verify_inputs(provenance)
            script = """
import bpy
asset = bpy.context.scene.objects['Asset:prop']
assert tuple(asset.location) == (1, 2, 3) and tuple(asset.scale) == (2, 2, 2)
mesh, = (obj.data for obj in asset.instance_collection.objects if obj.type == 'MESH')
assert len(mesh.polygons) == 1
material, = mesh.materials
assert material.name == 'Copper'
vertex_colors, = mesh.color_attributes
assert {tuple(color.color[:3]) for color in vertex_colors.data} == {(1, 0, 0), (0, 1, 0), (0, 0, 1)}
assert any(vertex_colors.name in {getattr(node, 'attribute_name', None), getattr(node, 'layer_name', None)}
           for node in material.node_tree.nodes)
texture, = (node.image for node in material.node_tree.nodes if node.type == 'TEX_IMAGE')
assert texture.name == 'CopperPixel' and texture.packed_file and tuple(texture.size) == (1, 1)
"""
            result = subprocess.run([str(blender), "--background", str(second / "scene.blend"),
                                     "--python-exit-code", "1", "--python-expr", script], capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            snapshot = scene_builder.asset_snapshot(second, "prop", plan["objects"][0]["asset"])
            snapshot.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Asset changed"):
                storyboard_renderer.verify_inputs(provenance)

    def test_repeated_asset_is_staged_once_and_instanced(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        locked = dict(fps=24, frames=24, width=320, height=180, cover={})
        triangle = struct.pack("<24f", 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1,
                               0, 0, 1, 0, 0, 1)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            write_glb(root / "prop.glb", {
                "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
                "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
                "buffers": [{"byteLength": 36}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 36}],
                "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                               "min": [0, 0, 0], "max": [0, 1, 0]}],
            }, triangle)
            checksum = hashlib.sha256((root / "prop.glb").read_bytes()).hexdigest()
            plan = sample_plan()
            asset = {"path": "prop.glb", "sha256": checksum, "source": "Test artist", "license": "Owned"}
            plan["objects"] = [
                {"id": "first", "asset": dict(asset), "location": [1, 2, 3], "rotation_deg": [0, 0, 0],
                 "scale": [1, 1, 1]},
                {"id": "second", "asset": dict(asset), "location": [4, 5, 6], "rotation_deg": [0, 0, 0],
                 "scale": [1, 1, 1]},
            ]
            record = scene_builder.build(plan, locked, root, str(blender), root)
            self.assertEqual(len(record["assets"]), 2)
            self.assertEqual(len(list((root / "assets").glob("*"))), 1)
            script = """
import bpy
first = bpy.context.scene.objects['Asset:first']
second = bpy.context.scene.objects['Asset:second']
assert first.instance_collection is second.instance_collection
assert tuple(first.location) == (1, 2, 3) and tuple(second.location) == (4, 5, 6)
meshes = [obj for obj in bpy.data.objects if obj.type == 'MESH']
assert len(meshes) == 1 and len(meshes[0].data.polygons) == 1
"""
            result = subprocess.run([str(blender), "--background", str(root / "scene.blend"),
                                     "--python-exit-code", "1", "--python-expr", script], capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_thirds_offsets_project_to_the_named_side(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        plan = sample_plan()
        for shot, side, offset in zip(plan["shots"], ("r", "l"), (-1 / 6, 1 / 6)):
            shot["framing"] = {"rule": f"rule_of_thirds_{side}", "screen_offset": [offset, 0.1], "roll_deg": 0}
        locked = dict(fps=24, frames=24, width=320, height=180)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scene_builder.build(plan, locked, root, str(blender))
            script = """
import bpy
from mathutils import Vector
from bpy_extras.object_utils import world_to_camera_view
scene = bpy.context.scene
for marker, expected in zip(scene.timeline_markers, (2 / 3, 1 / 3)):
    scene.frame_set(marker.frame)
    target = bpy.data.objects['Target:' + marker.name].location
    x, y, _ = world_to_camera_view(scene, marker.camera, Vector(target))
    assert abs(x - expected) < 1e-5 and abs(y - 0.6) < 1e-5, (marker.name, x, y)
"""
            result = subprocess.run([str(blender), "-b", str(root / "scene.blend"), "--python-exit-code", "1",
                                     "--python-expr", script], capture_output=True, encoding="utf-8",
                                    errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_water_world_scale_and_light_ray_visibility(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        plan = json.loads((Path(__file__).parent / "fixtures/lantern_scene_plan.json").read_bytes())
        plan["lights"][0].update(visible_camera=False, visible_glossy=True)
        locked = dict(fps=24, frames=120, width=320, height=180)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scene_builder.build(plan, locked, root, str(blender))
            script = """
import bpy
lights = bpy.context.scene.objects
assert not lights['Light:moon_rim'].visible_glossy
assert lights['Light:moon_rim'].data.specular_factor == 0
assert lights['Light:lantern_practical'].visible_glossy
assert not lights['Light:lantern_practical'].visible_camera
nodes = bpy.data.materials['water'].node_tree.nodes
waves = [node for node in nodes if node.type == 'TEX_WAVE']
assert {node.bands_direction for node in waves} == {'X', 'Y'}
assert all(node.inputs['Vector'].links[0].from_socket.name == 'Position' for node in waves)
"""
            result = subprocess.run([str(blender), "-b", str(root / "scene.blend"), "--python-exit-code", "1",
                                     "--python-expr", script], capture_output=True, encoding="utf-8",
                                    errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_built_scene_uses_shot_cache_and_rejects_tampered_files(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        locked = {"fps": 24, "frames": 24, "width": 320, "height": 180, "cover": {}}
        identity = {"module_sha256": "renderer"}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            def config_for(name, plan):
                out = root / name
                out.mkdir()
                scene_builder.build(plan, locked, out, str(blender))
                spec = {"locked": locked, "production": {
                    "scene": f"{name}/scene.blend", "storyboard": f"{name}/storyboard.json",
                    "scene_plan": f"{name}/scene_plan.json",
                }}
                result = storyboard_renderer.configuration(spec, root, str(blender), identity)
                return spec, result["plugins"]["renderer"]

            original = sample_plan()
            _, first = config_for("original", original)
            changed = copy.deepcopy(original)
            changed["shots"][1]["lens_mm"] += 10
            spec, second = config_for("changed", changed)
            self.assertNotEqual(first["scene"]["sha256"], second["scene"]["sha256"])
            self.assertNotEqual(first["plan_sha256"], second["plan_sha256"])
            self.assertEqual(first["shots"][0]["cache_key"], second["shots"][0]["cache_key"])
            self.assertNotEqual(first["shots"][1]["cache_key"], second["shots"][1]["cache_key"])
            storyboard_renderer.verify_inputs(second)
            plan_path = root / spec["production"]["scene_plan"]
            self.assertEqual(json.loads(plan_path.read_bytes()), changed)
            plan_path.write_bytes(plan_path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "do not match"):
                storyboard_renderer.configuration(spec, root, str(blender), identity)
            with self.assertRaisesRegex(ValueError, "scene_plan changed"):
                storyboard_renderer.verify_inputs(second)

    def test_asset_append_and_fingerprint(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        locked = {"fps": 24, "frames": 24, "width": 320, "height": 180, "cover": {}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            asset = {"path": "own.blend", "source": "Test artist", "license": "Owned", "object": "Prop"}
            plan = sample_plan()
            plan["objects"] = [{"id": "prop", "asset": asset, "location": [0, 0, 0],
                                "rotation_deg": [0, 0, 0], "scale": [1, 1, 1]}]
            first = root / "first"
            first.mkdir()
            with self.assertRaisesRegex(ValueError, "Missing or invalid"):
                scene_builder.build(plan, locked, first, str(blender), root)
            del asset["license"]
            with self.assertRaisesRegex(ValueError, "license"):
                scene_plan.validate(plan)
            asset["license"] = "Owned"

            def save(size):
                script = (f"import bpy; bpy.ops.mesh.primitive_cube_add(size={size}); "
                          "bpy.context.object.name='Prop'; "
                          f"bpy.ops.wm.save_as_mainfile(filepath={str(root / 'own.blend')!r})")
                subprocess.run([str(blender), "-b", "--factory-startup", "--python-exit-code", "1",
                                "--python-expr", script], check=True, capture_output=True, timeout=30)

            def build(directory):
                scene_builder.build(plan, locked, directory, str(blender), root)
                production = {key: f"{directory.name}/{name}" for key, name in (
                    ("scene", scene_builder.SCENE), ("storyboard", scene_builder.STORYBOARD),
                    ("scene_plan", scene_builder.PLAN),
                )}
                return storyboard_renderer.configuration(
                    {"locked": locked, "production": production}, root, str(blender),
                    {"module_sha256": "renderer"},
                )["plugins"]["renderer"]

            save(1)
            original = build(first)
            save(2)
            second = root / "second"
            second.mkdir()
            updated = build(second)
            self.assertEqual(original["assets"]["prop"]["license"], "Owned")
            self.assertNotEqual(original["assets"]["prop"]["sha256"], updated["assets"]["prop"]["sha256"])
            for before, after in zip(original["shots"], updated["shots"]):
                self.assertNotEqual(before["cache_key"], after["cache_key"])
            storyboard_renderer.verify_inputs(original)
            (first / "assets" / "prop.blend").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Asset changed"):
                storyboard_renderer.verify_inputs(original)
