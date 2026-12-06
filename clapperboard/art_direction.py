"""Adopt work-wide direction and expose bounded artistic review material."""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

from clapperboard import (
    director_providers, director_receipts, scene_builder, scene_plan, shot_review, storyboard_renderer, visual, work,
)
from clapperboard.produce import ProduceError, _lock_guard, sha256, write_json


FIELDS = ("theme", "visual_language", "color_script", "camera_style", "lighting_motivation",
          "emotional_arc", "locks")
QUALITY = ("impossible_moment", "signature_detail")
TEXT = scene_plan._string(600)
SHA256 = scene_plan._string(64, r"^[0-9a-f]{64}$")
ARC_POSITIONS = {"shot": scene_plan._ID, "frame": scene_plan._FRAME}
ARC_BY_POSITION = {key: scene_plan._object({"emotion": TEXT, key: rule})
                   for key, rule in ARC_POSITIONS.items()}
ARC = {"anyOf": list(ARC_BY_POSITION.values())}
ANCHOR = scene_plan._object({
    "kind": scene_plan._choice(("character", "scene", "wardrobe", "prop", "style")),
    "receipt": TEXT, "sha256": SHA256,
}, name=TEXT, crop=scene_plan._object({
    "x": scene_plan._number(0, 16384, integer=True), "y": scene_plan._number(0, 16384, integer=True),
    "width": scene_plan._number(1, 16384, integer=True), "height": scene_plan._number(1, 16384, integer=True),
}))
AUDIENCE_BRIEF = scene_plan._object(
    {}, audience=TEXT, promise=TEXT, story=TEXT, emotion=TEXT, art=TEXT, format=TEXT, reuse=TEXT,
    evidence={"anyOf": [scene_plan._choice(("UNKNOWN",)), scene_plan._object(
        {}, rounds=scene_plan._array(scene_plan._string(3, r"^R(?:0[1-9]|[1-5][0-9]|60)$"), 0, 60),
        authorized_feedback=TEXT)]},
)
IMPOSSIBLE_MOMENT = scene_plan._object({
    "moment": TEXT, "plot_turn": TEXT,
    "state_event": scene_plan._string(128, r"^[a-z0-9_]+(?:~[a-z0-9_]+)*$"),
})
REGION = scene_plan._object({"x": scene_plan._number(0, 1), "y": scene_plan._number(0, 1),
                             "width": scene_plan._number(0, 1), "height": scene_plan._number(0, 1)})
LAB = scene_plan._object({"l": scene_plan._array(scene_plan._number(0, 100), 2, 2),
                          "a": scene_plan._array(scene_plan._number(-128, 127), 2, 2),
                          "b": scene_plan._array(scene_plan._number(-128, 127), 2, 2)})
COLOR_CARD = scene_plan._object({}, hex=scene_plan._array(scene_plan._string(7, r"^#[0-9A-Fa-f]{6}$"), 1, 8),
                                lab=LAB, region=REGION)
LIGHT_SPEC = scene_plan._object({"source": TEXT, "direction": TEXT},
                                temperature_k=scene_plan._array(scene_plan._number(1000, 20000), 2, 2))
COMPOSITION_SPEC = scene_plan._object({}, rule=scene_plan._string(120),
                                      screen_offset=scene_plan._array(scene_plan._number(-0.5, 0.5), 2, 2),
                                      subject_height=scene_plan._array(scene_plan._number(0, 100), 2, 2))
SPEC_REFERENCE = scene_plan._object({"receipt": TEXT, "sha256": SHA256}, crop=ANCHOR["properties"]["crop"])
ELEMENT_SPEC = scene_plan._object({
    "id": scene_plan._string(48, r"^[a-z0-9_]+$"),
    "kind": scene_plan._choice(("material", "light", "prop", "composition")),
    "element": TEXT,
}, reference=SPEC_REFERENCE, surface=TEXT, color=COLOR_CARD, light=LIGHT_SPEC,
   prop=scene_plan._string(48, r"^[a-z0-9_]+$"), composition=COMPOSITION_SPEC,
   shot=scene_plan._string(48, r"^[a-z0-9_]+$"))
