from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator

from comfy_h3 import StoryVideoRoute, freeze_video_route, reference_slots
from composition_binding import composition_pin_matches, pin_existing_composition
from content_index import digest_json
from episode_assets import EpisodeAssets, checked_reference, freeze_references
from episode_audio import EpisodeAudio, complete_track
from episode_image_nodes import edit_source_matches, generated_image_output, image_pin_matches, pin_comfy_image
from workflows import Workflow, validate_workflow
from media_runtime import read_verified_video
from production_plan import read_first_episode
from production.retired_film_versions import load_retired_versions
from styles import freeze_workflow_style
from story_production import StoryProduction


CAPACITY = 12
EPISODE_SOURCE = "first-episode-v1"
LOCAL_PLAN_NAMESPACE = "first-episode-plan-v1"
COMFY_NAMESPACE = "comfy-local-v1"
COMFY_IMAGE_NAMESPACE = "comfy-image-node-v1"
REUSE_NAMESPACE = "verified-video-reuse-v1"
EPISODE_IMAGE_CAPABILITIES = frozenset({"image", "edit"})
EPISODE_CUT_CAPABILITIES = frozenset({"video", "compose"})
EPISODE_BOUND_CAPABILITIES = EPISODE_CUT_CAPABILITIES | {"music"}
EPISODE_PLANNING_CAPABILITIES = frozenset({"script", "board", "camera", "voice"}) | EPISODE_IMAGE_CAPABILITIES
SHARED_WAITING = "WAITING_SHARED"
PROVIDER_UNRESOLVED = ("DISPATCHING", "UNKNOWN", "PROVIDER_QUEUED", "RUNNING")
DISPATCH_OPEN_STATES = (*PROVIDER_UNRESOLVED, "PROVIDER_COMPLETED", SHARED_WAITING)
UNRESOLVED_PLACEHOLDERS = ", ".join("?" for _ in PROVIDER_UNRESOLVED)
TRANSITIONS = {
    "pause": {"QUEUED": "PAUSED"},
    "resume": {"PAUSED": "QUEUED"},
    "cancel": {"QUEUED": "CANCELLED", "PAUSED": "CANCELLED"},
    "archive": {"CANCELLED": "ARCHIVED", "COMPLETED": "ARCHIVED"},
}


# Persisted-order invariant (P1-3, 2026-12-01): the snapshot's order is a cache of
# validate_workflow's deterministic Kahn result. Recomputing it on load is the one cheap
# invariant that stops a handwritten/legacy/edited order from silently starving the
# queue into WAITING_FOR_INPUTS; no second DAG engine and no schema change is added.
INVALID_PLAN = "INVALID_PLAN"
PERSISTED_ORDER_INVALID = "PERSISTED_ORDER_INVALID"


def persisted_order_problems(snapshot) -> list[str]:
    """Reasons the persisted execution order is not the validator's deterministic order."""
    if not isinstance(snapshot, dict):
        return ["snapshot 不是 JSON 物件"]
    try:
        workflow = Workflow.model_validate_json(
            json.dumps(snapshot.get("workflow"), ensure_ascii=False))
    except (ValueError, TypeError):
        return ["持久化流程無法通過目前的流程 schema 驗證"]
    checks = validate_workflow(workflow, trial=snapshot.get("story_trial") is not None)
    if checks["errors"]:
        return [f"持久化流程已失效：{error}" for error in checks["errors"]]
    expected = checks["order"]
    order = snapshot.get("order")
    if not isinstance(order, list) or any(not isinstance(node_id, str) for node_id in order):
        return ["持久化執行順序缺失或格式錯誤"]
    if len(order) != len(expected):
        return [f"持久化執行順序有 {len(order)} 個節點，流程驗證器要求 {len(expected)} 個"]
    for index, (recorded, required) in enumerate(zip(order, expected)):
        if recorded != required:
            return [f"持久化執行順序第 {index + 1} 位與流程驗證器的確定性拓撲順序不符"]
    return []


