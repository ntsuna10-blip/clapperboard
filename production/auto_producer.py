"""Persistent, crash-resumable, zero-coding-agent-token LS5 production engine.

Stage plugin contract (P0, 2026-12-01)
--------------------------------------
KEYFRAMES and CLIPS prefer an installed capability-adapter plugin according to
PLUGIN_STAGE_CAPABILITIES; every other stage runs its core function. A plugin is
chosen only when plugin_registry.select_plugin returns it for the mapped capability,
its current version directory plus entry file exist, and the shared
check_compatibility verdict is clean. The core stage
(production.comfy_local_exec.ensure_keyframes / ensure_clips) stays the only
fallback and is called at most once per stage invocation.

Request sent to stdin-json/1 adapters (production/plugin_host.py adds "protocol"):
    {
      "stage": "KEYFRAMES",
      "job_id": "<auto job id>",
      "workspace": "<job workspace absolute path>",
      "data_dir": "<data dir absolute path>",
      "job": {"title": "<job title>"},
      "out_dir": "<workspace>/plugin-stages/<stage lower>",
      "fps": 24,
      "shots": [{"shot": 1, "start_frame": 0, "end_frame": 90}],
      "params": {"fps": 24, "total_frames": 90, "num_shots": 1,
                 "timeline": "<workspace>/inputs/timeline.json"}
    }
shots come from inputs/timeline.json (written by AUDIO_PREP); with no timeline the
list is empty. out_dir exists before the adapter process starts. When the workspace
stores creative data, production/creative_binding.py adds "creative" under params
(ls5-creative-binding/1, per-stage whitelist); without it the request is byte-identical.

Adapter replies are normalized to a stage-artifact dict only after their files are
verified and copied to the canonical workspace paths:
    {"ok": true, "clips": [{"shot": 1, "mp4": "...", "sha256": "..."}]}       -> clips
    {"ok": true, "mp4": "...", "shot": 1}                                    -> clips
    {"ok": true, "encoded": [...]}   (blender.npr-scene)                     -> clips
    {"ok": true, "keyframes": [{"shot": 1, "png": "...", "sha256": "..."}]}  -> keyframes
clips land in <workspace>/clips/shot-NN.mp4 and keyframes in
<workspace>/keyframes/shot-NN-start.png. Each file must exist, be non-empty, match
its declared sha256 and cover every requested shot; otherwise the core stage runs
exactly once and the stage_plugin artifact records the fallback. A plugin reply is
never treated as success without materialized files.

Safe pause / cancel at stage boundaries (A2, 2026-12-01)
--------------------------------------------------------
A running job no longer refuses pause/cancel with LEASE_HELD. The human control
plane records the request on the job row (control_json / control_revision) and the
runner honours it at the next stage boundary, never in the middle of a stage:

    RUNNING --pause request--> RUNNING        request recorded, current stage keeps running
    RUNNING + pending pause  --boundary--> PAUSED      artifacts persisted, lease released
    RUNNING --cancel request-> RUNNING        request recorded
    RUNNING + pending cancel --boundary--> CANCELLED   remaining stages skipped, artifacts kept
    PAUSED --resume--> QUEUED                 continues from the persisted next stage
    CANCELLED --retry--> QUEUED               explicit restart, completed artifacts/receipts kept

Transitions are acknowledged with a compare-and-set on (job_revision,
runner_token, control_revision), so a stale or reclaimed runner can never
overwrite a newer human decision. A recorded request does not bump job_revision,
so it never invalidates the live runner's artifact fence; only the runner's own
boundary transition does. Requests are idempotent, a cancel request dominates a
pause request, and a request that arrives after the last work stage is
acknowledged in the completion write because the work is already done. Only the
addressed job changes status: unrelated authorised jobs keep running. The HTTP
verbs are documented on studio.auto_prod_action_request (pause/request-pause,
resume, retry, run, cancel).

Human-locked artifact conflicts are non-fatal (A3, 2026-12-01)
--------------------------------------------------------------
When a stage would overwrite a human locked/adopted artifact the locked bytes are
kept, the stage-generated content is preserved as an unadopted candidate under
<workspace>/candidates/<artifact>/<sha><suffix> with a JSON record next to it, and
a structured conflict (artifact id, locked revision/sha, proposed sha, stage) is
published in the artifact control plane. The job is not FAILED and stages that
are not blocked keep running; a genuinely broken stage still fails normally.
Completed artifacts, receipts and adopted files are never deleted by control.
"""

from __future__ import annotations

import math

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
import time
from typing import Any, Callable, Iterable
import uuid
import wave

from production import capability_catalog
from production.auto_subtitles import generate_subtitles, scaffold_story_from_topic
from production.failure_codes import classify_failure
from production.skill_rules import compute_retimed_shot_frames, load_contracts, validate_subtitle_cue

STAGES: tuple[str, ...] = (
    "INIT",
    "AUDIO_PREP",
    "SUBTITLES",
    "KEYFRAMES",
    "CLIPS",
    "ASSEMBLE",
    "QC",
    "DONE",
)

import release_env
STAGE_INDEX = {name: idx for idx, name in enumerate(STAGES)}

# Declarative stage -> plugin capability preference, from the single capability catalog.
# The first capability served by an enabled, compatible installed plugin wins; the core stage
# function is the fallback. Selection is resolved by capability_catalog.resolve_stage, which
# records considered/skipped candidates instead of duplicating the mapping here.
PLUGIN_STAGE_CAPABILITIES: dict[str, tuple[str, ...]] = capability_catalog.auto_stage_capabilities()
PLUGIN_STAGE_OUTPUT_DIR = "plugin-stages"
PLUGIN_STAGE_SCHEMA = "ls5-stage-plugin-artifact/1"

# Human artifact control (P3, 2026-12-01). Every canonical stage artifact carries a
# per-artifact revision plus a lock/adopt/reject/select state. The state is additive
# JSON in the existing auto_jobs_v1 row (artifact_control_json, job_revision); there is
# no new table and no second production core. Rows written before this schema load as
# revision 0 / unlocked, so old jobs keep their exact behaviour until a human acts.
ARTIFACT_CONTROL_SCHEMA = "ls5-auto-artifact-control/1"
ARTIFACTS_SCHEMA = "ls5-auto-artifacts/1"
ARTIFACT_ACTIONS: tuple[str, ...] = ("lock", "unlock", "adopt", "reject", "select")
REJECTED_ARTIFACT_DIR = "rejected-artifacts"
CANDIDATE_DIR = "candidates"
MAX_ARTIFACT_CONFLICTS = 20
# A stage the human locked is refused a retry loop too: retrying cannot fix a stale
# lease or a human lock. ARTIFACT_LOCKED is caught at the stage boundary (A3) and
# turned into a retained artifact + recorded candidate, so it never reaches this set.
_ARTIFACT_NO_RETRY = frozenset({"ARTIFACT_LOCKED", "ARTIFACT_CONFLICT"})
# Deterministic output-contract rejections cannot be fixed by repeating the same stage
# with the same seed: the same bytes would be produced again (see production.output_sanity).
_OUTPUT_CONTRACT_NO_RETRY = frozenset({
    "AUDIO_RATE_CONTRACT", "AUDIO_DURATION_SUSPECT", "AUDIO_RECOGNITION_LOW",
    "AUDIO_WAV_INVALID", "AUDIO_CONTRACT_UNVERIFIED",
})
_ARTIFACT_FAILURE_TAXONOMY: dict[str, dict[str, str]] = {
    "ARTIFACT_LOCKED": {
        "code": "F-ASSET-QA", "tier": "L0", "layer": "artifact_control",
        "minimal_fix": "產物已由人工鎖定/採用；請在產物面板確認或解除鎖定後再重算。",
    },
    "ARTIFACT_CONFLICT": {
        "code": "F-ASSET-QA", "tier": "L0", "layer": "artifact_control",
        "minimal_fix": "任務或產物已由其他寫入者變更；請重新讀取任務與產物後再操作。",
    },
}

# Safe pause/cancel control plane (A2). The request lives in control_json on the
# existing auto_jobs_v1 row (no new table); control_revision is the CAS counter that
# makes a human request and a runner acknowledgement race-safe.
CONTROL_SCHEMA = "ls5-auto-control/1"
CONTROL_REQUEST_REASON_MAX = 200

def _resolve_ffmpeg() -> Path:
    env_bin = os.environ.get("LS5_FFMPEG")
    if env_bin:
        return Path(env_bin)
    win_default = release_env.ffmpeg_exe()
    if win_default.is_file():
        return win_default
    which_ff = shutil.which("ffmpeg")
    if which_ff:
        return Path(which_ff)
    return win_default


FFMPEG_DEFAULT = _resolve_ffmpeg()
FFPROBE_DEFAULT = FFMPEG_DEFAULT.with_name("ffprobe.exe" if FFMPEG_DEFAULT.name.endswith(".exe") else "ffprobe")
FORMAL_DB_DEFAULT = release_env.data("receipts.sqlite3")
FORMAL_QUEUE_DIR_DEFAULT = release_env.data("story-queue")
RELEASED_QUEUE_STATUSES = frozenset({
    "RELEASED",
    "QUEUED",
    "PREPARING_AUDIO",
    "PREPARING_KEYFRAMES",
    "RUNNING",
    "COMPLETED",
    "DISPATCHED",
})

# A runner refreshes this lease between stages and from a heartbeat thread, so a
# crashed runner's job becomes reclaimable within LEASE_SECONDS while a live one
# keeps exclusive ownership through long GPU stages.
LEASE_SECONDS = 120.0


class AutoStageError(RuntimeError):
    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db_path(data_dir: Path) -> Path:
    return data_dir / "auto_production.sqlite3"


# The additive schema is a check-then-ALTER: two connections that both read
# PRAGMA table_info before either ALTER runs add the same column twice
# ("duplicate column name"), and racing the first WAL switch surfaces as
# "database is locked". Studio opens this DB from its HTTP thread while startup
# workers and the CLI may open it too, so setup is serialised in-process and the
# re-read + ALTER happens under one write transaction for other processes.
_SCHEMA_LOCK = threading.Lock()

_AUTO_JOB_ADDITIVE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("execution_mode", "TEXT NOT NULL DEFAULT 'automated'"),
    ("workflow_id", "TEXT"),
    ("workflow_version", "INTEGER"),
    ("stage_routing_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("source_request_sha256", "TEXT"),
    ("source_release_batch_id", "TEXT"),
    ("runner_token", "TEXT"),
    ("lease_until", "TEXT"),
    ("job_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("artifact_control_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("control_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("control_revision", "INTEGER NOT NULL DEFAULT 0"),
)
_PAID_RECEIPT_ADDITIVE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("request_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("status", "TEXT NOT NULL DEFAULT 'CONFIRMED'"),
)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_db_path(data_dir), timeout=5.0)
    conn.row_factory = sqlite3.Row
    with _SCHEMA_LOCK:
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS auto_jobs_v1 (
                    job_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    source_work_id TEXT,
                    workspace_dir TEXT NOT NULL,
                    allow_paid_apis INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    retries INTEGER NOT NULL DEFAULT 0,
                    failure_code TEXT,
                    failure_message TEXT,
                    minimal_fix TEXT,
                    artifacts_json TEXT NOT NULL DEFAULT '{}',
                    output_mp4 TEXT,
                    output_sha256 TEXT,
                    runner_token TEXT,
                    lease_until TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paid_receipts_v1 (
                    job_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    cost_usd REAL NOT NULL,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, stage, item_key)
                )
                """
            )
            missing = (
                [item for item in _AUTO_JOB_ADDITIVE_COLUMNS
                 if item[0] not in _columns(conn, "auto_jobs_v1")],
                [item for item in _PAID_RECEIPT_ADDITIVE_COLUMNS
                 if item[0] not in _columns(conn, "paid_receipts_v1")],
            )
            if missing[0] or missing[1]:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    # Re-read under the write lock: a concurrent opener may have added
                    # the columns between the read above and this transaction.
                    for table, columns in (("auto_jobs_v1", _AUTO_JOB_ADDITIVE_COLUMNS),
                                           ("paid_receipts_v1", _PAID_RECEIPT_ADDITIVE_COLUMNS)):
                        existing = _columns(conn, table)
                        for col, ddl in columns:
                            if col not in existing:
                                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                    conn.commit()
                except BaseException:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
        except BaseException:
            conn.close()
            raise
    return conn


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _lease_deadline() -> str:
    return datetime.fromtimestamp(time.time() + LEASE_SECONDS, timezone.utc).isoformat()


def _lease_live(lease_until: str | None) -> bool:
    """A missing/unparsable lease is expired so rows created before D03 stay resumable."""
    if not lease_until:
        return False
    try:
        return datetime.fromisoformat(str(lease_until)) > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def lease_live(lease_until: str | None) -> bool:
    """Public read-only lease check.

    A caller that dispatches a runner (Studio's explicit run/resume action) uses this
    to answer 409 while a runner still owns the lease; an expired lease is reclaimable.
    """
    return _lease_live(lease_until)


def _claim_job(data_dir: Path, job_id: str, *, allow_resume_running: bool) -> str | None:
    """CAS-claim execution; None means another runner still holds a live lease."""
    token = uuid.uuid4().hex
    now = _now_iso()
    allowed = ("QUEUED", "FAILED", "RUNNING") if allow_resume_running else ("QUEUED", "FAILED")
    placeholders = ",".join("?" for _ in allowed)
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"""
            UPDATE auto_jobs_v1
            SET status='RUNNING', runner_token=?, lease_until=?,
                failure_code=NULL, failure_message=NULL, minimal_fix=NULL, updated_at=?
            WHERE job_id=? AND status IN ({placeholders})
              AND (runner_token IS NULL OR lease_until IS NULL OR lease_until <= ?)
            """,
            (token, _lease_deadline(), now, job_id, *allowed, now),
        )
        conn.commit()
        return token if cur.rowcount == 1 else None


def _heartbeat(data_dir: Path, job_id: str, token: str) -> bool:
    with _connect(data_dir) as conn:
        cur = conn.execute(
            "UPDATE auto_jobs_v1 SET lease_until=?, updated_at=? "
            "WHERE job_id=? AND runner_token=? AND status='RUNNING'",
            (_lease_deadline(), _now_iso(), job_id, token),
        )
        conn.commit()
        return cur.rowcount == 1


def _release_job_lease(data_dir: Path, job_id: str, token: str) -> None:
    with _connect(data_dir) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET runner_token=NULL, lease_until=NULL WHERE job_id=? AND runner_token=?",
            (job_id, token),
        )
        conn.commit()


@contextmanager
def _lease_heartbeat(data_dir: Path, job_id: str, token: str):
    """Refresh the lease for the whole run, including one long blocked GPU stage."""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(LEASE_SECONDS / 3.0):
            try:
                _heartbeat(data_dir, job_id, token)
            except sqlite3.Error:
                pass

    worker = threading.Thread(target=beat, name=f"auto-lease-{job_id[:8]}", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=5.0)


def _require_no_live_lease(conn: sqlite3.Connection, job_id: str, action: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        raise KeyError(job_id)
    if _lease_live(row["lease_until"]):
        raise AutoStageError(
            "LEASE_HELD",
            f"Cannot {action} {job_id}: runner {row['runner_token'] or 'unknown'} "
            f"still holds the execution lease until {row['lease_until']}",
        )
    return row


@contextmanager
def gpu_lock(data_dir: Path):
    env_lock = os.environ.get("LS5_GPU_LOCK_PATH")
    lock_path = Path(env_lock) if env_lock else (data_dir / "auto_production_gpu.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = None
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        recovery = Path(str(lock_path) + ".recover")
        try:
            recovery_fd = os.open(str(recovery), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise AutoStageError("COMFY_TIMEOUT", f"GPU lock already held: {lock_path}")
        try:
            try:
                raw = lock_path.read_text(encoding="utf-8").strip()
                pid = int(json.loads(raw)["pid"]) if raw.startswith("{") else int(raw)
                if _pid_alive(pid):
                    raise AutoStageError("COMFY_TIMEOUT", f"GPU lock already held: {lock_path}")
                lock_path.unlink()
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                raise AutoStageError("COMFY_TIMEOUT", f"GPU lock already held: {lock_path}")
        finally:
            os.close(recovery_fd)
            recovery.unlink(missing_ok=True)
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "started_at": _now_iso()}).encode("utf-8"))
    except BaseException:
        os.close(fd)
        lock_path.unlink(missing_ok=True)
        raise
    try:
        yield lock_path
    finally:
        if fd is not None:
            os.close(fd)
        lock_path.unlink(missing_ok=True)


def record_paid_call(
    data_dir: Path,
    job_id: str,
    stage: str,
    item_key: str,
    cost_usd: float,
    execute_fn: Callable[[], dict[str, Any]],
    *,
    request_payload: Any = None,
) -> dict[str, Any]:
    """Guarantee zero duplicate paid charges across restarts and concurrent callers."""
    req_obj = request_payload if request_payload is not None else {"job_id": job_id, "stage": stage, "item_key": item_key}
    req_sha = hashlib.sha256(json.dumps(req_obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute("SELECT allow_paid_apis FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
        if job is None:
            conn.rollback()
            raise AutoStageError("ASSET_QA_FAILED", f"Unknown job {job_id}")
        existing = conn.execute(
            "SELECT receipt_json, request_sha256, status FROM paid_receipts_v1 WHERE job_id=? AND stage=? AND item_key=?",
            (job_id, stage, item_key),
        ).fetchone()
        if existing is not None:
            conn.rollback()
            prev_sha = existing["request_sha256"] or ""
            if prev_sha and prev_sha != req_sha:
                raise AutoStageError("COMFY_SUBMIT_REJECTED", f"Paid call request_sha256 conflict for {stage}:{item_key}")
            st = existing["status"] or "CONFIRMED"
            if st == "CONFIRMED":
                return {"reused_receipt": True, **json.loads(existing["receipt_json"])}
            raise AutoStageError("COMFY_UNKNOWN", f"Paid call {stage}:{item_key} is {st}; reconcile original receipt before retry")
        if not int(job["allow_paid_apis"]):
            conn.rollback()
            raise AutoStageError("COMFY_SUBMIT_REJECTED", "Paid API calls are disabled for this job (allow_paid_apis=0)")
        conn.execute(
            """
            INSERT INTO paid_receipts_v1 (job_id, stage, item_key, cost_usd, receipt_json, created_at, request_sha256, status)
            VALUES (?, ?, ?, 0.0, '{}', ?, ?, 'SUBMITTING')
            """,
            (job_id, stage, item_key, _now_iso(), req_sha),
        )
        conn.commit()

    try:
        receipt = execute_fn()
    except Exception:
        with _connect(data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE paid_receipts_v1 SET status='UNKNOWN' WHERE job_id=? AND stage=? AND item_key=? AND status='SUBMITTING'",
                (job_id, stage, item_key),
            )
            conn.commit()
        raise

    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE paid_receipts_v1
            SET cost_usd=?, receipt_json=?, status='CONFIRMED'
            WHERE job_id=? AND stage=? AND item_key=? AND status='SUBMITTING'
            """,
            (float(cost_usd), json.dumps(receipt, ensure_ascii=False), job_id, stage, item_key),
        )
        if cur.rowcount == 1 and float(cost_usd) > 0:
            conn.execute(
                "UPDATE auto_jobs_v1 SET cost_usd = cost_usd + ?, updated_at = ? WHERE job_id = ?",
                (float(cost_usd), _now_iso(), job_id),
            )
        conn.commit()
    return {"reused_receipt": False, **receipt}


def _parse_control(raw: Any) -> dict[str, Any]:
    """Parse control_json; missing/corrupt legacy state means no pending request."""
    value: Any = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw) if raw.strip() else {}
        except (TypeError, json.JSONDecodeError):
            value = {}
    if not isinstance(value, dict):
        value = {}
    control = {key: item for key, item in value.items() if key != "revision"}
    control["schema"] = CONTROL_SCHEMA
    for key in ("pause_requested", "cancel_requested", "last_transition"):
        if not isinstance(control.get(key), dict):
            control[key] = None
    return control