ELEMENT_SPECS = scene_plan._array(ELEMENT_SPEC, 1, 24)
DIRECTION = scene_plan._object({
    "theme": TEXT, "visual_language": TEXT,
    "color_script": scene_plan._PLAN["properties"]["color_script"],
    "camera_style": TEXT, "lighting_motivation": TEXT,
    "emotional_arc": scene_plan._array(ARC, 1, 24), "locks": scene_plan._LOCKS,
}, questions=scene_plan._array(TEXT, 0, 12), procedural_formal=scene_plan._BOOL, anchors=scene_plan._array(ANCHOR, 1, 24),
   audience_brief=AUDIENCE_BRIEF, impossible_moment=scene_plan._array(IMPOSSIBLE_MOMENT, 1, 2),
   signature_detail=TEXT, element_specs=ELEMENT_SPECS)
SOURCE = scene_plan._object({"proposed_by": TEXT, "adopted_by": TEXT, "adopted_at": TEXT, "sha256": SHA256})
ADOPTED = scene_plan._object({key: DIRECTION["properties"][key] for key in FIELDS} | {
    "status": scene_plan._choice(("ADOPTED",)), "source": SOURCE,
}, questions=DIRECTION["properties"]["questions"], procedural_formal=scene_plan._BOOL,
    anchors=DIRECTION["properties"]["anchors"], audience_brief=AUDIENCE_BRIEF,
    impossible_moment=DIRECTION["properties"]["impossible_moment"],
    signature_detail=DIRECTION["properties"]["signature_detail"],
    element_specs=ELEMENT_SPECS,
    supersedes=scene_plan._object({"path": TEXT, "sha256": SHA256}))
GAP_REFERENCE = "缺參考圖"
GAP_COLOR = "缺 Lab/hex 色彩範圍"
GAP_SURFACE = "缺表面質感詞"


def direction_hash(direction):
    return scene_plan.checksum(direction | {"source": {
        key: value for key, value in direction["source"].items() if key != "sha256"
    }})


def validate_content(direction, spec):
    for beat in direction["emotional_arc"]:
        if len(ARC_POSITIONS.keys() & beat.keys()) != 1:
            raise ValueError("Each emotional arc beat needs exactly one shot or timeline frame")
        if "frame" in beat and beat["frame"] >= spec["locked"]["frames"]:
            raise ValueError("Emotional arc frame is outside the locked timeline")
    moments = direction.get("impossible_moment", [])
    if (len({row["moment"].strip() for row in moments}) != len(moments)
            or len({row["state_event"] for row in moments}) != len(moments)):
        raise ValueError("Impossible moments must be distinct")
    if any(not row[field].strip() for row in moments for field in ("moment", "plot_turn")):
        raise ValueError("Each impossible moment needs a visible action and plot turn")
    if "impossible_moment" in direction or "signature_detail" in direction:
        if not 1 <= len(moments) <= 2 or not direction.get("signature_detail", "").strip():
            raise ValueError("Use one or two impossible moments and one signature detail")
    validate_specs(direction)


def element_specs(direction):
    return list((direction or {}).get("element_specs") or [])


def spec_ids(direction):
    return [row["id"] for row in element_specs(direction)]


def specs_for(direction, shot=None):
    return [row for row in element_specs(direction) if not shot or row.get("shot") in (None, shot)]


def _ranges(value):
    return value[0] <= value[1]


def validate_specs(direction):
    """Structural checks only; missing content is reported by spec_gaps and blocks generation."""
    seen = set()
    for row in element_specs(direction):
        identity = row["id"]
        if identity in seen:
            raise ValueError(f"Duplicate element spec id: {identity}")
        seen.add(identity)
        for name, rule in (("lab", (row.get("color") or {}).get("lab")),
                           ("temperature_k", (row.get("light") or {}).get("temperature_k")),
                           ("subject_height", (row.get("composition") or {}).get("subject_height"))):
            if rule is None:
                continue
            keys = ("l", "a", "b") if name == "lab" else (None,)
            for key in keys:
                pair = rule[key] if key else rule
                if not _ranges(pair):
                    raise ValueError(f"{identity}: {name} needs an ordered inclusive range")
        if region := (row.get("color") or {}).get("region"):
            if region["x"] + region["width"] > 1 or region["y"] + region["height"] > 1:
                raise ValueError(f"{identity}: colour region must stay inside the frame")