class JobChoices(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_id: UUID4
    source: Literal["first-episode-v1"] | None = None
    dialogue_track_id: UUID4 | None = None
    verified_composition_id: UUID4 | None = None
    recompose: bool = Field(default=False, strict=True)
    story_operation_id: UUID4 | None = None
    story_trial_shot: int | None = Field(default=None, ge=1, le=30, strict=True)
    story_video_route: StoryVideoRoute | None = None

    @model_validator(mode="after")
    def single_source(self):
        if self.story_operation_id and (self.source or self.dialogue_track_id or self.verified_composition_id or self.recompose):
            raise ValueError("A new story uses a single source and its own materials")
        if self.story_trial_shot is not None and not self.story_operation_id:
            raise ValueError("A trial requires an adopted story")
        if self.story_video_route is not None and self.story_trial_shot is None:
            raise ValueError("An H3 route requires a specific shot")
        return self


class JobAdmission(JobChoices):
    operation_id: UUID4


class JobAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["pause", "resume", "cancel", "archive"]
    revision: int = Field(ge=0)


class JobMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    direction: Literal["up", "down"]
    revision: int = Field(ge=0, strict=True)
    neighbor_id: UUID4
    neighbor_revision: int = Field(ge=0, strict=True)


class JobRetry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    node_id: UUID4
    provider_job_id: UUID4


class JobQueue:
    def __init__(self, db_uri: str):
        self.db_uri = db_uri
        self.episode_assets = EpisodeAssets(db_uri)
        self.episode_audio = EpisodeAudio(self.episode_assets)
        self.story_production = StoryProduction(db_uri)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS production_queue_v1 (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    template_id TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS production_queue_order_v1 (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    queue_rank INTEGER NOT NULL
                )
            """)
            db.execute(f"""
                CREATE TRIGGER IF NOT EXISTS production_queue_active_capacity_v1
                BEFORE INSERT ON production_queue_v1
                WHEN NEW.status IN ('QUEUED', 'PAUSED', 'CANCELLING')
                  AND (SELECT count(*) FROM production_queue_v1
                       WHERE status IN ('QUEUED', 'PAUSED', 'CANCELLING')) >= {CAPACITY}
                BEGIN
                    SELECT RAISE(ABORT, 'LS4 active queue capacity reached');
                END
            """)
            self.sync_ranks(db)

            db.execute("""
                CREATE TABLE IF NOT EXISTS node_dispatch_v1 (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    provider_job_id TEXT NOT NULL UNIQUE,
                    namespace TEXT NOT NULL,
                    status TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    evidence_sha256 TEXT,
                    observed_at TEXT,
                    issue_code TEXT,
                    retry_requested INTEGER NOT NULL DEFAULT 0,
                    attempt INTEGER NOT NULL,
                    UNIQUE(job_id, node_id, attempt)
                )
            """)
            attempt_columns = {row["name"] for row in db.execute("PRAGMA table_info(node_dispatch_v1)")}
            if "observed_at" not in attempt_columns:
                db.execute("ALTER TABLE node_dispatch_v1 ADD COLUMN observed_at TEXT")
            if "issue_code" not in attempt_columns:
                db.execute("ALTER TABLE node_dispatch_v1 ADD COLUMN issue_code TEXT")
            db.execute("""
                CREATE TABLE IF NOT EXISTS verified_artifacts_v1 (
                    provider_job_id TEXT PRIMARY KEY NOT NULL,
                    receipt_json TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS local_plan_artifacts_v1 (
                    provider_job_id TEXT PRIMARY KEY NOT NULL,
                    payload BLOB NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS comfy_browser_approvals_v1 (
                    job_id TEXT NOT NULL, node_id TEXT NOT NULL, approval TEXT NOT NULL,
                    graph TEXT NOT NULL, shot_list BLOB NOT NULL, package_sha256 TEXT NOT NULL,
                    PRIMARY KEY(job_id, node_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS comfy_planning_v1 (
                    job_id TEXT NOT NULL, node_id TEXT NOT NULL, approval TEXT NOT NULL,
                    PRIMARY KEY(job_id, node_id)
                )
            """)

    def connect(self, mode="rw"):
        connection = sqlite3.connect(f"{self.db_uri}?mode={mode}", uri=True)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def find(db, operation_id: str):
        return db.execute("""
            SELECT job.*, ordering.queue_rank
            FROM production_queue_v1 AS job
            LEFT JOIN production_queue_order_v1 AS ordering USING (operation_id)
            WHERE job.operation_id=?
        """, (operation_id,)).fetchone()

    @staticmethod
    def sync_ranks(db):
        # Older service processes can still insert rows without an explicit rank.
        db.execute("""
            INSERT INTO production_queue_order_v1 (operation_id, queue_rank)
            SELECT job.operation_id,
                   (SELECT COALESCE(max(queue_rank), 0) FROM production_queue_order_v1)
                   + row_number() OVER (ORDER BY job.created_at, job.operation_id)
            FROM production_queue_v1 AS job
            LEFT JOIN production_queue_order_v1 AS ordering USING (operation_id)
            WHERE ordering.operation_id IS NULL
        """)

    @staticmethod
    def record(row):
        return {
            "operation_id": row["operation_id"], "template_id": row["template_id"],
            "snapshot": json.loads(row["snapshot"]), "status": row["status"],
            "revision": row["revision"], "created_at": row["created_at"],
            "queue_rank": row["queue_rank"],
            "execution_available": False,
        }

    @staticmethod
    def outcome(operation_id, status, message):
        return {"operation_id": operation_id, "status": status, "message": message}

    def retirement_conflict(self, operation_id, *source_ids):
        identities = [identity for identity in source_ids if identity is not None]
        if not identities:
            return None
        try:
            policy = load_retired_versions()
            for identity in identities:
                policy.require_usable(job_id=identity)
        except ValueError as error:
            return self.outcome(operation_id, "CONFLICT", str(error))
        return None

    def progress(self, operation_id: str) -> dict:
        with closing(sqlite3.connect(self.db_uri + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            job = db.execute("""
                SELECT status, json_array_length(snapshot, '$.workflow.nodes')
                FROM production_queue_v1 WHERE operation_id=?
            """, (operation_id,)).fetchone()
            if job is None:
                return self.outcome(operation_id, "UNKNOWN", "查無此佇列操作。")
            counts = dict(db.execute("""
                SELECT CASE WHEN ? AND retry_requested=1 AND status='FAILED' THEN 'RETRY_QUEUED' ELSE status END, count(*)
                FROM node_dispatch_v1 WHERE sequence IN (
                    SELECT max(sequence) FROM node_dispatch_v1 WHERE job_id=? GROUP BY node_id
                ) GROUP BY 1
            """, (job[0] in {"QUEUED", "PAUSED"}, operation_id)))
        return {"operation_id": operation_id, "status": job[0], "node_count": job[1],
                "latest_attempt_counts": counts}

    def get(self, operation_id: str, *, verify_artifacts=True) -> dict:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row = self.find(db, operation_id)
            if row is None:
                return self.outcome(operation_id, "UNKNOWN", "查無此佇列操作。")
            record = self.record(row)
            attempts = [dict(entry) for entry in db.execute("""
                SELECT node_id, provider_job_id, namespace AS adapter, status,
                       evidence_sha256, observed_at, issue_code, attempt, retry_requested, receipt_json,
                       payload AS local_payload,
                       CASE WHEN json_valid(intent) THEN json_extract(intent, '$.native_composition') END AS native_compose,
                       CASE WHEN json_valid(intent) THEN json_extract(intent, '$.shared_request.provider_job_id') END
                            AS shared_source_provider_job_id,
                       CASE WHEN status='PROVIDER_COMPLETED' AND json_valid(intent)
                            THEN json_type(intent, '$.approval.reuse_context') END AS reuse_context_type
                FROM node_dispatch_v1 LEFT JOIN verified_artifacts_v1 USING (provider_job_id)
                LEFT JOIN local_plan_artifacts_v1 USING (provider_job_id)
                WHERE job_id=? ORDER BY sequence
            """, (operation_id,))]
            approvals = db.execute("""
                SELECT node_id, approval, graph, package_sha256
                FROM comfy_browser_approvals_v1 WHERE job_id=? ORDER BY node_id
            """, (operation_id,)).fetchall()
            track = record["snapshot"].get("dialogue_track")
            dialogue_available = bool(verify_artifacts and track and
                                      self.pin_dialogue(db, track["operation_id"], record["snapshot"]["episode"]) == track)
            images_available = {
                node_id for node_id in record["snapshot"].get("image_bindings", {})
                if verify_artifacts and image_pin_matches(db, record["snapshot"], node_id)
            }
            image_approvals = set()
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name='image_node_approvals_v1'").fetchone():
                latest = {item["node_id"]: item for item in attempts}
                for approved_node, approved_attempt in db.execute(
                    "SELECT node_id,attempt FROM image_node_approvals_v1 WHERE job_id=?", (operation_id,),
                ):
                    prior = latest.get(approved_node)
                    if approved_attempt == (prior["attempt"] + 1 if prior else 1):
                        image_approvals.add(approved_node)
            for attempt in attempts:
                if (verify_artifacts and attempt["adapter"] == COMFY_IMAGE_NAMESPACE
                        and attempt["status"] == "SUCCEEDED"):
                    pin = generated_image_output(db, record["snapshot"], attempt["provider_job_id"],
                                                 attempt["local_payload"], attempt["evidence_sha256"])
                    attempt["generated_image"] = pin
                    if pin:
                        images_available.add(attempt["node_id"])
            composition_available = verify_artifacts and composition_pin_matches(
                db, Path.from_uri(self.db_uri).parent, record["snapshot"],
            )
            if record["snapshot"].get("recompose"):
                for attempt in attempts:
                    if attempt["native_compose"] != 1:
                        continue
                    native = db.execute("""
                        SELECT operation_id, status, reason, bundle_sha256 FROM episode_compositions_v1 WHERE operation_id=?
                    """, (attempt["provider_job_id"],)).fetchone()
                    if native is not None:
                        attempt["native_composition"] = dict(native)
                        if verify_artifacts and native["status"] == "SUCCEEDED":
                            output = pin_existing_composition(db, Path.from_uri(self.db_uri).parent,
                                                              native["operation_id"], record["snapshot"])
                            binding = record["snapshot"]["composition_binding"]
                            payload = attempt["local_payload"]
                            exact = bool(output and output["cut_sha256"] == binding["cut_sha256"]
                                         and output.get("music") == binding.get("music")
                                         and isinstance(payload, bytes)
                                         and sha256(payload).hexdigest() == attempt["evidence_sha256"])
                            if exact:
                                try:
                                    proof = json.loads(payload)
                                    exact = (proof["role"], proof["composition_operation_id"], proof["bundle_sha256"],
                                             proof["source_composition_operation_id"], proof["files"]) == (
                                        "NATIVE_WORKFLOW_COMPOSITION", native["operation_id"], output["bundle_sha256"],
                                        binding["operation_id"], output["files"],
                                    )
                                except (ValueError, KeyError, TypeError):
                                    exact = False
                            attempt["native_composition"]["available"] = exact
                            if exact:
                                attempt["native_composition"]["files"] = output["files"]
        for attempt in attempts:
            attempt.pop("native_compose")
            local_payload = attempt.pop("local_payload")
            if attempt["adapter"] in {LOCAL_PLAN_NAMESPACE, COMFY_IMAGE_NAMESPACE} and attempt["status"] == "SUCCEEDED":
                attempt["local_plan_artifact"] = isinstance(local_payload, bytes) and (
                    sha256(local_payload).hexdigest() == attempt["evidence_sha256"]
                )
            attempt["retry_requested"] = bool(attempt["retry_requested"])
            if attempt.pop("reuse_context_type") not in {None, "null"}:
                attempt["verification_requires_identity"] = True
            if attempt["issue_code"] is None:
                del attempt["issue_code"]
            artifact = attempt.pop("receipt_json")
            if attempt["shared_source_provider_job_id"] is None:
                del attempt["shared_source_provider_job_id"]
            if artifact is not None:
                attempt["artifact"] = json.loads(artifact)
                if verify_artifacts:
                    try:
                        read_verified_video(Path.from_uri(self.db_uri).parent, attempt["evidence_sha256"])
                        attempt["artifact_available"] = True
                    except (OSError, ValueError):
                        attempt["artifact_available"] = False
        if attempts:
            record["node_attempts"] = attempts
        if approvals:
            record["dispatch_approved_nodes"] = [entry["node_id"] for entry in approvals]
        if image_approvals:
            record["image_dispatch_approved_nodes"] = sorted(image_approvals)
        order_problems = persisted_order_problems(record["snapshot"])
        if order_problems:
            record["plan_problems"] = order_problems
            record["execution_failure"] = {
                "failure": INVALID_PLAN,
                "reason": PERSISTED_ORDER_INVALID,
                "message": "持久化的流程順序與流程驗證器的確定性拓撲順序不一致；已停止派送以免無聲卡住。",
            }
        workflow = record["snapshot"].get("workflow", {})
        if verify_artifacts and isinstance(workflow.get("nodes"), list) and isinstance(workflow.get("edges"), list):
            record["execution_nodes"] = self.execution_nodes(
                record, attempts, approvals, dialogue_available, images_available, composition_available,
                image_approvals, order_problems=order_problems,
            )
        return record

    @staticmethod
    def execution_nodes(record, attempts, approvals, dialogue_available, images_available, composition_available,
                        image_approvals, *, order_problems=()):
        snapshot = record["snapshot"]
        nodes = snapshot["workflow"]["nodes"]
        if order_problems:
            # Typed failure instead of waiting forever on inputs that will never arrive.
            detail = "; ".join(order_problems[:3])
            return {node["id"]: {"state": "BLOCKED", "reasons": [PERSISTED_ORDER_INVALID],
                                 "missing_inputs": {}, "detail": detail}
                    for node in nodes}
        kinds = {node["id"]: node["kind"] for node in nodes}
        registered = {row["node_id"]: row for row in approvals}
        latest = {attempt["node_id"]: attempt for attempt in attempts}
        outputs = {}
        for attempt in attempts:
            if attempt["status"] != "SUCCEEDED":
                continue
            node_id = attempt["node_id"]
            if attempt["adapter"] == LOCAL_PLAN_NAMESPACE:
                if not attempt.get("local_plan_artifact"):
                    continue
                if kinds.get(node_id) == "voice":
                    if dialogue_available:
                        outputs[node_id] = snapshot["dialogue_track"]["sha256"]
                    continue
                if kinds.get(node_id) in EPISODE_IMAGE_CAPABILITIES and node_id not in images_available:
                    continue
                if kinds.get(node_id) in EPISODE_BOUND_CAPABILITIES:
                    native = attempt.get("native_composition")
                    if not (native.get("available") if native else composition_available):
                        continue
            elif attempt["adapter"] == COMFY_IMAGE_NAMESPACE and not attempt.get("generated_image"):
                continue
            elif attempt["adapter"] in {COMFY_NAMESPACE, REUSE_NAMESPACE}:
                artifact = attempt.get("artifact") or {}
                if not attempt.get("artifact_available") or (
                    artifact.get("provider_job_id"), artifact.get("sha256"), artifact.get("full_decode")
                ) != (attempt["provider_job_id"], attempt["evidence_sha256"], "PASS"):
                    continue
            outputs[node_id] = attempt["evidence_sha256"]
        dependencies = defaultdict(dict)
        for edge in snapshot["workflow"]["edges"]:
            dependencies[edge["target"]][edge["input"]] = edge["source"]
        in_flight = any(attempt["status"] in DISPATCH_OPEN_STATES for attempt in attempts)
        results = {}
        for node in nodes:
            node_id, kind = node["id"], node["kind"]
            prior = latest.get(node_id)
            inputs = dependencies[node_id]
            missing = {port: source for port, source in inputs.items() if source not in outputs}
            approval = registered.get(node_id)
            reasons = []
            if node_id in outputs:
                state = "OUTPUT_VERIFIED"
            elif prior and prior["status"] == "SUCCEEDED":
                state = "OUTPUT_UNAVAILABLE"
            elif prior and (prior["status"] != "FAILED" or not prior["retry_requested"]):
                state = "ATTEMPT_RECORDED"
            else:
                if record["status"] != "QUEUED":
                    reasons.append("JOB_INACTIVE")
                elif in_flight:
                    reasons.append("JOB_ATTEMPT_IN_FLIGHT")
                if missing:
                    reasons.append("WAITING_FOR_INPUTS")
                binding = snapshot.get("composition_binding", {})
                local_cut = kind in EPISODE_CUT_CAPABILITIES and bool(binding)
                local_music = kind == "music" and snapshot.get("source") == EPISODE_SOURCE
                registered_image = kind in EPISODE_IMAGE_CAPABILITIES and node_id in image_approvals
                if registered_image:
                    if prior and prior["adapter"] != COMFY_IMAGE_NAMESPACE:
                        reasons.append("ORIGINAL_RETRY_ADAPTER_MISMATCH")
                elif local_music and not binding.get("music"):
                    reasons.append("COMPOSITION_MUSIC_BINDING_REQUIRED")
                elif local_cut or local_music:
                    if not composition_available:
                        reasons.append("COMPOSITION_BINDING_UNAVAILABLE")
                    if prior and prior["adapter"] != LOCAL_PLAN_NAMESPACE:
                        reasons.append("ORIGINAL_RETRY_ADAPTER_MISMATCH")
                elif kind == "video":
                    if prior and prior["adapter"] != COMFY_NAMESPACE:
                        reasons.append("ORIGINAL_RETRY_ADAPTER_MISMATCH")
                    if approval is None:
                        if snapshot.get("story_trial", {}).get("video_route") is None:
                            reasons.append("VIDEO_APPROVAL_MISSING")
                    else:
                        try:
                            package = json.loads(approval["approval"])
                            graph = json.loads(approval["graph"])
                            if ((package["operation_id"], package["node_id"], package["plan_sha256"]) != (
                                    record["operation_id"], node_id, snapshot["plan_sha256"])
                                    or digest_json(package) != approval["package_sha256"]
                                    or digest_json(graph) != package["graph_sha256"]):
                                raise ValueError("Approval changed")
                            if not missing and package["input_sha256s"] != {
                                port: outputs[source] for port, source in inputs.items()
                            }:
                                reasons.append("VIDEO_APPROVAL_INPUT_MISMATCH")
                        except (ValueError, TypeError, KeyError, RecursionError):
                            reasons.append("VIDEO_APPROVAL_UNAVAILABLE")
                elif (snapshot.get("source") == EPISODE_SOURCE and kind in EPISODE_PLANNING_CAPABILITIES
                      or snapshot.get("story_trial") and kind in {"script", "board"}):
                    if prior and prior["adapter"] != LOCAL_PLAN_NAMESPACE:
                        reasons.append("ORIGINAL_RETRY_ADAPTER_MISMATCH")
                    if kind == "voice" and not dialogue_available:
                        reasons.append("DIALOGUE_UNAVAILABLE")
                    if kind == "camera" and node.get("prompt", "").strip():
                        reasons.append("CAMERA_LOCKED_SOURCE")
                    if kind in EPISODE_IMAGE_CAPABILITIES and node_id not in images_available:
                        reasons.append("IMAGE_INPUT_UNAVAILABLE")
                else:
                    reasons.append("WORKFLOW_ADAPTER_UNAVAILABLE")
                provider_check = registered_image or (kind == "video" and not local_cut)
                state = "BLOCKED" if reasons else "PREFLIGHT_REQUIRED" if provider_check else "LOCAL_PENDING"
            results[node_id] = {"state": state, "reasons": reasons, "missing_inputs": missing}
        return results

    def list(self) -> dict:
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT operation_id, template_id, status, revision, created_at, queue_rank,
                       json_extract(snapshot, '$.workflow.title') AS title
                FROM production_queue_v1
                LEFT JOIN production_queue_order_v1 USING (operation_id)
                ORDER BY CASE WHEN status IN ('QUEUED', 'PAUSED') THEN 0 WHEN status='CANCELLING' THEN 1 ELSE 2 END,
                         CASE WHEN status IN ('QUEUED', 'PAUSED') THEN queue_rank END NULLS LAST,
                         CASE WHEN status IN ('QUEUED', 'PAUSED') THEN created_at END ASC,
                         CASE WHEN status IN ('QUEUED', 'PAUSED') THEN operation_id END ASC,
                         created_at DESC, operation_id DESC LIMIT 100
            """).fetchall()
        entries = [dict(row) for row in rows]
        return {"capacity": CAPACITY,
                "active_count": sum(row["status"] in {"QUEUED", "PAUSED", "CANCELLING"} for row in entries),
                "entries": entries, "execution_available": False,
                "ordering_available": True, "retry_available": True, "episode_source_available": True,
                "verified_composition_available": True}

    def local_artifact(self, operation_id: str, provider_job_id: str) -> bytes | None:
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT payload, evidence_sha256 FROM local_plan_artifacts_v1
                JOIN node_dispatch_v1 USING (provider_job_id)
                WHERE job_id=? AND provider_job_id=? AND namespace IN (?,?) AND status='SUCCEEDED'
            """, (operation_id, provider_job_id, LOCAL_PLAN_NAMESPACE, COMFY_IMAGE_NAMESPACE)).fetchone()
        if row is not None and isinstance(row["payload"], bytes) and sha256(row["payload"]).hexdigest() == row["evidence_sha256"]:
            return row["payload"]
        return None

    def episode_reference(self, operation_id, slot):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            job = self.find(db, operation_id)
            if job is None:
                return None
            snapshot = json.loads(job["snapshot"])
            binding = snapshot.get("reference_bindings", {}).get(slot)
            if binding is None:
                return None
            source = snapshot["episode"]["source_sha256"]
            row = db.execute("""
                SELECT operation_id, revision, receipt_json, media FROM first_episode_assets
                WHERE operation_id=? AND source_sha256=? AND slot=?
            """, (binding["operation_id"], source, slot)).fetchone()
        if row is None or checked_reference(row, source_sha256=source, slot=slot) != binding:
            return None
        return binding["media_type"], row["media"]

    def episode_dialogue(self, operation_id):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            job = self.find(db, operation_id)
            if job is None:
                return None
            snapshot = json.loads(job["snapshot"])
            pin = snapshot.get("dialogue_track")
            if pin is None:
                return None
            observed, audio = complete_track(db, pin["operation_id"], snapshot["episode"])
        return audio if observed == pin else None

    def admit(self, operation_id: str | None, template_id: str, *, source=None, dialogue_track_id=None,
              verified_composition_id=None, recompose=False, story_operation_id=None, story_trial_shot=None,
              story_video_route=None, story_dialogue_sha256=None) -> dict:
        """Check the same admission rules in a read-only transaction when no operation ID is allocated."""
        if (source not in {None, EPISODE_SOURCE}
                or story_operation_id and (source or dialogue_track_id or verified_composition_id or recompose)
                or story_trial_shot is not None and story_operation_id is None
                or story_video_route is not None and story_trial_shot is None
                or story_dialogue_sha256 is not None and (
                    story_trial_shot is None or not isinstance(story_dialogue_sha256, str)
                    or len(story_dialogue_sha256) != 64
                    or any(char not in "0123456789abcdef" for char in story_dialogue_sha256))):
            raise ValueError("Unsupported local story source")
        route = StoryVideoRoute.model_validate(story_video_route) if story_video_route is not None else None
        if story_dialogue_sha256 is not None and route is not None and route.mode != "ref2va":
            raise ValueError("H3 dialogue requires the Ref2VA route")
        if conflict := self.retirement_conflict(operation_id, operation_id, story_operation_id, verified_composition_id):
            return conflict
        connection = self.connect("ro") if operation_id is None else self.connect()
        with closing(connection) as db, db:
            db.execute("BEGIN" if operation_id is None else "BEGIN IMMEDIATE")
            existing = self.find(db, operation_id) if operation_id is not None else None
            if existing is not None:
                prior = json.loads(existing["snapshot"])
                past_route = prior.get("story_trial", {}).get("video_route")
                past_choice = {key: past_route[key] for key in StoryVideoRoute.model_fields if key in past_route} if past_route else None
                if (existing["template_id"], prior.get("source"), prior.get("dialogue_track", {}).get("operation_id"),
                    prior.get("composition_binding", {}).get("operation_id"), prior.get("recompose", False),
                    prior.get("story_operation_id"), prior.get("story_trial", {}).get("number"), past_choice,
                    prior.get("story_trial", {}).get("dialogue_sha256")) == (
                    template_id, source, dialogue_track_id, verified_composition_id, recompose, story_operation_id,
                    story_trial_shot, route.model_dump(exclude_none=True) if route is not None else None, story_dialogue_sha256,
                ):
                    return self.record(existing)
                return self.outcome(operation_id, "CONFLICT", "原操作 ID 已綁定其他模板、來源或配音。")
            count = db.execute("""
                SELECT count(*) FROM production_queue_v1 WHERE status IN ('QUEUED', 'PAUSED', 'CANCELLING')
            """).fetchone()[0]
            if count >= CAPACITY:
                return self.outcome(operation_id, "CAPACITY", "已有 12 組活動流程。")
            template = db.execute("""
                SELECT payload FROM workflow_templates_v1 WHERE operation_id=?
            """, (template_id,)).fetchone()
            if template is None:
                return self.outcome(operation_id, "NOT_FOUND", "請選擇已保存的模板。")
            workflow = Workflow.model_validate_json(template["payload"])
            if source != EPISODE_SOURCE and any(node.apply_image_style for node in workflow.nodes):
                return self.outcome(operation_id, "INVALID_PLAN", "圖片配方目前需綁定首集定稿與核准參考圖。")
            checks = validate_workflow(workflow, trial=story_trial_shot is not None)
            if checks["errors"] or checks["blockers"]:
                return {**self.outcome(operation_id, "INVALID_PLAN", "請先補齊流程與成品出口。"),
                        "issues": [*checks["errors"], *checks["blockers"]]}
            trial = None
            if story_operation_id is not None:
                preview = self.story_production.preflight(db, story_operation_id)
                if preview["status"] != "STORY_PREFLIGHT":
                    return {**preview, "operation_id": operation_id}
                summary = {key: preview[key] for key in ("story_operation_id", "revision", "story_sha256",
                                                         "shots_ready", "shots_total", "shots")}
                if story_trial_shot is not None:
                    route_slots = reference_slots(route.mode, story_trial_shot, route.reference_assets) if route else ()
                    trial = self.story_production.freeze_trial(db, preview, story_trial_shot, route_slots)
                if trial is None:
                    incomplete = preview["shots_ready"] != preview["shots_total"] or story_trial_shot is not None
                    outcome = "STORY_NOT_READY" if incomplete else "STORY_EXECUTOR_PENDING"
                    message = ("請先補齊所選鏡頭的合規參考圖及首尾幀。" if incomplete
                               else "素材已核對。等候通用整集生成通過驗收。")
                    return {**self.outcome(operation_id, outcome, message), "story_preflight": summary}
            if recompose and not verified_composition_id:
                return self.outcome(operation_id, "INVALID_PLAN", "重新合成需要先指定已驗整片的原 ID。")
            snapshot = {
                "workflow": workflow.model_dump(mode="json"),
                "plan_sha256": checks["plan_sha256"], "order": checks["order"],
            }
            if trial is not None:
                if route is not None:
                    try:
                        trial["video_route"] = freeze_video_route(trial, route)
                        if route.prompt_preview_sha256:
                            from prompt_formats import StoryH3PromptPreview, preview_story_h3

                            selection = StoryH3PromptPreview.model_validate_json(json.dumps({
                                "story_operation_id": story_operation_id, "shot_number": story_trial_shot, "mode": route.mode,
                            }))
                            formatted = preview_story_h3(self.story_production, selection, connection=db)
                            if (formatted["preview_sha256"], formatted["binding"]["format_id"], formatted["prompt"]) != (
                                route.prompt_preview_sha256, route.prompt_format_id, route.prompt
                            ):
                                return self.outcome(operation_id, "INVALID_PLAN", "提示詞或素材已改版，請重新預覽後選用。")
                    except ValueError as error:
                        return self.outcome(operation_id, "INVALID_PLAN", str(error))
                if story_dialogue_sha256 is not None:
                    trial["dialogue_sha256"] = story_dialogue_sha256
                snapshot.update(story_operation_id=story_operation_id, story_trial=trial)
            if source == EPISODE_SOURCE:
                nodes = [node for node in workflow.nodes if node.kind in {"script", "board"}]
                if {node.kind for node in nodes} != {"script", "board"} or any(node.prompt.strip() for node in nodes):
                    return self.outcome(operation_id, "INVALID_PLAN", "套用首集定稿需要劇本和分鏡拼圖，兩者的自訂提示詞須留空。")
                if any(node.kind == "camera" and node.prompt.strip() for node in workflow.nodes):
                    return self.outcome(operation_id, "INVALID_PLAN", "套用首集定稿時，鏡頭拼圖的自訂提示詞須留空。")
                try:
                    snapshot.update(source=source, episode=read_first_episode())
                except (OSError, ValueError):
                    return self.outcome(operation_id, "SOURCE_UNAVAILABLE", "目前無法讀取首集定稿。")
                try:
                    snapshot["reference_bindings"] = freeze_references(db, snapshot["episode"])
                except (ValueError, KeyError, TypeError):
                    return self.outcome(operation_id, "REFERENCE_UNAVAILABLE", "目前無法核對素材欄位。請先查詢原素材收據。")
            selections = {node.id: node for node in workflow.nodes if node.comfy_image_operation_id is not None}
            if selections:
                unavailable = self.outcome(operation_id, "IMAGE_INPUT_UNAVAILABLE",
                    "指定的 Comfy 圖片未核對，或與首集凍結素材及圖片接線不符。")
                if source != EPISODE_SOURCE or any(node.prompt.strip() for node in selections.values()):
                    return unavailable
                pinned = {str(node_id): pin_comfy_image(db, str(node.comfy_image_operation_id), snapshot["episode"],
                                                       snapshot["reference_bindings"])
                          for node_id, node in selections.items()}
                if any(value is None for value in pinned.values()):
                    return unavailable
                kinds = {node.id: node.kind for node in workflow.nodes}
                for edge in workflow.edges:
                    if kinds[edge.target] == "video" and edge.input == "image":
                        image = pinned.get(str(edge.source))
                        if image is not None and "shot_number" not in image:
                            return self.outcome(operation_id, "IMAGE_INPUT_UNAVAILABLE",
                                "影片的圖片輸入須使用同鏡 Comfy 首圖。定裝或場景圖可接到圖片編輯作為參考。")
                    selected = selections.get(edge.target)
                    if selected is None or selected.kind != "edit":
                        continue
                    parent = pinned.get(str(edge.source), {})
                    child = pinned[str(edge.target)]
                    if not edit_source_matches(parent, child):
                        return unavailable
                snapshot["image_bindings"] = pinned
            if dialogue_track_id is not None:
                if source != EPISODE_SOURCE or not (verified_composition_id or any(node.kind == "voice" for node in workflow.nodes)):
                    return self.outcome(operation_id, "INVALID_PLAN", "指定保存音軌需選用首集定稿及語音拼圖。")
                pin = self.pin_dialogue(db, dialogue_track_id, snapshot["episode"])
                if pin is None:
                    return self.outcome(operation_id, "DIALOGUE_UNAVAILABLE", "找不到完整且符合首集定稿的指定音軌。")
                snapshot["dialogue_track"] = pin
            if verified_composition_id:
                cut_nodes = [node for node in workflow.nodes if node.kind in EPISODE_CUT_CAPABILITIES]
                if (source != EPISODE_SOURCE or not dialogue_track_id
                        or len(cut_nodes) != 2 or {node.kind for node in cut_nodes} != EPISODE_CUT_CAPABILITIES
                        or any(node.prompt.strip() for node in workflow.nodes if node.kind in EPISODE_BOUND_CAPABILITIES)
                        or any(edge.input in {"image", "camera"} for edge in workflow.edges)):
                    return self.outcome(operation_id, "INVALID_PLAN",
                        "沿用已驗整片需要首集定稿與原音軌，以及單一影片和後製拼圖。影片、後製與選配音樂提示欄須留空。")
                binding = pin_existing_composition(db, Path.from_uri(self.db_uri).parent, verified_composition_id, snapshot)
                if binding is None:
                    return self.outcome(operation_id, "COMPOSITION_BINDING_UNAVAILABLE",
                        "找不到符合這份首集素材、音軌及可下載成品的已驗合成。")
                snapshot["composition_binding"] = binding
                if recompose:
                    snapshot["recompose"] = True
            if workflow.style is not None:
                snapshot["style_plan"] = freeze_workflow_style(workflow.style, workflow.nodes, locked_source=source == EPISODE_SOURCE)
            if operation_id is None:
                readiness = self.execution_nodes(
                    {"status": "QUEUED", "snapshot": snapshot}, [], [], bool(snapshot.get("dialogue_track")),
                    set(snapshot.get("image_bindings", {})), bool(snapshot.get("composition_binding")), set(),
                )
                result = {"status": "ADMISSION_READY", "plan_sha256": snapshot["plan_sha256"],
                          "nodes": [{"id": str(node.id), "title": node.title, "kind": node.kind, **readiness[str(node.id)]}
                                    for node in workflow.nodes]}
                if route is not None:
                    result["story_video_route"] = trial["video_route"]
                if source == EPISODE_SOURCE:
                    references = snapshot["reference_bindings"]
                    result["episode_inputs"] = {
                        "verified_references": sum(binding is not None for binding in references.values()),
                        "reference_slots": len(references), "verified_images": len(snapshot.get("image_bindings", {})),
                        "dialogue": bool(snapshot.get("dialogue_track")),
                        "composition": bool(snapshot.get("composition_binding")),
                    }
                return result
            db.execute("""
                INSERT INTO production_queue_v1
                    (operation_id, template_id, snapshot, status, revision, created_at)
                VALUES (?, ?, ?, 'QUEUED', 0, ?)
            """, (operation_id, template_id, json.dumps(snapshot, ensure_ascii=False), datetime.now(UTC).isoformat()))
            self.sync_ranks(db)
            return self.record(self.find(db, operation_id))

    @staticmethod
    def pin_dialogue(db, operation, episode):
        try:
            return complete_track(db, operation, episode)[0]
        except (ValueError, KeyError, TypeError, EOFError):
            return None

    def request_retry(self, operation_id: str, change: JobRetry) -> dict:
        if conflict := self.retirement_conflict(operation_id, operation_id, str(change.provider_job_id)):
            return conflict
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self.find(db, operation_id)
            if job is None:
                return self.outcome(operation_id, "UNKNOWN", "查無此佇列操作。")
            if job["revision"] != change.revision or job["status"] != "QUEUED":
                return self.outcome(operation_id, "CONFLICT", "請重新讀取流程，並確認流程正在等待執行。")
            snapshot = json.loads(job["snapshot"])
            if conflict := self.retirement_conflict(operation_id, snapshot.get("story_operation_id"),
                                                   snapshot.get("composition_binding", {}).get("operation_id")):
                return conflict
            attempt = db.execute("""
                SELECT sequence, provider_job_id, status, evidence_sha256, retry_requested
                FROM node_dispatch_v1 WHERE job_id=? AND node_id=?
                ORDER BY sequence DESC LIMIT 1
            """, (operation_id, str(change.node_id))).fetchone()
            if (attempt is None or attempt["provider_job_id"] != str(change.provider_job_id)
                    or attempt["status"] != "FAILED" or attempt["retry_requested"]
                    or not re.fullmatch(r"[a-f0-9]{64}", attempt["evidence_sha256"] or "")):
                return self.outcome(operation_id, "CONFLICT", "只能重試最新且已確認失敗的節點。請先查詢原任務。")
            db.execute("UPDATE node_dispatch_v1 SET retry_requested=1 WHERE sequence=?", (attempt["sequence"],))
            db.execute("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", (operation_id,))
            return {
                **self.record(self.find(db, operation_id)),
                "retry": {"node_id": str(change.node_id), "provider_job_id": str(change.provider_job_id)},
            }

    def move(self, operation_id: str, change: JobMove) -> dict:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.sync_ranks(db)
            active = db.execute("""
                SELECT job.*, ordering.queue_rank
                FROM production_queue_v1 AS job
                JOIN production_queue_order_v1 AS ordering USING (operation_id)
                WHERE status IN ('QUEUED', 'PAUSED') ORDER BY queue_rank, operation_id
            """).fetchall()
            index = next((i for i, row in enumerate(active) if row["operation_id"] == operation_id), None)
            if index is None:
                if self.find(db, operation_id) is None:
                    return self.outcome(operation_id, "UNKNOWN", "查無此佇列操作。")
                return self.outcome(operation_id, "CONFLICT", "此流程已離開活動佇列。")
            current = active[index]
            next_index = index + (-1 if change.direction == "up" else 1)
            neighbor = active[next_index] if 0 <= next_index < len(active) else None
            if (current["revision"] != change.revision or neighbor is None
                    or neighbor["operation_id"] != str(change.neighbor_id)
                    or neighbor["revision"] != change.neighbor_revision):
                return self.outcome(operation_id, "CONFLICT", "佇列順序已變更，請重新讀取後再移動。")
            db.executemany("""
                UPDATE production_queue_order_v1 SET queue_rank=? WHERE operation_id=?
            """, ((neighbor["queue_rank"], operation_id), (current["queue_rank"], neighbor["operation_id"])))
            db.execute("""
                UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id IN (?, ?)
            """, (operation_id, neighbor["operation_id"]))
            return self.record(self.find(db, operation_id))

    def act(self, operation_id: str, change: JobAction) -> dict:
        if change.action == "resume":
            if conflict := self.retirement_conflict(operation_id, operation_id):
                return conflict
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.find(db, operation_id)
            if row is None:
                return self.outcome(operation_id, "UNKNOWN", "查無此佇列操作。")
            next_status = TRANSITIONS[change.action].get(row["status"])
            if row["revision"] != change.revision or next_status is None:
                return self.outcome(operation_id, "CONFLICT", "此流程已更新，請重新讀取狀態。")
            if change.action == "resume":
                snapshot = json.loads(row["snapshot"])
                if conflict := self.retirement_conflict(operation_id, snapshot.get("story_operation_id"),
                                                       snapshot.get("composition_binding", {}).get("operation_id")):
                    return conflict
            if change.action == "cancel" and json.loads(row["snapshot"]).get("recompose"):
                cancelled = db.execute("""
                    UPDATE episode_compositions_v1 SET status='CANCELLED', reason='PARENT_CANCELLED'
                    WHERE status='QUEUED' AND operation_id IN (
                        SELECT provider_job_id FROM node_dispatch_v1
                        WHERE job_id=? AND namespace=? AND json_extract(intent,'$.native_composition')=1
                    ) RETURNING operation_id
                """, (operation_id, LOCAL_PLAN_NAMESPACE)).fetchall()
                db.executemany("""
                    UPDATE node_dispatch_v1 SET status='CANCELLED', observed_at=?, issue_code='PARENT_CANCELLED'
                    WHERE provider_job_id=? AND status='DISPATCHING'
                """, ((datetime.now(UTC).isoformat(), item[0]) for item in cancelled))
            if change.action == "cancel" and db.execute(f"""
                SELECT 1 FROM node_dispatch_v1 WHERE job_id=? AND status IN ({UNRESOLVED_PLACEHOLDERS})
            """, (operation_id, *PROVIDER_UNRESOLVED)).fetchone():
                next_status = "CANCELLING"
            if change.action == "cancel":
                db.execute("""
                    UPDATE node_dispatch_v1 SET status='CANCELLED', observed_at=?
                    WHERE job_id=? AND status=?
                """, (datetime.now(UTC).isoformat(), operation_id, SHARED_WAITING))
            db.execute("""
                UPDATE production_queue_v1 SET status=?, revision=revision+1
                WHERE operation_id=? AND revision=?
            """, (next_status, operation_id, change.revision))
            return self.record(self.find(db, operation_id))

    def expire_shared(self, now):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.expire_shared_rows(db, now)

    @staticmethod
    def expire_shared_rows(db, now):
        stamp = now.isoformat()
        pending = db.execute("""
            SELECT sequence, job_id, provider_job_id,
                   json_extract(intent, '$.shared_request') AS request
            FROM node_dispatch_v1
            WHERE status=? AND json_valid(intent) AND json_type(intent, '$.shared_request')='object'
        """, (SHARED_WAITING,)).fetchall()
        for row in pending:
            request = json.loads(row["request"])
            try:
                if datetime.fromisoformat(request["expires_at"]) > now:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            evidence = digest_json({"receipt_id": row["provider_job_id"], "request": request,
                                    "outcome": "SHARED_REQUEST_EXPIRED"})
            db.execute("""
                UPDATE node_dispatch_v1 SET status='FAILED', evidence_sha256=?, observed_at=?, issue_code='SHARED_REQUEST_EXPIRED'
                WHERE sequence=? AND status=?
            """, (evidence, stamp, row["sequence"], SHARED_WAITING))
            db.execute("UPDATE production_queue_v1 SET revision=revision+1 WHERE operation_id=?", (row["job_id"],))

    @staticmethod
    def finish_cancel_after_settlement(db, provider_job_id):
        db.execute(f"""
            UPDATE production_queue_v1 AS job SET status='CANCELLED', revision=revision+1
            WHERE job.status='CANCELLING'
              AND job.operation_id=(SELECT job_id FROM node_dispatch_v1 WHERE provider_job_id=?)
              AND NOT EXISTS (
                  SELECT 1 FROM node_dispatch_v1
                  WHERE job_id=job.operation_id AND status IN ({UNRESOLVED_PLACEHOLDERS})
              )
        """, (provider_job_id, *PROVIDER_UNRESOLVED))
