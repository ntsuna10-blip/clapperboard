"""Tests for production.issue_knowledge_base, tolerant Chinese voice QC, L0 self-healing, and pre-flight."""

from __future__ import annotations

import io
import json
import math
from pathlib import Path
import struct
import subprocess
import threading
import urllib.request
import wave

import pytest

from production.auto_producer import AutoStageError, FFMPEG_DEFAULT, _connect, create_job, run_job
from production.failure_codes import MAX_SAME_ERROR_RETRIES
from production.issue_knowledge_base import (
    FIX_STATUSES,
    TIERS,
    archive_rejected_audio,
    attempt_l0_repair,
    evaluate_zh_voice_tolerant,
    export_markdown_report,
    list_kb_summary,
    promote_verified_rule,
    record_incident,
    run_production_preflight,
)
from receipts import Receipts
from studio import StudioServer


def _make_pcm_wav(duration_ms: int = 800, amp: int = 8000, rate: int = 48000) -> bytes:
    n = int(rate * duration_ms / 1000)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        frames = bytearray()
        for i in range(n):
            val = int(amp * math.sin(2 * math.pi * 440.0 * i / rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def test_kb01_seeded_inventory_and_zh_homophone_tolerant(tmp_path: Path) -> None:
    summary = list_kb_summary(tmp_path)
    assert summary["total_rules"] >= 13
    for r in summary["rules"]:
        assert r["tier"] in TIERS
        assert r["fix_status"] in FIX_STATUSES

    wav_ok = _make_pcm_wav(duration_ms=900, amp=8000)
    # Historical famous case: "還猛" misrecognized by ASR as "還忙" -> MUST NOT hard-block
    res_warn = evaluate_zh_voice_tolerant("這台機器還猛的喔", "這台機器還忙的", wav_ok)
    assert res_warn["status"] == "PASS_WITH_WARNING"
    assert res_warn["tier"] == "L0"
    assert res_warn["reason_code"] == "VOICE_HOMOPHONE_WARNING"

    # Silent or corrupt WAV MUST still block
    wav_silent = _make_pcm_wav(duration_ms=900, amp=0)
    res_silent = evaluate_zh_voice_tolerant("這台機器還猛的喔", "這台機器還猛的喔", wav_silent)
    assert res_silent["status"] == "BLOCK_REAL_DEFECT"
    res_bad = evaluate_zh_voice_tolerant("測試", "測試", b"NOT_A_WAV")
    assert res_bad["status"] == "BLOCK_REAL_DEFECT"


def test_kb02_rejected_audio_archive_dedup_and_rule_promotion(tmp_path: Path) -> None:
    wav_bytes = _make_pcm_wav(duration_ms=700, amp=5000)
    a1 = archive_rejected_audio(
        tmp_path,
        job_id="job-1",
        cue_index=0,
        speaker="阿哲",
        expected_text="還猛",
        asr_text="還忙",
        wav_bytes=wav_bytes,
        rejection_reason="HOMOPHONE_REVIEW",
        duration_ms=700,
    )
    a2 = archive_rejected_audio(
        tmp_path,
        job_id="job-1",
        cue_index=0,
        speaker="阿哲",
        expected_text="還猛",
        asr_text="還忙",
        wav_bytes=wav_bytes,
        rejection_reason="HOMOPHONE_REVIEW",
        duration_ms=700,
    )
    assert Path(a1["wav_path"]).is_file()
    assert a1["wav_sha256"] == a2["wav_sha256"]
    assert list_kb_summary(tmp_path)["archived_rejected_audio_count"] == 1

    promoted = promote_verified_rule(
        tmp_path,
        {
            "issue_id": "CUSTOM-001",
            "stage": "CLIPS",
            "tier": "L0",
            "failure_code": "F-TIMEOUT",
            "match_pattern": "custom-oom",
            "root_cause": "Synthetic OOM rule",
            "historical_fix": "Reduce steps",
            "auto_repair_action": "CIRCUIT_BREAKER_CHECK",
        },
    )
    assert promoted["issue_id"] == "CUSTOM-001"


def test_kb03_l0_self_healing_gpu_lock_comfy_unknown_and_circuit_breaker(tmp_path: Path) -> None:
    lock_file = tmp_path / "auto_production_gpu.lock"
    lock_file.write_text("99999999", encoding="utf-8")
    rep_lock = attempt_l0_repair(tmp_path, "job-x", {"repair_action": "CLEAR_STALE_GPU_LOCK", "failure_code": "F-GPU-RESOURCE"})
    assert rep_lock["repaired"] is True
    assert not lock_file.exists()

    job = create_job(tmp_path, "UnknownComfyJob", topic="test")
    ws = Path(job["workspace_dir"])
    (ws / "comfy_prompts.json").write_text(json.dumps({"clip-03": {"prompt_id": "p-3", "status": "UNKNOWN"}}), encoding="utf-8")
    comfy_out = tmp_path / "comfy_out"
    comfy_out.mkdir()
    rep_unk = attempt_l0_repair(
        tmp_path,
        job["job_id"],
        {"repair_action": "RECONCILE_COMFY_UNKNOWN", "failure_code": "F-LOST"},
        comfy_output_dir=comfy_out,
    )
    assert rep_unk["repaired"] is True
    assert "clip-03" not in json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))

    for _ in range(MAX_SAME_ERROR_RETRIES):
        record_incident(tmp_path, job_id=job["job_id"], stage="CLIPS", failure_code="F-TIMEOUT", error_message="timed out")
    rep_cb = attempt_l0_repair(tmp_path, job["job_id"], {"repair_action": "CIRCUIT_BREAKER_CHECK", "failure_code": "F-TIMEOUT"})
    assert rep_cb["repaired"] is False
    assert rep_cb["action"] == "CIRCUIT_BREAKER_TRIPPED"