def spec_gaps(direction):
    """What still blocks generation: every gap names the spec and the missing contract."""
    gaps = []
    for row in element_specs(direction):
        identity, kind = row["id"], row["kind"]
        color = row.get("color") or {}
        if kind == "material":
            if "reference" not in row:
                gaps.append(f"{identity}: {GAP_REFERENCE}")
            if not (color.get("hex") or color.get("lab")):
                gaps.append(f"{identity}: {GAP_COLOR}")
            if not row.get("surface"):
                gaps.append(f"{identity}: {GAP_SURFACE}")
        elif kind == "light":
            light = row.get("light") or {}
            if not (light.get("source") and light.get("direction")):
                gaps.append(f"{identity}: 缺光源與光向")
        elif kind == "prop":
            if not row.get("prop"):
                gaps.append(f"{identity}: 缺道具物件 ID")
            if "reference" not in row:
                gaps.append(f"{identity}: {GAP_REFERENCE}")
        elif kind == "composition" and not (row.get("composition") or {}).get("rule"):
            gaps.append(f"{identity}: 缺構圖規則")
    return gaps


def require_generation_spec(spec, shot=None):
    """Gate generation on a complete spec set; legacy directions without specs stay ungated."""
    direction = active(spec)
    if not element_specs(direction):
        return ()
    gaps = spec_gaps(direction)
    if gaps:
        raise ProduceError("Art direction element specs are incomplete; generation blocked: " + "; ".join(gaps))
    return specs_for(direction, shot)


def _spec_references(direction, work_directory):
    for row in element_specs(direction):
        if "reference" not in row:
            continue
        reference = row["reference"]
        visual.adopted_reference(work_directory / reference["receipt"], reference["sha256"])


def lab_from_rgb(red, green, blue):
    def linear(value):
        value /= 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    rr, gg, bb = (linear(value) for value in (red, green, blue))
    x = rr * 0.4124564 + gg * 0.3575761 + bb * 0.1804375
    y = rr * 0.2126729 + gg * 0.7151522 + bb * 0.0721750
    z = rr * 0.0193339 + gg * 0.1191920 + bb * 0.9503041
    xn, yn, zn = x / 0.95047, y / 1.0, z / 1.08883

    def f(value):
        return value ** (1 / 3) if value > 0.008856 else 7.787 * value + 16 / 116

    fx, fy, fz = f(xn), f(yn), f(zn)
    return [round(116 * fy - 16, 3), round(500 * (fx - fy), 3), round(200 * (fy - fz), 3)]


def lab_from_hex(value):
    return lab_from_rgb(int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16))


def _inside(lab, target):
    return all(target[name][0] <= value <= target[name][1] for name, value in zip(("l", "a", "b"), lab))


def _delta_e(lab, other):
    return math.sqrt(sum((left - right) ** 2 for left, right in zip(lab, other)))


def measure(image, specs):
    """Measure the document's colour and brightness contract from real pixels."""
    from PIL import Image, ImageStat

    with Image.open(image) as handle:
        frame = handle.convert("RGB")
        width, height = frame.size
        brightness = lab_from_rgb(*ImageStat.Stat(frame).mean)[0]
        elements = []
        for row in specs:
            if row["kind"] != "material":
                continue
            color = row.get("color") or {}
            region = color.get("region")
            if region:
                box = (round(region["x"] * width), round(region["y"] * height),
                       max(1, round((region["x"] + region["width"]) * width)),
                       max(1, round((region["y"] + region["height"]) * height)))
                average = ImageStat.Stat(frame.crop(box)).mean
            else:
                average = ImageStat.Stat(frame).mean
            lab = lab_from_rgb(*average)
            target = None
            within = None
            if color.get("lab"):
                target = [round(sum(color["lab"][name]) / 2, 3) for name in ("l", "a", "b")]
                within = _inside(lab, color["lab"])
            elif color.get("hex"):
                target = lab_from_hex(color["hex"][0])
                within = _delta_e(lab, target) <= 18
            elements.append({"id": row["id"], "lab": lab, "target_lab": target,
                             "delta_e": round(_delta_e(lab, target), 3) if target else None,
                             "within": within, **({"region": region} if region else {})})
    return {"brightness_l": brightness, "elements": elements}