def _dump_control(control: dict[str, Any]) -> str:
    return json.dumps({key: item for key, item in control.items() if key != "revision"},
                      ensure_ascii=False)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["allow_paid_apis"] = bool(d["allow_paid_apis"])
    try:
        d["artifacts"] = json.loads(d.pop("artifacts_json") or "{}")
    except json.JSONDecodeError:
        d["artifacts"] = {}
    try:
        d["stage_routing"] = json.loads(d.pop("stage_routing_json", "{}") or "{}")
    except json.JSONDecodeError:
        d["stage_routing"] = {}
    try:
        d["job_revision"] = int(d.get("job_revision") or 0)
    except (TypeError, ValueError):
        d["job_revision"] = 0
    d["artifact_control"] = _parse_artifact_control(d.pop("artifact_control_json", "{}"))
    d["artifact_conflicts"] = d["artifact_control"]["conflicts"]
    control = _parse_control(d.pop("control_json", "{}"))
    try:
        control["revision"] = int(d.pop("control_revision", 0) or 0)
    except (TypeError, ValueError):
        control["revision"] = 0
    d["control"] = control
    return d


# ---------------------------------------------------------------------------
# Human artifact control (P3): revisions, lock/adopt/reject/select, write fence
# ---------------------------------------------------------------------------


class ArtifactConflict(AutoStageError):
    """A refused artifact write/action; carries enough state for the UI to re-fetch."""

    def __init__(self, reason_code: str, message: str, *, artifact_id: str | None = None,
                 current_revision: int | None = None, expected_revision: int | None = None) -> None:
        super().__init__(reason_code, message)
        self.artifact_id = artifact_id
        self.current_revision = current_revision
        self.expected_revision = expected_revision


def _parse_artifact_control(raw: Any) -> dict[str, Any]:
    """Parse artifact_control_json; missing/corrupt legacy state is revision 0 unlocked."""
    value: Any = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw) if raw.strip() else {}
        except (TypeError, json.JSONDecodeError):
            value = {}
    if not isinstance(value, dict):
        value = {}
    artifacts = value.get("artifacts")
    stale = value.get("stale_stages")
    conflicts = value.get("conflicts")
    control = dict(value)
    control["schema"] = ARTIFACT_CONTROL_SCHEMA
    control["artifacts"] = {str(k): v for k, v in (artifacts or {}).items() if isinstance(v, dict)} if isinstance(artifacts, dict) else {}
    control["stale_stages"] = {str(k): v for k, v in stale.items() if isinstance(v, dict) and k in STAGE_INDEX} if isinstance(stale, dict) else {}
    control["conflicts"] = ([item for item in conflicts if isinstance(item, dict)]
                            if isinstance(conflicts, list) else [])[-MAX_ARTIFACT_CONFLICTS:]
    return control


def _dump_artifact_control(control: dict[str, Any]) -> str:
    return json.dumps(control, ensure_ascii=False)


def _job_artifact_shas(artifacts: dict[str, Any]) -> dict[str, str]:
    """Canonical artifact id -> sha recorded by the last completed stage pass."""
    index: dict[str, str] = {}
    for stage, record_key, kind in (("KEYFRAMES", "keyframes", "keyframe"), ("CLIPS", "clips", "clip")):
        for record in artifacts.get(record_key) or []:
            if not isinstance(record, dict):
                continue
            shot = _shot_number(record.get("shot"))
            sha = record.get("sha256")
            if shot is not None and isinstance(sha, str) and sha:
                index[f"{stage}:shot-{shot:02d}"] = sha
    delivery_sha = artifacts.get("output_sha256")
    if isinstance(delivery_sha, str) and delivery_sha:
        index["ASSEMBLE:delivery"] = delivery_sha
    return index


