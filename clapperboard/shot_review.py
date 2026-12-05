"""Record human decisions against verified storyboard pilot frames."""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import tempfile
from datetime import datetime, timezone
from hashlib import sha256 as hash_bytes
from pathlib import Path

from clapperboard import headless, object_continuity, plugins, storyboard_renderer, visual, work
from clapperboard.produce import ProduceError, _lock_guard, sha256, write_json


def _load(path):
    return json.loads(path.read_bytes())


def _shot(config, shot_id):
    shots = config["plugins"]["renderer"]["shots"]
    for index, shot in enumerate(shots):
        if shot["id"] == shot_id:
            return index, shot
    raise ProduceError(f"Unknown shot: {shot_id}")


def evidence(run, config, shot_id):
    index, shot = _shot(config, shot_id)
    middle = (shot["start_frame"] + shot["end_frame"]) // 2
    if "image_first" in config:
        from clapperboard.image_first import motion_record

        motion = motion_record(config, shot_id)
        if motion is None:
            raise ProduceError(f"{shot_id}: no generated motion in this take")
        checksums = motion["frames"]
        if len(checksums) != shot["end_frame"] - shot["start_frame"] + 1:
            raise ProduceError("Motion frame count differs from the locked shot")
        checksum = checksums[middle - shot["start_frame"]]
        still = work.external_path(work.renderer_work_dir(run), f"pilot/shot_{index:04}.png")
        receipt = work.external_path(run, "image-first.receipt.json")
        if sha256(receipt) != motion["receipt_sha256"] or not still.is_file() or sha256(still) != checksum:
            raise ProduceError("Motion receipt or representative frame does not match")
        return {"purpose": visual.FORMAL_VISUAL, "frame": middle, "sha256": checksum,
                "receipt_sha256": motion["receipt_sha256"]}, still
    output = work.renderer_work_dir(run)
    cache = work.external_path(output, f"cache/{shot['cache_key']}/{middle}.png")
    still = work.external_path(output, f"pilot/shot_{index:04}.png")
    checksum = storyboard_renderer.verified_hash(cache)
    if not checksum or not still.is_file() or sha256(still) != checksum:
        raise ProduceError(f"{shot_id}: no verified pilot frame; run pilot")
    result = {"cache_key": shot["cache_key"], "frame": middle, "sha256": checksum}
    if contract := shot.get("object_continuity"):
        if not object_continuity.verify_frame(cache, contract, middle, checksum):
            raise ProduceError(f"{shot_id}: deterministic object evidence is missing; rerun pilot")
        result["object_continuity"] = object_continuity.at_frame(contract, middle)
    return result, still


def record_path(run, shot_id):
    return work.external_path(run, f"review/shots/{shot_id}.json")


def shot_diagnostics(run, config, shot_id):
    from clapperboard import reference_motion

    diagnostics = {}
    if (path := reference_motion.path_for(run, shot_id)) is not None and path.is_file():
        info, _ = evidence(run, config, shot_id)
        if reference := reference_motion.read(run, shot_id, info):
            diagnostics["reference_motion"] = reference
    if "image_first" not in config:
        return diagnostics
    evidence(run, config, shot_id)
    receipt = _load(work.external_path(run, "image-first.receipt.json"))
    shot = receipt.get("shots", {}).get(shot_id, receipt)
    warnings = [warning for key in ("motion_framing", "seam_evidence")
                for warning in shot.get(key, {}).get("warnings", [])]
    if warnings:
        diagnostics["warnings"] = warnings
    if reviews := shot.get("character_consistency"):
        diagnostics["character_consistency"] = reviews
    return diagnostics


def accepted(run, config, work_id, take, shot_id):
    path = record_path(run, shot_id)
    if not path.is_file():
        return None
    raw = path.read_bytes()
    record = json.loads(raw)
    if (record.get("schema"), record.get("work"), record.get("take"), record.get("shot")) != (
            "clapperboard-shot-review/1", work_id, take, shot_id):
        return None
    events = [event for event in record["events"] if event["action"] in {"adopt", "note"}]
    if not events or events[-1]["action"] != "adopt":
        return None
    current, _ = evidence(run, config, shot_id)
    decision = events[-1]
    if not formal_eligible(current, work_id):
        return None
    if decision["representative"] != current or not decision["by"].strip():
        return None
    frame = work.external_path(run, decision["still"])
    if not frame.is_file() or sha256(frame) != current["sha256"]:
        return None
    return {"review": str(path), "review_sha256": hash_bytes(raw).hexdigest(),
            "decision": decision, "representative_path": str(frame)}