def quality_moments(work_id, spec, direction, *, plan=None):
    """Resolve structured state events and their exact edit frames."""
    if not direction or not direction.get("impossible_moment"):
        return {}
    from clapperboard import object_continuity, theater_semantics

    if plan is None:
        plan = object_continuity.current_plan(work.manifest_path(work_id).parent.resolve(), spec)
    events = {theater_semantics._event_id(row["id"], row): row
              for row in plan.get("object_continuity", {}).get("changes", ())}
    moments = {}
    for moment in direction["impossible_moment"]:
        event = moment["state_event"]
        if event not in events:
            raise ValueError(f"Unknown theater state event: {event}")
        frame = events[event]["frame"]
        shot = next((row for row in plan["shots"] if row["start"] <= frame < row["end"]), None)
        if shot is None:
            raise ValueError(f"Theater state event is outside the edit timeline: {event}")
        moments.setdefault(shot["id"], []).append(moment | {"frame": frame,
                                                           "state_event_sha256": scene_plan.checksum(events[event])})
    return moments


def active(spec):
    direction = spec.get("art_direction")
    if direction is None:
        return None
    if not isinstance(direction, dict):
        raise ValueError("art_direction must be an object")
    if direction.get("status") != "ADOPTED":
        return None
    scene_plan._validate_shape(direction, ADOPTED, "art_direction")
    validate_content(direction, spec)
    if direction["source"]["sha256"] != direction_hash(direction):
        raise ValueError("Adopted art_direction SHA-256 does not match; use art-direction adopt")
    return direction


def anchor_references(direction, work_directory):
    return [visual.adopted_reference(work_directory / anchor["receipt"], anchor["sha256"])
            | {key: anchor[key] for key in ("kind", "name", "crop") if key in anchor}
            for anchor in (direction or {}).get("anchors", [])]


def version_hash(direction):
    return direction["source"]["sha256"] if direction else None


def context(direction, shot=None):
    if not direction:
        return {}
    result = {key: direction[key] for key in FIELDS}
    if "anchors" in direction:
        result["anchors"] = direction["anchors"]
    for key in QUALITY:
        if key in direction:
            result[key] = direction[key]
    if "element_specs" in direction:
        result["element_specs"] = direction["element_specs"]
    if "audience_brief" in direction:
        result["audience_brief"] = audience_brief(direction)
    if shot:
        result["emotional_arc"] = [beat for beat in direction["emotional_arc"] if (
            beat.get("shot") == shot["id"] or shot["start"] <= beat.get("frame", -1) < shot["end"])]
    return {"adopted_art_direction": result}


def audience_brief(direction):
    brief = (direction or {}).get("audience_brief", {})
    evidence = brief.get("evidence", "UNKNOWN")
    if isinstance(evidence, dict):
        evidence = {"authorized_feedback": "UNKNOWN", **evidence}
    return {**brief, "evidence": evidence}


def apply(plan, direction):
    if not direction:
        return plan
    ids = {shot["id"] for shot in plan["shots"]}
    if missing := {beat["shot"] for beat in direction["emotional_arc"] if "shot" in beat} - ids:
        raise ValueError(f"Emotional arc refers to unknown shots: {', '.join(sorted(missing))}; use timeline frames before shots exist")
    return {**plan, "schema": scene_plan.SCHEMA, "color_script": direction["color_script"],
            "art_direction_sha256": version_hash(direction)}


def _storyboard(path, production):
    filename = production.get("storyboard", "storyboard.json")
    if "storyboard" not in production and not (path.parent / filename).is_file():
        return None, []
    board = storyboard_renderer.source_file(path.parent.resolve(), filename, ".json")
    raw = board.read_bytes()
    return visual.digest(raw), json.loads(raw)["shots"]


