r"""Prepared daily autonomous production runner for LS5/拍板 (development harness).

One run per Taipei calendar day: check the configured Studio creative provider through the
existing shot_assist.WritingAssistance quote path, generate the story through the same
provider path, then run the formal tools/new_work_production.py stage machine into the run
dir and write a daily receipt with provenance.

Fail-closed: when CREATIVE is blocked (provider disabled / no key / max_cost too low) the
runner exits 2 and produces no story or master - it never falls back to agent.external-cli
and never raises max_cost. UNKNOWN provider responses get the same one bounded retry as the
story command.

No Windows scheduled task is created or enabled by this runner; it is the prepared entry
point for a later authorised schedule. The formal %LS5_ROOT%\data tree is only read (provider
settings DB mode=ro, installed plugin registry copied read-only); every write stays under
--run-root.

Usage:
    python tools/daily_production.py --run-root %LS5_ROOT%\.local\daily-production
    python tools/daily_production.py --provider gemini --run-root R --provider-db DB
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import new_work_production as nw  # noqa: E402  (path bootstrap above)

SCHEMA = "ls5-daily-production/1"
DEFAULT_RUN_ROOT = Path(os.environ.get("LS5_DAILY_RUN_ROOT") or (Path(__file__).resolve().parent.parent / ".local" / "daily-production"))
BLOCKED_EXIT = 2
FAILED_EXIT = 1


def _now() -> str:
    return datetime.now(nw.LOCAL_TIMEZONE).isoformat(timespec="seconds")


def daily_run_dir(run_root: Path, day: str, provider: str) -> Path:
    """One run dir per Taipei calendar day and provider (stable provenance path)."""
    return Path(run_root) / f"{day}-{provider}"


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _write_receipt(run_dir: Path, *, day: str, provider: str, status: str,
                   creative_source: dict[str, Any], pipeline: dict[str, Any],
                   message: str | None = None,
                   settings_evidence: dict[str, Any] | None = None,
                   readiness: dict[str, Any] | None = None,
                   generation_evidence: dict[str, Any] | None = None) -> tuple[dict[str, Any], Path]:
    receipt: dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": _now(),
        "day": day,
        "provider": provider,
        "status": status,
        "nothing_produced": status != "COMPLETED",
        "creative_source": creative_source,
        "pipeline": pipeline,
        "policy": {
            "scheduled_task": "none created or enabled by this runner",
            "formal_data": "read-only source; written root is this run dir",
            "dev_time_cli": "not used; no agent.external-cli fallback",
            "paid_calls": "at most one provider submission plus one bounded UNKNOWN retry",
        },
    }
    if message is not None:
        receipt["message"] = message
    if settings_evidence is not None:
        receipt["provider_settings"] = settings_evidence
    if readiness is not None:
        receipt["readiness"] = readiness
    if generation_evidence is not None:
        receipt["generation"] = generation_evidence
    scope = nw.RunScope(run_dir)
    path = scope.write_json("daily-receipt.json", receipt)
    if readiness is not None:
        scope.write_json("evidence/provider-readiness.json", readiness)
    return receipt, path


def run_daily(provider: str = "openai", *, run_root: Path | str = DEFAULT_RUN_ROOT,
              provider_db: Path | str | None = None, day: str | None = None,
              shots: int = 2, plugins_from: Path | str | None = None) -> int:
    """Run one day's prepared production; returns the process exit code."""
    if provider not in nw.PROVIDER_CHOICES:
        raise nw.NewWorkError("PROVIDER_INVALID",
                              f"provider must be one of {nw.PROVIDER_CHOICES}")
    day = day or datetime.now(nw.LOCAL_TIMEZONE).date().isoformat()
    run_dir = daily_run_dir(Path(run_root), day, provider)
    prior_path = run_dir / "daily-receipt.json"
    if prior_path.is_file():
        try:
            prior = json.loads(prior_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prior = {}
        if prior.get("status") == "COMPLETED":
            _print({"ok": True, "status": "ALREADY_PRODUCED", "provider": provider,
                    "run_dir": str(run_dir), "receipt": str(prior_path),
                    "message": "今日已由本工具產出；未重複生成、未重複扣費。"})
            return 0

    # 1) Readiness: exactly one quote through the existing writing-assistance path. No
    # provider request is sent on the blocked path.
    settings, settings_evidence = nw.isolate_provider_settings(
        provider_db or nw.DEFAULT_PROVIDER_DB, run_dir)
    readiness = nw.provider_story_readiness(provider, settings, shots=shots)
    quote = readiness["quote"]
    quote_status = str(quote.get("status") or "")
    if quote_status not in ("READY", "DRAFT"):
        message = (f"CREATIVE 阻塞（provider={provider}，reason={quote.get('reason')}，"
                   f"估算 {quote.get('estimated_cost_cents')} 分／上限 "
                   f"{quote.get('max_cost_cents')} 分）：未產生故事或母帶"
                   "（nothing was produced）。" + nw.PROVIDER_BLOCKED_HELP)
        receipt, path = _write_receipt(
            run_dir, day=day, provider=provider, status="CREATIVE_BLOCKED",
            creative_source={"kind": "none", "provider": provider},
            pipeline={"status": "not_started", "stages": []},
            message=message, settings_evidence=settings_evidence, readiness=readiness)
        _print({"ok": False, "status": "CREATIVE_BLOCKED", "provider": provider,
                "run_dir": str(run_dir), "receipt": str(path),
                "reason": quote.get("reason"),
                "estimated_cost_cents": quote.get("estimated_cost_cents"),
                "max_cost_cents": quote.get("max_cost_cents"),
                "nothing_produced": True, "message": message})
        return BLOCKED_EXIT

    # Local submissions are one-shot. An interrupted or failed attempt needs reconciliation.
    if provider == nw.LOCAL_PROVIDER:
        from contextlib import closing
        from host_admission import configured_host
        host = configured_host()
        if host is None:
            _print({"ok": False, "status": "HOST_ADMISSION_REQUIRED"})
            return BLOCKED_EXIT
        with closing(host.connect()) as db:
            paused = db.execute("SELECT paused FROM host_control WHERE slot=1").fetchone()
            occupied = db.execute("SELECT 1 FROM host_active").fetchone()
        if occupied or (paused and paused[0]):
            _print({"ok": False, "status": "HOST_BUSY_OR_PAUSED", "run_dir": str(run_dir)})
            return BLOCKED_EXIT
        intent = run_dir / "local-production-intent.json"
        try:
            fd = os.open(str(intent), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            _print({"ok": False, "status": "RECONCILE_ORIGINAL", "intent": str(intent)})
            return BLOCKED_EXIT
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"provider": provider, "day": day, "created_at": _now()}, stream)
            stream.flush()
            os.fsync(stream.fileno())

    # 2) Generate the story through the same provider path (quote/submit/validate).
    try:
        spec = nw.generate_story_via_provider(
            provider, run_dir, provider_db=provider_db, brief=readiness["brief"],
            shots=shots, settings=settings)
        staged = nw.stage_story(
            run_dir, spec=spec,
            content_from=(Path(plugins_from) if plugins_from is not None else None))
    except nw.NewWorkError as exc:
        blocked = exc.code in ("CREATIVE_BLOCKED", "CREATIVE_PROVIDER_UNKNOWN")
        status = "CREATIVE_BLOCKED" if blocked else "FAILED"
        message = (f"CREATIVE 阻塞：{exc}" if blocked else f"故事生成失敗：{exc}")
        receipt, path = _write_receipt(
            run_dir, day=day, provider=provider, status=status,
            creative_source={"kind": "none", "provider": provider},
            pipeline={"status": "not_started", "stages": []},
            message=message, settings_evidence=settings_evidence, readiness=readiness)
        _print({"ok": False, "status": status, "provider": provider,
                "run_dir": str(run_dir), "receipt": str(path),
                "error": exc.as_dict(), "nothing_produced": True, "message": message})
        return BLOCKED_EXIT if blocked else FAILED_EXIT

    # 3) Formal new-work pipeline inside the run dir (plugin registry copied read-only).
    try:
        if plugins_from is not None:
            nw.bootstrap_plugins(run_dir, Path(plugins_from))
        result = nw.run_pipeline(run_dir, voice_device=os.environ.get("LS5_VOICE_DEVICE") or None)
    except nw.NewWorkError as exc:
        message = f"正式 new-work 產線失敗：{exc}"
        receipt, path = _write_receipt(
            run_dir, day=day, provider=provider, status="FAILED",
            creative_source=spec["source"],
            pipeline={"status": "failed", "stages": [], "error": exc.as_dict()},
            message=message, settings_evidence=settings_evidence, readiness=readiness)
        _print({"ok": False, "status": "FAILED", "provider": provider,
                "run_dir": str(run_dir), "receipt": str(path),
                "error": exc.as_dict(), "message": message})
        return FAILED_EXIT

    pipeline_receipt = result["receipt"]
    pipeline_stages = [entry["stage"] for entry in
                       (pipeline_receipt.get("stages") or {}).get("stages", [])]
    status = "COMPLETED" if pipeline_receipt.get("ok") else "PIPELINE_BLOCKED"
    receipt_path = Path(result["receipt_path"])
    pipeline = {
        "status": (pipeline_receipt.get("job") or {}).get("status"),
        "ok": bool(pipeline_receipt.get("ok")),
        "receipt": str(receipt_path),
        "receipt_sha256": nw._sha256_file(receipt_path),
        "stages": pipeline_stages,
        "job": pipeline_receipt.get("job"),
        "master": (pipeline_receipt.get("master") or {}).get("path"),
        "staged": {"story_spec": staged["story_spec"],
                   "story_spec_sha256": staged["story_sha256"]},
    }
    message = (None if status == "COMPLETED" else
               "正式 new-work 產線未完成；詳見 run dir/收據。")
    receipt, path = _write_receipt(
        run_dir, day=day, provider=provider, status=status,
        creative_source=spec["source"], pipeline=pipeline, message=message,
        settings_evidence=settings_evidence, readiness=readiness)
    _print({"ok": status == "COMPLETED", "status": status, "provider": provider,
            "run_dir": str(run_dir), "receipt": str(path),
            "pipeline_receipt": str(receipt_path),
            "creative_source": {"kind": spec["source"]["kind"], "provider": provider,
                                "model": spec["source"].get("model"),
                                "operation_id": spec["source"].get("operation_id"),
                                "estimated_cost_cents":
                                    spec["source"].get("estimated_cost_cents")},
            "stages": pipeline_stages, "master": pipeline["master"],
            "nothing_produced": status != "COMPLETED"})
    return 0 if status == "COMPLETED" else FAILED_EXIT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", choices=nw.PROVIDER_CHOICES, default="openai")
    parser.add_argument("--run-root", type=Path, default=DEFAULT_RUN_ROOT,
                        help=f"run dirs are created below this root (default: "
                             f"{DEFAULT_RUN_ROOT})")
    parser.add_argument("--provider-db", type=Path, default=None,
                        help=f"Studio receipts.sqlite3 with provider settings "
                             f"(default: {nw.DEFAULT_PROVIDER_DB}); opened read-only")
    parser.add_argument("--date", default=None,
                        help="Taipei calendar day YYYY-MM-DD (default: today)")
    parser.add_argument("--shots", type=int, default=2)
    parser.add_argument("--plugins-from", type=Path, default=None,
                        help="installed plugin registry copied read-only into the run dir")
    args = parser.parse_args(argv)
    if args.date is not None:
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            parser.error("--date must be a Taipei calendar day in YYYY-MM-DD form")
    try:
        return run_daily(args.provider, run_root=args.run_root,
                         provider_db=args.provider_db, day=args.date,
                         shots=args.shots, plugins_from=args.plugins_from)
    except nw.NewWorkError as exc:
        blocked = exc.code.startswith(("CREATIVE", "PROVIDER"))
        _print({"ok": False, "status": "CREATIVE_BLOCKED" if blocked else "FAILED",
                "error": exc.as_dict(), "nothing_produced": True})
        return BLOCKED_EXIT if blocked else FAILED_EXIT
    except Exception as exc:  # pragma: no cover - unexpected harness failure
        _print({"ok": False, "status": "FAILED",
                "error": {"code": "DAILY_UNEXPECTED", "message": str(exc)},
                "nothing_produced": True})
        return FAILED_EXIT


if __name__ == "__main__":
    raise SystemExit(main())
