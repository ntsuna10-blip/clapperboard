"""Locate story QC findings and replace only confirmed faulty video shots."""
import argparse
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path

from pydantic import UUID4

from content_index import digest_json
from job_queue import JobQueue
from media_runtime import MAX_VIDEO_BYTES
from story_candidate import operation_id
from story_cut import Cut, CutReceipts, SaveCut, inventory
from story_draft import Record
from story_review import AUDIO_NAME, SUBTITLE_NAME, VIDEO_NAME, bundle_dir, read_receipt, story_video_file
from story_review_stream import locked_read
from vision_batches import read_batch


class RepairQuery(Record):
    review_operation_id: UUID4
    vision_operation_id: UUID4 | None = None


def freeze_locations(receipt):
    """Map detector intervals to overlapping half-open storyboard intervals."""
    fps = receipt["fps"]
    spans = receipt["technical_checks"].get("suspected_freeze_intervals_ms", [])
    return [
        {"shot": shot["shot"], "operation_id": shot["operation_id"],
         "provider_job_id": shot["provider_job_id"],
         "start_ms": start, "end_ms": end}
        for start, end in spans
        for shot in receipt["shots"]
        if start * fps < shot["end_frame"] * 1000 and end * fps > shot["start_frame"] * 1000
    ]


def confirmed_shots(receipt, vision):
    review = vision.get("review", {})
    if vision["status"] != "REVIEW_READY" or review.get("disposition") != "CONFIRMED_ISSUE":
        return set()
    identity = {"kind": "story", "review_operation_id": receipt["review_operation_id"],
                "bundle_sha256": digest_json(receipt)}
    bad = set()
    for item in review["items"]:
        if item.get("refinement", {}).get("status") != "CONFIRMED_ISSUE":
            continue
        if item.get("source") != identity or item.get("media_sha256") != receipt["files"][VIDEO_NAME]:
            raise ValueError("Vision receipt does not describe this exact review version")
        for shot in receipt["shots"]:
            if shot["start_frame"] <= item["frame"] < shot["end_frame"]:
                bad.add(shot["shot"])
                break
        else:
            raise ValueError("Vision evidence is outside the saved storyboard")
    return bad


def replacement_selection(selected, candidates, bad):
    by_shot = {row["shot"]: row["candidates"] for row in candidates["shots"]}
    providers = {row["provider_job_id"] for row in selected}
    result, missing = [], []
    for row in selected:
        shot = row["shot"]
        if shot not in bad:
            result.append(row)
            continue
        substitute = next((choice for choice in by_shot.get(shot, ())
                           if choice["status"] == "SPEC_MATCH" and choice["provider_job_id"] not in providers), None)
        if substitute is None:
            missing.append(shot)
            continue
        providers.add(substitute["provider_job_id"])
        result.append({key: row[key] if key == "shot" else substitute[key] for key in row})
    return result, missing


