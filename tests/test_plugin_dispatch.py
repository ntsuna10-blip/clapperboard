"""Plugin-first dispatch: fallback, retry budget, outcome recording."""
from __future__ import annotations

import json
from pathlib import Path
import textwrap

import pytest

from production import plugin_dispatch, plugin_host, plugin_registry


ECHO = """
import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": True, "value": request.get("value")}))
"""

CRASH = """
import sys
sys.stderr.write("nope")
sys.exit(4)
"""


def make_plugin(root: Path, script: str, plugin_id: str = "demo.adapter", **overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": "1.0.0", "name": "Demo",
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": ["cap.demo"], "resources": {"timeout_s": 5},
    }
    manifest.update(overrides)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "adapter.py").write_text(textwrap.dedent(script), encoding="utf-8")
    return root


def failing_host(monkeypatch, calls: list[str], failure: str) -> None:
    """Replace the isolated host call with one that always fails, counting calls."""
    def call(plugin_dir, request, *, timeout=None, manifest=None):
        calls.append(failure)
        raise plugin_host.HostError(f"simulated {failure}", failure)
    monkeypatch.setattr(plugin_host, "call", call)


def installed_data(tmp_path: Path, **overrides) -> Path:
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src", ECHO, **overrides))
    return data


def test_dispatch_uses_the_core_when_no_plugin_exists(tmp_path):
    result = plugin_dispatch.dispatch(tmp_path / "data", "cap.demo", {}, lambda: "core-value")
    assert result == {"via": "core", "capability": "cap.demo", "result": "core-value"}


def test_dispatch_prefers_the_selected_plugin(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src", ECHO))
    result = plugin_dispatch.dispatch(data, "cap.demo", {"value": 7}, lambda: "core-value")
    assert result["via"] == "plugin" and result["result"]["value"] == 7
    assert plugin_dispatch.outcomes(data)["demo.adapter"]["ok"] is True


def test_plugin_failure_falls_back_to_the_core(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src", CRASH))
    calls = []
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: calls.append(1) or "core-value")
    assert result["via"] == "core" and result["result"] == "core-value"
    assert len(calls) == 1
    assert result["fallback_reason"]["failure"] == "nonzero_exit"
    outcome = plugin_dispatch.outcomes(data)["demo.adapter"]
    assert outcome["ok"] is False and outcome["capability"] == "cap.demo"


def test_manual_mode_plugin_is_still_selected_by_helper(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src", ECHO))
    plugin_registry.control(data, "demo.adapter", mode="manual")
    assert plugin_registry.select_plugin(data, "cap.demo")["mode"] == "manual"

def test_auto_producer_stage_uses_the_core_when_no_plugin(tmp_path):
    from production import auto_producer

    calls = []

    def core(job, data_dir):
        calls.append((job.get('job_id'), data_dir))
        return {'keyframes': 3}

    runner = auto_producer._plugin_capable('gen.comfy_flux3_image', core)
    assert runner({'job_id': 'job-1', 'stage': 'KEYFRAMES'}, tmp_path) == {'keyframes': 3}
    assert calls == [('job-1', tmp_path)]

def test_keyframe_stage_runs_the_plugin_and_skips_the_core(tmp_path):
    from production import auto_producer

    data = tmp_path / 'data'
    plugin_registry.install(data, make_plugin(tmp_path / 'src', ECHO))
    calls = []

    def core(job, data_dir):
        calls.append('core')
        return {'keyframes': 0}

    runner = auto_producer._plugin_capable('cap.demo', core)
    result = runner({'job_id': 'job-9', 'stage': 'KEYFRAMES'}, data)
    assert result['ok'] is True and result['value'] is None
    assert calls == []
    assert plugin_dispatch.outcomes(data)['demo.adapter']['ok'] is True


def test_keyframe_stage_falls_back_when_the_plugin_crashes(tmp_path):
    from production import auto_producer

    data = tmp_path / 'data'
    plugin_registry.install(data, make_plugin(tmp_path / 'src', CRASH))
    calls = []

    def core(job, data_dir):
        calls.append('core')
        return {'keyframes': 5}

    runner = auto_producer._plugin_capable('cap.demo', core)
    assert runner({'job_id': 'job-9', 'stage': 'KEYFRAMES'}, data) == {'keyframes': 5}
    assert calls == ['core']


def test_non_idempotent_timeout_gets_no_retry(tmp_path, monkeypatch):
    data = installed_data(tmp_path)
    calls: list[str] = []
    failing_host(monkeypatch, calls, "timeout")
    core_calls = []
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: core_calls.append(1) or "core")
    assert result["via"] == "core" and core_calls == [1]
    assert result["fallback_reason"]["failure"] == "timeout"
    assert len(calls) == 1, "a non-idempotent timeout may already have run; never repeat it"


def test_idempotent_timeout_gets_one_bounded_retry(tmp_path, monkeypatch):
    data = installed_data(tmp_path, idempotent=True)
    calls: list[str] = []
    failing_host(monkeypatch, calls, "timeout")
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: "core")
    assert result["via"] == "core"
    assert len(calls) == plugin_dispatch.MAX_ATTEMPTS == 2
    outcome = plugin_dispatch.outcomes(data)["demo.adapter"]
    assert outcome["ok"] is False and outcome["error"]["attempt"] == 2


@pytest.mark.parametrize("idempotent", [False, True])
@pytest.mark.parametrize("failure", ["nonzero_exit", "protocol_error", "oversized_response"])
def test_side_effect_failures_are_never_retried(tmp_path, monkeypatch, idempotent, failure):
    data = installed_data(tmp_path, idempotent=idempotent)
    calls: list[str] = []
    failing_host(monkeypatch, calls, failure)
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: "core")
    assert result["via"] == "core" and result["fallback_reason"]["failure"] == failure
    assert len(calls) == 1


@pytest.mark.parametrize("idempotent", [False, True])
def test_spawn_error_is_retried_once(tmp_path, monkeypatch, idempotent):
    data = installed_data(tmp_path, idempotent=idempotent)
    calls: list[str] = []
    failing_host(monkeypatch, calls, "spawn_error")
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: "core")
    assert result["via"] == "core"
    assert len(calls) == plugin_dispatch.MAX_ATTEMPTS, "spawn_error never delivered the request"


def test_idempotent_manifest_field_is_optional_and_validated(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src", ECHO, idempotent=True))
    assert plugin_registry.installed_manifest(data, "demo.adapter")["idempotent"] is True

    absent = tmp_path / "absent"
    plugin_registry.install(absent, make_plugin(tmp_path / "src2", ECHO))
    assert plugin_registry.installed_manifest(absent, "demo.adapter")["idempotent"] is False

    with pytest.raises(plugin_registry.PluginError, match="idempotent"):
        plugin_registry.install(tmp_path / "bad", make_plugin(tmp_path / "src3", ECHO, idempotent="yes"))
