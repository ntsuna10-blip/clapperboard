"""Background Blender worker. Render the camera's IndexOB pass as raw integer gray values."""
import hashlib
import json
from pathlib import Path
import sys


def _linear_shape_envelope(mesh):
    """Bound a single convex interpolation of the basis and one relative shape."""
    import itertools
    from bpy_extras.anim_utils import action_get_channelbag_for_slot

    keys = mesh.shape_keys
    if not keys or not keys.use_relative or len(keys.key_blocks) != 2:
        return None
    basis, shape = keys.key_blocks
    anim = keys.animation_data
    if (shape.relative_key != basis or shape.vertex_group or not 0 <= shape.value <= 1
            or not anim or anim.drivers or anim.nla_tracks or not anim.action or not anim.action_slot):
        return None
    bag = action_get_channelbag_for_slot(anim.action, anim.action_slot)
    if not bag or len(bag.fcurves) != 1:
        return None
    curve = bag.fcurves[0]
    if (curve.data_path != shape.path_from_id("value") or curve.modifiers or curve.extrapolation != "CONSTANT"
            or not curve.keyframe_points or any(k.interpolation not in {"LINEAR", "CONSTANT"}
                or not 0 <= k.co.y <= 1 for k in curve.keyframe_points)):
        return None
    import numpy as np
    bounds = []
    for block in (basis, shape):
        points = np.empty(len(block.data) * 3, dtype=np.float32)
        block.data.foreach_get("co", points)
        points = points.reshape(-1, 3)
        if not len(points) or not np.isfinite(points).all():
            return None
        bounds.append((points.min(axis=0), points.max(axis=0)))
    return list(itertools.product(*zip(np.minimum(bounds[0][0], bounds[1][0]),
                                       np.maximum(bounds[0][1], bounds[1][1]))))


def _subject_bounds(depsgraph, groups, ids, static_assets, shape_envelopes):
    from mathutils import Vector

    bounds, envelopes = {}, {}
    for instance in depsgraph.object_instances:
        obj = instance.object
        if not obj.pass_index or obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META", "VOLUME", "POINTCLOUD"}:
            continue
        points = [instance.matrix_world @ Vector(corner) for corner in obj.bound_box]
        low, high = bounds.setdefault(obj.pass_index, ([float("inf")] * 3, [-float("inf")] * 3))
        for axis in range(3):
            low[axis] = min(low[axis], *(p[axis] for p in points))
            high[axis] = max(high[axis], *(p[axis] for p in points))
        corners = shape_envelopes.get(obj.original.name)
        envelope = [instance.matrix_world @ Vector(p) for p in corners] if corners else points
        low, high = envelopes.setdefault(obj.pass_index, ([float("inf")] * 3, [-float("inf")] * 3))
        for axis in range(3):
            low[axis] = min(low[axis], *(p[axis] for p in envelope))
            high[axis] = max(high[axis], *(p[axis] for p in envelope))
    groups_world = {}
    for subject, members in groups.items():
        boxes = [bounds[ids[name]] for name in members if ids[name] in bounds]
        if boxes:
            groups_world[subject] = [[min(b[0][axis] for b in boxes) for axis in range(3)],
                                     [max(b[1][axis] for b in boxes) for axis in range(3)]]
    return groups_world, {name: envelopes[ids[name]] for name in sorted(static_assets) if ids[name] in envelopes}


def _binary_factor(socket):
    if not socket.is_linked:
        return socket.default_value in (0, 1)
    node = socket.links[0].from_node
    return ((node.type == "MATH" and node.operation in {"LESS_THAN", "GREATER_THAN", "COMPARE"})
            or (node.type == "VALTORGB" and node.color_ramp.interpolation == "CONSTANT"
                and all(tuple(stop.color[:3]) in ((0., 0., 0.), (1., 1., 1.)) for stop in node.color_ramp.elements)))


def _check_surface(socket, material):
    """Allow opaque shaders and binary cutouts. A fractional transmission has no single surface ID."""
    if not socket.is_linked:
        return False
    node = socket.links[0].from_node
    if node.type == "REROUTE":
        return _check_surface(node.inputs[0], material)
    if node.type == "BSDF_TRANSPARENT":
        color = node.inputs["Color"]
        if not color.is_linked and tuple(color.default_value[:3]) == (1., 1., 1.):
            return True
    elif node.type == "BSDF_PRINCIPLED":
        alpha, transmission = node.inputs["Alpha"], node.inputs["Transmission Weight"]
        if not transmission.is_linked and transmission.default_value == 0 and _binary_factor(alpha):
            return alpha.is_linked or alpha.default_value == 0
    elif node.type in ("MIX_SHADER", "ADD_SHADER"):
        shaders = [_check_surface(s, material) for s in node.inputs if s.type == "SHADER"]
        if not any(shaders) or (node.type == "MIX_SHADER" and _binary_factor(node.inputs[0])):
            return any(shaders)
    elif node.type in {"BSDF_DIFFUSE", "BSDF_GLOSSY", "BSDF_TOON", "EMISSION", "SUBSURFACE_SCATTER",
                      "BSDF_VELVET", "BSDF_SHEEN", "BSDF_ANISOTROPIC"}:
        return False
    raise ValueError(f"{material}: unsupported or non-binary transparency in object-index observation ({node.type})")


