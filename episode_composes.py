"""Persist and reconcile native first-episode composition requests."""
import argparse
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from stat import S_ISDIR
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import time

from pydantic import Field, UUID4

from composition_binding import COMPOSE_PATH as COMPOSE_PATH
from composition_binding import FONT, PACKAGES, SUBTITLE, checked_bundle, read_score_binding
from content_index import digest_json
from dispatch import DispatchWorker
from episode_animatic import bounded_read
from episode_assembly import CutSegment, preflight
from episode_exports import export_lock
from episode_library import plain_entry
from episode_review import ComfyEpisodeReview, FILES, SRT_NAME, VTT_NAME, webvtt
from gpu_guard import cpu_worker, quiet_hours
from job_queue import LOCAL_PLAN_NAMESPACE, JobQueue
from production.assemble_comfy import ASSEMBLY_SECONDS, MIN_FREE_BYTES, assemble
from production.review_subtitles import retime_subtitles
from production_plan import read_first_episode
from receipts import Receipts
from production.execution_phase import production_hold
from shot import OperationArgs


INPUTS = "EP01-composition-inputs"


class ComposeRequest(OperationArgs):
    source_operation_id: UUID4
    segments: list[CutSegment] = Field(min_length=1, max_length=15)


class EpisodeComposes:
    def __init__(self, receipts):
        self.root = receipts.data_dir
        self.uri = receipts.db_uri
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS episode_compositions_v1 (
                        operation_id TEXT PRIMARY KEY, request_json TEXT NOT NULL, snapshot_json TEXT NOT NULL,
                        status TEXT NOT NULL, reason TEXT, bundle_sha256 TEXT)""")

    def connect(self):
        db = sqlite3.connect(self.uri + "?mode=rw", uri=True)
        db.row_factory = sqlite3.Row
        return db

    def inputs(self):
        folder = self.root / INPUTS
        if plain_entry(folder, S_ISDIR) is None:
            raise FileNotFoundError("Composition inputs are unavailable")
        return {name: bounded_read(folder / name, limit) for name, limit in (
            (SUBTITLE, FILES[SRT_NAME][1]), (FONT, 32 * 1024 * 1024),
        )}

    def check(self, request):
        report = preflight(self.root, str(request.source_operation_id), request.segments)
        if report["status"] != "READY_FOR_ASSEMBLY":
            return report
        if len(report["segments"]) != 15:
            raise ValueError("Select one verified full-length segment for every shot")
        try:
            inputs = self.inputs()
        except FileNotFoundError:
            return {**report, "status": "BLOCKED", "blockers": ["COMPOSITION_INPUTS_UNAVAILABLE"]}
        retime_subtitles(inputs[SUBTITLE], read_first_episode()["plan"], report["dialogue_track"]["sha256"],
                         animation_beats=True)
        return {**report, "composition_inputs": {key: sha256(value).hexdigest() for key, value in inputs.items()}}

    @staticmethod
    def result(row):
        return {key: row[key] for key in ("operation_id", "status", "reason", "bundle_sha256")}

    def submit(self, request):
        operation = str(request.operation_id)
        data = request.model_dump(mode="json")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            same = db.execute("SELECT * FROM episode_compositions_v1 WHERE operation_id=?", (operation,)).fetchone()
            if same is not None:
                return (self.result(same) if json.loads(same["request_json"]) == data else
                        {"operation_id": operation, "status": "CONFLICT", "reason": "OPERATION_CHANGED"})
            if hold := production_hold(self.root, work_id=operation):
                return {**hold, "operation_id": operation}
            report = self.check(request)
            if report["status"] != "READY_FOR_ASSEMBLY":
                return {**report, "operation_id": operation}
            db.execute("INSERT INTO episode_compositions_v1 VALUES (?,?,?,'QUEUED',NULL,NULL)",
                       (operation, json.dumps(data), json.dumps(report)))
        return {"operation_id": operation, "status": "QUEUED", "reason": None, "bundle_sha256": None}

    def finish(self, operation, status, *, reason=None, version=None, manifest=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            linked = self.linked_attempt(db, operation)
            if (linked is not None and status == "SUCCEEDED"
                    and manifest["assembly_request"]["snapshot_sha256"] != linked["cut_sha256"]):
                status, reason, version = "UNKNOWN", "COMPOSITION_UNVERIFIED", None
            if linked is not None and status == "SUCCEEDED" and linked["score_binding"] is not None:
                try:
                    matches = read_score_binding(self.package(operation), manifest, read_first_episode()) == json.loads(linked["score_binding"])
                except (OSError, ValueError, KeyError, TypeError):
                    matches = False
                if not matches:
                    status, reason, version = "UNKNOWN", "COMPOSITION_UNVERIFIED", None
            if status == "QUEUED" and linked is not None and linked["job_status"] in {"CANCELLING", "CANCELLED"}:
                status, reason = "CANCELLED", "PARENT_CANCELLED"
            result = db.execute("""UPDATE episode_compositions_v1 SET status=?, reason=?, bundle_sha256=?
                        WHERE operation_id=? AND status IN ('RUNNING', 'UNKNOWN')""",
                       (status, reason, version, operation))
            if not result.rowcount:
                return
            if linked is None:
                return
            evidence = None
            if status == "SUCCEEDED":
                intent = json.loads(linked["intent"])
                payload = json.dumps({
                    "schema_version": 1, "role": "NATIVE_WORKFLOW_COMPOSITION",
                    "composition_operation_id": operation, "bundle_sha256": version,
                    "source_composition_operation_id": intent["approval"]["composition_operation_id"],
                    "plan_sha256": intent["plan_sha256"], "files": manifest["files"], "inputs": intent["inputs"],
                }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                evidence = sha256(payload).hexdigest()
                db.execute("INSERT INTO local_plan_artifacts_v1 VALUES (?,?)", (operation, payload))
            elif status == "FAILED":
                evidence = digest_json({"operation_id": operation, "status": status, "reason": reason})
            db.execute("""
                UPDATE node_dispatch_v1 SET status=?, observed_at=?, evidence_sha256=?, issue_code=?
                WHERE provider_job_id=? AND status IN ('DISPATCHING','RUNNING','UNKNOWN')
            """, ("DISPATCHING" if status == "QUEUED" else status,
                  datetime.now(UTC).isoformat(), evidence, reason, operation))
            if status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                JobQueue.finish_cancel_after_settlement(db, operation)
            if status == "SUCCEEDED":
                DispatchWorker.finish_complete(db, operation)

    @staticmethod
    def linked_attempt(db, operation):
        return db.execute("""
            SELECT intent, job.status AS job_status,
                   json_extract(job.snapshot,'$.composition_binding.cut_sha256') AS cut_sha256,
                   json_extract(job.snapshot,'$.composition_binding.music') AS score_binding
            FROM node_dispatch_v1 JOIN production_queue_v1 AS job
            ON job.operation_id=node_dispatch_v1.job_id
            WHERE provider_job_id=? AND namespace=? AND json_extract(intent,'$.native_composition')=1
        """, (operation, LOCAL_PLAN_NAMESPACE)).fetchone()

    def package(self, operation):
        return ComfyEpisodeReview(self.root, directory=self.root / PACKAGES / operation)

    def checked_bundle(self, row):
        return checked_bundle(self.root, row)

    def get(self, operation):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM episode_compositions_v1 WHERE operation_id=?", (operation,)).fetchone()
        if row is None:
            return {"operation_id": operation, "status": "NOT_FOUND"}
        if row["status"] in ("RUNNING", "UNKNOWN"):
            with export_lock(self.root) as idle:
                if idle:
                    try:
                        _, record = self.checked_bundle(row)
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        self.finish(operation, "UNKNOWN", reason="COMPOSITION_UNVERIFIED")
                    else:
                        self.finish(operation, "SUCCEEDED", version=digest_json(record), manifest=record)
                    with closing(self.connect()) as db:
                        row = db.execute("SELECT * FROM episode_compositions_v1 WHERE operation_id=?", (operation,)).fetchone()
        return self.result(row)

    def download(self, operation, name):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM episode_compositions_v1 WHERE operation_id=?", (operation,)).fetchone()
        if row is None or row["status"] != "SUCCEEDED" or (name not in FILES and name != VTT_NAME):
            raise FileNotFoundError
        package = self.package(operation)
        record = package.package_manifest()
        if digest_json(record) != row["bundle_sha256"]:
            raise ValueError("Composition output version changed")
        if name == VTT_NAME:
            _, subtitles = package.read(SRT_NAME, record)
            return "text/vtt; charset=utf-8", webvtt(subtitles)
        return package.read(name, record)

    def queued(self):
        if production_hold(self.root):
            return None
        if quiet_hours(time(), ASSEMBLY_SECONDS) or shutil.disk_usage(self.root).free < MIN_FREE_BYTES:
            return None
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT comp.operation_id FROM episode_compositions_v1 AS comp
                LEFT JOIN node_dispatch_v1 AS attempt ON attempt.provider_job_id=comp.operation_id
                    AND attempt.namespace=? AND json_extract(attempt.intent,'$.native_composition')=1
                LEFT JOIN production_queue_v1 AS job ON job.operation_id=attempt.job_id
                LEFT JOIN production_queue_order_v1 AS ordering ON ordering.operation_id=job.operation_id
                WHERE comp.status='QUEUED' AND (attempt.job_id IS NULL OR job.status='QUEUED')
                ORDER BY COALESCE(ordering.queue_rank, comp.rowid), comp.rowid LIMIT 1
            """, (LOCAL_PLAN_NAMESPACE,)).fetchone()
        return row[0] if row is not None else None

    def run(self, operation):
        if production_hold(self.root, work_id=operation):
            return
        with export_lock(self.root) as acquired:
            if not acquired or quiet_hours(time(), ASSEMBLY_SECONDS) or shutil.disk_usage(self.root).free < MIN_FREE_BYTES:
                return
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM episode_compositions_v1 WHERE operation_id=? AND status='QUEUED'",
                                 (operation,)).fetchone()
                if row is None:
                    return
                linked = self.linked_attempt(db, operation)
                if linked is not None and linked["job_status"] != "QUEUED":
                    return
                db.execute("UPDATE episode_compositions_v1 SET status='RUNNING', reason=NULL WHERE operation_id=?", (operation,))
                if linked is not None:
                    db.execute("""
                        UPDATE node_dispatch_v1 SET status='RUNNING'
                        WHERE provider_job_id=? AND status='DISPATCHING'
                    """, (operation,))
            snapshot = json.loads(row["snapshot_json"])
            request = ComposeRequest.model_validate_json(row["request_json"])
            try:
                if linked is not None and digest_json(snapshot) != linked["cut_sha256"]:
                    raise ValueError("Composition cut differs from the frozen workflow")
                if digest_json(self.check(request)) != digest_json(snapshot):
                    raise ValueError("Composition inputs changed")
                pool = self.root / PACKAGES
                pool.mkdir(exist_ok=True)
                if plain_entry(pool, S_ISDIR) is None:
                    raise ValueError("Composition outputs must stay in the workbench")
                with TemporaryDirectory(prefix="compose-inputs-", dir=pool) as folder:
                    local = Path(folder)
                    for name, data in self.inputs().items():
                        if sha256(data).hexdigest() != snapshot["composition_inputs"][name]:
                            raise ValueError("Composition inputs changed")
                        (local / name).write_bytes(data)
                    result = assemble(self.root, str(request.source_operation_id), request.segments, local / SUBTITLE,
                                      pool / operation, end_card_font=local / FONT, animation_subtitles=True,
                                      assembly_request={"operation_id": operation, "snapshot_sha256": digest_json(snapshot)})
                if result["status"] == "BLOCKED":
                    reason = result["blockers"][0]
                    self.finish(operation, "QUEUED" if reason in {"DISK_SPACE_LIMIT", "QUIET_HOURS"} else "FAILED",
                                reason=reason)
                    return
                _, record = self.checked_bundle(row)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, sqlite3.Error):
                if not (self.root / PACKAGES / operation).exists():
                    self.finish(operation, "FAILED", reason="COMPOSITION_FAILED")
                else:
                    self.finish(operation, "UNKNOWN", reason="COMPOSITION_UNVERIFIED")
            else:
                self.finish(operation, "SUCCEEDED", version=digest_json(record), manifest=record)

    def reconcile_interrupted_workflows(self):
        with closing(self.connect()) as db:
            operations = db.execute("""
                SELECT comp.operation_id FROM episode_compositions_v1 AS comp
                JOIN node_dispatch_v1 AS attempt ON attempt.provider_job_id=comp.operation_id
                WHERE comp.status='RUNNING' AND attempt.namespace=? AND json_extract(attempt.intent,'$.native_composition')=1
            """, (LOCAL_PLAN_NAMESPACE,)).fetchall()
        for row in operations:
            self.get(row[0])


def run_composition_worker(service, stop):
    while not stop.is_set():
        try:
            service.reconcile_interrupted_workflows()
            if service.queued() is not None:
                subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "episode_composes",
                                "--data-dir", str(service.root)], cwd=Path(__file__).resolve().parent,
                               timeout=ASSEMBLY_SECONDS + 30, check=True, capture_output=True)
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            # Persisted RUNNING requests are reconciled by original ID and never auto-resubmitted.
            pass
        stop.wait(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    service = EpisodeComposes(Receipts.open(args.data_dir.resolve(strict=True)))
    operation = service.queued()
    if operation:
        with cpu_worker(service.root, operation) as blocker:
            if not blocker:
                service.run(operation)


if __name__ == "__main__":
    main()
