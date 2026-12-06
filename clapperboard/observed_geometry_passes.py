"""Native Blender pilot evidence. Imported only by the background observation worker."""
import hashlib
import json
import math


def _png(tree, directory, stem, name, socket, colors="BW", bits="8"):
    node = tree.nodes.new("CompositorNodeOutputFile")
    node.directory = str(directory)
    node.file_name = f"{stem}-{name}-"
    # The index worker sets a Raw view with no dither. RGB data must not receive an sRGB transfer.
    node.save_as_render = True
    node.format.media_type = "IMAGE"
    node.format.file_format = "PNG"
    node.format.color_mode = colors
    node.format.color_depth = bits
    node.file_output_items.new("RGBA" if colors == "RGB" else "FLOAT", name)
    tree.links.new(socket, node.inputs[name])
    return node


def enable(view):
    view.use_pass_z = True
    view.use_pass_normal = True
    view.use_pass_cryptomatte_object = True
    view.pass_cryptomatte_depth = 6
    view.use_pass_cryptomatte_accurate = True


def _depth(tree, source, near, far):
    node = tree.nodes.new("ShaderNodeMapRange")
    node.clamp = True
    for name, value in (("From Min", near), ("From Max", far), ("To Min", 1), ("To Max", 0)):
        node.inputs[name].default_value = value
    tree.links.new(source, node.inputs["Value"])
    return node, node.outputs["Result"]


def _normal(tree, source):
    node = tree.nodes.new("ShaderNodeVectorMath")
    node.operation = "MULTIPLY_ADD"
    node.inputs[1].default_value = (.5, .5, .5)
    node.inputs[2].default_value = (.5, .5, .5)
    tree.links.new(source, node.inputs[0])
    return node, node.outputs["Vector"]


def output_nodes(scene, tree, layers, directory, stem, groups, index, names, near, far):
    nodes = []
    outputs = {}
    for name, source, transform, colors in (
        ("index", index, None, "BW"),
        ("depth", layers.outputs["Depth"], _depth(tree, layers.outputs["Depth"], near, far), "BW"),
        ("normal", layers.outputs["Normal"], _normal(tree, layers.outputs["Normal"]), "RGB"),
    ):
        if transform is not None:
            node, source = transform
            nodes.append(node)
        outputs[name] = _png(tree, directory, stem, name, source, colors, "16" if name == "depth" else "8")
    for position, (subject, members) in enumerate(sorted(groups.items()), 1):
        names_in_mask = sorted({name for member in members for name in names[member]})
        if not names_in_mask or any("," in name or "<" in name or ">" in name for name in names_in_mask):
            raise ValueError(f"{subject}: Cryptomatte requires unambiguous rendered object names")
        matte = tree.nodes.new("CompositorNodeCryptomatteV2")
        matte.source = "RENDER"
        matte.scene = scene
        matte.layer_name = scene.view_layers[0].name + ".CryptoObject"
        matte.matte_id = ", ".join(names_in_mask)
        nodes.append(matte)
        outputs["mask-" + str(position)] = _png(tree, directory, stem, "mask-" + str(position), matte.outputs["Matte"])
    nodes.extend(outputs.values())
    return nodes, outputs


def _pin(path):
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def render(bpy, scene, tree, layers, output, index_path, groups, ids, index, depth_range):
    from pathlib import Path

    depsgraph = bpy.context.evaluated_depsgraph_get()
    camera = scene.camera.evaluated_get(depsgraph)
    near, far = depth_range or (camera.data.clip_start, camera.data.clip_end)
    names = {member: [] for member in ids}
    inverse = {value: member for member, value in ids.items()}
    for obj in bpy.data.objects:
        if obj.pass_index in inverse and obj.type in {"MESH", "CURVE", "SURFACE", "FONT", "META", "POINTCLOUD"}:
            names[inverse[obj.pass_index]].append(obj.name)
    spatial = project(scene, depsgraph, camera, inverse)
    for member, entry in spatial.items():
        entry["cryptomatte_names"] = sorted(names[member])
    stem = index_path.stem
    nodes, pngs = output_nodes(scene, tree, layers, output, stem, groups, index, names, near, far)
    native = output / f"{stem}-geometry.exr"
    settings = scene.render.image_settings
    previous = settings.media_type, settings.file_format, settings.color_mode, settings.color_depth
    settings.media_type = "MULTI_LAYER_IMAGE"
    settings.file_format = "OPEN_EXR_MULTILAYER"
    settings.color_mode = "RGBA"
    settings.color_depth = "32"
    scene.render.filepath = str(native)
    scene.render.use_file_extension = True
    try:
        if bpy.ops.render.render(write_still=True) != {"FINISHED"}:
            raise RuntimeError(f"Geometry passes failed at {scene.frame_current}")
    finally:
        settings.media_type, settings.file_format, settings.color_mode, settings.color_depth = previous
        for node in nodes:
            tree.nodes.remove(node)
    files = {}
    for name in pngs:
        rendered, = output.glob(f"{stem}-{name}-*.png")
        target = index_path if name == "index" else output / f"{stem}-{name}.png"
        Path(rendered).replace(target)
        files[name] = _pin(target)
    pose = output / f"{stem}-pose.json"
    pose.write_text(json.dumps({key: row.pop("joints") for key, row in spatial.items()}, ensure_ascii=False,
                               allow_nan=False, indent=2), encoding="utf-8")
    return {
        "format": "clapperboard-pilot-passes/1", "native": _pin(native),
        "depth": {**files["depth"], "near": near, "far": far, "encoding": "inverse-linear-clipped"},
        "normal": {**files["normal"], "encoding": "blender-xyz-times-half-plus-half"},
        "pose": _pin(pose),
        "masks": {subject: {**files[f"mask-{position}"], "members": sorted(members)}
                  for position, (subject, members) in enumerate(sorted(groups.items()), 1)},
        "objects": spatial,
    }


