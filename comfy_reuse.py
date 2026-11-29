"""Attach an explicitly reviewed, verified local video to an equivalent queued node."""
import argparse
from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, UUID4

from comfy_identity import verify_identity
from comfy_reconcile import MAX_RESPONSE, json_sha256
from comfy_submit import Digest, LocalApproval, graph_blocker, graph_weights, read_local, resolve_shot_list
from dispatch import COMFY_NAMESPACE, OPEN_STATES, REUSE_NAMESPACE, DispatchWorker
from gpu_guard import quiet_hours
from job_queue import SHARED_WAITING, JobQueue
from media_runtime import read_verified_video
from production.retired_film_versions import load_retired_versions
from receipts import DEFAULT_DATA_DIR


class SharedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider_job_id: UUID4
    rights_scope: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    review_ref: str = Field(min_length=1, max_length=200)
    expires_at: AwareDatetime


class SourceReview(SharedRequest):
    artifact_sha256: Digest


def effective_request(approval, node, workflow, inputs):
    return {
        "provider": COMFY_NAMESPACE,
        "version": approval.comfyui_version,
        "kind": node["kind"],
        "node_prompt": node["prompt"],
        "style": workflow.get("style"),
        "graph": approval.graph_sha256,
        "inputs": inputs,
        "shot": approval.shot_number,
        "prompt_node": approval.prompt_node_id,
        "output_node": approval.output_node_id,
        "video": approval.video_spec.model_dump(),
        "context": approval.reuse_context.model_dump(),
    }


class ReuseBinding:
    namespace = REUSE_NAMESPACE
    capabilities = frozenset({"video"})

    def __init__(self, approval):
        self.approval = approval.model_dump(mode="json")

    def authorize(self, job_id, snapshot, node):
        if (job_id, snapshot["plan_sha256"], node["id"]) == (
            self.approval["operation_id"], self.approval["plan_sha256"], self.approval["node_id"],
        ):
            return self.approval
        return None


def bound_source(worker, row):
    intent = worker.record(row)
    approval = LocalApproval.model_validate_json(json.dumps(intent["approval"]))
    if (str(approval.operation_id), str(approval.node_id), approval.plan_sha256, approval.input_sha256s) != (
        row["job_id"], row["node_id"], intent["plan_sha256"], intent["inputs"],
    ) or approval.reuse_context is None:
        raise ValueError("Source has no compatible execution identity")
    return approval, effective_request(approval, intent["node"], json.loads(row["snapshot"])["workflow"], intent["inputs"])


