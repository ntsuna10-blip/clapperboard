"""Register local planning evidence and preview verified bindings without provider calls."""
import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
from time import time

from comfy_identity import verify_identity
from comfy_reconcile import MAX_RESPONSE, json_sha256
from comfy_reuse import effective_request
from comfy_submit import ComfySubmission, LocalApproval, graph_blocker, graph_weights, read_local, resolve_shot_list
from dispatch import REUSE_NAMESPACE, DispatchWorker
from gpu_guard import quiet_hours
from job_queue import JobQueue
from receipts import DEFAULT_DATA_DIR


def ready_intent(jobs, db, job_id, snapshot, approval):
    adapter = ComfySubmission(approval, None, None, None)
    return DispatchWorker(jobs, adapter).next_intent(db, job_id, snapshot)


def register_plan(jobs, approval, graph, shots, *, identity_dir, clock=time):
    operation, node_id = str(approval.operation_id), str(approval.node_id)

    def result(status, reason):
        return {"operation_id": operation, "node_id": node_id, "status": status, "reason": reason}

    if approval.reuse_context is None:
        return result("BLOCKED", "EXECUTION_IDENTITY_REQUIRED")
    with closing(jobs.connect()) as db:
        job = jobs.find(db, operation)
        if job is None:
            return result("BLOCKED", "JOB_OR_NODE_MISMATCH")
        snapshot = json.loads(job["snapshot"])
        shots, reason = resolve_shot_list(db, snapshot, approval, shots)
        if reason or (reason := graph_blocker(approval, graph, shots, snapshot=snapshot, db=db)):
            return result("BLOCKED", reason)
    try:
        verify_identity(identity_dir, approval, graph_weights(graph, approval.output_node_id),
                        quiet=lambda: quiet_hours(clock(), 60))
    except (OSError, ValueError, KeyError, TypeError):
        return result("BLOCKED", "EXECUTION_IDENTITY_UNVERIFIED")
    with closing(jobs.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT approval FROM comfy_planning_v1 WHERE job_id=? AND node_id=?",
                           (operation, node_id)).fetchone()
        if prior is not None:
            if json.loads(prior["approval"]) == approval.model_dump(mode="json"):
                return result("REGISTERED", "ALREADY_REGISTERED")
            return result("BLOCKED", "PLAN_EVIDENCE_CONFLICT")
        job = jobs.find(db, operation)
        if job is None or job["status"] != "QUEUED":
            return result("BLOCKED", "TARGET_NOT_QUEUED")
        intent = ready_intent(jobs, db, operation, json.loads(job["snapshot"]), approval)
        if intent is None or intent["inputs"] != approval.input_sha256s:
            return result("BLOCKED", "TARGET_NOT_READY")
        db.execute("INSERT INTO comfy_planning_v1 VALUES (?, ?, ?)", (operation, node_id, approval.model_dump_json()))
        return result("REGISTERED", "PLANNING_ONLY")


def preview(jobs):
    entries, groups = [], defaultdict(list)
    with closing(jobs.connect()) as db:
        db.execute("BEGIN")
        queued = db.execute("""
            SELECT job.operation_id, job.snapshot FROM production_queue_v1 AS job
            LEFT JOIN production_queue_order_v1 AS ordering USING (operation_id)
            WHERE job.status='QUEUED'
            ORDER BY (SELECT count(*) FROM node_dispatch_v1 WHERE job_id=job.operation_id),
                     ordering.queue_rank NULLS LAST, job.created_at, job.operation_id
        """).fetchall()
        for job in queued:
            job_id, raw = job
            try:
                snapshot = json.loads(raw)
                order = snapshot["order"]
            except (ValueError, KeyError, TypeError):
                continue
            if not isinstance(order, list) or not all(isinstance(node_id, str) for node_id in order):
                continue
            rows = db.execute("SELECT node_id, approval FROM comfy_planning_v1 WHERE job_id=?", (job_id,)).fetchall()
            registered = {row["node_id"]: row["approval"] for row in rows}
            for node_id in order:
                if node_id not in registered:
                    continue
                try:
                    approval = LocalApproval.model_validate_json(registered[node_id])
                    if (str(approval.operation_id), str(approval.node_id)) != (job_id, node_id) or approval.reuse_context is None:
                        continue
                    intent = ready_intent(jobs, db, job_id, snapshot, approval)
                    if intent is None or intent["inputs"] != approval.input_sha256s:
                        continue
                    workflow = snapshot["workflow"]
                    title, node_title = workflow["title"], intent["node"]["title"]
                    request_sha = json_sha256(effective_request(approval, intent["node"], workflow, intent["inputs"]))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                identity = approval.reuse_context.model_manifest_sha256
                entry = {"operation_id": job_id, "title": title, "node_id": node_id,
                         "node_title": node_title, "request_sha256": request_sha,
                         "same_model_as_previous": bool(entries) and entries[-1]["model_manifest_sha256"] == identity,
                         "model_manifest_sha256": identity}
                entries.append(entry)
                groups[request_sha].append(job_id)
                break
        reused = db.execute("""
            SELECT count(*) FROM node_dispatch_v1 JOIN verified_artifacts_v1 USING (provider_job_id)
            WHERE namespace=? AND status='SUCCEEDED' AND json_valid(receipt_json)
              AND json_extract(receipt_json, '$.full_decode')='PASS'
        """, (REUSE_NAMESPACE,)).fetchone()[0]
    return {"ready": entries, "merge_candidates": {digest: group for digest, group in groups.items() if len(group) > 1},
            "recorded_reuses": reused, "gpu_batch_limit": 1, "micro_batch_runs": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--shot-list", type=Path)
    parser.add_argument("--identity-dir", type=Path, required=True)
    args = parser.parse_args()
    path = args.data_dir.resolve() / "receipts.sqlite3"
    if not path.is_file():
        parser.error("The existing LS4 receipts.sqlite3 is missing")
    try:
        approval = LocalApproval.model_validate_json(read_local(args.approval, 8192))
        graph = json.loads(read_local(args.graph, MAX_RESPONSE))
        shots = read_local(args.shot_list, MAX_RESPONSE) if args.shot_list is not None else None
        result = register_plan(JobQueue(path.as_uri()), approval, graph, shots, identity_dir=args.identity_dir)
    except (OSError, ValueError, RecursionError):
        parser.error("Invalid or unreadable approval, graph, or shot list")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
