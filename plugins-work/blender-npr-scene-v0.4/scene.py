"""Build a real three-shot NPR shop scene and render it (Blender 5.3).

Run: blender --background --factory-startup --python scene.py -- <out_dir> <result_json>
Env: LS5_SHOTS (comma list) limits which shots to render.
     LS5_SCENE_FRAMES ("1:342,2:330") sets the frames to render per scene shot; the
     adapter fills it from the host request. Pages absent from the map use the authored
     96-frame performance and are byte-identical to 0.3.0.
     LS5_RENDER_AA (Workbench render AA enum, from validated settings.samples).

v0.4 renders every scene shot for the host-requested duration instead of always 96
frames (4 s at 24 fps).  A new-work shot is ~13-14 s (330-342 frames), so 0.3.0's fixed
96 frames left most of the shot to ffmpeg tpad frame cloning - the measured freeze ratio
of 0.79 in quality-20261130-0143.  0.4.0 re-times the authored beats onto the requested
length and adds deterministic quasi-periodic secondary motion (body sway, arm idle,
clock/sign life) so no part of the shot is a still image; the adapter no longer pads a
normal shot.  A 96-frame request still takes the exact 0.3.0 code path.

v0.3 reads <out_dir>/creative.json (written by adapter.py from params.creative, stage
CLIPS).  Only existing scene primitives are driven:
    camera.lens                      <- NNmm in the camera field
    camera keyframes (start/end)     <- locked / push / pull / pan-left / pan-right
    protagonist entry/exit keyframes <- from-left / from-right / delayed / exit-*
    arm rotation amplitude           <- subtle / exaggerated performance
Without creative.json every value is the 0.3.0 factory constant, so a 96-frame factory
render is unchanged.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))

import motion  # noqa: E402  (pure timing helpers, importable without bpy in tests)

FPS = motion.FPS
WIDTH, HEIGHT = 540, 960
SHOT_FRAMES = motion.AUTHORED_FRAMES
CHARACTER_Y = {"child": 0.35, "shopkeeper": 0.62}
FACTORY_LENS = 42.0
# factory start/end camera locations and fixed look-at target (0.2.0 values)
CAMERA_FACTORY = {
    1: ((-1.65, -2.15, 1.05), (-1.30, -1.70, 1.12), (-0.05, 1.15, 1.28)),
    2: ((-1.60, -1.85, 1.05), (-1.25, -1.55, 1.10), (-0.25, 0.85, 1.02)),
    3: ((-1.70, -2.00, 1.00), (-1.25, -1.60, 1.10), (0.05, 1.10, 1.10)),
}
# the shot's protagonist: (character, factory start x, factory end x)
MAIN_ACTOR = {1: ("child", -0.95, -0.72), 2: ("shopkeeper", -1.55, -0.70),
              3: ("child", -0.85, -0.60)}
ENTRY_DIRECTIONS = {"from-left": -1.0, "from-right": 1.0, "delayed": 1.0}
ENTRY_FRAME = {"from-left": 20, "from-right": 20, "delayed": 40}
EXIT_DIRECTIONS = {"exit-left": -1.2, "exit-right": 1.2}
BASE_ROOT_X = {"child": -0.55, "shopkeeper": -1.25}
BASE_ARM = {"child": (0.0, 0.0, -0.6), "shopkeeper": (0.0, 0.0, -0.4)}


def scene_total(shot):
    """Frames to render for this scene shot (host hint, authored 96 when absent)."""
    return motion.scene_frames(os.environ.get("LS5_SCENE_FRAMES")).get(shot, SHOT_FRAMES)


def load_creative(out_dir):
    """Read the adapter's per-scene-shot look; absent/broken data means factory."""
    path = Path(out_dir) / "creative.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("scene_shots") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return {}
    looks = {}
    for key, value in rows.items():
        try:
            shot = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict) and isinstance(value.get("look"), dict):
            looks[shot] = value["look"]
    return looks


def material(name, color):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*color, 1.0)
    return mat


def link(obj):
    bpy.context.collection.objects.link(obj)
    return obj


def box(name, size, loc, mat, rot=(0.0, 0.0, 0.0), parent=None, bevel=0.0):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc, rotation=rot)
    obj = bpy.context.object
    obj.name = name
    obj.scale = size
    if parent is not None:
        obj.parent = parent
    if mat is not None:
        obj.data.materials.append(mat)
    if bevel:
        mod = obj.modifiers.new("bevel", "BEVEL")
        mod.width = bevel
        mod.segments = 3
    return obj


