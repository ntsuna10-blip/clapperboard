"""LS5 Persistent Issue Knowledge Base, L0-L3 Self-Healing & Pre-Flight Gate.

Reuses `auto_production.sqlite3`, `production.failure_codes`, and `production.disk_manager`
to convert historical LS3/LS4/LS5 production failures into deterministic L0 rules,
persisted rejected audio archives, and bounded self-healing without LLM token burn.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import uuid
import wave
from typing import Any

from production.auto_producer import FFMPEG_DEFAULT, _connect
from production.disk_manager import volume_summary
from production.failure_codes import FAILURE_CATALOG, MAX_SAME_ERROR_RETRIES, classify_failure

TIERS = ("L0", "L1", "L2", "L3")
FIX_STATUSES = (
    "FIXED_VERIFIED",
    "FIXED_UNWIRED",
    "CANDIDATE",
    "UNFIXED",
    "RECURRING",
    "FALSE_BLOCK",
    "UNKNOWN",
)

# Common Chinese ASR homophone / particle equivalence groups for tolerant voice QC
_ZH_EQUIV_GROUPS: tuple[str, ...] = (
    "猛忙盲蒙",
    "的得地",
    "了啦囉咯",
    "嗎嘛",
    "呢吶",
    "呀啊哇",
    "在再",
    "做作",
    "他她它",
    "那哪",
    "進近",
    "記計",
    "氣汽",
    "期奇",
    "成城程",
    "是事試室世",
    "會回匯",
    "生聲升",
    "光廣",
    "工公功",
    "店點典",
    "機積",
)
_ZH_CHAR_TO_GROUP: dict[str, int] = {
    ch: idx for idx, grp in enumerate(_ZH_EQUIV_GROUPS) for ch in grp
}
_ZH_PARTICLES = frozenset("的得地了啦囉咯嗎嘛呢吶呀啊哇吧喔哦")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS issue_kb_rules_v1 (
            issue_id TEXT PRIMARY KEY,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            stage TEXT NOT NULL,
            tier TEXT NOT NULL,
            failure_code TEXT NOT NULL,
            match_pattern TEXT NOT NULL,
            evidence_paths_json TEXT NOT NULL,
            root_cause TEXT NOT NULL,
            affected_scope TEXT NOT NULL,
            occurrence_count INTEGER NOT NULL DEFAULT 1,
            historical_fix TEXT NOT NULL,
            fix_status TEXT NOT NULL,
            duplicate_charge_risk INTEGER NOT NULL DEFAULT 0,
            reusable_module TEXT NOT NULL,
            auto_detect TEXT NOT NULL,
            auto_repair_action TEXT NOT NULL,
            fallback_action TEXT NOT NULL,
            requeue_condition TEXT NOT NULL,
            verification_method TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS issue_incidents_v1 (
            incident_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            issue_id TEXT NOT NULL,
            tier TEXT NOT NULL,
            failure_code TEXT NOT NULL,
            error_message TEXT NOT NULL,
            context_json TEXT NOT NULL,
            repair_action TEXT NOT NULL,
            repair_outcome TEXT NOT NULL,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            recovered_job INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rejected_audio_archive_v1 (
            archive_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            cue_index INTEGER NOT NULL,
            speaker TEXT NOT NULL,
            expected_text TEXT NOT NULL,
            asr_text TEXT NOT NULL,
            wav_path TEXT NOT NULL,
            wav_sha256 TEXT NOT NULL,
            duration_ms INTEGER NOT NULL,
            rejection_reason TEXT NOT NULL,
            reusable INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """
    )


