"""Build a verified scene bundle by invoking the fixed headless Blender script."""
from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path

if __package__:
    from clapperboard import headless, object_continuity, scene_plan, scene_state
    from clapperboard.produce import sha256, write_json
    from clapperboard.storyboard_renderer import source_file, version
else:
    # Blender runs this trusted script by filename from the installed package.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import object_continuity
    import scene_plan
    import scene_state

PLAN = "scene_plan.json"
SCENE = "scene.blend"
STORYBOARD = "storyboard.json"
BUILD = "scene.build.json"


def asset_snapshot(directory, object_id, asset):
    """One physical snapshot per content hash; older builds keep per-object copies."""
    suffix = Path(asset["path"]).suffix.lower()
    checksum = asset.get("sha256")
    if checksum:
        shared = directory / "assets" / ("sha256-" + checksum[:16] + suffix)
        if shared.is_file():
            return shared
        legacy = directory / "assets" / (object_id + suffix)
        if legacy.is_file():
            return legacy
        return shared
    return directory / "assets" / (object_id + suffix)


def validate_glb(path: Path) -> dict:
    """Check the GLB header and reject external geometry or image dependencies."""
    with path.open("rb") as stream:
        header = stream.read(20)
        if len(header) != 20:
            raise ValueError(f"{path.name}: invalid GLB header")
        magic, version_number, byte_length, json_length, chunk_type = struct.unpack("<4sIII4s", header)
        if (magic != b"glTF" or version_number != 2 or byte_length != path.stat().st_size
                or chunk_type != b"JSON" or json_length % 4 or json_length > byte_length - 20):
            raise ValueError(f"{path.name}: invalid GLB header")
        try:
            document = json.loads(stream.read(json_length).decode("utf-8"))
        except ValueError as exc:
            raise ValueError(f"{path.name}: invalid GLB JSON chunk") from exc
    if not isinstance(document, dict):
        raise ValueError(f"{path.name}: invalid GLB JSON chunk")
    for key in ("buffers", "images"):
        entries = document.get(key, [])
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError(f"{path.name}: invalid GLB {key}")
        for entry in entries:
            if "uri" in entry and (not isinstance(entry["uri"], str) or not entry["uri"].startswith("data:")):
                raise ValueError(f"{path.name}: external {key} URI is forbidden in a GLB asset")
    return document


def build(plan: dict, locked: dict, directory: Path, blender: str, work_root: Path | None = None,
          *, pinned_assets: Path | None = None) -> dict:
    scene_plan.validate(plan, locked)
    object_continuity.verify_approvals(plan, work_root or directory)
    prior_assets = json.loads((pinned_assets / BUILD).read_bytes()).get("assets", {}) if pinned_assets else {}
    assets = {}
    staged = {}
    for item in plan["objects"]:
        if "asset" in item:
            asset = item["asset"]
            target = asset_snapshot(directory, item["id"], asset)
            suffix = target.suffix
            if pinned_assets:
                relative = target.relative_to(directory).as_posix()
                for candidate in (relative, f"assets/{item['id']}{suffix}"):
                    try:
                        source = source_file(pinned_assets.resolve(), candidate, suffix)
                        break
                    except (OSError, ValueError):
                        continue
                else:
                    raise ValueError(f"Pinned asset snapshot is missing: {asset['path']}")
            else:
                source = source_file((work_root or directory).resolve(), asset["path"], suffix)
            checksum = sha256(source)
            if asset.get("sha256", checksum) != checksum:
                raise ValueError(f"Asset checksum mismatch: {asset['path']}")
            assets[item["id"]] = {**asset, "sha256": checksum}
            if pinned_assets and assets[item["id"]] != prior_assets.get(item["id"]):
                raise ValueError(f"Pinned asset mismatch: {item['id']}")
            if target not in staged:
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(source, target)
                if sha256(target) != checksum:
                    raise ValueError(f"Asset changed during staging: {asset['path']}")
                if suffix == ".glb":
                    validate_glb(target)
                staged[target] = checksum
            elif staged[target] != checksum:
                raise ValueError(f"Asset checksum collision: {asset['path']}")
    builder = Path(__file__).resolve()
    builder_hash = sha256(builder)
    identity = version(blender)
    write_json(directory / PLAN, plan)
    write_json(directory / STORYBOARD, scene_plan.storyboard(plan))
    result = subprocess.run(
        [blender, "--background", "--factory-startup", "--disable-autoexec",
         "--python-exit-code", "1", "--python", str(builder), "--",
         str((directory / PLAN).resolve()), str((directory / SCENE).resolve())],
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
        errors="replace", timeout=120, **headless.options(),
    )
    scene = directory / SCENE
    if result.returncode or not scene.is_file() or not scene.stat().st_size:
        raise ValueError(f"Blender scene build failed:\n{(result.stdout + result.stderr)[-4000:]}")
    if version(blender) != identity or sha256(builder) != builder_hash:
        raise ValueError("Blender or the scene builder changed during build")
    record = {"schema": "clapperboard-scene-build/1", "blender": identity,
              "builder_sha256": builder_hash, "plan_sha256": scene_plan.checksum(plan),
              "optical_validation": scene_plan.optical_report(plan),
              "files": {name: sha256(directory / name) for name in (PLAN, SCENE, STORYBOARD)}}
    if assets:
        record["assets"] = assets
    if scene_state.is_authored(plan):
        record["world_state_sha256"] = scene_state.authority(plan)
    write_json(directory / BUILD, record)
    return record