def _prepare_surface_pass(bpy, scene):
    """Keep camera-facing solid and cutout geometry; exclude media events from the geometric ID mask."""
    materials = {slot.material for obj in bpy.data.objects if not obj.hide_render for slot in obj.material_slots
                 if slot.material}
    pure_volume = set()
    for material in materials:
        tree = material.node_tree
        output = tree.get_output_node("CYCLES") if tree else None
        if not output:
            continue
        surface, volume = output.inputs["Surface"], output.inputs["Volume"]
        if volume.is_linked:
            if not surface.is_linked:
                pure_volume.add(material)
                # In meshes with mixed material slots, only the medium's faces disappear.
                transparent = tree.nodes.new("ShaderNodeBsdfTransparent")
                tree.links.new(transparent.outputs[0], surface)
            tree.links.remove(volume.links[0])
        _check_surface(surface, material.name)
    if scene.world and scene.world.node_tree:
        tree = scene.world.node_tree
        output = tree.get_output_node("CYCLES")
        if output and output.inputs["Volume"].is_linked:
            tree.links.remove(output.inputs["Volume"].links[0])
    for obj in bpy.data.objects:
        if obj.type == "VOLUME" or (obj.material_slots and all(s.material in pure_volume for s in obj.material_slots)):
            if obj.pass_index:
                raise ValueError(f"{obj.name}: a pure medium has no measurable geometric surface")
            obj.hide_render = True


def _static_asset(objects, handlers, shape_envelopes):
    # A single evaluated AABB cannot certify swept bounds of arbitrary animated or deformed meshes.
    if handlers.frame_change_pre or handlers.frame_change_post:
        return False
    for obj in objects:
        if (obj.type not in {"EMPTY", "MESH"} or obj.animation_data or obj.constraints
                or any(mod.type != "SOLIDIFY" for mod in obj.modifiers)
                or getattr(obj.data, "animation_data", None)
                or obj.parent is not None and obj.parent not in objects):
            return False
        if getattr(obj.data, "shape_keys", None):
            if obj.modifiers:
                return False
            envelope = _linear_shape_envelope(obj.data)
            if envelope is None:
                return False
            shape_envelopes[obj.name] = envelope
    return True


