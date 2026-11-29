"""Register and dispatch an approved locked-episode keyframe from a workflow."""

import argparse
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from comfy_reconcile import canonical_id, json_sha256
from comfy_reference import ImageApproval, ImageCandidates, check_graph
from comfy_submit import pinned_local_input
from content_index import digest_json
from dispatch import DispatchWorker
from episode_animatic import bounded_read
from episode_image_nodes import edit_source_matches, edit_source_receipt, image_pin_matches, pin_comfy_image
from gpu_guard import GPUResourceGuard
from job_queue import COMFY_IMAGE_NAMESPACE, EPISODE_IMAGE_CAPABILITIES, EPISODE_SOURCE, LOCAL_PLAN_NAMESPACE, JobQueue
from styles import image_style_prompt


class KeyframeApproval:
    namespace = COMFY_IMAGE_NAMESPACE
    capabilities = EPISODE_IMAGE_CAPABILITIES

    def __init__(self, job, node, plan, approval):
        self.identity = job, node, plan
        self.approval = approval

    def authorize(self, job, snapshot, node):
        if self.identity == (job, node["id"], snapshot["plan_sha256"]):
            return self.approval
        return None


class ImageNodeDispatch:
    def __init__(self, jobs, candidates):
        self.jobs = jobs
        self.candidates = candidates
        with closing(jobs.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS image_node_approvals_v1 (
                job_id TEXT NOT NULL, node_id TEXT NOT NULL, attempt INTEGER NOT NULL,
                operation_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, sha256 TEXT NOT NULL,
                PRIMARY KEY (job_id,node_id,attempt))""")

    def registered(self, job, node):
        with closing(self.jobs.connect()) as db:
            return db.execute("SELECT 1 FROM image_node_approvals_v1 WHERE job_id=? AND node_id=?", (job, node)).fetchone() is not None

    @staticmethod
    def validate(snapshot, node, approval, graph):
        if snapshot.get("source") != EPISODE_SOURCE or snapshot.get("composition_binding"):
            raise ValueError("Only a locked episode workflow may request an approved keyframe")
        target = next(item for item in snapshot["workflow"]["nodes"] if item["id"] == node)
        if target["kind"] not in EPISODE_IMAGE_CAPABILITIES or target.get("comfy_image_operation_id") or approval.guide:
            raise ValueError("Select an unbound image node and a reference-only keyframe")
        if approval.slot != "SHOT" or approval.variant != "keyframe":
            raise ValueError("Only shot keyframes can be dispatched from an image node")
        check_graph(approval, graph)
        shot = snapshot["episode"]["plan"]["shots"][approval.shot_number - 1]
        pins = snapshot["reference_bindings"]
        expected = [(slot, pins[slot]["operation_id"], pins[slot]["sha256"], pins[slot]["media_type"])
                    for slot in shot["references"]]
        actual = [(anchor.slot, str(anchor.asset_operation_id), anchor.sha256, anchor.media_type)
                  for anchor in approval.shot_anchors]
        text, = (item["inputs"]["text"] for item in graph.values() if item["class_type"] == "CLIPTextEncode")
        styled_prompt = image_style_prompt(snapshot, node)
        if bool(styled_prompt) != target.get("apply_image_style", False):
            raise ValueError("Frozen image style does not match the node")
        prompt = styled_prompt or target["prompt"].strip()
        if expected != actual or (prompt and prompt != text):
            raise ValueError("Keyframe references or positive prompt differ from the frozen workflow")
        if approval.keyframe_input and target["kind"] != "edit":
            raise ValueError("Only image editing may bind a source keyframe")
        if target["kind"] == "edit":
            edge = next(link for link in snapshot["workflow"]["edges"]
                        if link["target"] == node and link["input"] == "image")
            source_id = edge["source"]
            binding = snapshot.get("image_bindings", {}).get(source_id)
            target_pin = {"shot_number": approval.shot_number,
                          "anchors": [value.model_dump(mode="json") for value in approval.shot_anchors],
                          "keyframe_input": approval.keyframe_input.model_dump(mode="json") if approval.keyframe_input else None}
            if not binding or not edit_source_matches(binding, target_pin):
                raise ValueError("Edit must use the linked, adopted Comfy reference image or verified same-shot keyframe")
            return edit_source_receipt(source_id, binding)
        return None

    def register(self, job, node, approval, graph, attempt=1):
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.jobs.find(db, job)
            if row is None:
                raise ValueError("Unknown original workflow")
            snapshot = json.loads(row["snapshot"])
            edit = self.validate(snapshot, node, approval, graph)
            package = {"plan_sha256": snapshot["plan_sha256"], "approval": approval.model_dump(mode="json"), "graph": graph}
            if edit is not None:
                package["edit_source"] = edit
            digest = digest_json(package)
            prior = db.execute("""SELECT sha256 FROM image_node_approvals_v1
                                  WHERE job_id=? AND node_id=? AND attempt=?""", (job, node, attempt)).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ValueError("Existing image approval differs")
            else:
                last = db.execute("""SELECT status,retry_requested,attempt,namespace,intent FROM node_dispatch_v1
                                     WHERE job_id=? AND node_id=? ORDER BY attempt DESC LIMIT 1""", (job, node)).fetchone()
                if row["status"] not in {"QUEUED", "PAUSED"} or (last is None and attempt != 1) or (
                    last and not (last["status"] == "FAILED" and last["retry_requested"] and last["attempt"]+1 == attempt
                                  and last["namespace"] == COMFY_IMAGE_NAMESPACE)
                ) or db.execute("""
                    SELECT operation_id FROM comfy_reference_candidates_v1 WHERE operation_id=?
                    UNION ALL SELECT provider_job_id FROM node_dispatch_v1 WHERE provider_job_id=?
                    UNION ALL SELECT operation_id FROM gpu_operations_v1 WHERE operation_id=? OR provider_job_id=?
                """, (str(approval.operation_id),) * 4).fetchone():
                    raise ValueError("Image approval requires an unused operation ID and eligible attempt")
                if last:
                    previous = json.loads(last["intent"])["approval"]
                    previous["operation_id"] = str(approval.operation_id)
                    if previous != package["approval"]:
                        raise ValueError("Retry must use the original image approval")
                db.execute("INSERT INTO image_node_approvals_v1 VALUES (?,?,?,?,?,?)",
                           (job, node, attempt, str(approval.operation_id), json.dumps(package), digest))
                db.execute("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", (job,))
        return {"operation_id": job, "node_id": node, "status": "REGISTERED", "graph_sha256": approval.graph_sha256}

    def prepare_styled(self, job, node, approval, graph, output):
        check_graph(approval, graph)
        with closing(self.jobs.connect()) as db:
            row = self.jobs.find(db, job)
        if row is None:
            raise ValueError("Unknown original workflow")
        snapshot = json.loads(row["snapshot"])
        prompt = image_style_prompt(snapshot, node)
        if not prompt:
            raise ValueError("This workflow node has no frozen image style")
        styled = deepcopy(graph)
        text, = (item["inputs"] for item in styled.values() if item["class_type"] == "CLIPTextEncode")
        text["text"] = prompt
        request = approval.model_copy(update={"operation_id": uuid4(), "graph_sha256": json_sha256(styled)})
        self.validate(snapshot, node, request, styled)
        output.mkdir(exist_ok=False)
        (output / "approval.json").write_text(request.model_dump_json(indent=2) + "\n", encoding="utf-8")
        (output / "workflow.json").write_text(json.dumps(styled, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        return {"status": "PREVIEW", "operation_id": str(request.operation_id), "graph_sha256": request.graph_sha256}

    def submit(self, job, node, change):
        def blocked(reason):
            return {"operation_id": job, "status": "BLOCKED", "reason": reason}

        def original():
            with closing(self.jobs.connect()) as db:
                row = db.execute("""
                    SELECT provider_job_id,status FROM node_dispatch_v1
                    WHERE job_id=? AND node_id=? AND namespace=? AND attempt=?
                """, (job, node, COMFY_IMAGE_NAMESPACE, change.attempt)).fetchone()
            if row:
                return {"operation_id": job, "provider_job_id": row[0], "status": row[1]}
            return None

        if existing := original():
            return existing
        try:
            with closing(self.jobs.connect()) as db:
                row = db.execute("""SELECT payload,sha256,operation_id FROM image_node_approvals_v1
                                   WHERE job_id=? AND node_id=? AND attempt=?""", (job, node, change.attempt)).fetchone()
                package = json.loads(row["payload"])
                if digest_json(package) != row["sha256"]:
                    return blocked("IMAGE_APPROVAL_UNAVAILABLE")
                approval = ImageApproval.model_validate_json(json.dumps(package["approval"]))
                operation = str(approval.operation_id)
                if operation != row["operation_id"]:
                    return blocked("IMAGE_APPROVAL_UNAVAILABLE")
                graph = package["graph"]
                worker = DispatchWorker(self.jobs, KeyframeApproval(job, node, package["plan_sha256"], package["approval"]))

                def check_ready(db):
                    parent = self.jobs.find(db, job)
                    if parent is None or (parent["status"], parent["revision"]) != ("QUEUED", change.revision):
                        raise ValueError("Parent flow changed")
                    snapshot = json.loads(parent["snapshot"])
                    edit = self.validate(snapshot, node, approval, graph)
                    if package.get("edit_source") != edit:
                        raise ValueError("Frozen edit source changed")
                    intent = worker.next_intent(db, job, snapshot)
                    if intent is None or intent["attempt"] != change.attempt:
                        raise ValueError("Upstream artifact or retry unavailable")
                    if edit is not None:
                        source = pinned_local_input(db, snapshot, job, node, "image")
                        if (source is None or source["namespace"] != LOCAL_PLAN_NAMESPACE
                                or source["evidence_sha256"] != intent["inputs"]["image"]
                                or not image_pin_matches(db, snapshot, edit["node_id"])):
                            raise ValueError("Verified edit source is unavailable")
                        payload = json.loads(source["payload"])
                        if (payload["role"], payload["image"], payload["plan_sha256"]) != (
                                "REUSED_COMFY_IMAGE", snapshot["image_bindings"][edit["node_id"]], snapshot["plan_sha256"]):
                            raise ValueError("Edit source receipt differs from the frozen image")
                        intent["edit_source"] = edit
                    return intent

                check_ready(db)

            def link_workflow(db):
                registered = db.execute("SELECT sha256 FROM image_node_approvals_v1 WHERE operation_id=? AND job_id=? AND node_id=? AND attempt=?",
                                        (operation, job, node, change.attempt)).fetchone()
                if registered is None or registered[0] != digest_json(package):
                    raise ValueError("Image registration changed")
                factory = db.row_factory
                try:
                    db.row_factory = sqlite3.Row
                    intent = check_ready(db)
                finally:
                    db.row_factory = factory
                intent["provider_job_id"] = operation
                db.execute("""
                    INSERT INTO node_dispatch_v1 (job_id,node_id,provider_job_id,namespace,status,intent,attempt)
                    VALUES (?,?,?,?,'DISPATCHING',?,?)
                """, (job, node, operation, COMFY_IMAGE_NAMESPACE, json.dumps(intent), change.attempt))

            result = self.candidates.submit(approval, graph, link_workflow=link_workflow, parent=job)
            if result["status"] == "BLOCKED":
                return original() or blocked(result["reason"])
        except (HTTPException, OSError, ValueError, TypeError, KeyError, IndexError, StopIteration):
            return original() or blocked("IMAGE_PREFLIGHT_BLOCKED")
        self.settle(self.candidates.get(operation))
        return original() or blocked("IMAGE_PREFLIGHT_BLOCKED")

    def settle(self, result):
        state = {"READY_FOR_REVIEW": "SUCCEEDED", "PROVIDER_QUEUED": "PROVIDER_QUEUED", "RUNNING": "RUNNING",
                 "FAILED": "FAILED", "CANCELLED": "CANCELLED", "UNKNOWN": "UNKNOWN"}.get(result["status"])
        if state is None:
            return
        operation = result["operation_id"]
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            item = db.execute("""
                SELECT job.snapshot, attempt.status, attempt.intent FROM node_dispatch_v1 AS attempt
                JOIN production_queue_v1 AS job ON job.operation_id=attempt.job_id
                WHERE attempt.provider_job_id=? AND attempt.namespace=?
            """, (operation, COMFY_IMAGE_NAMESPACE)).fetchone()
            if item is None or item["status"] not in {"DISPATCHING", "UNKNOWN", "PROVIDER_QUEUED", "RUNNING"}:
                return
            if (state == "UNKNOWN" and item["status"] in {"PROVIDER_QUEUED", "RUNNING"}
                    or state == "PROVIDER_QUEUED" and item["status"] == "RUNNING"):
                return
            evidence = None
            if state == "SUCCEEDED":
                snapshot = json.loads(item["snapshot"])
                intent = json.loads(item["intent"])
                pin = pin_comfy_image(db, operation, snapshot["episode"], snapshot["reference_bindings"])
                if pin is None or pin["approval_sha256"] != digest_json(intent["approval"]):
                    return
                receipt = {"role": "GENERATED_COMFY_KEYFRAME", "schema_version": 1, "image": pin,
                           "inputs": intent["inputs"], "plan_sha256": snapshot["plan_sha256"]}
                if intent["node"]["kind"] == "edit":
                    edit = intent["edit_source"]
                    binding = snapshot["image_bindings"].get(edit["node_id"])
                    if not binding or not edit_source_matches(binding, pin) or not image_pin_matches(db, snapshot, edit["node_id"]):
                        return
                    receipt.update(role="EDITED_COMFY_KEYFRAME", edit_source=edit)
                payload = json.dumps(receipt, ensure_ascii=False, sort_keys=True).encode()
                evidence = sha256(payload).hexdigest()
                db.execute("INSERT INTO local_plan_artifacts_v1 VALUES (?,?)", (operation, payload))
            elif state in {"FAILED", "CANCELLED"}:
                evidence = result["evidence_sha256"]
            issue = result.get("reason") if state == "FAILED" else None
            db.execute("UPDATE node_dispatch_v1 SET status=?,evidence_sha256=?,observed_at=?,issue_code=? WHERE provider_job_id=?",
                       (state, evidence, datetime.now(UTC).isoformat(), issue, operation))
            if state in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                self.jobs.finish_cancel_after_settlement(db, operation)

    def reconcile_pending(self):
        with closing(self.jobs.connect()) as db:
            pending = db.execute("""
                SELECT provider_job_id FROM node_dispatch_v1 WHERE namespace=?
                AND status IN ('DISPATCHING','UNKNOWN','PROVIDER_QUEUED','RUNNING') ORDER BY sequence LIMIT 12
            """, (COMFY_IMAGE_NAMESPACE,)).fetchall()
        for row in pending:
            try:
                self.settle(self.candidates.reconcile(row[0]))
            except (HTTPException, OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                continue


def run_image_reconciliation(service, stop):
    while not stop.is_set():
        try:
            service.reconcile_pending()
        except sqlite3.Error:
            pass
        stop.wait(4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--job", type=canonical_id, required=True)
    parser.add_argument("--node", type=canonical_id, required=True)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--prepare-styled", type=Path, help="Write a new preview for the frozen image style")
    args = parser.parse_args()
    uri = (args.data_dir.resolve() / "receipts.sqlite3").as_uri()
    try:
        dispatch = ImageNodeDispatch(JobQueue(uri), ImageCandidates(GPUResourceGuard(uri)))
        approval = ImageApproval.model_validate_json(bounded_read(args.approval, 64000))
        graph = json.loads(bounded_read(args.graph, 512000))
        if args.prepare_styled is not None:
            result = dispatch.prepare_styled(args.job, args.node, approval, graph, args.prepare_styled)
        else:
            result = dispatch.register(args.job, args.node, approval, graph, args.attempt)
    except (OSError, ValueError, TypeError, KeyError, StopIteration, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
