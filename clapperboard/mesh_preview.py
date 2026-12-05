"""Render a self-contained GLB preview with Blender's CPU Cycles engine."""
from __future__ import annotations

import sys
from pathlib import Path

import bpy
from mathutils import Vector


def _camera(scene, center, corners):
    direction = Vector((4, -6, 3.5)).normalized()
    rotation = (-direction).to_track_quat("-Z", "Y")
    to_camera = rotation.inverted()
    projected = [to_camera @ (point - center) for point in corners]
    span = max(max(abs(point.x), abs(point.y)) for point in projected) * 2
    radius = max((point - center).length for point in corners)
    if radius == 0:
        raise ValueError("GLB mesh has empty bounds")

    data = bpy.data.cameras.new("Preview Camera")
    data.type = "ORTHO"
    data.ortho_scale = span * 1.2
    data.clip_start = radius * 0.01
    data.clip_end = radius * 12
    camera = bpy.data.objects.new(data.name, data)
    scene.collection.objects.link(camera)
    camera.location = center + direction * radius * 4
    camera.rotation_euler = rotation.to_euler()
    scene.camera = camera
    return radius


def _lighting(scene, center, radius):
    world = bpy.data.worlds.new("Preview World")
    if world.node_tree is None:
        world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (0.16, 0.16, 0.16, 1)
    background.inputs["Strength"].default_value = 0.65
    scene.world = world

    for name, offset, power in (
        ("Key", (2, -3, 4), 600),
        ("Fill", (-3, -1, 2), 300),
        ("Rim", (0, 3, 3), 450),
    ):
        data = bpy.data.lights.new(name, "AREA")
        data.energy = power * radius**2
        data.size = 2 * radius
        light = bpy.data.objects.new(name, data)
        scene.collection.objects.link(light)
        light.location = center + radius * Vector(offset)
        light.rotation_euler = (center - light.location).to_track_quat("-Z", "Y").to_euler()


def render(source: Path, output: Path) -> None:
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    if "FINISHED" not in bpy.ops.import_scene.gltf(filepath=str(source), import_pack_images=True):
        raise ValueError(f"Could not import GLB: {source.name}")
    bpy.context.view_layer.update()
    scene = bpy.context.scene
    corners = []
    for obj in scene.objects:
        if obj.type == "MESH" and obj.data.polygons:
            corners.extend(obj.matrix_world @ Vector(corner) for corner in obj.bound_box)
        elif obj.type == "LIGHT":
            obj.hide_render = True
    if not corners:
        raise ValueError("GLB contains no mesh faces")
    center = Vector([(min(p[i] for p in corners) + max(p[i] for p in corners)) / 2 for i in range(3)])
    radius = _camera(scene, center, corners)
    _lighting(scene, center, radius)

    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 8
    scene.cycles.use_denoising = True
    scene.render.resolution_x = 192
    scene.render.resolution_y = 192
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_file_extension = False
    scene.render.filepath = str(output)
    bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(args) != 2:
        raise ValueError("Expected INPUT_GLB and OUTPUT_PNG after --")
    render(*(Path(path).resolve() for path in args))
