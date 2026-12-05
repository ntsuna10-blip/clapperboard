"""CPU-only checks against Blender's public mesh finish CLI."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

from clapperboard import headless


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "clapperboard" / "mesh_finish_worker.py"
BLENDER = Path(os.environ.get("CLAPPERBOARD_TEST_BLENDER") or shutil.which("blender") or
               json.loads((ROOT / "config" / "tools.json").read_bytes())["blender"])


def glb_json(path):
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + length])


@unittest.skipUnless(BLENDER.is_file(), "Blender executable required")
class TestMeshFinishWorker(unittest.TestCase):
    def blender(self, *args):
        result = subprocess.run(
            [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec",
             "--python-exit-code", "1", *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, **headless.options(),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def finish(self, directory, mode, *args):
        result = directory / "finished.glb"
        metrics = directory / "metrics.json"
        self.blender("--python", WORKER, "--", directory / "source.glb", result,
                     "--mode", mode, "--target-tris", 100, "--texture-size", 64,
                     "--metrics", metrics, *args)
        report = json.loads(metrics.read_bytes())
        document = glb_json(result)
        primitives = [p for mesh in document["meshes"] for p in mesh["primitives"]]
        self.assertEqual(len(primitives), 1)
        primitive = primitives[0]
        self.assertIn("TEXCOORD_0", primitive["attributes"])
        self.assertNotIn("COLOR_0", primitive["attributes"])
        triangles = document["accessors"][primitive["indices"]]["count"] // 3
        self.assertEqual(report["output_triangles"], triangles)
        self.assertIn(triangles, range(1, 101))
        material = document["materials"][primitive["material"]]
        texture = material["pbrMetallicRoughness"]["baseColorTexture"]["index"]
        image = document["images"][document["textures"][texture]["source"]]
        self.assertIn("bufferView", image)
        self.assertEqual(image["mimeType"], "image/png")
        return report

    def test_vertex_color_bake_decimates_and_embeds_a_base_color_texture(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            export = str(directory / "source.glb")
            self.blender("--python-expr", f"""
import bpy
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete()
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3)
obj = bpy.context.object
colors = obj.data.color_attributes.new(name='Color', type='FLOAT_COLOR', domain='POINT')
for item in colors.data:
    item.color = (1, 0.04, 0.01, 1)
obj.data.color_attributes.active_color = colors
bpy.ops.export_scene.gltf(filepath={export!r}, export_format='GLB', export_vertex_color='ACTIVE')
""")
            report = self.finish(directory, "vertex")
        self.assertEqual(report["input_triangles"], 320)
        self.assertEqual(report["color_coverage"], 1.0)

    def test_projection_marks_rear_and_occluded_faces_as_unobserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            export = str(directory / "source.glb")
            image = str(directory / "source.png")
            self.blender("--python-expr", f"""
import bpy
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete()
bpy.ops.mesh.primitive_cube_add(size=1)
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, -2))
bpy.ops.export_scene.gltf(filepath={export!r}, export_format='GLB')
img = bpy.data.images.new('Green', 8, 8, alpha=True)
img.pixels[:] = (0.1, 0.8, 0.2, 1.0) * 64
img.filepath_raw = {image!r}
img.file_format = 'PNG'
img.save()
""")
            camera = directory / "camera.json"
            camera.write_text(json.dumps({
                "schema": "clapperboard-orthographic-camera/1",
                "position": [0, 0, 4], "target": [0, 0, 0], "up": [0, 1, 0],
                "orthographic_width": 1.25, "orthographic_height": 1.25,
            }), encoding="utf-8")
            report = self.finish(directory, "projection", "--image", image, "--camera", camera)
        self.assertGreater(report["backfacing_texels"], 0)
        self.assertGreater(report["occluded_texels"], 0)
        self.assertGreater(report["unobserved_texels"], 0)
        self.assertGreater(report["color_coverage"], 0)
        self.assertLess(report["color_coverage"], 1)


if __name__ == "__main__":
    unittest.main()
