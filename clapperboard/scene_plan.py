"""Validate and fingerprint the declarative input to the Blender scene builder."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import lzma
import math
import re
from pathlib import PurePosixPath

if __package__:
    from clapperboard import object_continuity, scene_state
else:
    import object_continuity
    import scene_state

SCHEMA = "clapperboard-scene-plan/2"
LEGACY_SCHEMA = "clapperboard-scene-plan/1"
PRIMITIVES = ("plane", "cube", "uvsphere", "cylinder", "cone", "torus")
LIGHTS = ("SUN", "AREA", "POINT", "SPOT")
LIGHT_ANGLES = {"AREA": "spread_deg", "SPOT": "spot_size_deg"}
ENGINES = ("CYCLES", "BLENDER_EEVEE")
SHARED = "fps resolution total_frames engine world materials objects lights".split()
MAX_FRAMES = 2400
DRAFT_FIXED = ("title", "revision", "fps", "resolution", "total_frames")
SHOT_FIXED = ("id", "start", "end", "camera_name", "locked")


def _object(properties, **optional):
    return {"type": "object", "properties": properties | optional,
            "required": list(properties), "additionalProperties": False}


def _array(items, lo, hi):
    return {"type": "array", "items": items, "minItems": lo, "maxItems": hi}


def _number(lo, hi, *, integer=False):
    return {"type": "integer" if integer else "number", "minimum": lo, "maximum": hi}


def _string(limit, pattern=None):
    rule = {"type": "string", "minLength": 1, "maxLength": limit}
    if pattern:
        rule["pattern"] = pattern
    return rule


def _choice(options):
    return {"type": "string", "enum": list(options)}


_COORD = _array(_number(-200, 200), 3, 3)
_RGB = _array(_number(0, 1), 3, 3)
_ID = _string(48, r"^[a-z0-9_]+$")
_BOOL = {"type": "boolean"}
_LENS = _number(14, 200)
_FRAME = _number(0, MAX_FRAMES - 1, integer=True)
_KEYFRAME = _object({"frame": _FRAME, "location": _COORD, "target": _COORD}, lens_mm=_LENS)
_SHOT = _object({
    "id": _ID, "description": _string(800), "start": _FRAME,
    "end": _number(1, MAX_FRAMES, integer=True),
    "camera_name": _string(48, r"^[A-Za-z0-9_ -]+$"), "lens_mm": _LENS,
    "keyframes": _array(_KEYFRAME, 1, 8), "locked": _BOOL,
})
_TRANSFORM = {
    "id": _ID, "location": _COORD, "rotation_deg": _array(_number(-360, 360), 3, 3),
    "scale": _array(_number(0.05, 100), 3, 3),
}
_PRIMITIVE = _object(_TRANSFORM | {"primitive": _choice(PRIMITIVES), "material_id": _ID},
                     ground_snap=_BOOL)
_ASSET_OBJECT = _object(_TRANSFORM | {"asset": _object({
    "path": _string(500), "source": _string(500), "license": _string(500),
}, collection=_string(63), object=_string(63), sha256=_string(64, r"^[0-9a-f]{64}$"))})
_LEGACY_PLAN = _object({
    "schema": _choice((LEGACY_SCHEMA,)), "revision": _number(1, 2**31 - 1, integer=True),
    "title": _string(200), "fps": _number(1, 120, integer=True),
    "resolution": _array(_number(4, 8192, integer=True), 2, 2),
    "total_frames": _number(24, MAX_FRAMES, integer=True), "engine": _choice(ENGINES),
    "world": _object({"bg_rgb": _RGB, "bg_strength": _number(0, 10)},
                     sun_elevation_deg=_number(-90, 90), sun_azimuth_deg=_number(-360, 360)),
    "materials": _array(_object({
        "id": _ID, "base_rgb": _RGB, "roughness": _number(0, 1), "metallic": _number(0, 1),
        "emission_rgb": _RGB, "emission_strength": _number(0, 100),
    }), 0, 32),
    "objects": _array(_PRIMITIVE, 0, 64),
    "lights": _array(_object({
        "id": _ID, "kind": _choice(LIGHTS), "location": _COORD, "target": _COORD,
        "color_rgb": _RGB, "energy": _number(0, 5000), "size": _number(0.01, 100),
    }), 0, 8),
    "shots": _array(_SHOT, 1, 12),
})

_FOCUS = {"anyOf": [_ID, _COORD]}
_FRACTION = _number(0, 1) | {"exclusiveMinimum": 0}
_CAMERA_FIELDS = {
    "lens_streaks": _object({"threshold": _number(0.05, 100), "strength": _number(0, 4),
                              "angle_deg": _number(-180, 180), "dispersion": _number(0, 1)}),
    "visible_subjects": _array(_object({"id": _ID, "min_area": _FRACTION, "min_contrast": _FRACTION},
                                       members=_array(_ID, 1, 64), target_area=_FRACTION,
                                       min_frame_margin=_number(0, 0.5) | {"exclusiveMaximum": 0.5},
                                       screen_center=_array(_number(0, 1), 2, 2)), 1, 64),
    "shot_size": _choice(("EWS", "WS", "MS", "MCU", "CU", "ECU")),
    "framing": _object({"rule": _string(48), "screen_offset": _array(_number(-0.5, 0.5), 2, 2),
                        "roll_deg": _number(-45, 45)}),
    "dof": _object({"enabled": _BOOL, "fstop": _number(1.2, 22), "focus_target": _FOCUS}, rack_to=_FOCUS),
    "sensor_width_mm": _number(8, 70),
    "subject_id": _ID,
    # Projected subject height / frame height. Values above one describe a deliberate detail crop.
    "subject_height_range": _array(_number(0, 100), 2, 2),
    "movement": _object({"type": _choice(("static", "dolly_in", "arc", "truck", "pan", "handheld_subtle")),
                         "motivation": _string(300),
                         "easing": _choice(("linear", "ease_in", "ease_out", "ease_in_out"))}),
    "shutter_angle_deg": _number(0, 360),
    "beats": _array(_object({"frame": _FRAME, "note": _string(300)}), 1, 8),
}
_PLAN = deepcopy(_LEGACY_PLAN)
_PLAN["properties"]["schema"] = _choice((SCHEMA,))
_PLAN["properties"]["shots"]["maxItems"] = 24
_PLAN["properties"]["anchor_briefs"] = _object({
    kind: _object({"name": _string(100), "description": _string(1200)})
    for kind in ("prop", "character", "scene")
})
_PLAN["properties"]["closing_subtitle"] = _string(160)
_PLAN["properties"]["render_quality"] = _object(
    {}, samples=_number(1, 4096, integer=True), denoise=_BOOL, device=_choice(("AUTO", "CPU", "OPTIX", "CUDA")),
)
SHOT_SIZE_RANGES = {"WS": [0.20, 0.35], "MS": [0.45, 0.65], "CU": [0.65, 0.80]}
_PLAN["properties"]["shot_size_ranges"] = _object(
    {}, **{name: _array(_number(0, 1), 2, 2) for name in SHOT_SIZE_RANGES},
)
_PLAN["properties"]["shots"]["items"]["properties"].update(_CAMERA_FIELDS)
_PLAN["properties"]["world"]["properties"]["fog"] = _object(
    {"density": _number(0, 1), "anisotropy": _number(-0.99, 0.99)}, color_rgb=_RGB,
)
_PLAN["properties"]["lights"]["items"]["properties"].update(
    practical=_BOOL, visible_glossy=_BOOL, visible_camera=_BOOL)
_LIGHT = _PLAN["properties"]["lights"]["items"]
_PLAN["properties"]["lights"]["items"] = {"anyOf": [
    _LIGHT | {"properties": _LIGHT["properties"] | {"kind": _choice((kind,))} |
              ({LIGHT_ANGLES[kind]: _number(1, 180)} if kind in LIGHT_ANGLES else {}) |
              ({"spot_blend": _number(0, 1)} if kind == "SPOT" else {})}
    for kind in LIGHTS
]}

_PLAN["properties"]["lighting_design"] = _object({
    "setup": _choice(("practical_only", "low_key", "chiaroscuro", "silhouette", "moonlight_rim")),
    "key_fill_ratio": _string(20, r"^[1-9][0-9]*(\.[0-9]+)?:1$"),
    "motivated_by": _string(300),
})
_PLAN["properties"]["color_script"] = _object({
    "look": _choice(("None", "AgX - Punchy", "AgX - Greyscale", "AgX - Very High Contrast",
                     "AgX - High Contrast", "AgX - Medium High Contrast", "AgX - Base Contrast",
                     "AgX - Medium Low Contrast", "AgX - Low Contrast", "AgX - Very Low Contrast")),
    "exposure_ev": _number(-10, 10),
    "palette_hex": _array(_string(7, r"^#[0-9A-Fa-f]{6}$"), 1, 12),
}, white_balance_k=_number(1800, 12000))
_PLAN["properties"]["materials"]["items"]["properties"]["surface"] = _object(
    {}, ior=_number(1, 3), transmission=_number(0, 1), subsurface=_number(0, 1),
    bump=_choice(("none", "water_ripples", "paper_grain", "wood")),
    bump_scale=_number(0.01, 200), bump_strength=_number(0, 1),
    bump_distance=_number(0.0001, 1),
)
_MOTION = _object({"kind": _choice(("static", "bob_float", "drift", "sway")),
                   "amplitude": _number(0, 45),
                   "period_frames": _number(4, MAX_FRAMES, integer=True)}, phase=_number(0, 1))
_PLAN["properties"]["objects"]["items"]["properties"]["motion"] = _MOTION
_PLAN["properties"]["objects"]["items"]["properties"]["recess"] = _object(
    {axis: _array(_number(-0.99, 0.99), 2, 2) for axis in ("x", "z")} |
    {"back_y": _number(-0.99, 0.99)})
_PLAN["properties"]["objects"]["items"]["properties"].update(
    camera_space=_choice(("exterior", "visible_interior")), surface_of=_ID)
_V2_ASSET_OBJECT = deepcopy(_ASSET_OBJECT)
_V2_ASSET_OBJECT["properties"]["motion"] = _MOTION
_V2_ASSET_OBJECT["properties"]["surface_of"] = _ID
_V2_ASSET_OBJECT["properties"]["camera_space"] = _choice(("exterior", "visible_interior"))
_V2_ASSET_OBJECT["properties"].update(
    parent=_ID, rig=_object({"armature": _string(63)}))
_PLAN["properties"]["objects"]["items"]["properties"].update(
    parent=_ID, physics=_object({
        "collision": _choice(("BOX", "SPHERE", "CAPSULE", "CONVEX_HULL", "MESH")),
        "mass_kg": _number(0.001, 10000),
    }))
_LOCKS = _object({}, palette=_BOOL, lighting_setup=_BOOL, framing=_BOOL, timing=_BOOL)
_TRANSITION = _object({"type": _choice(("cut", "dissolve", "fade_black")),
                       "duration_frames": _number(0, MAX_FRAMES - 1, integer=True)})
_AUDIO_CUES = _array(_object({"frame": _FRAME, "kind": _ID, "note": _string(300)}), 0, 64)
_MOTION_GRAPHIC = _object({"start": _FRAME, "end": _number(1, MAX_FRAMES, integer=True),
                           "fade_frames": _number(0, MAX_FRAMES // 2, integer=True)})
_PLAN["properties"].update(locks=_LOCKS, audio_cues=_AUDIO_CUES, motion_graphic=_MOTION_GRAPHIC)
_PLAN["properties"]["shots"]["items"]["properties"].update(locks=_LOCKS, transition_out=_TRANSITION)
_PLAN["properties"]["shots"]["items"]["properties"]["production_strategy"] = _object({
    "mode": _choice(scene_state.STRATEGIES),
    "allow": _array(_object({"attributes": _array(_choice(("appearance",)), 1, 1)},
                            object=_ID, region=_array(_number(0, 1), 4, 4)), 0, 24),
})


MODEL_CAMERA_FIELDS = ("shot_size", "framing", "dof", "movement")


def response_schema(fixed: dict, *, shot_only: bool = False, version: str = SCHEMA,
                    motion_artwork: bool = False) -> dict:
    """Return the shared shape with the values the director must retain."""
    plan = _LEGACY_PLAN if version == LEGACY_SCHEMA else _PLAN
    schema = plan["properties"]["shots"]["items"] if shot_only else plan
    fields = SHOT_FIXED if shot_only else DRAFT_FIXED
    properties = schema["properties"] | {key: {"const": fixed[key]} for key in fields}
    properties.pop("shot_size_ranges", None)
    properties.pop("render_quality", None)
    if not motion_artwork:
        properties.pop("motion_graphic", None)
    result = deepcopy(schema | {"properties": properties})
    if version == SCHEMA:
        shot = result if shot_only else result["properties"]["shots"]["items"]
        shot["required"].extend(MODEL_CAMERA_FIELDS)
        shot["properties"]["shot_size"]["description"] = (
            "Subject height / frame height at every camera keyframe. " +
            ", ".join(f"{name}: {low:.0%}–{high:.0%}" for name, (low, high) in SHOT_SIZE_RANGES.items()) +
            ". Coverage is checked by projecting the subject with the camera lens, sensor and locked aspect ratio."
        )
        if not shot_only:
            material = result["properties"]["materials"]["items"]["properties"]
            surface = material["surface"]
            disabled = deepcopy(surface)
            disabled["properties"]["bump_strength"] = {"const": 0}
            enabled = deepcopy(surface)
            enabled["required"].extend(("bump_strength", "bump"))
            enabled["properties"]["bump_strength"]["exclusiveMinimum"] = 0
            enabled["properties"]["bump"]["enum"].remove("none")
            material["surface"] = {"anyOf": [disabled, enabled]}
    return result


def shot_type(shot: dict) -> str:
    """Stable shot-type key for the experience index: shot size plus camera movement."""
    return f"{shot.get('shot_size', 'unknown')}/{(shot.get('movement') or {}).get('type', 'static')}"


MDL_VIOLATION_BYTES = 512


def plan_signature(plan: dict) -> dict:
    """Shortest description of what a plan asserts (D1): repeated motifs collapse under compression."""
    return {
        "shots": [[shot["id"], shot.get("shot_size"), (shot.get("movement") or {}).get("type"),
                   (shot.get("framing") or {}).get("rule"), shot.get("subject_id"), shot.get("lens_mm")]
                  for shot in plan.get("shots", [])],
        "objects": sorted(object["id"] for object in plan.get("objects", [])),
        "materials": sorted(material["id"] for material in plan.get("materials", [])),
        "lights": sorted(light["id"] for light in plan.get("lights", [])),
        "continuity": sorted((row.get("id") if isinstance(row, dict) else row)
                              for row in (plan.get("object_continuity") or {}).get("objects", [])),
    }


def signature_bytes(plan: dict) -> int:
    return len(lzma.compress(canonical(plan_signature(plan))))


def mdl_violations(plan: dict, specs=()) -> list[str]:
    """Spec breaches that a shorter plan must not win by (D1 penalty)."""
    issues = []
    shots = {shot.get("id") for shot in plan.get("shots", [])}
    for shot in plan.get("shots", []):
        if not shot.get("shot_size"):
            issues.append(f"{shot.get('id')}: missing shot_size")
        if not (shot.get("movement") or {}).get("type"):
            issues.append(f"{shot.get('id')}: missing movement")
        if not (shot.get("framing") or {}).get("rule"):
            issues.append(f"{shot.get('id')}: missing framing rule")
    objects = {row["id"] for row in plan.get("objects", [])}
    continuity = {(row.get("id") if isinstance(row, dict) else row)
                  for row in (plan.get("object_continuity") or {}).get("objects", [])}
    for spec in specs:
        if spec.get("kind") == "prop" and spec.get("prop"):
            if spec["prop"] not in objects:
                issues.append(f"prop {spec['prop']} is missing from the scene")
            elif spec["prop"] not in continuity:
                issues.append(f"prop {spec['prop']} has no continuity contract")
        if spec.get("kind") == "light" and not plan.get("lights"):
            issues.append("light spec has no scene light")
        if spec.get("kind") == "composition" and spec.get("shot") and spec["shot"] not in shots:
            issues.append(f"composition refers to missing shot {spec['shot']}")
    return issues


def mdl_scores(plans, specs=()) -> list[dict]:
    """Compressed signature plus a penalty per spec violation; lower is preferred (D1)."""
    result = []
    for index, plan in enumerate(plans):
        size = signature_bytes(plan)
        violations = mdl_violations(plan, specs)
        result.append({"index": index, "signature_bytes": size, "violations": violations,
                       "score": size + MDL_VIOLATION_BYTES * len(violations)})
    return result


def mdl_choice(plans, specs=()):
    scores = mdl_scores(plans, specs)
    best = min(scores, key=lambda row: (row["score"], row["index"]))
    return {**best, "scores": scores}


def require_model_camera(shot: dict) -> None:
    missing = sorted(set(MODEL_CAMERA_FIELDS) - shot.keys())
    if missing:
        raise ValueError(f"{shot['id']}: model must supply {', '.join(missing)}")


def _validate_shape(value, rule, label):
    """Check the subset of JSON Schema used by the scene plan."""
    if "anyOf" in rule:
        for choice in rule["anyOf"]:
            try:
                _validate_shape(value, choice, label)
                return
            except ValueError:
                continue
        raise ValueError(f"{label}: does not match any permitted shape")
    kind = rule["type"]
    if kind == "scene-object":
        _validate_shape(value, rule["asset"] if isinstance(value, dict) and "asset" in value
                        else rule["primitive"], label)
    elif kind == "object":
        fields = rule["properties"]
        required = rule["required"]
        if not isinstance(value, dict) or not set(required) <= value.keys() <= fields.keys():
            optional = " ".join(name for name in fields if name not in required)
            raise ValueError(f"{label}: expected fields {' '.join(required)}; optional: {optional or 'none'}")
        for key, item in value.items():
            _validate_shape(item, fields[key], f"{label}.{key}")
    elif kind == "array":
        lo, hi = rule["minItems"], rule["maxItems"]
        if not isinstance(value, list) or not lo <= len(value) <= hi:
            raise ValueError(f"{label}: expected an array of {lo} to {hi} items")
        for i, item in enumerate(value):
            _validate_shape(item, rule["items"], f"{label}[{i}]")
    elif kind in ("integer", "number"):
        lo, hi = rule["minimum"], rule["maximum"]
        if (type(value) not in ((int,) if kind == "integer" else (int, float))
                or not lo <= value <= hi or not math.isfinite(value)):
            raise ValueError(f"{label}: expected a finite {kind} in [{lo}, {hi}]")
        if "exclusiveMinimum" in rule and value <= rule["exclusiveMinimum"]:
            raise ValueError(f"{label}: must exceed {rule['exclusiveMinimum']}")
        if "exclusiveMaximum" in rule and value >= rule["exclusiveMaximum"]:
            raise ValueError(f"{label}: must be below {rule['exclusiveMaximum']}")
    elif kind == "string":
        pattern = rule.get("pattern")
        if (not isinstance(value, str) or not value.strip()
                or ("maxLength" in rule and len(value) > rule["maxLength"])
                or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
                or (pattern and not re.fullmatch(pattern, value))):
            raise ValueError(f"{label}: invalid text")
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError(f"{label}: expected one of {', '.join(rule['enum'])}")
    elif kind == "boolean" and type(value) is not bool:
        raise ValueError(f"{label}: expected a boolean")


def _unique(value, seen, label):
    if value in seen:
        raise ValueError(f"{label}: duplicate {value}")
    seen.add(value)


def _asset(asset):
    path = asset["path"]
    relative = PurePosixPath(path)
    suffix = relative.suffix.lower()
    if (relative.is_absolute() or ".." in relative.parts or "\\" in path or ":" in path
            or suffix not in {".blend", ".glb"}):
        raise ValueError("asset.path: expected a work-relative .blend or .glb file")
    selectors = [key for key in ("collection", "object") if key in asset]
    if suffix == ".glb" and selectors:
        raise ValueError("asset: a GLB imports its complete scene without collection or object selectors")
    if suffix == ".blend" and len(selectors) != 1:
        raise ValueError("asset: specify exactly one Blender collection or object")


def _geometry(objects, lights, materials):
    material_ids, seen = set(), set()
    for material in materials:
        _unique(material["id"], material_ids, "material.id")
        surface = material.get("surface", {})
        if surface.get("bump_strength", 0) > 0 and surface.get("bump", "none") == "none":
            raise ValueError("surface.bump is required when bump_strength is positive")
        if surface.get("bump") == "water_ripples" and (
                surface.get("ior") != 1.333 or material["metallic"] != 0):
            raise ValueError("water_ripples requires IOR 1.333 and metallic 0")
    for obj in objects:
        if cut := obj.get("recess"):
            if obj.get("primitive") != "cube" or any(cut[axis][0] >= cut[axis][1] for axis in ("x", "z")):
                raise ValueError("object.recess: requires a cube and increasing bounds")
        _unique(obj["id"], seen, "object.id")
        if "asset" in obj:
            _asset(obj["asset"])
        elif obj["material_id"] not in material_ids:
            raise ValueError("object.material_id: unknown material")
    parents = {obj["id"]: obj["surface_of"] for obj in objects if "surface_of" in obj}
    for child in parents:
        node, visited = child, set()
        while node in parents:
            _unique(node, visited, "surface_of cycle")
            node = parents[node]
            if node not in seen:
                raise ValueError(f"{child}.surface_of: unknown object {node}")
    for light in lights:
        _unique(light["id"], seen, "light.id")
        if light["kind"] != "POINT" and math.dist(light["location"], light["target"]) < 0.01:
            raise ValueError("light: location and target must differ")


def validate_world(plan):
    world = plan["world"]
    if ("sun_elevation_deg" in world) != ("sun_azimuth_deg" in world):
        raise ValueError("world: supply both sun angles together")
    _geometry(plan["objects"], plan["lights"], plan["materials"])


def _shots(shots, total, object_ids, *, first_frame=0):
    ids, cameras = set(), set()
    next_start = first_frame
    for shot in shots:
        _unique(shot["id"], ids, "shot.id")
        _unique(shot["camera_name"], cameras, "shot.camera_name")
        start, end = shot["start"], shot["end"]
        if not 0 <= start < end <= total:
            raise ValueError("shot: range must lie inside total_frames with start before end")
        if start != next_start:
            raise ValueError("shots: half-open ranges must be continuous from frame 0")
        next_start = end
        earliest = start
        for key in shot["keyframes"]:
            if not earliest <= key["frame"] < end:
                raise ValueError("keyframe.frame: frames must increase strictly inside the shot range")
            earliest = key["frame"] + 1
            if math.dist(key["location"], key["target"]) < 0.25:
                raise ValueError("keyframe: camera must be at least 0.25 units from its target")
        if "subject_height_range" in shot:
            low, high = shot["subject_height_range"]
            if not 0 < low < high or not shot.get("subject_id") or not shot.get("shot_size"):
                raise ValueError("A subject height range needs a named subject, shot size and 0 < low < high")
            if shot["shot_size"] in SHOT_SIZE_RANGES:
                raise ValueError("Keep the calibrated shot size range")
        if "subject_id" in shot and shot["subject_id"] not in object_ids:
            raise ValueError("shot.subject_id: unknown object")
        subjects = set()
        for row in shot.get("visible_subjects", []):
            _unique(row["id"], subjects, "visible_subjects.id")
            members = row.get("members", [])
            if row["id"] not in object_ids or not set(members) <= object_ids or len(set(members)) != len(members):
                raise ValueError(f"{shot['id']}: invalid visible subject or duplicate/unknown member")
            if row.get("target_area", row["min_area"]) < row["min_area"]:
                raise ValueError(f"{shot['id']}: target_area must be at least min_area")
        dof = shot.get("dof", {})
        for field in ("focus_target", "rack_to"):
            target = dof.get(field)
            if isinstance(target, str) and target not in object_ids:
                raise ValueError(f"shot.dof.{field}: unknown object {target}")
        if "rack_to" in dof and (not dof["enabled"] or end - start < 2):
            raise ValueError("shot.dof.rack_to: requires enabled depth of field and at least two frames")
        if any(not start <= beat["frame"] < end for beat in shot.get("beats", [])):
            raise ValueError("shot.beats: frames must be inside the shot range")
    if next_start != total:
        raise ValueError("shots: the final end must equal total_frames")


def transition_limits(count, following):
    max_duration = _TRANSITION["properties"]["duration_frames"]["maximum"]
    return {"cut": (0, 0), "fade_black": (2, min(count, max_duration)),
            "dissolve": (1, min(following, max_duration))}


def transition(value, count, following):
    _validate_shape(value, _TRANSITION, "transition_out")
    kind, duration = value["type"], value["duration_frames"]
    low, high = transition_limits(count, following)[kind]
    if not low <= duration <= high:
        raise ValueError(f"{kind} transition requires duration in [{low}, {high}] for this cut")
    return value


def audio_intent(value, total):
    _validate_shape(value, _AUDIO_CUES, "audio_cues")
    frames = [cue["frame"] for cue in value]
    if frames != sorted(frames) or any(frame >= total for frame in frames):
        raise ValueError("audio_cues must be ordered and inside the locked timeline")
    return value


def motion_graphic(value, total):
    _validate_shape(value, _MOTION_GRAPHIC, "motion_graphic")
    start, end, fade = (value[key] for key in ("start", "end", "fade_frames"))
    if not start < end <= total or 2 * fade >= end - start:
        raise ValueError("motion_graphic must fit the locked cut with at least one fully visible frame")
    return value


def _validate_director_provenance(value):
    def identity(item):
        return (isinstance(item, dict) and set(item) <= {"name", "version", "model", "engine", "endpoint"}
                and all(isinstance(item.get(key), str) and item[key] for key in ("name", "version"))
                and all(v is None or isinstance(v, str) for v in item.values()))

    if (not isinstance(value, dict) or set(value) - {"mode"} != {"provider", "delegates", "selection_revision", "result"}
            or type(value["selection_revision"]) is not int
            or value["selection_revision"] < 0
            or value["result"] not in ("OK", "FALLBACK")
            or (value["provider"] is not None and not identity(value["provider"]))
            or not isinstance(value["delegates"], list)
            or any(not isinstance(row, dict) or set(row) != {"task", "provider"}
                   or row["task"] not in ("retrieval", "vision", "formatting", "scene_plan",
                                       "structured_repair", "prompt_conversion", "non_art_edit")
                   or not identity(row["provider"]) for row in value["delegates"])):
        raise ValueError("Invalid director provenance")


def validate(plan: dict, locked: dict | None = None) -> dict:
    legacy = isinstance(plan, dict) and plan.get("schema") == LEGACY_SCHEMA
    schema = _LEGACY_PLAN if legacy else _PLAN
    fields = schema["properties"]
    if not legacy:
        fields = fields | {"art_direction_sha256": _string(64, r"^[0-9a-f]{64}$"),
                           "intent_fit": _object({"status": _choice(("DIRECTOR_REVIEW_PENDING",)),
                                                  "receipt": _string(600), "sha256": _string(64, r"^[0-9a-f]{64}$")})}
        sha = _string(64, r"^[0-9a-f]{64}$")
        inventory_event = _object({
            "id": _ID, "kind": _choice(("sale", "restock", "transfer")),
        }, stock_location=_ID)
        fields["object_continuity"] = _object({
            "objects": _array(_object({"id": _ID, "shots": _array(_ID, 1, 24)}, product=_object({
                "sku": _ID, "packaging_sha256": sha, "stock_location": _ID,
            }), reference_views=_array(_object({"view": _ID, "anchor": _string(160), "sha256": sha}), 1, 8)), 1, 64),
            "changes": _array(_object({
                "id": _ID, "frame": _FRAME, "approval": _object({"key": sha, "sha256": sha}),
            }, visible=_BOOL, location=_COORD, rotation_deg=_TRANSFORM["rotation_deg"],
                event=inventory_event), 0, 128),
        })
    # The core attaches provenance after validating the provider's answer.
    plan_fields = plan
    if isinstance(plan, dict) and "director" in plan:
        _validate_director_provenance(plan["director"])
        plan_fields = {key: value for key, value in plan.items() if key != "director"}
    # Installed artists may reference local assets. The model's schema only offers primitives.
    item_schema = fields["objects"]["items"]
    asset_schema = _ASSET_OBJECT if legacy else _V2_ASSET_OBJECT
    _validate_shape(plan_fields, schema | {"properties": fields | {
        "objects": fields["objects"] | {"items": {
            "type": "scene-object", "primitive": item_schema, "asset": asset_schema,
        }},
    }}, "scene plan")
    if any(size % 2 for size in plan["resolution"]):
        raise ValueError("resolution: both dimensions must be even")
    if locked and (plan["fps"], plan["total_frames"], plan["resolution"]) != (
            locked["fps"], locked["frames"], [locked["width"], locked["height"]]):
        raise ValueError("scene plan must match the work's locked duration × fps and resolution")
    for low, high in plan.get("shot_size_ranges", {}).values():
        if low >= high:
            raise ValueError("shot_size_ranges: minimum must be less than maximum")
    validate_world(plan)
    _shots(plan["shots"], plan["total_frames"], {item["id"] for item in plan["objects"]})
    object_continuity.validate(plan)
    scene_state.validate(plan)
    shots = plan["shots"]
    solids = {obj["id"] for obj in plan["objects"] if obj.get("primitive") not in (None, "plane")}
    for index, shot in enumerate(shots):
        if "subject_height_range" in shot and shot["subject_id"] not in solids:
            raise ValueError("Authored subject coverage requires a measurable solid primitive")
        if "transition_out" in shot:
            following = shots[index + 1]["end"] - shot["end"] if index + 1 < len(shots) else 0
            transition(shot["transition_out"], shot["end"] - shot["start"], following)
    if "audio_cues" in plan:
        audio_intent(plan["audio_cues"], plan["total_frames"])
    if "motion_graphic" in plan:
        motion_graphic(plan["motion_graphic"], plan["total_frames"])
    return plan


def optical_samples(plan: dict, shot_id: str | None = None):
    """Yield each camera ray and the inputs to its vertical coverage calculation."""
    ranges = SHOT_SIZE_RANGES | plan.get("shot_size_ranges", {})
    width, height = plan["resolution"]
    objects = {obj["id"]: obj for obj in plan["objects"] if obj.get("primitive") not in (None, "plane")}
    for shot in plan["shots"]:
        if shot_id and shot["id"] != shot_id:
            continue
        bounds = ranges.get(shot.get("shot_size"), shot.get("subject_height_range"))
        if bounds is None:
            continue
        if "subject_height_range" in shot and shot.get("subject_id") not in objects:
            raise ValueError("Authored subject coverage requires a measurable solid primitive")
        sensor_height = shot.get("sensor_width_mm", 36) * height / width
        low, high = bounds
        for key in shot["keyframes"]:
            target, camera = key["target"], key["location"]
            subject_id = shot.get("subject_id")
            subject = objects.get(subject_id) if subject_id else min(
                objects.values(), key=lambda obj: math.dist(obj["location"], target), default=None)
            if subject is None:
                continue
            distance = math.dist(camera, target)
            direction = [(b - a) / distance for a, b in zip(camera, target)]
            depth = sum((p - a) * d for p, a, d in zip(subject["location"], camera, direction))
            # Built-in primitives have unit local radius; the default torus is thinner.
            axis = subject["scale"][2]
            subject_height = axis * (0.5 if subject["primitive"] == "torus" else 2)
            lens = key.get("lens_mm", shot["lens_mm"])
            yield shot, key, subject, direction, distance, depth, lens, subject_height, sensor_height, low, high


def optical_report(plan: dict, shot_id: str | None = None) -> dict:
    """Estimate the subject's vertical coverage at the authored camera keyframes."""
    measurements, warnings = [], []
    for shot, key, subject, _, _, depth, lens, subject_height, sensor_height, low, high in optical_samples(plan, shot_id):
        ratio = subject_height * lens / (depth * sensor_height) if depth > 0 else None
        item = {"shot": shot["id"], "frame": key["frame"], "subject": subject["id"],
                "sensor_height_mm": sensor_height, "expected": [low, high],
                "height_ratio": round(ratio, 4) if ratio is not None else None}
        measurements.append(item)
        if ratio is None or not low <= ratio <= high:
            warnings.append(item)
    return {"measurements": measurements, "warnings": warnings}


