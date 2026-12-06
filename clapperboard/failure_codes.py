"""Structured revision codes that bind every REVISE to a concrete input change.

A prompt rewrite alone cannot clear a REVISE: the director must name the input it will
replace, mask, retime or re-scope. The same code vocabulary is used by the theater
preview, the candidate cascade and the experience index, so a failure can be traced
from the first preview through to the adopted take.
"""
from __future__ import annotations

CODES = ("identity", "spatial", "motion", "temporal", "material", "light", "prop", "audio", "pacing")

# The only accepted correction per code. Every action changes an input, not the prompt.
FIXES = {
    "identity": ("replace_reference", "add_identity_anchor", "scoped_visual"),
    "spatial": ("fix_layout", "add_mask_depth", "reblock_camera"),
    "motion": ("change_control_motion", "add_motion_reference", "scoped_visual"),
    "temporal": ("retime_frames", "change_keyframes"),
    "material": ("replace_material_reference", "change_surface_spec", "scoped_visual"),
    "light": ("change_light_reference", "change_light_setup"),
    "prop": ("replace_prop_reference", "bind_prop_id", "scoped_visual"),
    "audio": ("change_audio_cue", "replace_audio_source"),
    "pacing": ("retime_cut", "change_edit_cadence"),
}
ACTIONS = tuple(sorted({action for actions in FIXES.values() for action in actions}))
REDO_LIMIT = 3
MAX_FAILURES = 4


def schema(spec_ids=(), shot_ids=(), limit=MAX_FAILURES):
    """JSON schema for a REVISE failure list, narrowed to the work's specs and shots."""
    from clapperboard import scene_plan

    properties = {
        "code": scene_plan._choice(CODES),
        "action": scene_plan._choice(ACTIONS),
        "element": (scene_plan._choice(tuple(spec_ids)) if spec_ids else scene_plan._string(120)),
        "input": scene_plan._string(300),
        "frame": scene_plan._FRAME,
    }
    properties["shot"] = scene_plan._choice(tuple(shot_ids)) if shot_ids else scene_plan._string(48)
    return scene_plan._array(scene_plan._object(properties, note=scene_plan._string(240)), 1, limit)


def validate(items, *, spec_ids=(), shot_ids=(), frames=None):
    """Reject unknown codes, prompt-only corrections and elements outside the specs."""
    spec_ids, shot_ids = set(spec_ids), set(shot_ids)
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_FAILURES:
        raise ValueError(f"A REVISE needs 1 to {MAX_FAILURES} structured failures")
    checked = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each failure must be an object")
        code, action, element = item.get("code"), item.get("action"), item.get("element")
        shot, frame, named = item.get("shot"), item.get("frame"), item.get("input")
        if code not in FIXES:
            raise ValueError(f"Unknown failure code: {code}")
        if action not in FIXES[code]:
            raise ValueError(f"{code} needs one of {', '.join(FIXES[code])}; prompt wording is not an input fix")
        if not isinstance(element, str) or not element.strip():
            raise ValueError("Each failure must name the visible element")
        if spec_ids and element not in spec_ids:
            raise ValueError(f"Failure element {element} is not an adopted 元素規格")
        if shot_ids and shot not in shot_ids:
            raise ValueError(f"Failure shot {shot} is not a shot in this review")
        if not isinstance(named, str) or not named.strip():
            raise ValueError("Each failure must name the concrete input it will change")
        if type(frame) is not int or frame < 0 or (frames is not None and frame >= frames):
            raise ValueError("Each failure needs a frame inside the reviewed timeline")
        checked.append({"code": code, "action": action, "element": element.strip(), "shot": shot,
                        "frame": frame, "input": named.strip(),
                        **({"note": item["note"].strip()} if item.get("note", "").strip() else {})})
    return checked


def summary(failures):
    return [f"{row['code']}:{row['action']}@{row['shot']}#{row['frame']}:{row['element']}"
            for row in failures]


def redo_count(work_id, shot_id):
    """Completed final reviews that sent this shot back, one round per receipt."""
    from clapperboard import director_receipts

    return sum(1 for receipt in director_receipts.for_tasks(work_id, "candidate_review_t2")
               if any(row.get("shot") == shot_id and row.get("decision") == "REVISE"
                      for row in (receipt.get("plan") or {}).get("decisions", [])))


def require_redo_budget(work_id, shot_id, *, limit=REDO_LIMIT):
    """Stop a fourth blind retry and hand the decision back to the director."""
    from clapperboard.produce import ProduceError

    count = redo_count(work_id, shot_id)
    if count >= limit:
        raise ProduceError(f"{shot_id}: {count} 次重做已達上限 {limit}；回報 Claude 決定改輸入、換路線或停拍")
    return count