def assert_unlocked(work_id, shot_id, plan_hash):
    root = work.ROOT / "runs" / "works" / work_id
    events = []
    for path in root.glob(f"*/render/review/shots/{shot_id}.json"):
        events.extend(event for event in _load(path)["events"]
                      if event.get("plan_shot_sha256") == plan_hash and event["action"] in {"lock", "unlock"})
    if events and max(events, key=lambda event: event["at"])["action"] == "lock":
        raise ProduceError(f"Shot is locked in pilot review: {shot_id}; use shot-review --unlock")


def formal_eligible(info, work_id):
    if info.get("purpose") == visual.FORMAL_VISUAL:
        return True
    from clapperboard import art_direction

    direction = art_direction.active(work.manifest(work_id))
    return bool(direction and direction.get("procedural_formal"))


def configuration(run):
    path = work.external_path(run, "render_config.json")
    if not path.is_file():
        raise ProduceError("Take has no pilot; run pilot first")
    config = _load(path)
    renderer = config.get("plugins", {}).get("renderer", {})
    from clapperboard.image_first import MOTION_RENDERER

    if renderer.get("name") == MOTION_RENDERER and "image_first" in config:
        reference = renderer["storyboard"]
        if sha256(Path(reference["path"])) != reference["sha256"]:
            raise ProduceError("Generated take storyboard changed")
        return config
    if renderer.get("name") != plugins.STORYBOARD:
        raise ProduceError("Shot review requires storyboard or image-first take evidence")
    work.verify_storyboard(config)
    return config


def _comparison(run, folder, earlier_take, previous, current, shot_id):
    previous_info, before = previous
    current_info, after = current
    name = f"{shot_id}-{previous_info['sha256'][:16]}-{current_info['sha256'][:16]}.png"
    target = work.external_path(run, f"review/shots/{name}")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        output = Path(tmp) / "comparison.png"
        subprocess.run([str(work.FFMPEG), "-hide_banner", "-loglevel", "error", "-nostdin",
                        "-i", str(before), "-i", str(after), "-filter_complex_threads", "1",
                        "-filter_complex", "[0:v][1:v]hstack=inputs=2", "-frames:v", "1",
                        str(output)], check=True, capture_output=True, timeout=30,
                       encoding="utf-8", errors="replace", **headless.options())
        if sha256(before) != previous_info["sha256"] or sha256(after) != current_info["sha256"]:
            raise ProduceError("Pilot changed during comparison; retry")
        output.replace(target)
    return {"before_take": earlier_take, "before": previous_info, "after": current_info,
            "path": target.relative_to(run).as_posix(), "sha256": sha256(target)}


def note_scope(shot, frame_range=None, region=None):
    if frame_range is None and not region:
        return None
    if frame_range is None:
        raise ValueError("A region requires an explicit frame range")
    start, end = map(int, frame_range)
    if not shot["start_frame"] <= start < end <= shot["end_frame"] + 1:
        raise ValueError("Note range must lie within the locked shot")
    result = {"in": start, "out": end}
    if region:
        box = tuple(map(float, region.split(",")))
        if len(box) != 4 or any(not math.isfinite(value) or not 0 <= value <= 1 for value in box):
            raise ValueError("Region must be normalized X,Y,W,H")
        x, y, width, height = box
        if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
            raise ValueError("Region must fit inside the picture")
        result["region"] = list(box)
    return result