def _data_object(bpy, scene, name, data):
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    return obj


def _lighting(bpy, scene, plan):
    from mathutils import Vector

    values = plan["world"]
    world = bpy.data.worlds.new("Plan World")
    scene.world = world
    background = next(node for node in world.node_tree.nodes if node.type == "BACKGROUND")
    background.inputs["Color"].default_value = (*values["bg_rgb"], 1)
    background.inputs["Strength"].default_value = values["bg_strength"]
    if "sun_elevation_deg" in values:
        azimuth, elevation = map(math.radians, (values["sun_azimuth_deg"], values["sun_elevation_deg"]))
        direction = Vector((math.cos(elevation) * math.cos(azimuth),
                            math.cos(elevation) * math.sin(azimuth), math.sin(elevation)))
        sun = _data_object(bpy, scene, "World Sun", bpy.data.lights.new("World Sun", "SUN"))
        sun.data.energy = 2
        sun.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()

    for light in plan["lights"]:
        kind = light["kind"]
        name = "Light:" + light["id"]
        data = bpy.data.lights.new(name, kind)
        obj = _data_object(bpy, scene, name, data)
        obj.location = light["location"]
        data.energy, data.color = light["energy"], light["color_rgb"]
        setup = (plan.get("lighting_design") or {}).get("setup")
        practical = light.get("practical")
        if practical is None:
            practical = not setup or kind in ("POINT", "SPOT")
        obj.visible_glossy = light.get("visible_glossy", practical)
        obj.visible_camera = light.get("visible_camera", practical)
        if not obj.visible_glossy:
            data.specular_factor = 0
        if kind != "POINT":
            obj.rotation_euler = (Vector(light["target"]) - obj.location).to_track_quat("-Z", "Y").to_euler()
        if kind == "AREA":
            data.size = light["size"]
            if "spread_deg" in light:
                data.spread = math.radians(light["spread_deg"])
        elif kind in ("POINT", "SPOT"):
            data.shadow_soft_size = light["size"]
            if "spot_size_deg" in light:
                data.spot_size = math.radians(light["spot_size_deg"])
            if "spot_blend" in light:
                data.spot_blend = light["spot_blend"]
        else:
            data.angle = math.radians(light["size"])

    if fog := values.get("fog"):
        _fog(bpy, plan, fog)
    if color := plan.get("color_script"):
        view = scene.view_settings
        view.view_transform, view.look, view.exposure = "AgX", color["look"], color["exposure_ev"]
        if "white_balance_k" in color:
            view.use_white_balance = True
            view.white_balance_temperature = color["white_balance_k"]


def _fog(bpy, plan, fog):
    # Bound the atmosphere around the stage so distant world light stays finite.
    # Camera-only edits must not change this shared geometry or invalidate other shots.
    extent = max((abs(axis) for item in [*plan["objects"], *plan["lights"]] for axis in item["location"]),
                 default=0)
    bpy.ops.mesh.primitive_cube_add(size=2 * (extent + 20))
    volume = bpy.context.object
    volume.name = "Plan Atmosphere"
    material = bpy.data.materials.new("Plan Atmosphere")
    nodes = material.node_tree.nodes
    nodes.clear()
    scatter = nodes.new("ShaderNodeVolumeScatter")
    scatter.inputs["Density"].default_value = fog["density"]
    scatter.inputs["Anisotropy"].default_value = fog["anisotropy"]
    scatter.inputs["Color"].default_value = (*fog.get("color_rgb", [1, 1, 1]), 1)
    output = nodes.new("ShaderNodeOutputMaterial")
    material.node_tree.links.new(scatter.outputs["Volume"], output.inputs["Volume"])
    volume.data.materials.append(material)


