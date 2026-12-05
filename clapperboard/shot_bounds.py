"""Certify an imported asset's world AABB over a shot without rendering extra images."""
import hashlib
import itertools
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def _translation_knots(obj, start, end):
    from bpy_extras.anim_utils import action_get_channelbag_for_slot

    anim = obj.animation_data
    if not anim:
        return set()
    action = anim.action
    if (anim.drivers or anim.nla_tracks or not action or not anim.action_slot
            or len(action.layers) != 1 or len(action.layers[0].strips) != 1):
        raise ValueError(f"{obj.name}: unsupported animation stack for a swept box")
    bag = action_get_channelbag_for_slot(action, anim.action_slot)
    if bag is None:
        raise ValueError(f"{obj.name}: missing bound animation channel bag")
    knots = set()
    for curve in bag.fcurves:
        # Include hidden geometry in the enclosure. Visibility can never enlarge it.
        if curve.data_path == "hide_render":
            continue
        if (curve.data_path != "location" or curve.modifiers or curve.sampled_points
                or curve.extrapolation != "CONSTANT" or not curve.keyframe_points
                or any(k.interpolation != "LINEAR" for k in curve.keyframe_points)):
            raise ValueError(f"{obj.name}: unsupported spatial curve {curve.data_path}")
        knots.update(k.co.x for k in curve.keyframe_points if start < k.co.x < end)
    return knots


def _asset_members(root):
    """Keep each collection instance and its offset, even when it shares mesh data."""
    def walk(objects, path, ancestors):
        members = set(objects)
        for obj in sorted(members, key=lambda item: item.name):
            if obj.parent and (obj.parent not in members or obj.parent_type != "OBJECT"):
                raise ValueError(f"{obj.name}: unsupported external or deforming parent")
            yield obj, path
            if obj.instance_type == "COLLECTION":
                coll = obj.instance_collection
                if not coll or coll in ancestors or coll.hide_viewport or getattr(coll, "animation_data", None):
                    raise ValueError(f"{obj.name}: invalid collection instance")
                yield from walk(coll.all_objects, (*path, obj), ancestors | {coll})
            elif obj.instance_type != "NONE":
                raise ValueError(f"{obj.name}: unsupported geometry instancer")

    return list(walk([root, *root.children_recursive], (), set()))


def shot_enclosures(scene, sources, start, end, contract):
    """Union native enclosures at every rendered frame and every subframe translation knot.

    With fixed rotations/scales and linear translations, every world corner is affine
    between knots, including nested instances. Stepped continuity is checked on both
    sides of each event. Lights add no solid geometry. Unsupported motion fails closed.
    """
    import bpy
    from mathutils import Matrix, Vector
    from clapperboard import object_continuity, observed_index_pass

    if bpy.app.handlers.frame_change_pre or bpy.app.handlers.frame_change_post:
        raise ValueError("Frame handlers prevent deterministic asset bounds")
    if not sources or end < start:
        raise ValueError("Invalid shot or asset selection")
    # F-curve keys live on Blender's evaluated timeline; camera cuts use output frames.
    # A scene action or driver can alter that mapping during evaluation.
    if scene.animation_data:
        raise ValueError("Animated scene settings prevent a fixed time mapping")
    ratio = scene.render.frame_map_old / scene.render.frame_map_new
    times = set(range(start, end + 1))
    native_knots = {}
    meshes = {}
    checked = {}
    for name in sources:
        root = scene.objects.get("Asset:" + name)
        if root is None:
            raise ValueError(f"Missing imported asset {name}")
        meshes[name] = []
        for obj, path in _asset_members(root):
            if obj not in checked:
                if (obj.type not in {"EMPTY", "LIGHT", "MESH"} or obj.constraints or obj.rigid_body
                        or obj.hide_viewport or obj.particle_systems or any(m.type != "SOLIDIFY" or m.show_viewport != m.show_render
                                                       for m in obj.modifiers)):
                    raise ValueError(f"{obj.name}: unsupported evaluated geometry")
                for knot in _translation_knots(obj, start * ratio, end * ratio):
                    output_time = knot / ratio
                    native_knots[output_time] = knot
                    times.add(output_time)
                corners = None
                if obj.type == "MESH":
                    if obj.data.animation_data or not len(obj.data.vertices):
                        raise ValueError(f"{obj.name}: animated or empty mesh data")
                    if any(m.material and m.material.node_tree and any(
                            n.type == "OUTPUT_MATERIAL" and n.inputs["Displacement"].is_linked
                            for n in m.material.node_tree.nodes) for m in obj.material_slots):
                        raise ValueError(f"{obj.name}: render displacement needs an envelope")
                    if obj.data.shape_keys:
                        corners = observed_index_pass._linear_shape_envelope(obj.data)
                        if obj.modifiers or not corners:
                            raise ValueError(f"{obj.name}: unbounded mesh deformation")
                checked[obj] = corners
            if obj.type == "MESH":
                meshes[name].append((obj, path, checked[obj]))
        if not meshes[name]:
            raise ValueError(f"{name}: no solid geometry for camera clearance")

    changes = {event["frame"] for item in contract.values() for event in item["changes"]}
    lows = {name: [math.inf] * 3 for name in meshes}
    highs = {name: [-math.inf] * 3 for name in meshes}
    for t in sorted(times):
        frame = math.floor(t)
        scene.frame_set(frame, subframe=t-frame)
        if t in native_knots and scene.frame_current_final != native_knots[t]:
            raise ValueError("Subframe translation knot cannot be evaluated exactly")
        states = (frame-1, frame) if t == frame and frame in changes and frame > start else (frame,)
        for state in states:
            if contract:
                object_continuity.apply_frame(scene, contract, state)
            graph = bpy.context.evaluated_depsgraph_get()
            for name, members in meshes.items():
                for obj, path, envelope in members:
                    transform = Matrix.Identity(4)
                    for instance in path:
                        transform @= instance.evaluated_get(graph).matrix_world
                        transform @= Matrix.Translation(-instance.instance_collection.instance_offset)
                    evaluated = obj.evaluated_get(graph)
                    transform @= evaluated.matrix_world
                    corners = envelope or evaluated.bound_box
                    if not envelope and all(tuple(p) == (-1., -1., -1.) for p in corners):
                        raise ValueError(f"{obj.name}: evaluated mesh bounds unavailable")
                    for corner in corners:
                        point = transform @ Vector(corner)
                        for axis, value in enumerate(point):
                            if not math.isfinite(value):
                                raise ValueError(f"{obj.name}: nonfinite evaluated geometry")
                            lows[name][axis] = min(lows[name][axis], value)
                            highs[name][axis] = max(highs[name][axis], value)
    return {name: [lows[name], highs[name]] for name in meshes}