def _historical_seed_rules() -> list[dict[str, Any]]:
    return [
        {
            "issue_id": "HIST-001",
            "first_seen": "2026-11-21",
            "last_seen": "2026-11-24",
            "stage": "AUDIO_PREP",
            "tier": "L0",
            "failure_code": "F-VOICE-ASR-WARN",
            "match_pattern": "speech recognition or duration did not validate|還忙|homophone",
            "evidence_paths": ["receipts.sqlite3#story_queue_works_v1"],
            "root_cause": "Strict single-ASR exact string match blocked Chinese homophones (e.g. 還猛 vs 還忙) & particles.",
            "affected_scope": "9 formal episodes (8 BLOCKED in story_queue_works_v1)",
            "occurrence_count": 8,
            "historical_fix": "Adopt tolerant Chinese voice QC + retiming without ASR hard-block.",
            "fix_status": "FALSE_BLOCK",
            "duplicate_charge_risk": 1,
            "reusable_module": "production/issue_knowledge_base.py::evaluate_zh_voice_tolerant",
            "auto_detect": "Detect valid PCM WAV with ASR homophone/particle drift",
            "auto_repair_action": "PASS_WITH_WARNING",
            "fallback_action": "Archive WAV and flag only silent/corrupt audio",
            "requeue_condition": "WAV non-silent & duration >= 250ms",
            "verification_method": "tests/test_issue_knowledge_base.py::test_zh_homophone_tolerant",
        },
        {
            "issue_id": "HIST-002",
            "first_seen": "2026-11-22",
            "last_seen": "2026-11-24",
            "stage": "AUDIO_PREP",
            "tier": "L0",
            "failure_code": "F-DIALOGUE-TIME",
            "match_pattern": "crosses shot .* boundary|duration.*exceed|WINDOW_OVERFLOW",
            "evidence_paths": ["production/auto_producer.py", "tests/test_codex_review_regressions.py::test_p0_4"],
            "root_cause": "Spoken WAV duration exceeded 16%-70% of planned shot window or multi-cue sum crossed cut.",
            "affected_scope": "Multi-cue episodes & fast dialogue shots",
            "occurrence_count": 9,
            "historical_fix": "Retime shot frames deterministically from summed cue sample spans + pre-assemble cut check.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/auto_producer.py::_default_audio_prep",
            "auto_detect": "Pre-assemble sample-span boundary check",
            "auto_repair_action": "RETIME_SHOT_FROM_WAV",
            "fallback_action": "Split shot or extend frame budget",
            "requeue_condition": "Every cue end_ms <= shot boundary",
            "verification_method": "tests/test_codex_review_regressions.py::test_p0_4_two_3sec_cues_in_shot1_never_cross_cut",
        },
        {
            "issue_id": "HIST-003",
            "first_seen": "2026-11-21",
            "last_seen": "2026-11-24",
            "stage": "AUDIO_PREP",
            "tier": "L0",
            "failure_code": "F-ASSET-QA",
            "match_pattern": "missing.*wav|rejected.*audio|18.*takes",
            "evidence_paths": ["receipts.sqlite3#voai_voice_trials", "production/queue_voice_recovery.py"],
            "root_cause": "18 historical VOAI takes lacked persisted WAV or rejected takes were not indexed.",
            "affected_scope": "Historical VOAI voiceover takes",
            "occurrence_count": 18,
            "historical_fix": "Persist every generated & rejected WAV by SHA-256 in rejected_audio_archive_v1.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 1,
            "reusable_module": "production/issue_knowledge_base.py::archive_rejected_audio",
            "auto_detect": "Check SHA-256 WAV file presence before any retake",
            "auto_repair_action": "REUSE_ARCHIVED_WAV",
            "fallback_action": "Only regenerate if no valid WAV exists",
            "requeue_condition": "WAV exists and passes PCM decode",
            "verification_method": "tests/test_issue_knowledge_base.py::test_rejected_audio_archive_dedup",
        },
        {
            "issue_id": "HIST-004",
            "first_seen": "2026-11-22",
            "last_seen": "2026-11-25",
            "stage": "PROVIDER_BILLING",
            "tier": "L0",
            "failure_code": "F-DUP-SUBMIT",
            "match_pattern": "duplicate.*charge|REQUEST_SHA_MISMATCH|allow_paid_apis",
            "evidence_paths": ["production/auto_producer.py::record_paid_call", "production/gemini_media_adapters.py"],
            "root_cause": "Check-then-act race on paid receipts could double-bill VOAI/Gemini/Comfy Cloud.",
            "affected_scope": "All paid API adapters",
            "occurrence_count": 2,
            "historical_fix": "Atomic BEGIN IMMEDIATE SUBMITTING reservation before external transport call.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 1,
            "reusable_module": "production/auto_producer.py::record_paid_call",
            "auto_detect": "SQLite BEGIN IMMEDIATE receipt check",
            "auto_repair_action": "REUSE_RECEIPT_OR_BLOCK",
            "fallback_action": "Halt on REQUEST_SHA_MISMATCH",
            "requeue_condition": "Unique request_sha256 & within max_cost",
            "verification_method": "tests/test_gemini_media_adapters.py::test_tc13_concurrent_gemini_budget_exhaustion_is_atomic",
        },
        {
            "issue_id": "HIST-005",
            "first_seen": "2026-11-23",
            "last_seen": "2026-11-25",
            "stage": "CLIPS",
            "tier": "L0",
            "failure_code": "F-LOST",
            "match_pattern": "COMFY_UNKNOWN|unresolved state \\(UNKNOWN|response lost",
            "evidence_paths": ["production/comfy_local_exec.py::_submit_comfy_prompt", "comfy_prompts.json"],
            "root_cause": "Prompt submission response lost or timed out without persisted pre-submit state.",
            "affected_scope": "Flux3 / FastH3 / Comfy Cloud submissions",
            "occurrence_count": 3,
            "historical_fix": "Persist SUBMITTING before /prompt; reconcile output dir before retry.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 1,
            "reusable_module": "production/issue_knowledge_base.py::attempt_l0_repair",
            "auto_detect": "Detect UNKNOWN state in comfy_prompts.json",
            "auto_repair_action": "RECONCILE_COMFY_UNKNOWN",
            "fallback_action": "Halt and escalate to L3 if output ambiguous",
            "requeue_condition": "Confirmed absent from Comfy output & listener idle",
            "verification_method": "tests/test_issue_knowledge_base.py::test_l0_reconcile_comfy_unknown",
        },
        {
            "issue_id": "HIST-006",
            "first_seen": "2026-11-25",
            "last_seen": "2026-11-25",
            "stage": "CLIPS",
            "tier": "L0",
            "failure_code": "F-TIMEOUT",
            "match_pattern": "timed out|900\\.0|354 frames",
            "evidence_paths": ["production/comfy_local_exec.py::ensure_clips", "EP03 clip-03"],
            "root_cause": "Hardcoded 900s clip timeout was too short for 354-frame long shots on 12GB VRAM --lowvram.",
            "affected_scope": "Long FastH3 shots (>150 frames)",
            "occurrence_count": 2,
            "historical_fix": "Scale clip timeout dynamically: max(900.0, native_frames * 6.0).",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/comfy_local_exec.py::ensure_clips",
            "auto_detect": "Check native_frames * 6.0 timeout budget",
            "auto_repair_action": "CIRCUIT_BREAKER_CHECK",
            "fallback_action": "Lower resolution/steps or split long shot",
            "requeue_condition": "Scaled timeout applied & clip-03 reconciled",
            "verification_method": "resumed run review",
        },
        {
            "issue_id": "HIST-007",
            "first_seen": "2026-11-24",
            "last_seen": "2026-11-25",
            "stage": "KEYFRAMES",
            "tier": "L0",
            "failure_code": "F-ASSET-QA",
            "match_pattern": "No module named 'yaml'|missing.*reference|sha256",
            "evidence_paths": ["production/comfy_local_exec.py::FLUX_PY"],
            "root_cause": "Legacy ComfyUI venv lacked yaml/torch; reference staging skipped SHA check.",
            "affected_scope": "Flux3 keyframe stage",
            "occurrence_count": 2,
            "historical_fix": "Point FLUX_PY to Comfy-Desktop venv (H3_PY) & verify ref SHA-256.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/comfy_local_exec.py::ensure_keyframes",
            "auto_detect": "Pre-flight check on H3_PY & reference SHA-256",
            "auto_repair_action": "DRY_RUN_DISK_ARCHIVE",
            "fallback_action": "Halt with ASSET_QA_FAILED",
            "requeue_condition": "Valid PNGs & SHA-256 match",
            "verification_method": "Live Ep 5-9 & EP01-EP02",
        },
        {
            "issue_id": "HIST-008",
            "first_seen": "2026-11-24",
            "last_seen": "2026-11-25",
            "stage": "WORKFLOW",
            "tier": "L0",
            "failure_code": "F-SUBMIT-RESP",
            "match_pattern": "Unsupported workflow JSON|version conflict|409",
            "evidence_paths": ["production/comfy_workflow_studio.py", "studio.py"],
            "root_cause": "ComfyUI UI JSON vs API graph mismatch & concurrent edit overwrite.",
            "affected_scope": "Workflow Studio & Comfy Cloud",
            "occurrence_count": 2,
            "historical_fix": "UI->API converter + expected_version optimistic concurrency (HTTP 409).",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/comfy_workflow_studio.py",
            "auto_detect": "detect_workflow_format & check_compatibility",
            "auto_repair_action": "CIRCUIT_BREAKER_CHECK",
            "fallback_action": "Rollback to previous verified version",
            "requeue_condition": "Acyclic API graph & compatible node catalog",
            "verification_method": "tests/test_v2_workflow_and_providers.py + test_fullstack_studio.py::test_fs10",
        },
        {
            "issue_id": "HIST-009",
            "first_seen": "2026-11-24",
            "last_seen": "2026-11-25",
            "stage": "PLATFORM",
            "tier": "L0",
            "failure_code": "F-GPU-RESOURCE",
            "match_pattern": "gpu_lock|VRAM|CUDA out of memory|stale lock",
            "evidence_paths": ["production/auto_producer.py::gpu_lock", "production/skill_contracts.json"],
            "root_cause": "Crash left stale GPU lock file or concurrent GPU launch caused VRAM OOM on 12GB RTX 5070.",
            "affected_scope": "All local GPU stages",
            "occurrence_count": 2,
            "historical_fix": "PID-aware gpu_lock + serial execution contract.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/issue_knowledge_base.py::attempt_l0_repair",
            "auto_detect": "Check auto_production_gpu.lock PID liveness",
            "auto_repair_action": "CLEAR_STALE_GPU_LOCK",
            "fallback_action": "Defer until live PID exits",
            "requeue_condition": "GPU lock free or stale PID cleared",
            "verification_method": "tests/test_issue_knowledge_base.py::test_l0_clear_stale_gpu_lock",
        },
        {
            "issue_id": "HIST-010",
            "first_seen": "2026-11-25",
            "last_seen": "2026-11-25",
            "stage": "STORAGE",
            "tier": "L0",
            "failure_code": "F-DISK-LOW",
            "match_pattern": "disk|low space|ENOSPC",
            "evidence_paths": ["production/disk_manager.py"],
            "root_cause": "D: drive accumulated 85.98 GB of legacy artifacts and test caches.",
            "affected_scope": "D: NVMe workspace",
            "occurrence_count": 1,
            "historical_fix": "Full-file SHA-256 verified archive migration to the archive root.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/disk_manager.py",
            "auto_detect": "run_production_preflight disk headroom check",
            "auto_repair_action": "DRY_RUN_DISK_ARCHIVE",
            "fallback_action": "Warn user before < 2 GB hard stop",
            "requeue_condition": "Free space >= 2 GB",
            "verification_method": "tests/test_codex_review_regressions.py::test_p0_1_archive_full_per_file_sha_catches_unsampled_tamper",
        },
        {
            "issue_id": "HIST-011",
            "first_seen": "2026-11-25",
            "last_seen": "2026-11-25",
            "stage": "QUEUE",
            "tier": "L0",
            "failure_code": "F-SUBMIT-RESP",
            "match_pattern": "STAGING|not released|WAITING_FOR_START",
            "evidence_paths": ["production/auto_producer.py::import_queue_work"],
            "root_cause": "Unreleased queue work or half-staged imports could enter QUEUED state.",
            "affected_scope": "Queue import & run_all",
            "occurrence_count": 1,
            "historical_fix": "Release gate + atomic STAGING->QUEUED transition.",
            "fix_status": "FIXED_VERIFIED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/auto_producer.py::import_queue_work",
            "auto_detect": "_verify_queue_work_released + STAGING check in run_job",
            "auto_repair_action": "CIRCUIT_BREAKER_CHECK",
            "fallback_action": "Reject unapproved work cleanly",
            "requeue_condition": "Status RELEASED with valid batch_id",
            "verification_method": "tests/test_fullstack_studio.py::test_fs09_import_queue_staging_and_run_rejects_staging",
        },
        {
            "issue_id": "HIST-012",
            "first_seen": "2026-11-25",
            "last_seen": "2026-11-25",
            "stage": "YOUTUBE",
            "tier": "L3",
            "failure_code": "F-QUOTA-AUTH",
            "match_pattern": "QUOTA_EXCEEDED|invalid_grant|OAuth",
            "evidence_paths": ["production/youtube_publisher.py"],
            "root_cause": "YouTube daily upload quota exhaustion or expired OAuth refresh token.",
            "affected_scope": "YouTube auto-publisher",
            "occurrence_count": 0,
            "historical_fix": "Resumable 308 recovery + graceful quota pause + REAUTH_REQUIRED flag.",
            "fix_status": "CANDIDATE",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/youtube_publisher.py",
            "auto_detect": "Detect 403 quotaExceeded or 400 invalid_grant",
            "auto_repair_action": "ESCALATE_L3_PAUSE",
            "fallback_action": "Pause publisher and notify user for OAuth re-auth",
            "requeue_condition": "Valid OAuth token & quota reset",
            "verification_method": "tests/test_youtube_publisher.py (offline mocks; real OAuth pending user)",
        },
        {
            "issue_id": "HIST-013",
            "first_seen": "2026-11-23",
            "last_seen": "2026-11-25",
            "stage": "INTEGRATION",
            "tier": "L2",
            "failure_code": "F-SUBMIT-RESP",
            "match_pattern": "branch.*split|404.*series-plan|StoryQuality\\.keyframe_candidates",
            "evidence_paths": ["docs/asset-recovery/asset_index.json", "v2-trunk-integration"],
            "root_cause": "Features split across the previous integration line, the previous integration line, and the previous integration line.",
            "affected_scope": "Trunk merge & Studio route parity",
            "occurrence_count": 3,
            "historical_fix": "Created isolated codex/v2-trunk-integration worktree & asset_recovery_index.py.",
            "fix_status": "FIXED_UNWIRED",
            "duplicate_charge_risk": 0,
            "reusable_module": "production/asset_recovery_index.py",
            "auto_detect": "asset_recovery_index cross-branch comparison",
            "auto_repair_action": "ESCALATE_L2_CODEX",
            "fallback_action": "Keep isolated worktree until Studio routes wired",
            "requeue_condition": "All trunk tests pass without 404",
            "verification_method": "tests/test_asset_recovery_index.py",
        },
    ]


