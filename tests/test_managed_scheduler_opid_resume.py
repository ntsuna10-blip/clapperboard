"""Interrupted pre-production must resume by operation ID, never by recomputed title.

Red-first coverage for the two gaps Home reported in `production.managed_scheduler`:

1. The default planner derived the next title from the live job count, while
   `create_job` minted its own UUID. A crash between job creation and the receipt
   backfill could therefore compute a different title on the next tick and bypass
   the original placeholder.
2. Reconciliation matched same-title jobs by creation time, so it could claim an
   unrelated job, and a missing original was branded FAILED even though an absent
   row proves nothing about failure.

Every resume assertion below compares operation IDs; display titles only appear as
data, never as identity.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

import production.managed_scheduler as managed_scheduler
from production.auto_producer import _connect, _update_job, create_job, list_jobs
from production.managed_scheduler import (
    _ensure_tables,
    decide_next_action,
    plan_and_enqueue_channel_episode,
    reconcile_pending_channel_episode,
    save_schedule_config,
    upsert_channel_strategy,
)

TZ8 = timezone(timedelta(hours=8))
DAY = datetime(2026, 11, 25, 10, 0, tzinfo=TZ8)
CHANNEL = {
    "channel_id": "ch-opid",
    "channel_name": "企劃頻道",
    "positioning": "科普短劇",
    "style_preset": "科普解說",
}

# Literal contract value, kept here instead of importing the module constant so
# this file also collects against the pre-fix tree (red-first evidence).
RECONCILE_NOT_VISIBLE = "RECONCILE_ORIGINAL_NOT_VISIBLE"


class _SimulatedPowerLoss(BaseException):
    """Stand-in for process termination: `except Exception` must never swallow it."""


def _setup(data_dir: Path) -> None:
    save_schedule_config(data_dir, {"gemini_auto_script_enabled": True, "max_active_auto_goals": 2})
    upsert_channel_strategy(data_dir, dict(CHANNEL))


def _queue_rows(data_dir: Path) -> list[dict]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT * FROM gemini_preprod_queue_v1 ORDER BY created_at ASC, rowid ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def _insert_job(
    data_dir: Path,
    job_id: str,
    title: str,
    *,
    created_at: str | None = None,
    status: str = "QUEUED",
) -> None:
    """Insert an auto_jobs_v1 row with an explicit identity (the operation ID)."""
    workspace = data_dir / "jobs" / job_id
    workspace.mkdir(parents=True, exist_ok=True)
    now = created_at or datetime.now(timezone.utc).isoformat()
    with _connect(data_dir) as conn:
        conn.execute(
            """
            INSERT INTO auto_jobs_v1
            (job_id, title, status, stage, workspace_dir, created_at, updated_at)
            VALUES (?, ?, ?, 'INIT', ?, ?, ?)
            """,
            (job_id, title, status, str(workspace), now, now),
        )
        conn.commit()


def _insert_placeholder(
    data_dir: Path,
    task_id: str,
    *,
    state: str | None,
    title: str,
    topic: str,
    topic_hash: str | None = None,
    created_at: str = "2026-11-25T00:00:00+00:00",
) -> None:
    """Reproduce a durable placeholder written by an interrupted earlier attempt."""
    payload = {
        "operation_id": task_id,
        "plan": {"title": title, "topic": topic, "quota_bucket": "text"},
    }
    if state is not None:
        payload["state"] = state
    digest = topic_hash or sha256(f"{CHANNEL['channel_id']}:{title}:{topic}".encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        conn.execute(
            """
            INSERT INTO gemini_preprod_queue_v1
            (task_id, channel_id, priority, asset_kind, title, topic_hash, status, quota_bucket,
             output_job_id, output_json, created_at, updated_at)
            VALUES (?, ?, 4, 'script', ?, ?, 'PENDING', 'text', '', ?, ?, ?)
            """,
            (task_id, CHANNEL["channel_id"], title, digest, json.dumps(payload, ensure_ascii=False), created_at, now),
        )
        conn.commit()


def _crash_after_job_commit(monkeypatch: pytest.MonkeyPatch):
    """Let the real create_job commit, then terminate before the receipt backfill."""
    real_create = managed_scheduler.create_job

    def crashing_create(*args, **kwargs):
        job = real_create(*args, **kwargs)
        raise _SimulatedPowerLoss(job["job_id"])

    monkeypatch.setattr(managed_scheduler, "create_job", crashing_create)
    return real_create


def test_fresh_enqueue_binds_job_to_the_same_operation_id(tmp_path: Path) -> None:
    _setup(tmp_path)
    out = plan_and_enqueue_channel_episode(
        tmp_path, CHANNEL, planner_fn=lambda ch, recent: {"title": "第 1 集", "topic": "啟動主題"}
    )
    assert out["status"] == "ENQUEUED"
    assert out["task_id"] == out["job"]["job_id"]
    rows = _queue_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["task_id"] == out["job"]["job_id"]
    assert rows[0]["status"] == "DONE"
    assert rows[0]["output_job_id"] == out["task_id"]
    assert [job["job_id"] for job in list_jobs(tmp_path)] == [out["task_id"]]


def test_resume_after_crash_between_create_and_receipt_keeps_one_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(tmp_path)

    def planner(channel, recent_titles):
        return {"title": "重啟企劃", "topic": "同一主題"}

    real_create = _crash_after_job_commit(monkeypatch)
    with pytest.raises(_SimulatedPowerLoss) as crashed:
        plan_and_enqueue_channel_episode(tmp_path, CHANNEL, planner_fn=planner)
    monkeypatch.setattr(managed_scheduler, "create_job", real_create)

    rows = _queue_rows(tmp_path)
    jobs = list_jobs(tmp_path)
    assert len(rows) == 1 and len(jobs) == 1
    operation_id = rows[0]["task_id"]
    assert crashed.value.args[0] == operation_id
    assert rows[0]["status"] == "PENDING"
    assert jobs[0]["job_id"] == operation_id  # the same identity survived the crash

    # The interrupted job finished while the receipt backfill was missing.
    _update_job(tmp_path, operation_id, status="COMPLETED", stage="DONE")

    first = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert first["decision"] == "P4_PENDING_RECONCILED"
    assert first["task_id"] == operation_id
    assert first["job_id"] == operation_id
    assert len(list_jobs(tmp_path)) == 1
    row = _queue_rows(tmp_path)[0]
    assert row["status"] == "DONE" and row["output_job_id"] == operation_id

    # Consecutive restart: dedup by the persisted plan, still exactly one operation.
    second = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert second["decision"] == "IDLE"
    assert len(list_jobs(tmp_path)) == 1
    assert len(_queue_rows(tmp_path)) == 1


def test_same_title_other_operation_is_never_claimed(tmp_path: Path) -> None:
    _setup(tmp_path)
    operation_id = str(uuid.uuid4())
    title, topic = "同名企劃", "同名主題"
    _insert_placeholder(tmp_path, operation_id, state="CREATING", title=title, topic=topic)

    other = create_job(tmp_path, title, topic=topic)  # same display title, different identity
    assert other["job_id"] != operation_id

    rec = reconcile_pending_channel_episode(tmp_path, operation_id)
    assert rec["status"] != "DONE"
    assert rec.get("output_job_id") in (None, "")
    assert rec["status"] == "PENDING_ORIGINAL_NOT_VISIBLE"
    row = _queue_rows(tmp_path)[0]
    assert row["status"] == "PENDING"
    assert row["output_job_id"] == ""

    # The original becomes visible later: bind the operation ID, not the lookalike.
    _insert_job(tmp_path, operation_id, title, created_at="2026-11-25T00:00:05+00:00")
    bound = reconcile_pending_channel_episode(tmp_path, operation_id)
    assert bound["status"] == "DONE"
    assert bound["output_job_id"] == operation_id
    assert bound["output_job_id"] != other["job_id"]
    assert _queue_rows(tmp_path)[0]["output_job_id"] == operation_id


def test_invisible_original_is_neither_failed_nor_resent(tmp_path: Path) -> None:
    _setup(tmp_path)
    operation_id = str(uuid.uuid4())
    _insert_placeholder(
        tmp_path,
        operation_id,
        state="CREATING",
        title="在途企劃",
        topic="尚未可見",
        topic_hash=sha256(b"unrelated-topic").hexdigest(),
    )

    rec = reconcile_pending_channel_episode(tmp_path, operation_id)
    assert rec["status"] == "PENDING_ORIGINAL_NOT_VISIBLE"
    assert rec["error"] == RECONCILE_NOT_VISIBLE
    row = _queue_rows(tmp_path)[0]
    assert row["status"] == "PENDING"  # an absent row never proves failure
    assert row["last_error"] == RECONCILE_NOT_VISIBLE
    assert list_jobs(tmp_path) == []

    def planner(channel, recent_titles):
        return {"title": "新企劃", "topic": "新主題"}

    blocked = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert blocked["decision"] == "P4_RECONCILE_BLOCKED"
    assert blocked["task_id"] == operation_id
    assert blocked["reconcile"]["status"] == "PENDING_ORIGINAL_NOT_VISIBLE"
    assert list_jobs(tmp_path) == []  # nothing re-sent
    assert len(_queue_rows(tmp_path)) == 1

    # Once the original is visible, it is the queued job that runs; no replacement.
    _insert_job(tmp_path, operation_id, "在途企劃")
    picked = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert picked["decision"] == "P1_P2_RUN_QUEUED"
    assert picked["job_id"] == operation_id
    assert len(list_jobs(tmp_path)) == 1

    # After that job finishes, the pending placeholder reconciles to the same ID.
    _update_job(tmp_path, operation_id, status="COMPLETED", stage="DONE")
    recovered = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert recovered["decision"] == "P4_PENDING_RECONCILED"
    assert recovered["job_id"] == operation_id
    assert len(list_jobs(tmp_path)) == 1
    assert _queue_rows(tmp_path)[0]["status"] == "DONE"


def test_claimed_operation_resumes_with_same_id_across_two_restarts(tmp_path: Path) -> None:
    _setup(tmp_path)
    operation_id = str(uuid.uuid4())
    _insert_placeholder(tmp_path, operation_id, state="CLAIMED", title="斷點企劃 #1", topic="斷點主題")

    def planner(channel, recent_titles):
        raise AssertionError("planner must not run while a durable placeholder is pending")

    first = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert first["decision"] == "P4_AUTO_SCRIPT_RESUMED"
    assert first["job_id"] == operation_id
    jobs = list_jobs(tmp_path)
    assert len(jobs) == 1
    assert jobs[0]["job_id"] == operation_id
    assert jobs[0]["title"] == "斷點企劃 #1"  # persisted plan, not a recomputed title
    row = _queue_rows(tmp_path)[0]
    assert row["status"] == "DONE" and row["output_job_id"] == operation_id

    second = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert second["decision"] == "P1_P2_RUN_QUEUED"
    assert second["job_id"] == operation_id
    assert len(list_jobs(tmp_path)) == 1
    assert len(_queue_rows(tmp_path)) == 1


_POWER_LOSS_CHILD = '''
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[3])

import production.managed_scheduler as managed_scheduler

data_dir = Path(sys.argv[1])
channel = json.loads(sys.argv[2])


def planner(ch, recent):
    return {"title": "斷電企劃 #1", "topic": "斷電主題", "quota_bucket": "text"}


def crash_create(*args, **kwargs):
    with managed_scheduler._connect(data_dir) as conn:
        row = conn.execute(
            "SELECT task_id FROM gemini_preprod_queue_v1 WHERE status='PENDING'"
        ).fetchone()
    operation_id = row[0]
    workspace = data_dir / "jobs" / operation_id
    (workspace / "inputs").mkdir(parents=True, exist_ok=True)
    (workspace / "inputs" / "story_spec.json").write_text(
        json.dumps({"operation_id": operation_id}), encoding="utf-8"
    )
    os._exit(17)  # file writes are durable; auto_jobs_v1 was never committed


managed_scheduler.create_job = crash_create
managed_scheduler.plan_and_enqueue_channel_episode(data_dir, channel, planner_fn=planner)
os._exit(0)
'''


def test_power_loss_between_file_write_and_job_commit(tmp_path: Path) -> None:
    _setup(tmp_path)
    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "power_loss_child.py"
    script.write_text(_POWER_LOSS_CHILD, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(script), str(tmp_path), json.dumps(CHANNEL), str(root)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 17, proc.stderr

    rows = _queue_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["status"] == "PENDING"
    operation_id = rows[0]["task_id"]
    assert list_jobs(tmp_path) == []
    assert (tmp_path / "jobs" / operation_id / "inputs" / "story_spec.json").is_file()
    with _connect(tmp_path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    rec = reconcile_pending_channel_episode(tmp_path, operation_id)
    assert rec["status"] == "PENDING_ORIGINAL_NOT_VISIBLE"
    assert _queue_rows(tmp_path)[0]["status"] == "PENDING"

    def planner(channel, recent_titles):
        return {"title": "下一集", "topic": "下一主題"}

    decision = decide_next_action(tmp_path, now_dt=DAY, planner_fn=planner)
    assert decision["decision"] == "P4_RECONCILE_BLOCKED"
    assert decision["task_id"] == operation_id
    assert list_jobs(tmp_path) == []
    assert len(_queue_rows(tmp_path)) == 1


def test_create_job_with_operation_id_is_idempotent(tmp_path: Path) -> None:
    operation_id = str(uuid.uuid4())
    first = create_job(tmp_path, "冪等作業", topic="同操作", job_id=operation_id)
    second = create_job(tmp_path, "冪等作業", topic="同操作", job_id=operation_id)
    assert first["job_id"] == operation_id == second["job_id"]
    assert first["workspace_dir"] == second["workspace_dir"]
    assert len(list_jobs(tmp_path)) == 1
    with pytest.raises(ValueError):
        create_job(tmp_path, "路徑注入", job_id="../escape")
