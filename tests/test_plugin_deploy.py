"""Unified deployment: defaults, requirements, dependencies, batch and index reuse."""
from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from production import plugin_registry


def package(root: Path, plugin_id: str, *, version="1.0.0", deps=None, requires=None,
            settings=None, license="GPL-3.0-only") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": version, "name": plugin_id,
        "author": "local", "license": license, "source": {"kind": "local-folder"},
        "kind": "workflow-template", "compat": {"core_min": "2.0.0"},
        "settings": {"schema": settings or {"type": "object", "properties": {}}},
        "permissions": {}, "capabilities": [],
    }
    if deps:
        manifest["deps"] = deps
    if requires:
        manifest["requires"] = requires
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def test_install_applies_manifest_defaults(tmp_path):
    data = tmp_path / "data"
    manifest = {"type": "object", "properties": {"quality": {"type": "string", "default": "standard"}}}
    plugin_registry.deploy(data, sources=[package(tmp_path / "src", "demo.a", settings=manifest)])
    row = plugin_registry.list_plugins(data)[0]
    assert row["settings"] == {"quality": "standard"}


def test_hardware_requirement_is_enforced(tmp_path):
    data = tmp_path / "data"
    source = package(tmp_path / "src", "demo.hw", requires={"vram_gib": 999})
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.deploy(data, sources=[source])


def test_dependencies_are_reused_or_filled_from_the_index(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "dep", "demo.dep"))
    plugin_registry.deploy(data, sources=[package(tmp_path / "main", "demo.main", deps=[{"id": "demo.dep"}])])
    assert {row["id"] for row in plugin_registry.list_plugins(data)} == {"demo.dep", "demo.main"}

    other = tmp_path / "data2"
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.deploy(other, sources=[package(tmp_path / "m2", "demo.main2", deps=[{"id": "demo.dep"}])])


def test_batch_deploy_installs_every_source(tmp_path):
    data = tmp_path / "data"
    result = plugin_registry.deploy(data, sources=[
        package(tmp_path / "a", "demo.a"), package(tmp_path / "b", "demo.b")])
    assert result["count"] == 2
    assert sorted(row["id"] for row in plugin_registry.list_plugins(data)) == ["demo.a", "demo.b"]


def test_download_requires_a_pinned_digest(tmp_path):
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install_url(tmp_path / "data", "https://example.com/plugin.zip", "not-a-digest")
