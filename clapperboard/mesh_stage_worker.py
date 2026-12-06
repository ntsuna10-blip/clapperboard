"""Inspect or extend a work-owned asset collection using background Blender."""
import json
import math
import sys
from pathlib import Path

STAGES = ("blockout", "model", "ai_mesh", "topology", "uv_pbr", "rig", "weights", "expressions",
          "animation", "physics", "camera", "lighting", "cinematic")


def rig(bpy, collection, data):
    if not isinstance(data, list) or not 1 <= len(data) <= 256:
        raise ValueError("A rig requires 1 to 256 authored bones")
    if any(obj.type == "ARMATURE" for obj in collection.all_objects):
        raise ValueError("Asset already has an armature")
    validated = {}
    for bone in data:
        if (not isinstance(bone, dict) or set(bone) - {"name", "head", "tail", "parent"}
                or not isinstance(bone.get("name"), str) or not bone["name"] or len(bone["name"].encode()) > 63
                or bone["name"] in validated or (bone.get("parent") is not None and bone["parent"] not in validated)):
            raise ValueError("Use unique named bones with parents defined before children")
        for endpoint in ("head", "tail"):
            value = bone.get(endpoint)
            if not isinstance(value, list) or len(value) != 3 or not all(
                type(component) in (float, int) and math.isfinite(component) for component in value
            ):
                raise ValueError("Bone endpoints must contain three finite asset-space coordinates")
        if math.dist(bone["head"], bone["tail"]) < 1e-5:
            raise ValueError("Bone endpoints must be distinct")
        validated[bone["name"]] = bone
    arm = bpy.data.armatures.new("Asset Armature")
    obj = bpy.data.objects.new("Asset Rig", arm)
    collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        for name, bone in validated.items():
            edit = arm.edit_bones.new(name)
            edit.head, edit.tail = bone["head"], bone["tail"]
            if bone.get("parent"):
                edit.parent = arm.edit_bones[bone["parent"]]
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")


def weights(bpy, collection):
    arms = [obj for obj in collection.all_objects if obj.type == "ARMATURE"]
    meshes = [obj for obj in collection.all_objects if obj.type == "MESH"]
    if len(arms) != 1 or not meshes or any(
        obj.vertex_groups or obj.parent or any(mod.type == "ARMATURE" for mod in obj.modifiers) for obj in meshes
    ):
        raise ValueError("Automatic heat weights require one rig and unbound, unparented meshes")
    bpy.ops.object.select_all(action="DESELECT")
    for obj in [*meshes, *arms]:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = arms[0]
    if bpy.ops.object.parent_set(type="ARMATURE_AUTO") != {"FINISHED"}:
        raise ValueError("Blender automatic heat weighting failed")


def inspect(bpy, collection, stage):
    objects = list(collection.all_objects)
    meshes = [obj for obj in objects if obj.type == "MESH" and obj.data.polygons]
    arms = [obj for obj in objects if obj.type == "ARMATURE" and obj.data.bones]
    materials = {material for obj in meshes for material in obj.data.materials if material}
    deform_groups = {bone.name for obj in arms for bone in obj.data.bones if bone.use_deform}
    weighted = 0
    vertices = 0
    for obj in meshes:
        vertices += len(obj.data.vertices)
        groups = {group.index for group in obj.vertex_groups if group.name in deform_groups}
        if any(mod.type == "ARMATURE" and mod.object in arms for mod in obj.modifiers):
            weighted += sum(any(group.group in groups and group.weight > 0 for group in v.groups)
                            for v in obj.data.vertices)
    result = {
        "objects": len(objects), "vertices": vertices, "faces": sum(len(obj.data.polygons) for obj in meshes),
        "uv_meshes": sum(bool(obj.data.uv_layers) for obj in meshes),
        "pbr_materials": sum(bool(mat.node_tree and any(n.type == "BSDF_PRINCIPLED" for n in mat.node_tree.nodes))
                             for mat in materials),
        "bones": sum(len(obj.data.bones) for obj in arms),
        "weighted_vertices": weighted,
        "shape_keys": sorted({key.name for obj in meshes if obj.data.shape_keys
                              for key in list(obj.data.shape_keys.key_blocks)[1:]}),
        "animated_objects": sum(bool((anim := obj.animation_data) and (anim.action or anim.nla_tracks)
                                     or (keys := getattr(obj.data, "shape_keys", None))
                                     and (anim := keys.animation_data) and (anim.action or anim.nla_tracks))
                                for obj in objects),
        "physics_objects": sum(bool(obj.rigid_body or obj.rigid_body_constraint
                                    or any(m.type in {"CLOTH", "FLUID", "SOFT_BODY", "COLLISION", "DYNAMIC_PAINT"}
                                           for m in obj.modifiers)) for obj in objects),
        "cameras": sum(obj.type == "CAMERA" for obj in objects),
        "lights": sum(obj.type == "LIGHT" for obj in objects),
        "blender": bpy.app.version_string,
    }
    checks = {"blockout": result["faces"], "model": result["faces"], "ai_mesh": result["faces"],
              "topology": result["faces"],
              "uv_pbr": bool(meshes) and result["uv_meshes"] == len(meshes) and result["pbr_materials"],
              "rig": result["bones"], "weights": bool(vertices) and weighted == vertices,
              "expressions": result["shape_keys"], "animation": result["animated_objects"],
              "physics": result["physics_objects"], "camera": result["cameras"], "lighting": result["lights"],
              "cinematic": result["cameras"] and result["lights"]}
    if not checks[stage]:
        raise ValueError(f"Asset has no verified {stage} data: {result}")
    return result


def run(source, collection_name, stage, destination, metrics, operation=None, rig_file=None):
    import bpy
    import scene_builder

    bpy.ops.wm.read_factory_settings(use_empty=True)
    if source.suffix.lower() == ".glb":
        collection = scene_builder._load_glb_asset(bpy, source, {"id": "checkpoint"})
        collection.name = collection_name
    else:
        collection = scene_builder._load_blend_asset(bpy, source, {
            "id": "checkpoint", "asset": {"path": source.name, "collection": collection_name}})
    bpy.context.scene.collection.children.link(collection)
    if (any(block.library is not None for block in bpy.data.user_map())
            or any(image.filepath and image.source in {"FILE", "TILED", "SEQUENCE", "MOVIE"}
                   and not image.packed_files for image in bpy.data.images)
            or any(text.use_module for text in bpy.data.texts)
            or any(Path(path).resolve() != source.resolve() for path in bpy.utils.blend_paths(packed=False) if path)):
        raise ValueError("Checkpoint must have packed resources, local datablocks and no auto-run texts")
    if operation == "rig":
        rig(bpy, collection, json.loads(rig_file.read_bytes()))
    if operation == "weights":
        weights(bpy, collection)
    result = inspect(bpy, collection, stage)
    bpy.context.preferences.filepaths.save_version = 0
    if bpy.ops.wm.save_as_mainfile(filepath=str(destination), compress=True) != {"FINISHED"}:
        raise RuntimeError("Blender could not write the asset checkpoint")
    metrics.write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    source, collection, stage, destination, metrics, *operation = sys.argv[sys.argv.index("--") + 1:]
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    run(Path(source), collection, stage, Path(destination), Path(metrics),
        operation[0] if operation else None, Path(operation[1]) if len(operation) > 1 else None)
