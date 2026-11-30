"""Plugin-first dispatch with a core fallback and a deterministic candidate chain.

Stages that can be served by a plugin call dispatch(); the selected plugin runs in
the isolated host, and any host failure falls back to the core implementation with
a bounded retry recorded in the plugin state. Formal outcomes are still committed
by the core only.

P2 (2026-11-30): dispatch now receives the deterministic ordered candidate chain from
the capability resolver (production/capability_catalog.discover). A candidate that fails
before the request was delivered (plugin_error from pre-host validation, or spawn_error
because the adapter process never started) lets dispatch try the next compatible candidate
and records the transition; the historical bounded retry policy is unchanged. A failure
that may already have run (timeout, nonzero_exit, protocol_error, oversized_response)
still goes straight to the core fallback with no second plugin, because another adapter
must not duplicate a paid or irreversible side effect.

LS5_CAPABILITY_FALLBACK=0 (or false/off/no) restores the pre-P2 single-candidate behaviour:
the first candidate is attempted and any failure falls back to the core. Resolution and
recording are unconditional; only the extra candidate attempt is flagged.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any, Callable

from production import plugin_host, plugin_registry

SCHEMA = "ls5-plugin-dispatch/1"
MAX_ATTEMPTS = 2
#: A failure that proves the request was never delivered to that adapter, so asking the
#: next compatible candidate cannot duplicate a side effect.
PRE_DELIVERY_FAILURES = frozenset({"spawn_error", "plugin_error"})
#: Set to 0/false/off/no to keep the pre-P2 single-candidate fallback behaviour.
FALLBACK_ENV = "LS5_CAPABILITY_FALLBACK"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fallback_enabled() -> bool:
    value = os.environ.get(FALLBACK_ENV, "").strip().lower()
    return value not in {"0", "false", "off", "no"}


def _retryable(data_dir: Path, plugin_id: str, failure: str) -> bool:
    """Decide whether one failed attempt may be repeated under the declared policy.

    spawn_error means the adapter process never started, so the request was never
    delivered and a retry cannot duplicate a side effect. A timeout may have been
    delivered, so it is retried only when the manifest declares idempotent=true.
    Anything else (nonzero_exit, protocol_error, oversized_response, plugin_error)
    may have run already and goes straight to the core fallback.
    """
    if failure == "spawn_error":
        return True
    if failure != "timeout":
        return False
    try:
        return bool(plugin_registry.installed_manifest(data_dir, plugin_id).get("idempotent", False))
    except plugin_registry.PluginError:
        return False


def _record_outcome(data_dir: Path, plugin_id: str, outcome: dict[str, Any]) -> None:
    plugin_registry.record_outcome(data_dir, plugin_id, {"at": _now(), **outcome})


def _settings_sha256(data_dir: Path, plugin_id: str) -> str | None:
    """Digest of the resolved settings actually passed to the adapter (read-only).

    The ledger can point at exactly which settings a successful invocation used, the same
    way it points at the artifact sha256; this is evidence, not a new settings store.
    """
    try:
        effective = plugin_registry.resolve_settings(data_dir, plugin_id)["effective"]
        encoded = json.dumps(effective, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
    except (plugin_registry.PluginError, OSError, KeyError, TypeError, ValueError):
        return None
    return hashlib.sha256(encoded).hexdigest()


def _discovery_candidates(data_dir: Path, capability: str) -> list[dict[str, Any]]:
    """Ordered eligible candidates for one capability (direct providers only, no alternatives).

    Capability-mode dispatch keeps the pre-P2 contract: the request is only sent to a plugin
    that declares the exact resolved capability. Manifest alternatives are used by the stage
    discovery chain, which the stage caller passes in explicitly.
    """
    from production import capability_catalog  # local import: the registry stays data-only
    discovery = capability_catalog.discover(data_dir, capability_ids=[capability],
                                            include_alternatives=False)
    return [row for row in discovery.get("fallback_chain") or []
            if isinstance(row, dict) and row.get("plugin")]


def _fallback_record(previous: dict[str, Any], following: dict[str, Any], *,
                     capability: str, error: dict[str, Any] | None) -> dict[str, Any]:
    """One recorded candidate transition: from/to plugin plus the concrete failure reason."""
    error = error or {}
    return {"from": previous.get("plugin"), "to": following.get("plugin"),
            "capability": capability, "failure": error.get("failure"),
            "reason": error.get("error"), "attempt": error.get("attempt")}


def dispatch(data_dir: Path, capability: str, request: dict[str, Any],
             fallback: Callable[[], Any],
             *, candidates: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run a plugin for the capability, or fall back to the core implementation.

    A retired/incompatible capability is refused by the registry with a concrete reason; the
    dispatch records it as the fallback reason and still runs the core once instead of raising,
    so a stale stage table or old receipt can never crash a job.

    candidates is the ordered discovery chain (stage callers pass their capability fallback
    chain); it defaults to the eligible providers of this capability. A plugin that turns out
    to be missing/disabled/non-executable at run time raises PluginError before the host starts,
    so dispatch can move to the next compatible candidate and record why. A failure that may
    already have run never triggers another adapter; it falls back to the core once.
    """
    try:
        chain = ([row for row in candidates if isinstance(row, dict) and row.get("plugin")]
                 if candidates is not None else _discovery_candidates(data_dir, capability))
    except (plugin_registry.PluginError, OSError):
        chain = []
    if not chain:
        try:
            legacy = plugin_registry.select_plugin(data_dir, capability)
        except plugin_registry.PluginError as exc:
            return {"via": "core", "capability": capability, "result": fallback(),
                    "fallback_reason": {"failure": "plugin_error", "error": str(exc),
                                        "attempt": 0}}
        if legacy is None:
            return {"via": "core", "capability": capability, "result": fallback()}
        # The registry selects a plugin that the resolver cannot execute (for example a
        # non-adapter kind declaring the capability). Keep the historical single attempt so
        # the failure is recorded on that plugin instead of silently skipping it.
        chain = [{"plugin": legacy["id"], "capability": capability}]
    multiple = len(chain) > 1
    fallbacks: list[dict[str, Any]] = []
    last_error: dict[str, Any] | None = None
    #: True once any adapter process was actually started; a pre-host failure means the
    #: plugin was never loaded, which the effect ledger records separately from "invoked".
    host_started = False
    last_capability = capability
    for index, candidate in enumerate(chain):
        plugin_id = str(candidate.get("plugin"))
        candidate_capability = str(candidate.get("capability") or capability)
        last_capability = candidate_capability
        for attempt in range(1, MAX_ATTEMPTS + 1):
            started = time.monotonic()
            try:
                reply = plugin_registry.run(data_dir, plugin_id, request)
            except (plugin_host.HostError, plugin_registry.PluginError) as exc:
                failure = getattr(exc, "failure", "plugin_error")
                if failure not in PRE_DELIVERY_FAILURES:
                    host_started = True
                last_error = {"failure": failure, "error": str(exc), "attempt": attempt}
                if attempt < MAX_ATTEMPTS and _retryable(data_dir, plugin_id, failure):
                    continue
                break
            host_started = True
            elapsed_s = round(time.monotonic() - started, 3)
            settings_sha256 = _settings_sha256(data_dir, plugin_id)
            _record_outcome(data_dir, plugin_id,
                            {"ok": True, "capability": candidate_capability,
                             "attempt": attempt, "loaded": True,
                             "elapsed_s": elapsed_s,
                             "settings_sha256": settings_sha256})
            outcome: dict[str, Any] = {"via": "plugin", "capability": candidate_capability,
                                       "plugin": plugin_id, "result": reply,
                                       "attempt": attempt, "loaded": True,
                                       "elapsed_s": elapsed_s,
                                       "settings_sha256": settings_sha256}
            if multiple:
                outcome["candidates"] = [str(row.get("plugin")) for row in chain]
                outcome["candidate_index"] = index
            if fallbacks:
                outcome["fallback_used"] = fallbacks
            return outcome
        _record_outcome(data_dir, plugin_id,
                        {"ok": False, "capability": candidate_capability,
                         "loaded": bool(host_started),
                         "error": last_error})
        following = chain[index + 1] if index + 1 < len(chain) else None
        if (following is not None and _fallback_enabled() and last_error is not None
                and last_error.get("failure") in PRE_DELIVERY_FAILURES):
            fallbacks.append(_fallback_record(candidate, following,
                                              capability=candidate_capability,
                                              error=last_error))
            continue
        break
    result: dict[str, Any] = {"via": "core", "capability": capability,
                              "result": fallback(), "fallback_reason": last_error,
                              "loaded": host_started}
    if multiple:
        result["candidates"] = [str(row.get("plugin")) for row in chain]
        result["fallback_chain"] = [
            {"plugin": str(row.get("plugin")), "capability": row.get("capability")}
            for row in chain]
        result["fallback_capability"] = last_capability
    if fallbacks:
        result["fallback_used"] = fallbacks
    return result


def outcomes(data_dir: Path) -> dict[str, Any]:
    state = plugin_registry._load_state(data_dir)
    return {plugin_id: record.get("last_outcome") for plugin_id, record in state["plugins"].items()}