def review(work_id, take, shot_id, reviewer, action, note=None, compare=None, *, respect_lock=False,
           frame_range=None, region=None):
    if not reviewer.strip() or note is not None and not note.strip():
        raise ValueError("Reviewer and supplied note must contain text")
    run = work.run_dir(work_id, take)
    manifest = work.manifest_path(work_id)
    with manifest.with_name(".director.guard").open("a+b") as guard:
        _lock_guard(guard)
        config = configuration(run)
        _, shot = _shot(config, shot_id)
        if (frame_range is not None or region) and (action != "note" or note is None):
            raise ValueError("A frame or region annotation requires a review note")
        scope = note_scope(shot, frame_range, region)
        if respect_lock and action in {"adopt", "note"}:
            assert_unlocked(work_id, shot_id, shot.get("plan_sha256"))
        info, still = evidence(run, config, shot_id)
        purpose = info.get("purpose", visual.CONTROL_VISUAL)
        if action == "adopt":
            visual.require_formal(purpose, formal_eligible(info, work_id))
        path = record_path(run, shot_id)
        path.parent.mkdir(exist_ok=True)
        snapshot = work.external_path(run, f"review/shots/{shot_id}-{info['sha256']}.png")
        storyboard_renderer.materialize(still, snapshot, info["sha256"])
        record = _load(path) if path.is_file() else {
            "schema": "clapperboard-shot-review/1", "work": work_id, "take": take,
            "shot": shot_id, "events": [],
        }
        event = {"action": action, "by": reviewer, "at": datetime.now(timezone.utc).isoformat(),
                 "representative": info, "still": snapshot.relative_to(run).as_posix(),
                 "plan_shot_sha256": shot.get("plan_sha256"), "purpose": purpose}
        event.update(shot_diagnostics(run, config, shot_id))
        if note is not None:
            event["note"] = note
        if scope is not None:
            event["scope"] = scope
            event["action"] = "annotation"
        if compare:
            earlier = work.run_dir(work_id, compare)
            if earlier == run:
                raise ProduceError("Specify a different take for comparison")
            previous = evidence(earlier, configuration(earlier), shot_id)
            event["comparison"] = _comparison(run, path.parent, compare, previous, (info, snapshot), shot_id)
        if evidence(run, configuration(run), shot_id)[0] != info:
            raise ProduceError("Pilot changed during review; retry")
        record["events"].append(event)
        write_json(path, record)
    return {"review": str(path), **event}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="clapperboard shot-review",
        description="記錄逐鏡指示、鎖定、前後對照或採納。審閱與代表幀存於 take 的 review/shots/。",
        epilog="一般審閱須提供 --take、--reviewer 與指示、動作或對照 take。人物判讀用 --character-only。",
    )
    parser.add_argument("work")
    parser.add_argument("--take")
    parser.add_argument("--shot", required=True)
    parser.add_argument("--reviewer")
    parser.add_argument("--character-only", action="store_true", help="Show the latest still's advisory character review")
    parser.add_argument("--note", help="審閱結論或修改指示")
    parser.add_argument("--compare-to", help="較早的對照 take，可搭配 --adopt")
    parser.add_argument("--note-range", nargs=2, type=int, metavar=("IN", "OUT"),
                        help="版本化修改指示的作品幀區間，排除 OUT")
    parser.add_argument("--note-region", metavar="X,Y,W,H", help="與 --note-range 搭配的 0–1 畫面座標")
    parser.add_argument("--motion-reference", type=Path, help="以本機影片幀區間建立鏡內運動證據")
    parser.add_argument("--reference-range", nargs=2, type=int, metavar=("IN", "OUT"))
    parser.add_argument("--motion-vision", action="store_true", help="以本機 Qwen4 判讀運動證據")
    parser.add_argument("--endpoint", help="本機 Qwen4 端點")
    actions = parser.add_mutually_exclusive_group()
    for action in ("lock", "unlock", "adopt"):
        actions.add_argument(f"--{action}", dest="action", action="store_const", const=action)
    args = parser.parse_args(argv)
    try:
        if args.motion_reference:
            from clapperboard import ai_review, reference_motion

            if (not args.take or not args.reference_range or args.character_only or args.action
                    or args.note or args.note_range or args.note_region or args.reviewer or args.compare_to
                    or args.endpoint and not args.motion_vision):
                parser.error("Use --motion-reference with --take and --reference-range, separately from decisions")
            run = work.run_dir(args.work, args.take)
            config = configuration(run)
            info, _ = evidence(run, config, args.shot)
            endpoint = (args.endpoint or ai_review.DEFAULT_BASALT_ENDPOINT) if args.motion_vision else None
            result = reference_motion.measure(run, args.shot, info, args.motion_reference,
                                              *args.reference_range, endpoint)
        elif args.reference_range or args.motion_vision or args.endpoint:
            parser.error("Reference review options require --motion-reference")
        elif args.character_only:
            from clapperboard import character_consistency

            if args.take or args.reviewer or args.action or args.note or args.compare_to or args.note_range or args.note_region:
                parser.error("Use --character-only without take review options")
            result = character_consistency.candidate_report(args.work, args.shot)
            if result is None:
                raise ValueError("No character comparison is recorded for this shot")
        else:
            if not args.take or not args.reviewer or not (args.action or args.note or args.compare_to):
                parser.error("Specify --take, --reviewer and a decision, note or comparison")
            result = review(args.work, args.take, args.shot, args.reviewer,
                            args.action or ("note" if args.note else "compare"), args.note, args.compare_to,
                            frame_range=args.note_range, region=args.note_region)
    except (ValueError, OSError, ProduceError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
