from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal, Protocol
from uuid import uuid4

from composition_binding import composition_pin_matches, queue_bound_composition
from content_index import digest_json
from episode_image_nodes import generated_image_output, image_pin_matches
from job_queue import (
    COMFY_IMAGE_NAMESPACE, COMFY_NAMESPACE, DISPATCH_OPEN_STATES, EPISODE_BOUND_CAPABILITIES, EPISODE_IMAGE_CAPABILITIES, EPISODE_SOURCE,
    LOCAL_PLAN_NAMESPACE, PERSISTED_ORDER_INVALID, PROVIDER_UNRESOLVED,
    REUSE_NAMESPACE, SHARED_WAITING, JobQueue, persisted_order_problems,
)
from media_runtime import read_verified_video


OPEN_STATES = DISPATCH_OPEN_STATES


@dataclass(frozen=True)
class Observation:
    provider_job_id: str
    status: Literal["PROVIDER_QUEUED", "RUNNING", "PROVIDER_COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED"]
    evidence_sha256: str | None = None
    issue_code: Literal["COMFY_OOM", "START_IMAGE_UNAVAILABLE", "START_IMAGE_LOCK_UNAVAILABLE"] | None = None


class Adapter(Protocol):
    namespace: str
    capabilities: frozenset[str]

    def authorize(self, job_id: str, snapshot: dict, node: dict) -> dict | None:
        """Check an existing per-job approval locally and return its immutable evidence."""

    def submit(self, intent: dict) -> Observation:
        """Submit the reserved provider ID once; only validated evidence counts as success."""

    def lookup(self, provider_job_id: str) -> Observation | None:
        """Return evidence only for the exact original provider ID."""