def adopt(work_id, content, proposed_by, adopted_by, *, only_if_missing=False):
    scene_plan._validate_shape(content, DIRECTION, "art_direction")
    path = work.manifest_path(work_id)
    work.manifest(work_id)
    with path.with_name(".director.guard").open("a+b") as guard:
        _lock_guard(guard)
        spec = work.manifest(work_id)
        validate_content(content, spec)
        quality_moments(work_id, spec, content)
        anchor_references(content, path.parent)
        _spec_references(content, path.parent)
        named_beats = {beat["shot"] for beat in content["emotional_arc"] if "shot" in beat}
        if named_beats:
            _, shots = _storyboard(path, spec["production"])
            if missing := named_beats - {shot["id"] for shot in shots}:
                raise ValueError(f"Unknown emotional arc shots: {', '.join(sorted(missing))}; use timeline frames before shots exist")
        previous = active(spec)
        if previous and only_if_missing:
            return previous
        if previous and (content, proposed_by, adopted_by) == (
                {key: previous[key] for key in DIRECTION["properties"] if key in previous},
                previous["source"]["proposed_by"], previous["source"]["adopted_by"]):
            return previous
        source = {"proposed_by": proposed_by, "adopted_by": adopted_by,
                  "adopted_at": datetime.now(timezone.utc).isoformat()}
        direction = {**content, "status": "ADOPTED", "source": source}
        if previous:
            archive = path.with_name(f"art_direction.superseded-{version_hash(previous)}.json")
            raw = scene_plan.canonical(previous)
            direction["supersedes"] = {"path": archive.name, "sha256": visual.digest(raw)}
        source["sha256"] = direction_hash(direction)
        active(spec | {"art_direction": direction})
        if previous:
            if archive.exists():
                if archive.read_bytes() != raw:
                    raise ValueError(f"Archived art direction differs: {archive}")
            else:
                visual.write(archive, raw)
        write_json(path, spec | {"art_direction": direction})
    return direction


def _timecode(frame, fps):
    seconds, remainder = divmod(frame, fps)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}:{remainder:02}"


def _representatives(work_id, ids, fps, matches):
    folder = work.ROOT / "runs" / "works" / work_id
    configs = sorted(folder.glob("*/render/render_config.json"), key=lambda path: path.stat().st_mtime_ns,
                     reverse=True)
    frames = {}
    for path in configs:
        if len(frames) == len(ids):
            break
        try:
            config = json.loads(path.read_bytes())
            renderer = config.get("plugins", {}).get("renderer", {})
            for shot in renderer["shots"]:
                shot_id = shot["id"]
                if shot_id not in ids or shot_id in frames or not matches(renderer, shot):
                    continue
                try:
                    evidence, still = shot_review.evidence(path.parent, config, shot_id)
                except ProduceError:
                    continue
                frames[shot_id] = {"path": str(still), "sha256": evidence["sha256"],
                                   "frame": evidence["frame"], "timecode": _timecode(evidence["frame"], fps)}
        except (ProduceError, OSError, ValueError, KeyError, TypeError):
            continue
    return frames


def brief(work_id, shot_id=None, *, audience_query=None):
    from clapperboard import context_compile

    spec = work.manifest(work_id)
    direction = active(spec)
    packet = context_compile.compile_context(work_id, shot_id, "art", spec=spec, query=audience_query)
    fps = spec["locked"]["fps"]
    shots = []
    representatives = {}
    production = spec["production"]
    manifest = work.manifest_path(work_id)
    if "scene_plan" in production:
        path = storyboard_renderer.source_file(manifest.parent.resolve(),
                                              production["scene_plan"], ".json")
        plan = scene_plan.validate(visual.load(path), spec["locked"])
        shots = [shot for shot in plan["shots"] if shot_id in (None, shot["id"])]
        # A newly adopted direction has no corresponding pilot until its plan is refreshed.
        if plan.get("art_direction_sha256") == version_hash(direction):
            build = visual.load(path.with_name(scene_builder.BUILD))
            shared = scene_plan.shared_checksum(plan)
            checksums = {shot["id"]: scene_plan.checksum(shot) for shot in shots}

            def matches(renderer, shot):
                return (renderer.get("shared_sha256") == shared
                        and renderer.get("assets", {}) == build.get("assets", {})
                        and shot.get("plan_sha256") == checksums[shot["id"]])

            representatives = _representatives(work_id, checksums.keys(), fps, matches)
    else:
        board_sha, board_shots = _storyboard(manifest, production)
        if board_shots:
            ranges = storyboard_renderer.shot_ranges({"shots": board_shots}, spec["locked"]["frames"])
            cursor = 0
            for source, bounds in zip(board_shots, ranges):
                end = cursor + bounds["end_frame"] - bounds["start_frame"] + 1
                if shot_id in (None, bounds["id"]):
                    shots.append({"id": bounds["id"], "description": source.get("description", ""),
                                  "start": cursor, "end": end})
                cursor = end
            frame_starts = {shot["id"]: shot["start_frame"] for shot in ranges}
            scene_sha = (sha256(storyboard_renderer.source_file(manifest.parent.resolve(), production["scene"], ".blend"))
                         if "scene" in production else None)
            representatives = _representatives(
                work_id, {shot["id"] for shot in shots}, fps,
                lambda renderer, shot: (renderer["storyboard"]["sha256"] == board_sha
                                        and renderer["scene"]["sha256"] == scene_sha))
            for shot in shots:
                still = representatives.get(shot["id"])
                if still:
                    output_frame = shot["start"] + still["frame"] - frame_starts[shot["id"]]
                    still["timecode"] = _timecode(output_frame, fps)
    if shot_id and not shots:
        raise ProduceError(f"Unknown shot: {shot_id}")
    return {"work": work_id, "intent": packet["context"]["intent"], "fps": fps,
            "art_direction": direction, "spec_gaps": spec_gaps(direction),
            "open_questions": packet["context"]["open_questions"],
            "audience_brief": audience_brief(direction),
            **({"audience_research": visual.audience_matches(audience_query)} if audience_query else {}),
            "compiled_context": context_compile.provenance(packet), "context_text": packet["text"],
            "shots": [{"id": shot["id"], "description": shot["description"][:800],
                       "start_timecode": _timecode(shot["start"], fps),
                       "end_timecode_exclusive": _timecode(shot["end"], fps),
                       "representative": representatives.get(shot["id"])} for shot in shots]}


