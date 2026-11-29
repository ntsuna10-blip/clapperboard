"""Reconcile a disputed pilot check with independently verified component receipts."""
from contextlib import closing
from hashlib import sha256
import json
from uuid import UUID

from episode_animatic import bounded_read
from local_vision_review import VISION_ROOT
from vision_batches import VisionBatch
from vision_two_stage import GEMMA, QWEN, profile


# Each decomposition covers the full original question. An unknown question
# must keep its original review disposition.
APPROVED_RECHECKS = {}


def read_recheck(folder, original_operation):
    if not original_operation:
        return None
    try:
        operation = UUID(original_operation)
        return bounded_read(folder / "pilot-rechecks" / f"{operation}.json", 16 * 1024)
    except (ValueError, AttributeError, OSError):
        return None


def record(db, operation):
    row = db.execute(
        "SELECT status, request, result FROM vision_batches_v1 WHERE operation_id=?", (operation,),
    ).fetchone()
    if row is None or row[0] != "REVIEW_READY" or row[2] is None:
        raise ValueError("Pilot vision receipt is unavailable")
    return json.loads(row[1]), json.loads(row[2]), sha256(row[2].encode("utf-8")).hexdigest()


def verified_recheck(jobs, story_operation, shot, spec, media_sha256, raw):
    """Use only the same source receipt, native frame, and approved checks."""
    if raw is None or len(spec.media["checks"]) != 1:
        return None
    original = spec.media["checks"][0]
    expected_questions = APPROVED_RECHECKS.get((story_operation, shot, original["check"]))
    if expected_questions is None or original["expect"] != "yes":
        return None
    try:
        claim = json.loads(raw)
        if (claim["original_operation_id"] != str(spec.operation_id)
                or claim["source_sha256"] != media_sha256
                or claim["original_question"] != original["check"]
                or claim["frame"] != original["frame"]
                or len(claim["criteria"]) != len(expected_questions)
                or {entry["question"]: entry["crop_percent"] for entry in claim["criteria"]} != expected_questions):
            return None
        with closing(jobs.connect("ro")) as db:
            db.execute("BEGIN")
            return check_records(db, spec, original, claim, sha256(raw).hexdigest())
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def ready_recheck(jobs, result, vision_operation, raw):
    """Check a parked operation's receipts before allowing any worker to restart."""
    try:
        claim = json.loads(raw)
        with closing(jobs.connect("ro")) as db:
            request, _, _ = record(db, vision_operation)
        spec = VisionBatch.model_validate_json(json.dumps(request))
        if str(spec.operation_id) != vision_operation or spec.media is None:
            return False
        source = spec.media["source"]
        shot = next((shot for shot in result["shots"]
                     if (shot["operation_id"], shot.get("provider_job_id"))
                     == (source.get("workflow_id"), source.get("provider_job_id"))), None)
        if shot is None:
            return False
        return verified_recheck(jobs, result["operation_id"], shot["shot"], spec, claim["source_sha256"], raw) is not None
    except (ValueError, KeyError, TypeError):
        return False


def approved_models(review):
    cpu = {"CPU": True, "CUDA0": False}.get(review.get("refinement_device"))
    return (cpu is not None and review.get("model") == GEMMA and review.get("refinement_model") == QWEN
            and review.get("runtime_sha256") == profile(VISION_ROOT, GEMMA, cpu=True)[4]
            and review.get("refinement_runtime_sha256") == profile(VISION_ROOT, QWEN, cpu=cpu)[4])


def check_records(db, spec, original, claim, claim_hash):
    _, review, review_hash = record(db, str(spec.operation_id))
    item, = review["items"]
    frame_hash = item["frame_sha256"]
    source = spec.media["source"]
    if (review["disposition"] != "REVIEW_REQUIRED" or review_hash != claim["original_result_sha256"]
            or not approved_models(review)
            or item["status"] != "VERIFIED" or item["source"] != source
            or item["frame"] != original["frame"] or item["expect"] != original["expect"]
            or item["media_sha256"] != claim["source_sha256"]
            or frame_hash != claim["frame_sha256"]
            or item["refinement"]["reason"] not in {"MISMATCH", "INCONCLUSIVE"}):
        return None
    accepted = []
    receipts = {}
    for entry in claim["criteria"]:
        operation, index = entry["operation_id"], entry["check_index"]
        if operation == str(spec.operation_id) or type(index) is not int or index < 1:
            return None
        if operation not in receipts:
            receipts[operation] = record(db, operation)
        request, result, result_hash = receipts[operation]
        check = request["media"]["checks"][index - 1]
        matched, = (item for item in result["items"] if item["check_index"] == index)
        if (request["operation_id"] != operation or request["policy"] != "two_stage"
                or request["media"]["source"] != source or result_hash != entry["result_sha256"]
                or not approved_models(result)
                or check != {"frame": original["frame"], "check": entry["question"], "expect": original["expect"],
                             "crop_percent": entry["crop_percent"], "max_edge": original["max_edge"]}
                or matched["source"] != source or matched["frame"] != original["frame"]
                or matched["media_sha256"] != claim["source_sha256"] or matched["frame_sha256"] != frame_hash
                or matched["input_sha256"] != entry["input_sha256"] or matched["status"] != "VERIFIED"
                or any(matched[stage]["status"] != "NO_FLAG" or matched[stage]["answer"] != original["expect"]
                       for stage in ("vision", "refinement"))):
            return None
        accepted.append({"operation_id": operation, "check_index": index, "result_sha256": result_hash})
    return {"manifest_sha256": claim_hash, "original_result_sha256": review_hash,
            "frame_sha256": frame_hash, "checks": accepted}
