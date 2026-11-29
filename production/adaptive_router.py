"""LS5 Adaptive Cloud/Local Generation Router, LoRA Registry, Daily Hard Quota Ledger & Experience Store."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from production.auto_producer import _connect

PLATFORMS = ("gemini",)
DEFAULT_QUOTAS: dict[str, tuple[str, float]] = {
    "gemini": ("cents", 0.0),
}
MAX_LORAS_PER_WORKFLOW = 2
MAX_CUMULATIVE_LORA_WEIGHT = 1.4


class QuotaExhaustedError(RuntimeError):
    """Raised when a platform's daily hard quota would be exceeded."""


class QuotaUnknownReconcileError(RuntimeError):
    """Raised when a previous request is in UNKNOWN state and requires reconciliation."""


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _today_taipei(now_dt: datetime | None = None) -> str:
    tz = timezone(timedelta(hours=8))
    return (now_dt or _now_utc()).astimezone(tz).strftime("%Y-%m-%d")


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS platform_daily_quotas_v1 (
            platform TEXT PRIMARY KEY,
            unit TEXT NOT NULL,
            daily_limit REAL NOT NULL DEFAULT 0.0,
            auto_cloud_enabled INTEGER NOT NULL DEFAULT 1,
            auto_purchase_blocked INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quota_reservations_v1 (
            reservation_id TEXT PRIMARY KEY,
            date_key TEXT NOT NULL,
            platform TEXT NOT NULL,
            job_id TEXT,
            item_key TEXT NOT NULL,
            request_sha256 TEXT NOT NULL UNIQUE,
            estimated_units REAL NOT NULL,
            committed_units REAL NOT NULL DEFAULT 0.0,
            status TEXT NOT NULL,
            detail_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lora_assets_v1 (
            lora_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            source TEXT NOT NULL,
            architecture TEXT NOT NULL,
            base_model TEXT NOT NULL,
            version TEXT NOT NULL,
            task_kind TEXT NOT NULL,
            purpose TEXT NOT NULL,
            recommended_weight REAL NOT NULL,
            trigger_words_json TEXT NOT NULL,
            license_status TEXT NOT NULL,
            verified_workflows_json TEXT NOT NULL,
            known_issues TEXT NOT NULL DEFAULT '',
            usage_count INTEGER NOT NULL DEFAULT 0,
            success_count INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS generation_experience_v1 (
            exp_id TEXT PRIMARY KEY,
            scene_type TEXT NOT NULL,
            complexity_bucket TEXT NOT NULL,
            platform TEXT NOT NULL,
            route_reason TEXT NOT NULL,
            model_name TEXT NOT NULL,
            workflow_id TEXT NOT NULL DEFAULT '',
            lora_ids_json TEXT NOT NULL DEFAULT '[]',
            params_json TEXT NOT NULL DEFAULT '{}',
            cost_units REAL NOT NULL DEFAULT 0.0,
            duration_s REAL NOT NULL DEFAULT 0.0,
            qc_passed INTEGER NOT NULL,
            repair_rule_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )
    now = _now_iso()
    for plat, (unit, limit) in DEFAULT_QUOTAS.items():
        conn.execute(
            """
            INSERT OR IGNORE INTO platform_daily_quotas_v1
            (platform, unit, daily_limit, auto_cloud_enabled, auto_purchase_blocked, updated_at)
            VALUES (?, ?, ?, 1, 1, ?)
            """,
            (plat, unit, float(limit), now),
        )


def _req_sha256(platform: str, job_id: str | None, item_key: str, payload: Any) -> str:
    canon = json.dumps(
        {"platform": platform, "job_id": job_id or "", "item_key": item_key, "payload": payload},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def get_platform_quota(data_dir: Path, platform: str) -> dict[str, Any]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        row = conn.execute("SELECT * FROM platform_daily_quotas_v1 WHERE platform=?", (platform,)).fetchone()
    if row is None:
        raise KeyError(f"Unknown platform: {platform}")
    d = dict(row)
    d["auto_cloud_enabled"] = bool(d["auto_cloud_enabled"])
    d["auto_purchase_blocked"] = bool(d["auto_purchase_blocked"])
    return d


def set_platform_quota(
    data_dir: Path,
    platform: str,
    daily_limit: float,
    *,
    auto_cloud_enabled: bool | None = None,
    unit: str | None = None,
) -> dict[str, Any]:
    if daily_limit < 0:
        raise ValueError("daily_limit cannot be negative")
    now = _now_iso()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        cur = conn.execute("SELECT * FROM platform_daily_quotas_v1 WHERE platform=?", (platform,)).fetchone()
        resolved_unit = unit or (cur["unit"] if cur is not None else "points")
        resolved_auto = int(auto_cloud_enabled) if auto_cloud_enabled is not None else (cur["auto_cloud_enabled"] if cur is not None else 1)
        conn.execute(
            """
            INSERT OR REPLACE INTO platform_daily_quotas_v1
            (platform, unit, daily_limit, auto_cloud_enabled, auto_purchase_blocked, updated_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (platform, resolved_unit, float(daily_limit), resolved_auto, now),
        )
        conn.commit()
    return get_platform_quota(data_dir, platform)


def list_platform_quotas(data_dir: Path) -> list[dict[str, Any]]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        rows = conn.execute("SELECT * FROM platform_daily_quotas_v1 ORDER BY platform ASC").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["auto_cloud_enabled"] = bool(d["auto_cloud_enabled"])
        d["auto_purchase_blocked"] = bool(d["auto_purchase_blocked"])
        out.append(d)
    return out


def get_daily_quota_summary(data_dir: Path, *, date_key: str | None = None) -> dict[str, Any]:
    dk = date_key or _today_taipei()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        q_rows = conn.execute("SELECT * FROM platform_daily_quotas_v1 ORDER BY platform ASC").fetchall()
        r_rows = conn.execute(
            "SELECT platform, status, estimated_units, committed_units FROM quota_reservations_v1 WHERE date_key=?",
            (dk,),
        ).fetchall()

    usage: dict[str, dict[str, float]] = {}
    for q in q_rows:
        usage[q["platform"]] = {"used": 0.0, "reserved": 0.0, "unknown": 0.0}
    for r in r_rows:
        plat = str(r["platform"])
        bucket = usage.setdefault(plat, {"used": 0.0, "reserved": 0.0, "unknown": 0.0})
        st = str(r["status"])
        if st == "COMMITTED":
            bucket["used"] += float(r["committed_units"])
        elif st == "RESERVED":
            bucket["reserved"] += float(r["estimated_units"])
        elif st == "UNKNOWN":
            bucket["unknown"] += float(r["estimated_units"])

    platforms_out: dict[str, Any] = {}
    for q in q_rows:
        plat = str(q["platform"])
        limit = float(q["daily_limit"])
        u = usage[plat]
        remaining = max(0.0, round(limit - u["used"] - u["reserved"] - u["unknown"], 6))
        platforms_out[plat] = {
            "platform": plat,
            "unit": q["unit"],
            "daily_limit": limit,
            "used": round(u["used"], 6),
            "reserved": round(u["reserved"], 6),
            "unknown": round(u["unknown"], 6),
            "remaining": remaining,
            "auto_cloud_enabled": bool(q["auto_cloud_enabled"]),
            "auto_purchase_blocked": bool(q["auto_purchase_blocked"]),
        }
    return {"date": dk, "platforms": platforms_out}


def reserve_quota(
    data_dir: Path,
    platform: str,
    job_id: str | None,
    item_key: str,
    estimated_units: float,
    *,
    request_payload: Any = None,
    date_key: str | None = None,
) -> dict[str, Any]:
    if estimated_units < 0:
        raise ValueError("estimated_units cannot be negative")
    dk = date_key or _today_taipei()
    req_sha = _req_sha256(platform, job_id, item_key, request_payload if request_payload is not None else item_key)
    now = _now_iso()

    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _ensure_tables(conn)  # Its default-row inserts belong to this transaction too.
            existing = conn.execute(
                "SELECT * FROM quota_reservations_v1 WHERE request_sha256=?",
                (req_sha,),
            ).fetchone()
            if existing is not None:
                st = str(existing["status"])
                if st == "UNKNOWN":
                    raise QuotaUnknownReconcileError(f"Reservation {existing['reservation_id']} is UNKNOWN; reconcile before retry")
                if st in ("COMMITTED", "RESERVED"):
                    conn.commit()
                    return {**dict(existing), "idempotent": True}

            q = conn.execute("SELECT * FROM platform_daily_quotas_v1 WHERE platform=?", (platform,)).fetchone()
            if q is None:
                raise KeyError(f"Unknown platform: {platform}")
            limit = float(q["daily_limit"])
            rows = conn.execute(
                "SELECT status, estimated_units, committed_units FROM quota_reservations_v1 WHERE date_key=? AND platform=?",
                (dk, platform),
            ).fetchall()
            used = sum(float(r["committed_units"]) for r in rows if r["status"] == "COMMITTED")
            reserved = sum(float(r["estimated_units"]) for r in rows if r["status"] in ("RESERVED", "UNKNOWN"))
            if used + reserved + float(estimated_units) > limit + 1e-9:
                raise QuotaExhaustedError(
                    f"{platform} daily hard quota exhausted (used={used}, reserved={reserved}, req={estimated_units}, limit={limit}; auto-purchase blocked)"
                )

            rid = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO quota_reservations_v1
                (reservation_id, date_key, platform, job_id, item_key, request_sha256, estimated_units, committed_units, status, detail_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, 'RESERVED', '{}', ?, ?)
                """,
                (rid, dk, platform, job_id, item_key, req_sha, float(estimated_units), now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (rid,)).fetchone()
            return {**dict(row), "idempotent": False}
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise


def commit_quota(data_dir: Path, reservation_id: str, *, actual_units: float | None = None, detail: dict[str, Any] | None = None) -> dict[str, Any]:
    now = _now_iso()
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (reservation_id,)).fetchone()
        if row is None:
            raise KeyError(reservation_id)
        committed = float(row["estimated_units"]) if actual_units is None else float(actual_units)
        conn.execute(
            "UPDATE quota_reservations_v1 SET status='COMMITTED', committed_units=?, detail_json=?, updated_at=? WHERE reservation_id=?",
            (committed, json.dumps(detail or {}, ensure_ascii=False), now, reservation_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (reservation_id,)).fetchone()
    return dict(updated)


def refund_quota(data_dir: Path, reservation_id: str, *, reason: str = "refunded") -> dict[str, Any]:
    now = _now_iso()
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (reservation_id,)).fetchone()
        if row is None:
            raise KeyError(reservation_id)
        conn.execute(
            "UPDATE quota_reservations_v1 SET status='REFUNDED', committed_units=0.0, detail_json=?, updated_at=? WHERE reservation_id=?",
            (json.dumps({"reason": reason}, ensure_ascii=False), now, reservation_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (reservation_id,)).fetchone()
    return dict(updated)


def mark_quota_unknown(data_dir: Path, reservation_id: str, *, reason: str = "response_lost") -> dict[str, Any]:
    now = _now_iso()
    with _connect(data_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (reservation_id,)).fetchone()
        if row is None:
            raise KeyError(reservation_id)
        conn.execute(
            "UPDATE quota_reservations_v1 SET status='UNKNOWN', detail_json=?, updated_at=? WHERE reservation_id=?",
            (json.dumps({"reason": reason}, ensure_ascii=False), now, reservation_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM quota_reservations_v1 WHERE reservation_id=?", (reservation_id,)).fetchone()
    return dict(updated)


def reconcile_quota_unknown(data_dir: Path, reservation_id: str, *, succeeded: bool, actual_units: float | None = None) -> dict[str, Any]:
    if succeeded:
        return commit_quota(data_dir, reservation_id, actual_units=actual_units, detail={"reconciled": "succeeded"})
    return refund_quota(data_dir, reservation_id, reason="reconciled_absent")


# ---------------------------------------------------------------------------
# LoRA Asset Registry & Compatibility Validation
# ---------------------------------------------------------------------------

def register_lora(data_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
    lid = str(spec.get("lora_id") or spec["name"])
    now = _now_iso()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO lora_assets_v1
            (lora_id, name, source, architecture, base_model, version, task_kind, purpose,
             recommended_weight, trigger_words_json, license_status, verified_workflows_json,
             known_issues, usage_count, success_count, active, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lid,
                str(spec["name"]),
                str(spec.get("source") or "local"),
                str(spec.get("architecture") or "LoRA"),
                str(spec["base_model"]),
                str(spec.get("version") or "1.0"),
                str(spec.get("task_kind") or "video"),
                str(spec.get("purpose") or "style"),
                float(spec.get("recommended_weight", 0.7)),
                json.dumps(list(spec.get("trigger_words") or []), ensure_ascii=False),
                str(spec.get("license_status") or "VERIFIED_FREE"),
                json.dumps(list(spec.get("verified_workflows") or []), ensure_ascii=False),
                str(spec.get("known_issues") or ""),
                int(spec.get("usage_count", 0)),
                int(spec.get("success_count", 0)),
                int(bool(spec.get("active", True))),
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM lora_assets_v1 WHERE lora_id=?", (lid,)).fetchone()
    return _decode_lora_row(row)


def _decode_lora_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["trigger_words"] = json.loads(d.pop("trigger_words_json"))
    d["verified_workflows"] = json.loads(d.pop("verified_workflows_json"))
    d["active"] = bool(d["active"])
    return d


def list_loras(data_dir: Path) -> list[dict[str, Any]]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        rows = conn.execute("SELECT * FROM lora_assets_v1 ORDER BY lora_id ASC").fetchall()
    return [_decode_lora_row(r) for r in rows]


def select_compatible_loras(
    data_dir: Path,
    base_model: str,
    task_kind: str,
    *,
    workflow_id: str | None = None,
    max_loras: int = MAX_LORAS_PER_WORKFLOW,
) -> list[dict[str, Any]]:
    cap = min(max_loras, MAX_LORAS_PER_WORKFLOW)
    candidates = [
        l for l in list_loras(data_dir)
        if l["active"]
        and l["license_status"] == "VERIFIED_FREE"
        and l["base_model"].lower() == base_model.lower()
        and l["task_kind"].lower() == task_kind.lower()
        and (not workflow_id or not l["verified_workflows"] or workflow_id in l["verified_workflows"])
    ]
    candidates.sort(key=lambda x: (x["success_count"] / max(1, x["usage_count"]), x["success_count"]), reverse=True)
    selected: list[dict[str, Any]] = []
    total_w = 0.0
    for c in candidates:
        if len(selected) >= cap:
            break
        w = float(c["recommended_weight"])
        if total_w + w > MAX_CUMULATIVE_LORA_WEIGHT:
            remain = round(MAX_CUMULATIVE_LORA_WEIGHT - total_w, 2)
            if remain < 0.25:
                continue
            c = {**c, "applied_weight": remain}
        else:
            c = {**c, "applied_weight": w}
        total_w += float(c["applied_weight"])
        selected.append(c)
    return selected


# ---------------------------------------------------------------------------
# Experience Persistence & Adaptive Routing Engine
# ---------------------------------------------------------------------------

def _complexity_bucket(score: int) -> str:
    if score < 40:
        return "low"
    if score < 60:
        return "medium"
    return "high"


def compute_complexity_score(scene: dict[str, Any]) -> int:
    score = 15
    chars = int(scene.get("character_count", 1))
    if chars >= 2:
        score += 15
    if chars >= 3:
        score += 20
    motion = str(scene.get("motion_intensity", "low")).lower()
    if motion == "medium":
        score += 12
    elif motion == "high":
        score += 25
    camera = str(scene.get("camera_complexity", "static")).lower()
    if camera in ("pan", "orbit", "tracking", "complex"):
        score += 15
    dur = float(scene.get("duration_s", 4.0))
    if dur > 6.0:
        score += 12
    if dur > 8.0:
        score += 13
    if max(int(scene.get("width", 720)), int(scene.get("height", 1280))) >= 1920:
        score += 10
    if str(scene.get("lighting_complexity", "normal")).lower() == "high":
        score += 10
    if str(scene.get("consistency_strictness", "normal")).lower() == "high":
        score += 10
    return min(100, score)


def record_experience(
    data_dir: Path,
    *,
    scene_type: str,
    complexity_score: int,
    platform: str,
    route_reason: str,
    model_name: str,
    qc_passed: bool,
    workflow_id: str = "",
    lora_ids: list[str] | None = None,
    params: dict[str, Any] | None = None,
    cost_units: float = 0.0,
    duration_s: float = 0.0,
    repair_rule_id: str = "",
) -> dict[str, Any]:
    eid = str(uuid.uuid4())
    bucket = _complexity_bucket(complexity_score)
    now = _now_iso()
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.execute(
            """
            INSERT INTO generation_experience_v1
            (exp_id, scene_type, complexity_bucket, platform, route_reason, model_name,
             workflow_id, lora_ids_json, params_json, cost_units, duration_s, qc_passed, repair_rule_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eid,
                scene_type,
                bucket,
                platform,
                route_reason,
                model_name,
                workflow_id,
                json.dumps(lora_ids or [], ensure_ascii=False),
                json.dumps(params or {}, ensure_ascii=False),
                float(cost_units),
                float(duration_s),
                int(bool(qc_passed)),
                repair_rule_id,
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM generation_experience_v1 WHERE exp_id=?", (eid,)).fetchone()
    d = dict(row)
    d["qc_passed"] = bool(d["qc_passed"])
    d["lora_ids"] = json.loads(d.pop("lora_ids_json"))
    d["params"] = json.loads(d.pop("params_json"))
    return d


def lookup_best_experience(
    data_dir: Path,
    scene_type: str,
    complexity_score: int,
    *,
    platform: str | None = None,
) -> dict[str, Any] | None:
    bucket = _complexity_bucket(complexity_score)
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        sql = "SELECT * FROM generation_experience_v1 WHERE scene_type=? AND complexity_bucket=? AND qc_passed=1"
        params: list[Any] = [scene_type, bucket]
        if platform:
            sql += " AND platform=?"
            params.append(platform)
        sql += " ORDER BY created_at DESC LIMIT 1"
        row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["qc_passed"] = True
    d["lora_ids"] = json.loads(d.pop("lora_ids_json"))
    d["params"] = json.loads(d.pop("params_json"))
    return d


def _local_success_rate(data_dir: Path, scene_type: str, bucket: str) -> float | None:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        rows = conn.execute(
            "SELECT qc_passed FROM generation_experience_v1 WHERE scene_type=? AND complexity_bucket=? AND platform='LOCAL'",
            (scene_type, bucket),
        ).fetchall()
    if not rows:
        return None
    return sum(int(r[0]) for r in rows) / len(rows)


def evaluate_and_route(
    data_dir: Path,
    scene: dict[str, Any],
    *,
    date_key: str | None = None,
) -> dict[str, Any]:
    score = compute_complexity_score(scene)
    bucket = _complexity_bucket(score)
    scene_type = str(scene.get("scene_type") or "general_shot")
    est_cost = float(scene.get("estimated_cloud_cost", 10.0))
    requires_cloud = bool(scene.get("requires_cloud_model", False))
    local_rate = _local_success_rate(data_dir, scene_type, bucket)
    summary = get_daily_quota_summary(data_dir, date_key=date_key)
    cloud = summary["platforms"]["gemini"]

    if scene_type == "hybrid_shot" and cloud["auto_cloud_enabled"] and cloud["remaining"] >= est_cost:
        recipe = lookup_best_experience(data_dir, scene_type, score, platform="HYBRID")
        return {
            "route": "HYBRID",
            "reason": "HYBRID_LOCAL_KEYFRAME_CLOUD_VIDEO",
            "requires_manual_approval": False,
            "complexity_score": score,
            "estimated_cloud_cost": est_cost,
            "reused_experience": recipe,
        }

    needs_cloud = (
        requires_cloud
        or score >= 60
        or int(scene.get("character_count", 1)) >= 3
        or float(scene.get("duration_s", 4.0)) > 8.0
        or (local_rate is not None and local_rate < 0.5)
    )

    if needs_cloud:
        if not cloud["auto_cloud_enabled"]:
            if requires_cloud:
                return {
                    "route": "NEEDS_USER",
                    "reason": "AUTO_CLOUD_DISABLED_FOR_CLOUD_ONLY_MODEL",
                    "requires_manual_approval": True,
                    "complexity_score": score,
                    "estimated_cloud_cost": est_cost,
                    "reused_experience": None,
                }
            return {
                "route": "LOCAL",
                "reason": "AUTO_CLOUD_DISABLED_FALLBACK_LOCAL",
                "requires_manual_approval": False,
                "complexity_score": score,
                "estimated_cloud_cost": 0.0,
                "reused_experience": lookup_best_experience(data_dir, scene_type, score, platform="LOCAL"),
            }
        if cloud["remaining"] >= est_cost:
            recipe = lookup_best_experience(data_dir, scene_type, score, platform="CLOUD")
            return {
                "route": "CLOUD",
                "reason": "COMPLEX_SCENE_DIRECT_CLOUD" if not requires_cloud else "CLOUD_MODEL_REQUIRED",
                "requires_manual_approval": False,
                "complexity_score": score,
                "estimated_cloud_cost": est_cost,
                "reused_experience": recipe,
            }
        if not requires_cloud and score < 85:
            return {
                "route": "LOCAL",
                "reason": "CLOUD_QUOTA_EXHAUSTED_FALLBACK_LOCAL",
                "requires_manual_approval": False,
                "complexity_score": score,
                "estimated_cloud_cost": 0.0,
                "reused_experience": lookup_best_experience(data_dir, scene_type, score, platform="LOCAL"),
            }
        return {
            "route": "DEFERRED",
            "reason": "DAILY_QUOTA_EXHAUSTED",
            "requires_manual_approval": False,
            "complexity_score": score,
            "estimated_cloud_cost": est_cost,
            "reused_experience": None,
        }

    recipe = lookup_best_experience(data_dir, scene_type, score, platform="LOCAL")
    return {
        "route": "LOCAL",
        "reason": "LOCAL_FIRST_SIMPLE_SCENE",
        "requires_manual_approval": False,
        "complexity_score": score,
        "estimated_cloud_cost": 0.0,
        "reused_experience": recipe,
    }


def get_router_dashboard_summary(data_dir: Path, *, date_key: str | None = None) -> dict[str, Any]:
    quotas = get_daily_quota_summary(data_dir, date_key=date_key)
    loras = list_loras(data_dir)
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        exp_rows = conn.execute(
            "SELECT platform, qc_passed FROM generation_experience_v1"
        ).fetchall()
    local_count = sum(1 for r in exp_rows if r["platform"] == "LOCAL")
    cloud_count = sum(1 for r in exp_rows if r["platform"] in ("CLOUD", "HYBRID"))
    qc_pass_count = sum(1 for r in exp_rows if r["qc_passed"])
    return {
        "date": quotas["date"],
        "quotas": quotas["platforms"],
        "lora_count": len(loras),
        "experience_stats": {
            "total": len(exp_rows),
            "local_count": local_count,
            "cloud_count": cloud_count,
            "qc_pass_count": qc_pass_count,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Adaptive Router & Quota CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("summary", "quotas", "route"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, required=True)
        if name == "route":
            p.add_argument("--scene-json", type=str, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "summary":
        print(json.dumps(get_router_dashboard_summary(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "quotas":
        print(json.dumps(get_daily_quota_summary(args.data_dir), ensure_ascii=False, indent=2))
    elif args.cmd == "route":
        print(json.dumps(evaluate_and_route(args.data_dir, json.loads(args.scene_json)), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