def lesson(work_id, note, evidence, license_name="local-use", library=None):
    spec = work.manifest(work_id)
    if not visual.normalize(note) or not license_name.strip():
        raise ValueError("Supply a lesson and its license")
    path = evidence.resolve(strict=True)
    checksum = sha256(path)
    if path.suffix.lower() == ".json":
        receipt = visual.load(path)
        if not isinstance(receipt, dict) or not str(receipt.get("schema", "")).startswith("clapperboard-receipt/"):
            raise ValueError("Evidence JSON must be a delivery receipt")
    elif path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".exr"}:
        raise ValueError("Evidence must be a frame or a delivery receipt")
    provenance = {"path": str(path), "sha256": checksum, "origin": f"work:{work_id}",
                  "license": license_name, "version": version_hash(active(spec)) or "1"}
    return visual.add_art_lesson(library or visual.ROOT / "knowledge" / "sources", note, provenance)


ART_TIMEOUT_SECONDS = 900


@director_providers.exclusive
def advise(work_id, action, note="", *, timeout=ART_TIMEOUT_SECONDS, resume=None, take=None, production=False):
    """Ask the primary director for artistic advice and keep human adoption explicit."""
    from clapperboard import context_compile

    if not 1 <= timeout <= 3600:
        raise ValueError("藝術任務逾時須介於 1 到 3600 秒")
    spec = work.manifest(work_id)
    direction = active(spec)
    if action == "review":
        if not direction:
            raise ProduceError("Adopt an art direction before asking for an artistic review")
        task = "art_review"
        schema = scene_plan._object({"assessment": TEXT, "suggestions": scene_plan._array(TEXT, 0, 12)})
        instruction = "Review the adopted style and the supplied shot context. Offer advice only; do not alter decisions."
    else:
        task = "art_revision" if direction else "art_direction"
        schema = DIRECTION
        recipient = "director-led production" if production else "human adoption"
        instruction = (f"Propose an artistic direction for {recipient}. Use the locked timeline, propose no new "
                       "locks and preserve existing locks.")
    if resume:
        pending = director_receipts.retry_receipt(work_id, resume, task)
        notes = [arg.removeprefix("--note=") for arg in pending["retry_command"] if arg.startswith("--note=")]
        if len(notes) != 1 or (note and note != notes[0]):
            raise ValueError("接續必須沿用待辦收據的藝術簡報")
        note = notes[0]
        saved_take = next((arg.removeprefix("--take=") for arg in pending["retry_command"]
                           if arg.startswith("--take=")), None)
        if take is not None and take != saved_take:
            raise ValueError("接續必須使用相同試拍")
        take = saved_take
    instruction += " Treat research and candidate examples as advice, with artistic choices subject to adoption."
    if action != "review":
        instruction += (" When structured theater state events exist, name one or two impossible moments as "
                        "moment, plot_turn and state_event using their existing event IDs, plus one signature_detail. "
                        "When no state events exist, leave both fields unset. Never invent an event ID.")
        instruction += (" Express every key material, light source, prop identity and composition rule as "
                        "element_specs: material needs a reference receipt, a hex or Lab range and surface words; "
                        "light needs source and direction; prop needs its object ID and a reference; composition "
                        "needs its rule.")
    packet = context_compile.compile_context(work_id, task="review" if action == "review" else "art", spec=spec,
                                             query=f"{spec['premise']} {note}" if note else None)
    if action == "propose" and not packet["context"].get("plan_ref"):
        schema = {**DIRECTION, "properties": {**DIRECTION["properties"],
                  "emotional_arc": scene_plan._array(ARC_BY_POSITION["frame"], 1, 24)}}
        instruction += " Use only frame positions in the emotional arc until shots are locked."
    if action == "propose" and director_providers.selection(spec)["provider"] == director_providers.BASALT:
        locks = (direction or {}).get("locks", {})
        # Fix policy-owned values in the same schema that the provider decodes and the core validates.
        schema = {**schema, "properties": {**schema["properties"], "locks": scene_plan._object(
            {name: {"type": "boolean", "const": value} for name, value in locks.items()})}}
    if production:
        instruction += (" Form the art direction for immediate director-led production. Describe consistent "
                        "physical characters, wardrobe, locations and props. Do not invent files or approvals.")
        schema = {**schema, "properties": {name: rule for name, rule in schema["properties"].items()
                                          if name not in ("anchors", "procedural_formal")}}
    request = context_compile.director_request(packet, instruction, {"note": note}) | {"schema_name": task}
    if take is not None:
        if action != "review":
            raise ValueError("--take applies to artistic review")
        run = work.run_dir(work_id, take).resolve()
        sheet = work.external_path(run, "pilot_contact.jpg")
        request["review_images"] = {"pilot": {"path": str(sheet), "sha256": sha256(sheet)}}
    settings = director_providers.receipt_selection(spec, include_history=True)
    key = director_receipts.key(work_id, task, {"request": request, "schema": schema, "director": settings})

    def validate(result):
        scene_plan._validate_shape(result, schema, task)
        if action == "propose":
            validate_content(result, spec)
            quality_moments(work_id, spec, result)
            if result["locks"] != (direction["locks"] if direction else {}):
                raise ValueError("Keep the adopted creative locks unchanged")
        return result

    saved = director_receipts.load(work_id, key)
    if saved is not None:
        try:
            validated = validate(saved["plan"])
        except (ValueError, TypeError, KeyError):
            pass
        else:
            director_receipts.reuse(work_id, key)
            return {**saved["report"], "result": validated, "key": key, "cache_reused": True}
    session = director_providers.Session(spec, timeout=timeout,
                                        progress_dir=director_receipts.attempt_directory(work_id, key))
    try:
        result = session.perform(task, request, schema, validate=validate, stage="art_review" if action == "review" else "plan")
    except (ProduceError, ValueError) as error:
        retry = [sys.executable, "-m", "clapperboard", "art-direction", action, work_id, f"--note={note}"]
        if take is not None:
            retry.append(f"--take={take}")
        if timeout != ART_TIMEOUT_SECONDS:
            retry.extend(("--timeout", str(timeout)))
        reason = "invalid_response" if isinstance(error, ValueError) else "unavailable"
        context = request["context_provenance"]
        provider = getattr(session, "last_provider", None)
        if provider:
            context = {**context, "provider": provider, "failure": str(error)[:500], "stage_providers": session.stage_routes}
        director_receipts.pending(work_id, key, task, retry, getattr(error, "reason", reason),
                                  context=context, resumed_from=resume)
        raise
    report = {"work": work_id, "task": task, "director": session.receipt(), "context": session.context_provenance}
    if resume:
        report["resumed_from"] = resume
    director_receipts.save(work_id, key, task, result, report)
    return {**report, "result": result, "key": key}