def _load_blend_asset(bpy, filepath, item):
    asset = item["asset"]
    field = "collections" if "collection" in asset else "objects"
    name = asset["collection"] if "collection" in asset else asset["object"]
    with bpy.data.libraries.load(str(filepath.resolve()), link=False) as (source, target):
        if name not in getattr(source, field):
            raise ValueError(f"{asset['path']}: missing {field} entry {name!r}")
        setattr(target, field, [name])
    loaded, = getattr(target, field)
    if loaded is None:
        raise ValueError(f"Unable to append {name!r}")
    if field == "objects":
        collection = bpy.data.collections.new("Asset data:" + item["id"])
        collection.objects.link(loaded)
    else:
        collection = loaded
    return collection


def _load_glb_asset(bpy, filepath, item):
    validate_glb(filepath)
    previous = set(bpy.data.objects)
    if "FINISHED" not in bpy.ops.import_scene.gltf(filepath=str(filepath.resolve()), import_pack_images=True):
        raise ValueError(f"{filepath.name}: Blender could not import GLB")
    imported = [obj for obj in bpy.data.objects if obj not in previous]
    if not any(obj.type == "MESH" and obj.data.polygons for obj in imported):
        raise ValueError(f"{filepath.name}: GLB contains no mesh faces")
    collection = bpy.data.collections.new("Asset data:" + item["id"])
    for obj in imported:
        for parent in list(obj.users_collection):
            parent.objects.unlink(obj)
        collection.objects.link(obj)
    return collection


def _append_asset_collection(bpy, item, directory):
    asset = item["asset"]
    filepath = asset_snapshot(directory, item["id"], asset)
    if filepath.suffix == ".glb":
        collection = _load_glb_asset(bpy, filepath, item)
    else:
        collection = _load_blend_asset(bpy, filepath, item)
    if any(block.library is not None for block in bpy.data.user_map()) or any(
        image.filepath and image.source in {"FILE", "TILED", "SEQUENCE", "MOVIE"}
        and not image.packed_files for image in bpy.data.images
    ):
        raise ValueError(f"{asset['path']}: pack textures and make linked libraries local")
    return collection


def _instance_asset(bpy, scene, item, collection):
    instance = _data_object(bpy, scene, "Asset:" + item["id"], None)
    instance.instance_type, instance.instance_collection = "COLLECTION", collection
    instance.location, instance.scale = item["location"], item["scale"]
    instance.rotation_euler = tuple(map(math.radians, item["rotation_deg"]))
    return instance


def _surface(material, shader, surface):
    for key, socket in (("ior", "IOR"), ("transmission", "Transmission Weight"),
                        ("subsurface", "Subsurface Weight")):
        if key in surface:
            shader.inputs[socket].default_value = surface[key]
    kind = surface.get("bump", "none")
    if kind == "none":
        return
    nodes, links = material.node_tree.nodes, material.node_tree.links
    is_wave = kind in ("water_ripples", "wood")
    texture = nodes.new("ShaderNodeTexWave" if is_wave else "ShaderNodeTexNoise")
    default_scale = 45 if kind == "paper_grain" else (2.4 if kind == "water_ripples" else 6)
    texture.inputs["Scale"].default_value = surface.get("bump_scale", default_scale)
    if is_wave:
        texture.wave_type = "RINGS" if kind == "wood" else "BANDS"
        texture.inputs["Distortion"].default_value = 4 if kind == "water_ripples" else 2
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = surface.get("bump_strength", 0.1)
    bump.inputs["Distance"].default_value = surface.get(
        "bump_distance", 0.005 if kind == "water_ripples" else 0.03)
    if kind == "water_ripples":
        # Two crossed procedural wave trains read as multi-directional ripples even
        # on the very large plane used for water.
        texture.bands_direction = "X"
        second = nodes.new("ShaderNodeTexWave")
        second.wave_type = "BANDS"
        second.bands_direction = "Y"
        second.inputs["Scale"].default_value = float(texture.inputs["Scale"].default_value) * 1.7
        second.inputs["Distortion"].default_value = 3
        total = nodes.new("ShaderNodeMath")
        total.operation = "ADD"
        position = nodes.new("ShaderNodeNewGeometry").outputs["Position"]
        links.new(position, texture.inputs["Vector"])
        links.new(position, second.inputs["Vector"])
        links.new(texture.outputs["Fac"], total.inputs[0])
        links.new(second.outputs["Fac"], total.inputs[1])
        links.new(total.outputs["Value"], bump.inputs["Height"])
    else:
        coordinates = nodes.new("ShaderNodeTexCoord")
        links.new(coordinates.outputs["Generated" if kind == "wood" else "Object"],
                  texture.inputs["Vector"])
        links.new(texture.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], shader.inputs["Normal"])