def cylinder(name, radius, depth, loc, mat, rot=(0.0, 0.0, 0.0), vertices=48, parent=None):
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices, radius=radius, depth=depth, location=loc, rotation=rot)
    obj = bpy.context.object
    obj.name = name
    if parent is not None:
        obj.parent = parent
    if mat is not None:
        obj.data.materials.append(mat)
    bpy.ops.object.shade_smooth()
    return obj


def sphere(name, radius, loc, mat, parent=None, scale=(1.0, 1.0, 1.0)):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=radius, location=loc)
    obj = bpy.context.object
    obj.name = name
    obj.scale = scale
    if parent is not None:
        obj.parent = parent
    if mat is not None:
        obj.data.materials.append(mat)
    bpy.ops.object.shade_smooth()
    return obj


def build_set(mats):
    floor = box("floor", (3.2, 3.2, 0.06), (0.0, 0.6, -0.03), mats["wood"])
    back = box("backwall", (3.2, 0.08, 2.6), (0.0, 2.45, 1.3), mats["wall"])
    side = box("sidewall", (0.08, 2.6, 2.6), (-1.0, 1.1, 1.3), mats["wall_cool"])
    counter = box("counter", (2.2, 0.7, 1.0), (-0.1, 0.85, 0.5), mats["counter"], bevel=0.02)
    top = box("counter_top", (2.3, 0.8, 0.06), (-0.1, 0.85, 1.03), mats["counter_light"])
    shelf = box("shelf", (1.0, 0.28, 0.05), (0.50, 2.3, 1.12), mats["wood"])
    for index, x in enumerate((0.18, 0.50, 0.82)):
        cylinder("jar-%d" % index, 0.07, 0.18, (x, 2.28, 1.24), mats["glass"], vertices=24)
    clock = cylinder("clock_body", 0.42, 0.08, (0.70, 2.38, 1.62), mats["clock"], rot=(math.pi / 2, 0.0, 0.0))
    face = cylinder("clock_face", 0.37, 0.02, (0.70, 2.33, 1.62), mats["clock_face"], rot=(math.pi / 2, 0.0, 0.0))
    hour = box("clock_hour", (0.02, 0.012, 0.20), (0.70, 2.31, 1.62), mats["clock_hand"])
    minute = box("clock_minute", (0.014, 0.012, 0.28), (0.70, 2.30, 1.62), mats["clock_hand"])
    second = box("clock_second", (0.006, 0.010, 0.30), (0.70, 2.29, 1.62), mats["clock_second"])
    for hand in (hour, minute, second):
        hand.location.z += 0.14
    window = box("window", (0.9, 0.05, 1.1), (-0.55, 2.4, 1.65), mats["night"])
    frame = box("window_frame", (1.0, 0.03, 0.06), (-0.55, 2.36, 2.2), mats["wood"])
    sign = box("sign", (0.34, 0.015, 0.22), (-0.75, 0.72, 1.18), mats["sign"], rot=(math.pi / 2, 0.0, 0.0))
    lamp = sphere("lamp", 0.12, (0.0, 0.9, 2.35), mats["lamp"])
    return {"clock": clock, "hour": hour, "minute": minute, "second": second, "sign": sign}


def build_shopkeeper(mats, x=-1.25):
    root = bpy.data.objects.new("shopkeeper", None)
    link(root)
    root.location = (x, CHARACTER_Y["shopkeeper"], 0.0)
    box("shopkeeper_body", (0.5, 0.32, 0.78), (0, 0, 0.86), mats["apron"], parent=root, bevel=0.05)
    sphere("shopkeeper_head", 0.19, (0, 0, 1.45), mats["skin"], parent=root, scale=(1.0, 0.95, 1.1))
    box("shopkeeper_hair", (0.34, 0.30, 0.12), (0, 0.02, 1.60), mats["hair_grey"], parent=root, bevel=0.04)
    arm = box("shopkeeper_arm", (0.11, 0.11, 0.46), (0.30, 0, 1.02), mats["apron"], parent=root, rot=(0, 0, -0.4))
    return {"root": root, "arm": arm}


