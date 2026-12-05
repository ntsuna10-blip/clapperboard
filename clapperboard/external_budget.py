"""Work-level permission and conservative accounting for external providers."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from clapperboard import work
from clapperboard.produce import _lock_guard, write_json


PROVIDERS = {
    "deepseek": ("DEEPSEEK_API_KEY", "USD"),
    "comfy-cloud": ("COMFY_CLOUD_API_KEY", "credits"),
}


class BudgetError(ValueError):
    """The work does not authorize the requested external operation."""


def amount(value):
    if isinstance(value, bool):
        raise BudgetError("Expected a finite nonnegative amount")
    try:
        result = Decimal(str(value))
    except (ValueError, InvalidOperation) as exc:
        raise BudgetError("Expected a finite nonnegative amount") from exc
    if not result.is_finite() or not 0 <= result <= 10**12 or result.as_tuple().exponent < -24:
        raise BudgetError("Expected a finite nonnegative amount")
    return result


def policy(spec, provider):
    if provider not in PROVIDERS:
        raise BudgetError("Unknown external provider")
    settings = spec.get("external_providers", {})
    raw = settings.get(provider, {}) if isinstance(settings, dict) else None
    if not isinstance(raw, dict):
        raise BudgetError("Invalid external provider configuration")
    if any(type(raw.get(flag, False)) is not bool for flag in ("enabled", "allow_transfer")):
        raise BudgetError("External provider permissions must be booleans")
    # A dormant DeepSeek grant on a legacy local manifest never permitted execution.
    enabled = raw.get("enabled", False) and not (
        provider == "deepseek" and spec.get("director", {}).get("mode") == "local"
    )
    return raw | {"enabled": enabled, "allow_transfer": raw.get("allow_transfer", False),
                  "work_limit": str(amount(raw.get("work_limit", "0"))),
                  "day_limit": str(amount(raw.get("day_limit", "0")))}


def require(spec, provider):
    configured = policy(spec, provider)
    if not configured["enabled"] or not configured["allow_transfer"]:
        raise BudgetError(f"{provider} requires work opt-in and permission to transfer externally")
    if not all(amount(configured[field]) > 0 for field in ("work_limit", "day_limit")):
        raise BudgetError(f"{provider} requires positive work and daily limits")
    return configured


def no_credentials(value):
    secrets = [os.environ[name] for name, _ in PROVIDERS.values() if os.environ.get(name)]
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and any(secret in item for secret in secrets):
            raise BudgetError("External request or artifact contains a configured credential")
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)


def visual_backend(spec):
    selected = spec.get("visual_backend", "local")
    if selected not in ("local", "comfy-cloud"):
        raise BudgetError("Unknown visual backend")
    return selected


def _updated(work_id, update):
    path = work.manifest_path(work_id)
    with path.with_name(".director.guard").open("a+b") as guard:
        _lock_guard(guard)
        spec = work.manifest(work_id)
        update(spec)
        write_json(path, spec)


def configure(work_id, provider, *, enabled, allow_transfer, work_limit, day_limit, max_job_credits=None):
    if type(enabled) is not bool or type(allow_transfer) is not bool or provider not in PROVIDERS:
        raise BudgetError("Invalid external provider settings")
    if max_job_credits is not None and provider != "comfy-cloud":
        raise BudgetError("Maximum job credits apply to Comfy Cloud only")
    changes = {"enabled": enabled, "allow_transfer": allow_transfer, "work_limit": str(amount(work_limit)),
               "day_limit": str(amount(day_limit))}
    if max_job_credits is not None:
        changes["max_job_credits"] = str(amount(max_job_credits))

    def update(spec):
        previous = policy(spec, provider)
        spec.setdefault("external_providers", {})[provider] = previous | changes

    _updated(work_id, update)


def set_visual_backend(work_id, backend):
    selected = visual_backend({"visual_backend": backend})

    def update(spec):
        if selected == "comfy-cloud":
            require(spec, "comfy-cloud")
        spec["visual_backend"] = selected

    _updated(work_id, update)


def _work_id(spec):
    name = spec.get("work_id")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise BudgetError("External budget requires a work ID")
    return name


def _day():
    return datetime.now(timezone.utc).date().isoformat()


def _ledger(root):
    return Path(root if root is not None else work.ROOT / "runs") / "external-usage" / "ledger.json"


def _read(path):
    if not path.exists():
        return {}
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BudgetError("External budget ledger could not be read") from exc
    if not isinstance(ledger, dict):
        raise BudgetError("External budget ledger is invalid")
    return ledger


def _usage(entries, work_id, provider, day):
    work_used = day_used = work_reserved = day_reserved = Decimal(0)
    for row in entries.values():
        if row["provider"] != provider:
            continue
        if row["actual"] is None:
            reserved = amount(row["reserved"])
            if row["work"] == work_id:
                work_reserved += reserved
            # An unresolved request can still be charged today, even if submitted yesterday.
            day_reserved += reserved
        else:
            actual = amount(row["actual"])
            if row["work"] == work_id:
                work_used += actual
            if row["charged_on"] == day:
                day_used += actual
    return work_used, day_used, work_reserved, day_reserved


@contextmanager
def _submission_policy(spec, provider):
    snapshot = require(spec, provider)
    work_id = _work_id(spec)
    manifest = work.manifest_path(work_id)
    if not manifest.is_file():
        yield snapshot
        return
    with manifest.with_name(".director.guard").open("a+b") as guard:
        _lock_guard(guard)
        current = require(work.manifest(work_id), provider)
        if current != snapshot:
            raise BudgetError("External provider settings changed; retry with the current work configuration")
        yield current


def reserve(spec, provider, cost, *, key=None, root=None, must_be_new=False):
    work_id, cost = _work_id(spec), amount(cost)
    if not cost:
        raise BudgetError("A positive upper bound is required before external submission")
    key = uuid4().hex if key is None else key
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise BudgetError("Invalid external reservation ID")
    path = _ledger(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _submission_policy(spec, provider) as configured, path.with_suffix(".guard").open("a+b") as guard:
        _lock_guard(guard)
        entries = _read(path)
        day = _day()
        row = entries.get(key)
        if row is not None:
            if (row["work"], row["provider"], amount(row["reserved"])) != (work_id, provider, cost):
                raise BudgetError("External reservation ID is already in use")
            if must_be_new:
                raise BudgetError("External job already reserved; reconcile the original intent before submitting")
        work_used, day_used, work_reserved, day_reserved = _usage(entries, work_id, provider, day)
        additional = cost if row is None else 0
        if work_used + work_reserved + additional > amount(configured["work_limit"]):
            raise BudgetError(f"{provider} would exceed the work budget")
        if day_used + day_reserved + additional > amount(configured["day_limit"]):
            raise BudgetError(f"{provider} would exceed the UTC daily budget")
        if row is not None:
            return key
        entries[key] = {"work": work_id, "provider": provider, "reserved": str(cost),
                        "actual": None, "reserved_on": day, "charged_on": None}
        write_json(path, entries)
    return key


def reservation(spec, provider, key, *, root=None):
    """Read this work's recorded amount without a provider request."""
    work_id = _work_id(spec)
    row = _read(_ledger(root)).get(key)
    if row is None:
        return None
    if (row["work"], row["provider"]) != (work_id, provider):
        raise BudgetError("External reservation does not belong to this work and provider")
    return {field: row[field] for field in ("reserved", "actual", "reserved_on", "charged_on")}