def test_kb04_preflight_end_to_end_mux_and_studio_routes(tmp_path: Path) -> None:
    job = create_job(tmp_path, "E2EKbJob", topic="test")
    ws = Path(job["workspace_dir"])

    # Synthetic valid 1-sec WAVs and silent 4-sec MP4 clips for real FFmpeg mux + QC
    wav_bytes = _make_pcm_wav(duration_ms=1000, amp=6000)
    spec = json.loads((ws / "inputs" / "story_spec.json").read_text(encoding="utf-8"))
    for i in range(len(spec["dialogue"])):
        (ws / "inputs" / "dialogue" / f"line-{i:04d}.wav").write_bytes(wav_bytes)
    for n in range(1, 9):
        clip = ws / "clips" / f"shot-{n:02d}.mp4"
        subprocess.run(
            [str(FFMPEG_DEFAULT), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=navy:s=576x1024:r=24:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)],
            check=True,
            timeout=30,
        )

    pf = run_production_preflight(tmp_path, job["job_id"])
    assert pf["ok"] is True
    assert pf["reusable_assets"]["clips"] == 8

    out_job = run_job(tmp_path, job["job_id"])
    assert out_job["status"] == "COMPLETED"
    assert Path(out_job["output_mp4"]).is_file()

    # Incident recording on a failing job + Studio GET endpoints
    fail_job = create_job(tmp_path, "FailKbJob", topic="fail")

    def boom(_j, _d):
        raise AutoStageError("COMFY_TIMEOUT", "simulated timeout")

    res_fail = run_job(tmp_path, fail_job["job_id"], executors={"AUDIO_PREP": boom})
    assert res_fail["status"] == "FAILED"
    assert list_kb_summary(tmp_path)["incident_count"] >= 1

    out_dir = tmp_path / "report_out"
    export_markdown_report(tmp_path, out_dir)
    assert (out_dir / "HISTORICAL_ISSUES_AND_SELF_HEALING_REPORT.md").is_file()

    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"{srv.origin}/api/auto-production/issues", timeout=5) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
                assert data["total_rules"] >= 13
            with urllib.request.urlopen(f"{srv.origin}/api/auto-production/preflight?job_id={job['job_id']}", timeout=5) as resp:
                assert resp.status == 200
                pf_http = json.loads(resp.read().decode("utf-8"))
                assert pf_http["ok"] is True
        finally:
            srv.shutdown()
            t.join(timeout=2)


def test_kb05_l1_regenerate_slot_is_scoped_bounded_and_breaker_guarded(tmp_path: Path) -> None:
    job = create_job(tmp_path, "RegenJob", topic="test")
    ws = Path(job["workspace_dir"])
    for n in (1, 2):
        (ws / "clips" / f"shot-{n:02d}.mp4").write_bytes(b"clip-%d" % n)
    (ws / "comfy_prompts.json").write_text(json.dumps({
        "clip-01": {"prompt_id": "p1", "status": "COMPLETED"},
        "clip-02": {"prompt_id": "p2", "status": "COMPLETED", "request_sha256": "x"},
    }), encoding="utf-8")
    incident = {"repair_action": "REGENERATE_SLOT", "failure_code": "F-ASSET-QA", "slots": ["clip-02"]}

    rep = attempt_l0_repair(tmp_path, job["job_id"], incident)
    assert rep["repaired"] is True and rep["tier"] == "L1" and rep["cleared_slots"] == ["clip-02"]
    assert (ws / "clips" / "shot-01.mp4").read_bytes() == b"clip-1"
    assert not (ws / "clips" / "shot-02.mp4").exists()
    assert Path(rep["quarantined"]["clip-02"]).read_bytes() == b"clip-2"
    prompts = json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))
    assert prompts["clip-01"]["status"] == "COMPLETED"
    assert prompts["clip-02"] == {"prompt_id": "", "status": "REGENERATE", "regenerate_attempt": 1}

    # Bounded: the slot already used its one regeneration.
    again = attempt_l0_repair(tmp_path, job["job_id"], incident)
    assert again["repaired"] is False and again["tier"] == "L2"

    # Never touches a slot with an unresolved Comfy receipt or an invalid slot name.
    prompts["clip-01"]["status"] = "UNKNOWN"
    (ws / "comfy_prompts.json").write_text(json.dumps(prompts), encoding="utf-8")
    unk = attempt_l0_repair(tmp_path, job["job_id"], {**incident, "slots": ["clip-01"]})
    assert unk["repaired"] is False and "unresolved" in unk["detail"]
    assert (ws / "clips" / "shot-01.mp4").is_file()
    bad = attempt_l0_repair(tmp_path, job["job_id"], {**incident, "slots": ["../x"]})
    assert bad["repaired"] is False and bad["tier"] == "L3"

    # Existing circuit breaker wins over the L1 action.
    for _ in range(MAX_SAME_ERROR_RETRIES):
        record_incident(tmp_path, job_id=job["job_id"], stage="CLIPS", failure_code="F-ASSET-QA", error_message="drift")
    prompts["clip-01"]["status"] = "COMPLETED"
    (ws / "comfy_prompts.json").write_text(json.dumps(prompts), encoding="utf-8")
    tripped = attempt_l0_repair(tmp_path, job["job_id"], {**incident, "slots": ["clip-01"]})
    assert tripped["action"] == "CIRCUIT_BREAKER_TRIPPED"
    assert (ws / "clips" / "shot-01.mp4").read_bytes() == b"clip-1"