def bind_repair(jobs, operation, request_sha256, selection=None):
    """Return the immutable selection reserved for the original repair ID."""
    with closing(jobs.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS story_repair_intents_v1(
            operation_id TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, selection TEXT NOT NULL)""")
        row = db.execute("""SELECT request_sha256,selection FROM story_repair_intents_v1
                            WHERE operation_id=?""", (operation,)).fetchone()
        if row:
            if row[0] != request_sha256:
                raise ValueError("The original repair ID is bound to different evidence")
            return json.loads(row[1])
        if db.execute("SELECT 1 FROM story_cuts_v1 WHERE operation_id=?", (operation,)).fetchone():
            raise ValueError("The original repair ID is already reserved for a different cut")
        if selection is not None:
            db.execute("INSERT INTO story_repair_intents_v1 VALUES (?,?,?)",
                       (operation, request_sha256, json.dumps(selection)))
        return selection


def require_original_sound(data, review_id, audio):
    from production.assemble_story_cut import load_sound
    from hashlib import sha256

    review = read_receipt(data, review_id)
    wav, srt, _, evidence = load_sound(audio, review)
    if (evidence != review["sound_source"] or
            any(sha256(body).hexdigest() != review["files"][name]
                for name, body in ((AUDIO_NAME, wav), (SUBTITLE_NAME, srt)))):
        raise ValueError("Repair must use the original soundtrack and subtitle revision")


def repair(data, review_id, vision_id=None, apply_id=None):
    receipt = read_receipt(data, review_id)
    path, expected, size = story_video_file(data, review_id, VIDEO_NAME, receipt)
    media, _ = locked_read(path, MAX_VIDEO_BYTES, size, mp4=True)
    with media:
        if file_digest(media, "sha256").hexdigest() != expected:
            raise ValueError("Review picture hash changed")
    report = {"review_operation_id": review_id, "cut_operation_id": receipt["cut_operation_id"],
              "suspected_freezes": freeze_locations(receipt), "status": "FINDINGS"}
    if vision_id is None:
        return report
    vision = read_batch(data, vision_id)
    report.update(vision_operation_id=vision_id, vision_status=vision["status"])
    if vision["status"] != "REVIEW_READY":
        return {**report, "status": vision["status"]}
    bad = confirmed_shots(receipt, vision)
    report.update(confirmed_shots=sorted(bad), disposition=vision.get("review", {}).get("disposition"))
    if not bad:
        return {**report, "status": "NO_CONFIRMED_REPLACEMENTS"}
    jobs = JobQueue((data / "receipts.sqlite3").as_uri())
    cuts = CutReceipts(jobs)
    old_cut = cuts.get(receipt["cut_operation_id"])
    if old_cut["status"] != "SAVED" or old_cut["story_operation_id"] != receipt["story_operation_id"]:
        raise ValueError("Original cut receipt does not match the review")
    request_hash = digest_json({"review_sha256": digest_json(receipt), "vision_operation_id": vision_id})
    selected = bind_repair(jobs, apply_id, request_hash) if apply_id else None
    if selected is None:
        choices = inventory(jobs, old_cut["story_operation_id"], verify_shots=bad)
        if choices["status"] != "STORY_CUT_INVENTORY":
            return {**report, "status": choices["status"]}
        selected, missing = replacement_selection(old_cut["selected"], choices, bad)
        if missing:
            return {**report, "status": "WAITING_FOR_APPROVED_RETAKE", "missing_shots": missing}
        if apply_id is None:
            return {**report, "status": "REPLACEMENTS_PREPARED", "selected": selected}
        selected = bind_repair(jobs, apply_id, request_hash, selected)
    saved = cuts.save(SaveCut.model_validate_json(json.dumps({
        "story_operation_id": old_cut["story_operation_id"], "operation_id": apply_id,
        "replaces": old_cut["operation_id"], "selected": selected,
    })))
    return {**report, "status": "REPAIR_SELECTION_SAVED" if saved["status"] == "SAVED" else saved["status"],
            "replacement_operation_id": apply_id}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--review-id", type=operation_id, required=True)
    parser.add_argument("--vision-id", type=operation_id)
    parser.add_argument("--apply-id", type=operation_id)
    parser.add_argument("--audio", type=Path)
    parser.add_argument("--output-review-id", type=operation_id)
    args = parser.parse_args()
    if args.apply_id and not args.vision_id:
        parser.error("--apply-id requires a confirmed two-stage vision receipt")
    if (args.audio is None) != (args.output_review_id is None) or (args.audio and not args.apply_id):
        parser.error("--audio and --output-review-id require a replacement --apply-id")
    data = args.data_dir.resolve(strict=True)
    if args.audio:
        require_original_sound(data, args.review_id, args.audio.resolve(strict=True))
    result = repair(data, args.review_id, args.vision_id, args.apply_id)
    if args.output_review_id and result["status"] == "REPAIR_SELECTION_SAVED":
        from production.assemble_story_cut import guarded_assembly

        jobs = JobQueue((data / "receipts.sqlite3").as_uri())
        saved = CutReceipts(jobs).get(args.apply_id)
        selection = Cut.model_validate_json(json.dumps({key: saved[key] for key in ("story_operation_id", "selected")}))
        review = guarded_assembly(data, selection, args.audio.resolve(strict=True),
                          bundle_dir(data, args.output_review_id), saved_cut=saved,
                          review_id=args.output_review_id, reuse_segments=True)
        result["assembly"] = {"status": review["status"], "review_operation_id": args.output_review_id}
        if "segment_reuse" in review:
            result["assembly"]["segment_reuse"] = review["segment_reuse"]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
