"""Unified pluggable AI Provider Hub, 6 execution modes, and usage ledger."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Any

from production.auto_producer import FORMAL_DB_DEFAULT, _connect

import release_env
EXECUTION_MODES: dict[str, dict[str, Any]] = {
    "automated": {
        "label": "自動化模式",
        "description": "日常批次產片，優先使用確定性程式與快取，開發代理 Token = 0。",
        "default_paid": False,
        "routing": {
            "script": "skills_engine", "storyboard": "skills_engine", "image": "local_comfyui",
            "voice": "local_llm", "video": "local_comfyui", "music": "skills_engine",
            "subtitles": "skills_engine", "assemble": "skills_engine",
        },
    },
    "local_ai": {
        "label": "本機 AI 模式",
        "description": "劇本、分鏡與字幕走既有 Skills，配音使用本機 VoxCPM2，生圖生影使用本機 ComfyUI。",
        "default_paid": False,
        "routing": {
            "script": "skills_engine", "storyboard": "skills_engine", "image": "local_comfyui",
            "voice": "local_llm", "video": "local_comfyui", "music": "skills_engine",
            "subtitles": "skills_engine", "assemble": "skills_engine",
        },
    },
    "hybrid_ai": {
        "label": "本機與雲端混合模式",
        "description": "日常階段在本機執行，高階生圖按需調用 Gemini。",
        "default_paid": True,
        "routing": {
            "script": "skills_engine", "storyboard": "gemini", "image": "gemini",
            "voice": "local_llm", "video": "local_comfyui", "music": "skills_engine",
            "subtitles": "gemini", "assemble": "skills_engine",
        },
    },
    "ai_enhanced": {
        "label": "AI 增強模式",
        "description": "高階創作、導演分析與多模態檢查啟用 Claude / Gemini。",
        "default_paid": True,
        "routing": {
            "script": "claude", "storyboard": "gemini", "image": "gemini",
            "voice": "local_llm", "video": "local_comfyui", "music": "skills_engine",
            "subtitles": "gemini", "assemble": "skills_engine",
        },
    },
    "agent_ops": {
        "label": "Agent 操作模式",
        "description": "允許 Codex / Claude Code / Gemini CLI 透過 CLI/MCP 自主操作與調優。",
        "default_paid": True,
        "routing": {
            "script": "codex", "storyboard": "codex", "image": "gemini",
            "voice": "local_llm", "video": "local_comfyui", "music": "skills_engine",
            "subtitles": "codex", "assemble": "skills_engine",
        },
    },
    "dev_maintenance": {
        "label": "開發維護模式",
        "description": "僅用於新功能開發、模型升級與未知程式缺陷修復。",
        "default_paid": False,
        "routing": {
            "script": "codex", "storyboard": "codex", "image": "local_comfyui",
            "voice": "local_llm", "video": "local_comfyui", "music": "skills_engine",
            "subtitles": "skills_engine", "assemble": "skills_engine",
        },
    },
}

PAID_PROVIDERS = frozenset({"codex", "claude", "gemini"})
COST_STATUSES = frozenset({"FREE_LOCAL", "ESTIMATED", "RECORDED", "UNKNOWN"})


def _ensure_v2_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS usage_ledger_v1 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            stage TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL,
            cost_status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def _read_formal_provider_prefs(formal_db_path: Path) -> dict[str, dict[str, Any]]:
    if not formal_db_path.is_file():
        return {}
    uri = f"file:{formal_db_path.as_posix()}?mode=ro"
    out: dict[str, dict[str, Any]] = {}
    try:
        with sqlite3.connect(uri, uri=True, timeout=1.5) as conn:
            rows = conn.execute(
                "SELECT provider, enabled, max_cost, protected_key IS NOT NULL FROM provider_preferences_v1"
            ).fetchall()
            for prov, enabled, max_cost, has_key in rows:
                out[str(prov)] = {
                    "enabled": bool(enabled),
                    "max_cost": int(max_cost),
                    "has_dpapi_key": bool(has_key),
                }
    except sqlite3.Error:
        pass
    return out


def detect_providers(
    data_dir: Path | None = None,
    formal_db_path: Path = FORMAL_DB_DEFAULT,
) -> list[dict[str, Any]]:
    """Honest capability & connection discovery across the remaining LS5 AI/workflow providers."""
    prefs = _read_formal_provider_prefs(formal_db_path)
    repo_root = Path(__file__).resolve().parent.parent
    skills_dir = repo_root / ".agents" / "skills"
    skill_count = len([d for d in skills_dir.iterdir() if d.is_dir()]) if skills_dir.is_dir() else 0

    return [
        {
            "id": "codex",
            "name": "Codex CLI / Agent",
            "tier": "dev_and_agent",
            "paid": True,
            "cli_found": shutil.which("codex") is not None,
            "dpapi_key_configured": prefs.get("openai", {}).get("has_dpapi_key", False),
            "capabilities": ["dev", "cli", "mcp", "workflow_optimization"],
        },
        {
            "id": "claude",
            "name": "Claude / Claude Code",
            "tier": "external_ai",
            "paid": True,
            "cli_found": shutil.which("claude") is not None,
            "capabilities": ["script", "director", "long_form_creative", "workflow_analysis"],
        },
        {
            "id": "gemini",
            "name": "Gemini / Gemini CLI",
            "tier": "external_ai",
            "paid": True,
            "cli_found": shutil.which("gemini") is not None,
            "dpapi_key_configured": prefs.get("gemini", {}).get("has_dpapi_key", False),
            "capabilities": ["multimodal_analysis", "script", "asset_review"],
        },
        {
            "id": "local_comfyui",
            "name": "本機 ComfyUI (Flux3 0.45.0 / FastH3 0.46.0)",
            "tier": "local_gpu",
            "paid": False,
            "flux3_installed": (release_env.tools("comfyui") / "main.py").is_file(),
            "fasth3_installed": (Path.home() / "AppData" / "Local" / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI" / "ComfyUI" / "main.py").is_file(),
            "capabilities": ["image", "image_edit", "video", "local_custom_nodes"],
        },
        {
            "id": "local_llm",
            "name": "本機 AI 模型 (VoxCPM2)",
            "tier": "local_ai",
            "paid": False,
            "voxcpm2_installed": (release_env.models("VoxCPM2") / "model.safetensors").is_file(),
            "capabilities": ["local_voice_tts"],
        },
        {
            "id": "skills_engine",
            "name": "LS5 Skills 持久化引擎",
            "tier": "deterministic_plus_skills",
            "paid": False,
            "skill_count": skill_count,
            "contracts_present": (repo_root / "production" / "skill_contracts.json").is_file(),
            "capabilities": ["storyboard_rules", "retimed_timeline", "ffmpeg_assemble", "qc"],
        },
    ]


# Optional adaptive keys inside stage_routing (G1, read only when LS5_ADAPTIVE_MODEL_PLAN is on).
# "model_profiles" pins a model-profile id per production stage; "adaptive" carries the
# job's difficulty evidence and model_profiles feature records per stage.
MODEL_PROFILE_STAGES = ("KEYFRAMES", "CLIPS")
ROUTING_EXTRA_KEYS = ("model_profiles", "adaptive")
_PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}")


def _validate_adaptive_routing(extras: dict[str, Any]) -> str | None:
    """Return a rejection reason for the optional adaptive routing keys, or None."""
    from production.model_profiles import ProfileError, validate_profile

    adaptive = extras.get("adaptive")
    candidate_ids: dict[str, set[str]] = {}
    if adaptive is not None:
        if not isinstance(adaptive, dict):
            return "INVALID_ADAPTIVE_ROUTING: adaptive must be an object"
        candidates = adaptive.get("candidates", {})
        if not isinstance(candidates, dict):
            return "INVALID_ADAPTIVE_ROUTING: adaptive.candidates must map stage -> list of profiles"
        for stage, profiles in candidates.items():
            if stage not in MODEL_PROFILE_STAGES:
                return f"INVALID_ADAPTIVE_ROUTING: unknown stage {stage!r} (allowed {list(MODEL_PROFILE_STAGES)})"
            if not isinstance(profiles, list):
                return f"INVALID_ADAPTIVE_ROUTING: adaptive.candidates[{stage}] must be a list"
            try:
                candidate_ids[stage] = {validate_profile(item)["id"] for item in profiles}
            except (ProfileError, TypeError, AttributeError) as exc:
                return f"INVALID_ADAPTIVE_ROUTING: adaptive.candidates[{stage}]: {exc}"
        for key in ("scene", "hardware", "policy"):
            if key in adaptive and not isinstance(adaptive[key], dict):
                return f"INVALID_ADAPTIVE_ROUTING: adaptive.{key} must be an object"
    pins = extras.get("model_profiles")
    if pins is not None:
        if not isinstance(pins, dict):
            return "INVALID_MODEL_PROFILE: model_profiles must map stage -> profile id"
        for stage, profile_id in pins.items():
            if stage not in MODEL_PROFILE_STAGES:
                return f"INVALID_MODEL_PROFILE: unknown stage {stage!r} (allowed {list(MODEL_PROFILE_STAGES)})"
            if not isinstance(profile_id, str) or not _PROFILE_ID.fullmatch(profile_id):
                return f"INVALID_MODEL_PROFILE: {stage} profile id {profile_id!r} is not a valid id"
            if stage in candidate_ids and profile_id not in candidate_ids[stage]:
                return f"INVALID_MODEL_PROFILE: {stage} profile id {profile_id!r} is not among adaptive.candidates[{stage}]"
    return None


def validate_stage_routing(
    mode: str,
    stage_routing: dict[str, Any] | None = None,
    *,
    allow_paid_apis: bool = False,
) -> dict[str, Any]:
    """Resolve and guard per-stage provider routing against unauthorized paid switches.

    stage_routing may also carry the optional "model_profiles" / "adaptive" keys; they are
    validated, kept verbatim in the resolved routing and never treated as providers.
    """
    if mode not in EXECUTION_MODES:
        return {"ok": False, "reason": f"Unknown execution mode: {mode}"}
    resolved = dict(EXECUTION_MODES[mode]["routing"])
    extras: dict[str, Any] = {}
    if stage_routing:
        for stage, provider in stage_routing.items():
            if stage in ROUTING_EXTRA_KEYS:
                extras[stage] = provider
                continue
            resolved[str(stage)] = str(provider)
    if extras:
        rejection = _validate_adaptive_routing(extras)
        if rejection is not None:
            return {"ok": False, "reason": rejection}
    paid_stages = [s for s, p in resolved.items() if p in PAID_PROVIDERS]
    resolved.update(extras)
    if paid_stages and not allow_paid_apis:
        return {
            "ok": False,
            "reason": "PAID_AUTHORIZATION_REQUIRED",
            "paid_stages": paid_stages,
            "routing": resolved,
        }
    return {"ok": True, "mode": mode, "routing": resolved, "paid_stages": paid_stages}


def record_usage(
    data_dir: Path,
    *,
    job_id: str | None,
    provider: str,
    model: str,
    stage: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float | None = None,
    cost_status: str = "FREE_LOCAL",
) -> None:
    if cost_status not in COST_STATUSES:
        raise ValueError(f"Invalid cost_status: {cost_status}")
    if cost_status == "UNKNOWN" and cost_usd == 0.0:
        cost_usd = None
    with _connect(data_dir) as conn:
        _ensure_v2_tables(conn)
        conn.execute(
            """
            INSERT INTO usage_ledger_v1
            (job_id, provider, model, stage, input_tokens, output_tokens, cost_usd, cost_status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id, provider, model, stage, int(input_tokens), int(output_tokens),
                cost_usd, cost_status, datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()


def summarize_usage(data_dir: Path, job_id: str | None = None) -> dict[str, Any]:
    with _connect(data_dir) as conn:
        _ensure_v2_tables(conn)
        if job_id:
            rows = conn.execute("SELECT * FROM usage_ledger_v1 WHERE job_id=?", (job_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM usage_ledger_v1").fetchall()
    total_in = sum(int(r["input_tokens"]) for r in rows)
    total_out = sum(int(r["output_tokens"]) for r in rows)
    known_cost = sum(float(r["cost_usd"]) for r in rows if r["cost_usd"] is not None)
    has_unknown_cost = any(r["cost_status"] == "UNKNOWN" for r in rows)
    return {
        "entries": len(rows),
        "input_tokens": total_in,
        "output_tokens": total_out,
        "known_cost_usd": round(known_cost, 6),
        "has_unknown_cost": has_unknown_cost,
    }


def build_hub_overview(
    data_dir: Path | None = None,
    formal_db_path: Path = FORMAL_DB_DEFAULT,
) -> dict[str, Any]:
    usage = summarize_usage(data_dir) if data_dir is not None else {"entries": 0, "known_cost_usd": 0.0}
    return {
        "providers": detect_providers(data_dir, formal_db_path),
        "execution_modes": EXECUTION_MODES,
        "usage": usage,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Pluggable AI Provider Hub CLI")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--action", choices=("hub", "usage"), default="hub")
    args = parser.parse_args(argv)
    if args.action == "usage":
        if args.data_dir is None:
            raise SystemExit("--data-dir is required for usage")
        out = summarize_usage(args.data_dir)
    else:
        out = build_hub_overview(args.data_dir)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
