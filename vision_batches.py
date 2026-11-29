"""Persistent local image review receipts shared by Studio and Codex."""

from contextlib import closing, contextmanager
from errno import EACCES, EAGAIN
import json
import msvcrt
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
from time import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator, model_validator

from gpu_guard import GPUResourceGuard, quiet_hours
from ls5_paths import VISION_ROOT
from local_vision_review import ModelAdmissionDeferred, ModelExitUnknown, ReviewItem, review
import vision_two_stage as two_stage
from windows_process_job import attach_decoder_job


VISION_PATH = "/api/vision-batches"
ROOT = Path(__file__).resolve().parent
TIMEOUT = 1200


@contextmanager
def vision_worker_lock(data_dir, *, wait=False):
    # Windows releases this byte lock when the owning process exits.
    with (data_dir / "vision-worker.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            mode = msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK
            msvcrt.locking(lock.fileno(), mode, 1)
        except OSError as error:
            if wait or error.errno not in {EACCES, EAGAIN}:
                raise
            yield False
        else:
            try:
                yield True
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def vision_batch_active(db):
    return bool(db.execute("SELECT 1 FROM vision_batches_v1 WHERE status IN ('QUEUED','RUNNING','REFINING')").fetchone())


def studio_vision_pending(data_dir):
    with closing(sqlite3.connect((data_dir / "receipts.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        has_batches = db.execute("SELECT 1 FROM sqlite_schema WHERE name='vision_batches_v1'").fetchone()
        return bool(has_batches) and vision_batch_active(db)


class VisionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID4
    items: list[ReviewItem] | None = Field(default=None, min_length=1, max_length=12,
                                          exclude_if=lambda value: value is None)
    policy: Literal["two_stage"] | None = Field(default=None, exclude_if=lambda value: value is None)
    manual: bool = Field(default=False, exclude_if=lambda value: not value)
    cpu: bool = Field(default=False, exclude_if=lambda value: not value)
    media: dict | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("media")
    @classmethod
    def validate_media(cls, value):
        if value is None:
            return None
        from local_media_review import ReviewPlan

        return ReviewPlan.model_validate_json(json.dumps(value)).model_dump(mode="json")

    def media_plan(self):
        from local_media_review import ReviewPlan

        return ReviewPlan.model_validate_json(json.dumps(self.media))

    @model_validator(mode="after")
    def unique_images(self):
        if (self.items is None) == (self.media is None):
            raise ValueError("Supply either an image batch or a media review plan")
        if (self.media is not None or self.manual or self.cpu) and self.policy != "two_stage":
            raise ValueError("Two-stage policy is required for media and refinement options")
        if self.cpu and not self.manual and self.media is None:
            raise ValueError("Automatic CPU refinement requires a media review plan")
        if self.items and len({item.image_operation_id for item in self.items}) != len(self.items):
            raise ValueError("Each image may appear once in a Studio batch")
        return self


class VisionBatches:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.db_uri = (self.data_dir / "receipts.sqlite3").as_uri()
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS vision_batches_v1 (
                    operation_id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL,
                    expires_at REAL NOT NULL, result TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS vision_worker_fences_v1 (
                    operation_id TEXT PRIMARY KEY
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS vision_refinement_leases_v1 (
                    operation_id TEXT PRIMARY KEY, lease_id TEXT NOT NULL UNIQUE
                )
            """)
        self.reconcile_abandoned()

    def connect(self):
        return sqlite3.connect(self.db_uri + "?mode=rw", uri=True)

    def worker_lock(self, *, wait=False):
        return vision_worker_lock(self.data_dir, wait=wait)

    def reconcile_abandoned(self):
        abandoned = """operation_id IN (SELECT operation_id FROM vision_worker_fences_v1)
                       AND (status IN ('RUNNING','REFINING') OR (status='QUEUED' AND expires_at<=?))"""
        with closing(self.connect()) as db:
            unfinished = db.execute(f"SELECT 1 FROM vision_batches_v1 WHERE {abandoned}", (time(),)).fetchone()
            fenced = db.execute("SELECT 1 FROM vision_refinement_leases_v1").fetchone()
            if not unfinished and not fenced:
                return
            with self.worker_lock() as acquired:
                if acquired:
                    with db:
                        db.execute(f"UPDATE vision_batches_v1 SET status='INTERRUPTED' WHERE {abandoned}", (time(),))
                    if fenced:
                        self.reconcile_refinement_leases(db)

    @staticmethod
    def reconcile_refinement_leases(db):
        rows = db.execute("""SELECT fence.operation_id, fence.lease_id
                              FROM vision_refinement_leases_v1 AS fence
                              JOIN vision_batches_v1 AS batch USING(operation_id)
                              JOIN gpu_operations_v1 AS gpu ON gpu.operation_id=fence.lease_id
                              JOIN gpu_reservation_parents_v1 AS parent ON parent.operation_id=fence.lease_id
                              WHERE batch.status='INTERRUPTED' AND gpu.is_active=1
                              AND gpu.provider_job_id=fence.lease_id AND parent.parent_operation_id=fence.operation_id
                              """).fetchall()
        for operation, lease in rows:
            if two_stage.gpu_model_has_exited(operation):
                with db:
                    if GPUResourceGuard.release(db, lease, lease, "FAILED"):
                        db.execute("DELETE FROM vision_refinement_leases_v1 WHERE operation_id=? AND lease_id=?",
                                   (operation, lease))

    def run_reconciliation(self, stop, interval=2):
        while not stop.is_set():
            try:
                self.reconcile_abandoned()
                operation = self.pending_initial()
                if operation:
                    self.run_worker(operation)
                else:
                    operation = self.pending_refinement()
                    if operation:
                        self.run_worker(operation, refine=True)
            except (OSError, sqlite3.Error):
                # A transient storage fault leaves the existing receipt intact.
                pass
            stop.wait(interval)

    def pending_initial(self):
        if quiet_hours(time(), 3600):
            return None
        with closing(self.connect()) as db:
            if vision_batch_active(db):
                return None
            row = db.execute("""SELECT operation_id FROM vision_batches_v1
                                WHERE status='WAITING_INITIAL' AND expires_at<=? ORDER BY rowid LIMIT 1""",
                             (time(),)).fetchone()
        return row[0] if row else None

    def pending_refinement(self):
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT operation_id, request FROM vision_batches_v1
                                 WHERE status='WAITING_REFINEMENT' AND expires_at<=? ORDER BY rowid""",
                              (time(),)).fetchall()
        for operation, request in rows:
            spec = VisionBatch.model_validate_json(request)
            if spec.cpu:
                if not quiet_hours(time(), 3600):
                    return operation
                continue
            guard = GPUResourceGuard(self.db_uri)
            status = guard.status()
            gpu = status["gpu"]
            if (not status["active"] and not status["quiet_hours"] and gpu
                    and gpu["free_mib"] >= two_stage.GPU_BUDGET_MIB + status["reserve_mib"]):
                return operation
        return None

    def submit(self, spec, *, foreground=False):
        self.reconcile_abandoned()
        operation = str(spec.operation_id)
        request = spec.model_dump_json()
        with self.worker_lock() as acquired, closing(self.connect()) as db, db:
            if acquired:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT request FROM vision_batches_v1 WHERE operation_id=?", (operation,)).fetchone()
            if row:
                if row[0] == request:
                    return read_batch(self.data_dir, operation)
                return {"operation_id": operation, "status": "CONFLICT"}
            if not acquired or vision_batch_active(db):
                return {"operation_id": operation, "status": "BUSY"}
            db.execute("INSERT INTO vision_batches_v1 VALUES (?, ?, 'QUEUED', ?, NULL)",
                       (operation, request, time() + TIMEOUT))
            db.execute("INSERT INTO vision_worker_fences_v1 VALUES (?)", (operation,))
        if foreground:
            self.run_worker(operation)
        else:
            Thread(target=self.run_worker, args=(operation,), daemon=True).start()
        return read_batch(self.data_dir, operation)

    def run_worker(self, operation, *, refine=False):
        try:
            command = [sys.executable, "-X", "utf8", "-B", "-m", "vision_batches", str(self.data_dir), operation]
            if refine:
                command.append("refine")
            subprocess.run(command,
                           cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=TIMEOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
        with self.worker_lock() as acquired:
            if acquired:
                with closing(self.connect()) as db, db:
                    db.execute("""UPDATE vision_batches_v1 SET status='INTERRUPTED'
                                  WHERE operation_id=? AND status IN ('QUEUED','RUNNING','REFINING')
                                  AND operation_id IN (SELECT operation_id FROM vision_worker_fences_v1)""",
                               (operation,))

    def execute(self, operation, *, refine=False):
        attach_decoder_job()
        with self.worker_lock(wait=not refine) as acquired:
            if acquired:
                if refine:
                    self.refine_claimed_batch(operation)
                else:
                    self.review_claimed_batch(operation)

    def review_claimed_batch(self, operation):
        with closing(self.connect()) as db, db:
            now = time()
            row = db.execute("""UPDATE vision_batches_v1 SET status='RUNNING',expires_at=?
                                WHERE operation_id=? AND ((status='QUEUED' AND expires_at>?)
                                      OR (status='WAITING_INITIAL' AND expires_at<=?))
                                AND operation_id IN (SELECT operation_id FROM vision_worker_fences_v1)
                                RETURNING request""", (now + TIMEOUT, operation, now, now)).fetchone()
        if row is None:
            return
        spec = VisionBatch.model_validate_json(row[0])
        logs = self.data_dir / "vision-review-logs"
        logs.mkdir(exist_ok=True)
        runtime = VISION_ROOT
        if spec.policy == "two_stage":
            try:
                summary = two_stage.initial(runtime, logs / (operation + ".log"),
                                            two_stage.prepare(self.data_dir, spec), manual=spec.manual, cpu=spec.cpu)
            except ModelAdmissionDeferred:
                with closing(self.connect()) as db, db:
                    db.execute("""UPDATE vision_batches_v1 SET status='WAITING_INITIAL',expires_at=?
                                  WHERE operation_id=? AND status='RUNNING'""", (time() + 30, operation))
                return
            except ModelExitUnknown:
                raise
            except two_stage.INFERENCE_ERRORS:
                summary = {"model": two_stage.GEMMA, "items": [], "disposition": "REVIEW_REQUIRED",
                           "error": "SOURCE_UNAVAILABLE"}
        else:
            summary = review(self.data_dir, spec.items, runtime, logs / (operation + ".log"), parent=operation)
        status = "WAITING_REFINEMENT" if summary["disposition"] == "WAITING_REFINEMENT" else "REVIEW_READY"
        with closing(self.connect()) as db, db:
            now = time()
            db.execute("""UPDATE vision_batches_v1
                          SET status=CASE WHEN expires_at>? THEN ? ELSE 'INTERRUPTED' END,
                              result=CASE WHEN expires_at>? THEN ? ELSE NULL END,
                              expires_at=CASE WHEN ?='WAITING_REFINEMENT' THEN ? ELSE expires_at END
                          WHERE operation_id=? AND status='RUNNING'""", (now, status, now, json.dumps(summary), status, now, operation))

    def refine_claimed_batch(self, operation):
        lease = str(uuid4())
        with closing(self.connect()) as db:
            row = db.execute("""SELECT request,result FROM vision_batches_v1
                                WHERE operation_id=? AND status='WAITING_REFINEMENT'""", (operation,)).fetchone()
        if row is None:
            return
        spec = VisionBatch.model_validate_json(row[0])
        if not spec.cpu and not two_stage.comfy_available():
            return
        guard = GPUResourceGuard(self.db_uri)
        if not spec.cpu and guard.host is not None:
            # Each refinement has a fresh process and a cold host pressure sampler.
            guard.host.wait_for_telemetry()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if vision_batch_active(db):
                return
            if not spec.cpu:
                state = guard.reserve(db, lease, lease, two_stage.GPU_BUDGET_MIB, TIMEOUT, parent=operation)
                if state in two_stage.GPU_WAIT or state.startswith("HOST_"):
                    return
                if state != "CLAIMED":
                    db.execute("UPDATE vision_batches_v1 SET status='INTERRUPTED' WHERE operation_id=?", (operation,))
                    return
                db.execute("INSERT INTO vision_refinement_leases_v1 VALUES (?,?)", (operation, lease))
            db.execute("""UPDATE vision_batches_v1 SET status='REFINING',expires_at=?
                          WHERE operation_id=?""", (time() + TIMEOUT, operation))
        runtime = VISION_ROOT
        summary = json.loads(row[1])
        try:
            prepared = two_stage.prepare(self.data_dir, spec)
            summary = two_stage.refine(runtime, self.data_dir / "vision-review-logs" / (operation + "-qwen.log"),
                                       prepared, summary, cpu=spec.cpu)
        except ModelExitUnknown:
            raise
        except (ModelAdmissionDeferred, two_stage.RefinementUnavailable):
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                guard.release(db, lease, lease, "REJECTED")
                db.execute("DELETE FROM vision_refinement_leases_v1 WHERE operation_id=? AND lease_id=?",
                           (operation, lease))
                now = time()
                db.execute("""UPDATE vision_batches_v1
                              SET status=CASE WHEN expires_at>? THEN 'WAITING_REFINEMENT' ELSE 'INTERRUPTED' END,
                                  expires_at=?
                              WHERE operation_id=? AND status='REFINING'""", (now, now + 30, operation))
            return
        except two_stage.INFERENCE_ERRORS:
            for item in summary["items"]:
                if "refinement" in item:
                    item["refinement"].update(answer=None, status="REVIEW_REQUIRED", error="SOURCE_UNAVAILABLE")
            summary["disposition"] = "REVIEW_REQUIRED"
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not spec.cpu:
                outcome = "COMPLETED" if summary.get("refinement_runtime_sha256") else "FAILED"
                guard.release(db, lease, lease, outcome)
                db.execute("DELETE FROM vision_refinement_leases_v1 WHERE operation_id=? AND lease_id=?",
                           (operation, lease))
            now = time()
            db.execute("""UPDATE vision_batches_v1
                          SET status=CASE WHEN expires_at>? THEN 'REVIEW_READY' ELSE 'INTERRUPTED' END,
                              result=CASE WHEN expires_at>? THEN ? ELSE result END
                          WHERE operation_id=? AND status='REFINING'""", (now, now, json.dumps(summary), operation))


def read_batch(data_dir, operation):
    operation = str(operation)
    uri = (Path(data_dir).resolve() / "receipts.sqlite3").as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        row = None
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='vision_batches_v1'").fetchone():
            row = db.execute("SELECT status, expires_at, result FROM vision_batches_v1 WHERE operation_id=?",
                             (operation,)).fetchone()
    if row is None:
        return {"operation_id": operation, "status": "UNKNOWN"}
    status, expires, result = row
    if status in {"QUEUED", "RUNNING", "REFINING"} and time() >= expires:
        status = "PENDING_RECONCILIATION"
    receipt = {"operation_id": operation, "status": status}
    if result is not None:
        receipt["review"] = json.loads(result)
    return receipt


if __name__ == "__main__":
    from uuid import UUID

    VisionBatches(sys.argv[1]).execute(str(UUID(sys.argv[2])), refine=sys.argv[3:] == ["refine"])
