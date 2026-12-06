"""Render deterministic endpoint control frames from a Blender scene plan.

    python -m clapperboard.motion_controls source.blend scene_plan.json SHOT OUTPUT 640 360
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import time

if __package__:
    from clapperboard import object_continuity, scene_state
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import object_continuity
    import scene_state


def object_layers(bpy, scene, identities, directory, *, prefix="pass-", include_depth=True):
    """Export flat binary object indices and metric camera depth from one render."""
    if scene.render.engine != "CYCLES":
        raise ValueError("Blender Object Index masks require Cycles")
    if scene.compositing_node_group is not None:
        raise ValueError("Layer capture requires a scene without an existing compositor")
    layer = bpy.context.view_layer
    layer.use_pass_object_index, layer.use_pass_z = True, include_depth
    # A loaded asset may contain its own pass indices. This capture owns the IDs.
    for obj in bpy.data.objects:
        obj.pass_index = 0
    selected = set()
    for index, identity in enumerate(identities, 1):
        root = scene.objects.get("Mesh:" + identity) or scene.objects.get("Asset:" + identity)
        if root is None:
            raise ValueError(f"No Blender object for {identity}")
        objects = ({root} if root.instance_collection is None
                   else set(root.instance_collection.all_objects))
        objects = {obj for obj in objects if obj.type in {"MESH", "CURVE", "SURFACE", "META", "FONT", "CURVES", "POINTCLOUD", "VOLUME"}}
        if not objects or objects & selected:
            raise ValueError(f"{identity}: no independently addressable geometry for Object Index")
        for obj in objects:
            obj.pass_index = index
        selected.update(objects)

    tree = bpy.data.node_groups.new("Clapperboard Layer Capture", "CompositorNodeTree")
    scene.compositing_node_group = tree
    tree.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    source = tree.nodes.new("CompositorNodeRLayers")
    source.layer = layer.name
    output = tree.nodes.new("NodeGroupOutput")
    tree.links.new(source.outputs["Image"], output.inputs["Image"])

    def save(name, socket, kind):
        node = tree.nodes.new("CompositorNodeOutputFile")
        node.file_output_items.clear()
        node.format.media_type = "IMAGE"
        node.format.file_format = kind
        node.format.color_mode = "BW" if kind == "PNG" else "RGB"
        node.format.color_depth = "8" if kind == "PNG" else "32"
        node.save_as_render = False
        node.directory, node.file_name = str(directory), prefix
        node.file_output_items.new("FLOAT", name)
        tree.links.new(socket, node.inputs[0])
        return directory / f"{prefix}{name}{'.png' if kind == 'PNG' else '.exr'}"

    masks = {}
    for index, identity in enumerate(identities, 1):
        mask = tree.nodes.new("CompositorNodeIDMask")
        mask.inputs["Index"].default_value = index
        mask.inputs["Anti-Alias"].default_value = False
        tree.links.new(source.outputs["Object Index"], mask.inputs["ID value"])
        masks[identity] = save(f"mask-{identity}", mask.outputs["Alpha"], "PNG")
    return masks, save("depth", source.outputs["Depth"], "OPEN_EXR") if include_depth else None


def transmission_masks(bpy, scene, plan, identities, output):
    """Diagnostic only: render indices behind declared transmitting surfaces."""
    transmitting = {mat["id"] for mat in plan["materials"] if mat.get("surface", {}).get("transmission", 0) >= 0.5}
    omitted = sorted(item["id"] for item in plan["objects"] if item.get("material_id") in transmitting)
    if not omitted or not identities:
        return {}, []
    objects = [scene.objects["Mesh:" + identity] for identity in omitted]
    original = scene.compositing_node_group
    scene.compositing_node_group = None
    visibility = [obj.visible_camera for obj in objects]
    try:
        for obj in objects:
            obj.visible_camera = False
        masks, _ = object_layers(bpy, scene, identities, output, prefix="transmission-", include_depth=False)
        if bpy.ops.render.render(write_still=False) != {"FINISHED"}:
            raise RuntimeError("Blender transmission masks failed")
        return masks, omitted
    finally:
        for obj, previous in zip(objects, visibility):
            obj.visible_camera = previous
        scene.compositing_node_group = original


def launch(blender, scene, plan, shot, output, width, height, mode="endpoints", frame_number=None, *, log=None):
    import subprocess
    from clapperboard import headless, visual
    from clapperboard.gpu import gpu_lease

    argv = [str(blender), "--background", "--disable-autoexec", str(scene), "--python-exit-code", "1",
            "--python", str(Path(__file__).resolve()), "--", str(plan), shot, str(output),
            str(width), str(height), mode]
    if frame_number is not None:
        argv.append(str(frame_number))
    options = dict(stdout=log, stderr=subprocess.STDOUT, **headless.blender_options())
    # Only Cycles obeys the CPU setting in render(). EEVEE uses the GPU.
    if visual.load(Path(plan))["engine"] == "CYCLES":
        subprocess.run(argv, check=True, **options)
    else:
        resources = {}
        with gpu_lease("blender", metrics=resources) as lease:
            code = lease.popen([*argv, "--gpu-admitted"], **options).wait()
        if code:
            raise subprocess.CalledProcessError(code, argv)
        receipt = Path(output) / "receipt.json"
        visual.save(receipt, visual.load(receipt) | {"resources": resources})


def project_subject(scene, shot):
    import bpy
    from bpy_extras.object_utils import world_to_camera_view

    name = shot.get("subject_id", "")
    subject = scene.objects.get("Mesh:" + name) or scene.objects.get("Asset:" + name)
    if subject is None:
        return []
    bounds = []
    for frame in range(shot["start"], shot["end"]):
        scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        obj = subject.evaluated_get(graph)
        camera = scene.camera.evaluated_get(graph)
        if obj.type == "MESH":
            points = [world_to_camera_view(scene, camera, obj.matrix_world @ vertex.co)
                      for vertex in obj.data.vertices]
        else:
            points = []
            for instance in graph.object_instances:
                if instance.parent == obj and instance.object.type == "MESH":
                    points.extend(world_to_camera_view(scene, camera, instance.matrix_world @ vertex.co)
                                  for vertex in instance.object.data.vertices)
        if not points or min(point.z for point in points) <= 0:
            return []
        bounds.append([min(p.x for p in points), 1 - max(p.y for p in points),
                       max(p.x for p in points), 1 - min(p.y for p in points)])
    return bounds


def render(plan_path, shot_id, output, width, height, mode="endpoints", frame_number=None, extra_protected="", *,
           gpu_admitted=False):
    import bpy

    raw = plan_path.read_bytes()
    plan = json.loads(raw.decode("utf-8-sig"))
    matches = [shot for shot in plan["shots"] if shot["id"] == shot_id]
    if len(matches) != 1 or matches[0]["end"] - matches[0]["start"] < 2:
        raise ValueError("Endpoint controls require one shot with at least two frames")
    if not bpy.data.filepath or min(width, height) < 1:
        raise ValueError("Open the source blend and specify positive dimensions")
    shot = matches[0]
    scene = bpy.context.scene
    if scene.render.engine != plan["engine"]:
        raise ValueError("Blend render engine differs from the scene plan")
    if scene.render.engine != "CYCLES" and not gpu_admitted:
        raise ValueError("GPU controls require the project launcher: python -m clapperboard.motion_controls")
    marker = scene.timeline_markers[shot_id]
    if marker.camera is None or marker.camera.name != shot["camera_name"] or marker.frame != shot["start"]:
        raise ValueError("Blend camera marker does not match the shot plan")
    blend = Path(bpy.data.filepath).resolve()
    output.mkdir(parents=True)
    scene.camera = marker.camera
    scene.timeline_markers.clear()
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 48
    scene.cycles.seed = 1701
    scene.cycles.use_animated_seed = False
    scene.cycles.use_denoising = True
    scene.render.use_motion_blur = False
    started = time.monotonic()
    receipt = {"purpose": "CONTROL_VISUAL", "shot": shot_id, "seed": 1701,
               "scene_plan": {"path": str(plan_path.resolve()), "sha256": hashlib.sha256(raw).hexdigest()},
               "scene": {"path": str(blend), "sha256": hashlib.sha256(blend.read_bytes()).hexdigest()},
               "outputs": {}}
    receipt["subject_bounds"] = project_subject(scene, shot)
    positions = {"start": shot["start"], "mid": (shot["start"] + shot["end"] - 1) // 2,
                 "end": shot["end"] - 1}
    if mode == "layers":
        frame = int(frame_number) if frame_number is not None else positions["mid"]
        if not shot["start"] <= frame < shot["end"]:
            raise ValueError("Layer frame is outside the selected shot")
        positions["layers"] = frame
        strategy = shot.get("production_strategy", {"allow": []})
        protected = scene_state.persistent_ids(plan, filter(None, extra_protected.split(",")))
        identities = scene_state.required_masks(strategy, protected)
        masks, depth = object_layers(bpy, scene, identities, output.resolve())
        receipt.update(world_state_sha256=scene_state.authority(plan), dimensions=[width, height],
                       production_strategy=shot.get("production_strategy"), protected_objects=protected)
    for label in {"endpoints": ("start", "end"), "mid": ("mid",), "layers": ("layers",)}[mode]:
        frame = positions[label]
        scene.frame_set(frame)
        object_continuity.apply_frame(scene, object_continuity.for_shot(plan), frame)
        evaluated = scene.camera.evaluated_get(bpy.context.evaluated_depsgraph_get())
        path = output / f"control-{label}.png"
        scene.render.filepath = str(path.resolve())
        if bpy.ops.render.render(write_still=True) != {"FINISHED"}:
            raise RuntimeError(f"Endpoint control failed at frame {frame}")
        receipt["outputs"][label] = {"frame": frame, "camera": list(evaluated.matrix_world.translation),
                                      "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    if mode == "layers":
        def describe(path):
            return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

        receipt["layers"] = {"masks": {identity: describe(path) for identity, path in masks.items()},
                             "depth": describe(depth) | {"units": "meters", "meaning": "camera-ray distance"}}
        behind, omitted = transmission_masks(bpy, scene, plan, identities, output.resolve())
        if behind:
            receipt["layers"]["transmission"] = {
                "masks": {identity: describe(path) for identity, path in behind.items()}, "omitted_surfaces": omitted,
                "usage": "QC_ONLY",
            }
    receipt["elapsed_seconds"] = round(time.monotonic() - started, 2)
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if __package__:
        import argparse
        from clapperboard.tool_paths import blender_path

        parser = argparse.ArgumentParser(description=__doc__)
        for name in ("scene", "plan", "shot", "output"):
            parser.add_argument(name)
        for name in ("width", "height"):
            parser.add_argument(name, type=int)
        parser.add_argument("mode", choices=("endpoints", "mid", "layers"), default="endpoints", nargs="?")
        parser.add_argument("frame_number", type=int, nargs="?")
        launch(blender_path(), **vars(parser.parse_args()))
    else:
        plan, shot, output, width, height, *options = sys.argv[sys.argv.index("--") + 1:]
        admitted = options[-1:] == ["--gpu-admitted"]
        render(Path(plan), shot, Path(output), int(width), int(height),
               *(options[:-1] if admitted else options), gpu_admitted=admitted)