def build_child(mats, x=-0.55):
    root = bpy.data.objects.new("child", None)
    link(root)
    root.location = (x, CHARACTER_Y["child"], 0.0)
    box("child_body", (0.36, 0.24, 0.58), (0, 0, 0.66), mats["jacket"], parent=root, bevel=0.05)
    sphere("child_head", 0.155, (0, 0, 1.10), mats["skin"], parent=root, scale=(1.0, 0.95, 1.05))
    box("child_hair", (0.30, 0.26, 0.10), (0, 0.02, 1.22), mats["hair_dark"], parent=root, bevel=0.04)
    arm = box("child_arm", (0.08, 0.08, 0.36), (0.22, 0, 0.80), mats["jacket"], parent=root, rot=(0, 0, -0.6))
    return {"root": root, "arm": arm}


def camera_path(start, end, move):
    """Apply one documented camera move token onto the factory start->end path."""
    if not move:
        return start, end
    if move == "locked":
        return start, start
    delta = (end[0] - start[0], end[1] - start[1], end[2] - start[2])
    if move == "push":
        return start, (start[0] + delta[0] * 2.0, start[1] + delta[1] * 2.0,
                       start[2] + delta[2] * 2.0)
    if move == "pull":
        return start, (start[0] - delta[0], start[1] - delta[1], start[2] - delta[2])
    if move == "pan-left":
        return start, (end[0] - 0.6, end[1], end[2])
    if move == "pan-right":
        return start, (end[0] + 0.6, end[1], end[2])
    return start, end