class DispatchWorker:
    def __init__(self, jobs: JobQueue, adapter: Adapter, *, gpu_guard=None):
        if gpu_guard is not None and gpu_guard.db_uri != jobs.db_uri:
            raise ValueError("The GPU lease and dispatch record must share the same database")
        self.jobs = jobs
        self.adapter = adapter
        self.gpu_guard = gpu_guard
        self.block_reason = None

    def read(self, provider_job_id: str):
        with closing(self.jobs.connect()) as db:
            row = db.execute("SELECT * FROM node_dispatch_v1 WHERE provider_job_id=?",
                             (provider_job_id,)).fetchone()
        return None if row is None else self.record(row)

    @staticmethod
    def record(row):
        intent = json.loads(row["intent"])
        if not isinstance(intent, dict):
            raise ValueError("Invalid stored dispatch intent")
        result = {**intent, "status": row["status"],
                  "evidence_sha256": row["evidence_sha256"], "observed_at": row["observed_at"]}
        if row["issue_code"] is not None:
            result["issue_code"] = row["issue_code"]
        return result

    def claim(self, *, expected=None, build_local=None):
        if build_local is not None and (self.adapter.namespace != LOCAL_PLAN_NAMESPACE or self.gpu_guard is not None):
            raise ValueError("Local completion requires a local planning adapter")
        self.block_reason = None
        source = EPISODE_SOURCE if build_local is not None else None
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            queue = db.execute("""
                SELECT job.operation_id, job.snapshot, job.revision
                FROM production_queue_v1 AS job
                LEFT JOIN production_queue_order_v1 AS ordering USING (operation_id)
                WHERE job.status='QUEUED'
                  AND (? IS NULL OR json_extract(job.snapshot, '$.source')=?
                                 OR json_type(job.snapshot, '$.story_trial')='object')
                ORDER BY (SELECT count(*) FROM node_dispatch_v1 WHERE job_id=job.operation_id),
                         ordering.queue_rank NULLS LAST, job.created_at, job.operation_id
            """, (source, source))
            for job_id, snapshot, revision in queue:
                if expected is not None and (job_id, revision) != expected[:2]:
                    continue
                frozen = json.loads(snapshot)
                intent = self.next_intent(db, job_id, frozen)
                if intent is not None:
                    if expected is not None and intent["attempt"] != expected[2]:
                        continue
                    if self.gpu_guard is not None:
                        approval = intent["approval"]
                        if approval["input_sha256s"] != intent["inputs"]:
                            self.block_reason = "UPSTREAM_ARTIFACT_MISMATCH"
                            return None
                        provider_id = intent["provider_job_id"]
                        reserved = self.gpu_guard.reserve(
                            db, provider_id, provider_id, approval["requested_mib"],
                            approval["timeout_seconds"], parent=job_id,
                        )
                        if reserved != "CLAIMED":
                            self.block_reason = reserved
                            return None
                    issue = intent.get("local_issue")
                    native = build_local is not None and frozen.get("recompose") and intent["node"]["kind"] == "compose"
                    if native and issue is None:
                        try:
                            queue_bound_composition(db, intent["provider_job_id"], frozen["composition_binding"])
                        except (ValueError, TypeError, KeyError):
                            issue = "COMPOSITION_BINDING_UNAVAILABLE"
                        else:
                            intent["native_composition"] = True
                    payload = build_local(intent, frozen) if build_local is not None and not native and issue is None else None
                    if issue is not None:
                        status, evidence = "FAILED", digest_json(intent)
                    elif payload is not None:
                        status, evidence = "SUCCEEDED", sha256(payload).hexdigest()
                    else:
                        status, evidence = "DISPATCHING", None
                    observed = datetime.now(UTC).isoformat() if evidence is not None else None
                    db.execute("""
                        INSERT INTO node_dispatch_v1
                        (job_id, node_id, provider_job_id, namespace, status, intent, attempt, evidence_sha256, observed_at, issue_code)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (job_id, intent["node"]["id"], intent["provider_job_id"],
                          self.adapter.namespace, status, json.dumps(intent, ensure_ascii=False), intent["attempt"],
                          evidence, observed, issue))
                    if payload is not None:
                        db.execute("INSERT INTO local_plan_artifacts_v1 VALUES (?, ?)",
                                   (intent["provider_job_id"], payload))
                        if intent["node"]["kind"] == "compose" and "composition_binding" in frozen:
                            self.finish_complete(db, intent["provider_job_id"])
                    return intent
        return None

    def next_intent(self, db, job_id, snapshot, *, resolve_shared=None):
        # A persisted order that is not the validator's deterministic order would dispatch
        # nothing (or the wrong node) and starve downstream nodes: refuse it by name.
        if persisted_order_problems(snapshot):
            self.block_reason = PERSISTED_ORDER_INVALID
            return None
        rows = list(db.execute("""
            SELECT node_id, provider_job_id, namespace, status, evidence_sha256, retry_requested, attempt, intent,
                   receipt_json, payload
            FROM node_dispatch_v1 LEFT JOIN verified_artifacts_v1 USING (provider_job_id)
            LEFT JOIN local_plan_artifacts_v1 USING (provider_job_id)
            WHERE job_id=? AND NOT (status=? AND provider_job_id IS ?) ORDER BY sequence
        """, (job_id, SHARED_WAITING, resolve_shared)))
        if any(row["status"] in OPEN_STATES for row in rows):
            return None
        nodes = {node["id"]: node for node in snapshot["workflow"]["nodes"]}
        track = snapshot.get("dialogue_track")
        track_available = None
        composition_available = None
        local_voice_outputs = set()
        latest = {row["node_id"]: row for row in rows}
        outputs = {}
        for row in rows:
            if row["status"] != "SUCCEEDED":
                continue
            if row["namespace"] == COMFY_IMAGE_NAMESPACE and not generated_image_output(
                    db, snapshot, row["provider_job_id"], row["payload"], row["evidence_sha256"]):
                continue
            if row["namespace"] == LOCAL_PLAN_NAMESPACE and (
                not isinstance(row["payload"], bytes) or sha256(row["payload"]).hexdigest() != row["evidence_sha256"]
            ):
                continue
            if row["namespace"] == LOCAL_PLAN_NAMESPACE and nodes[row["node_id"]]["kind"] == "voice":
                if track is not None:
                    outputs[row["node_id"]] = track["sha256"]
                    local_voice_outputs.add(row["node_id"])
                continue
            if (row["namespace"] == LOCAL_PLAN_NAMESPACE and nodes[row["node_id"]]["kind"] in EPISODE_IMAGE_CAPABILITIES
                    and not image_pin_matches(db, snapshot, row["node_id"])):
                continue
            if row["namespace"] == LOCAL_PLAN_NAMESPACE and nodes[row["node_id"]]["kind"] in EPISODE_BOUND_CAPABILITIES:
                if composition_available is None:
                    composition_available = composition_pin_matches(db, Path.from_uri(self.jobs.db_uri).parent, snapshot)
                if not composition_available:
                    continue
            if row["namespace"] in {COMFY_NAMESPACE, REUSE_NAMESPACE}:
                if row["receipt_json"] is None:
                    continue
                try:
                    artifact = json.loads(row["receipt_json"])
                    if (artifact["provider_job_id"], artifact["sha256"], artifact["full_decode"]) != (
                        row["provider_job_id"], row["evidence_sha256"], "PASS",
                    ):
                        continue
                    read_verified_video(Path.from_uri(self.jobs.db_uri).parent, row["evidence_sha256"])
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            outputs[row["node_id"]] = row["evidence_sha256"]
        upstream = defaultdict(list)
        for edge in snapshot["workflow"]["edges"]:
            upstream[edge["target"]].append(edge)
        for node_id in snapshot["order"]:
            node = nodes[node_id]
            dependencies = upstream[node_id]
            previous = latest.get(node_id)
            if node["kind"] not in self.adapter.capabilities:
                continue
            if previous is not None and (
                previous["status"] != "FAILED" or not previous["retry_requested"]
                or previous["namespace"] != self.adapter.namespace
            ):
                continue
            if any(edge["source"] not in outputs for edge in dependencies):
                continue
            approval = self.adapter.authorize(job_id, snapshot, node)
            if approval is None:
                continue
            local_voice = self.adapter.namespace == LOCAL_PLAN_NAMESPACE and node["kind"] == "voice"
            issue = None
            if self.adapter.namespace == LOCAL_PLAN_NAMESPACE and node["kind"] in EPISODE_IMAGE_CAPABILITIES:
                if not image_pin_matches(db, snapshot, node_id):
                    issue = "IMAGE_INPUT_UNAVAILABLE"
            if self.adapter.namespace == LOCAL_PLAN_NAMESPACE and node["kind"] in EPISODE_BOUND_CAPABILITIES:
                if composition_available is None:
                    composition_available = composition_pin_matches(db, Path.from_uri(self.jobs.db_uri).parent, snapshot)
                if not composition_available:
                    issue = "COMPOSITION_BINDING_UNAVAILABLE"
            if local_voice or any(edge["source"] in local_voice_outputs for edge in dependencies):
                if track_available is None:
                    track_available = track is not None and self.jobs.pin_dialogue(db, track["operation_id"], snapshot["episode"]) == track
                if not track_available:
                    if not local_voice:
                        continue
                    issue = "DIALOGUE_UNAVAILABLE"
            if self.adapter.namespace == COMFY_NAMESPACE:
                registered = db.execute("""
                    SELECT approval FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?
                """, (job_id, node_id)).fetchone()
                if registered is not None and json.loads(registered["approval"]) != approval:
                    self.block_reason = "REGISTERED_APPROVAL_MISMATCH"
                    continue
            if self.adapter.namespace == COMFY_NAMESPACE and previous is not None:
                prior_approval = json.loads(previous["intent"])["approval"]
                if any(approval.get(key) != prior_approval.get(key) for key in (
                        "port", "comfyui_version", "graph_sha256", "input_sha256s", "shot_number",
                        "prompt_node_id", "output_node_id", "video_spec", "reuse_context", "start_image_generation", "prompt_profile")):
                    self.block_reason = "ORIGINAL_RETRY_BINDING_MISMATCH"
                    continue
            return {
                "approval": approval,
                "job_id": job_id,
                "attempt": previous["attempt"] + 1 if previous else 1,
                "node": node,
                "plan_sha256": snapshot["plan_sha256"],
                "adapter": self.adapter.namespace,
                "provider_job_id": str(uuid4()),
                "inputs": {edge["input"]: outputs[edge["source"]] for edge in dependencies},
                **({"local_issue": issue} if issue is not None else {}),
            }
        return None

    def settle(self, provider_job_id, observation: Observation | None, *, artifact=None):
        status = "UNKNOWN"
        evidence = None
        issue = None
        if observation is not None and observation.provider_job_id == provider_job_id:
            if observation.status in {"PROVIDER_QUEUED", "RUNNING"}:
                status = observation.status
            elif observation.status in {"PROVIDER_COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED"} and re.fullmatch(
                r"[a-f0-9]{64}", observation.evidence_sha256 or "",
            ):
                status = observation.status
                evidence = observation.evidence_sha256
                if (self.adapter.namespace == COMFY_NAMESPACE and status == "FAILED"
                        and observation.issue_code in {"COMFY_OOM", "START_IMAGE_UNAVAILABLE", "START_IMAGE_LOCK_UNAVAILABLE"}):
                    issue = observation.issue_code
        if status == "SUCCEEDED" and self.adapter.namespace == COMFY_NAMESPACE:
            if (not isinstance(artifact, dict) or artifact.get("sha256") != evidence
                    or artifact.get("provider_job_id") != provider_job_id
                    or artifact.get("full_decode") != "PASS"
                    or not re.fullmatch(r"[a-f0-9]{64}", artifact.get("provider_result_sha256") or "")):
                return self.read(provider_job_id)
        observed_at = datetime.now(UTC).isoformat() if status != "UNKNOWN" else None
        with closing(self.jobs.connect()) as db, db:
            if status == "SUCCEEDED" and self.adapter.namespace == COMFY_NAMESPACE:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""
                    SELECT * FROM node_dispatch_v1 WHERE provider_job_id=? AND namespace=?
                """, (provider_job_id, self.adapter.namespace)).fetchone()
                if row is None or row["status"] != "PROVIDER_COMPLETED" or (
                    row["evidence_sha256"] != artifact["provider_result_sha256"]
                ):
                    return None if row is None else self.record(row)
                db.execute("INSERT INTO verified_artifacts_v1 VALUES (?, ?)",
                           (provider_job_id, json.dumps(artifact, ensure_ascii=False)))
            changed = db.execute("""
                UPDATE node_dispatch_v1
                SET status=?, evidence_sha256=?, issue_code=?, observed_at=COALESCE(?, observed_at)
                WHERE provider_job_id=? AND namespace=?
                  AND (status IN ('DISPATCHING', 'UNKNOWN')
                       OR (status='PROVIDER_QUEUED' AND ?!='UNKNOWN')
                       OR (status='RUNNING' AND ? NOT IN ('UNKNOWN', 'PROVIDER_QUEUED'))
                       OR (status='PROVIDER_COMPLETED' AND ?='SUCCEEDED'))
            """, (status, evidence, issue, observed_at, provider_job_id, self.adapter.namespace, status, status, status))
            if changed.rowcount and self.gpu_guard is not None:
                outcome = {"PROVIDER_COMPLETED": "COMPLETED", "FAILED": "FAILED", "CANCELLED": "CANCELLED"}.get(status)
                if outcome is not None:
                    self.gpu_guard.release(db, provider_job_id, provider_job_id, outcome)
            if changed.rowcount and status not in PROVIDER_UNRESOLVED:
                self.jobs.finish_cancel_after_settlement(db, provider_job_id)
            if changed.rowcount and self.adapter.namespace == COMFY_NAMESPACE and status in {"FAILED", "CANCELLED"}:
                affected = db.execute("""
                    UPDATE node_dispatch_v1 SET status='FAILED', evidence_sha256=?, observed_at=?, issue_code=?
                    WHERE namespace=? AND status=? AND json_valid(intent)
                      AND json_extract(intent, '$.shared_request.provider_job_id')=?
                    RETURNING job_id
                """, (evidence, observed_at, issue, REUSE_NAMESPACE, SHARED_WAITING, provider_job_id)).fetchall()
                db.executemany("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", affected)
            if changed.rowcount and status == "SUCCEEDED":
                self.finish_complete(db, provider_job_id)
        return self.read(provider_job_id)

    @staticmethod
    def finish_complete(db, provider_job_id):
        db.execute("""
            UPDATE production_queue_v1 AS job SET status='COMPLETED', revision=revision+1
            WHERE job.status IN ('QUEUED', 'PAUSED')
              AND job.operation_id=(SELECT job_id FROM node_dispatch_v1 WHERE provider_job_id=?)
              AND json_array_length(job.snapshot, '$.order')=(
                SELECT count(DISTINCT node_id) FROM node_dispatch_v1
                WHERE job_id=job.operation_id AND status='SUCCEEDED'
              )
        """, (provider_job_id,))

    def tick(self, *, expected=None):
        intent = self.claim(expected=expected)
        if intent is None:
            return None
        try:
            observation = self.adapter.submit(intent)
        except OSError:
            observation = None
        return self.settle(intent["provider_job_id"], observation)

    def reconcile(self, provider_job_id: str):
        current = self.read(provider_job_id)
        if current is None or current["adapter"] != self.adapter.namespace:
            return None
        if current["status"] not in PROVIDER_UNRESOLVED:
            return current
        try:
            observation = self.adapter.lookup(provider_job_id)
        except OSError:
            observation = None
        if observation is None and current["status"] != "DISPATCHING":
            return self.read(provider_job_id)
        return self.settle(provider_job_id, observation)