def join_video(jobs, approval, graph, shot_list, request, *, identity_dir, clock=lambda: datetime.now(UTC)):
    operation, node_id = str(approval.operation_id), str(approval.node_id)
    source_id = str(request.provider_job_id)
    request_data = request.model_dump(mode="json")

    def blocked(reason):
        return {"operation_id": operation, "status": "BLOCKED", "reason": reason}

    def accepted(receipt, status):
        return {"operation_id": operation, "receipt_id": receipt, "source_provider_job_id": source_id, "status": status}

    if approval.reuse_context is None or request.rights_scope != approval.reuse_context.rights_scope:
        return blocked("REUSE_SCOPE_MISMATCH")
    with closing(jobs.connect()) as db:
        job = jobs.find(db, operation)
        if job is None or (snapshot := json.loads(job["snapshot"]))["plan_sha256"] != approval.plan_sha256:
            return blocked("TARGET_PLAN_MISMATCH")
        shot_list, reason = resolve_shot_list(db, snapshot, approval, shot_list)
        if reason or (reason := graph_blocker(approval, graph, shot_list, snapshot=snapshot, db=db)):
            return blocked(reason)
    try:
        verify_identity(identity_dir, approval, graph_weights(graph, approval.output_node_id),
                        quiet=lambda: quiet_hours(clock().timestamp(), 60))
    except (OSError, ValueError, KeyError, TypeError):
        return blocked("EXECUTION_IDENTITY_UNVERIFIED")
    worker = DispatchWorker(jobs, ReuseBinding(approval))
    with closing(jobs.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        jobs.expire_shared_rows(db, clock())
        target = jobs.find(db, operation)
        previous = db.execute("""
            SELECT * FROM node_dispatch_v1 WHERE job_id=? AND node_id=? ORDER BY sequence DESC LIMIT 1
        """, (operation, node_id)).fetchone()
        if previous is not None and previous["namespace"] == REUSE_NAMESPACE:
            established = worker.record(previous)
            same = established.get("approval") == worker.adapter.approval and established.get("shared_request") == request_data
            if same:
                return accepted(previous["provider_job_id"], previous["status"])
        if target is None or target["status"] != "QUEUED":
            return blocked("TARGET_NOT_QUEUED")
        source = db.execute("""
            SELECT dispatch.*, snapshot, job.status AS job_status FROM node_dispatch_v1 AS dispatch
            JOIN production_queue_v1 AS job ON job.operation_id=dispatch.job_id
            WHERE provider_job_id=? AND namespace=? AND job_id!=?
        """, (source_id, COMFY_NAMESPACE, operation)).fetchone()
        if source is None or source["status"] not in OPEN_STATES or source["job_status"] not in {"QUEUED", "PAUSED"}:
            return blocked("SHAREABLE_SOURCE_NOT_OPEN")
        intent = worker.next_intent(db, operation, snapshot)
        if intent is None:
            return blocked("TARGET_NOT_READY")
        if intent["inputs"] != approval.input_sha256s:
            return blocked("UPSTREAM_ARTIFACT_MISMATCH")
        try:
            _, source_request = bound_source(worker, source)
        except (ValueError, TypeError, KeyError):
            return blocked("SOURCE_NOT_APPROVED_FOR_REUSE")
        if source_request != effective_request(approval, intent["node"], snapshot["workflow"], intent["inputs"]):
            return blocked("EFFECTIVE_REQUEST_MISMATCH")
        if request.expires_at <= clock():
            return blocked("SOURCE_REVIEW_EXPIRED")
        receipt = intent["provider_job_id"]
        intent["shared_request"] = request_data
        db.execute("""
            INSERT INTO node_dispatch_v1 (job_id, node_id, provider_job_id, namespace, status, intent, attempt)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (operation, node_id, receipt, REUSE_NAMESPACE, SHARED_WAITING, json.dumps(intent, ensure_ascii=False), intent["attempt"]))
        db.execute("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", (operation,))
        return accepted(receipt, SHARED_WAITING)


def reuse_video(jobs, approval, graph, shot_list, review, *, identity_dir, clock=lambda: datetime.now(UTC)):
    operation, node_id = str(approval.operation_id), str(approval.node_id)
    source_id = str(review.provider_job_id)
    review_data = review.model_dump(mode="json")
    data_dir = Path.from_uri(jobs.db_uri).parent

    def blocked(reason):
        return {"operation_id": operation, "status": "BLOCKED", "reason": reason}

    def accepted(receipt_id):
        return {"operation_id": operation, "receipt_id": receipt_id, "source_provider_job_id": source_id,
                "status": "SUCCEEDED", "sha256": review.artifact_sha256}

    versions = load_retired_versions()
    if versions.contains(source_id, review.artifact_sha256) or versions.contains(operation):
        return blocked("RETIRED_NEVER_REUSE")
    if approval.reuse_context is None or review.rights_scope != approval.reuse_context.rights_scope:
        return blocked("REUSE_SCOPE_MISMATCH")
    with closing(jobs.connect()) as db:
        target = jobs.find(db, operation)
        if target is None:
            return blocked("TARGET_NOT_FOUND")
        snapshot = json.loads(target["snapshot"])
        shot_list, reason = resolve_shot_list(db, snapshot, approval, shot_list)
        if reason or (reason := graph_blocker(approval, graph, shot_list, snapshot=snapshot, db=db)):
            return blocked(reason)
    try:
        verify_identity(identity_dir, approval, graph_weights(graph, approval.output_node_id),
                        quiet=lambda: quiet_hours(clock().timestamp(), 60))
    except (OSError, ValueError, KeyError, TypeError):
        return blocked("EXECUTION_IDENTITY_UNVERIFIED")
    worker = DispatchWorker(jobs, ReuseBinding(approval))
    with closing(jobs.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        target = jobs.find(db, operation)
        if target is None:
            return blocked("TARGET_NOT_FOUND")
        snapshot = json.loads(target["snapshot"])
        if snapshot["plan_sha256"] != approval.plan_sha256:
            return blocked("TARGET_PLAN_MISMATCH")
        previous = db.execute("""
            SELECT * FROM node_dispatch_v1 WHERE job_id=? AND node_id=? ORDER BY sequence DESC LIMIT 1
        """, (operation, node_id)).fetchone()
        pending = None
        if previous is not None:
            intent = worker.record(previous)
            if previous["namespace"] != REUSE_NAMESPACE:
                return blocked("TARGET_HAS_ATTEMPT")
            if previous["status"] == "SUCCEEDED":
                if intent.get("approval") != worker.adapter.approval or intent.get("source_review") != review_data:
                    return blocked("TARGET_HAS_ATTEMPT")
                try:
                    read_verified_video(data_dir, previous["evidence_sha256"])
                except (OSError, ValueError):
                    return blocked("VERIFIED_ARTIFACT_CHANGED")
                return accepted(previous["provider_job_id"])
            if previous["status"] == SHARED_WAITING:
                request = SharedRequest.model_validate_json(json.dumps(intent["shared_request"]))
                if (intent.get("approval") != worker.adapter.approval or request.provider_job_id != review.provider_job_id
                        or request.rights_scope != review.rights_scope):
                    return blocked("SHARED_REQUEST_MISMATCH")
                if request.expires_at <= clock():
                    jobs.expire_shared_rows(db, clock())
                    return blocked("SHARED_REQUEST_EXPIRED")
                pending = previous["provider_job_id"]
            elif previous["status"] != "FAILED" or not previous["retry_requested"]:
                return blocked("TARGET_HAS_ATTEMPT")
        if target["status"] != "QUEUED" and not (pending and target["status"] == "PAUSED"):
            return blocked("TARGET_NOT_QUEUED")
        if review.expires_at <= clock():
            return blocked("SOURCE_REVIEW_EXPIRED")
        source = db.execute("""
            SELECT dispatch.*, receipt_json, snapshot FROM node_dispatch_v1 AS dispatch
            JOIN verified_artifacts_v1 USING (provider_job_id)
            JOIN production_queue_v1 AS job ON job.operation_id=dispatch.job_id
            WHERE provider_job_id=? AND namespace=? AND dispatch.status='SUCCEEDED' AND job_id!=?
        """, (source_id, COMFY_NAMESPACE, operation)).fetchone()
        if source is None or source["evidence_sha256"] != review.artifact_sha256:
            return blocked("VERIFIED_SOURCE_NOT_FOUND")
        if versions.contains(source["job_id"]):
            return blocked("RETIRED_NEVER_REUSE")
        intent = worker.next_intent(db, operation, snapshot, resolve_shared=pending)
        if intent is None:
            return blocked("TARGET_NOT_READY")
        if intent["inputs"] != approval.input_sha256s:
            return blocked("UPSTREAM_ARTIFACT_MISMATCH")
        try:
            source_approval, source_request = bound_source(worker, source)
        except (ValueError, TypeError, KeyError):
            return blocked("SOURCE_NOT_APPROVED_FOR_REUSE")
        artifact = json.loads(source["receipt_json"])
        if (artifact.get("provider_job_id"), artifact.get("sha256"), artifact.get("full_decode"),
            artifact.get("media_type"), artifact.get("video")) != (
            source_id, review.artifact_sha256, "PASS", "video/mp4", source_approval.video_spec.model_dump(),
        ):
            return blocked("SOURCE_RECEIPT_MISMATCH")
        if artifact.get("execution_identity_sha256") != json_sha256(source_approval.reuse_context.model_dump()):
            return blocked("SOURCE_NOT_APPROVED_FOR_REUSE")
        target_request = effective_request(approval, intent["node"], snapshot["workflow"], intent["inputs"])
        if source_request != target_request:
            return blocked("EFFECTIVE_REQUEST_MISMATCH")
        try:
            body = read_verified_video(data_dir, review.artifact_sha256)
        except (OSError, ValueError):
            return blocked("VERIFIED_ARTIFACT_CHANGED")
        if len(body) != artifact.get("bytes"):
            return blocked("SOURCE_RECEIPT_MISMATCH")
        now = clock()
        if review.expires_at <= now:
            return blocked("SOURCE_REVIEW_EXPIRED")
        if pending and request.expires_at <= now:
            jobs.expire_shared_rows(db, now)
            return blocked("SHARED_REQUEST_EXPIRED")
        receipt_id = pending or intent["provider_job_id"]
        intent["source_review"] = review_data
        receipt = {**artifact, "provider_job_id": receipt_id,
                   "source_provider_job_id": source_id, "source_operation_id": source["job_id"],
                   "effective_request_sha256": json_sha256(target_request), "review_ref": review.review_ref}
        if pending:
            intent["provider_job_id"] = receipt_id
            intent["shared_request"] = request.model_dump(mode="json")
            db.execute("""
                UPDATE node_dispatch_v1 SET status='SUCCEEDED', intent=?, evidence_sha256=?, observed_at=?
                WHERE provider_job_id=? AND status=?
            """, (json.dumps(intent, ensure_ascii=False), review.artifact_sha256, now.isoformat(), receipt_id, SHARED_WAITING))
        else:
            db.execute("""
                INSERT INTO node_dispatch_v1
                (job_id, node_id, provider_job_id, namespace, status, intent, evidence_sha256, observed_at, attempt)
                VALUES (?, ?, ?, ?, 'SUCCEEDED', ?, ?, ?, ?)
            """, (operation, node_id, receipt_id, REUSE_NAMESPACE, json.dumps(intent, ensure_ascii=False),
                  review.artifact_sha256, now.isoformat(), intent["attempt"]))
        db.execute("INSERT INTO verified_artifacts_v1 VALUES (?, ?)",
                   (receipt_id, json.dumps(receipt, ensure_ascii=False)))
        db.execute("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", (operation,))
        return accepted(receipt_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--identity-dir", type=Path, required=True)
    for name in ("approval", "graph"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--shot-list", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--source-review", type=Path)
    action.add_argument("--share-request", type=Path, help="Join an explicitly approved, still-open original request")
    args = parser.parse_args()
    path = args.data_dir.resolve() / "receipts.sqlite3"
    if not path.is_file():
        parser.error("The existing LS4 receipts.sqlite3 is missing")
    try:
        approval = LocalApproval.model_validate_json(read_local(args.approval, 8192))
        if args.share_request is not None:
            review = SharedRequest.model_validate_json(read_local(args.share_request, 8192))
            execute = join_video
        else:
            review = SourceReview.model_validate_json(read_local(args.source_review, 8192))
            execute = reuse_video
        graph = json.loads(read_local(args.graph, MAX_RESPONSE))
        shot_list = read_local(args.shot_list, MAX_RESPONSE) if args.shot_list is not None else None
    except (ValueError, OSError, RecursionError):
        parser.error("Invalid or unreadable approval, review, graph, or shot list")
    result = execute(JobQueue(path.as_uri()), approval, graph, shot_list, review, identity_dir=args.identity_dir)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