def main(command, argv):
    parser = argparse.ArgumentParser(prog=f"clapperboard {command}")
    if command == "art-brief":
        parser.add_argument("work")
        parser.add_argument("--shot")
        parser.add_argument("--audience-query", help="依輪次或主題查詢受眾研究")
    else:
        actions = parser.add_subparsers(dest="action", required=True)
        if command == "art-direction":
            required = ", ".join(DIRECTION["required"])
            action = actions.add_parser("adopt", description=f"採納美術方向 JSON。必填欄位為 {required}。",
                                        epilog=("emotional_arc 的每個節拍須含 emotion，並指定 shot 或 frame。"
                                                "locks 可設定 palette、lighting_setup、framing、timing。"
                                                "impossible_moment 為 1–2 個，每項含 moment、plot_turn、state_event"
                                                "（既有劇場狀態事件 ID，例如 hero~12）；"
                                                "signature_detail 為一個貫穿全片的私人細節。"
                                                "element_specs 每項須含 id、kind、element：材質需 reference、"
                                                "color（hex 或 Lab 範圍）與 surface 質感詞；光源需 light.source 與 "
                                                "light.direction；道具需 prop 物件 ID 與 reference；構圖需 composition.rule。"
                                                "缺項會阻止進入生成，art-brief 會列出 spec_gaps。"
                                                "anchors 每項須含 kind、receipt、sha256。receipt 可用絕對路徑或作品相對路徑。"
                                                "audience_brief 可含 audience、"
                                                "promise、story、emotion、art、format、reuse、evidence。"
                                                "evidence 可記錄 rounds（R01–R60）與 authorized_feedback。"
                                                "只填已授權的真實回饋，無證據時填 UNKNOWN。"))
            action.add_argument("work")
            proposal = actions.add_parser("propose")
            review = actions.add_parser("review")
            review.add_argument("--take", help="使用作品的覆審供應者讀取此 take 的試拍接觸表")
            fitted_review = actions.add_parser("review-fit", help="合併覆審擬合試拍與定錨候選")
            fitted_review.add_argument("work")
            fitted_review.add_argument("--take", required=True)
            fitted_review.add_argument("--candidates", default="anchor-candidates",
                                       help="作品目錄下的候選組名稱")
            fitted_review.add_argument("--previous-review", metavar="RECEIPT_KEY",
                                       help="用同作品前次已完成的本機 Qwen4 擬合覆審收據比對判決")
            user_review = actions.add_parser("review-fit-user", help="檢視待覆審擬合試拍，或記錄使用者判決")
            user_review.add_argument("work")
            user_review.add_argument("--take", required=True)
            user_review.add_argument("--item", help="fit 或定錨候選的 ID")
            user_review.add_argument("--decision", choices=("ADOPT", "REVISE"))
            user_review.add_argument("--reviewer", help="使用者姓名")
            user_review.add_argument("--reason", help="判決理由")
            user_review.add_argument("--change", help="REVISE 的具體修改")
            user_review.add_argument("--evidence", help="檢視時取得的 evidence_sha256")
            for advisory in (proposal, review):
                advisory.add_argument("work")
                advisory.add_argument("--note", default="")
                advisory.add_argument("--timeout", type=int, default=ART_TIMEOUT_SECONDS,
                                      help="等候藝術建議的秒數（預設 900）")
                advisory.add_argument("--resume", help="沿用待辦收據中的藝術簡報")
            action.add_argument("direction", type=Path)
            action.add_argument("--proposed-by", required=True)
            action.add_argument("--adopted-by", required=True)
        else:
            action = actions.add_parser("add")
            action.add_argument("work")
            action.add_argument("--note", required=True)
            action.add_argument("--evidence", required=True, type=Path)
            action.add_argument("--license", default="local-use")
            action.add_argument("--library", type=Path)
    args = parser.parse_args(argv)
    try:
        if command == "art-brief":
            result = brief(args.work, args.shot, audience_query=args.audience_query)
        elif command == "art-direction":
            if args.action == "adopt":
                result = adopt(args.work, visual.load(args.direction), args.proposed_by, args.adopted_by)
            elif args.action == "review-fit":
                from clapperboard import plan_fit

                result = plan_fit.review(args.work, args.take, candidate_set=args.candidates,
                                         previous_review=args.previous_review)
            elif args.action == "review-fit-user":
                from clapperboard import plan_fit

                fields = (args.evidence, args.item, args.decision, args.reviewer, args.reason)
                if any(value is not None for value in (*fields, args.change)):
                    if not all(fields):
                        raise ValueError("寫入需提供 --evidence、--item、--decision、--reviewer 與 --reason")
                    result = plan_fit.user_decision(args.work, args.take, *fields, args.change or "")
                else:
                    result = plan_fit.user_review(args.work, args.take)
                    if result is None:
                        raise ValueError("找不到此 take 的擬合試拍待覆審收據")
            else:
                result = advise(args.work, args.action, args.note, timeout=args.timeout, resume=args.resume,
                                take=getattr(args, "take", None))
        else:
            result = lesson(args.work, args.note, args.evidence, args.license, args.library)
    except (ProduceError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