def run(config_path, frames_path, output, isolate):
    import bpy
    import struct

    config_bytes = config_path.read_bytes()
    frames_bytes = frames_path.read_bytes()
    identity = json.loads(config_bytes)["plugins"]["renderer"]
    import storyboard_renderer as renderer
    renderer.verify_inputs(identity)
    rows = json.loads(frames_bytes)
    if "retained" in identity:
        import retained_shots
        origins = retained_shots.shot_sources(identity)
        source = origins.get(rows[0]["shot"], identity)
        if any(origins.get(row["shot"], identity) is not source for row in rows):
            raise ValueError("One object index pass requires one source scene")
        if source is not identity:
            renderer.verify_inputs(source)
        identity = source
    bpy.ops.wm.open_mainfile(filepath=identity["scene"]["path"], use_scripts=False)
    scene = bpy.context.scene
    shots = identity["shots"]
    cameras = dict(zip((s["id"] for s in shots), renderer.bind_cameras(scene, shots)))
    scene.timeline_markers.clear()
    contract = identity.get("object_continuity", {})
    pilot = bool(rows and "subjects" in rows[0])
    asset_ids = set(rows[0].get("clearance_assets", ())) if pilot else set()
    names = ({member for row in rows for members in row["subjects"].values() for member in members} | asset_ids
             if pilot else contract)
    ids = {name: i for i, name in enumerate(sorted(names), 1)}
    if len(ids) > 255:
        raise ValueError("8-bit index image supports at most 255 tracked objects")
    for obj in bpy.data.objects:
        obj.pass_index = 0
    static_assets, shape_envelopes = set(), {}
    for name, index in ids.items():
        root = scene.objects.get("Mesh:" + name) or scene.objects.get("Asset:" + name)
        if root is None:
            raise ValueError(f"Missing protected object {name}")
        # Collection instances keep their rendered meshes in the source collection.
        # Refuse an ambiguous assignment when two semantic IDs share a mesh object.
        pending = [root, *root.children_recursive]
        visited = set()
        while pending:
            obj = pending.pop()
            if obj in visited:
                continue
            visited.add(obj)
            if obj.pass_index and obj.pass_index != index:
                raise ValueError(f"Overlapping object index assignments for {name}: {obj.name}")
            obj.pass_index = index
            if obj.instance_type == "COLLECTION" and obj.instance_collection:
                pending.extend(obj.instance_collection.all_objects)
        if name in asset_ids and _static_asset(visited, bpy.app.handlers, shape_envelopes):
            static_assets.add(name)
    if isolate:
        retained = {ids[name] for name in isolate}
        for obj in scene.objects:
            if obj.type in {"MESH", "CURVE", "SURFACE", "FONT", "META", "VOLUME", "POINTCLOUD"} and obj.pass_index not in retained:
                obj.visible_camera = False
    scene.render.engine = "CYCLES"
    if pilot:
        _prepare_surface_pass(bpy, scene)
    scene.cycles.device = "CPU"
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.render.use_motion_blur = False
    scene.render.use_sequencer = False
    scene.render.use_border = False
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 4
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "BW"
    scene.render.image_settings.color_depth = "8"
    scene.view_settings.view_transform = "Raw"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0
    scene.view_settings.gamma = 1
    scene.render.dither_intensity = 0
    scene.render.use_compositing = True
    scene.render.compositor_device = "CPU"
    scene.view_layers[0].use_pass_object_index = True
    with_passes = pilot and "geometry_passes" in rows[0]
    if with_passes:
        import observed_geometry_passes
        observed_geometry_passes.enable(scene.view_layers[0])
    tree = bpy.data.node_groups.new("Observed object index", "CompositorNodeTree")
    scene.compositing_node_group = tree
    tree.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    layers = tree.nodes.new("CompositorNodeRLayers")
    layers.scene = scene

    divide = tree.nodes.new("ShaderNodeMath")
    divide.operation = "DIVIDE"
    divide.inputs[1].default_value = 255
    tree.links.new(layers.outputs["Object Index"], divide.inputs[0])
    tree.links.new(divide.outputs[0], tree.nodes.new("NodeGroupOutput").inputs["Image"])
    output.mkdir(parents=True, exist_ok=False)
    records = []
    shot_by_id = {shot["id"]: shot for shot in shots}
    for row in rows:
        source = Path(row["path"])
        if hashlib.sha256(source.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError(f"RGB input changed: {source}")
        shot = shot_by_id[row["shot"]]
        if not shot["start_frame"] <= row["frame"] <= shot["end_frame"]:
            raise ValueError("Expected frame falls outside its shot")
        if not pilot or "object_continuity" in shot:
            state = json.loads(Path(row["state_receipt"]).read_bytes())
            expected = renderer.object_continuity.frame_record(shot["object_continuity"], row["frame"], row["sha256"])
            if state != expected:
                raise ValueError("Expected state receipt does not match RGB frame")
        with source.open("rb") as rgb:
            scene.render.resolution_x, scene.render.resolution_y = struct.unpack(">II", rgb.read(24)[16:24])
        frame = row["frame"]
        scene.frame_set(frame)
        scene.camera = cameras[row["shot"]]
        if contract:
            renderer.object_continuity.apply_frame(scene, contract, frame)
        if pilot:
            scene.camera.data.dof.use_dof = False
            bounds, asset_boxes = _subject_bounds(bpy.context.evaluated_depsgraph_get(), row["subjects"], ids,
                                                  static_assets, shape_envelopes)
        path = output / f"{row['shot']}-{frame:04}.png"
        scene.render.filepath = str(path)
        passes = None
        if with_passes:
            passes = observed_geometry_passes.render(bpy, scene, tree, layers, output, path, row["subjects"],
                                                    ids, divide.outputs[0], row["geometry_passes"])
        elif bpy.ops.render.render(write_still=True) != {"FINISHED"}:
            raise RuntimeError(f"Index pass failed at {frame}")
        records.append({"shot": shot["id"], "frame": frame, "rgb_sha256": row["sha256"],
                        "mask": path.name, "mask_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        **({"subject_bounds_world": bounds, "static_asset_bounds_world": asset_boxes} if pilot else {}),
                        **({"geometry_passes": passes} if passes else {})})
    manifest = {"config_sha256": hashlib.sha256(config_bytes).hexdigest(),
                "frames_sha256": hashlib.sha256(frames_bytes).hexdigest(),
                "worker_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "camera_visible_subset": isolate, "object_ids": ids, "records": records}
    if with_passes:
        manifest["geometry_worker_sha256"] = hashlib.sha256(Path(observed_geometry_passes.__file__).read_bytes()).hexdigest()
    (output / (frames_path.stem + ".index.json")).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (output / "ids.json").write_text(json.dumps(ids, indent=2), encoding="utf-8")


if __name__ == "__main__":
    config, frames, destination, renderer_modules, *isolate = sys.argv[sys.argv.index("--") + 1:]
    sys.path.insert(0, renderer_modules)
    sys.path.insert(1, str(Path(renderer_modules).parent))
    run(Path(config), Path(frames), Path(destination), isolate)