def _animate(obj, motion, total):
    kind = motion["kind"]
    if kind == "static" or not motion["amplitude"]:
        return
    path, axis = {"bob_float": ("location", 2), "drift": ("location", 0),
                  "sway": ("rotation_euler", 1)}[kind]
    channel = getattr(obj, path)
    base, amplitude = channel[axis], motion["amplitude"]
    if kind == "sway":
        amplitude = math.radians(amplitude)
    period, phase = motion["period_frames"], motion.get("phase", 0)
    frames = list(range(0, total - 1, max(1, period // 12))) + [total - 1]
    for frame in frames:
        channel[axis] = base + amplitude * math.sin(math.tau * (frame / period + phase))
        obj.keyframe_insert(data_path=path, index=axis, frame=frame)
    _easing(obj, "linear")


def _recess_mesh(mesh, recess):
    """An open-front recess in a local unit cube, with the original outer bounds."""
    left, right = recess["x"]
    floor, ceiling = recess["z"]
    back = recess["back_y"]
    vertices = [
        (x, y, z) for y, bounds in (
            (-1, (-1, 1, -1, 1)), (1, (-1, 1, -1, 1)),
            (-1, (left, right, floor, ceiling)), (back, (left, right, floor, ceiling)),
        ) for x, z in ((bounds[0], bounds[2]), (bounds[1], bounds[2]),
                       (bounds[1], bounds[3]), (bounds[0], bounds[3]))
    ]
    faces = [(7, 6, 5, 4), (12, 13, 14, 15)]
    for i in range(4):
        j = (i + 1) % 4
        faces.extend(((i, i + 4, j + 4, j), (i, j, j + 8, i + 8),
                      (i + 8, j + 8, j + 12, i + 12)))
    mesh.clear_geometry()
    mesh.from_pydata(vertices, [], faces)
    mesh.update()


def _geometry(bpy, scene, plan, directory):
    from mathutils import Vector

    materials = {}
    for item in plan["materials"]:
        mat = bpy.data.materials.new(item["id"])
        shader = next(node for node in mat.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
        for name, value in (
            ("Base Color", (*item["base_rgb"], 1)), ("Roughness", item["roughness"]),
            ("Metallic", item["metallic"]), ("Emission Color", (*item["emission_rgb"], 1)),
            ("Emission Strength", item["emission_strength"]),
        ):
            shader.inputs[name].default_value = value
        if "surface" in item:
            _surface(mat, shader, item["surface"])
        materials[item["id"]] = mat

    primitives = {
        "plane": bpy.ops.mesh.primitive_plane_add, "cube": bpy.ops.mesh.primitive_cube_add,
        "uvsphere": bpy.ops.mesh.primitive_uv_sphere_add, "cylinder": bpy.ops.mesh.primitive_cylinder_add,
        "cone": bpy.ops.mesh.primitive_cone_add, "torus": bpy.ops.mesh.primitive_torus_add,
    }
    objects = {}
    appended = {}
    for item in plan["objects"]:
        if "asset" in item:
            key = (item["asset"].get("sha256") or item["id"],
                   item["asset"].get("collection") or item["asset"].get("object"))
            collection = appended.get(key)
            if collection is None or "rig" in item:
                # Rigged props keep an independent copy so their armature state stays separate.
                collection = _append_asset_collection(bpy, item, directory)
                if "rig" not in item:
                    appended[key] = collection
            objects[item["id"]] = _instance_asset(bpy, scene, item, collection)
            if rig := item.get("rig"):
                armatures = [obj for obj in collection.all_objects if obj.type == "ARMATURE" and (
                    obj.name == rig["armature"] or
                    obj.name.rsplit(".", 1)[0] == rig["armature"] and obj.name.rsplit(".", 1)[-1].isdigit())]
                if len(armatures) != 1:
                    raise ValueError(f"{item['id']}: expected one pinned armature {rig['armature']}")
            continue
        primitives[item["primitive"]](location=item["location"],
                                       rotation=tuple(map(math.radians, item["rotation_deg"])))
        obj = bpy.context.object
        obj.name = "Mesh:" + item["id"]
        if "recess" in item:
            _recess_mesh(obj.data, item["recess"])
        obj.scale = item["scale"]
        obj.data.materials.append(materials[item["material_id"]])
        if item.get("ground_snap"):
            bpy.context.view_layer.update()
            obj.location.z -= min((obj.matrix_world @ Vector(corner)).z for corner in obj.bound_box)
        objects[item["id"]] = obj
    bpy.context.view_layer.update()
    for item in plan["objects"]:
        obj = objects[item["id"]]
        if parent := item.get("parent"):
            matrix = obj.matrix_world.copy()
            obj.parent = objects[parent]
            obj.matrix_parent_inverse = obj.parent.matrix_world.inverted()
            obj.matrix_world = matrix
        if physics := item.get("physics"):
            with bpy.context.temp_override(object=obj, active_object=obj):
                bpy.ops.rigidbody.object_add()
            obj.rigid_body.type = "PASSIVE"
            obj.rigid_body.collision_shape = physics["collision"]
            obj.rigid_body.mass = physics["mass_kg"]
    for item in plan["objects"]:
        if "motion" in item:
            _animate(objects[item["id"]], item["motion"], plan["total_frames"])
    protected = {row["id"] for row in plan.get("object_continuity", {}).get("objects", ())}
    material_specs = {row["id"]: row for row in plan["materials"]}
    for item in plan["objects"]:
        identity = item["id"]
        if identity in protected:
            obj = objects[identity]
            obj["clapperboard_asset_version"] = object_continuity.asset_version(item, material_specs)
            obj["clapperboard_base_location"] = list(obj.location)
    return objects


def _easing(owner, mode):
    from bpy_extras.anim_utils import action_get_channelbag_for_slot

    animation = owner.animation_data
    bag = action_get_channelbag_for_slot(animation.action, animation.action_slot)
    for curve in bag.fcurves:
        for key in curve.keyframe_points:
            key.interpolation = "LINEAR" if mode == "linear" else "SINE"
            if mode != "linear":
                key.easing = mode.upper()


def _focus(bpy, scene, objects, camera, shot):
    from mathutils import Vector

    values = shot["dof"]
    dof = camera.data.dof
    dof.use_dof, dof.aperture_fstop = values["enabled"], values["fstop"]
    target = values["focus_target"]
    if "rack_to" not in values:
        if isinstance(target, str):
            dof.focus_object = objects[target]
        else:
            focus = _data_object(bpy, scene, "Focus:" + shot["id"], None)
            focus.location = target
            dof.focus_object = focus
        return
    for frame, point in ((shot["start"], target), (shot["end"] - 1, values["rack_to"])):
        scene.frame_set(frame)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        matrix = camera.evaluated_get(depsgraph).matrix_world
        position = (objects[point].evaluated_get(depsgraph).matrix_world.translation
                    if isinstance(point, str) else Vector(point))
        axis = matrix.to_quaternion() @ Vector((0, 0, -1))
        distance = (position - matrix.translation).dot(axis)
        if distance <= 0:
            raise ValueError(f"{shot['id']}: rack focus target must be in front of the camera")
        dof.focus_distance = distance
        camera.data.keyframe_insert(data_path="dof.focus_distance", frame=frame)


def _handheld(camera, shot, fps, roll):
    import random

    rng = random.Random(shot["id"])
    phases = [rng.uniform(0, math.tau) for _ in range(3)]
    end = shot["end"] - 1
    for frame in range(shot["start"], end + 1):
        seconds = (frame - shot["start"]) / fps
        pitch, yaw, twist = (
            math.radians(amplitude) * math.sin(math.tau * frequency * seconds + phase)
            for amplitude, frequency, phase in zip((0.18, 0.22, 0.12), (1.3, 1.7, 1.1), phases)
        )
        camera.rotation_euler = pitch, yaw, roll + twist
        camera.keyframe_insert(data_path="rotation_euler", frame=frame)
    _easing(camera, "linear")


def _cameras(bpy, scene, shots, objects):
    for shot in shots:
        name = shot["camera_name"]
        camera = _data_object(bpy, scene, name, bpy.data.cameras.new(name))
        target = _data_object(bpy, scene, "Target:" + shot["id"], None)
        framing = shot.get("framing", {})
        movement = shot.get("movement", {})
        handheld = movement.get("type") == "handheld_subtle"
        roll = math.radians(framing.get("roll_deg", 0))
        rig = camera
        camera.data.sensor_fit = "HORIZONTAL"
        if framing:
            dx, dy = framing["screen_offset"]
            camera.data.shift_x = dx
            camera.data.shift_y = -dy * scene.render.resolution_y / scene.render.resolution_x
        if roll or handheld:
            rig = _data_object(bpy, scene, "Camera rig:" + shot["id"], None)
            camera.parent = rig
            camera.rotation_euler.z = roll
        if handheld:
            _handheld(camera, shot, scene.render.fps, roll)
        if "sensor_width_mm" in shot:
            camera.data.sensor_width = shot["sensor_width_mm"]
        if "shutter_angle_deg" in shot:
            camera["clapperboard_shutter_angle"] = shot["shutter_angle_deg"]
        track = rig.constraints.new("TRACK_TO")
        track.track_axis, track.up_axis, track.target = "TRACK_NEGATIVE_Z", "UP_Y", target
        for key in shot["keyframes"]:
            frame = key["frame"]
            rig.location, target.location = key["location"], key["target"]
            camera.data.lens = key.get("lens_mm", shot["lens_mm"])
            rig.keyframe_insert(data_path="location", frame=frame)
            target.keyframe_insert(data_path="location", frame=frame)
            camera.data.keyframe_insert(data_path="lens", frame=frame)
        scene.timeline_markers.new(shot["id"], frame=shot["start"]).camera = camera
        if "dof" in shot:
            _focus(bpy, scene, objects, camera, shot)
        if movement:
            for owner in rig, target, camera.data:
                _easing(owner, movement["easing"])
    scene.camera = scene.timeline_markers[0].camera


def _lens_streaks(bpy, scene, shots):
    if not any(shot.get("lens_streaks") for shot in shots):
        return
    from bpy_extras.anim_utils import action_get_channelbag_for_slot

    tree = bpy.data.node_groups.new("Camera lens response", "CompositorNodeTree")
    tree.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    layers = tree.nodes.new("CompositorNodeRLayers")
    optics = tree.nodes.new("CompositorNodeGlare")
    optics.inputs["Type"].default_value = "Streaks"
    optics.inputs["Streaks"].default_value = 2
    optics.inputs["Iterations"].default_value = 5
    optics.inputs["Fade"].default_value = 0.94
    tree.links.new(layers.outputs["Image"], optics.inputs["Image"])
    tree.links.new(optics.outputs["Image"], tree.nodes.new("NodeGroupOutput").inputs["Image"])
    for shot in shots:
        settings = shot.get("lens_streaks", {})
        values = {"Threshold": settings.get("threshold", 1), "Strength": settings.get("strength", 0),
                  "Streaks Angle": math.radians(settings.get("angle_deg", 0)),
                  "Color Modulation": settings.get("dispersion", 0)}
        for name, value in values.items():
            socket = optics.inputs[name]
            socket.default_value = value
            socket.keyframe_insert(data_path="default_value", frame=shot["start"])
    animation = tree.animation_data
    curves = action_get_channelbag_for_slot(animation.action, animation.action_slot).fcurves
    for curve in curves:
        for key in curve.keyframe_points:
            key.interpolation = "CONSTANT"
    scene.compositing_node_group = tree
    scene.render.use_compositing = True
    scene.render.compositor_device = "CPU"


def build_blend(plan_path: Path, output: Path) -> None:
    import bpy

    plan = scene_plan.validate(json.loads(plan_path.read_text(encoding="utf-8")))
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = plan["engine"]
    scene.render.resolution_x, scene.render.resolution_y = plan["resolution"]
    scene.render.fps, scene.render.resolution_percentage = plan["fps"], 100
    scene.frame_start, scene.frame_end = 0, plan["total_frames"] - 1
    _lighting(bpy, scene, plan)
    objects = _geometry(bpy, scene, plan, plan_path.parent)
    _cameras(bpy, scene, plan["shots"], objects)
    _lens_streaks(bpy, scene, plan["shots"])
    scene.frame_set(0)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(output.resolve()))


if __name__ == "__main__":
    build_blend(*(Path(value) for value in sys.argv[sys.argv.index("--") + 1:]))