def measure(run, source, shot, names, blender, *, cached_only):
    from clapperboard import headless, storyboard_renderer, work
    from clapperboard.pilot_observed import MissingObservation
    from clapperboard.produce import ProduceError, digest, sha256

    if Path(blender).resolve() != Path(source["blender"]["path"]).resolve():
        raise ProduceError("Full-shot bounds require the pinned Blender binary")
    worker = Path(__file__).resolve()
    start, end = shot["start_frame"], shot["end_frame"]
    request = {"source": source, "shot": shot["id"], "frames": [start, end], "assets": sorted(names),
               "worker_sha256": sha256(worker), "index_worker_sha256": sha256(worker.with_name("observed_index_pass.py")),
               "continuity_worker_sha256": sha256(worker.with_name("object_continuity.py"))}
    key = digest(request)
    root = work.external_path(run, "review/asset-bounds")
    final = work.external_path(root, key)

    def verified(directory):
        raw = (directory / "receipt.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != (directory / "receipt.sha256").read_text("utf-8").strip():
            raise ProduceError("Shot bounds receipt changed")
        data = json.loads(raw)
        if data["request"] != request or set(data["boxes"]) != set(names):
            raise ProduceError("Shot bounds inputs or asset selection changed")
        for box in data["boxes"].values():
            if (not isinstance(box, list) or len(box) != 2 or any(len(p) != 3 for p in box)
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in itertools.chain(*box))
                    or any(lo > hi for lo, hi in zip(*box))):
                raise ProduceError("Invalid shot-wide geometry enclosure")
        return {name: {"shot": shot["id"], "frames": [start, end], "bbox_world": box}
                for name, box in data["boxes"].items()}

    storyboard_renderer.verify_inputs(source)
    if final.exists():
        return verified(final)
    if cached_only:
        raise MissingObservation("Full-shot asset geometry is missing for this source")
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / "result"
        stage.mkdir()
        inputs = Path(tmp) / "request.json"
        inputs.write_text(json.dumps(request), encoding="utf-8")
        command = headless.command([blender, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                                    "--python", str(worker), "--", str(inputs), str(stage)], blender=blender)
        result = subprocess.run(command, capture_output=True, env=headless.environment(), **headless.options())
        if result.returncode:
            raise ProduceError("Full-shot asset geometry failed: " + (result.stdout + result.stderr).decode("utf-8", "replace")[-1500:])
        storyboard_renderer.verify_inputs(source)
        verified(stage)
        try:
            stage.rename(final)
        except OSError:
            if not final.exists():
                raise
        return verified(final)


if __name__ == "__main__":
    import bpy
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from clapperboard import storyboard_renderer
    inp, output = map(Path, sys.argv[sys.argv.index("--") + 1:])
    request = json.loads(inp.read_bytes())
    source = request["source"]
    storyboard_renderer.verify_inputs(source)
    bpy.ops.wm.open_mainfile(filepath=source["scene"]["path"], use_scripts=False)
    boxes = shot_enclosures(bpy.context.scene, request["assets"], *request["frames"], source.get("object_continuity", {}))
    raw = json.dumps({"request": request, "boxes": boxes}, sort_keys=True).encode("utf-8")
    (output / "receipt.json").write_bytes(raw)
    (output / "receipt.sha256").write_text(hashlib.sha256(raw).hexdigest(), encoding="utf-8")
