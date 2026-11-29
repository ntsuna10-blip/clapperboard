"""Describe the locked episode's full material workload without dispatching it."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from dispatch import COMFY_NAMESPACE
from episode_assets import checked_reference, has_image_generation
from job_queue import CAPACITY, EPISODE_SOURCE, PROVIDER_UNRESOLVED
from media_runtime import read_verified_video
from production_plan import read_first_episode


BATCH_PATH = "/api/production/first-episode/batch-plan"
PRIORITY = (8, 9, 11, 14)


def reference_inputs(db, episode):
    references = {}
    bindings = {}
    source = episode["source_sha256"]
    for slot in episode["plan"]["references"]:
        row = db.execute("""
            SELECT operation_id, revision, receipt_json, media FROM first_episode_assets
            WHERE source_sha256=? AND slot=? ORDER BY revision DESC LIMIT 1
        """, (source, slot)).fetchone()
        state, binding = "MISSING", None
        if row is not None:
            try:
                binding = checked_reference(row, source_sha256=source, slot=slot)
                state = "ADOPTED" if has_image_generation(binding) else "SOURCE_UNVERIFIED"
            except (OSError, ValueError, TypeError, KeyError):
                state = "MATERIAL_CHANGED"
        bindings[slot] = binding if state == "ADOPTED" else None
        references[slot] = {"slot": slot, "status": state, "operation_id": row[0] if row else None,
                            "after": ["L01"] if slot == "S01" else []}
    return references, bindings


def reference_candidates(db, episode, bindings):
    canonical, keyframes = {}, {}
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='comfy_reference_candidates_v1'").fetchone():
        return canonical, keyframes
    rows = db.execute("""
        SELECT operation_id, status, approval, image_sha256 FROM comfy_reference_candidates_v1
        WHERE json_extract(approval, '$.source_sha256')=?
        ORDER BY CASE status WHEN 'READY_FOR_REVIEW' THEN 0
                 WHEN 'UNKNOWN' THEN 1 WHEN 'PROVIDER_QUEUED' THEN 1 WHEN 'RUNNING' THEN 1
                 WHEN 'PROVIDER_COMPLETED' THEN 1 ELSE 2 END,
                 CASE json_extract(approval, '$.variant') WHEN 'photo-edit' THEN 0 ELSE 1 END, rowid DESC
    """, (episode["source_sha256"],))
    for row in rows:
        approval = json.loads(row["approval"])
        candidate = {"operation_id": row["operation_id"], "status": row["status"], "sha256": row["image_sha256"]}
        variant, slot = approval.get("variant", "canonical"), approval["slot"]
        if variant in {"canonical", "photo-edit"}:
            canonical.setdefault(slot, candidate)
            continue
        if variant == "lighting":
            building, anchor = bindings["L01"], approval.get("anchor", {})
            if building and (building["operation_id"], building["sha256"]) == (anchor.get("asset_operation_id"), anchor.get("sha256")):
                canonical.setdefault(slot, candidate)
            continue
        number = approval.get("shot_number")
        if variant != "keyframe" or type(number) is not int or not 1 <= number <= len(episode["plan"]["shots"]) or number in keyframes:
            continue
        slots = episode["plan"]["shots"][number - 1]["references"]
        keys = [(slot, bindings[slot]["operation_id"], bindings[slot]["sha256"]) for slot in slots if bindings[slot]]
        anchors = [(item["slot"], item["asset_operation_id"], item["sha256"]) for item in approval.get("shot_anchors", ())]
        if len(keys) == len(slots) and anchors == keys:
            keyframes[number] = candidate
    return canonical, keyframes


def known_videos(db, root, episode, bindings):
    known = {}
    rows = db.execute("""
        SELECT attempt.provider_job_id, attempt.status, attempt.intent, attempt.evidence_sha256, job.snapshot,
               verified.receipt_json
        FROM node_dispatch_v1 AS attempt
        JOIN production_queue_v1 AS job ON job.operation_id=attempt.job_id
        LEFT JOIN verified_artifacts_v1 AS verified USING (provider_job_id)
        WHERE attempt.namespace=? AND json_extract(job.snapshot, '$.source')=?
            AND json_extract(job.snapshot, '$.episode.source_sha256')=?
            AND attempt.sequence=(SELECT MAX(prior.sequence) FROM node_dispatch_v1 AS prior
                                  WHERE prior.job_id=attempt.job_id AND prior.node_id=attempt.node_id)
        ORDER BY attempt.sequence DESC
    """, (COMFY_NAMESPACE, EPISODE_SOURCE, episode["source_sha256"]))
    delivery = episode["plan"]["video"]
    for row in rows:
        approval = json.loads(row["intent"]).get("approval") or {}
        number = approval.get("shot_number")
        if type(number) is not int or not 1 <= number <= len(episode["plan"]["shots"]):
            continue
        shot = episode["plan"]["shots"][number - 1]
        frozen = json.loads(row["snapshot"]).get("reference_bindings", {})
        if any(not bindings[slot] or frozen.get(slot) != bindings[slot] for slot in shot["references"]):
            continue
        items = known.setdefault(number, {"full": None, "short": None, "active": None})
        status, provider = row["status"], row["provider_job_id"]
        if status in {*PROVIDER_UNRESOLVED, "PROVIDER_COMPLETED"} and items["active"] is None:
            items["active"] = {"status": status, "provider_job_id": provider}
        if status != "SUCCEEDED" or not row["receipt_json"]:
            continue
        receipt, spec = json.loads(row["receipt_json"]), approval.get("video_spec", {})
        digest = row["evidence_sha256"]
        width, height, frames = (spec.get(field) for field in ("width", "height", "frames"))
        if ((receipt.get("provider_job_id"), receipt.get("full_decode"), receipt.get("sha256"), receipt.get("video")) != (
                provider, "PASS", digest, spec)
                or not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest)
                or any(type(number) is not int or number <= 0 for number in (width, height, frames))
                or spec.get("fps") != delivery["fps"] or width * delivery["height"] != height * delivery["width"]):
            continue
        category = "full" if frames >= shot["end_frame"] - shot["start_frame"] else "short"
        if items[category] is not None:
            continue
        try:
            if len(read_verified_video(root, digest)) != receipt.get("bytes"):
                continue
        except (OSError, ValueError):
            continue
        items[category] = {"provider_job_id": provider, "sha256": digest, "frames": frames}
    return known


def inventory(root):
    root = root.absolute()
    episode = read_first_episode()
    with closing(sqlite3.connect((root / "receipts.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        references, bindings = reference_inputs(db, episode)
        candidates, keyframes = reference_candidates(db, episode, bindings)
        for slot, reference in references.items():
            reference['candidate'] = candidates.get(slot)
        videos = known_videos(db, root, episode, bindings)
        audio = {
            row[0] for row in db.execute(
                "SELECT DISTINCT slot FROM first_episode_assets WHERE source_sha256=? AND slot LIKE 'audio-%'",
                (episode["source_sha256"],))
        }
        active = db.execute("SELECT count(*) FROM production_queue_v1 WHERE status IN ('QUEUED','PAUSED','CANCELLING')").fetchone()[0]
        source_operation = None
        if len(videos) == len(episode["plan"]["shots"]) and all(item["full"] for item in videos.values()):
            for row in db.execute("""SELECT operation_id, snapshot FROM production_queue_v1
                                    WHERE json_extract(snapshot, '$.episode.source_sha256')=?
                                      AND json_type(snapshot, '$.dialogue_track')='object'
                                    ORDER BY rowid DESC""", (episode["source_sha256"],)):
                snapshot = json.loads(row["snapshot"])
                if snapshot.get("reference_bindings") == bindings:
                    source_operation = row["operation_id"]
                    break

    result = []
    for item in episode["plan"]["shots"]:
        number = item["number"]
        missing = [slot for slot in item["references"] if bindings[slot] is None]
        visual = videos.get(number, {})
        ready = visual.get("full")
        keyframe = keyframes.get(number)
        state = ("FULL_CANDIDATE_RECORDED" if ready else "VIDEO_IN_PROGRESS" if visual.get("active") else
                 "SHORT_CANDIDATE_RECORDED" if visual.get("short") else "BLOCKED_ON_REFERENCES" if missing else
                 "KEYFRAME_REVIEW_PENDING" if keyframe else "KEYFRAME_NEEDED")
        result.append({"shot": number, "start_frame": item["start_frame"], "end_frame": item["end_frame"],
                       "priority": number in PRIORITY, "reference_slots": item["references"],
                       "missing_references": missing, "status": state, "keyframe_candidate": keyframe,
                       "video_candidate": ready or visual.get("short") or visual.get("active"),
                       "dialogue": ("ASSET_RECORDED" if f"audio-{number:02}" in audio else "ASSET_NEEDED")
                       if item["dialogue"] else "NOT_REQUIRED"})
    full = sum(item["status"] == "FULL_CANDIDATE_RECORDED" for item in result)
    pending_slots = [slot for slot, binding in bindings.items() if binding is None and slot not in candidates]
    batches = [
        {"lane": "REFERENCE_IMAGE", "slots": [slot for slot in pending_slots if slot != "S01"],
         "model": "FLUX.2 Klein 4B FP8", "depends_on": []},
        {"lane": "LIGHTING", "slots": ["S01"] if "S01" in pending_slots else [],
         "model": "FLUX.2 Klein 4B FP8", "depends_on": [] if bindings["L01"] else ["L01"]},
        {"lane": "SHOT_KEYFRAME", "shots": [item["shot"] for item in result if item["status"] == "KEYFRAME_NEEDED"],
         "model": "FLUX.2 Klein 4B FP8", "depends_on": ["ADOPTED_SHOT_REFERENCES"]},
        {"lane": "VIDEO_AFTER_REVIEW", "shots": [item["shot"] for item in result if item["keyframe_candidate"]
             and item["keyframe_candidate"]["status"] == "READY_FOR_REVIEW" and item["video_candidate"] is None],
         "model": None, "depends_on": ["KEYFRAME_SELECTION", "QUALITY_VALIDATED_WORKFLOW"]},
    ]
    return {
        "source_sha256": episode["source_sha256"], "status": "AWAIT_CUT_REVIEW" if full == len(result) else "MATERIALS_PENDING",
        "episode_frames": episode["plan"]["video"]["frames"], "priority_shots": PRIORITY,
        "queue": {"active_groups": active, "capacity": CAPACITY, "max_heavy_gpu": 1},
        "references": list(references.values()), "shots": result,
        "coverage": {"adopted_references": sum(value is not None for value in bindings.values()),
                     "total_references": len(references), "full_shot_candidates": full, "total_shots": len(result),
                     "dialogue_assets_recorded": sum(item["dialogue"] == "ASSET_RECORDED" for item in result),
                     "dialogue_assets_needed": sum(item["dialogue"] == "ASSET_NEEDED" for item in result)},
        "batches": batches, "prefer_same_model_when_ready": True,
        "postproduction": ["DIALOGUE_MIX", "FOLEY_AND_MUSIC", "SRT", "ASSEMBLY", "PHONE_AND_HUMAN_REVIEW"],
        "composition_source_operation_id": source_operation,
        "will_submit": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = inventory(args.data_dir)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
