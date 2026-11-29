"""Registry-level plugin execution: enabled gating, adapter kind, timeout propagation."""
from __future__ import annotations

import json
from pathlib import Path
import textwrap

import pytest

from production import plugin_host, plugin_registry


ECHO = """
import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": True, "op": request.get("op"), "echo": request.get("value")}))
"""

SLOW = """
import time
time.sleep(30)
print("{}")
"""

SETTINGS_SCHEMA = {"schema": {"type": "object", "properties": {
    "quality": {"type": "string", "enum": ["standard", "high"], "default": "standard"},
    "steps": {"type": "integer", "default": 4},
    "seed": {"type": "integer"},
}}}

SETTINGS_ECHO = """
import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": True, "settings": request.get("settings")}))
"""


def adapter(root: Path, script: str, plugin_id: str = "demo.adapter", **overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": "1.0.0", "name": "Demo adapter",
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": ["adapter.demo"], "resources": {"timeout_s": 5},
    }
    manifest.update(overrides)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "adapter.py").write_text(textwrap.dedent(script), encoding="utf-8")
    return root


def test_run_executes_an_enabled_adapter(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "src", ECHO))
    result = plugin_registry.run(data, "demo.adapter", {"op": "plan", "value": "shot-1"})
    assert result["ok"] is True and result["echo"] == "shot-1" and result["op"] == "plan"
    assert result["elapsed_s"] >= 0


def test_disabled_plugin_cannot_run(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "src", ECHO))
    plugin_registry.set_enabled(data, "demo.adapter", False)
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.run(data, "demo.adapter", {"op": "plan"})


def test_non_adapter_plugin_cannot_run(tmp_path):
    data = tmp_path / "data"
    source = tmp_path / "data-pack"
    source.mkdir()
    (source / "manifest.json").write_text(json.dumps({
        "schema": "ls5-plugin/1", "id": "demo.pack", "version": "1.0.0", "name": "Pack",
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "workflow-template", "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {}}, "permissions": {}, "capabilities": [],
    }), encoding="utf-8")
    plugin_registry.install(data, source)
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.run(data, "demo.pack", {"op": "plan"})


def test_timeout_is_reported_by_the_host(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "src", SLOW))
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_registry.run(data, "demo.adapter", {"op": "plan"}, timeout=1.0)
    assert excinfo.value.failure == "timeout"


def test_missing_plugin_is_refused(tmp_path):
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.run(tmp_path / "data", "nope", {"op": "plan"})


def resolving_adapter(tmp_path: Path) -> Path:
    return adapter(tmp_path / "src", SETTINGS_ECHO, settings=SETTINGS_SCHEMA)


def test_run_injects_defaults_and_saved_settings(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, resolving_adapter(tmp_path))
    request = {"op": "plan"}
    reply = plugin_registry.run(data, "demo.adapter", request)
    assert reply["settings"] == {"quality": "standard", "steps": 4}
    assert request == {"op": "plan"}, "run must not mutate the caller's request dict"

    plugin_registry.configure(data, "demo.adapter", {"quality": "high", "seed": 7})
    reply = plugin_registry.run(data, "demo.adapter", {"op": "plan"})
    assert reply["settings"] == {"quality": "high", "steps": 4, "seed": 7}


def test_run_accepts_caller_hints_but_saved_settings_win(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, resolving_adapter(tmp_path))
    reply = plugin_registry.run(data, "demo.adapter", {"op": "plan", "settings": {"seed": 9}})
    assert reply["settings"] == {"quality": "standard", "steps": 4, "seed": 9}

    plugin_registry.configure(data, "demo.adapter", {"seed": 1})
    reply = plugin_registry.run(data, "demo.adapter", {"op": "plan", "settings": {"seed": 9}})
    assert reply["settings"]["seed"] == 1, "the stored setting must not be overridden by a request"


def test_invalid_stored_settings_fail_closed_before_the_host_call(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, resolving_adapter(tmp_path))
    state_path = data / "plugins" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["plugins"]["demo.adapter"]["settings"] = {"quality": "ultra"}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    calls = []
    monkeypatch.setattr(plugin_host, "call", lambda *args, **kwargs: calls.append(args) or {"ok": True})
    with pytest.raises(plugin_registry.PluginError, match="settings are invalid"):
        plugin_registry.run(data, "demo.adapter", {"op": "plan"})
    assert calls == [], "an invalid setting must fail before the isolated host is started"


def test_invalid_manifest_setting_default_fails_closed(tmp_path, monkeypatch):
    data = tmp_path / "data"
    schema = {"schema": {"type": "object", "properties": {
        "quality": {"type": "string", "default": 7}}}}
    plugin_registry.install(data, adapter(tmp_path / "src", SETTINGS_ECHO, settings=schema))
    calls = []
    monkeypatch.setattr(plugin_host, "call", lambda *args, **kwargs: calls.append(args) or {"ok": True})
    with pytest.raises(plugin_registry.PluginError, match="settings are invalid"):
        plugin_registry.run(data, "demo.adapter", {"op": "plan"})
    assert calls == []


def test_request_settings_must_be_an_object(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, resolving_adapter(tmp_path))
    calls = []
    monkeypatch.setattr(plugin_host, "call", lambda *args, **kwargs: calls.append(args) or {"ok": True})
    with pytest.raises(plugin_registry.PluginError, match="settings must be an object"):
        plugin_registry.run(data, "demo.adapter", {"op": "plan", "settings": ["seed"]})
    assert calls == []

def test_manifest_timeout_above_the_legacy_120s_cap_is_honored(tmp_path, monkeypatch):
    """npr declares 900 s and blender 1800 s; the old hard cap killed compliant renders."""
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "src", ECHO, resources={"timeout_s": 900}))
    seen: list = []
    monkeypatch.setattr(plugin_host, "call", lambda *args, **kwargs: seen.append(kwargs.get("timeout")) or {"ok": True})
    plugin_registry.run(data, "demo.adapter", {"op": "plan"})
    assert seen == [900.0]

    # A pathological declaration is still bounded by the safety ceiling.
    data2 = tmp_path / "data2"
    plugin_registry.install(data2, adapter(tmp_path / "src2", ECHO, resources={"timeout_s": 7200}))
    plugin_registry.run(data2, "demo.adapter", {"op": "plan"})
    assert seen[-1] == plugin_registry.PLUGIN_TIMEOUT_CEILING_S == 1800.0

    # An explicit caller timeout still wins and is bounded the same way.
    plugin_registry.run(data, "demo.adapter", {"op": "plan"}, timeout=45.0)
    assert seen[-1] == 45.0
