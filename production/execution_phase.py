"""Shared pre-dispatch policy for production and publishing (public release build).

The development tree verifies the maintainer's local work-order register and the
integration acceptance receipt before it allows formal production.  Those files
belong to the maintainer's machine and are not distributed, so the public build
reads a local operator policy from the data directory instead:

    <data>/execution-policy.json

    {
      "priority": "SOFTWARE_DEVELOPMENT_ONLY",    # optional pause switch
      "production": "PAUSED_DURING_DEVELOPMENT",  # optional pause switch
      "publishing": "PAUSED_DURING_DEVELOPMENT",  # optional pause switch
      "retired": {"work_ids": [], "batch_id": ""},
      "gates": {"integration": "PASSED", "defects": "PASSED", "technical": "PASSED"},
      "allow_production": true,
      "allow_publishing": true
    }

Without that file the safe default is blocked: formal production and publishing
stay paused, and a deployment must opt in explicitly.  Every caller keeps the
same contract (None means allowed, a dict means blocked).  See
docs/EXECUTION-POLICY.md.  This file replaces the upstream module in the release
build only; the change is recorded in BUILD.json.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

POLICY_FILE = "execution-policy.json"
ACCEPTANCE_SCHEMA = "ls5.formal_acceptance.v1"

# The managed schedule keeps its durable pause in auto_production.sqlite3.
_PAUSE_STORES = ("receipts.sqlite3", "auto_production.sqlite3")
_REQUIRED_GATES = ("integration", "defects", "technical")
_PUBLISHING_GATES = ("publishing",)


def _blocked(code, reason):
    return {"status": "BLOCKED", "code": code, "reason": reason}


def _manual_pause(data):
    for name in _PAUSE_STORES:
        path = Path(data) / name
        if not path.exists():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for table, predicate in (
                ("managed_schedule_config_v1", "paused = 1"),
                ("daily_production_v1", "mode = 'PAUSED'"),
            ):
                if table in tables and db.execute(
                    f"SELECT 1 FROM {table} WHERE {predicate} LIMIT 1"
                ).fetchone():
                    return True
    return False


def _policy(data):
    try:
        payload = json.loads((Path(data) / POLICY_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _accepted_gates(policy):
    gates = policy.get("gates")
    if not isinstance(gates, dict):
        return set()
    return {gate for gate, entry in gates.items()
            if isinstance(entry, dict) and entry.get("status") == "PASSED"
            and isinstance(entry.get("evidence"), str) and entry["evidence"].strip()}


def _required_gates(policy, scope):
    required = set(_REQUIRED_GATES)
    if scope == "publishing":
        required |= set(_PUBLISHING_GATES)
    return required


def production_hold(data, *, work_id=None, batch_id=None, scope="production"):
    if scope not in ("production", "publishing"):
        raise ValueError("unknown execution scope")
    policy = _policy(data)
    if policy is None:
        return _blocked(
            "EXECUTION_POLICY_UNAVAILABLE",
            "No local execution policy is configured. See docs/EXECUTION-POLICY.md.",
        )

    retired = policy.get("retired") if isinstance(policy.get("retired"), dict) else {}
    work_ids = {str(value).lower() for value in retired.get("work_ids") or ()}
    retired_batch = str(retired.get("batch_id") or "").lower()
    if str(work_id).lower() in work_ids or (
        retired_batch and str(batch_id).lower() == retired_batch
    ):
        return _blocked("WORK_PERMANENTLY_RETIRED", "The original work or batch is permanently retired.")

    try:
        if _manual_pause(data):
            return _blocked("MANUALLY_PAUSED", "A durable operator pause is active.")
    except (OSError, sqlite3.Error):
        return _blocked("EXECUTION_POLICY_UNAVAILABLE", "The durable operator pause could not be read.")

    if (
        policy.get("priority") == "SOFTWARE_DEVELOPMENT_ONLY"
        or policy.get("production") == "PAUSED_DURING_DEVELOPMENT"
        or (scope == "publishing" and policy.get("publishing") == "PAUSED_DURING_DEVELOPMENT")
    ):
        return _blocked(
            "PAUSED_DURING_DEVELOPMENT",
            "Formal production and publishing are paused by the local execution policy.",
        )

    try:
        accepted = _accepted_gates(policy)
        required = _required_gates(policy, scope)
    except (KeyError, TypeError, AttributeError):
        return _blocked(
            "FORMAL_ACCEPTANCE_UNVERIFIED",
            "The local execution policy does not carry readable acceptance evidence.",
        )
    if missing := sorted(required - accepted):
        return {**_blocked(
            "FORMAL_ACCEPTANCE_UNVERIFIED",
            "The local execution policy has not recorded the required acceptance gates."),
            "missing": missing}
    if policy.get("allow_production") is not True:
        return _blocked(
            "FORMAL_ACCEPTANCE_UNVERIFIED",
            "The local execution policy has not enabled formal production.",
        )
    if scope == "publishing" and policy.get("allow_publishing") is not True:
        return _blocked(
            "FORMAL_ACCEPTANCE_UNVERIFIED",
            "The local execution policy has not enabled publishing.",
        )
    return None


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Read back the formal execution policy without side effects.")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--scope", choices=("production", "publishing"), default="production")
    parser.add_argument("--work-id")
    parser.add_argument("--batch-id")
    args = parser.parse_args(argv)
    hold = production_hold(args.data_dir, work_id=args.work_id, batch_id=args.batch_id, scope=args.scope)
    print(json.dumps(hold or {"status": "ALLOWED", "scope": args.scope}, ensure_ascii=False))
    return 1 if hold else 0


if __name__ == "__main__":
    raise SystemExit(main())
