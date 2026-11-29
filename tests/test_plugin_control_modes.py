"""Plugin control modes: hybrid mode, per-key locks, resolved settings and snapshots."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from production import plugin_registry

SETTINGS = {"schema": {"type": "object", "properties": {
    "quality": {"type": "string", "enum": ["standard", "high"], "default": "standard"},
    "steps": {"type": "integer", "default": 4},
    "seed": {"type": "integer"},
}}}


def manifest(**overrides):
    base = {
        "schema": "ls5-plugin/1",
        "id": "control.demo",
        "version": "1.0.0",
        "name": "Control demo",
        "author": "local",
        "license": "GPL-3.0-only",
        "source": {"kind": "local-folder"},
        "kind": "workflow-template",
        "compat": {"core_min": "2.0.0"},
        "settings": json.loads(json.dumps(SETTINGS)),
        "permissions": {"fs": False, "net": False, "exec": False},
        "capabilities": ["cap.control"],
    }
    base.update(overrides)
    return base


def package(root: Path, **overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest(**overrides)), encoding="utf-8")
    (root / "payload.json").write_text("{}", encoding="utf-8")
    return root


def install(data_dir: Path, root: Path, **overrides) -> Path:
    plugin_registry.install(data_dir, package(root, **overrides))
    return root


@pytest.fixture()
def data(tmp_path):
    path = tmp_path / "data"
    install(path, tmp_path / "src")
    return path


def state_text(data: Path) -> str:
    return (data / "plugins" / "state.json").read_text(encoding="utf-8")


def test_configure_accepts_resent_locked_value(data):
    plugin_registry.configure(data, "control.demo", {"quality": "high"})
    plugin_registry.control(data, "control.demo", locked_settings=["quality"])
    assert plugin_registry.configure(data, "control.demo", {"quality": "high", "steps": 8}) == {
        "plugin": "control.demo", "settings": {"quality": "high", "steps": 8}}
    with pytest.raises(plugin_registry.PluginError, match="settings are locked"):
        plugin_registry.configure(data, "control.demo", {"quality": "standard"})
    assert plugin_registry.list_plugins(data)[0]["settings"] == {"quality": "high", "steps": 8}

def test_control_accepts_hybrid_mode(data):
    result = plugin_registry.control(data, "control.demo", mode="hybrid")
    assert result == {"plugin": "control.demo", "locked": False, "priority": 0, "mode": "hybrid"}
    assert plugin_registry.list_plugins(data)[0]["mode"] == "hybrid"
    assert plugin_registry.resolve_settings(data, "control.demo")["mode"] == "hybrid"
    with pytest.raises(plugin_registry.PluginError, match="auto, hybrid or manual"):
        plugin_registry.control(data, "control.demo", mode="sometimes")


def test_control_rejects_unknown_settings_locks(data):
    with pytest.raises(plugin_registry.PluginError, match="unknown settings to lock"):
        plugin_registry.control(data, "control.demo", locked_settings=["ghost"])
    assert plugin_registry.resolve_settings(data, "control.demo")["locked"] == []
    with pytest.raises(plugin_registry.PluginError, match="list of setting names"):
        plugin_registry.control(data, "control.demo", locked_settings="quality")
    plugin_registry.control(data, "control.demo", locked_settings=["seed", "quality", "quality"])
    assert plugin_registry.list_plugins(data)[0]["locked_settings"] == ["quality", "seed"]
    plugin_registry.control(data, "control.demo", locked_settings=[])
    assert plugin_registry.resolve_settings(data, "control.demo")["locked"] == []


def test_configure_refuses_locked_key_until_forced(data):
    plugin_registry.control(data, "control.demo", locked_settings=["quality"])
    with pytest.raises(plugin_registry.PluginError, match="settings are locked"):
        plugin_registry.configure(data, "control.demo", {"quality": "high"})
    assert plugin_registry.list_plugins(data)[0]["settings"] == {}
    assert plugin_registry.configure(data, "control.demo", {"steps": 8}) == {
        "plugin": "control.demo", "settings": {"steps": 8}}
    forced = plugin_registry.configure(data, "control.demo", {"quality": "high"}, force=True)
    assert forced == {"plugin": "control.demo", "settings": {"quality": "high"}}
    assert plugin_registry.list_plugins(data)[0]["settings"] == {"quality": "high"}
    with pytest.raises(plugin_registry.PluginError, match="unknown settings"):
        plugin_registry.configure(data, "control.demo", {"ghost": 1}, force=True)
    assert plugin_registry.list_plugins(data)[0]["locked_settings"] == ["quality"]


def test_resolve_settings_shapes_and_precedence(data):
    plugin_registry.configure(data, "control.demo", {"quality": "high", "steps": 8})
    view = plugin_registry.resolve_settings(data, "control.demo")
    assert set(view) == {"defaults", "overrides", "effective", "locked", "mode"}
    assert view["defaults"] == {"quality": "standard", "steps": 4}
    assert view["overrides"] == {"quality": "high", "steps": 8}
    assert view["effective"] == {"quality": "high", "steps": 8}
    assert view["locked"] == [] and view["mode"] == "auto"
    plugin_registry.control(data, "control.demo", mode="hybrid", locked_settings=["quality"])
    hybrid = plugin_registry.resolve_settings(data, "control.demo")
    assert hybrid["effective"]["quality"] == "high" and hybrid["locked"] == ["quality"]
    with pytest.raises(plugin_registry.PluginError, match="not installed"):
        plugin_registry.resolve_settings(data, "control.missing")
    before = state_text(data)
    plugin_registry.resolve_settings(data, "control.demo")
    assert state_text(data) == before, "resolve_settings must be a pure read"


def test_list_plugins_reports_stored_and_effective_settings(data):
    plugin_registry.configure(data, "control.demo", {"steps": 8})
    row = plugin_registry.list_plugins(data)[0]
    assert row["settings"] == {"steps": 8}
    assert row["settings_effective"] == {"quality": "standard", "steps": 8}
    assert row["locked_settings"] == []
    plugin_registry.control(data, "control.demo", locked_settings=["steps"])
    row = plugin_registry.list_plugins(data)[0]
    assert row["settings"] == {"steps": 8} and row["locked_settings"] == ["steps"]


def test_snapshot_roundtrip_preserves_control_state_and_caps_at_five(data):
    plugin_registry.control(data, "control.demo", locked=True, priority=42, mode="hybrid",
                            locked_settings=["quality"])
    plugin_registry.configure(data, "control.demo", {"quality": "high", "steps": 8}, force=True)
    first = plugin_registry.save_settings_snapshot(data, "control.demo")
    plugin_registry.configure(data, "control.demo", {"quality": "standard", "steps": 2}, force=True)
    second = plugin_registry.save_settings_snapshot(data, "control.demo")
    assert (first, second) == (1, 2)
    restored = plugin_registry.restore_settings_snapshot(data, "control.demo", first)
    assert restored["settings"] == {"quality": "high", "steps": 8}
    row = plugin_registry.list_plugins(data)[0]
    assert (row["version"], row["locked"], row["priority"], row["mode"]) == (
        "1.0.0", True, 42, "hybrid")
    assert row["locked_settings"] == ["quality"]
    again = plugin_registry.restore_settings_snapshot(data, "control.demo", first)
    assert again["settings"] == {"quality": "high", "steps": 8}
    ids = [plugin_registry.save_settings_snapshot(data, "control.demo") for _ in range(5)]
    assert ids == [3, 4, 5, 6, 7]
    stored = json.loads(state_text(data))["plugins"]["control.demo"]["settings_snapshots"]
    assert [item["id"] for item in stored] == [3, 4, 5, 6, 7]
    with pytest.raises(plugin_registry.PluginError, match="not found"):
        plugin_registry.restore_settings_snapshot(data, "control.demo", second)
    assert plugin_registry.restore_settings_snapshot(data, "control.demo", 7)["settings"] == {
        "quality": "high", "steps": 8}


def test_restore_missing_or_absent_snapshot_is_safe(data):
    before = state_text(data)
    with pytest.raises(plugin_registry.PluginError, match="not found"):
        plugin_registry.restore_settings_snapshot(data, "control.demo", 1)
    assert state_text(data) == before
    with pytest.raises(plugin_registry.PluginError, match="integer"):
        plugin_registry.restore_settings_snapshot(data, "control.demo", "1")
    assert plugin_registry.save_settings_snapshot(data, "control.demo") == 1
    with pytest.raises(plugin_registry.PluginError, match="not found"):
        plugin_registry.restore_settings_snapshot(data, "control.demo", 99)
    assert plugin_registry.restore_settings_snapshot(data, "control.demo", 1)["settings"] == {}
    assert plugin_registry.save_settings_snapshot(data, "control.demo") == 2


def test_existing_auto_manual_behavior_is_byte_compatible(data):
    result = plugin_registry.control(data, "control.demo", locked=True, priority=500, mode="manual")
    assert result == {"plugin": "control.demo", "locked": True, "priority": 500, "mode": "manual"}
    assert plugin_registry.select_plugin(data, "cap.control") == {
        "id": "control.demo", "version": "1.0.0", "priority": 500, "locked": True, "mode": "manual"}
    auto = plugin_registry.control(data, "control.demo", locked=False, priority=0, mode="auto")
    assert auto == {"plugin": "control.demo", "locked": False, "priority": 0, "mode": "auto"}
    assert plugin_registry.configure(data, "control.demo", {"steps": 3}) == {
        "plugin": "control.demo", "settings": {"steps": 3}}
    with pytest.raises(plugin_registry.PluginError, match="integer between 0 and 1000"):
        plugin_registry.control(data, "control.demo", priority=-1)
    with pytest.raises(plugin_registry.PluginError, match="not installed"):
        plugin_registry.control(data, "control.missing", locked=True)


def test_locks_and_snapshots_survive_reinstall(data, tmp_path):
    plugin_registry.control(data, "control.demo", mode="hybrid", locked_settings=["quality"])
    plugin_registry.configure(data, "control.demo", {"quality": "high"}, force=True)
    snapshot = plugin_registry.save_settings_snapshot(data, "control.demo")
    install(data, tmp_path / "src-again")
    row = plugin_registry.list_plugins(data)[0]
    assert (row["mode"], row["locked_settings"]) == ("hybrid", ["quality"])
    assert plugin_registry.restore_settings_snapshot(data, "control.demo", snapshot)["settings"] == {
        "quality": "high"}


def test_legacy_manifest_installs_with_new_fields(tmp_path):
    data = tmp_path / "legacy-data"
    install(data, tmp_path / "legacy", id="control.legacy", settings={}, compat={})
    row = plugin_registry.list_plugins(data)[0]
    assert row["settings"] == {} and row["locked_settings"] == []
    assert row["settings_effective"] == {}
    assert plugin_registry.resolve_settings(data, "control.legacy") == {
        "defaults": {}, "overrides": {}, "effective": {}, "locked": [], "mode": "auto"}
    plugin_registry.control(data, "control.legacy", mode="hybrid")
    snapshot = plugin_registry.save_settings_snapshot(data, "control.legacy")
    assert plugin_registry.restore_settings_snapshot(
        data, "control.legacy", snapshot)["settings"] == {}


def test_deploy_compatibility_gate_still_refuses_incompatible(tmp_path):
    data = tmp_path / "deploy-data"
    incompatible = package(tmp_path / "incompatible", requires_core=">=99.0")
    with pytest.raises(plugin_registry.PluginError, match="requires core"):
        plugin_registry.deploy(data, sources=[incompatible])
    assert plugin_registry.list_plugins(data) == []
    plugin_registry.deploy(data, sources=[package(tmp_path / "compatible")])
    row = plugin_registry.list_plugins(data)[0]
    assert row["settings"] == {"quality": "standard", "steps": 4}
    assert row["settings_effective"] == {"quality": "standard", "steps": 4}