def _artifact_specs(job: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministic, ordered artifact list a human can inspect and control."""
    ws = Path(job["workspace_dir"])
    specs: list[dict[str, Any]] = [
        {"artifact_id": "AUDIO_PREP:timeline", "stage": "AUDIO_PREP", "slot": "timeline",
         "kind": "timeline", "path": ws / "inputs" / "timeline.json"},
        {"artifact_id": "SUBTITLES:subtitles", "stage": "SUBTITLES", "slot": "subtitles",
         "kind": "subtitles", "path": ws / "inputs" / "subtitles.json"},
    ]
    try:
        num_shots = _num_shots(ws)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        num_shots = 0
    for shot in range(1, max(0, num_shots) + 1):
        specs.append({"artifact_id": f"KEYFRAMES:shot-{shot:02d}", "stage": "KEYFRAMES",
                      "slot": f"shot-{shot:02d}", "kind": "keyframe",
                      "path": ws / "keyframes" / f"shot-{shot:02d}-start.png"})
    for shot in range(1, max(0, num_shots) + 1):
        specs.append({"artifact_id": f"CLIPS:shot-{shot:02d}", "stage": "CLIPS",
                      "slot": f"shot-{shot:02d}", "kind": "clip",
                      "path": ws / "clips" / f"shot-{shot:02d}.mp4"})
    delivery = (Path(job["output_mp4"]) if job.get("output_mp4")
                else ws / "delivery" / f"{job['job_id']}.mp4")
    specs.append({"artifact_id": "ASSEMBLE:delivery", "stage": "ASSEMBLE", "slot": "delivery",
                  "kind": "delivery", "path": delivery})
    return specs


def _downstream_stages(stage: str, *, inclusive: bool = False) -> list[str]:
    """Work stages after (default) or from (inclusive) one stage; never upstream/INIT/DONE."""
    index = STAGE_INDEX.get(stage)
    if index is None:
        return []
    start = index if inclusive else index + 1
    return [name for name in STAGES[start:] if name not in ("INIT", "DONE")]


def _mark_stages_stale(control: dict[str, Any], stages: list[str], *, cause: str, at: str) -> list[str]:
    stale = control.setdefault("stale_stages", {})
    marked: list[str] = []
    for name in stages:
        stale[name] = {"since": at, "cause": cause}
        marked.append(name)
    return marked


def _artifact_entry(entry: dict[str, Any] | None, *, artifact_id: str, stage: str, slot: str,
                    kind: str, path: Path, sha: str | None, at: str, action: str,
                    changed: bool) -> dict[str, Any]:
    """Next control entry: revision counts content replacements and human actions."""
    updated = dict(entry) if isinstance(entry, dict) else {}
    revision = int(updated.get("revision") or 0)
    if updated and changed:
        revision += 1
    updated.update({
        "artifact_id": artifact_id,
        "stage": stage,
        "slot": slot,
        "kind": kind,
        "path": str(path),
        "sha256": sha,
        "bytes": path.stat().st_size if path.is_file() else updated.get("bytes"),
        "revision": revision,
        "last_action": action,
        "updated_at": at,
        "updated_by": "auto",
    })
    if updated.get("rejected") and updated.get("rejected_sha256") != sha:
        updated["rejected"] = False
    return updated


class _ArtifactFence:
    """Write fence for one claimed runner: token + job revision CAS plus human locks.

    Every write a runner makes to a controlled artifact must pass through this fence.
    A runner whose token or job revision no longer matches the row is stale and is
    refused before any byte changes, so a locked/adopted artifact keeps its original
    content even when an old runner wakes up.
    """

    def __init__(self, data_dir: Path, job_id: str, token: str, revision: int) -> None:
        self.data_dir = Path(data_dir)
        self.job_id = job_id
        self.token = token
        self.revision = int(revision)

    def _verify(self, conn: sqlite3.Connection) -> tuple[sqlite3.Row, dict[str, Any], dict[str, Any]]:
        row = conn.execute(
            "SELECT job_revision, runner_token, artifacts_json, artifact_control_json "
            "FROM auto_jobs_v1 WHERE job_id=?",
            (self.job_id,),
        ).fetchone()
        if row is None:
            raise KeyError(self.job_id)
        if row["runner_token"] != self.token or int(row["job_revision"] or 0) != self.revision:
            raise ArtifactConflict(
                "ARTIFACT_CONFLICT",
                f"任務 {self.job_id} 的執行租約或版本已變更（job revision "
                f"{row['job_revision']} != {self.revision}），拒絕陳舊 runner 覆寫產物。",
            )
        artifacts: dict[str, Any] = {}
        try:
            loaded = json.loads(row["artifacts_json"] or "{}")
            if isinstance(loaded, dict):
                artifacts = loaded
        except json.JSONDecodeError:
            pass
        return row, _parse_artifact_control(row["artifact_control_json"]), artifacts

    @staticmethod
    def _locked_message(artifact_id: str, entry: dict[str, Any]) -> str:
        sha = entry.get("locked_sha256") or entry.get("adopted_sha256") or entry.get("sha256")
        return (f"產物 {artifact_id} 已由人工鎖定或採用（sha {str(sha)[:12]}），"
                f"拒絕自動覆寫；請先解除鎖定。")

    def _assert_unlocked(self, artifact_id: str, entry: dict[str, Any]) -> None:
        if entry.get("locked") or entry.get("adopted"):
            raise ArtifactConflict("ARTIFACT_LOCKED", self._locked_message(artifact_id, entry),
                                   artifact_id=artifact_id)

    def _read_state(self) -> tuple[dict[str, Any], dict[str, str]]:
        with _connect(self.data_dir) as conn:
            row = conn.execute(
                "SELECT artifacts_json, artifact_control_json FROM auto_jobs_v1 WHERE job_id=?",
                (self.job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(self.job_id)
        artifacts: dict[str, Any] = {}
        try:
            loaded = json.loads(row["artifacts_json"] or "{}")
            if isinstance(loaded, dict):
                artifacts = loaded
        except json.JSONDecodeError:
            pass
        return _parse_artifact_control(row["artifact_control_json"]), _job_artifact_shas(artifacts)

    def assert_writable(self, artifact_id: str, stage: str, path: Path) -> None:
        """Read-only preflight before a stage writes a controlled file in place."""
        control, index = self._read_state()
        entry = control["artifacts"].get(artifact_id) or {}
        self._assert_unlocked(artifact_id, entry)
        expected = entry.get("sha256") or index.get(artifact_id)
        target = Path(entry.get("path") or path)
        if expected and target.is_file():
            actual = _sha256_file(target)
            if actual != expected:
                raise ArtifactConflict(
                    "ARTIFACT_CONFLICT",
                    f"產物 {artifact_id} 目前內容與預期不同（expected {expected[:12]}，"
                    f"found {actual[:12]}）；保留原檔並拒絕覆寫。",
                    artifact_id=artifact_id,
                )

    def materialize(self, stage: str, prepared: list[dict[str, Any]]) -> None:
        """Atomically check human locks / expected shas, copy files and record revisions."""
        if not prepared:
            return
        now = _now_iso()
        with _connect(self.data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _, control, artifacts = self._verify(conn)
                index = _job_artifact_shas(artifacts)
                plans: list[tuple[dict[str, Any], dict[str, Any], str | None, str | None]] = []
                for item in prepared:
                    artifact_id = str(item["artifact_id"])
                    destination = Path(item["destination"])
                    entry = control["artifacts"].get(artifact_id) or {}
                    self._assert_unlocked(artifact_id, entry)
                    expected = entry.get("sha256") or index.get(artifact_id)
                    actual = _sha256_file(destination) if destination.is_file() else None
                    wanted = str(item.get("sha256") or "") or None
                    if expected and actual is not None and actual != expected and actual != wanted:
                        raise ArtifactConflict(
                            "ARTIFACT_CONFLICT",
                            f"產物 {artifact_id} 目前內容與預期不同（expected {expected[:12]}，"
                            f"found {actual[:12]}）；保留原檔並拒絕覆寫。",
                            artifact_id=artifact_id,
                        )
                    plans.append((item, entry, expected, actual))
                changed_ids: list[str] = []
                for item, entry, expected, actual in plans:
                    artifact_id = str(item["artifact_id"])
                    destination = Path(item["destination"])
                    source = Path(item["source"])
                    sha = str(item.get("sha256") or "") or _sha256_file(source)
                    if actual != sha:
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        temporary = destination.with_name(destination.name + ".fence-tmp")
                        shutil.copy2(source, temporary)
                        os.replace(temporary, destination)
                    old_sha = expected or actual
                    if old_sha and old_sha != sha:
                        changed_ids.append(artifact_id)
                    control["artifacts"][artifact_id] = _artifact_entry(
                        entry,
                        artifact_id=artifact_id,
                        stage=stage,
                        slot=str(item.get("slot") or ""),
                        kind=str(item.get("kind") or ""),
                        path=destination,
                        sha=sha,
                        at=now,
                        action="materialize",
                        changed=bool(old_sha),
                    )
                if changed_ids:
                    _mark_stages_stale(control, _downstream_stages(stage),
                                       cause=",".join(sorted(changed_ids)), at=now)
                control["updated_at"] = now
                conn.execute(
                    "UPDATE auto_jobs_v1 SET artifact_control_json=?, job_revision=job_revision+1, "
                    "updated_at=? WHERE job_id=?",
                    (_dump_artifact_control(control), now, self.job_id),
                )
                conn.commit()
                self.revision += 1
            except BaseException:
                conn.rollback()
                raise

    def record_file(self, artifact_id: str, stage: str, path: Path, *, kind: str = "",
                    slot: str = "") -> None:
        """Record a file a stage wrote itself; no-op when its sha is unchanged."""
        target = Path(path)
        if not target.is_file():
            return
        sha = _sha256_file(target)
        now = _now_iso()
        with _connect(self.data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _, control, artifacts = self._verify(conn)
                entry = control["artifacts"].get(artifact_id) or {}
                old_sha = entry.get("sha256") or _job_artifact_shas(artifacts).get(artifact_id)
                if entry and old_sha == sha:
                    conn.rollback()
                    return
                self._assert_unlocked(artifact_id, entry)
                control["artifacts"][artifact_id] = _artifact_entry(
                    entry, artifact_id=artifact_id, stage=stage, slot=slot or artifact_id.split(":", 1)[-1],
                    kind=kind, path=target, sha=sha, at=now, action="record",
                    changed=bool(old_sha),
                )
                if old_sha and old_sha != sha:
                    _mark_stages_stale(control, _downstream_stages(stage),
                                       cause=artifact_id, at=now)
                control["updated_at"] = now
                conn.execute(
                    "UPDATE auto_jobs_v1 SET artifact_control_json=?, job_revision=job_revision+1, "
                    "updated_at=? WHERE job_id=?",
                    (_dump_artifact_control(control), now, self.job_id),
                )
                conn.commit()
                self.revision += 1
            except BaseException:
                conn.rollback()
                raise

    def locked_artifact_ids(self, stage: str) -> set[str]:
        try:
            control, _ = self._read_state()
        except (sqlite3.Error, OSError):
            return set()
        return {artifact_id for artifact_id, entry in control["artifacts"].items()
                if entry.get("stage") == stage and (entry.get("locked") or entry.get("adopted"))}

    def snapshot_protected(self, stage: str) -> list[dict[str, Any]]:
        """Copy currently locked/adopted files aside so a core stage cannot silently replace them."""
        try:
            control, _ = self._read_state()
        except (sqlite3.Error, OSError, KeyError):
            return []
        snapshots: list[dict[str, Any]] = []
        backup_root = self.data_dir / "jobs" / self.job_id / ".artifact-fence-backups" / uuid.uuid4().hex
        for artifact_id, entry in control["artifacts"].items():
            if entry.get("stage") != stage or not (entry.get("locked") or entry.get("adopted")):
                continue
            path = Path(str(entry.get("path") or ""))
            if not path.is_file():
                continue
            backup_root.mkdir(parents=True, exist_ok=True)
            backup = backup_root / (artifact_id.replace(":", "-") + path.suffix)
            try:
                shutil.copy2(path, backup)
            except OSError:
                continue
            snapshots.append({"artifact_id": artifact_id, "path": path,
                              "sha256": _sha256_file(path), "revision": int(entry.get("revision") or 0),
                              "backup": backup})
        return snapshots

    def _workspace(self) -> Path:
        return self.data_dir / "jobs" / self.job_id

    def preserve_conflicts(self, stage: str, snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep locked/adopted bytes and store any overwrite as an unadopted candidate (A3).

        A stage that wrote a human-locked file is no longer an abort condition: the
        original file is restored byte-for-byte, the stage-generated content is kept
        under <workspace>/candidates/<artifact>/<sha><suffix> with a JSON record, and a
        structured conflict record is returned for the control plane. Never deletes the
        locked artifact, never leaves the stage content without an addressable copy.
        """
        now = _now_iso()
        conflicts: list[dict[str, Any]] = []
        for snapshot in snapshots:
            path = Path(snapshot["path"])
            artifact_id = str(snapshot["artifact_id"])
            actual = _sha256_file(path) if path.is_file() else None
            if actual == snapshot["sha256"]:
                continue  # the stage did not touch the locked artifact
            record: dict[str, Any] = {
                "artifact_id": artifact_id,
                "stage": stage,
                "locked_sha256": snapshot["sha256"],
                "locked_revision": int(snapshot.get("revision") or 0),
                "proposed_sha256": actual,
                "candidate_kind": "UNADOPTED",
                "candidate_path": None,
                "record_path": None,
                "detected_at": now,
            }
            if actual is not None:
                try:
                    candidate_dir = self._workspace() / CANDIDATE_DIR / artifact_id.replace(":", "-")
                    candidate_dir.mkdir(parents=True, exist_ok=True)
                    candidate = candidate_dir / (actual + path.suffix)
                    shutil.copy2(path, candidate)
                    record_path = candidate_dir / (actual + ".json")
                    record["candidate_path"] = str(candidate)
                    record["record_path"] = str(record_path)
                    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
                except OSError:
                    pass  # the locked file is still restored below; the conflict stays recorded
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(snapshot["backup"]), path)
            conflicts.append(record)
        for snapshot in snapshots:
            backup = Path(snapshot["backup"])
            backup.unlink(missing_ok=True)
            try:
                backup.parent.rmdir()
            except OSError:
                pass
        return conflicts

    def locked_conflict(self, stage: str, exc: "ArtifactConflict") -> dict[str, Any]:
        """Structured conflict for a lock refusal raised before any byte was written.

        The core stages write locked paths directly and are covered by
        preserve_conflicts(); adapter/fence paths refuse earlier and have no overwritten
        bytes to keep, so this records the same shape with the locked sha and no candidate.
        """
        artifact_id = str(exc.artifact_id or f"{stage}:locked")
        entry: dict[str, Any] = {}
        try:
            control, _ = self._read_state()
            entry = control["artifacts"].get(artifact_id) or {}
        except (sqlite3.Error, OSError, KeyError):
            pass
        return {
            "artifact_id": artifact_id,
            "stage": stage,
            "locked_sha256": (entry.get("locked_sha256") or entry.get("adopted_sha256")
                              or entry.get("sha256")),
            "locked_revision": int(entry.get("revision") or 0),
            "proposed_sha256": None,
            "candidate_kind": "UNADOPTED",
            "candidate_path": None,
            "record_path": None,
            "detected_at": _now_iso(),
            "detail": "stage refused to overwrite a locked/adopted artifact",
        }

    def record_conflicts(self, conflicts: list[dict[str, Any]]) -> None:
        """Publish artifact conflicts in the artifact control plane (runner CAS)."""
        if not conflicts:
            return
        now = _now_iso()
        with _connect(self.data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _, control, _ = self._verify(conn)
                current = control["conflicts"]
                seen = {(item.get("artifact_id"), item.get("proposed_sha256")) for item in current}
                for item in conflicts:
                    key = (item.get("artifact_id"), item.get("proposed_sha256"))
                    if key not in seen:
                        current.append(item)
                        seen.add(key)
                control["conflicts"] = current[-MAX_ARTIFACT_CONFLICTS:]
                control["updated_at"] = now
                conn.execute(
                    "UPDATE auto_jobs_v1 SET artifact_control_json=?, job_revision=job_revision+1, "
                    "updated_at=? WHERE job_id=?",
                    (_dump_artifact_control(control), now, self.job_id),
                )
                conn.commit()
                self.revision += 1
            except BaseException:
                conn.rollback()
                raise

    def quarantine_rejected(self, stage: str) -> list[str]:
        """Move human-rejected artifacts aside so the stage regenerates them (evidence kept)."""
        now = _now_iso()
        with _connect(self.data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _, control, _ = self._verify(conn)
                moves: list[str] = []
                for artifact_id, entry in control["artifacts"].items():
                    if entry.get("stage") != stage or not entry.get("rejected"):
                        continue
                    path = Path(str(entry.get("path") or ""))
                    if not path.is_file():
                        continue
                    digest = _sha256_file(path)
                    quarantine_dir = path.parent.parent / REJECTED_ARTIFACT_DIR
                    quarantine_dir.mkdir(parents=True, exist_ok=True)
                    target = quarantine_dir / (artifact_id.replace(":", "-")
                                               + f"-{digest[:12]}" + path.suffix)
                    shutil.copy2(path, target)
                    path.unlink()
                    entry["quarantined_path"] = str(target)
                    moves.append(artifact_id)
                if not moves:
                    conn.rollback()
                    return []
                control["updated_at"] = now
                conn.execute(
                    "UPDATE auto_jobs_v1 SET artifact_control_json=?, job_revision=job_revision+1, "
                    "updated_at=? WHERE job_id=?",
                    (_dump_artifact_control(control), now, self.job_id),
                )
                conn.commit()
                self.revision += 1
                return moves
            except BaseException:
                conn.rollback()
                raise

    def mark_stage_complete(self, stage: str) -> None:
        """Clear this stage's stale marker after it actually reran and produced artifacts."""
        now = _now_iso()
        with _connect(self.data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _, control, _ = self._verify(conn)
                if stage not in control["stale_stages"]:
                    conn.rollback()
                    return
                control["stale_stages"].pop(stage, None)
                control["updated_at"] = now
                conn.execute(
                    "UPDATE auto_jobs_v1 SET artifact_control_json=?, job_revision=job_revision+1, "
                    "updated_at=? WHERE job_id=?",
                    (_dump_artifact_control(control), now, self.job_id),
                )
                conn.commit()
                self.revision += 1
            except BaseException:
                conn.rollback()
                raise


def _artifact_view(spec: dict[str, Any], entry: dict[str, Any], expected_sha: str | None,
                   stale_stages: dict[str, Any],
                   conflict: dict[str, Any] | None = None) -> dict[str, Any]:
    path = Path(spec["path"])
    exists = path.is_file()
    sha = entry.get("sha256") or expected_sha
    if sha is None and exists:
        try:
            sha = _sha256_file(path)
        except OSError:
            sha = None
    size = path.stat().st_size if exists else entry.get("bytes")
    return {
        "artifact_id": spec["artifact_id"],
        "stage": spec["stage"],
        "slot": spec["slot"],
        "kind": spec["kind"],
        "path": str(path),
        "sha256": sha,
        "bytes": size,
        "exists": exists,
        "revision": int(entry.get("revision") or 0),
        "locked": bool(entry.get("locked")),
        "adopted": bool(entry.get("adopted")),
        "rejected": bool(entry.get("rejected")),
        "selected": bool(entry.get("selected")),
        "stale": spec["stage"] in stale_stages,
        "locked_sha256": entry.get("locked_sha256"),
        "adopted_sha256": entry.get("adopted_sha256"),
        "selected_sha256": entry.get("selected_sha256"),
        "rejected_sha256": entry.get("rejected_sha256"),
        "last_action": entry.get("last_action"),
        "updated_at": entry.get("updated_at"),
        "updated_by": entry.get("updated_by"),
        "conflict": conflict,
    }


def _artifacts_payload(job: dict[str, Any]) -> dict[str, Any]:
    control = _parse_artifact_control(job.get("artifact_control"))
    index = _job_artifact_shas(job.get("artifacts") or {})
    stale = control["stale_stages"]
    conflicts = control["conflicts"]
    latest_conflict: dict[str, dict[str, Any]] = {}
    for conflict in conflicts:
        latest_conflict[str(conflict.get("artifact_id"))] = conflict
    items = [_artifact_view(spec, control["artifacts"].get(spec["artifact_id"]) or {},
                            index.get(spec["artifact_id"]), stale,
                            latest_conflict.get(spec["artifact_id"]))
             for spec in _artifact_specs(job)]
    return {
        "schema": ARTIFACTS_SCHEMA,
        "job_id": job["job_id"],
        "job_revision": int(job.get("job_revision") or 0),
        "status": job["status"],
        "stage": job["stage"],
        "stale_stages": [name for name in STAGES if name in stale],
        "artifacts": items,
        "conflicts": conflicts,
        "conflict_count": len(conflicts),
    }


def list_artifacts(data_dir: Path, job_id: str) -> dict[str, Any]:
    """GET view: every controllable artifact with its revision and human state."""
    job = get_job(data_dir, job_id)
    if job is None:
        raise KeyError(job_id)
    return _artifacts_payload(job)


def _artifact_sha_for_action(job: dict[str, Any], spec: dict[str, Any],
                             entry: dict[str, Any]) -> str | None:
    sha = entry.get("sha256") or _job_artifact_shas(job.get("artifacts") or {}).get(spec["artifact_id"])
    path = Path(spec["path"])
    if sha is None and path.is_file():
        try:
            sha = _sha256_file(path)
        except OSError:
            sha = None
    return sha


def artifact_action(data_dir: Path, job_id: str, *, action: str, artifact_id: str,
                    expected_revision: int) -> dict[str, Any]:
    """Apply one human lock/unlock/adopt/reject/select action with a revision CAS.

    The caller must pass the revision it read from list_artifacts(); a stale revision is
    refused with ArtifactConflict carrying current_revision so the UI can re-fetch.
    A live execution lease is refused (409 LEASE_HELD): the runner is mid-write and the
    human control plane never races it.
    """
    if action not in ARTIFACT_ACTIONS:
        raise ValueError(f"Unsupported artifact action: {action}")
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise ValueError("artifact_id must be a non-empty string")
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("expected_revision must be a non-negative integer")
    now = _now_iso()
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                conn.rollback()
                raise KeyError(job_id)
            job = _row_to_dict(row)
            spec = next((item for item in _artifact_specs(job) if item["artifact_id"] == artifact_id), None)
            if spec is None:
                conn.rollback()
                raise KeyError(f"{job_id}/{artifact_id}")
            if _lease_live(row["lease_until"]):
                conn.rollback()
                raise AutoStageError(
                    "LEASE_HELD",
                    f"產片任務 {job_id} 正由 runner 執行至 {row['lease_until']}；"
                    f"請等執行結束或租約釋放後再修改產物。",
                )
            control = _parse_artifact_control(row["artifact_control_json"])
            entry = control["artifacts"].get(artifact_id) or {}
            current_revision = int(entry.get("revision") or 0)
            if expected_revision != current_revision:
                conn.rollback()
                raise ArtifactConflict(
                    "ARTIFACT_REVISION_STALE",
                    f"產物 {artifact_id} 版本已更新（目前 revision {current_revision}，"
                    f"本次帶 {expected_revision}）；請重新讀取產物後再操作。",
                    artifact_id=artifact_id,
                    current_revision=current_revision,
                    expected_revision=expected_revision,
                )
            sha = _artifact_sha_for_action(job, spec, entry)
            if sha is None:
                conn.rollback()
                raise ValueError(f"產物 {artifact_id} 尚未產生，無法{action}。")
            updated = _artifact_entry(entry, artifact_id=artifact_id, stage=spec["stage"],
                                      slot=spec["slot"], kind=spec["kind"], path=Path(spec["path"]),
                                      sha=sha, at=now, action=action, changed=False)
            updated["revision"] = current_revision + 1
            updated["sha256"] = sha
            updated["updated_by"] = "human"
            updated["last_action"] = action
            if action == "lock":
                updated.update({"locked": True, "locked_sha256": sha, "locked_at": now})
            elif action == "unlock":
                updated.update({"locked": False, "adopted": False, "unlocked_sha256": sha,
                                "unlocked_at": now})
            elif action == "adopt":
                updated.update({"adopted": True, "adopted_sha256": sha, "adopted_at": now,
                                "locked": True, "locked_sha256": sha, "locked_at": now,
                                "rejected": False})
            elif action == "select":
                updated.update({"selected": True, "selected_sha256": sha, "selected_at": now,
                                "locked": True, "locked_sha256": sha, "locked_at": now,
                                "rejected": False})
            else:  # reject
                updated.update({"rejected": True, "rejected_sha256": sha, "rejected_at": now,
                                "locked": False, "adopted": False, "selected": False})
            control["artifacts"][artifact_id] = updated
            updates: dict[str, Any] = {
                "artifact_control_json": _dump_artifact_control(control),
                "job_revision": int(row["job_revision"] or 0) + 1,
                "updated_at": now,
            }
            if action == "reject":
                _mark_stages_stale(control, _downstream_stages(spec["stage"], inclusive=True),
                                   cause=artifact_id, at=now)
                updates["artifact_control_json"] = _dump_artifact_control(control)
                # Recompute exactly from the rejected artifact's stage onward: never
                # rerun unaffected upstream stages, never leave a later stage claiming done.
                if spec["stage"] != row["stage"]:
                    updates["stage"] = spec["stage"]
                if row["status"] in ("COMPLETED", "FAILED", "RUNNING"):
                    # A human rejection means "recompute from here"; never keep claiming done.
                    updates["status"] = "QUEUED"
                    updates["runner_token"] = None
                    updates["lease_until"] = None
                updates.update({"retries": 0, "failure_code": None, "failure_message": None,
                                "minimal_fix": None})
            assignments = ", ".join(f"{column}=?" for column in updates)
            conn.execute(f"UPDATE auto_jobs_v1 SET {assignments} WHERE job_id=?",
                         (*updates.values(), job_id))
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    payload = list_artifacts(data_dir, job_id)
    payload["action"] = action
    payload["artifact"] = next(item for item in payload["artifacts"]
                               if item["artifact_id"] == artifact_id)
    return payload


def create_job(
    data_dir: Path,
    title: str,
    *,
    topic: str = "",
    story_spec: dict[str, Any] | None = None,
    allow_paid_apis: bool = False,
    source_work_id: str | None = None,
    execution_mode: str = "automated",
    workflow_id: str | None = None,
    workflow_version: int | None = None,
    stage_routing: dict[str, str] | None = None,
    initial_status: str = "QUEUED",
    job_id: str | None = None,
    source_request_sha256: str | None = None,
    source_release_batch_id: str | None = None,
) -> dict[str, Any]:
    """Create one durable auto_production job.

    `job_id` lets a caller supply the already-persisted operation ID so the job
    row and the pre-production placeholder share one identity. Supplying an ID
    that already exists returns the existing job instead of creating a second
    one (idempotent resume after an interrupted caller).

    `source_request_sha256`/`source_release_batch_id` are written by the same
    INSERT as the row itself, so an interrupted queue import still leaves the
    dedup identity behind; a later import of the same release finds that row.
    """
    from production.provider_hub import validate_stage_routing

    if initial_status not in ("QUEUED", "STAGING"):
        raise ValueError(f"Unsupported initial_status: {initial_status}")

    supplied_id = None if job_id is None else str(job_id).strip()
    if supplied_id is not None and (not supplied_id or Path(supplied_id).name != supplied_id
                                    or supplied_id in (".", "..")):
        raise ValueError(f"Invalid job_id: {job_id!r}")
    if supplied_id is not None:
        with _connect(data_dir) as conn:
            existing = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (supplied_id,)).fetchone()
        if existing is not None:
            return _row_to_dict(existing)

    route_check = validate_stage_routing(execution_mode, stage_routing, allow_paid_apis=allow_paid_apis)
    if not route_check["ok"]:
        raise AutoStageError("COMFY_SUBMIT_REJECTED", f"Stage routing rejected: {route_check['reason']}")

    job_id = supplied_id or str(uuid.uuid4())
    ws = data_dir / "jobs" / job_id
    (ws / "inputs" / "dialogue").mkdir(parents=True, exist_ok=True)
    (ws / "keyframes").mkdir(parents=True, exist_ok=True)
    (ws / "clips").mkdir(parents=True, exist_ok=True)
    (ws / "delivery").mkdir(parents=True, exist_ok=True)

    spec = story_spec or scaffold_story_from_topic(title, topic or title)
    (ws / "inputs" / "story_spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    now = _now_iso()
    with _connect(data_dir) as conn:
        conn.execute(
            """
            INSERT INTO auto_jobs_v1
            (job_id, title, status, stage, source_work_id, workspace_dir, allow_paid_apis,
             execution_mode, workflow_id, workflow_version, stage_routing_json,
             source_request_sha256, source_release_batch_id, created_at, updated_at)
            VALUES (?, ?, ?, 'INIT', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id, title, initial_status, source_work_id, str(ws), int(allow_paid_apis),
                execution_mode, workflow_id, workflow_version,
                json.dumps(route_check["routing"], ensure_ascii=False),
                source_request_sha256, source_release_batch_id, now, now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
    return _row_to_dict(row)


def _verify_queue_work_released(formal_db_path: Path, wid: str) -> tuple[str, dict[str, Any], str, str]:
    """Verify a queue item is explicitly released (not WAITING_FOR_START or held) and return frozen request + hash."""
    uri = f"file:{formal_db_path.as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=2.0) as fconn:
        held_tbl = fconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='story_queue_held_revisions_v1'"
        ).fetchone()
        if held_tbl is not None:
            held = fconn.execute("SELECT 1 FROM story_queue_held_revisions_v1 WHERE id=?", (wid,)).fetchone()
            if held is not None:
                raise ValueError(f"Queue work {wid} is quarantined as HELD_UNRELEASED")
        row = fconn.execute("SELECT request, status, batch_id FROM story_queue_works_v1 WHERE id=?", (wid,)).fetchone()
    if row is None:
        raise ValueError(f"Queue work {wid} not found in {formal_db_path}")
    req_raw, status, batch_id = row
    if status not in RELEASED_QUEUE_STATUSES or not batch_id:
        raise ValueError(f"Queue work {wid} is not released for production (status={status})")
    # D01: retired work and its release batch must never be imported again, even
    # when the formal queue row is still writable/live. Checked before any copy.
    from production.retired_film_versions import load_retired_versions

    retired = load_retired_versions()
    for identity in (str(wid), str(batch_id)):
        try:
            retired.require_usable(job_id=identity)
        except ValueError as exc:
            raise ValueError(
                f"Queue work {wid} is retired and must never be reused ({identity}: {exc})"
            ) from exc
    req = json.loads(req_raw)
    req_sha = hashlib.sha256(req_raw.encode("utf-8")).hexdigest()
    return req_raw, req, req_sha, str(batch_id)


def import_queue_work(
    data_dir: Path,
    wid: str,
    *,
    formal_db_path: Path = FORMAL_DB_DEFAULT,
    formal_queue_dir: Path = FORMAL_QUEUE_DIR_DEFAULT,
    reuse_dir: Path | None = None,
) -> dict[str, Any]:
    """Import an explicitly released episode from formal story_queue_works_v1 (read-only) with dedup."""
    _, req, req_sha, batch_id = _verify_queue_work_released(formal_db_path, wid)
    with _connect(data_dir) as conn:
        existing = conn.execute(
            "SELECT * FROM auto_jobs_v1 WHERE source_work_id=? AND source_request_sha256=? ORDER BY created_at ASC LIMIT 1",
            (wid, req_sha),
        ).fetchone()
        if existing is not None:
            return _row_to_dict(existing)

    # The dedup identity travels in the same INSERT as the STAGING row: a crash after
    # the insert can no longer leave a row the dedup query above cannot find.
    job = create_job(
        data_dir,
        f"Queue-{wid[:8]}",
        story_spec=req,
        source_work_id=wid,
        allow_paid_apis=False,
        initial_status="STAGING",
        source_request_sha256=req_sha,
        source_release_batch_id=batch_id,
    )
    try:
        ws = Path(job["workspace_dir"])
        inputs = ws / "inputs"
        (inputs / "story_request.json").write_text(json.dumps(req, ensure_ascii=False, indent=2), encoding="utf-8")

        src_q = formal_queue_dir / wid
        if src_q.is_dir():
            for w in sorted((src_q / "ls5" / "queue-audio").glob("line-*.wav")):
                shutil.copy2(w, inputs / "dialogue" / w.name)
            for pat in ("ls5/music/*.wav", "ls5/adopted-v2/BGM*.wav", "ls5/adopted-inputs/*mix-bed*.wav"):
                hits = sorted(src_q.glob(pat))
                if hits:
                    shutil.copy2(hits[0], inputs / "bgm.wav")
                    break

        if reuse_dir is not None and reuse_dir.is_dir():
            for sub, pattern in (
                ("inputs/dialogue", "*.wav"),
                ("inputs", "bgm.wav"),
                ("inputs", "timeline.json"),
                ("inputs", "subtitles.json"),
                ("keyframes", "shot-*-start.png"),
                ("clips", "shot-*.mp4"),
            ):
                sdir = reuse_dir / sub
                ddir = ws / sub
                ddir.mkdir(parents=True, exist_ok=True)
                if sdir.is_dir():
                    for f in sdir.glob(pattern):
                        dst = ddir / f.name
                        if not dst.exists():
                            shutil.copy2(f, dst)

        with _connect(data_dir) as conn:
            conn.execute(
                "UPDATE auto_jobs_v1 SET status='QUEUED', updated_at=? WHERE job_id=? AND status='STAGING'",
                (_now_iso(), job["job_id"]),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job["job_id"],)).fetchone()
        return _row_to_dict(row)
    except Exception as exc:
        with _connect(data_dir) as conn:
            conn.execute(
                "UPDATE auto_jobs_v1 SET status='FAILED', failure_code='IMPORT_STAGING_FAILED', failure_message=?, updated_at=? WHERE job_id=?",
                (str(exc), _now_iso(), job["job_id"]),
            )
            conn.commit()
        raise


def list_jobs(data_dir: Path) -> list[dict[str, Any]]:
    with _connect(data_dir) as conn:
        rows = conn.execute("SELECT * FROM auto_jobs_v1 ORDER BY created_at DESC").fetchall()
    return [_row_to_dict(r) for r in rows]


def get_job(data_dir: Path, job_id: str) -> dict[str, Any] | None:
    with _connect(data_dir) as conn:
        row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
    return _row_to_dict(row) if row is not None else None


def _control_request_view(data_dir: Path, job_id: str, *, action: str, applied: bool,
                          pending: bool = False, idempotent: bool = False,
                          revoked: bool = False) -> dict[str, Any]:
    """Job payload plus the verdict for one control request (additive to the job shape)."""
    job = get_job(data_dir, job_id)
    if job is None:
        raise KeyError(job_id)
    control = dict(job.get("control") or _parse_control({}))
    control.update({"action": action, "applied": bool(applied), "pending": bool(pending),
                    "idempotent": bool(idempotent), "revoked": bool(revoked),
                    "state": job["status"], "stage": job["stage"]})
    job["control"] = control
    return job


def _update_control_row(conn: sqlite3.Connection, row: sqlite3.Row, control: dict[str, Any],
                        now: str, **fields: Any) -> None:
    """Write control_json/control_revision (CAS) plus optional status columns.

    A human request must never bump job_revision: the live runner's artifact fence is
    keyed on that value and a request is not an artifact change. control_revision is
    the dedicated CAS counter so a stale acknowledgement cannot win.
    """
    assignments = ["control_json=?", "control_revision=control_revision+1", "updated_at=?"]
    values: list[Any] = [_dump_control(control), now]
    for column, value in fields.items():
        assignments.append(f"{column}=?")
        values.append(value)
    cur = conn.execute(
        f"UPDATE auto_jobs_v1 SET {', '.join(assignments)} WHERE job_id=? AND control_revision=?",
        (*values, row["job_id"], int(row["control_revision"] or 0)),
    )
    if cur.rowcount != 1:
        raise ArtifactConflict(
            "ARTIFACT_CONFLICT",
            f"任務 {row['job_id']} 的控制狀態已由其他寫入者變更；請重新讀取後再操作。",
        )


def _record_control_request(conn: sqlite3.Connection, row: sqlite3.Row, control: dict[str, Any],
                            key: str, note: str, now: str) -> bool:
    """Record a pending pause/cancel request; True when it was already recorded."""
    if isinstance(control.get(key), dict):
        return True
    control[key] = {"at": now, "reason": note, "by": "human"}
    _update_control_row(conn, row, control, now)
    return False


def pause_job(data_dir: Path, job_id: str, *, reason: str = "") -> dict[str, Any]:
    """Pause a job safely (POST /pause and /request-pause).

    QUEUED/FAILED (no live lease) pauses immediately, exactly like before. RUNNING with
    a live runner records a cooperative request and returns 202-pending: the runner
    finishes the current stage, persists its artifacts, releases the lease at the next
    stage boundary and reports PAUSED. Idempotent on PAUSED; a request that arrives
    after the last work stage is acknowledged by the completion write.
    """
    note = str(reason or "")[:CONTROL_REQUEST_REASON_MAX]
    now = _now_iso()
    applied, pending, idempotent = True, False, False
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            state = row["status"]
            control = _parse_control(row["control_json"])
            if state in ("COMPLETED", "CANCELLED"):
                raise AutoStageError(
                    "STATE_CONFLICT", f"產片任務 {job_id} 已是 {state}，沒有可暫停的執行。")
            if state == "PAUSED":
                idempotent = True
                conn.commit()
            elif state == "RUNNING" and _lease_live(row["lease_until"]):
                pending = True
                idempotent = _record_control_request(conn, row, control, "pause_requested", note, now)
                applied = False
                conn.commit()
            else:
                control["pause_requested"] = None
                control["last_transition"] = {
                    "from": state, "to": "PAUSED", "at": now, "stage": row["stage"],
                    "by": "human", "reason": note or "pause_requested",
                }
                _update_control_row(conn, row, control, now, status="PAUSED",
                                    runner_token=None, lease_until=None)
                conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    return _control_request_view(data_dir, job_id, action="pause", applied=applied,
                                 pending=pending, idempotent=idempotent)


def cancel_job(data_dir: Path, job_id: str, *, reason: str = "") -> dict[str, Any]:
    """Request a cancel (POST /cancel) that keeps every completed artifact and receipt.

    A live runner stops at the next stage boundary, skips the remaining stages and
    reports CANCELLED after releasing its lease; a job with no live runner is
    CANCELLED immediately. Adopted/locked artifacts are never touched by control.
    """
    note = str(reason or "")[:CONTROL_REQUEST_REASON_MAX]
    now = _now_iso()
    applied, pending, idempotent = True, False, False
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            state = row["status"]
            control = _parse_control(row["control_json"])
            if state == "COMPLETED":
                raise AutoStageError(
                    "STATE_CONFLICT", f"產片任務 {job_id} 已完成，取消不適用；已完成產物與收據保留。")
            if state == "CANCELLED":
                idempotent = True
                if control["pause_requested"] or control["cancel_requested"]:
                    control["pause_requested"] = None
                    control["cancel_requested"] = None
                    _update_control_row(conn, row, control, now)
                conn.commit()
            elif state == "RUNNING" and _lease_live(row["lease_until"]):
                pending = True
                idempotent = _record_control_request(conn, row, control, "cancel_requested", note, now)
                applied = False
                conn.commit()
            else:
                control["pause_requested"] = None
                control["cancel_requested"] = None
                control["last_transition"] = {
                    "from": state, "to": "CANCELLED", "at": now, "stage": row["stage"],
                    "by": "human", "reason": note or "cancel_requested",
                }
                _update_control_row(conn, row, control, now, status="CANCELLED",
                                    runner_token=None, lease_until=None)
                conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    return _control_request_view(data_dir, job_id, action="cancel", applied=applied,
                                 pending=pending, idempotent=idempotent)


def resume_job(data_dir: Path, job_id: str, *, reason: str = "") -> dict[str, Any]:
    """Resume a paused/failed job, or revoke a pending pause on a live runner.

    Inherited behaviour for queued jobs is unchanged: PAUSED/FAILED become QUEUED and
    the runner continues from the persisted stage. A live RUNNING job with a pending
    pause is resumed in place by clearing the request (no lease interruption); a
    pending cancel is irreversible and returns STATE_CONFLICT.
    """
    note = str(reason or "")[:CONTROL_REQUEST_REASON_MAX]
    now = _now_iso()
    applied, revoked, idempotent = True, False, False
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            state = row["status"]
            control = _parse_control(row["control_json"])
            if control["cancel_requested"] and state != "CANCELLED":
                raise AutoStageError(
                    "STATE_CONFLICT", f"產片任務 {job_id} 已請求取消，不可恢復；已完成產物已保留。")
            if state == "RUNNING" and _lease_live(row["lease_until"]):
                if not control["pause_requested"]:
                    raise AutoStageError(
                        "LEASE_HELD",
                        f"產片任務 {job_id} 的 execution lease 仍由 runner 持有至 "
                        f"{row['lease_until']}；若要中止請先送出暫停或取消請求。",
                    )
                control["pause_requested"] = None
                control["last_transition"] = {
                    "from": "RUNNING", "to": "RUNNING", "at": now, "stage": row["stage"],
                    "by": "human", "reason": note or "pause_revoked",
                }
                _update_control_row(conn, row, control, now)
                applied, revoked = True, True
                conn.commit()
            elif state in ("PAUSED", "FAILED"):
                control["pause_requested"] = None
                control["cancel_requested"] = None
                control["last_transition"] = {
                    "from": state, "to": "QUEUED", "at": now, "stage": row["stage"],
                    "by": "human", "reason": note or "resume",
                }
                _update_control_row(conn, row, control, now, status="QUEUED",
                                    runner_token=None, lease_until=None)
                conn.commit()
            elif state == "RUNNING":  # lease expired: no runner left to acknowledge the pause
                if control["pause_requested"]:
                    control["pause_requested"] = None
                    control["last_transition"] = {
                        "from": "RUNNING", "to": "QUEUED", "at": now, "stage": row["stage"],
                        "by": "human", "reason": "pause_revoked",
                    }
                    _update_control_row(conn, row, control, now, status="QUEUED",
                                        runner_token=None, lease_until=None)
                    revoked = True
                    conn.commit()
                else:
                    applied, idempotent = False, True
                    conn.commit()
            elif state == "CANCELLED":
                raise AutoStageError(
                    "STATE_CONFLICT", f"產片任務 {job_id} 已取消；如需重新執行請用 retry。")
            else:  # QUEUED / COMPLETED: nothing to resume
                applied, idempotent = False, True
                conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    return _control_request_view(data_dir, job_id, action="resume", applied=applied,
                                 idempotent=idempotent, revoked=revoked)


def retry_job(data_dir: Path, job_id: str) -> dict[str, Any]:
    """Re-queue a non-running job; an explicit retry also clears pending control requests."""
    now = _now_iso()
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _require_no_live_lease(conn, job_id, "retry")
            control = _parse_control(row["control_json"])
            control["pause_requested"] = None
            control["cancel_requested"] = None
            control["last_transition"] = {
                "from": row["status"], "to": "QUEUED", "at": now, "stage": row["stage"],
                "by": "human", "reason": "retry",
            }
            conn.execute(
                """
                UPDATE auto_jobs_v1
                SET status='QUEUED', retries=0, failure_code=NULL, failure_message=NULL, minimal_fix=NULL,
                    runner_token=NULL, lease_until=NULL, control_json=?, control_revision=control_revision+1,
                    updated_at=?
                WHERE job_id=?
                """,
                (_dump_control(control), now, job_id),
            )
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    return _control_request_view(data_dir, job_id, action="retry", applied=True)


def _update_job(data_dir: Path, job_id: str, *, token: str | None = None,
                expected_revision: int | None = None, **fields: Any) -> int:
    """Write job fields; with token+expected_revision the write is a stale-runner CAS.

    The runner always passes its lease token and the job revision it last observed, so
    a runner whose lease was reclaimed or whose row moved on is refused instead of
    overwriting a human-locked/adopted artifact. Legacy callers that pass neither keep
    the historical unconditional behaviour (and still advance job_revision).
    """
    if (token is None) != (expected_revision is None):
        raise ValueError("token and expected_revision must be provided together")
    if "artifacts" in fields:
        fields["artifacts_json"] = json.dumps(fields.pop("artifacts"), ensure_ascii=False)
    fields["updated_at"] = _now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = [*fields.values(), job_id]
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if token is not None:
            cur = conn.execute(
                f"UPDATE auto_jobs_v1 SET {cols}, job_revision=job_revision+1 "
                f"WHERE job_id=? AND job_revision=? AND runner_token=?",
                (*vals, int(expected_revision), token),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ArtifactConflict(
                    "ARTIFACT_CONFLICT",
                    f"任務 {job_id} 的執行租約或版本已變更，拒絕陳舊 runner 寫入。",
                )
            revision = int(expected_revision) + 1
        else:
            conn.execute(f"UPDATE auto_jobs_v1 SET {cols}, job_revision=job_revision+1 "
                         f"WHERE job_id=?", vals)
            row = conn.execute("SELECT job_revision FROM auto_jobs_v1 WHERE job_id=?",
                               (job_id,)).fetchone()
            revision = int(row["job_revision"]) if row is not None else 0
        conn.commit()
    return revision


def _plugin_stage_resolution(data_dir: Path, stage: str) -> dict[str, Any]:
    """Structured stage resolution (capability_catalog.resolve_stage), degraded on registry errors.

    The resolver returns the ordered capability candidates, the considered/skipped plugin rows
    with concrete reasons, and the first eligible plugin. Callers keep the P0 behaviour: the
    stage runs through that plugin or falls back to the core once; nothing here writes state.
    """
    from production import plugin_registry

    expected = (capability_catalog.plugin_stage_plugins().get(str(stage)) or (None, None))[1]
    try:
        return capability_catalog.resolve_stage(Path(data_dir), str(stage),
                                                expected_plugin=expected)
    except (plugin_registry.PluginError, OSError) as exc:
        return {"schema": capability_catalog.RESOLUTION_SCHEMA, "stage": str(stage),
                "capability": None, "resolved": None, "expected_plugin": expected,
                "considered": [], "skipped": [], "retired": [],
                "reasons": [f"plugin registry unavailable: {type(exc).__name__}: {exc}"]}


def _plugin_stage_capability(data_dir: Path, stage: str) -> str | None:
    """Return the first resolved capability served by an eligible enabled plugin, else None.

    Kept as the historical helper for direct callers and receipts; the selection itself is
    capability_catalog.resolve_stage so locked/priority order, compatibility and the retired
    gate all come from the one resolver instead of a second scan here.
    """
    if str(stage) not in PLUGIN_STAGE_CAPABILITIES:
        return None
    resolution = _plugin_stage_resolution(data_dir, stage)
    resolved = resolution.get("resolved")
    return resolved["capability"] if isinstance(resolved, dict) else None


def _plugin_stage_discovery(data_dir: Path, stage: str) -> dict[str, Any]:
    """Deterministic ordered candidate discovery for one stage (capability discovery v1).

    Returns the ls5-capability-discovery-v1 decision: the ordered fallback_chain dispatch
    walks when a candidate turns out to be unavailable, every considered candidate with its
    skip reasons, the selected candidate and the P0 identity report. Read-only and degraded
    to a structured reason instead of raising, so a bad registry cannot crash a job.
    """
    from production import plugin_registry

    try:
        return capability_catalog.discover(Path(data_dir), stage=str(stage))
    except (plugin_registry.PluginError, OSError) as exc:
        return {"schema": capability_catalog.DISCOVERY_SCHEMA, "stage": str(stage),
                "role": None, "requested": [], "expected_plugin": None,
                "matches_expected": None, "selected": None, "capability": None,
                "fallback_chain": [], "considered": [], "skipped": [], "retired": [],
                "alternatives": {"declared": [], "used": [], "skipped": []},
                "reasons": [f"plugin registry unavailable: {type(exc).__name__}: {exc}"]}


def _plugin_stage_request(job: dict[str, Any], data_dir: Path, stage: str, *,
                           only_shots: Iterable[int] | None = None) -> dict[str, Any]:
    """Build the documented adapter request; out_dir is created before dispatch.

    only_shots narrows the request to the named shot numbers (a local repair re-runs
    exactly the affected shot). Every named shot must exist in the timeline; the
    creative block is compiled for the same narrowed set, so the adapter is asked for
    one scene shot instead of the whole stage.
    """
    workspace_value = job.get("workspace_dir")
    if isinstance(workspace_value, str) and workspace_value.strip():
        workspace = Path(workspace_value)
    else:
        workspace = Path(data_dir) / "workspaces" / str(job.get("job_id") or "job")
    out_dir = workspace / PLUGIN_STAGE_OUTPUT_DIR / stage.lower()
    out_dir.mkdir(parents=True, exist_ok=True)

    fps = 24
    shots: list[dict[str, int]] = []
    timeline_path = workspace / "inputs" / "timeline.json"
    if timeline_path.is_file():
        timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
        fps = int(timeline.get("fps") or 24)
        shot_frames = timeline.get("shot_frames") or {}
        start = 0
        for key in sorted(shot_frames, key=int):
            end = start + int(shot_frames[key])
            shots.append({"shot": int(key), "start_frame": start, "end_frame": end})
            start = end
    if only_shots is not None:
        wanted = {int(shot) for shot in only_shots}
        known = {item["shot"] for item in shots}
        missing = sorted(wanted - known)
        if not wanted or missing:
            raise ValueError(
                "only_shots " + str(sorted(missing) or sorted(wanted))
                + " not in timeline shots " + str(sorted(known)))
        shots = [item for item in shots if item["shot"] in wanted]
    request = {
        "stage": stage,
        "job_id": job.get("job_id"),
        "workspace": str(workspace),
        "data_dir": str(Path(data_dir)),
        "job": {"title": job.get("title")},
        "out_dir": str(out_dir),
        "fps": fps,
        "shots": shots,
        "params": {
            "fps": fps,
            "total_frames": shots[-1]["end_frame"] if shots else 0,
            "num_shots": len(shots),
            "timeline": str(timeline_path) if timeline_path.is_file() else None,
        },
    }
    from production import creative_binding
    creative_binding.attach(request, workspace, stage, [item["shot"] for item in shots])
    return request


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _shot_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        digits = re.search(r"\d+", value)
        if digits:
            number = int(digits.group())
            return number if number > 0 else None
    return None


def _artifact_source(entry: dict[str, Any], path_keys: tuple[str, ...], out_dir: Path) -> Path | None:
    """Resolve an adapter file path; only files inside the stage out_dir are accepted."""
    root = out_dir.resolve()
    for key in path_keys:
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            path = Path(value)
            source = path if path.is_absolute() else out_dir / path
            try:
                source.resolve().relative_to(root)
            except ValueError:
                return None
            return source
    return None


def _materialize_stage_artifacts(
    entries: list[Any],
    *,
    out_dir: Path,
    destination_dir: Path,
    filename: Callable[[int], str],
    expected_shots: list[int],
    path_keys: tuple[str, ...],
    record_key: str,
    fence: "_ArtifactFence | None" = None,
    stage: str | None = None,
    kind: str = "",
) -> list[dict[str, Any]] | None:
    """Verify every selected adapter file, then copy it to its canonical workspace path.

    All sources are validated before the first write, so a rejected reply can never
    leave a half-materialized stage. Returns None for any missing, empty, digest-mismatched
    or uncovered shot instead of reporting success. With a fence the copies, the
    locked/adopted check and the expected-previous-sha check happen in one job-row CAS
    transaction, so a stale runner or a human lock keeps the original files.
    """
    pending: dict[int, tuple[Path, str | None]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        shot = _shot_number(entry.get("shot"))
        if shot is None:
            return None
        source = _artifact_source(entry, path_keys, out_dir)
        if source is None:
            return None
        declared = entry.get("sha256")
        if declared is None:
            expected_digest = None
        elif isinstance(declared, str) and re.fullmatch(r"[0-9a-fA-F]{64}", declared):
            expected_digest = declared.lower()
        else:
            return None
        pending[shot] = (source, expected_digest)
    selected = expected_shots or sorted(pending)
    if not selected or any(shot not in pending for shot in selected):
        return None
    verified: dict[int, tuple[Path, str]] = {}
    for shot in selected:
        source, expected_digest = pending[shot]
        if not source.is_file() or source.stat().st_size <= 0:
            return None
        digest = _sha256_file(source)
        if expected_digest is not None and expected_digest != digest:
            return None
        verified[shot] = (source, digest)
    destination_dir.mkdir(parents=True, exist_ok=True)
    if fence is not None and stage is not None:
        prepared = []
        for shot in selected:
            source, digest = verified[shot]
            prepared.append({
                "artifact_id": f"{stage}:shot-{shot:02d}",
                "slot": f"shot-{shot:02d}",
                "kind": kind,
                "source": source,
                "destination": destination_dir / filename(shot),
                "sha256": digest,
            })
        fence.materialize(stage, prepared)
        return [{
            "shot": shot,
            record_key: str(destination_dir / filename(shot)),
            "sha256": verified[shot][1],
            "bytes": (destination_dir / filename(shot)).stat().st_size,
            "source": str(verified[shot][0]),
        } for shot in selected]
    records: list[dict[str, Any]] = []
    for shot in selected:
        source, digest = verified[shot]
        destination = destination_dir / filename(shot)
        temporary = destination.with_name(destination.name + ".plugin-tmp")
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
        records.append({
            "shot": shot,
            record_key: str(destination),
            "sha256": digest,
            "bytes": destination.stat().st_size,
            "source": str(source),
        })
    return records


def _stage_resolver_evidence(resolution: dict[str, Any] | None) -> dict[str, Any] | None:
    """Compact resolver evidence for receipts: considered/skipped rows plus the decision."""
    if not isinstance(resolution, dict):
        return None
    return {
        "schema": resolution.get("schema"),
        "stage": resolution.get("stage"),
        "capability": resolution.get("capability"),
        "expected_plugin": resolution.get("expected_plugin"),
        "matches_expected": resolution.get("matches_expected"),
        "resolved": resolution.get("resolved"),
        "considered": resolution.get("considered") or [],
        "skipped": resolution.get("skipped") or [],
        "retired": resolution.get("retired") or [],
        "reasons": resolution.get("reasons") or [],
    }


def _normalize_plugin_stage_result(
    stage: str,
    capability: str,
    plugin_id: str | None,
    reply: Any,
    request: dict[str, Any],
    fence: "_ArtifactFence | None" = None,
    resolution: dict[str, Any] | None = None,
    discovery: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Turn an adapter reply into a stage-artifact dict, or None when it is unusable.

    Accepted shapes are documented on the module docstring. Files are copied to the
    canonical workspace paths only after existence, size, optional sha256 and shot
    coverage checks pass; a reply with no artifact key, an explicit failure, or an
    incomplete/invalid artifact set returns None so the caller can run the core once.
    With a fence, a human-locked/adopted target or a stale runner raises instead of
    falling back, so a lock is never "repaired" by overwriting it.
    """
    if not isinstance(reply, dict) or reply.get("ok") is False:
        return None
    workspace = Path(request["workspace"])
    out_dir = Path(request["out_dir"])
    expected = [int(shot["shot"]) for shot in request.get("shots") or []]
    artifacts: dict[str, Any] = {}
    found = False

    clip_entries: Any = None
    if "clips" in reply:
        found = True
        clip_entries = reply["clips"]
    elif "encoded" in reply:
        found = True
        clip_entries = reply["encoded"]
    elif "mp4" in reply:
        found = True
        if isinstance(reply["mp4"], str) and reply["mp4"].strip():
            clip_entries = [{"shot": reply.get("shot"), "mp4": reply["mp4"], "sha256": reply.get("sha256")}]
    if clip_entries is not None:
        if not isinstance(clip_entries, list):
            return None
        clips = _materialize_stage_artifacts(
            clip_entries, out_dir=out_dir, destination_dir=workspace / "clips",
            filename=lambda shot: f"shot-{shot:02d}.mp4", expected_shots=expected,
            path_keys=("mp4", "path", "file"), record_key="mp4",
            fence=fence, stage="CLIPS", kind="clip",
        )
        if clips is None:
            return None
        artifacts["reused_clips"] = False
        artifacts["clips"] = clips

    if "keyframes" in reply:
        found = True
        entries = reply["keyframes"]
        if not isinstance(entries, list):
            return None
        keyframes = _materialize_stage_artifacts(
            entries, out_dir=out_dir, destination_dir=workspace / "keyframes",
            filename=lambda shot: f"shot-{shot:02d}-start.png", expected_shots=expected,
            path_keys=("png", "path", "file"), record_key="png",
            fence=fence, stage="KEYFRAMES", kind="keyframe",
        )
        if keyframes is None:
            return None
        artifacts["reused_keyframes"] = False
        artifacts["keyframes"] = keyframes

    if not found or not artifacts:
        return None
    discovery_evidence = dict(discovery) if isinstance(discovery, dict) else None
    artifacts["stage_plugin"] = {
        "schema": PLUGIN_STAGE_SCHEMA,
        "stage": stage,
        "capability": capability,
        "plugin": plugin_id,
        "out_dir": str(out_dir),
        "resolver": _stage_resolver_evidence(resolution),
        "discovery": discovery_evidence,
        "capability_resolution": capability_catalog.capability_resolution_record(
            discovery_evidence,
            fallback_used=(discovery_evidence or {}).get("fallback_used")),
    }
    creative = (request.get("params") or {}).get("creative")
    if creative:
        from production import creative_binding
        artifacts["stage_plugin"]["creative_sha256"] = creative_binding.digest(creative)
    creative_reply = reply.get("creative") if isinstance(reply, dict) else None
    if isinstance(creative_reply, dict):
        # The adapter's own report of which creative primitives it applied /
        # ignored; evidence only, never a substitute for the artifact SHAs.
        artifacts["stage_plugin"]["creative_reply"] = creative_reply
    return artifacts


def _with_stage_plugin_fallback(result: Any, **receipt: Any) -> dict[str, Any]:
    """Attach a fallback receipt to a core stage result without inventing success."""
    merged = dict(result) if isinstance(result, dict) else {"result": result}
    discovery = receipt.get("discovery")
    if isinstance(discovery, dict):
        receipt.setdefault(
            "capability_resolution",
            capability_catalog.capability_resolution_record(
                discovery, fallback_used=discovery.get("fallback_used")))
    merged.setdefault("stage_plugin", {"schema": PLUGIN_STAGE_SCHEMA, **receipt})
    return merged


def _plugin_capable(target: str, core: Callable[[dict[str, Any], Path], dict[str, Any]],
                    *, only_shots: Iterable[int] | None = None):
    """Run a core stage unless an enabled, compatible plugin serves it.

    target is a stage name from PLUGIN_STAGE_CAPABILITIES (KEYFRAMES, CLIPS) or, for
    backward compatibility with direct callers, an explicit capability id. Stage mode
    builds the documented request, dispatches through production/plugin_dispatch.py,
    normalizes the reply into verified workspace artifacts and falls back to the core
    exactly once (no compatible plugin, host failure, or unusable artifacts).
    Capability mode keeps the historical raw adapter reply for existing callers.

    only_shots narrows a stage request to the named shots for a local repair; it is
    accepted only in stage mode because capability-mode requests are caller supplied.
    """

    def runner(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
        from production import plugin_dispatch
        stage = str(job.get("stage") or target)
        if target not in PLUGIN_STAGE_CAPABILITIES:
            if only_shots is not None:
                raise ValueError("only_shots is supported only for a stage target")
            request = _plugin_stage_request(job, data_dir, stage)
            outcome = plugin_dispatch.dispatch(data_dir, target, request, lambda: core(job, data_dir))
            return outcome.get("result") or {}
        discovery = _plugin_stage_discovery(data_dir, target)
        resolution = _plugin_stage_resolution(data_dir, target)
        selected = discovery.get("selected")
        if not isinstance(selected, dict):
            # Nothing eligible for the stage (direct candidates and manifest alternatives
            # are both exhausted); the caller's core function runs exactly once.
            return core(job, data_dir)
        capability = str(selected.get("capability") or "")
        try:
            request = _plugin_stage_request(job, data_dir, target, only_shots=only_shots)
        except (OSError, ValueError, TypeError):
            return core(job, data_dir)
        chain = [row for row in discovery.get("fallback_chain") or []
                 if isinstance(row, dict) and row.get("plugin")]
        outcome = plugin_dispatch.dispatch(data_dir, capability, request,
                                           lambda: core(job, data_dir), candidates=chain or None)
        plugin_id = outcome.get("plugin")
        fallback_used = outcome.get("fallback_used")
        discovery_evidence = dict(discovery)
        if fallback_used:
            discovery_evidence["fallback_used"] = fallback_used
        elif plugin_id and plugin_id != selected.get("plugin"):
            discovery_evidence["fallback_used"] = [{
                "from": selected.get("plugin"), "to": plugin_id,
                "capability": outcome.get("capability") or capability,
                "failure": "selection_changed",
                "reason": "dispatch ran a candidate other than the discovered first choice",
            }]
        fence = job.get("_artifact_fence")
        if outcome.get("via") == "plugin":
            candidates = {str(row.get("plugin")) for row in chain}
            if candidates and plugin_id not in candidates:
                # The dispatch-selected plugin is not in the deterministic chain; never guess
                # which one produced the bytes, run the core once.
                return _with_stage_plugin_fallback(
                    core(job, data_dir), stage=target, capability=capability, plugin=plugin_id,
                    fallback="selection_changed", resolver=_stage_resolver_evidence(resolution),
                    discovery=discovery_evidence,
                )
            artifacts = _normalize_plugin_stage_result(
                target, str(outcome.get("capability") or capability), plugin_id,
                outcome.get("result"), request, fence=fence, resolution=resolution,
                discovery=discovery_evidence,
            )
            if artifacts is not None:
                return artifacts
            return _with_stage_plugin_fallback(
                core(job, data_dir), stage=target, capability=capability, plugin=plugin_id,
                fallback="unusable_artifacts", resolver=_stage_resolver_evidence(resolution),
                discovery=discovery_evidence,
            )
        return _with_stage_plugin_fallback(
            outcome.get("result") or {}, stage=target, capability=capability, plugin=plugin_id,
            fallback="plugin_failure", error=outcome.get("fallback_reason"),
            resolver=_stage_resolver_evidence(resolution), discovery=discovery_evidence,
        )

    return runner


def _num_shots(ws: Path, tl: dict[str, Any] | None = None) -> int:
    if tl and isinstance(tl.get("shot_frames"), dict) and tl["shot_frames"]:
        return len(tl["shot_frames"])
    req_file = ws / "inputs" / "story_request.json"
    if req_file.is_file():
        req = json.loads(req_file.read_text(encoding="utf-8"))
        shots = req.get("recipe", {}).get("recipe", {}).get("draft", {}).get("shots")
        if isinstance(shots, list) and shots:
            return len(shots)
    spec_file = ws / "inputs" / "story_spec.json"
    if spec_file.is_file():
        spec = json.loads(spec_file.read_text(encoding="utf-8"))
        shots = spec.get("shots")
        if isinstance(shots, list) and shots:
            return len(shots)
    return 8


DIALOGUE_WINDOW_SCHEMA = "ls5-dialogue-window/1"


def _dialogue_window_ms(ws: Path) -> dict[int, int]:
    """Per-line spoken extent measured by the voice stage, if the workspace has it.

    <ws>/inputs/dialogue_window.json is an optional content contract: the voice stage
    measures the spoken extent of each TTS line (trailing silence is not performance)
    and the timeline then follows the performed content instead of WAV padding. It is
    only accepted for the lines it explicitly covers; missing/invalid data falls back
    to the raw WAV duration so a broken measurement can never shorten a dialogue.
    """
    path = Path(ws) / "inputs" / "dialogue_window.json"
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("schema") != DIALOGUE_WINDOW_SCHEMA:
        return {}
    rows = payload.get("lines")
    if not isinstance(rows, list):
        return {}
    windows: dict[int, int] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        speech = row.get("speech_ms")
        raw = row.get("raw_ms")
        if isinstance(speech, bool) or not isinstance(speech, int) or speech <= 0:
            continue
        if isinstance(raw, int) and not isinstance(raw, bool) and 0 < raw < speech:
            continue
        windows[index] = speech
    return windows


def _planned_shot_frames(ws: Path, num_shots: int, fps: int) -> dict[int, int]:
    """Content-derived per-shot base frames from the validated director plan."""
    path = Path(ws) / "inputs" / "director_plan.json"
    if not path.is_file():
        return {}
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    shots = plan.get("shots") if isinstance(plan, dict) else None
    if not isinstance(shots, list):
        return {}
    planned: dict[int, int] = {}
    for index, shot in enumerate(shots, start=1):
        if index > num_shots:
            break
        duration = shot.get("duration_ms") if isinstance(shot, dict) else None
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            continue
        planned[index] = -(-duration * fps // 1000)  # ceil to a whole frame
    return planned


def _default_audio_prep(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    ws = Path(job["workspace_dir"])
    inputs = ws / "inputs"
    if (inputs / "timeline.json").is_file():
        return {"reused_timeline": True}

    req_file = inputs / "story_request.json"
    spec = json.loads((req_file if req_file.is_file() else inputs / "story_spec.json").read_text(encoding="utf-8"))
    dialogue = spec.get("recipe", {}).get("dialogue") if "recipe" in spec else spec.get("dialogue", [])

    if spec.get("mode") == "custom_story" and any(
        str(c.get("text") or "").strip() and not (inputs / "dialogue" / f"line-{i:04d}.wav").is_file()
        for i, c in enumerate(dialogue)
    ):
        from production.local_voice_exec import synthesize_job_dialogue
        synthesize_job_dialogue(ws, data_dir)

    # Optional content windows measured by the voice stage: the timeline follows the
    # spoken performance, not the trailing silence the TTS model happens to pad with.
    windows = _dialogue_window_ms(ws)
    cues_by_shot: dict[int, list[int]] = {}
    wav_durs: dict[int, int] = {}
    speech_durs: dict[int, int] = {}
    for i, cue in enumerate(dialogue):
        w = inputs / "dialogue" / f"line-{i:04d}.wav"
        if w.is_file():
            with wave.open(str(w), "rb") as wf:
                raw_ms = round(wf.getnframes() * 1000 / wf.getframerate())
        else:
            raw_ms = 2000
        wav_durs[i] = raw_ms
        speech = windows.get(i)
        speech_durs[i] = speech if isinstance(speech, int) and 0 < speech <= raw_ms else raw_ms
        sh = int(cue["shot"])
        cues_by_shot.setdefault(sh, []).append(speech_durs[i])

    wav_ms_by_shot: dict[int, int] = {}
    for sh, durs in cues_by_shot.items():
        # 250ms lead-in + sum of spoken cue durations + 250ms inter-cue gaps
        # + 250ms tail margin (the AUDIO_PREP rhythm contract)
        wav_ms_by_shot[sh] = 250 + sum(durs) + 250 * max(0, len(durs) - 1) + 250

    num_shots = _num_shots(ws)
    fps = 24
    voice_frames = compute_retimed_shot_frames(wav_ms_by_shot, num_shots=num_shots,
                                               base_frames=90, pad_ms=0)
    # Content-derived plan durations raise a shot's base; the dialogue window is
    # still a hard floor, so a longer plan never truncates a WAV and a longer
    # performance never gets cut by a shorter plan.
    planned_frames = _planned_shot_frames(ws, num_shots, fps)
    # Director-locked timeline: the plan is authoritative.  Voice must fit the
    # planned window; never extend the shot to follow the measured WAV.
    shot_frames: dict[str, int] = {}
    for _n in range(1, num_shots + 1):
        _planned = int(planned_frames.get(_n, 0) or 0) or 90
        _voice_needed = math.ceil(((int(wav_ms_by_shot.get(_n, 0) or 0)) / 1000.0) * fps) if wav_ms_by_shot.get(_n) else 0
        if _voice_needed > _planned:
            raise AutoStageError("AUDIO_WINDOW_OVER_PLAN",
                                 f"shot {_n} voice needs {_voice_needed} frames but director locked {_planned}")
        shot_frames[str(_n)] = _planned
    shot_starts_ms: dict[int, int] = {}
    shot_ends_ms: dict[int, int] = {}
    cur = 0
    for n in range(1, num_shots + 1):
        shot_starts_ms[n] = cur
        cur += round(shot_frames[str(n)] * 1000 / 24.0)
        shot_ends_ms[n] = cur

    cues_out = []
    shot_cursor_ms: dict[int, int] = {}
    for i, cue in enumerate(dialogue):
        sh = int(cue["shot"])
        s_ms = shot_starts_ms[sh] + 250 if sh not in shot_cursor_ms else shot_cursor_ms[sh] + 250
        e_ms = s_ms + speech_durs[i]
        if e_ms > shot_ends_ms[sh]:
            raise AutoStageError("ASSET_QA_FAILED", f"Cue {i} ({s_ms}-{e_ms}ms) exceeds shot {sh} end ({shot_ends_ms[sh]}ms)")
        shot_cursor_ms[sh] = e_ms
        entry = {
            "index": i,
            "shot": int(cue["shot"]),
            "speaker": cue.get("speaker", "C01"),
            "start_ms": s_ms,
            "end_ms": e_ms,
            "wav_ms": wav_durs[i],
            "speech_ms": speech_durs[i],
            "text_zh_raw": cue.get("text", ""),
            "text_en": cue.get("text_en", ""),
        }
        if cue.get("text_zh_compact"):
            entry["text_zh_compact"] = cue["text_zh_compact"]
        cues_out.append(entry)

    total_frames = sum(shot_frames.values())
    shot_plan = {}
    for n in range(1, num_shots + 1):
        voice = int(voice_frames[str(n)])
        planned = int(planned_frames.get(n, 0) or 0)
        shot_plan[str(n)] = {
            "planned_frames": planned or None,
            "dialogue_frames": voice,
            "frames": int(shot_frames[str(n)]),
            "basis": "director-locked",
        }
    tl = {
        "shot_frames": shot_frames,
        "total_frames": total_frames,
        "total_dur_s": total_frames / 24.0,
        "cues": cues_out,
        "shot_plan": shot_plan,
    }
    fence = job.get("_artifact_fence")
    if fence is not None:
        fence.assert_writable("AUDIO_PREP:timeline", "AUDIO_PREP", inputs / "timeline.json")
    (inputs / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")
    if fence is not None:
        fence.record_file("AUDIO_PREP:timeline", "AUDIO_PREP", inputs / "timeline.json",
                          kind="timeline", slot="timeline")
    return {"reused_timeline": False, "total_frames": total_frames}


def _default_subtitles(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    ws = Path(job["workspace_dir"])
    tl = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    cache = ws / "inputs" / "subtitles.json"
    existed = cache.is_file()
    cues = tl.get("cues", [])
    fence = job.get("_artifact_fence")
    if (
        not existed
        and cues
        and all(validate_subtitle_cue(str(c.get("text_zh_compact", "")), str(c.get("text_en", "")))[0] for c in cues)
    ):
        if fence is not None:
            fence.assert_writable("SUBTITLES:subtitles", "SUBTITLES", cache)
        subs = [{"zh": str(c["text_zh_compact"]).strip(), "en": str(c["text_en"]).strip()} for c in cues]
        cache.write_text(json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8")
        if fence is not None:
            fence.record_file("SUBTITLES:subtitles", "SUBTITLES", cache,
                              kind="subtitles", slot="subtitles")
        return {"reused_subtitles": False, "count": len(subs)}
    if not existed and fence is not None:
        fence.assert_writable("SUBTITLES:subtitles", "SUBTITLES", cache)
    subs = generate_subtitles(cues, cache_path=cache)
    if fence is not None:
        fence.record_file("SUBTITLES:subtitles", "SUBTITLES", cache,
                          kind="subtitles", slot="subtitles")
    return {"reused_subtitles": existed, "count": len(subs)}


def _assemble_picture(ws: Path, tl: dict[str, Any], tmp: Path, num_shots: int) -> Path:
    """Normalise and concatenate the verified clips into the programme picture."""
    from production import assemble_comfy
    norm_clips = []
    for n in range(1, num_shots + 1):
        frames = int(tl["shot_frames"][str(n)])
        src = ws / "clips" / f"shot-{n:02d}.mp4"
        if not src.is_file():
            raise AutoStageError("ASSET_QA_FAILED", f"Missing clip: {src}")
        dst = tmp / f"norm-{n:02d}.mp4"
        subprocess.run([
            str(FFMPEG_DEFAULT), "-v", "error", "-y", "-i", str(src),
            "-vf", f"trim=start_frame=0:end_frame={frames},setpts=PTS-STARTPTS,scale=1080:1920:flags=lanczos,setsar=1,fps=24,format=yuv420p",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            *assemble_comfy.delivery_encode_color_args(), str(dst),
        ], check=True, timeout=180)
        norm_clips.append(dst)

    concat_txt = tmp / "concat.txt"
    concat_txt.write_text("".join(f"file '{p.name}'\n" for p in norm_clips), encoding="utf-8")
    joined = tmp / "joined.mp4"
    subprocess.run([str(FFMPEG_DEFAULT), "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt.name, "-c", "copy", joined.name], cwd=tmp, check=True, timeout=120)
    return joined


def _shot_bounds_ms(tl: dict[str, Any], num_shots: int) -> dict[int, tuple[int, int]]:
    """Cumulative (start, end) milliseconds of every shot in the final timeline."""
    shot_bounds: dict[int, tuple[int, int]] = {}
    cur_bound = 0
    for n in range(1, num_shots + 1):
        s_b = cur_bound
        cur_bound += round(int(tl["shot_frames"][str(n)]) * 1000 / 24.0)
        shot_bounds[n] = (s_b, cur_bound)
    return shot_bounds


def _require_cues_inside_shots(cues_meta: list[dict[str, Any]],
                               shot_bounds: dict[int, tuple[int, int]]) -> None:
    for c in cues_meta:
        sh = int(c["shot"])
        lo, hi = shot_bounds[sh]
        if int(c["start_ms"]) < lo or int(c["end_ms"]) > hi:
            raise AutoStageError(
                "ASSET_QA_FAILED",
                f"Dialogue cue {c['index']} ({c['start_ms']}-{c['end_ms']}ms) crosses shot {sh} boundary ({lo}-{hi}ms)",
            )


def _assemble_soundtrack(ws: Path, tl: dict[str, Any], tmp: Path, num_shots: int) -> Path:
    """Dialogue-only soundtrack: the legacy command list, byte for byte.

    With no music bed the pipeline keeps this path unchanged, including the optional
    inputs/bgm.wav branch (looped, fixed -10 dB, no ducking).  The music-bed mix lives in
    assemble_music_bed and production.series_music.
    """
    from production import assemble_comfy
    bgm = ws / "inputs" / "bgm.wav"
    cues_meta = tl["cues"]
    total_frames = int(tl["total_frames"])
    total_dur = total_frames / 24.0
    _require_cues_inside_shots(cues_meta, _shot_bounds_ms(tl, num_shots))
    if bgm.is_file():
        inputs = ["-stream_loop", "-1", "-i", str(bgm)]
        filters = [f"[0:a]atrim=0:{total_dur:.6f},aresample=48000,aformat=channel_layouts=mono,volume=-10dB[bgm]"]
        mix_labels = ["[bgm]"]
    else:
        inputs = ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono:d={total_dur:.6f}"]
        filters = ["[0:a]aresample=48000,aformat=channel_layouts=mono[bgm]"]
        mix_labels = ["[bgm]"]

    for c in cues_meta:
        w = ws / "inputs" / "dialogue" / f"line-{c['index']:04d}.wav"
        if w.is_file():
            inputs.extend(["-i", str(w)])
            in_idx = len(mix_labels)
            lbl = f"[d{c['index']}]"
            filters.append(f"[{in_idx}:a]aresample=48000,aformat=channel_layouts=mono,adelay={c['start_ms']}|{c['start_ms']}{lbl}")
            mix_labels.append(lbl)

    filters.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,"
        f"{assemble_comfy.LOUDNORM_FILTER},aresample=48000,aformat=channel_layouts=mono,"
        f"asetpts=PTS-STARTPTS,apad=whole_len={total_frames * 2000},"
        f"atrim=start_sample=0:end_sample={total_frames * 2000},asetpts=PTS-STARTPTS[aout]"
    )
    norm_wav = tmp / "soundtrack-loudnorm.wav"
    subprocess.run([str(FFMPEG_DEFAULT), "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filters), "-map", "[aout]", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1", str(norm_wav)], check=True, timeout=120)
    return norm_wav


def _assemble_master(job: dict[str, Any], ws: Path, tl: dict[str, Any],
                     subs: list[dict[str, Any]], tmp: Path, joined: Path,
                     norm_wav: Path) -> dict[str, Any]:
    """Burn bilingual subtitles, encode the final master and materialise the fence."""
    from production import assemble_comfy
    cues_meta = tl["cues"]
    ass_cues = [{"start_ms": c["start_ms"], "end_ms": c["end_ms"], "zh": subs[i]["zh"], "en": subs[i]["en"]} for i, c in enumerate(cues_meta)]
    ass_path = ws / "delivery" / f"{job['job_id']}.ass"
    assemble_comfy.build_bilingual_ass(ass_cues, ass_path)
    (tmp / ass_path.name).write_text(ass_path.read_text(encoding="utf-8"), encoding="utf-8")

    final_mp4 = ws / "delivery" / f"{job['job_id']}.mp4"
    fence = job.get("_artifact_fence")
    if fence is not None:
        # Fail before the long encode when the human pinned the delivery artifact.
        fence.assert_writable("ASSEMBLE:delivery", "ASSEMBLE", final_mp4)
        staged_final = tmp / f"{job['job_id']}.fence.mp4"
    else:
        staged_final = final_mp4
    subprocess.run([
        str(FFMPEG_DEFAULT), "-v", "error", "-y", "-i", joined.name, "-i", norm_wav.name,
        "-map", "0:v:0", "-map", "1:a:0", "-vf", f"ass={ass_path.name}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        *assemble_comfy.delivery_encode_color_args(),
        "-video_track_timescale", "24000", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "1",
        "-movflags", "+faststart", str(staged_final),
    ], cwd=tmp, check=True, timeout=180)
    if fence is not None:
        fence.materialize("ASSEMBLE", [{
            "artifact_id": "ASSEMBLE:delivery", "slot": "delivery", "kind": "delivery",
            "source": staged_final, "destination": final_mp4,
        }])
    return {"output_mp4": str(final_mp4)}


def _default_assemble(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    ws = Path(job["workspace_dir"])
    tl = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    subs = json.loads((ws / "inputs" / "subtitles.json").read_text(encoding="utf-8"))
    tmp = ws / "delivery" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    num_shots = _num_shots(ws, tl)
    joined = _assemble_picture(ws, tl, tmp, num_shots)
    norm_wav = _assemble_soundtrack(ws, tl, tmp, num_shots)
    return _assemble_master(job, ws, tl, subs, tmp, joined, norm_wav)


def assemble_music_bed(job: dict[str, Any], data_dir: Path,
                       music: dict[str, Any]) -> dict[str, Any]:
    """ASSEMBLE with a music bed: same picture/master path, ducked music premix.

    Opt-in only: without a music bed the stage machine still calls _default_assemble,
    whose command list and bytes are unchanged.  This function reuses the same picture
    normalisation and final master encode, replacing only the dialogue-only soundtrack
    with production.series_music's deterministic music+voice filter graph (voice-keyed
    sidechain ducking plus the existing delivery loudnorm).
    """
    from production import series_music
    ws = Path(job["workspace_dir"])
    tl = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    subs = json.loads((ws / "inputs" / "subtitles.json").read_text(encoding="utf-8"))
    tmp = ws / "delivery" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    if (ws / "inputs" / "bgm.wav").is_file():
        raise AutoStageError(
            "ASSET_QA_FAILED",
            "inputs/bgm.wav is the legacy fixed-level bed; remove it to use the music-bed mix")
    num_shots = _num_shots(ws, tl)
    joined = _assemble_picture(ws, tl, tmp, num_shots)
    cues_meta = tl["cues"]
    _require_cues_inside_shots(cues_meta, _shot_bounds_ms(tl, num_shots))
    render = series_music.render_soundtrack(
        workspace=ws, timeline=tl, cues=cues_meta,
        bed_path=Path(music["staged_bed_path"]), music_gain_db=float(music["gain_db"]),
        out_path=tmp / "soundtrack-music-loudnorm.wav")
    result = _assemble_master(job, ws, tl, subs, tmp, joined,
                              Path(render["premix"]["path"]))
    return {**result, "music_mix": render}


def _default_qc(job: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    from production import assemble_comfy, review_video_qc
    review_video_qc.BIN = FFMPEG_DEFAULT.parent
    ws = Path(job["workspace_dir"])
    tl = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    frames = int(tl["total_frames"])
    final_mp4 = Path(job.get("output_mp4") or (ws / "delivery" / f"{job['job_id']}.mp4"))
    evidence = review_video_qc.delivery_evidence(final_mp4, frames=frames, fps=24)
    verdict = review_video_qc.verify_delivery(
        final_mp4, frames=frames, fps=24, evidence=evidence,
        expect_color=assemble_comfy.delivery_color_enabled())
    if not verdict["ok"]:
        failed = [check["id"] for check in verdict["checks"] if check["status"] != "PASS"]
        raise AutoStageError("ASSET_QA_FAILED",
                             f"Delivery verdict rejected the master: {', '.join(failed)}")
    receipt = {
        "schema": review_video_qc.DELIVERY_RECEIPT_SCHEMA,
        "job_id": job["job_id"],
        "final_mp4": str(final_mp4),
        "sha256": evidence["sha256"],
        "bytes": evidence["bytes"],
        "decode_exit_code": 0,
        "video_qc": {"black_intervals_ms": evidence["black"],
                     "quiet_intervals_ms": evidence["quiet"],
                     "suspected_freeze_intervals_ms": evidence["freeze"]},
        "verdict": verdict,
    }
    (ws / "delivery" / "delivery-receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"output_mp4": str(final_mp4), "output_sha256": evidence["sha256"],
            "delivery_verdict": verdict}


def verify_completed_delivery(data_dir: Path, job_id: str) -> dict[str, Any]:
    """Fail closed unless a COMPLETED job's delivery receipt still matches a fresh verdict.

    A COMPLETED row is a claim, not evidence: the delivered file is re-probed and fully
    decoded, and the receipt is required to carry (or, for a legacy receipt, match) the
    same measurements. Missing, corrupt or drifted delivery evidence raises instead of
    returning the row, so a resumed/reloaded job can never silently pass on trust.
    """
    job = get_job(data_dir, job_id)
    if job is None:
        raise KeyError(job_id)
    if job["status"] != "COMPLETED":
        raise AutoStageError("DELIVERY_RECEIPT_MISSING",
                             f"Job {job_id} is {job['status']}, not COMPLETED")
    from production import review_video_qc
    review_video_qc.BIN = FFMPEG_DEFAULT.parent
    ws = Path(job["workspace_dir"])
    try:
        frames = int(json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))["total_frames"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AutoStageError("DELIVERY_VERDICT_MISMATCH",
                             f"Completed job {job_id} has no readable timeline evidence: {exc}") from exc
    final_mp4 = Path(job.get("output_mp4") or (ws / "delivery" / f"{job_id}.mp4"))
    receipt_path = ws / "delivery" / "delivery-receipt.json"
    if not final_mp4.is_file():
        raise AutoStageError("DELIVERY_VERDICT_MISMATCH",
                             f"Completed job {job_id} has no delivered master: {final_mp4}")
    if not receipt_path.is_file():
        raise AutoStageError("DELIVERY_RECEIPT_MISSING",
                             f"Completed job {job_id} has no delivery receipt: {receipt_path}")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AutoStageError("DELIVERY_VERDICT_MISMATCH",
                             f"Delivery receipt cannot be read: {exc}") from exc
    try:
        evidence = review_video_qc.delivery_evidence(final_mp4, frames=frames, fps=24)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise AutoStageError("DELIVERY_VERDICT_MISMATCH",
                             f"Delivered master failed re-validation: {exc}") from exc
    problems = review_video_qc.delivery_receipt_problems(receipt, evidence)
    if job.get("output_sha256") and job["output_sha256"] != evidence["sha256"]:
        problems.append("job output_sha256 differs from the delivered master")
    if problems:
        raise AutoStageError("DELIVERY_VERDICT_MISMATCH",
                             "Delivery receipt does not match the delivered master: "
                             + "; ".join(problems[:6]))
    return job


# ---------------------------------------------------------------------------
# Opt-in adaptive glue (all default OFF; unset flags keep the exact prior behaviour)
# ---------------------------------------------------------------------------
ADAPTIVE_MODEL_PLAN_ENV = "LS5_ADAPTIVE_MODEL_PLAN"
CONSISTENCY_GATE_ENV = "LS5_CONSISTENCY_GATE"
ADAPTIVE_STAGE_KINDS = {"KEYFRAMES": "image", "CLIPS": "video"}
_BUCKET_COMPLEXITY = {"low": "simple", "medium": "standard", "high": "hard"}


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _adaptive_model_plan(job: dict[str, Any], data_dir: Path, stage: str) -> dict[str, Any] | None:
    """G1: difficulty -> model plan for KEYFRAMES/CLIPS, or None (flag off / no evidence).

    Evidence comes only from the job's stage_routing ("adaptive" plus an optional
    "model_profiles" pin, both validated by provider_hub.validate_stage_routing). The
    complexity score and route come from adaptive_router.evaluate_and_route, the winner
    from model_profiles.select_model, whose hard quality floor is never relaxed. The plan
    is advisory: nothing here switches a stage to a paid provider.
    """
    if stage not in ADAPTIVE_STAGE_KINDS or not _env_flag(ADAPTIVE_MODEL_PLAN_ENV):
        return None
    routing = job.get("stage_routing") if isinstance(job.get("stage_routing"), dict) else {}
    adaptive = routing.get("adaptive")
    if not isinstance(adaptive, dict) or not isinstance(adaptive.get("candidates"), dict):
        return None
    candidates = adaptive["candidates"].get(stage)
    if not isinstance(candidates, list) or not candidates:
        return None
    from production import adaptive_router, model_profiles

    scene = dict(adaptive.get("scene") or {})
    scene.setdefault("scene_type", f"auto_{stage.lower()}")
    pins = routing.get("model_profiles") if isinstance(routing.get("model_profiles"), dict) else {}
    pinned = pins.get(stage)
    try:
        route = adaptive_router.evaluate_and_route(data_dir, scene)
        score = int(route["complexity_score"])
        complexity = str(adaptive.get("complexity") or _BUCKET_COMPLEXITY[adaptive_router._complexity_bucket(score)])
        pool = [c for c in candidates if not pinned or (isinstance(c, dict) and c.get("id") == pinned)]
        task: dict[str, Any] = {"kind": ADAPTIVE_STAGE_KINDS[stage], "complexity": complexity,
                                "loaded": list(adaptive.get("loaded") or [])}
        if adaptive.get("quality_min") is not None:
            task["quality_min"] = adaptive["quality_min"]
        if adaptive.get("capability"):
            task["capability"] = adaptive["capability"]
        selection = model_profiles.select_model(task, pool, adaptive.get("hardware") or {}, adaptive.get("policy"))
    except (ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        return {"stage": stage, "model": None, "pinned": pinned, "error": str(exc)[:300], "applied": False}
    chosen = next((c for c in pool if isinstance(c, dict) and c.get("id") == selection["model"]), None)
    return {
        "stage": stage,
        "model": selection["model"],
        "pinned": pinned,
        "complexity": complexity,
        "complexity_score": score,
        "scene_type": scene["scene_type"],
        "route": route["route"],
        "route_reason": route["reason"],
        "selected_quality": float(chosen.get("quality", 0.0)) if chosen else None,
        "selected_load_s": float(chosen.get("load_s", 0.0)) if chosen else None,
        "reasons": selection["reasons"],
        "scores": selection["scores"],
        # No winner (nothing clears the hard floor) => the stage runs exactly as today.
        "applied": selection["model"] is not None,
    }


def _record_stage_experience(data_dir: Path, job_id: str, plan: dict[str, Any] | None, *,
                             ok: bool, duration_s: float, attempts: int, error: str = "") -> None:
    """G1: persist the measured stage outcome in generation_experience_v1 (no new table)."""
    if not plan or plan.get("complexity_score") is None:
        return
    from production import adaptive_router
    try:
        adaptive_router.record_experience(
            data_dir,
            scene_type=str(plan["scene_type"]),
            complexity_score=int(plan["complexity_score"]),
            platform=str(plan.get("route") or "LOCAL"),
            route_reason=str(plan.get("route_reason") or ""),
            model_name=str(plan.get("model") or ""),
            qc_passed=ok,
            params={"job_id": job_id, "stage": plan["stage"], "complexity": plan.get("complexity"),
                    "quality": plan.get("selected_quality"), "success": ok,
                    "load_s": plan.get("selected_load_s"), "attempts": attempts, "error": error[:300]},
            cost_units=0.0,
            duration_s=round(duration_s, 3),
        )
    except (sqlite3.Error, OSError, ValueError):
        pass


def _clip_edge_images(clip: Path, last_index: int) -> tuple[Any, Any]:
    """First and last used frame of one clip, decoded through the continuity module."""
    from production import continuity
    continuity.BIN = FFMPEG_DEFAULT.parent
    frames = continuity.extract_frames(clip, [0, last_index])
    return frames[0], frames[last_index]


def _measure_consistency(ws: Path, shots: list[int]) -> dict[str, Any]:
    """G3: keyframe adherence per shot plus cut continuity between adjacent measured shots."""
    from production import continuity

    tl_path = ws / "inputs" / "timeline.json"
    shot_frames = json.loads(tl_path.read_text(encoding="utf-8")).get("shot_frames", {}) if tl_path.is_file() else {}
    keyframes: dict[int, dict[str, bytes]] = {}
    previews: dict[int, dict[str, Any]] = {}
    unmeasured: list[int] = []
    for n in shots:
        start = ws / "keyframes" / f"shot-{n:02d}-start.png"
        end = ws / "keyframes" / f"shot-{n:02d}-end.png"
        clip = ws / "clips" / f"shot-{n:02d}.mp4"
        if not start.is_file() or not clip.is_file():
            continue
        last = max(0, int(shot_frames.get(str(n), 1)) - 1)
        try:
            first_img, last_img = _clip_edge_images(clip, last)
        except Exception:
            unmeasured.append(n)
            continue
        has_end = end.is_file()
        # Without an adopted end keyframe the tail is marked non-comparable, so only the
        # opening frame is judged against the start keyframe.
        keyframes[n] = {"start": start.read_bytes(), "end": (end if has_end else start).read_bytes()}
        previews[n] = {"first": first_img, "last": last_img, "preview_frames": [0, last],
                       "source_gaps": [0, 0 if has_end else continuity.EDGE_TOLERANCE + 1]}
    adherence = continuity.keyframe_adherence(keyframes, previews)
    measured = sorted(previews)
    edges = [{"shot": n, "preview_frames": [2 * i, 2 * i + 1], "timeline_frames": previews[n]["preview_frames"]}
             for i, n in enumerate(measured)]
    frames: dict[int, Any] = {}
    for i, n in enumerate(measured):
        frames[2 * i], frames[2 * i + 1] = previews[n]["first"], previews[n]["last"]
    cuts = continuity.cut_continuity(None, edges, frames=frames) if len(edges) > 1 else []
    suspects = sorted(item["shot"] for item in adherence if item["start"]["suspect"] or item["end"]["suspect"])
    slim = [{"shot": item["shot"],
             "start": {k: item["start"][k] for k in ("suspect", "reasons", "layout_correlation", "luma_delta")},
             "end": {k: item["end"][k] for k in ("suspect", "reasons", "comparable")}} for item in adherence]
    return {"adherence": slim, "cut_suspects": [c["cut"] for c in cuts if c["suspect"]],
            "suspects": suspects, "unmeasured": unmeasured}


def _consistency_gate(job: dict[str, Any], data_dir: Path,
                      regenerate: Callable[[dict[str, Any], Path], Any] | None) -> dict[str, Any] | None:
    """G3: measure clips against their keyframes; repair only the drifting slots, once.

    Non-blocking by design (continuity never approves or rejects a take): unresolved
    drift is recorded as an incident and surfaced in artifacts for human review. Repair
    goes through issue_knowledge_base.attempt_l0_repair(REGENERATE_SLOT), so the existing
    circuit breaker and the per-slot attempt budget apply; regeneration reuses the core
    per-slot skip+submit loop, which re-renders only slots without a valid file.
    """
    if not _env_flag(CONSISTENCY_GATE_ENV):
        return None
    ws = Path(job["workspace_dir"])
    report = _measure_consistency(ws, list(range(1, _num_shots(ws) + 1)))
    gate: dict[str, Any] = {"status": "PASS", "initial": report}
    if not report["suspects"]:
        return gate
    # A human lock/adoption wins over the self-repair heuristic: never quarantine or
    # re-render a pinned take, only report the drift.
    fence = job.get("_artifact_fence")
    locked = fence.locked_artifact_ids("CLIPS") if fence is not None else set()
    suspects = [n for n in report["suspects"] if f"CLIPS:shot-{n:02d}" not in locked]
    skipped = [n for n in report["suspects"] if f"CLIPS:shot-{n:02d}" in locked]
    if skipped:
        gate["skipped_locked"] = [f"CLIPS:shot-{n:02d}" for n in skipped]
    if not suspects:
        gate["status"] = "REPORTED"
        gate["repair"] = {"repaired": False, "detail": "human-locked clips are never regenerated"}
        return gate
    from production.issue_knowledge_base import attempt_l0_repair, record_incident

    code = (classify_failure("ASSET_QA_FAILED") or {}).get("code", "F-ASSET-QA")
    slots = [f"clip-{n:02d}" for n in suspects]
    record_incident(
        data_dir, job_id=job["job_id"], stage="CLIPS", failure_code=code,
        error_message=f"Consistency drift against keyframes: {slots}",
        context={"gate": CONSISTENCY_GATE_ENV, "suspects": suspects, "adherence": report["adherence"]},
        repair_action="REGENERATE_SLOT",
    )
    if regenerate is None:
        gate.update(status="REPORTED", repair={"repaired": False, "detail": "regeneration unavailable"})
        return gate
    repair = attempt_l0_repair(data_dir, job["job_id"],
                               {"repair_action": "REGENERATE_SLOT", "failure_code": code, "slots": slots})
    gate["repair"] = repair
    if not repair.get("repaired"):
        gate["status"] = "UNRESOLVED"
        return gate
    try:
        regenerate(job, data_dir)
    except Exception as exc:
        gate["regenerate_error"] = str(exc)[:300]
    # Never leave a slot empty: a failed regeneration restores the quarantined take.
    for slot, moved in (repair.get("quarantined") or {}).items():
        target = ws / "clips" / f"shot-{slot[len('clip-'):]}.mp4"
        if not target.is_file() and Path(moved).is_file():
            shutil.copy2(moved, target)
            gate.setdefault("restored", []).append(slot)
    after = _measure_consistency(ws, suspects)
    gate["after"] = after
    gate["status"] = "REPAIRED" if not after["suspects"] and not gate.get("restored") else "UNRESOLVED"
    return gate


def _publish_conflicts(fence: "_ArtifactFence", artifacts: dict[str, Any],
                       conflicts: list[dict[str, Any]]) -> None:
    """Surface preserved artifact conflicts on the job and in the control plane (A3)."""
    if not conflicts:
        return
    published = artifacts.setdefault("artifact_conflicts", [])
    published.extend(conflicts)
    del published[:-MAX_ARTIFACT_CONFLICTS]
    fence.record_conflicts(conflicts)


def _honor_control(data_dir: Path, job_id: str, token: str, fence: "_ArtifactFence",
                   stage: str, control: dict[str, Any]) -> dict[str, Any] | None:
    """Apply a pending pause/cancel at a stage boundary (never mid-stage, A2).

    The acknowledgement is a CAS write on (job_revision, runner_token,
    control_revision): if a human acted again or another runner took over, this runner
    is stale and raises ArtifactConflict instead of overwriting the newer decision.
    The persisted stage is the next stage to run, so resume continues from there
    without re-running the stage that already completed.
    """
    pause = control.get("pause_requested")
    cancel = control.get("cancel_requested")
    if not isinstance(pause, dict) and not isinstance(cancel, dict):
        return None
    target = "CANCELLED" if isinstance(cancel, dict) else "PAUSED"
    request = cancel if isinstance(cancel, dict) else pause
    now = _now_iso()
    acknowledged = dict(control)
    acknowledged["pause_requested"] = None
    acknowledged["cancel_requested"] = None
    acknowledged["last_transition"] = {
        "from": "RUNNING", "to": target, "at": now, "stage": stage, "by": "runner",
        "boundary": "stage_boundary", "reason": str(request.get("reason") or "")[:CONTROL_REQUEST_REASON_MAX],
    }
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute(
                "UPDATE auto_jobs_v1 SET status=?, stage=?, runner_token=NULL, lease_until=NULL, "
                "control_json=?, control_revision=control_revision+1, job_revision=job_revision+1, "
                "updated_at=? "
                "WHERE job_id=? AND runner_token=? AND job_revision=? AND control_revision=?",
                (target, stage, _dump_control(acknowledged), now, job_id, token,
                 fence.revision, int(control.get("revision") or 0)),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ArtifactConflict(
                    "ARTIFACT_CONFLICT",
                    f"任務 {job_id} 的暫停/取消決定已由其他寫入者更新，拒絕陳舊 runner 覆寫。",
                )
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    fence.revision += 1
    return get_job(data_dir, job_id)


def run_job(
    data_dir: Path,
    job_id: str,
    *,
    executors: dict[str, Callable[[dict[str, Any], Path], dict[str, Any]]] | None = None,
    formal_db_path: Path = FORMAL_DB_DEFAULT,
    allow_resume_running: bool = False,
) -> dict[str, Any]:
    """Execute or resume a single production job under an exclusive execution lease."""
    job = get_job(data_dir, job_id)
    if job is None:
        raise KeyError(job_id)
    if job["status"] == "STAGING":
        raise AutoStageError("COMFY_SUBMIT_REJECTED", "Job is still STAGING and not ready to run")
    if job["status"] == "COMPLETED":
        # A completed row is a claim: re-derive the delivery verdict and fail closed.
        return verify_completed_delivery(data_dir, job_id)
    if job["status"] in ("PAUSED", "CANCELLED"):
        return job

    if job.get("source_work_id") and formal_db_path.is_file():
        try:
            _, _, req_sha, _ = _verify_queue_work_released(formal_db_path, str(job["source_work_id"]))
            expected_sha = job.get("source_request_sha256")
            if expected_sha and expected_sha != req_sha:
                raise ValueError("Source queue request hash drifted from imported release")
        except (ValueError, sqlite3.Error) as exc:
            raise AutoStageError("COMFY_SUBMIT_REJECTED", f"Source release verification failed: {exc}") from exc

    token = _claim_job(data_dir, job_id, allow_resume_running=allow_resume_running)
    if token is None:
        return get_job(data_dir, job_id)  # type: ignore[return-value]
    with _lease_heartbeat(data_dir, job_id, token):
        try:
            return _execute_claimed_job(data_dir, job_id, token, executors=executors)
        except ArtifactConflict:
            # A stale runner must not abort the whole batch: surface the row the current
            # owner (or no one) has instead of overwriting anything.
            return get_job(data_dir, job_id)  # type: ignore[return-value]
        finally:
            _release_job_lease(data_dir, job_id, token)


def _execute_claimed_job(
    data_dir: Path,
    job_id: str,
    token: str,
    *,
    executors: dict[str, Callable[[dict[str, Any], Path], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run the stage machine for a job this process just claimed."""
    contracts = load_contracts()
    max_retries = int(contracts["retry_policy"]["max_stage_retries"])
    from production.comfy_local_exec import ensure_clips, ensure_keyframes

    stage_fns: dict[str, Callable[[dict[str, Any], Path], dict[str, Any]]] = {
        "AUDIO_PREP": _default_audio_prep,
        "SUBTITLES": _default_subtitles,
        "KEYFRAMES": _plugin_capable("KEYFRAMES", ensure_keyframes),
        "CLIPS": _plugin_capable("CLIPS", ensure_clips),
        "ASSEMBLE": _default_assemble,
        "QC": _default_qc,
    }
    if executors:
        stage_fns.update(executors)

    job = get_job(data_dir, job_id)
    assert job is not None
    artifacts = dict(job.get("artifacts") or {})
    fence = _ArtifactFence(data_dir, job_id, token, int(job.get("job_revision") or 0))

    def update_job(**fields: Any) -> None:
        fence.revision = _update_job(data_dir, job_id, token=token,
                                     expected_revision=fence.revision, **fields)

    try:
        from production.issue_knowledge_base import run_production_preflight
        pf = run_production_preflight(data_dir, job_id)
        if pf.get("warnings"):
            artifacts["preflight_warnings"] = pf["warnings"]
        hard_paid = [b for b in pf.get("blockers", []) if b.get("code") == "F-DUP-SUBMIT"]
        if hard_paid:
            raise AutoStageError("COMFY_SUBMIT_REJECTED", hard_paid[0]["message"])
    except AutoStageError:
        raise
    except Exception:
        pass

    cur_idx = STAGE_INDEX.get(job["stage"], 0)
    for stage in STAGES[max(1, cur_idx):]:
        latest = get_job(data_dir, job_id)
        if latest is None:
            raise KeyError(job_id)
        control = latest.get("control") or _parse_control({})
        if stage == "DONE":
            extra: dict[str, Any] = {}
            if control["pause_requested"] or control["cancel_requested"]:
                # The last work stage already finished, so completion wins; acknowledge
                # the late request in the same CAS write instead of leaving it pending.
                control["pause_requested"] = None
                control["cancel_requested"] = None
                control["last_transition"] = {
                    "from": "RUNNING", "to": "COMPLETED", "at": _now_iso(), "stage": "DONE",
                    "by": "runner", "reason": "job_work_complete",
                }
                extra["control_json"] = _dump_control(control)
            update_job(
                status="COMPLETED",
                stage="DONE",
                artifacts=artifacts,
                output_mp4=artifacts.get("output_mp4") or job.get("output_mp4"),
                output_sha256=artifacts.get("output_sha256") or job.get("output_sha256"),
                **extra,
            )
            return get_job(data_dir, job_id)  # type: ignore[return-value]

        if latest["status"] == "PAUSED":
            return latest

        # A2: a recorded pause/cancel stops this runner at a stage boundary only; the
        # current stage always finishes and persists its artifacts first.
        decided = _honor_control(data_dir, job_id, token, fence, stage, control)
        if decided is not None:
            return decided

        update_job(stage=stage)
        # Per-stage lease refresh; the heartbeat thread covers a single long stage.
        if not _heartbeat(data_dir, job_id, token):
            raise AutoStageError("LEASE_HELD", f"Execution lease for {job_id} is no longer owned by this runner")
        # A human rejection moves the file aside so this stage regenerates it; the
        # original bytes stay in rejected-artifacts/ for review.
        fence.quarantine_rejected(stage)
        attempts = 0
        # G1 (LS5_ADAPTIVE_MODEL_PLAN): None unless the flag is on and the job carries evidence.
        plan = (_adaptive_model_plan(get_job(data_dir, job_id), data_dir, stage)  # type: ignore[arg-type]
                if _env_flag(ADAPTIVE_MODEL_PLAN_ENV) else None)
        if plan is not None:
            artifacts.setdefault("adaptive_plan", {})[stage] = plan
        stage_t0 = time.monotonic()
        while True:
            try:
                stage_job = get_job(data_dir, job_id)
                stage_job["_artifact_fence"] = fence  # type: ignore[index]
                if plan is not None:
                    stage_job["adaptive_plan"] = plan  # type: ignore[index]
                # Snapshot locked/adopted files first: a core stage writes them itself,
                # so an overwrite is kept as an unadopted candidate and the locked bytes
                # are restored instead of failing the whole job (A3).
                protected = fence.snapshot_protected(stage)
                try:
                    res = stage_fns[stage](stage_job, data_dir)  # type: ignore[arg-type]
                except Exception as exc:
                    _publish_conflicts(fence, artifacts,
                                       fence.preserve_conflicts(stage, protected))
                    if not (isinstance(exc, ArtifactConflict)
                            and exc.reason_code == "ARTIFACT_LOCKED"):
                        raise
                    # A human lock is a retained artifact, not a job failure: the locked
                    # content stays and the run continues with the remaining stages.
                    _publish_conflicts(fence, artifacts, [fence.locked_conflict(stage, exc)])
                    res = {}
                else:
                    _publish_conflicts(fence, artifacts,
                                       fence.preserve_conflicts(stage, protected))
                if res:
                    artifacts.update(res)
                if stage == "CLIPS" and _env_flag(CONSISTENCY_GATE_ENV):
                    # G3 (LS5_CONSISTENCY_GATE): per-slot repair uses the core per-slot loop.
                    protected = fence.snapshot_protected("CLIPS")
                    try:
                        gate = _consistency_gate(stage_job, data_dir,  # type: ignore[arg-type]
                                                 (executors or {}).get("CLIPS", ensure_clips))
                    except Exception as gate_exc:
                        gate = {"status": "ERROR", "error": str(gate_exc)[:300]}
                    finally:
                        _publish_conflicts(fence, artifacts,
                                           fence.preserve_conflicts("CLIPS", protected))
                    if gate is not None:
                        artifacts["consistency_gate"] = gate
                update_job(artifacts=artifacts, retries=0)
                fence.mark_stage_complete(stage)
                _record_stage_experience(data_dir, job_id, plan, ok=True,
                                         duration_s=time.monotonic() - stage_t0, attempts=attempts + 1)
                break
            except Exception as exc:
                reason = exc.reason_code if isinstance(exc, AutoStageError) else "COMFY_TIMEOUT"
                no_retry = (reason in ("COMFY_UNKNOWN", "COMFY_SUBMIT_REJECTED")
                            or reason in _ARTIFACT_NO_RETRY
                            or reason in _OUTPUT_CONTRACT_NO_RETRY)
                attempts += 1
                if not no_retry and attempts <= max_retries:
                    update_job(retries=attempts)
                    continue
                _record_stage_experience(data_dir, job_id, plan, ok=False, duration_s=time.monotonic() - stage_t0,
                                         attempts=attempts, error=str(exc))
                fc = (classify_failure(reason) or _ARTIFACT_FAILURE_TAXONOMY.get(reason)
                      or {"code": "F-TIMEOUT", "minimal_fix": "Inspect stage logs and retry."})
                try:
                    from production.issue_knowledge_base import record_incident
                    record_incident(
                        data_dir,
                        job_id=job_id,
                        stage=stage,
                        failure_code=fc["code"],
                        error_message=str(exc),
                        context={"retries": attempts, "reason": reason},
                    )
                except Exception:
                    pass
                update_job(
                    status="FAILED",
                    stage=stage,
                    retries=attempts,
                    failure_code=fc["code"],
                    failure_message=str(exc),
                    minimal_fix=fc["minimal_fix"],
                )
                return get_job(data_dir, job_id)  # type: ignore[return-value]

    return get_job(data_dir, job_id)  # type: ignore[return-value]


def run_all(
    data_dir: Path,
    *,
    executors: dict[str, Callable[[dict[str, Any], Path], dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Run QUEUED jobs and only ownerless/expired RUNNING jobs; a live runner is never reset."""
    results = []
    for job in list_jobs(data_dir):
        if job["status"] == "QUEUED" or (
            job["status"] == "RUNNING" and not _lease_live(job.get("lease_until"))
        ):
            results.append(
                run_job(
                    data_dir,
                    job["job_id"],
                    executors=executors,
                    allow_resume_running=(job["status"] == "RUNNING"),
                )
            )
        elif job["status"] == "RUNNING":
            results.append(job)  # surfaced untouched: a live runner still owns this row
    return results


def build_report(data_dir: Path) -> dict[str, Any]:
    jobs = list_jobs(data_dir)
    by_status: dict[str, int] = {}
    total_cost = 0.0
    for j in jobs:
        by_status[j["status"]] = by_status.get(j["status"], 0) + 1
        total_cost += float(j.get("cost_usd") or 0.0)
    return {
        "total_jobs": len(jobs),
        "by_status": by_status,
        "total_cost_usd": round(total_cost, 4),
        "coding_agent_tokens_used": 0,
        "jobs": jobs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Autonomous Production CLI (zero coding-agent tokens)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name in ("list", "run-all", "report"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, required=True)

    p_create = sub.add_parser("create")
    p_create.add_argument("--data-dir", type=Path, required=True)
    p_create.add_argument("--title", required=True)
    p_create.add_argument("--topic", default="")
    p_create.add_argument("--spec-file", type=Path, default=None)
    p_create.add_argument("--refs-dir", type=Path, default=None)
    p_create.add_argument("--bgm-file", type=Path, default=None)

    p_imp = sub.add_parser("import-queue")
    p_imp.add_argument("--data-dir", type=Path, required=True)
    p_imp.add_argument("--wid", required=True)
    p_imp.add_argument("--reuse-dir", type=Path, default=None)

    for name in ("status", "pause", "resume", "retry", "run", "cancel"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, required=True)
        p.add_argument("--job-id", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "create":
        spec_obj = json.loads(args.spec_file.read_text(encoding="utf-8")) if args.spec_file else None
        out: Any = create_job(
            args.data_dir, args.title, topic=args.topic, story_spec=spec_obj
        )
        ws_dir = Path(out["workspace_dir"])
        if args.refs_dir and args.refs_dir.is_dir():
            dst_refs = ws_dir / "inputs" / "references"
            dst_refs.mkdir(parents=True, exist_ok=True)
            for p in args.refs_dir.glob("*.png"):
                shutil.copy2(p, dst_refs / p.name)
        if args.bgm_file and args.bgm_file.is_file():
            shutil.copy2(args.bgm_file, ws_dir / "inputs" / "bgm.wav")
    elif args.cmd == "import-queue":
        out = import_queue_work(args.data_dir, args.wid, reuse_dir=args.reuse_dir)
    elif args.cmd == "list":
        out = {"jobs": list_jobs(args.data_dir)}
    elif args.cmd == "status":
        out = get_job(args.data_dir, args.job_id) or {"error": "NOT_FOUND"}
    elif args.cmd == "pause":
        out = pause_job(args.data_dir, args.job_id)
    elif args.cmd == "resume":
        out = resume_job(args.data_dir, args.job_id)
    elif args.cmd == "retry":
        out = retry_job(args.data_dir, args.job_id)
    elif args.cmd == "cancel":
        out = cancel_job(args.data_dir, args.job_id)
    elif args.cmd == "run":
        out = run_job(args.data_dir, args.job_id)
    elif args.cmd == "run-all":
        out = {"results": run_all(args.data_dir)}
    else:
        out = build_report(args.data_dir)

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