def settle(spec, provider, key, actual=None, *, root=None):
    if actual is None:
        return
    work_id, actual = _work_id(spec), amount(actual)
    path = _ledger(root)
    with path.with_suffix(".guard").open("a+b") as guard:
        _lock_guard(guard)
        entries = _read(path)
        row = entries.get(key)
        if not row or (row["work"], row["provider"]) != (work_id, provider):
            raise BudgetError("External reservation does not belong to this work and provider")
        if row["actual"] is not None:
            if amount(row["actual"]) != actual:
                raise BudgetError("External reservation already settled with a different charge")
            return
        row.update(actual=str(actual), charged_on=_day())
        write_json(path, entries)


def status(work_id, *, root=None):
    manifest = work.manifest(work_id)
    entries = _read(_ledger(root))
    day = _day()
    results = {}
    for provider, (env_name, currency) in PROVIDERS.items():
        configured = policy(manifest, provider)
        totals = _usage(entries, work_id, provider, day)
        results[provider] = {field: configured[field] for field in
                             ("enabled", "allow_transfer", "work_limit", "day_limit")}
        results[provider].update(available=bool(os.environ.get(env_name)), currency=currency)
        results[provider].update(zip(("work_used", "day_used", "work_reserved", "day_reserved"), map(str, totals)))
        if provider == "comfy-cloud":
            results[provider]["max_job_credits"] = str(amount(configured.get("max_job_credits", "0")))
    return results
