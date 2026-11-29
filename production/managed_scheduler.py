"""LS5 Managed Autonomous Production Scheduler (08:00-22:00) & Gemini Auto Pre-production.

Reuses `auto_production.sqlite3` (`auto_jobs_v1`), `production.auto_producer`,
`production.issue_knowledge_base`, `production.gemini_media_adapters`, and
`production.youtube_publisher`. Never fabricates external quota or triggers
unsolicited paid API calls.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable
import uuid

from production.auto_producer import _connect, create_job, list_jobs
from production.issue_knowledge_base import attempt_l0_repair, record_incident, run_production_preflight

PlannerFn = Callable[[dict[str, Any], list[str]], dict[str, Any]]


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _parse_tz(offset: str) -> timezone:
    m = re.fullmatch(r"([+-])(\d{2}):(\d{2})", (offset or "+08:00").strip())
    if not m:
        return timezone(timedelta(hours=8))
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS managed_schedule_config_v1 (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            autonomous_enabled INTEGER NOT NULL DEFAULT 0,
            gemini_auto_script_enabled INTEGER NOT NULL DEFAULT 0,
            allow_paid_gemini INTEGER NOT NULL DEFAULT 0,
            wake_time TEXT NOT NULL DEFAULT '08:00',
            pre_hibernate_time TEXT NOT NULL DEFAULT '21:45',
            hibernate_time TEXT NOT NULL DEFAULT '22:00',
            timezone_offset TEXT NOT NULL DEFAULT '+08:00',
            daily_video_goal INTEGER NOT NULL DEFAULT 3,
            daily_cost_limit_usd REAL NOT NULL DEFAULT 0.0,
            max_active_auto_goals INTEGER NOT NULL DEFAULT 1,
            target_buffer_days INTEGER NOT NULL DEFAULT 7,
            skip_tonight_hibernate INTEGER NOT NULL DEFAULT 0,
            paused INTEGER NOT NULL DEFAULT 0,
            last_phase TEXT NOT NULL DEFAULT 'INIT',
            last_pre_hibernate_at TEXT NOT NULL DEFAULT '',
            last_wake_resume_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_strategies_v1 (
            channel_id TEXT PRIMARY KEY,
            channel_name TEXT NOT NULL,
            positioning TEXT NOT NULL,
            audience TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'zh-TW',
            style_preset TEXT NOT NULL DEFAULT '科普解說',
            video_length_s INTEGER NOT NULL DEFAULT 45,
            music_style TEXT NOT NULL DEFAULT '輕快民謠',
            target_buffer_days INTEGER NOT NULL DEFAULT 7,
            auto_plan_enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS gemini_preprod_queue_v1 (
            task_id TEXT PRIMARY KEY,
            channel_id TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 4,
            asset_kind TEXT NOT NULL,
            title TEXT NOT NULL,
            topic_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            quota_bucket TEXT NOT NULL DEFAULT 'text',
            output_job_id TEXT NOT NULL DEFAULT '',
            output_json TEXT NOT NULL DEFAULT '{}',
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(channel_id, topic_hash)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_events_v1 (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            phase TEXT NOT NULL,
            detail_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    if conn.execute("SELECT 1 FROM managed_schedule_config_v1 WHERE id=1").fetchone() is None:
        conn.execute("INSERT INTO managed_schedule_config_v1 (id, updated_at) VALUES (1, ?)", (_now_iso(),))


def _row_to_config(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "autonomous_enabled": bool(row["autonomous_enabled"]),
        "gemini_auto_script_enabled": bool(row["gemini_auto_script_enabled"]),
        "allow_paid_gemini": bool(row["allow_paid_gemini"]),
        "wake_time": row["wake_time"],
        "pre_hibernate_time": row["pre_hibernate_time"],
        "hibernate_time": row["hibernate_time"],
        "timezone_offset": row["timezone_offset"],
        "daily_video_goal": int(row["daily_video_goal"]),
        "daily_cost_limit_usd": float(row["daily_cost_limit_usd"]),
        "max_active_auto_goals": int(row["max_active_auto_goals"]),
        "target_buffer_days": int(row["target_buffer_days"]),
        "skip_tonight_hibernate": bool(row["skip_tonight_hibernate"]),
        "paused": bool(row["paused"]),
        "last_phase": row["last_phase"],
        "last_pre_hibernate_at": row["last_pre_hibernate_at"],
        "last_wake_resume_at": row["last_wake_resume_at"],
        "updated_at": row["updated_at"],
    }


def get_schedule_config(data_dir: Path) -> dict[str, Any]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        row = conn.execute("SELECT * FROM managed_schedule_config_v1 WHERE id=1").fetchone()
    return _row_to_config(row)


def save_schedule_config(data_dir: Path, patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("Config payload must be a JSON object")
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        cur = _row_to_config(conn.execute("SELECT * FROM managed_schedule_config_v1 WHERE id=1").fetchone())

        for bkey in (
            "autonomous_enabled",
            "gemini_auto_script_enabled",
            "allow_paid_gemini",
            "skip_tonight_hibernate",
            "paused",
        ):
            val = patch.get(bkey, cur[bkey])
            if type(val) is not bool:
                raise ValueError(f"{bkey} must be a boolean")
            cur[bkey] = val

        for tkey in ("wake_time", "pre_hibernate_time", "hibernate_time"):
            tval = str(patch.get(tkey, cur[tkey])).strip()
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", tval):
                raise ValueError(f"{tkey} must be HH:MM")
            cur[tkey] = tval

        for ikey, lo, hi in (
            ("daily_video_goal", 1, 20),
            ("max_active_auto_goals", 1, 5),
            ("target_buffer_days", 1, 30),
        ):
            ival = patch.get(ikey, cur[ikey])
            if type(ival) is not int or not (lo <= ival <= hi):
                raise ValueError(f"{ikey} must be an integer between {lo} and {hi}")
            cur[ikey] = ival

        cost_lim = patch.get("daily_cost_limit_usd", cur["daily_cost_limit_usd"])
        if type(cost_lim) not in (int, float) or float(cost_lim) < 0:
            raise ValueError("daily_cost_limit_usd must be >= 0")
        cur["daily_cost_limit_usd"] = float(cost_lim)

        conn.execute(
            """
            UPDATE managed_schedule_config_v1
            SET autonomous_enabled=?, gemini_auto_script_enabled=?, allow_paid_gemini=?,
                wake_time=?, pre_hibernate_time=?, hibernate_time=?,
                daily_video_goal=?, daily_cost_limit_usd=?, max_active_auto_goals=?,
                target_buffer_days=?, skip_tonight_hibernate=?, paused=?, updated_at=?
            WHERE id=1
            """,
            (
                int(cur["autonomous_enabled"]),
                int(cur["gemini_auto_script_enabled"]),
                int(cur["allow_paid_gemini"]),
                cur["wake_time"],
                cur["pre_hibernate_time"],
                cur["hibernate_time"],
                cur["daily_video_goal"],
                cur["daily_cost_limit_usd"],
                cur["max_active_auto_goals"],
                cur["target_buffer_days"],
                int(cur["skip_tonight_hibernate"]),
                int(cur["paused"]),
                _now_iso(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM managed_schedule_config_v1 WHERE id=1").fetchone()
    return _row_to_config(row)


def upsert_channel_strategy(data_dir: Path, strategy: dict[str, Any]) -> dict[str, Any]:
    cid = str(strategy.get("channel_id") or "").strip()
    if not cid:
        raise ValueError("channel_id is required")
    now = _now_iso()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO channel_strategies_v1
            (channel_id, channel_name, positioning, audience, language, style_preset,
             video_length_s, music_style, target_buffer_days, auto_plan_enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid,
                str(strategy.get("channel_name") or cid),
                str(strategy.get("positioning") or "台灣原創短劇與科普動畫"),
                str(strategy.get("audience") or "華語短影音與開源創作者"),
                str(strategy.get("language") or "zh-TW"),
                str(strategy.get("style_preset") or "科普解說"),
                int(strategy.get("video_length_s", 45)),
                str(strategy.get("music_style") or "輕快民謠"),
                int(strategy.get("target_buffer_days", 7)),
                int(bool(strategy.get("auto_plan_enabled", True))),
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM channel_strategies_v1 WHERE channel_id=?", (cid,)).fetchone()
    d = dict(row)
    d["auto_plan_enabled"] = bool(d["auto_plan_enabled"])
    return d


def list_channel_strategies(data_dir: Path) -> list[dict[str, Any]]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        rows = conn.execute("SELECT * FROM channel_strategies_v1 ORDER BY channel_id ASC").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["auto_plan_enabled"] = bool(d["auto_plan_enabled"])
        out.append(d)
    return out


def _hm_minutes(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def get_window_phase(cfg: dict[str, Any], now_dt: datetime | None = None) -> str:
    tz = _parse_tz(cfg.get("timezone_offset", "+08:00"))
    local = (now_dt or _now_utc()).astimezone(tz)
    cur_m = local.hour * 60 + local.minute
    w_m = _hm_minutes(cfg["wake_time"])
    p_m = _hm_minutes(cfg["pre_hibernate_time"])
    h_m = _hm_minutes(cfg["hibernate_time"])
    if w_m <= cur_m < p_m:
        return "PRODUCTION_WINDOW"
    if p_m <= cur_m < h_m:
        return "PRE_HIBERNATE"
    return "QUIET_HIBERNATE"


def _log_event(conn: sqlite3.Connection, event_type: str, phase: str, detail: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO schedule_events_v1 (event_id, event_type, phase, detail_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), event_type, phase, json.dumps(detail, ensure_ascii=False), _now_iso()),
    )


def get_quota_status(data_dir: Path, *, now_dt: datetime | None = None) -> dict[str, Any]:
    today_prefix = (now_dt or _now_utc()).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT quota_bucket, COUNT(*) FROM gemini_preprod_queue_v1 WHERE status='DONE' AND created_at LIKE ? GROUP BY quota_bucket",
            (f"{today_prefix}%",),
        ).fetchall()
    counts = {str(r[0]): int(r[1]) for r in rows}
    return {
        "date": today_prefix,
        "scripts_today": counts.get("text", 0),
        "images_today": counts.get("image", 0),
        "music_today": counts.get("music", 0),
        "remaining_web_quota": "UNKNOWN",
        "remaining_api_quota": "UNKNOWN",
        "note": "Web subscription quota and API billing quota are separate; provider remaining balance is marked UNKNOWN unless directly observable.",
    }


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    import os
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_lock_pid(lock_file: Path) -> int:
    try:
        raw = lock_file.read_text(encoding="utf-8").strip()
        if not raw:
            return -1
        if raw.startswith("{"):
            return int(json.loads(raw)["pid"])
        return int(raw)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return -1


def run_pre_hibernate(data_dir: Path, *, now_dt: datetime | None = None) -> dict[str, Any]:
    cfg = get_schedule_config(data_dir)
    phase = get_window_phase(cfg, now_dt)
    lock_file = data_dir / "auto_production_gpu.lock"
    live_gpu_pid = None
    if lock_file.exists():
        pid = _read_lock_pid(lock_file)
        if _pid_alive(pid):
            live_gpu_pid = pid

    safe_to_hibernate = (live_gpu_pid is None) and (not cfg["skip_tonight_hibernate"])
    now = _now_iso()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        pending_jobs = conn.execute(
            "SELECT job_id, status, stage FROM auto_jobs_v1 WHERE status IN ('RUNNING', 'QUEUED')"
        ).fetchall()
        snapshot = {
            "safe_to_hibernate": safe_to_hibernate,
            "skip_tonight_hibernate": cfg["skip_tonight_hibernate"],
            "live_gpu_pid": live_gpu_pid,
            "pending_jobs": [dict(r) for r in pending_jobs],
        }
        conn.execute(
            "UPDATE managed_schedule_config_v1 SET last_phase=?, last_pre_hibernate_at=?, updated_at=? WHERE id=1",
            (phase, now, now),
        )
        _log_event(conn, "PRE_HIBERNATE", phase, snapshot)
        conn.commit()
    return snapshot


def run_wake_resume(data_dir: Path, *, now_dt: datetime | None = None) -> dict[str, Any]:
    cfg = get_schedule_config(data_dir)
    phase = get_window_phase(cfg, now_dt)
    preflight = run_production_preflight(data_dir)
    lock_repair = attempt_l0_repair(data_dir, "wake-resume", {"repair_action": "CLEAR_STALE_GPU_LOCK", "failure_code": "F-GPU-RESOURCE"})
    jobs = list_jobs(data_dir)
    resumable = [j["job_id"] for j in jobs if j["status"] in ("RUNNING", "QUEUED") or (j["status"] == "FAILED" and j["retries"] < 2)]
    now = _now_iso()
    out = {
        "phase": phase,
        "preflight_ok": preflight["ok"],
        "lock_repair": lock_repair,
        "resumable_job_ids": resumable,
    }
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.execute(
            "UPDATE managed_schedule_config_v1 SET skip_tonight_hibernate=0, last_phase=?, last_wake_resume_at=?, updated_at=? WHERE id=1",
            (phase, now, now),
        )
        _log_event(conn, "WAKE_RESUME", phase, out)
        conn.commit()
    return out


def _default_offline_planner(channel: dict[str, Any], recent_titles: list[str]) -> dict[str, Any]:
    """Deterministic offline plan.

    `recent_titles` is the persisted pre-production ledger for this channel (not
    the live job list), so the generated title does not shift when a crash leaves
    an extra job behind. Titles stay display-only: the durable identity of an
    episode is its operation ID in `gemini_preprod_queue_v1.task_id`.
    """
    idx = len(recent_titles) + 1
    title = f"{channel['channel_name']} 自動企劃 #{idx}"
    return {
        "title": title,
        "topic": f"依頻道定位「{channel['positioning']}」與風格「{channel['style_preset']}」建立第 {idx} 集原創短劇",
        "quota_bucket": "text",
    }


# Durable lifecycle of the pre-production placeholder, stored in the existing
# `gemini_preprod_queue_v1.output_json` column (no new database or table):
#   CLAIMED  - operation ID persisted; create_job has provably not been called yet
#   CREATING - create_job was started; final row may exist, may still be invisible
#   BOUND    - auto_jobs_v1 row with job_id == task_id is visible and linked
PREPROD_STATE_CLAIMED = "CLAIMED"
PREPROD_STATE_CREATING = "CREATING"
PREPROD_STATE_BOUND = "BOUND"

RECONCILE_ORIGINAL_NOT_VISIBLE_ERROR = "RECONCILE_ORIGINAL_NOT_VISIBLE"


def _placeholder_payload(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(row["output_json"] or "{}")
    except (KeyError, TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _planned_titles(conn: sqlite3.Connection, channel_id: str) -> list[str]:
    """Persisted titles for a channel, oldest first; stable across restarts."""
    rows = conn.execute(
        "SELECT title FROM gemini_preprod_queue_v1 WHERE channel_id=? ORDER BY created_at ASC, rowid ASC",
        (channel_id,),
    ).fetchall()
    return [str(r["title"]) for r in rows]


def _pending_placeholder(conn: sqlite3.Connection, channel_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT task_id, channel_id, title, topic_hash, output_job_id, output_json, last_error, created_at "
        "FROM gemini_preprod_queue_v1 WHERE channel_id=? AND status='PENDING' "
        "ORDER BY created_at ASC, rowid ASC LIMIT 1",
        (channel_id,),
    ).fetchone()


def _operation_job(data_dir: Path, operation_id: str) -> sqlite3.Row | None:
    """Primary-key lookup of the original job by operation ID; title is irrelevant."""
    with _connect(data_dir) as conn:
        return conn.execute(
            "SELECT job_id, title, status, created_at FROM auto_jobs_v1 WHERE job_id=?",
            (operation_id,),
        ).fetchone()


def _set_placeholder_state(data_dir: Path, task_id: str, state: str) -> None:
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT output_json FROM gemini_preprod_queue_v1 WHERE task_id=? AND status='PENDING'",
                (task_id,),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return
            payload = _placeholder_payload(row)
            payload["state"] = state
            conn.execute(
                "UPDATE gemini_preprod_queue_v1 SET output_json=?, updated_at=? WHERE task_id=? AND status='PENDING'",
                (json.dumps(payload, ensure_ascii=False), _now_iso(), task_id),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def _bind_placeholder(data_dir: Path, task_id: str, job_id: str, plan: dict[str, Any]) -> None:
    payload = {"operation_id": task_id, "state": PREPROD_STATE_BOUND, "plan": plan}
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "UPDATE gemini_preprod_queue_v1 SET status='DONE', output_job_id=?, output_json=?, last_error='', "
                "updated_at=? WHERE task_id=? AND status!='DONE'",
                (job_id, json.dumps(payload, ensure_ascii=False), _now_iso(), task_id),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def _existing_receipt_result(row: sqlite3.Row) -> dict[str, Any]:
    """Map an already-claimed (channel_id, topic_hash) row to a dedup/reconcile outcome."""
    if row["status"] == "DONE":
        return {"status": "DEDUP_SKIPPED", "task_id": row["task_id"]}
    return {"status": "PENDING_RECONCILE", "task_id": row["task_id"]}


def _resume_pending_placeholder(
    data_dir: Path,
    row: sqlite3.Row | dict[str, Any],
) -> dict[str, Any]:
    """Resume one durable placeholder by operation ID; never re-plans a title.

    The placeholder row (with its operation ID and plan) is committed before
    `create_job` runs, so a restart can always correlate the same operation:
    `job_id == task_id`. A job carrying the same display title but another ID is
    never claimed, and a not-yet-visible original is never reported as failure
    nor re-sent.
    """
    task_id = str(row["task_id"])
    payload = _placeholder_payload(row)
    stored_plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else {}
    title = str(stored_plan.get("title") or row["title"] or "").strip() or str(row["title"]).strip() or "未命名企劃"
    topic = str(stored_plan.get("topic") or title).strip()
    plan = {**stored_plan, "title": title, "topic": topic}
    # Legacy placeholders (written before this fix) carry no state; their prior
    # attempt may already have created a job with an unrelated ID, so they are
    # treated conservatively as CREATING and never re-created automatically.
    state = str(payload.get("state") or PREPROD_STATE_CREATING)

    job = _operation_job(data_dir, task_id)
    if job is not None:
        _bind_placeholder(data_dir, task_id, task_id, plan)
        return {"status": "PENDING_RECONCILE", "task_id": task_id, "operation_id": task_id, "resumed": True}
    if state == PREPROD_STATE_CLAIMED:
        # The CLAIMED marker was committed before create_job was ever attempted,
        # so no job-creation side effect can exist for this operation ID yet.
        _set_placeholder_state(data_dir, task_id, PREPROD_STATE_CREATING)
        job = create_job(
            data_dir,
            title,
            topic=topic,
            allow_paid_apis=False,
            execution_mode="automated",
            job_id=task_id,
        )
        _bind_placeholder(data_dir, task_id, task_id, plan)
        return {
            "status": "ENQUEUED",
            "task_id": task_id,
            "operation_id": task_id,
            "job": job,
            "resumed": True,
        }
    return {"status": "PENDING_RECONCILE", "task_id": task_id, "operation_id": task_id, "resumed": True}


def plan_and_enqueue_channel_episode(
    data_dir: Path,
    channel: dict[str, Any],
    *,
    planner_fn: PlannerFn | None = None,
) -> dict[str, Any]:
    """Start or resume one planned episode for a channel, keyed by operation ID.

    A channel has at most one PENDING placeholder. While it exists, the planner is
    never consulted again: the persisted operation ID and plan are reused, so an
    interrupted run cannot be bypassed by a recomputed title.
    """
    channel_id = str(channel["channel_id"])
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()  # close any implicit transaction opened by _ensure_tables
        pending = _pending_placeholder(conn, channel_id)
        recent_titles = _planned_titles(conn, channel_id)
    if pending is not None:
        return _resume_pending_placeholder(data_dir, pending)

    plan = dict((planner_fn or _default_offline_planner)(channel, recent_titles))
    title = str(plan["title"]).strip()
    if not title:
        raise ValueError("planner returned an empty title")
    topic = str(plan.get("topic") or title).strip()
    topic_hash = sha256(f"{channel_id}:{title}:{topic}".encode("utf-8")).hexdigest()
    task_id = str(uuid.uuid4())
    stored_plan = {**plan, "title": title, "topic": topic}

    # 1) Persist the operation ID and its plan under (channel_id, topic_hash)
    #    before any job exists. The UNIQUE constraint stays the serialization
    #    point; a competing caller sees the PENDING placeholder instead of
    #    creating a second operation.
    claim_payload = json.dumps(
        {"operation_id": task_id, "state": PREPROD_STATE_CLAIMED, "plan": stored_plan},
        ensure_ascii=False,
    )
    now = _now_iso()
    outcome: dict[str, Any] | None = None
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            pending = _pending_placeholder(conn, channel_id)
            if pending is not None:
                conn.execute("ROLLBACK")
                outcome = {"pending": dict(pending)}
            else:
                dup = conn.execute(
                    "SELECT task_id, status FROM gemini_preprod_queue_v1 WHERE channel_id=? AND topic_hash=?",
                    (channel_id, topic_hash),
                ).fetchone()
                if dup is not None:
                    conn.execute("ROLLBACK")
                    outcome = {"dup": _existing_receipt_result(dup)}
                else:
                    conn.execute(
                        """
                        INSERT INTO gemini_preprod_queue_v1
                        (task_id, channel_id, priority, asset_kind, title, topic_hash, status, quota_bucket, output_job_id, output_json, created_at, updated_at)
                        VALUES (?, ?, 4, 'script', ?, ?, 'PENDING', ?, '', ?, ?, ?)
                        """,
                        (task_id, channel_id, title, topic_hash, str(plan.get("quota_bucket", "text")), claim_payload, now, now),
                    )
                    conn.execute("COMMIT")
        except sqlite3.IntegrityError:
            # Defensive: UNIQUE should already be serialized by BEGIN IMMEDIATE.
            conn.execute("ROLLBACK")
            dup = conn.execute(
                "SELECT task_id, status FROM gemini_preprod_queue_v1 WHERE channel_id=? AND topic_hash=?",
                (channel_id, topic_hash),
            ).fetchone()
            if dup is None:
                raise
            outcome = {"dup": _existing_receipt_result(dup)}
        except Exception:
            conn.execute("ROLLBACK")
            raise
    if outcome is not None:
        if "pending" in outcome:
            return _resume_pending_placeholder(data_dir, outcome["pending"])
        return outcome["dup"]

    # 2) Mark CREATING and only then call create_job. It touches the filesystem
    #    and must never run while a SQLite write transaction is open. A crash
    #    after this marker may leave the job visible but unbound; the operation
    #    ID (== job_id) still makes the resume exact. A crash before it can only
    #    happen while the placeholder is CLAIMED, which proves no job attempt.
    _set_placeholder_state(data_dir, task_id, PREPROD_STATE_CREATING)
    job = create_job(
        data_dir,
        title,
        topic=topic,
        allow_paid_apis=False,
        execution_mode="automated",
        job_id=task_id,
    )

    # 3) Bind the created job in a second short write transaction. A crash before
    #    this point leaves the PENDING placeholder for an operation-ID reconcile.
    _bind_placeholder(data_dir, task_id, task_id, stored_plan)
    return {"status": "ENQUEUED", "task_id": task_id, "operation_id": task_id, "job": job}


def reconcile_pending_channel_episode(data_dir: Path, task_id: str) -> dict[str, Any]:
    """Resolve a non-DONE pre-production receipt by operation ID only.

    `gemini_preprod_queue_v1.task_id` is the operation ID and is also the job ID
    that `plan_and_enqueue_channel_episode` writes, so the original is found with
    a primary-key lookup. The display title and created_at are never used as
    identity. A not-yet-visible original leaves the placeholder PENDING: an
    absent row does not prove failure, and nothing is retried or re-sent.
    """
    task_id = str(task_id)
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        row = conn.execute(
            "SELECT task_id, title, status, output_job_id, output_json, created_at, last_error "
            "FROM gemini_preprod_queue_v1 WHERE task_id=?",
            (task_id,),
        ).fetchone()
    if row is None:
        return {"status": "NOT_FOUND", "task_id": task_id}
    status = str(row["status"])
    if status == "DONE":
        return {"status": "DONE", "task_id": task_id, "output_job_id": row["output_job_id"]}
    if status == "FAILED":
        # Only legacy rows can be FAILED; nothing in this module sets that state
        # automatically any more. Terminal rows stay terminal for the operator.
        return {"status": "FAILED", "task_id": task_id, "last_error": row["last_error"]}

    job = _operation_job(data_dir, task_id)
    if job is None:
        with _connect(data_dir) as conn:
            conn.execute(
                "UPDATE gemini_preprod_queue_v1 SET last_error=?, updated_at=? WHERE task_id=? AND status='PENDING'",
                (RECONCILE_ORIGINAL_NOT_VISIBLE_ERROR, _now_iso(), task_id),
            )
            conn.commit()
        return {
            "status": "PENDING_ORIGINAL_NOT_VISIBLE",
            "task_id": task_id,
            "operation_id": task_id,
            "error": RECONCILE_ORIGINAL_NOT_VISIBLE_ERROR,
            "note": "Original operation is not visible yet; placeholder stays PENDING, nothing is retried or re-sent.",
        }

    payload = _placeholder_payload(row)
    payload["operation_id"] = task_id
    payload["state"] = PREPROD_STATE_BOUND
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "UPDATE gemini_preprod_queue_v1 SET status='DONE', output_job_id=?, output_json=?, last_error='', "
                "updated_at=? WHERE task_id=? AND status!='DONE'",
                (task_id, json.dumps(payload, ensure_ascii=False), _now_iso(), task_id),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {"status": "DONE", "task_id": task_id, "operation_id": task_id, "output_job_id": task_id}


def decide_next_action(
    data_dir: Path,
    *,
    now_dt: datetime | None = None,
    planner_fn: PlannerFn | None = None,
) -> dict[str, Any]:
    cfg = get_schedule_config(data_dir)
    if cfg["paused"]:
        return {"decision": "PAUSED"}
    phase = get_window_phase(cfg, now_dt)
    if phase != "PRODUCTION_WINDOW":
        return {"decision": "HOLD_FOR_HIBERNATE", "phase": phase}

    jobs = list_jobs(data_dir)
    # P0: resume unfinished RUNNING/checkpointed jobs
    p0 = [j for j in jobs if j["status"] == "RUNNING"]
    if p0:
        return {"decision": "P0_RESUME_RUNNING", "job_id": p0[0]["job_id"]}

    # P1/P2: next QUEUED job (blocked/failed jobs never block other queued jobs)
    p12 = [j for j in jobs if j["status"] == "QUEUED"]
    if p12:
        return {"decision": "P1_P2_RUN_QUEUED", "job_id": p12[0]["job_id"]}

    # P3: L0 self-heal for failed jobs within retry cap
    for fj in [j for j in jobs if j["status"] == "FAILED" and j["retries"] < 2]:
        rep = attempt_l0_repair(
            data_dir,
            fj["job_id"],
            {"repair_action": "RECONCILE_COMFY_UNKNOWN", "failure_code": fj.get("failure_code") or "F-TIMEOUT"},
        )
        if rep.get("repaired"):
            return {"decision": "P3_SELF_HEAL_READY", "job_id": fj["job_id"], "repair": rep}
        if rep.get("unbacked_completed_slots"):
            # D02 follow-up: a COMPLETED receipt without a valid local artifact wedges
            # the job. Clear only those slots, once per job per tick; this never
            # resubmits a prompt or paid call, and the action's circuit breaker bounds
            # repeated ticks. Quiet-hours/paused gates already returned above.
            cleanup = attempt_l0_repair(
                data_dir,
                fj["job_id"],
                {"repair_action": "RECONCILE_COMPLETED_ARTIFACT", "failure_code": "F-ASSET-QA"},
            )
            record_incident(
                data_dir,
                job_id=fj["job_id"],
                stage=str(fj.get("stage") or ""),
                failure_code="F-ASSET-QA",
                error_message=f"COMPLETED Comfy slots without a valid artifact: {rep['unbacked_completed_slots']}",
                context={
                    "l0_action": "RECONCILE_COMPLETED_ARTIFACT",
                    "cleared_slots": cleanup.get("cleared_slots", []),
                    "repaired": bool(cleanup.get("repaired")),
                },
                repair_action="RECONCILE_COMPLETED_ARTIFACT",
                repair_outcome="FIXED" if cleanup.get("repaired") else "FAILED",
            )
            continue

    # P4: Autonomous Gemini channel planning when idle and under active goal cap
    active_auto = [j for j in jobs if j["status"] in ("QUEUED", "RUNNING")]
    if cfg["gemini_auto_script_enabled"] and len(active_auto) < cfg["max_active_auto_goals"]:
        channels = [c for c in list_channel_strategies(data_dir) if c["auto_plan_enabled"]]
        for ch in channels:
            try:
                res = plan_and_enqueue_channel_episode(data_dir, ch, planner_fn=planner_fn)
                if res["status"] == "ENQUEUED":
                    return {
                        "decision": "P4_AUTO_SCRIPT_RESUMED" if res.get("resumed") else "P4_AUTO_SCRIPT_ENQUEUED",
                        "channel_id": ch["channel_id"],
                        "task_id": res["task_id"],
                        "job_id": res["job"]["job_id"],
                    }
                if res["status"] == "PENDING_RECONCILE":
                    rec = reconcile_pending_channel_episode(data_dir, res["task_id"])
                    if rec["status"] == "DONE":
                        return {
                            "decision": "P4_PENDING_RECONCILED",
                            "channel_id": ch["channel_id"],
                            "task_id": res["task_id"],
                            "job_id": rec["output_job_id"],
                        }
                    return {
                        "decision": "P4_RECONCILE_BLOCKED",
                        "channel_id": ch["channel_id"],
                        "task_id": res["task_id"],
                        "reconcile": rec,
                    }
            except RuntimeError as exc:
                if "QUOTA" in str(exc).upper():
                    return {"decision": "QUOTA_PAUSED", "reason": str(exc)}
                raise

    return {"decision": "IDLE", "phase": phase}


def get_managed_status(data_dir: Path, *, now_dt: datetime | None = None) -> dict[str, Any]:
    cfg = get_schedule_config(data_dir)
    phase = get_window_phase(cfg, now_dt)
    quota = get_quota_status(data_dir, now_dt=now_dt)
    channels = list_channel_strategies(data_dir)
    jobs = list_jobs(data_dir)
    today = quota["date"]
    completed_today = sum(1 for j in jobs if j["status"] == "COMPLETED" and str(j.get("updated_at", "")).startswith(today))
    failed_jobs = [j for j in jobs if j["status"] == "FAILED"]
    with _connect(data_dir) as conn:
        events = [dict(r) for r in conn.execute("SELECT * FROM schedule_events_v1 ORDER BY created_at DESC LIMIT 15").fetchall()]
    return {
        "config": cfg,
        "phase": phase,
        "quota": quota,
        "channels": channels,
        "completed_today": completed_today,
        "failed_count": len(failed_jobs),
        "recent_events": events,
    }


def host_startup_path() -> Path:
    from production.headless_story_worker import host_startup_path as worker_startup_path
    return worker_startup_path()


def watchdog(data_dir: Path, *, receipt_only: bool = False, run_production: bool = False) -> dict[str, Any]:
    """A configured receipt-only watchdog must never fall through to the planner."""
    try:
        config = host_startup_path()
        info = json.loads(config.read_text(encoding='utf-8-sig'))
        if (Path(info['checkout']).resolve(strict=True) != Path(__file__).resolve().parents[1]
                or not data_dir.is_absolute() or data_dir.resolve(strict=True) != Path(info['data_dir']).resolve(strict=True)):
            raise ValueError('Schedule/host root mismatch')
        mode = info.get('watchdog_mode', 'managed')
        if receipt_only and mode != 'receipt_only': raise ValueError('Receipt-only mode mismatch')
        if run_production != (mode == 'run_production'): raise ValueError('Production mode mismatch')
        if mode in ('receipt_only','run_production'):
            import sys
            if Path(info['python']).resolve(strict=True) != Path(sys.executable).resolve(strict=True):
                raise ValueError('Host interpreter mismatch')
            from production.headless_story_worker import tick
            return tick(data_dir, config.with_name('host-admission.sqlite3'), int(info['studio_port']),
                        run_production=run_production)
        if mode != 'managed': raise ValueError('Unknown watchdog mode')
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error) as exc:
        return {'status': 'UNVERIFIED', 'detail': str(exc)}
    return decide_next_action(data_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Managed Autonomous Schedule & Gemini Pre-production CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("status", "decide", "pre-hibernate", "wake-resume", "watchdog"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, required=True)
        if name == 'watchdog':
            watchdog_mode = p.add_mutually_exclusive_group()
            watchdog_mode.add_argument('--receipt-only', action='store_true')
            watchdog_mode.add_argument('--run-production', action='store_true')
    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(get_managed_status(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "decide":
        print(json.dumps(decide_next_action(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "pre-hibernate":
        print(json.dumps(run_pre_hibernate(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "wake-resume":
        print(json.dumps(run_wake_resume(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "watchdog":
        outcome = watchdog(args.data_dir, receipt_only=args.receipt_only, run_production=args.run_production)
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        return int(outcome.get('status') == 'UNVERIFIED')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