def _seed_historical_rules(conn: sqlite3.Connection) -> None:
    now = _now_iso()
    for r in _historical_seed_rules():
        conn.execute(
            """
            INSERT OR IGNORE INTO issue_kb_rules_v1
            (issue_id, first_seen, last_seen, stage, tier, failure_code, match_pattern,
             evidence_paths_json, root_cause, affected_scope, occurrence_count, historical_fix,
             fix_status, duplicate_charge_risk, reusable_module, auto_detect, auto_repair_action,
             fallback_action, requeue_condition, verification_method, active, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                r["issue_id"],
                r["first_seen"],
                r["last_seen"],
                r["stage"],
                r["tier"],
                r["failure_code"],
                r["match_pattern"],
                json.dumps(r["evidence_paths"], ensure_ascii=False),
                r["root_cause"],
                r["affected_scope"],
                r["occurrence_count"],
                r["historical_fix"],
                r["fix_status"],
                r["duplicate_charge_risk"],
                r["reusable_module"],
                r["auto_detect"],
                r["auto_repair_action"],
                r["fallback_action"],
                r["requeue_condition"],
                r["verification_method"],
                now,
            ),
        )


def _strip_zh_punct_and_particles(text: str) -> str:
    cleaned = re.sub(r"[\s，。！？、；：「」『』（）(),.!?;:\"'…—-]+", "", text or "")
    return "".join(ch for ch in cleaned if ch not in _ZH_PARTICLES)


def _zh_phonetic_similarity(a: str, b: str) -> float:
    sa = _strip_zh_punct_and_particles(a)
    sb = _strip_zh_punct_and_particles(b)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    n = min(len(sa), len(sb))
    matches = 0
    for i in range(n):
        ca, cb = sa[i], sb[i]
        if ca == cb:
            matches += 1
        elif ca in _ZH_CHAR_TO_GROUP and _ZH_CHAR_TO_GROUP[ca] == _ZH_CHAR_TO_GROUP.get(cb):
            matches += 1
    return matches / max(len(sa), len(sb))


def evaluate_zh_voice_tolerant(
    expected_text: str,
    asr_text: str,
    wav_bytes: bytes,
    *,
    min_rms: float = 80.0,
) -> dict[str, Any]:
    """L0 deterministic Chinese voice QC: never hard-block homophones/particles on valid non-silent WAV."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            frames = wf.getnframes()
            width = wf.getsampwidth()
            channels = wf.getnchannels()
            rate = wf.getframerate()
            pcm = wf.readframes(frames)
    except (wave.Error, EOFError) as exc:
        return {"status": "BLOCK_REAL_DEFECT", "tier": "L0", "reason_code": "AUDIO_DECODE_FAILED", "detail": str(exc)}

    if rate <= 0 or frames <= 0 or width != 2:
        return {"status": "BLOCK_REAL_DEFECT", "tier": "L0", "reason_code": "AUDIO_DECODE_FAILED", "detail": "Invalid PCM16 WAV"}

    duration_ms = round(frames * 1000 / rate)
    sample_count = len(pcm) // 2
    if sample_count == 0:
        return {"status": "BLOCK_REAL_DEFECT", "tier": "L0", "reason_code": "AUDIO_DECODE_FAILED", "detail": "Empty PCM samples"}
    samples = struct.unpack(f"<{sample_count}h", pcm)
    rms = math.sqrt(sum(s * s for s in samples) / sample_count)
    if rms < min_rms:
        return {
            "status": "BLOCK_REAL_DEFECT",
            "tier": "L0",
            "reason_code": "AUDIO_DECODE_FAILED",
            "detail": f"Silent/near-silent audio (rms={rms:.1f} < {min_rms})",
            "duration_ms": duration_ms,
        }
    if duration_ms < 250:
        return {
            "status": "BLOCK_REAL_DEFECT",
            "tier": "L0",
            "reason_code": "DIALOGUE_VALIDATION_FAILED",
            "detail": f"Audio clipped too short ({duration_ms}ms)",
            "duration_ms": duration_ms,
        }

    exp_clean = _strip_zh_punct_and_particles(expected_text)
    asr_clean = _strip_zh_punct_and_particles(asr_text)
    if len(exp_clean) >= 4 and len(asr_clean) == 0:
        return {
            "status": "BLOCK_REAL_DEFECT",
            "tier": "L0",
            "reason_code": "DIALOGUE_VALIDATION_FAILED",
            "detail": "Missing spoken words in ASR output",
            "duration_ms": duration_ms,
        }
    if exp_clean == asr_clean:
        return {"status": "PASS", "tier": "L0", "duration_ms": duration_ms, "rms": round(rms, 1), "similarity": 1.0}

    sim = _zh_phonetic_similarity(expected_text, asr_text)
    len_ratio = len(asr_clean) / max(1, len(exp_clean))
    if sim >= 0.5 or (0.65 <= len_ratio <= 1.4):
        return {
            "status": "PASS_WITH_WARNING",
            "tier": "L0",
            "reason_code": "VOICE_HOMOPHONE_WARNING",
            "detail": f"Tolerated Chinese ASR homophone/particle variance (sim={sim:.2f}, len_ratio={len_ratio:.2f})",
            "duration_ms": duration_ms,
            "rms": round(rms, 1),
            "similarity": round(sim, 3),
        }
    return {
        "status": "BLOCK_REAL_DEFECT",
        "tier": "L0",
        "reason_code": "DIALOGUE_VALIDATION_FAILED",
        "detail": f"Semantic/length mismatch (sim={sim:.2f}, len_ratio={len_ratio:.2f})",
        "duration_ms": duration_ms,
        "rms": round(rms, 1),
    }


def archive_rejected_audio(
    data_dir: Path,
    *,
    job_id: str,
    cue_index: int,
    speaker: str,
    expected_text: str,
    asr_text: str,
    wav_bytes: bytes,
    rejection_reason: str,
    duration_ms: int = 0,
) -> dict[str, Any]:
    """Persist every generated/rejected WAV by SHA-256 so zero paid audio is ever lost."""
    digest = sha256(wav_bytes).hexdigest()
    archive_dir = data_dir / "audio_archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    wav_path = archive_dir / f"{digest}.wav"
    if not wav_path.is_file():
        wav_path.write_bytes(wav_bytes)
    aid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"ls5:audio-archive:{job_id}:{cue_index}:{digest}"))
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        _seed_historical_rules(conn)
        conn.execute(
            """
            INSERT OR IGNORE INTO rejected_audio_archive_v1
            (archive_id, job_id, cue_index, speaker, expected_text, asr_text, wav_path, wav_sha256, duration_ms, rejection_reason, reusable, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (aid, job_id, cue_index, speaker, expected_text, asr_text, str(wav_path), digest, duration_ms, rejection_reason, _now_iso()),
        )
        conn.commit()
    return {"archive_id": aid, "wav_path": str(wav_path), "wav_sha256": digest}


def classify_and_match_rule(
    data_dir: Path,
    *,
    stage: str,
    failure_code: str,
    error_message: str,
) -> dict[str, Any] | None:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        _seed_historical_rules(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT * FROM issue_kb_rules_v1 WHERE active=1 ORDER BY CASE tier WHEN 'L0' THEN 0 WHEN 'L1' THEN 1 WHEN 'L2' THEN 2 ELSE 3 END, issue_id ASC"
        ).fetchall()
    for r in rows:
        pat = r["match_pattern"]
        if (pat and re.search(pat, error_message, re.IGNORECASE)) or (r["failure_code"] == failure_code and r["stage"] == stage):
            return dict(r)
    for r in rows:
        if r["failure_code"] == failure_code:
            return dict(r)
    return None


def record_incident(
    data_dir: Path,
    *,
    job_id: str,
    stage: str,
    failure_code: str,
    error_message: str,
    context: dict[str, Any] | None = None,
    repair_action: str = "",
    repair_outcome: str = "DEFERRED",
    duration_ms: int = 0,
    recovered_job: bool = False,
) -> dict[str, Any]:
    rule = classify_and_match_rule(data_dir, stage=stage, failure_code=failure_code, error_message=error_message)
    issue_id = rule["issue_id"] if rule else "UNKNOWN_INCIDENT"
    tier = rule["tier"] if rule else (FAILURE_CATALOG.get(failure_code, {}).get("tier") or "L2")
    inc_id = str(uuid.uuid4())
    now = _now_iso()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        _seed_historical_rules(conn)
        conn.execute(
            """
            INSERT INTO issue_incidents_v1
            (incident_id, job_id, stage, issue_id, tier, failure_code, error_message, context_json, repair_action, repair_outcome, duration_ms, recovered_job, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                inc_id,
                job_id,
                stage,
                issue_id,
                tier,
                failure_code,
                error_message[:1000],
                json.dumps(context or {}, ensure_ascii=False),
                repair_action or (rule["auto_repair_action"] if rule else "ESCALATE_L2"),
                repair_outcome,
                int(duration_ms),
                int(recovered_job),
                now,
            ),
        )
        if rule is not None:
            conn.execute(
                "UPDATE issue_kb_rules_v1 SET occurrence_count = occurrence_count + 1, last_seen = ?, updated_at = ? WHERE issue_id = ?",
                (now[:10], now, issue_id),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM issue_incidents_v1 WHERE incident_id=?", (inc_id,)).fetchone()
    return dict(row)


def promote_verified_rule(data_dir: Path, rule_spec: dict[str, Any]) -> dict[str, Any]:
    """Crystallize a newly verified fix into a permanent reusable KB rule."""
    now = _now_iso()
    issue_id = str(rule_spec["issue_id"])
    tier = str(rule_spec.get("tier", "L0"))
    if tier not in TIERS:
        raise ValueError(f"Invalid tier: {tier}")
    fix_status = str(rule_spec.get("fix_status", "FIXED_VERIFIED"))
    if fix_status not in FIX_STATUSES:
        raise ValueError(f"Invalid fix_status: {fix_status}")
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO issue_kb_rules_v1
            (issue_id, first_seen, last_seen, stage, tier, failure_code, match_pattern,
             evidence_paths_json, root_cause, affected_scope, occurrence_count, historical_fix,
             fix_status, duplicate_charge_risk, reusable_module, auto_detect, auto_repair_action,
             fallback_action, requeue_condition, verification_method, active, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                issue_id,
                str(rule_spec.get("first_seen", now[:10])),
                now[:10],
                str(rule_spec["stage"]),
                tier,
                str(rule_spec["failure_code"]),
                str(rule_spec["match_pattern"]),
                json.dumps(rule_spec.get("evidence_paths", []), ensure_ascii=False),
                str(rule_spec["root_cause"]),
                str(rule_spec.get("affected_scope", "targeted")),
                int(rule_spec.get("occurrence_count", 1)),
                str(rule_spec["historical_fix"]),
                fix_status,
                int(bool(rule_spec.get("duplicate_charge_risk", False))),
                str(rule_spec.get("reusable_module", "")),
                str(rule_spec.get("auto_detect", "")),
                str(rule_spec["auto_repair_action"]),
                str(rule_spec.get("fallback_action", "ESCALATE_L2")),
                str(rule_spec.get("requeue_condition", "")),
                str(rule_spec.get("verification_method", "")),
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM issue_kb_rules_v1 WHERE issue_id=?", (issue_id,)).fetchone()
    return dict(row)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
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


def _completed_prompt_artifact(ws: Path, slot: str) -> Path | None:
    if slot.startswith("shot-") and slot.endswith("-start"):
        return ws / "keyframes" / f"{slot}.png"
    if slot.startswith("clip-"):
        return ws / "clips" / f"shot-{slot[len('clip-'):]}.mp4"
    return None


def _invalid_completed_slots(ws: Path, prompts: dict[str, Any]) -> dict[str, str]:
    """COMPLETED Comfy receipts whose artifact is missing or fails validation (D02)."""
    from production.comfy_local_exec import _is_valid_png, _valid_video

    missing: dict[str, str] = {}
    for slot, entry in prompts.items():
        if not isinstance(entry, dict) or entry.get("status") != "COMPLETED":
            continue
        artifact = _completed_prompt_artifact(ws, slot)
        if artifact is None:
            continue
        try:
            valid = _is_valid_png(artifact) if artifact.suffix == ".png" else _valid_video(artifact)
        except (OSError, subprocess.SubprocessError):
            valid = False
        if not valid:
            missing[slot] = str(artifact)
    return missing


REGENERATE_SLOT_BUDGET = 1
_REGENERABLE_SLOT = re.compile(r"(shot-\d{2}-start|clip-\d{2})")
_UNRESOLVED_PROMPT_STATES = ("SUBMITTING", "SUBMITTED", "UNKNOWN")


def _regenerate_slots(data_dir: Path, job_id: str, incident: dict[str, Any]) -> dict[str, Any]:
    """L1 REGENERATE_SLOT: quarantine only the named slots so the per-slot loop re-renders them.

    Each slot may be regenerated at most REGENERATE_SLOT_BUDGET times per job; a slot with
    an unresolved Comfy receipt is never touched (reconcile first). The rejected take is
    moved to <workspace>/repair-quarantine/, never deleted, and comfy_prompts.json marks
    the slot REGENERATE with an attempt number the executors fold into the seed.
    """
    action = "REGENERATE_SLOT"
    raw = incident.get("slots") if incident.get("slots") is not None else [incident.get("slot")]
    slots = [str(s) for s in raw] if isinstance(raw, (list, tuple)) else []
    if not slots or any(not _REGENERABLE_SLOT.fullmatch(s) for s in slots):
        return {"repaired": False, "action": action, "tier": "L3", "detail": f"Invalid slot list: {raw!r}"}
    with _connect(data_dir) as conn:
        row = conn.execute("SELECT workspace_dir FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        return {"repaired": False, "action": action, "tier": "L3", "detail": "Job not found"}
    ws = Path(row["workspace_dir"])
    cp = ws / "comfy_prompts.json"
    prompts = json.loads(cp.read_text(encoding="utf-8")) if cp.is_file() else {}
    for slot in slots:
        entry = prompts.get(slot) if isinstance(prompts.get(slot), dict) else {}
        if entry.get("status") in _UNRESOLVED_PROMPT_STATES:
            return {"repaired": False, "action": action, "tier": "L1",
                    "detail": f"{slot} has unresolved state {entry['status']}; run RECONCILE_COMFY_UNKNOWN first"}
        if int(entry.get("regenerate_attempt") or 0) >= REGENERATE_SLOT_BUDGET:
            return {"repaired": False, "action": action, "tier": "L2",
                    "detail": f"{slot} already used its {REGENERATE_SLOT_BUDGET} regeneration attempt(s)"}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    quarantine = ws / "repair-quarantine"
    moved: dict[str, str] = {}
    for slot in slots:
        artifact = _completed_prompt_artifact(ws, slot)
        if artifact is not None and artifact.is_file():
            quarantine.mkdir(parents=True, exist_ok=True)
            target = quarantine / f"{stamp}-{artifact.name}"
            os.replace(artifact, target)
            moved[slot] = str(target)
        previous = prompts.get(slot) if isinstance(prompts.get(slot), dict) else {}
        prompts[slot] = {"prompt_id": "", "status": "REGENERATE",
                         "regenerate_attempt": int(previous.get("regenerate_attempt") or 0) + 1}
    tmp = ws / ".comfy_prompts.json.tmp"
    tmp.write_text(json.dumps(prompts, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, cp)
    return {"repaired": True, "action": action, "tier": "L1", "cleared_slots": slots, "quarantined": moved}


def attempt_l0_repair(
    data_dir: Path,
    job_id: str,
    incident: dict[str, Any],
    *,
    comfy_output_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute deterministic L0 self-healing without LLM calls."""
    action = str(incident.get("repair_action") or "")
    failure_code = str(incident.get("failure_code") or "")

    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        recent = conn.execute(
            "SELECT failure_code FROM issue_incidents_v1 WHERE job_id=? ORDER BY created_at DESC LIMIT ?",
            (job_id, MAX_SAME_ERROR_RETRIES),
        ).fetchall()
    if len(recent) >= MAX_SAME_ERROR_RETRIES and all(r[0] == failure_code for r in recent):
        return {
            "repaired": False,
            "action": "CIRCUIT_BREAKER_TRIPPED",
            "tier": "L2",
            "reason": f"Circuit breaker tripped after {MAX_SAME_ERROR_RETRIES} consecutive {failure_code} failures",
        }

    if action == "CLEAR_STALE_GPU_LOCK":
        lock_file = data_dir / "auto_production_gpu.lock"
        if not lock_file.exists():
            return {"repaired": True, "action": action, "tier": "L0", "detail": "Lock already free"}
        pid = _read_lock_pid(lock_file)
        if pid > 0 and _pid_alive(pid):
            return {"repaired": False, "action": action, "tier": "L0", "detail": f"Lock held by live PID {pid}"}
        lock_file.unlink(missing_ok=True)
        return {"repaired": True, "action": action, "tier": "L0", "detail": f"Cleared stale GPU lock (dead pid={pid})"}

    if action == "RECONCILE_COMPLETED_ARTIFACT":
        with _connect(data_dir) as conn:
            row = conn.execute("SELECT workspace_dir FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            return {"repaired": False, "action": action, "tier": "L3", "detail": "Job not found"}
        ws = Path(row["workspace_dir"])
        cp = ws / "comfy_prompts.json"
        if not cp.is_file():
            return {"repaired": True, "action": action, "tier": "L0", "detail": "No comfy_prompts.json present"}
        prompts = json.loads(cp.read_text(encoding="utf-8"))
        unbacked = _invalid_completed_slots(ws, prompts)
        if not unbacked:
            return {"repaired": True, "action": action, "tier": "L0", "detail": "Every COMPLETED slot has a valid artifact"}
        if comfy_output_dir is not None and comfy_output_dir.is_dir():
            prefix = f"ap-{job_id[:8]}"
            found = list(comfy_output_dir.glob(f"{prefix}*"))
            if found:
                return {"repaired": False, "action": action, "tier": "L3", "detail": f"Ambiguous outputs exist: {[p.name for p in found]}"}
        for slot in unbacked:
            del prompts[slot]
        cp.write_text(json.dumps(prompts, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"repaired": True, "action": action, "tier": "L0", "cleared_slots": sorted(unbacked)}

    if action == "RECONCILE_COMFY_UNKNOWN":
        with _connect(data_dir) as conn:
            row = conn.execute("SELECT workspace_dir FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            return {"repaired": False, "action": action, "tier": "L3", "detail": "Job not found"}
        ws = Path(row["workspace_dir"])
        cp = ws / "comfy_prompts.json"
        if not cp.is_file():
            return {"repaired": True, "action": action, "tier": "L0", "detail": "No comfy_prompts.json present"}
        prompts = json.loads(cp.read_text(encoding="utf-8"))
        unbacked = _invalid_completed_slots(ws, prompts)
        if unbacked:
            # D02: a COMPLETED receipt with no valid artifact still wedges the job;
            # never report it repaired from the UNKNOWN-only action.
            return {
                "repaired": False,
                "action": action,
                "tier": "L0",
                "detail": f"COMPLETED slots have no valid artifact: {sorted(unbacked)}; run RECONCILE_COMPLETED_ARTIFACT",
                "unbacked_completed_slots": sorted(unbacked),
            }
        unknown_slots = [k for k, v in prompts.items() if isinstance(v, dict) and v.get("status") == "UNKNOWN"]
        if not unknown_slots:
            return {"repaired": True, "action": action, "tier": "L0", "detail": "No UNKNOWN prompt slots"}
        if comfy_output_dir is not None and comfy_output_dir.is_dir():
            prefix = f"ap-{job_id[:8]}"
            found = list(comfy_output_dir.glob(f"{prefix}*"))
            if found:
                return {"repaired": False, "action": action, "tier": "L3", "detail": f"Ambiguous outputs exist: {[p.name for p in found]}"}
        for slot in unknown_slots:
            del prompts[slot]
        cp.write_text(json.dumps(prompts, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"repaired": True, "action": action, "tier": "L0", "cleared_slots": unknown_slots}

    if action == "REGENERATE_SLOT":
        return _regenerate_slots(data_dir, job_id, incident)

    if action == "DRY_RUN_DISK_ARCHIVE":
        vols = volume_summary(("D", "F"))
        return {"repaired": True, "action": action, "tier": "L0", "disk": {"volumes": vols}}

    return {"repaired": False, "action": action or "NONE", "tier": str(incident.get("tier") or "L2"), "detail": "Requires higher tier"}


def run_production_preflight(
    data_dir: Path,
    job_id: str | None = None,
    *,
    min_disk_free_gb: float = 20.0,
) -> dict[str, Any]:
    """Deterministic L0 pre-flight check before GPU or paid calls; separates hard blockers from warnings."""
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if not FFMPEG_DEFAULT.is_file():
        blockers.append({"code": "F-AUDIO-MIX", "message": f"FFmpeg missing at {FFMPEG_DEFAULT}"})

    try:
        vols = volume_summary(("D", "F"))
        d_drive = next((v for v in vols if v.get("drive") == "D" and v.get("exists")), None)
        if d_drive is not None:
            free_gb = float(d_drive.get("free_gb", 0.0))
            if free_gb < 2.0:
                blockers.append({"code": "F-DISK-LOW", "message": f"D: critically low ({free_gb:.2f} GB < 2.0 GB)"})
            elif free_gb < min_disk_free_gb:
                warnings.append({"code": "F-DISK-LOW", "message": f"D: free space {free_gb:.2f} GB < {min_disk_free_gb} GB"})
    except Exception:
        pass

    lock_file = data_dir / "auto_production_gpu.lock"
    if lock_file.exists():
        pid = _read_lock_pid(lock_file)
        if pid > 0 and _pid_alive(pid):
            warnings.append({"code": "F-GPU-RESOURCE", "message": f"GPU lock active (PID {pid})"})
        else:
            warnings.append({"code": "F-GPU-RESOURCE", "message": f"Stale GPU lock detected (dead PID {pid}); L0 auto-clearable"})

    reusable_counts = {"dialogue_wavs": 0, "keyframes": 0, "clips": 0}
    if job_id is not None:
        with _connect(data_dir) as conn:
            row = conn.execute("SELECT * FROM auto_jobs_v1 WHERE job_id=?", (job_id,)).fetchone()
            if row is not None:
                ws = Path(row["workspace_dir"])
                if not ((ws / "inputs" / "story_spec.json").is_file() or (ws / "inputs" / "story_request.json").is_file()):
                    blockers.append({"code": "F-ASSET-QA", "message": "Missing story_spec.json / story_request.json"})
                reusable_counts["dialogue_wavs"] = len(list((ws / "inputs" / "dialogue").glob("*.wav"))) if (ws / "inputs" / "dialogue").is_dir() else 0
                reusable_counts["keyframes"] = len(list((ws / "keyframes").glob("*.png"))) if (ws / "keyframes").is_dir() else 0
                reusable_counts["clips"] = len(list((ws / "clips").glob("*.mp4"))) if (ws / "clips").is_dir() else 0
                cp = ws / "comfy_prompts.json"
                if cp.is_file():
                    try:
                        prompts = json.loads(cp.read_text(encoding="utf-8"))
                        unk = [k for k, v in prompts.items() if isinstance(v, dict) and v.get("status") == "UNKNOWN"]
                        if unk:
                            blockers.append({"code": "F-LOST", "message": f"Unreconciled UNKNOWN Comfy slots: {unk}"})
                        unbacked = _invalid_completed_slots(ws, prompts)
                        if unbacked:
                            blockers.append({
                                "code": "F-ASSET-QA",
                                "message": f"COMPLETED Comfy slots have missing/invalid artifacts: {sorted(unbacked)}; L0 repair RECONCILE_COMPLETED_ARTIFACT",
                            })
                    except json.JSONDecodeError:
                        pass
            unk_paid = conn.execute(
                "SELECT item_key FROM paid_receipts_v1 WHERE job_id=? AND status='UNKNOWN'",
                (job_id,),
            ).fetchall()
            if unk_paid:
                blockers.append({"code": "F-DUP-SUBMIT", "message": f"Unresolved UNKNOWN paid receipts: {[r[0] for r in unk_paid]}"})

    return {
        "ok": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "reusable_assets": reusable_counts,
    }


def list_kb_summary(data_dir: Path) -> dict[str, Any]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        _seed_historical_rules(conn)
        conn.commit()
        rules = [dict(r) for r in conn.execute("SELECT * FROM issue_kb_rules_v1 ORDER BY issue_id ASC").fetchall()]
        incidents = [dict(r) for r in conn.execute("SELECT * FROM issue_incidents_v1 ORDER BY created_at DESC LIMIT 50").fetchall()]
        archived_audio = int(conn.execute("SELECT COUNT(*) FROM rejected_audio_archive_v1").fetchone()[0])

    l0_count = sum(1 for r in rules if r["tier"] == "L0")
    verified_count = sum(1 for r in rules if r["fix_status"] in ("FIXED_VERIFIED", "FALSE_BLOCK"))
    return {
        "total_rules": len(rules),
        "l0_rules": l0_count,
        "l0_coverage_ratio": round(l0_count / len(rules), 4) if rules else 0.0,
        "verified_rules": verified_count,
        "incident_count": len(incidents),
        "archived_rejected_audio_count": archived_audio,
        "rules": rules,
        "recent_incidents": incidents,
    }


def export_markdown_report(data_dir: Path, out_dir: Path) -> dict[str, Any]:
    summary = list_kb_summary(data_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "issue_kb_export.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# LS5 歷史產片問題清冊與 L0–L3 自動化修復報告",
        "",
        f"- **資料目錄**：`{data_dir}`",
        f"- **知識庫規則總數**：**{summary['total_rules']}**（L0 零 Token 自動化規則：**{summary['l0_rules']}**，覆蓋率 **{summary['l0_coverage_ratio'] * 100:.1f}%**）",
        f"- **已驗證 / 解除誤阻擋規則**：**{summary['verified_rules']}**｜**已保留拒收/異常音檔**：**{summary['archived_rejected_audio_count']}**",
        "",
        "## 一、歷史產片問題清冊與現況",
        "",
        "| ID | 階段 | 層級 | 代碼 | 現況分類 | 發生次數 | 重複扣點風險 | 自動偵測與修復 | 可重用模組 |",
        "|---|---|---|---|---|---:|---:|---|---|",
    ]
    for r in summary["rules"]:
        lines.append(
            f"| `{r['issue_id']}` | {r['stage']} | `{r['tier']}` | `{r['failure_code']}` | `{r['fix_status']}` | "
            f"{r['occurrence_count']} | {'Y' if r['duplicate_charge_risk'] else 'N'} | `{r['auto_repair_action']}` | `{r['reusable_module']}` |"
        )
    lines.extend([
        "",
        "## 二、日常 CLI 操作（零 LLM Token）",
        "",
        "```powershell",
        "# 1. 產片前預檢",
        f".venv\\Scripts\\python.exe -m production.issue_knowledge_base preflight --data-dir {data_dir}",
        "# 2. 檢視歷史問題知識庫與覆蓋率",
        f".venv\\Scripts\\python.exe -m production.issue_knowledge_base inventory --data-dir {data_dir}",
        "```",
    ])
    (out_dir / "HISTORICAL_ISSUES_AND_SELF_HEALING_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Issue Knowledge Base & L0 Pre-Flight CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("inventory", "preflight", "incidents", "export-report"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, required=True)
        if name == "preflight":
            p.add_argument("--job-id", type=str, default=None)
        if name == "export-report":
            p.add_argument("--out-dir", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "inventory":
        print(json.dumps(list_kb_summary(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "preflight":
        print(json.dumps(run_production_preflight(args.data_dir, args.job_id), ensure_ascii=False, indent=2))
    elif args.cmd == "incidents":
        print(json.dumps(list_kb_summary(args.data_dir)["recent_incidents"], ensure_ascii=False, indent=2))
    elif args.cmd == "export-report":
        print(json.dumps(export_markdown_report(args.data_dir, args.out_dir), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
