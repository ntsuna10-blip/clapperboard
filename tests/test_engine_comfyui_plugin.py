"""Retired ComfyUI engine plugin package: manifest, install refusal and legacy readability.

P1 (capability identity + retirement gate) makes engine.comfyui un-installable and un-selectable
with a concrete reason. The package stays on disk only so already-installed states and old
receipts remain readable/runnable; it is never a candidate for install, select or recommend.
The plugin package lives outside git at <internal-docs>/plugins/engine-comfyui;
override the directory with LS5_ENGINE_COMFYUI_PLUGIN. Tests skip when the package is absent.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket

import pytest

from production import capability_catalog, plugin_host, plugin_registry

PLUGIN_DIR = Path(os.environ.get("LS5_ENGINE_COMFYUI_PLUGIN")
                  or r"<internal-docs>\plugins\engine-comfyui")
PLUGIN_ID = "engine.comfyui"
CAPABILITY = "engine.comfyui"
EXPECTED_DEFAULTS = {"port": 8188, "host": "127.0.0.1", "startup_timeout_s": 120}

pytestmark = pytest.mark.skipif(
    not (PLUGIN_DIR / "manifest.json").is_file(),
    reason="comfyui engine plugin package is not staged at " + str(PLUGIN_DIR),
)


def load_manifest() -> dict:
    return json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))


def legacy_install(tmp_path: Path) -> tuple[Path, Path]:
    """Simulate a pre-P1 installed state without invoking the current retirement gate."""
    data = tmp_path / "data"
    installed = data / "plugins" / PLUGIN_ID / "versions" / "0.1.0"
    installed.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(PLUGIN_DIR, installed)
    plugin_registry._record_install(data, load_manifest(), None)
    return data, installed


def closed_loopback_port() -> int:
    """A loopback TCP port that nothing listens on (bound once, then released)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def missing_settings(tmp_path: Path) -> dict:
    """Settings that point at a ComfyUI install and Python that were never installed."""
    missing = tmp_path / "not-installed"
    return {"root_path": str(missing / "ComfyUI"), "python_path": str(missing / "python.exe"),
            "port": closed_loopback_port()}


def test_manifest_declares_the_retired_engine_and_is_refused():
    raw = load_manifest()
    assert raw["schema"] == "ls5-plugin/1"
    assert raw["id"] == PLUGIN_ID and raw["version"] == "0.1.0"
    assert raw["kind"] == "capability-adapter"
    assert raw["entry"] == "adapter.py" and raw["protocol"] == "stdin-json/1"
    assert raw["compat"] == {"core_min": "2.0.0"}
    assert raw["license"] == "GPL-3.0-only"
    assert raw["capabilities"] == [CAPABILITY]
    # Compatibility is unchanged; the retirement policy is what refuses the package now.
    assert plugin_registry.check_compatibility(raw) == {"ok": True, "reasons": []}
    with pytest.raises(plugin_registry.PluginError, match="已退役"):
        plugin_registry.validate_manifest(raw)
    assert capability_catalog.retirement_reason(CAPABILITY)
    assert capability_catalog.plugin_retirement_reason(PLUGIN_ID)


def test_deploy_rejects_the_retired_engine_package(tmp_path):
    data = tmp_path / "data"
    with pytest.raises(plugin_registry.PluginError, match="已退役"):
        plugin_registry.deploy(data, sources=[PLUGIN_DIR])
    assert not (data / "plugins" / PLUGIN_ID).exists()


def test_legacy_installed_engine_is_readable_but_never_selected(tmp_path):
    data, installed = legacy_install(tmp_path)
    assert installed.is_dir() and (installed / "adapter.py").is_file()
    rows = plugin_registry.list_plugins(data)
    assert rows[0]["id"] == PLUGIN_ID and rows[0]["enabled"] is True
    entries = plugin_registry.plugin_entries(data)
    assert entries and entries[0]["status"] == "retired"
    assert "已退役" in entries[0]["limits"]
    with pytest.raises(plugin_registry.PluginError, match="已退役"):
        plugin_registry.select_plugin(data, CAPABILITY)
    resolution = capability_catalog.resolve_capability(data, CAPABILITY)
    assert resolution["resolved"] is None and resolution["retired"]
    assert "已退役" in resolution["reasons"][0]


def test_host_ops_still_refuse_without_an_engine(tmp_path):
    _, installed = legacy_install(tmp_path)
    settings = missing_settings(tmp_path)
    reply = plugin_host.call(installed, {"op": "health", "settings": settings}, timeout=30)
    assert reply["ok"] is True and reply["configured"] is False
    assert reply["root_found"] is False and reply["python_found"] is False
    assert reply["running"] is False
    refused = plugin_host.call(installed, {"op": "start", "settings": settings}, timeout=30)
    assert refused["ok"] is False and refused["failure"] == "not_configured"
    workflow = {"3": {"class_type": "KSampler", "inputs": {"seed": 1}}}
    not_running = plugin_host.call(
        installed, {"op": "submit", "settings": settings, "workflow": workflow}, timeout=30)
    assert not_running["ok"] is False and not_running["failure"] == "not_running"
    stopped = plugin_host.call(installed, {"op": "stop"}, timeout=30)
    assert stopped["ok"] is True and stopped["stopped"] is False


def test_registry_run_keeps_working_for_a_legacy_install(tmp_path):
    data, _ = legacy_install(tmp_path)
    reply = plugin_registry.run(data, PLUGIN_ID,
                                {"op": "health", "settings": {"port": closed_loopback_port()}},
                                timeout=30)
    assert reply["ok"] is True and reply["configured"] is False and reply["running"] is False


def test_distribution_check_reports_the_retirement():
    result = plugin_registry.validate_for_distribution(PLUGIN_DIR)
    assert result["ok"] is False
    assert any("已退役" in problem for problem in result["problems"])
