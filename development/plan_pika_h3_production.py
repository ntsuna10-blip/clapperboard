"""Validate the adopted H3 story, prompt roles, material pins and frame budget."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from comfy_h3 import native_length, reference_slots, validate_prompt
from comfy_reconcile import json_sha256
from development.local_comfy_trial import write_new
from episode_animatic import bounded_read
from story_production import StoryProduction, read_source
from video_conform import conform_indices


def planned_shot(row, shot, assets):
    first, end = shot.start_frame, shot.end_frame
    if (row["shot"], row["start_frame"], row["end_frame"]) != (shot.number, first, end):
        raise ValueError(f"Prompt timeline differs from the adopted shot {shot.number}")
    native = native_length(end - first)
    if row["native_frames"] != native:
        raise ValueError(f"Incorrect native frame count for shot {shot.number}")
    ref, fl = row["ref2va"], row["fl2va"]
    supplied = {key: value.split(" ", 1)[0] for key, value in ref["references"].items()}
    refs, ends = (reference_slots(mode, shot.number) for mode in ("ref2va", "fl2va"))
    if supplied != {str(index): slot for index, slot in enumerate(refs, 1)} or fl["references"] != {
        str(index): slot for index, slot in enumerate(ends, 1)
    }:
        raise ValueError(f"Reference order differs for shot {shot.number}")
    for mode in ("ref2va", "fl2va"):
        try:
            validate_prompt(mode, row[mode]["prompt"], native)
        except ValueError as error:
            raise ValueError(f"Shot {shot.number}: {error}") from None
    requested = sorted(set(refs) | set(ends))
    missing = [slot for slot in requested if slot not in assets]
    indices = conform_indices(native, end - first)
    return {"shot": shot.number, "start_frame": first, "end_frame": end,
            "delivery_frames": len(indices), "native_frames": native, "frames_to_remove": native - len(indices),
            "conform_index_sha256": json_sha256(indices), "missing_or_invalid": missing,
            "assets": {slot: {"operation_id": assets[slot]["operation_id"], "sha256": assets[slot]["asset"]["sha256"]}
                       for slot in requested if slot in assets},
            "prompt_sha256": {mode: sha256(row[mode]["prompt"].encode()).hexdigest() for mode in ("ref2va", "fl2va")}}


def plan(data, package):
    operation = package["story_operation_id"]
    uri = (data / "receipts.sqlite3").resolve(strict=True).as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        source, draft = read_source(db, operation)
        if draft is None:
            return source
        approved = StoryProduction.preflight(db, operation)["assets"]
    if draft.fps != 24:
        raise ValueError("Expected a 24 fps storyboard")
    rows = [planned_shot(row, shot, approved) for row, shot in zip(package["shots"], draft.shots, strict=True)]
    count = sum(not row["missing_or_invalid"] for row in rows)
    return {**source, "status": "PREFLIGHT_ONLY", "fps": draft.fps, "aspect_ratio": draft.aspect_ratio,
            "delivery_frames": draft.total_frames, "shots_total": len(rows), "shots_with_bound_assets": count,
            "conform_policy": "Uniform endpoint-preserving frame selection; inspect motion after conformance.",
            "shots": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("data-dir", "prompts", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    result = plan(args.data_dir, json.loads(bounded_read(args.prompts.absolute(), 128 * 1024)))
    write_new(args.output, result)
    print(json.dumps({key: result[key] for key in ("status", "delivery_frames", "shots_total", "shots_with_bound_assets")
                      if key in result}, ensure_ascii=False))