def camera_for(shot, look, total):
    look = look or {}
    lens = look.get("lens_mm")
    move = look.get("camera") if isinstance(look.get("camera"), str) else None
    factory_start, factory_end, target_loc = CAMERA_FACTORY[shot]
    start, end = camera_path(factory_start, factory_end, move)
    cam_data = bpy.data.cameras.new("camera")
    cam_data.lens = float(lens) if isinstance(lens, int) and 8 <= lens <= 300 else FACTORY_LENS
    cam = bpy.data.objects.new("camera", cam_data)
    link(cam)
    target = bpy.data.objects.new("target", None)
    link(target)
    constraint = cam.constraints.new("TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"
    bpy.context.scene.camera = cam
    target.location = target_loc
    cam.location = start
    cam.keyframe_insert("location", frame=1)
    cam.location = end
    cam.keyframe_insert("location", frame=max(2, int(total)))
    info = {"lens_mm": round(cam_data.lens, 3),
            "camera_move": move,
            "camera_start": [round(value, 4) for value in start],
            "camera_end": [round(value, 4) for value in end],
            "target": [round(value, 4) for value in target_loc]}
    return cam, target, info


def apply_entry_exit(shot, chars, look):
    """Drive the protagonist's entry/exit timing with extra root location keys."""
    if not look:
        return {"entry": None, "exit": None}
    actor_name, start_x, end_x = MAIN_ACTOR[shot]
    root = chars[actor_name]["root"]
    y = CHARACTER_Y[actor_name]
    entry = look.get("entry") if isinstance(look.get("entry"), str) else None
    exit_token = look.get("exit") if isinstance(look.get("exit"), str) else None
    applied = {"entry": None, "exit": None}
    if entry in ENTRY_DIRECTIONS:
        root.location = (start_x + ENTRY_DIRECTIONS[entry], y, 0.0)
        root.keyframe_insert("location", frame=1)
        root.location = (start_x, y, 0.0)
        root.keyframe_insert("location", frame=ENTRY_FRAME[entry])
        applied["entry"] = entry
    if exit_token in EXIT_DIRECTIONS:
        root.location = (end_x, y, 0.0)
        root.keyframe_insert("location", frame=70)
        root.location = (end_x + EXIT_DIRECTIONS[exit_token], y, 0.0)
        root.keyframe_insert("location", frame=SHOT_FRAMES)
        applied["exit"] = exit_token
    return applied


def _animate_authored(shot, parts, chars, look):
    """The exact 0.3.0 96-frame performance (kept for short/legacy requests)."""
    gesture = look.get("performance_scale") if isinstance(look.get("performance_scale"), (int, float)) else 1.0

    def scaled(rotation):
        return (rotation[0] * gesture, rotation[1] * gesture, rotation[2] * gesture)

    child, keeper = chars["child"], chars["shopkeeper"]
    if shot == 1:
        child["root"].location.x = -0.95
        child["root"].rotation_euler = (0.0, 0.0, 0.15)
        child["root"].keyframe_insert("location", frame=1)
        child["root"].location.x = -0.80
        child["root"].keyframe_insert("location", frame=48)
        child["root"].location.z = 0.06
        child["root"].keyframe_insert("location", frame=56)
        child["root"].location.z = 0.0
        child["root"].keyframe_insert("location", frame=78)
        child["root"].location.x = -0.72
        child["root"].keyframe_insert("location", frame=SHOT_FRAMES)
        child["arm"].rotation_euler = scaled((0.0, 0.0, -0.6))
        child["arm"].keyframe_insert("rotation_euler", frame=1)
        child["arm"].rotation_euler = scaled((0.0, -1.1, -0.9))
        child["arm"].keyframe_insert("rotation_euler", frame=60)
        keeper["root"].location.x = -1.6
        keeper["root"].keyframe_insert("location", frame=1)
    elif shot == 2:
        keeper["root"].location.x = -1.55
        keeper["root"].keyframe_insert("location", frame=1)
        keeper["root"].location.x = -0.70
        keeper["root"].keyframe_insert("location", frame=34)
        keeper["arm"].rotation_euler = scaled((0.0, 0.0, -0.4))
        keeper["arm"].keyframe_insert("rotation_euler", frame=1)
        keeper["arm"].rotation_euler = scaled((-1.2, 0.0, -1.3))
        keeper["arm"].keyframe_insert("rotation_euler", frame=30)
        keeper["arm"].rotation_euler = scaled((-1.6, 0.0, -1.5))
        keeper["arm"].keyframe_insert("rotation_euler", frame=40)
        parts["sign"].rotation_euler = (math.pi / 2, 0.0, 0.0)
        parts["sign"].keyframe_insert("rotation_euler", frame=1)
        parts["sign"].rotation_euler = (math.pi / 2, math.pi, 0.0)
        parts["sign"].keyframe_insert("rotation_euler", frame=34)
        parts["sign"].keyframe_insert("rotation_euler", frame=46)
    else:
        child["root"].location.x = -0.85
        child["root"].keyframe_insert("location", frame=1)
        child["root"].location.x = -0.60
        child["root"].keyframe_insert("location", frame=30)
        child["arm"].rotation_euler = scaled((0.0, 0.0, -0.6))
        child["arm"].keyframe_insert("rotation_euler", frame=1)
        child["arm"].rotation_euler = scaled((-1.9, 0.0, -0.9))
        child["arm"].keyframe_insert("rotation_euler", frame=34)
        child["arm"].keyframe_insert("rotation_euler", frame=54)
        child["arm"].rotation_euler = scaled((-1.4, 0.0, -1.2))
        child["arm"].keyframe_insert("rotation_euler", frame=72)
        parts["sign"].location.y = 0.72
        parts["sign"].keyframe_insert("location", frame=58)
        parts["sign"].location.y = 0.30
        parts["sign"].keyframe_insert("location", frame=92)
        parts["second"].rotation_euler = (math.pi / 2, 0.0, 0.0)
        parts["second"].keyframe_insert("rotation_euler", frame=1)
        parts["second"].rotation_euler = (math.pi / 2, 0.0, -math.pi * 1.2)
        parts["second"].keyframe_insert("rotation_euler", frame=SHOT_FRAMES)
    applied = apply_entry_exit(shot, chars, look)
    return {"performance_scale": gesture, "entry": applied["entry"], "exit": applied["exit"]}


def _piecewise(points, default):
    if points:
        return motion.Piecewise(points)
    return motion.Piecewise([(1.0, float(default)), (float(SHOT_FRAMES), float(default))])


def _triple(points, default):
    """Three piecewise axis paths from [(authored_frame, (x, y, z)), ...]."""
    if not points:
        return tuple(_piecewise([], default[index]) for index in range(3))
    return tuple(_piecewise([(frame, value[index]) for frame, value in points], default[index])
                 for index in range(3))


def _eval_triple(paths, frame):
    """Evaluate three axis paths at one authored-frame time."""
    return tuple(path(frame) for path in paths)


def _beat_pose(shot):
    """Authored 0.3.0 beats of one scene shot as 96-frame-unit control paths."""
    if shot == 1:
        return {
            "child": {
                "x": [(1, -0.95), (48, -0.80), (96, -0.72)],
                "z": [(1, 0.0), (48, 0.0), (56, 0.06), (78, 0.0), (96, 0.0)],
                "rot": [(1, (0.0, 0.0, 0.15)), (96, (0.0, 0.0, 0.15))],
                "arm": [(1, (0.0, 0.0, -0.6)), (60, (0.0, -1.1, -0.9)),
                        (96, (0.0, -0.45, -0.75))],
            },
        }
    if shot == 2:
        return {
            "child": {"x": [(1, -1.6), (96, -1.6)]},
            "shopkeeper": {
                "x": [(1, -1.15), (34, -0.70), (96, -0.70)],
                "arm": [(1, (0.0, 0.0, -0.4)), (30, (-1.2, 0.0, -1.3)),
                        (40, (-1.6, 0.0, -1.5)), (96, (-0.35, 0.0, -0.55))],
            },
            "sign": {"rot": [(1, (math.pi / 2, 0.0, 0.0)),
                             (34, (math.pi / 2, math.pi, 0.0)),
                             (96, (math.pi / 2, math.pi, 0.0))]},
        }
    return {
        "child": {
            "x": [(1, -0.85), (30, -0.60), (96, -0.60)],
            "arm": [(1, (0.0, 0.0, -0.6)), (34, (-1.9, 0.0, -0.9)),
                    (54, (-1.9, 0.0, -0.9)), (72, (-1.4, 0.0, -1.2)),
                    (96, (-0.3, 0.0, -0.6))],
        },
        "sign": {"loc_y": [(1, 0.72), (58, 0.72), (92, 0.30), (96, 0.30)]},
        "second": {"rot": [(1, (math.pi / 2, 0.0, 0.0)),
                           (96, (math.pi / 2, 0.0, -math.pi * 1.2))]},
    }


def _shot_q(frame, total):
    """Total-frame time -> authored 96-frame time (linear, endpoints exact)."""
    if total <= 1:
        return 1.0
    return 1.0 + (float(frame) - 1.0) * (SHOT_FRAMES - 1.0) / (total - 1.0)


def _animate_timed(shot, parts, chars, look, total):
    """Full-duration performance: authored beats re-timed + continuous secondary motion."""
    gesture = look.get("performance_scale")
    if isinstance(gesture, bool) or not isinstance(gesture, (int, float)):
        gesture = 1.0
    beat = _beat_pose(shot)
    anchors = []
    for actor in beat.values():
        for points in actor.values():
            anchors.extend(point[0] for point in points)
    times = motion.sample_times(total, [motion.score_frame(anchor, total) for anchor in anchors])
    entry = look.get("entry") if isinstance(look.get("entry"), str) else None
    exit_token = look.get("exit") if isinstance(look.get("exit"), str) else None
    actor_name = MAIN_ACTOR[shot][0]
    bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
    for name in ("child", "shopkeeper"):
        channels = beat.get(name) or {}
        root = chars[name]["root"]
        arm = chars[name]["arm"]
        root_x = _piecewise(channels.get("x"), BASE_ROOT_X[name])
        root_z = _piecewise(channels.get("z"), 0.0)
        root_rot = _triple(channels.get("rot"), (0.0, 0.0, 0.0))
        arm_rot = _triple(channels.get("arm"), BASE_ARM[name])
        for frame in times:
            q = _shot_q(frame, total)
            body = motion.body_motion(frame, total)
            idle = motion.gesture_motion(frame, total, gesture)
            x = root_x(q) + body["shift"][0]
            if name == actor_name:
                x += motion.entry_offset(frame, total, entry, ENTRY_DIRECTIONS, ENTRY_FRAME)
                x += motion.exit_offset(frame, total, exit_token, EXIT_DIRECTIONS)
            root.location = (x, CHARACTER_Y[name], root_z(q) + body["shift"][2])
            root.keyframe_insert("location", frame=frame)
            rotation = _eval_triple(root_rot, q)
            root.rotation_euler = (rotation[0] + body["pitch"][0],
                                   rotation[1] + body["lean"][1],
                                   rotation[2] + body["yaw"][2])
            root.keyframe_insert("rotation_euler", frame=frame)
            arm_value = _eval_triple(arm_rot, q)
            arm.rotation_euler = (arm_value[0] * gesture + idle[0],
                                  arm_value[1] * gesture + idle[1],
                                  arm_value[2] * gesture + idle[2])
            arm.keyframe_insert("rotation_euler", frame=frame)
    sign = parts["sign"]
    second = parts["second"]
    sign_rot = _triple((beat.get("sign") or {}).get("rot"), (math.pi / 2, 0.0, 0.0))
    sign_y = _piecewise((beat.get("sign") or {}).get("loc_y"), sign.location.y)
    second_rot = _triple((beat.get("second") or {}).get("rot"), (math.pi / 2, 0.0, 0.0))
    sign_x, sign_z = sign.location.x, sign.location.z
    for frame in times:
        q = _shot_q(frame, total)
        prop = motion.prop_motion(frame, total)
        rotation = _eval_triple(sign_rot, q)
        sign.rotation_euler = (rotation[0], rotation[1], rotation[2] + prop["sign_sway"])
        sign.keyframe_insert("rotation_euler", frame=frame)
        if "loc_y" in (beat.get("sign") or {}):
            sign.location = (sign_x, sign_y(q), sign_z)
            sign.keyframe_insert("location", frame=frame)
        rotation = _eval_triple(second_rot, q)
        second.rotation_euler = (rotation[0], rotation[1], rotation[2] + prop["second_hand"])
        second.keyframe_insert("rotation_euler", frame=frame)
    return {"performance_scale": gesture,
            "entry": entry if entry in ENTRY_DIRECTIONS else None,
            "exit": exit_token if exit_token in EXIT_DIRECTIONS else None}


def animate_shot(shot, parts, chars, look, total):
    if int(total) == SHOT_FRAMES:
        return _animate_authored(shot, parts, chars, look)
    return _animate_timed(shot, parts, chars, look, int(total))


def configure_render(out_dir, shot, total):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = WIDTH
    scene.render.resolution_y = HEIGHT
    scene.render.resolution_percentage = 100
    scene.render.fps = FPS
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.view_settings.view_transform = "Standard"
    display = scene.display.shading
    display.light = "STUDIO"
    display.color_type = "MATERIAL"
    display.show_shadows = True
    display.show_cavity = True
    display.cavity_type = "BOTH"
    display.show_object_outline = True
    display.show_specular_highlight = True
    display.background_type = "VIEWPORT"
    display.background_color = (0.05, 0.06, 0.09)
    render_aa = os.environ.get("LS5_RENDER_AA")
    if render_aa:
        try:
            scene.display.render_aa = render_aa
        except (TypeError, ValueError):
            pass
    frames = out_dir / "frames" / shot
    frames.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(frames / "frame-")
    scene.frame_start = 1
    scene.frame_end = max(1, int(total))


def build_shot(shot, out_dir, look, total):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mats = {key: material(key, value) for key, value in COLORS.items()}
    parts = build_set(mats)
    chars = {"shopkeeper": build_shopkeeper(mats), "child": build_child(mats)}
    if shot == 1 and int(total) == SHOT_FRAMES:
        chars["shopkeeper"]["root"].hide_render = True
    if shot == 2:
        chars["child"]["root"].location.x = -1.6
    animation = animate_shot(shot, parts, chars, look, total)
    configure_render(out_dir, "shot-%d" % shot, total)
    _cam, _target, camera_info = camera_for(shot, look, total)
    info = {**camera_info, **animation, "frames": int(total)}
    return out_dir / "frames" / ("shot-%d" % shot), info


COLORS = {
    "wood": (0.28, 0.19, 0.12), "wall": (0.16, 0.20, 0.26), "wall_cool": (0.12, 0.16, 0.22),
    "counter": (0.36, 0.25, 0.16), "counter_light": (0.44, 0.32, 0.21), "clock": (0.55, 0.42, 0.18),
    "clock_face": (0.92, 0.90, 0.84), "clock_hand": (0.15, 0.13, 0.12), "clock_second": (0.75, 0.22, 0.18),
    "sign": (0.93, 0.86, 0.70), "night": (0.10, 0.16, 0.30), "lamp": (0.98, 0.86, 0.55),
    "glass": (0.70, 0.78, 0.75), "apron": (0.30, 0.33, 0.28), "skin": (0.85, 0.68, 0.55),
    "hair_grey": (0.62, 0.62, 0.60), "jacket": (0.32, 0.42, 0.55), "hair_dark": (0.15, 0.12, 0.10),
}


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    out_dir = Path(argv[0])
    result_path = Path(argv[1])
    looks = load_creative(out_dir)
    wanted = [value.strip() for value in os.environ.get("LS5_SHOTS", "shot-1,shot-2,shot-3").split(",") if value.strip()]
    out_dir.mkdir(parents=True, exist_ok=True)
    shots = []
    for index in (1, 2, 3):
        name = "shot-%d" % index
        if name not in wanted:
            continue
        total = scene_total(index)
        look = looks.get(index) or {}
        frames, info = build_shot(index, out_dir, look, total)
        bpy.ops.render.render(animation=True)
        shots.append({"shot": name, "frames_dir": str(frames), "frames": total,
                      "resolution": [WIDTH, HEIGHT], "fps": FPS, "creative": info})
    result_path.write_text(json.dumps({"schema": "ls5-blender-scene/1", "shots": shots}, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print("SCENE_OK", len(shots))


if __name__ == "__main__":
    main()
