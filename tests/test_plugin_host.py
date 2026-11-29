"""Isolated plugin host: protocol, timeouts, failure classes, env isolation, manifest rules."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import textwrap

import pytest

from production import plugin_host, plugin_registry


def write_plugin(root: Path, script: str, **manifest_overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "ls5-plugin/1",
        "id": "demo.adapter",
        "version": "1.0.0",
        "name": "Demo adapter",
        "author": "local",
        "license": "GPL-3.0-only",
        "source": {"kind": "local-folder"},
        "kind": "capability-adapter",
        "entry": "adapter.py",
        "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": ["adapter.demo"],
        "resources": {"timeout_s": 5},
        "failure_class": ["timeout", "nonzero_exit"],
    }
    manifest.update(manifest_overrides)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "adapter.py").write_text(textwrap.dedent(script), encoding="utf-8")
    return root


ECHO = """
import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": True, "op": request.get("op"), "echo": request.get("value")}))
"""

TIMEOUT = """
import time
time.sleep(30)
print("{}")
"""

CRASH = """
import sys
sys.stderr.write("boom")
sys.exit(3)
"""

BAD_JSON = """
print("not json")
"""

BIG = """
print("x" * 2000000)
"""

ENV_PROBE = """
import json, os
print(json.dumps({"ok": True, "secret": os.environ.get("LS5_TEST_SECRET"), "has_path": "PATH" in os.environ}))
"""


def test_call_and_health(tmp_path):
    plugin = write_plugin(tmp_path / "p", ECHO)
    reply = plugin_host.call(plugin, {"op": "health"})
    assert reply["ok"] is True and reply["op"] == "health" and reply["elapsed_s"] >= 0
    assert plugin_host.health(plugin)["ok"] is True


def test_timeout_is_classified_and_child_is_killed(tmp_path):
    plugin = write_plugin(tmp_path / "p", TIMEOUT)
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"}, timeout=1.0)
    assert excinfo.value.failure == "timeout"
    result = plugin_host.health(plugin, timeout=1.0)
    assert result["ok"] is False and result["failure"] == "timeout"


def test_nonzero_exit_reports_stderr(tmp_path):
    plugin = write_plugin(tmp_path / "p", CRASH)
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"})
    assert excinfo.value.failure == "nonzero_exit" and "boom" in str(excinfo.value)


def test_invalid_json_is_a_protocol_error(tmp_path):
    plugin = write_plugin(tmp_path / "p", BAD_JSON)
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"})
    assert excinfo.value.failure == "protocol_error"


def test_oversized_response_is_refused(tmp_path):
    plugin = write_plugin(tmp_path / "p", BIG)
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"})
    assert excinfo.value.failure == "oversized_response"


def test_environment_is_restricted(tmp_path, monkeypatch):
    monkeypatch.setenv("LS5_TEST_SECRET", "leak-me")
    plugin = write_plugin(tmp_path / "p", ENV_PROBE)
    reply = plugin_host.call(plugin, {"op": "run"})
    assert reply["secret"] is None and reply["has_path"] is True


def test_manifest_rules_for_executable_adapters(tmp_path):
    def validate(path: Path):
        return plugin_registry.validate_manifest(json.loads((path / "manifest.json").read_text(encoding="utf-8")))

    assert validate(write_plugin(tmp_path / "good", ECHO))["id"] == "demo.adapter"
    with pytest.raises(plugin_registry.PluginError):
        validate(write_plugin(tmp_path / "no-entry", ECHO, entry=""))
    with pytest.raises(plugin_registry.PluginError):
        validate(write_plugin(tmp_path / "escape", ECHO, entry="../adapter.py"))
    with pytest.raises(plugin_registry.PluginError):
        validate(write_plugin(tmp_path / "bad-protocol", ECHO, protocol="http/1"))
    with pytest.raises(plugin_registry.PluginError):
        validate(write_plugin(tmp_path / "bad-resources", ECHO, resources={"timeout_s": -1}))


def test_cli_reports_failure_as_json(tmp_path, capsys):
    plugin = write_plugin(tmp_path / "p", CRASH)
    assert plugin_host.main(["--plugin", str(plugin), "--request", '{"op":"run"}']) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False and payload["failure"] == "nonzero_exit"
