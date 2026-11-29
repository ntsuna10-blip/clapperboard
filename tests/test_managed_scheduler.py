"""Tests for production.managed_scheduler (08:00-22:00 window, P0-P4, Gemini auto preprod, WAL pre-hibernate, Studio routes)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import urllib.request

from production.auto_producer import _update_job, create_job
from production.managed_scheduler import (
    decide_next_action,
    get_managed_status,
    get_quota_status,
    get_window_phase,
    run_pre_hibernate,
    run_wake_resume,
    save_schedule_config,
    upsert_channel_strategy,
)
from receipts import Receipts
from studio import StudioServer

TZ8 = timezone(timedelta(hours=8))


def test_ms01_window_phases_and_night_hold(tmp_path: Path) -> None:
    cfg = save_schedule_config(tmp_path, {"autonomous_enabled": True, "gemini_auto_script_enabled": True})
    assert get_window_phase(cfg, datetime(2026, 11, 25, 8, 0, tzinfo=TZ8)) == "PRODUCTION_WINDOW"
    assert get_window_phase(cfg, datetime(2026, 11, 25, 15, 30, tzinfo=TZ8)) == "PRODUCTION_WINDOW"
    assert get_window_phase(cfg, datetime(2026, 11, 25, 21, 45, tzinfo=TZ8)) == "PRE_HIBERNATE"
    assert get_window_phase(cfg, datetime(2026, 11, 25, 22, 0, tzinfo=TZ8)) == "QUIET_HIBERNATE"
    assert get_window_phase(cfg, datetime(2026, 11, 25, 3, 0, tzinfo=TZ8)) == "QUIET_HIBERNATE"

    create_job(tmp_path, "NightQueuedJob", topic="night")
    hold = decide_next_action(tmp_path, now_dt=datetime(2026, 11, 25, 22, 10, tzinfo=TZ8))
    assert hold["decision"] == "HOLD_FOR_HIBERNATE"


def test_ms02_priority_order_isolation_and_gemini_auto_preprod_dedup(tmp_path: Path) -> None:
    save_schedule_config(tmp_path, {"autonomous_enabled": True, "gemini_auto_script_enabled": True, "max_active_auto_goals": 1})
    upsert_channel_strategy(tmp_path, {"channel_id": "ch-1", "channel_name": "科普動畫頻道", "style_preset": "科普解說"})

    day_dt = datetime(2026, 11, 25, 10, 0, tzinfo=TZ8)

    # Failed job at max retries must be isolated and not block P4 autonomous creation
    fj = create_job(tmp_path, "BlockedJob", topic="blocked")
    _update_job(tmp_path, fj["job_id"], status="FAILED", retries=3, failure_code="F-TIMEOUT")

    calls = 0

    def mock_planner(ch, recent):
        nonlocal calls
        calls += 1
        return {"title": "為什麼 12GB 顯卡能做動畫？", "topic": "科普 LS5 管線", "quota_bucket": "text"}

    d1 = decide_next_action(tmp_path, now_dt=day_dt, planner_fn=mock_planner)
    assert d1["decision"] == "P4_AUTO_SCRIPT_ENQUEUED"
    assert calls == 1

    # Active goal cap (1) is now reached -> P1_P2 picks up the newly queued job instead of creating another!
    d2 = decide_next_action(tmp_path, now_dt=day_dt, planner_fn=mock_planner)
    assert d2["decision"] == "P1_P2_RUN_QUEUED"
    assert d2["job_id"] == d1["job_id"]
    assert calls == 1

    # Mark that job COMPLETED, then verify same topic is deduped cleanly
    _update_job(tmp_path, d1["job_id"], status="COMPLETED", stage="DONE")
    d3 = decide_next_action(tmp_path, now_dt=day_dt, planner_fn=mock_planner)
    assert d3["decision"] == "IDLE"

    quota = get_quota_status(tmp_path, now_dt=day_dt)
    assert quota["scripts_today"] == 1
    assert quota["remaining_web_quota"] == "UNKNOWN"


def test_ms03_pre_hibernate_skip_wake_resume_and_studio_routes(tmp_path: Path) -> None:
    save_schedule_config(tmp_path, {"autonomous_enabled": True, "skip_tonight_hibernate": True})
    snap_skip = run_pre_hibernate(tmp_path, now_dt=datetime(2026, 11, 25, 21, 50, tzinfo=TZ8))
    assert snap_skip["safe_to_hibernate"] is False  # skip_tonight_hibernate honored

    wake = run_wake_resume(tmp_path, now_dt=datetime(2026, 11, 26, 8, 0, tzinfo=TZ8))
    assert wake["phase"] == "PRODUCTION_WINDOW"
    assert get_managed_status(tmp_path)["config"]["skip_tonight_hibernate"] is False

    snap_ok = run_pre_hibernate(tmp_path, now_dt=datetime(2026, 11, 26, 21, 50, tzinfo=TZ8))
    assert snap_ok["safe_to_hibernate"] is True

    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"{srv.origin}/api/managed-schedule/status", timeout=5) as resp:
                assert resp.status == 200
                st = json.loads(resp.read().decode("utf-8"))
                assert st["quota"]["remaining_web_quota"] == "UNKNOWN"

            req_put = urllib.request.Request(
                f"{srv.origin}/api/managed-schedule/config",
                data=json.dumps({"daily_video_goal": 5, "gemini_auto_script_enabled": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": srv.origin},
                method="PUT",
            )
            with urllib.request.urlopen(req_put, timeout=5) as resp:
                put_data = json.loads(resp.read().decode("utf-8"))
                assert put_data["config"]["daily_video_goal"] == 5

            req_act = urllib.request.Request(
                f"{srv.origin}/api/managed-schedule/action",
                data=json.dumps({"action": "skip_hibernate"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": srv.origin},
                method="POST",
            )
            with urllib.request.urlopen(req_act, timeout=5) as resp:
                assert json.loads(resp.read().decode("utf-8"))["config"]["skip_tonight_hibernate"] is True
        finally:
            srv.shutdown()
            t.join(timeout=2)