def require_optical_match(plan: dict, shot_id: str | None = None) -> None:
    warnings = optical_report(plan, shot_id)["warnings"]
    if warnings:
        first = warnings[0]
        raise ValueError(f"Shot size {first['shot']} frame {first['frame']}: subject {first['subject']} "
                         f"height ratio {first['height_ratio']} outside {first['expected']}; "
                         "correct the camera distance, lens or shot size")


def validate_director_draft(plan: dict, locked: dict, fixed: dict) -> dict:
    """Execute the cross-field and geometric part of the provider's draft contract."""
    validate(plan, locked)
    if plan["schema"] != SCHEMA:
        raise ValueError("Return the current scene plan schema")
    if "art_direction_sha256" in plan or "intent_fit" in plan or "director" in plan:
        raise ValueError("Provenance is assigned by Clapperboard")
    if any("asset" in item for item in plan["objects"]):
        raise ValueError("File assets must be provided by the user")
    if (plan["title"], plan["revision"]) != (fixed["title"], fixed["revision"]):
        raise ValueError("Keep the locked title and revision")
    if "render_quality" in plan or "shot_size_ranges" in plan:
        raise ValueError("Render quality and optical tolerances are set by the user")
    for shot in plan["shots"]:
        require_model_camera(shot)
    require_optical_match(plan)
    return plan


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def checksum(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def shared_checksum(plan: dict) -> str:
    # Changing timing invalidates the whole sequence; camera changes affect only their shot.
    shared = {key: plan[key] for key in SHARED}
    if "color_script" in plan:
        shared["color_script"] = {key: value for key, value in plan["color_script"].items()
                                  if key != "palette_hex"}
    return checksum(shared | {
        "timeline": [[shot["id"], shot["start"], shot["end"]] for shot in plan["shots"]],
    })


def storyboard(plan: dict) -> dict:
    return {"shots": [
        {"id": shot["id"], "description": shot["description"], "marker": shot["id"],
         "start_frame": shot["start"], "end_frame": shot["end"] - 1} |
        {key: shot[key] for key in ("transition_out", "locks", "beats", "production_strategy") if key in shot}
        for shot in plan["shots"]
    ]} | {key: plan[key] for key in ("audio_cues", "locks", "motion_graphic") if key in plan}