def project(scene, depsgraph, camera, ids):
    """Project evaluated mesh vertices and an area-weighted sample of triangle centers."""
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector
    import numpy as np

    if camera.data.type not in {"PERSP", "ORTHO"}:
        raise ValueError("Geometry evidence supports perspective and orthographic shot cameras")
    objects = {name: {"vertices": 0, "in_frustum_vertices": 0, "samples": 0, "visible": 0,
                      "bounds_xyxy": None, "joints": {}} for name in ids.values()}
    width, height = scene.render.resolution_x, scene.render.resolution_y
    camera_world = camera.matrix_world.normalized()
    camera_inv = camera_world.inverted()
    projection = np.asarray(camera.calc_matrix_camera(
        depsgraph, x=width, y=height, scale_x=scene.render.pixel_aspect_x, scale_y=scene.render.pixel_aspect_y))
    world_to_camera = np.asarray(camera_inv)
    forward = camera_world.to_3x3() @ Vector((0, 0, -1))
    for instance in depsgraph.object_instances:
        obj = instance.object
        if obj.pass_index not in ids or not instance.show_self or obj.hide_render or not obj.visible_camera:
            continue
        row = objects[ids[obj.pass_index]]
        matrix = instance.matrix_world.copy()
        if obj.type == "ARMATURE":
            name = obj.original.name
            # Collection instances can repeat one rig; keep distinct instance poses.
            if name in row["joints"]:
                name += "@" + ".".join(map(str, instance.persistent_id))
            row["joints"][name] = {
                bone.name: {endpoint: _joint(world_to_camera_view, scene, camera, matrix @ getattr(bone, endpoint))
                            for endpoint in ("head", "tail")} for bone in obj.pose.bones
            }
        if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        mesh = obj.to_mesh()
        if mesh is None:
            continue
        try:
            coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", coords)
            coords = coords.reshape(-1, 3)
            cam = world_to_camera @ np.asarray(matrix)
            local = coords @ cam[:3, :3].T + cam[:3, 3]
            row["vertices"] += len(coords)
            depth = -local[:, 2]
            valid = (depth >= camera.data.clip_start) & (depth <= camera.data.clip_end)
            if valid.any():
                clip = local[valid] @ projection[:, :3].T + projection[:, 3]
                xy = clip[:, :2] / clip[:, 3, None] / 2 + .5
                xy[:, 1] = 1 - xy[:, 1]
                row["in_frustum_vertices"] += int(((xy >= 0) & (xy <= 1)).all(axis=1).sum())
                box = [*xy.min(axis=0).tolist(), *xy.max(axis=0).tolist()]
                old = row["bounds_xyxy"]
                row["bounds_xyxy"] = box if old is None else [min(old[0], box[0]), min(old[1], box[1]),
                                                               max(old[2], box[2]), max(old[3], box[3])]
            mesh.calc_loop_triangles()
            if not (n := len(mesh.loop_triangles)):
                continue
            tri = np.empty(n * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", tri)
            tri = coords[tri.reshape(-1, 3)]
            world = np.asarray(matrix)
            tri = tri @ world[:3, :3].T + world[:3, 3]
            areas = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
            cdf = areas.cumsum()
            if not cdf[-1] > 0:
                continue
            sample = np.searchsorted(cdf, cdf[-1] * (np.arange(96) + .5) / 96)
            # A deterministic distributed barycentric sample avoids oversampling a single large face center.
            for index, points in enumerate(tri[sample]):
                a, b = math.sqrt((index + .5) / 96), (index * .618033988749895) % 1
                p = Vector(points[0] * (1 - a) + points[1] * (a * (1 - b)) + points[2] * (a * b))
                where = world_to_camera_view(scene, camera, p)
                if not _in_frame(where, camera):
                    continue
                row["samples"] += 1
                if camera.data.type == "ORTHO":
                    origin = p - forward * (where.z - camera.data.clip_start)
                else:
                    origin = camera_world.translation.lerp(p, camera.data.clip_start / where.z)
                if _visible(scene, depsgraph, origin, p, obj.pass_index):
                    row["visible"] += 1
        finally:
            obj.to_mesh_clear()
    for row in objects.values():
        row["ray_visible_fraction"] = row["visible"] / row["samples"] if row["samples"] else None
    return objects


def _in_frame(where, camera):
    return (0 <= where.x <= 1 and 0 <= where.y <= 1
            and camera.data.clip_start <= where.z <= camera.data.clip_end)


def _joint(project_point, scene, camera, point):
    where = project_point(scene, camera, point)
    return {"xy": [where.x, 1 - where.y], "depth": where.z, "in_frame": _in_frame(where, camera)}


def _visible(scene, depsgraph, origin, target, index):
    delta = target - origin
    if delta.length <= 1e-7:
        return False
    direction = delta.normalized()
    tolerance = max(1e-5, delta.length * 1e-6)
    for _ in range(32):
        remaining = (target - origin).dot(direction) + tolerance
        if remaining <= 0:
            return False
        hit, location, _, _, obj, _ = scene.ray_cast(depsgraph, origin, direction, distance=remaining)
        if not hit:
            return False
        if not obj.hide_render and obj.visible_camera:
            return obj.pass_index == index
        origin = location + direction * tolerance
    return False
