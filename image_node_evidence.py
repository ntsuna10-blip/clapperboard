"""Check a saved Comfy image or edit node without submitting any work."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from pydantic import BaseModel, ConfigDict, UUID4
from PIL import Image

from comfy_reference import ImageApproval, ImageCandidates, check_graph
from comfy_submit import pinned_local_input
from content_index import digest_json
from episode_image_nodes import generated_image_output
from job_queue import COMFY_IMAGE_NAMESPACE
from reference_image import open_checked_image


class ImageNodeEvidenceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID4 | None = None
    image_operation_id: UUID4


def read_image_evidence(data_dir, args):
    return _inspect_image(data_dir, args)


def read_image_for_use(data_dir, args):
    """Return the verified SQLite snapshot bytes alongside their original evidence."""
    verified = []
    evidence = _inspect_image(data_dir, args, capture=verified.append)
    return evidence, verified[0] if verified else None


def _inspect_image(data_dir, args, *, capture=None):
    if args.operation_id is None:
        return read_candidate_evidence(data_dir, args.image_operation_id, capture=capture)
    job, image = str(args.operation_id), str(args.image_operation_id)
    result = {"operation_id": job, "image_operation_id": image}
    database = (Path(data_dir) / "receipts.sqlite3").resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        row = db.execute("""
            SELECT job.snapshot, attempt.node_id, attempt.status, attempt.intent,
                   attempt.evidence_sha256, artifact.payload
            FROM node_dispatch_v1 AS attempt
            JOIN production_queue_v1 AS job ON job.operation_id=attempt.job_id
            LEFT JOIN local_plan_artifacts_v1 AS artifact USING(provider_job_id)
            WHERE attempt.job_id=? AND attempt.provider_job_id=? AND attempt.namespace=?
        """, (job, image, COMFY_IMAGE_NAMESPACE)).fetchone()
        if row is None:
            return {**result, "status": "UNKNOWN"}
        if row["status"] != "SUCCEEDED":
            return {**result, "status": row["status"]}
        try:
            snapshot = json.loads(row["snapshot"])
            pin = generated_image_output(db, snapshot, image, row["payload"], row["evidence_sha256"])
            if not pin:
                return {**result, "status": "UNVERIFIED"}
            candidate = db.execute("SELECT image FROM comfy_reference_candidates_v1 WHERE operation_id=?",
                                   (image,)).fetchone()
            if candidate is None or not matches_png(candidate[0], pin["sha256"]):
                return {**result, "status": "UNVERIFIED"}
            intent = json.loads(row["intent"])
            receipt = json.loads(row["payload"])
            kind = intent["node"]["kind"]
            source_sha256 = snapshot["episode"]["source_sha256"]
            expected_roles = {"image": "GENERATED_COMFY_KEYFRAME", "edit": "EDITED_COMFY_KEYFRAME"}
            if (intent["provider_job_id"] != image or intent["job_id"] != job
                    or intent["node"]["id"] != row["node_id"] or intent["plan_sha256"] != snapshot["plan_sha256"]
                    or receipt["role"] != expected_roles[kind] or receipt["inputs"] != intent["inputs"]
                    or digest_json(intent["approval"]) != pin["approval_sha256"]
                    or (kind == "edit" and receipt["edit_source"] != intent["edit_source"])):
                return {**result, "status": "UNVERIFIED"}
            port = "image" if kind == "edit" else "shots"
            source = pinned_local_input(db, snapshot, job, row["node_id"], port)
            if source is None or source["evidence_sha256"] != receipt["inputs"][port]:
                return {**result, "status": "UNVERIFIED"}
        except (ValueError, KeyError, TypeError, RecursionError, OSError, SyntaxError, Image.DecompressionBombError):
            return {**result, "status": "UNVERIFIED"}
    result.update(status="VERIFIED", node_id=row["node_id"], node_kind=kind, shot=pin["shot_number"],
                  source_sha256=source_sha256, png_sha256=pin["sha256"], graph_sha256=pin["graph_sha256"],
                  receipt_sha256=row["evidence_sha256"])
    if kind == "edit":
        result["source_image_operation_id"] = receipt["edit_source"]["operation_id"]
        result["source_receipt_sha256"] = receipt["inputs"]["image"]
    if capture is not None:
        capture(candidate[0])
    return result


def read_candidate_evidence(data_dir, image_operation_id, *, capture=None):
    operation = str(image_operation_id)
    database = (Path(data_dir) / "receipts.sqlite3").resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if ImageCandidates.reserved_by_workflow(db, operation):
            return {"image_operation_id": operation, "status": "PARENT_OPERATION_REQUIRED"}
        row = db.execute("""
            SELECT candidate.status, candidate.approval, candidate.image, candidate.image_sha256,
                   candidate.evidence_sha256, output.evidence_sha256
            FROM comfy_reference_candidates_v1 AS candidate
            LEFT JOIN comfy_reference_outputs_v1 AS output USING(operation_id)
            WHERE candidate.operation_id=?
        """, (operation,)).fetchone()
    result = {"image_operation_id": operation, "status": row[0] if row else "UNKNOWN"}
    if not row or row[0] != "READY_FOR_REVIEW":
        return result
    _, approval, body, digest, receipt, output_receipt = row
    try:
        approved = ImageApproval.model_validate_json(approval)
        if (approved.operation_id != image_operation_id or not receipt or receipt != output_receipt
                or not matches_png(body, digest)):
            raise ValueError("Receipt mismatch")
    except (TypeError, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        return {**result, "status": "UNVERIFIED"}
    if capture is not None:
        capture(body)
    return {**result, "status": "VERIFIED", "shot": approved.shot_number, "source_sha256": approved.source_sha256,
            "png_sha256": digest,
            "graph_sha256": approved.graph_sha256, "receipt_sha256": receipt}


def matches_png(body, digest):
    if not isinstance(body, bytes) or sha256(body).hexdigest() != digest:
        return False
    with open_checked_image(body) as image:
        return image.format == "PNG"


def image_execution_evidence(jobs, receipt):
    """Describe the newest approved graph per image node and its matching attempt."""
    attempts = {item["node_id"]: item for item in receipt.get("node_attempts", [])
                if item["adapter"] == COMFY_IMAGE_NAMESPACE}
    if not attempts and not receipt.get("image_dispatch_approved_nodes"):
        return {}
    with closing(jobs.connect()) as db:
        db.execute("BEGIN")
        current = db.execute("SELECT revision FROM production_queue_v1 WHERE operation_id=?",
                             (receipt["operation_id"],)).fetchone()
        if current is None or current["revision"] != receipt["revision"]:
            return {}
        rows = db.execute("""
            SELECT node_id, operation_id, payload, sha256 FROM image_node_approvals_v1
            WHERE job_id=? ORDER BY attempt DESC
        """, (receipt["operation_id"],)).fetchall()
    evidence = {}
    for row in rows:
        node = row["node_id"]
        if node in evidence:
            continue
        evidence[node] = {"status": "UNAVAILABLE"}
        try:
            package = json.loads(row["payload"])
            if (digest_json(package) != row["sha256"]
                    or package["plan_sha256"] != receipt["snapshot"]["plan_sha256"]):
                continue
            graph = package["graph"]
            approval = ImageApproval.model_validate_json(json.dumps(package["approval"]))
            if str(approval.operation_id) != row["operation_id"]:
                continue
            check_graph(approval, graph)
            inputs = {item["class_type"]: item["inputs"] for item in graph.values()}
            attempt = attempts.get(node, {})
            output = attempt.get("generated_image") or {}
            executed = (attempt.get("status"), attempt.get("provider_job_id")) == ("SUCCEEDED", row["operation_id"])
            if executed and (output.get("approval_sha256") != digest_json(package["approval"])
                             or output.get("graph_sha256") != approval.graph_sha256):
                continue
            evidence[node] = {
                "status": "EXECUTED" if executed else "REGISTERED",
                "image_operation_id": row["operation_id"],
                "graph_sha256": approval.graph_sha256,
                "positive_prompt": inputs["CLIPTextEncode"]["text"],
                "model": inputs["UNETLoader"]["unet_name"],
                "width": approval.width,
                "height": approval.height,
                "seed": str(inputs["RandomNoise"]["noise_seed"]),
                "steps": inputs["Flux2Scheduler"]["steps"],
                "cfg": inputs["CFGGuider"]["cfg"],
                "sampler": inputs["KSamplerSelect"]["sampler_name"],
                "references": [{"slot": anchor.slot, "sha256": anchor.sha256} for anchor in approval.runtime_inputs],
            }
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--job", type=UUID, help="Required for an image tied to a workflow node")
    parser.add_argument("--image", type=UUID, required=True)
    options = parser.parse_args()
    try:
        args = ImageNodeEvidenceArgs(operation_id=options.job, image_operation_id=options.image)
        result = read_image_evidence(options.data_dir, args)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    return 0 if result["status"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
