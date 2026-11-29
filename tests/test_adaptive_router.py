"""Offline/mock tests for the LS5 quota ledger, LoRA registry, experience store, and Studio API."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import threading
import urllib.request

import pytest

from production.adaptive_router import (
    QuotaExhaustedError,
    QuotaUnknownReconcileError,
    commit_quota,
    evaluate_and_route,
    get_daily_quota_summary,
    get_router_dashboard_summary,
    lookup_best_experience,
    mark_quota_unknown,
    reconcile_quota_unknown,
    record_experience,
    refund_quota,
    register_lora,
    reserve_quota,
    select_compatible_loras,
    set_platform_quota,
)
from production.issue_knowledge_base import attempt_l0_repair, run_production_preflight
from production.managed_scheduler import run_pre_hibernate
from receipts import Receipts
from studio import StudioServer


def test_simple_scene_routes_local_without_cloud_cost(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 100.0, auto_cloud_enabled=True)
    res = evaluate_and_route(
        tmp_path,
        {"scene_type": "dialogue", "character_count": 1, "motion_intensity": "low", "duration_s": 4.0},
    )
    assert res["route"] == "LOCAL"
    assert res["requires_manual_approval"] is False
    assert res["estimated_cloud_cost"] == 0.0


def test_complex_scene_routes_directly_to_cloud_autonomously(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 100.0, auto_cloud_enabled=True)
    res = evaluate_and_route(
        tmp_path,
        {
            "scene_type": "action_chase",
            "character_count": 3,
            "motion_intensity": "high",
            "camera_complexity": "orbit",
            "duration_s": 10.0,
            "width": 1920,
            "height": 1080,
            "estimated_cloud_cost": 15.0,
        },
    )
    assert res["route"] == "CLOUD"
    assert res["requires_manual_approval"] is False
    assert res["complexity_score"] >= 60


def test_lora_compatibility_weight_cap(tmp_path: Path):
    register_lora(tmp_path, {"lora_id": "l1", "name": "style_a.safetensors", "base_model": "wan2.1", "task_kind": "video", "recommended_weight": 0.9, "license_status": "VERIFIED_FREE", "usage_count": 5, "success_count": 5})
    register_lora(tmp_path, {"lora_id": "l2", "name": "motion_b.safetensors", "base_model": "wan2.1", "task_kind": "video", "recommended_weight": 0.8, "license_status": "VERIFIED_FREE", "usage_count": 5, "success_count": 4})
    register_lora(tmp_path, {"lora_id": "l3", "name": "extra_c.safetensors", "base_model": "wan2.1", "task_kind": "video", "recommended_weight": 0.7, "license_status": "VERIFIED_FREE"})
    register_lora(tmp_path, {"lora_id": "l4", "name": "wrong_base.safetensors", "base_model": "sdxl", "task_kind": "video", "recommended_weight": 0.7, "license_status": "VERIFIED_FREE"})
    register_lora(tmp_path, {"lora_id": "l5", "name": "paid_only.safetensors", "base_model": "wan2.1", "task_kind": "video", "recommended_weight": 0.7, "license_status": "PAID_RESTRICTED"})

    selected = select_compatible_loras(tmp_path, "wan2.1", "video")
    assert len(selected) == 2
    assert {l["name"] for l in selected} == {"style_a.safetensors", "motion_b.safetensors"}
    assert sum(float(l["applied_weight"]) for l in selected) <= 1.4 + 1e-6


def test_concurrent_daily_hard_cap_never_exceeded(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 25.0)

    def worker(i: int) -> bool:
        try:
            r = reserve_quota(tmp_path, "gemini", "job-1", f"shot-{i}", 10.0, request_payload={"i": i}, date_key="2026-11-25")
            commit_quota(tmp_path, r["reservation_id"])
            return True
        except QuotaExhaustedError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(6)))

    assert sum(1 for ok in results if ok) == 2
    summary = get_daily_quota_summary(tmp_path, date_key="2026-11-25")
    assert summary["platforms"]["gemini"]["used"] == 20.0
    assert summary["platforms"]["gemini"]["remaining"] == 5.0


def test_lost_response_unknown_blocks_duplicate_and_reconciles(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 30.0)
    r = reserve_quota(tmp_path, "gemini", "job-unk", "shot-01", 10.0, request_payload={"s": 1}, date_key="2026-11-25")
    mark_quota_unknown(tmp_path, r["reservation_id"])

    with pytest.raises(QuotaUnknownReconcileError):
        reserve_quota(tmp_path, "gemini", "job-unk", "shot-01", 10.0, request_payload={"s": 1}, date_key="2026-11-25")

    reconcile_quota_unknown(tmp_path, r["reservation_id"], succeeded=False)
    summary = get_daily_quota_summary(tmp_path, date_key="2026-11-25")
    assert summary["platforms"]["gemini"]["remaining"] == 30.0


def test_single_platform_exhaustion_falls_back(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 10.0, auto_cloud_enabled=True)
    r = reserve_quota(tmp_path, "gemini", "job-iso", "shot-1", 10.0, request_payload={"k": 1}, date_key="2026-11-25")
    commit_quota(tmp_path, r["reservation_id"])

    # Cloud-only scene defers when quota exhausted
    deferred = evaluate_and_route(
        tmp_path,
        {"scene_type": "epic_vfx", "requires_cloud_model": True, "estimated_cloud_cost": 15.0},
        date_key="2026-11-25",
    )
    assert deferred["route"] == "DEFERRED"
    assert deferred["reason"] == "DAILY_QUOTA_EXHAUSTED"

    # Moderately complex non-cloud-only scene falls back to LOCAL when cloud quota is exhausted
    fb = evaluate_and_route(
        tmp_path,
        {"scene_type": "dialogue", "character_count": 3, "motion_intensity": "medium", "estimated_cloud_cost": 15.0},
        date_key="2026-11-25",
    )
    assert fb["route"] == "LOCAL"
    assert fb["reason"] == "CLOUD_QUOTA_EXHAUSTED_FALLBACK_LOCAL"


def test_quota_reservation_refund_is_tracked(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 50.0)
    reservation = reserve_quota(tmp_path, "gemini", "job-r", "shot-1", 12.0, request_payload={"r": 1}, date_key="2026-11-25")
    assert reservation["status"] == "RESERVED"
    refund_quota(tmp_path, reservation["reservation_id"])
    summary = get_daily_quota_summary(tmp_path, date_key="2026-11-25")
    assert summary["platforms"]["gemini"]["remaining"] == 50.0


def test_gpu_lock_json_pid_parsing_in_kb_and_scheduler(tmp_path: Path):
    lock_file = tmp_path / "auto_production_gpu.lock"
    # Live current PID in JSON format (matches auto_producer.gpu_lock)
    lock_file.write_text(json.dumps({"pid": os.getpid(), "started_at": "2026-11-25T00:00:00Z"}), encoding="utf-8")

    pf = run_production_preflight(tmp_path)
    assert any(f"PID {os.getpid()}" in w["message"] for w in pf["warnings"])

    pre_hib = run_pre_hibernate(tmp_path)
    assert pre_hib["live_gpu_pid"] == os.getpid()
    assert pre_hib["safe_to_hibernate"] is False

    rep_live = attempt_l0_repair(tmp_path, "job-live", {"repair_action": "CLEAR_STALE_GPU_LOCK", "failure_code": "F-GPU-RESOURCE"})
    assert rep_live["repaired"] is False

    # Dead PID in JSON format should be auto-cleared
    lock_file.write_text(json.dumps({"pid": 9999999, "started_at": "2026-11-25T00:00:00Z"}), encoding="utf-8")
    rep_dead = attempt_l0_repair(tmp_path, "job-dead", {"repair_action": "CLEAR_STALE_GPU_LOCK", "failure_code": "F-GPU-RESOURCE"})
    assert rep_dead["repaired"] is True
    assert not lock_file.exists()


def test_experience_persistence_and_end_to_end_hybrid_flow(tmp_path: Path):
    set_platform_quota(tmp_path, "gemini", 100.0, auto_cloud_enabled=True)
    record_experience(
        tmp_path,
        scene_type="action_chase",
        complexity_score=75,
        platform="CLOUD",
        route_reason="COMPLEX_SCENE_DIRECT_CLOUD",
        model_name="seedance-2.5",
        workflow_id="wf-cloud-1",
        lora_ids=["l1"],
        params={"steps": 24, "cfg": 5.0},
        cost_units=12.0,
        duration_s=18.5,
        qc_passed=True,
    )
    reused = lookup_best_experience(tmp_path, "action_chase", 75, platform="CLOUD")
    assert reused is not None
    assert reused["model_name"] == "seedance-2.5"

    decision = evaluate_and_route(
        tmp_path,
        {"scene_type": "action_chase", "character_count": 3, "motion_intensity": "high", "duration_s": 10.0, "estimated_cloud_cost": 12.0},
    )
    assert decision["route"] == "CLOUD"
    assert decision["reused_experience"]["workflow_id"] == "wf-cloud-1"

    summary = get_router_dashboard_summary(tmp_path)
    assert summary["experience_stats"]["cloud_count"] == 1
    assert summary["experience_stats"]["qc_pass_count"] == 1


def test_studio_adaptive_router_http_roundtrip(tmp_path: Path):
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            req = urllib.request.Request(
                f"{base}/api/adaptive-router/quotas",
                data=json.dumps({"platforms": {"gemini": {"daily_limit": 80, "auto_cloud_enabled": True}}}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": base},
                method="PUT",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                put_data = json.loads(resp.read().decode("utf-8"))
                assert put_data["summary"]["quotas"]["gemini"]["daily_limit"] == 80.0

            req2 = urllib.request.Request(
                f"{base}/api/adaptive-router/route",
                data=json.dumps({"scene_type": "epic", "character_count": 3, "motion_intensity": "high", "duration_s": 10.0, "estimated_cloud_cost": 15.0}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": base},
                method="POST",
            )
            with urllib.request.urlopen(req2, timeout=5) as resp2:
                assert resp2.status == 200
                route_data = json.loads(resp2.read().decode("utf-8"))
                assert route_data["route"] == "CLOUD"
        finally:
            srv.shutdown()
            t.join(timeout=2)
