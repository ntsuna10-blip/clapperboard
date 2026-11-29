"""Plugin-first dispatch with a core fallback.

Stages that can be served by a plugin call dispatch(); the selected plugin runs in
the isolated host, and any host failure falls back to the core implementation with
a bounded retry recorded in the plugin state. Formal outcomes are still committed
by the core only.

Retry policy is declared by the plugin manifest. A request is retried only when the
failure proves it was never delivered (spawn_error); a timeout is also retried once
when the plugin declares idempotent=true. Nonzero exits, protocol errors and
oversized responses are never retried automatically, because the adapter may already
have performed the side effect (paid cloud call, GPU render, written file).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable

from production import plugin_host, plugin_registry

SCHEMA = "ls5-plugin-dispatch/1"
MAX_ATTEMPTS = 2


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def dispatch(data_dir: Path, capability: str, request: dict[str, Any],
             fallback: Callable[[], Any]) -> dict[str, Any]:
    """Run a plugin for the capability, or fall back to the core implementation."""
    plugin = plugin_registry.select_plugin(data_dir, capability)
    if plugin is None:
        return {"via": "core", "capability": capability, "result": fallback()}
    last_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            reply = plugin_registry.run(data_dir, plugin["id"], request)
        except (plugin_host.HostError, plugin_registry.PluginError) as exc:
            failure = getattr(exc, "failure", "plugin_error")
            last_error = {"failure": failure, "error": str(exc), "attempt": attempt}
            if attempt < MAX_ATTEMPTS and _retryable(data_dir, plugin["id"], failure):
                continue
            break
        _record_outcome(data_dir, plugin["id"], {"ok": True, "capability": capability, "attempt": attempt})
        return {"via": "plugin", "capability": capability, "plugin": plugin["id"],
                "result": reply, "attempt": attempt}
    _record_outcome(data_dir, plugin["id"], {"ok": False, "capability": capability, "error": last_error})
    return {"via": "core", "capability": capability, "result": fallback(),
            "fallback_reason": last_error}


def outcomes(data_dir: Path) -> dict[str, Any]:
    state = plugin_registry._load_state(data_dir)
    return {plugin_id: record.get("last_outcome") for plugin_id, record in state["plugins"].items()}
