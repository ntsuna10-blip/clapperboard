"""Plugin registry: manifest validation, lifecycle, catalog merge, and safety rules."""
from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from production import adaptive_deploy, plugin_registry


def manifest(**overrides):
    base = {
        "schema": "ls5-plugin/1",
        "id": "demo.workflow-pack",
        "version": "1.0.0",
        "name": "Demo workflow pack",
        "author": "local",
        "license": "GPL-3.0-only",
        "source": {"kind": "local-folder"},
        "kind": "workflow-template",
        "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {"type": "object", "properties": {"quality": {"type": "string"}}}},
        "permissions": {"fs": True, "net": False, "exec": False},
        "capabilities": ["workflow.demo-pack"],
        "i18n": {"purpose": "示範用工作流範本包。"},
    }
    base.update(overrides)
    return base


def make_plugin(root: Path, **overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest(**overrides), ensure_ascii=False), encoding="utf-8")
    (root / "workflows").mkdir(exist_ok=True)
    (root / "workflows" / "demo.json").write_text("{}", encoding="utf-8")
    return root


def test_install_enable_disable_remove(tmp_path):
    data = tmp_path / "data"
    source = make_plugin(tmp_path / "src")
    result = plugin_registry.install(data, source)
    assert result["plugin"] == "demo.workflow-pack" and result["version"] == "1.0.0"
    rows = plugin_registry.list_plugins(data)
    assert rows and rows[0]["enabled"] is True and rows[0]["capabilities"] == ["workflow.demo-pack"]
    entries = plugin_registry.plugin_entries(data)
    assert entries and entries[0]["id"] == "plugin.demo.workflow-pack"
    assert entries[0]["plugin"]["permissions"] == {"fs": True, "net": False, "exec": False}

    plugin_registry.set_enabled(data, "demo.workflow-pack", False)
    assert plugin_registry.plugin_entries(data) == []
    plugin_registry.set_enabled(data, "demo.workflow-pack", True)
    assert plugin_registry.plugin_entries(data)

    plugin_registry.remove(data, "demo.workflow-pack")
    assert plugin_registry.list_plugins(data) == []


def test_rollback_returns_to_the_previous_version(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "v1", version="1.0.0"))
    plugin_registry.install(data, make_plugin(tmp_path / "v2", version="1.1.0"))
    assert plugin_registry.list_plugins(data)[0]["version"] == "1.1.0"
    result = plugin_registry.rollback(data, "demo.workflow-pack")
    assert result["version"] == "1.0.0" and result["previous"] == "1.1.0"
    assert plugin_registry.list_plugins(data)[0]["version"] == "1.0.0"
    # The state manifest must describe the version that is current again (the old code
    # left the newer manifest behind, so content-pack identity checks failed closed).
    restored = plugin_registry.installed_manifest(data, "demo.workflow-pack")
    assert restored["version"] == "1.0.0"
    assert restored["capabilities"] == ["workflow.demo-pack"]


def test_manifest_validation_rejects_bad_input(tmp_path):
    data = tmp_path / "data"
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, make_plugin(tmp_path / "bad-id", id="Bad ID"))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, make_plugin(tmp_path / "bad-version", version="1"))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, make_plugin(tmp_path / "bad-kind", kind="native-code"))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, make_plugin(tmp_path / "bad-perm", permissions={"root": True}))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, make_plugin(tmp_path / "bad-schema", schema="other/1"))


def test_zip_install_rejects_path_traversal(tmp_path):
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("../escape.txt", "x")
        bundle.writestr("manifest.json", json.dumps(manifest()))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(tmp_path / "data", archive)


def test_zip_install_works(tmp_path):
    source = make_plugin(tmp_path / "src")
    archive = tmp_path / "plugin.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for path in source.rglob("*"):
            if path.is_file():
                bundle.write(path, path.relative_to(source).as_posix())
    plugin_registry.install(tmp_path / "data", archive)
    assert plugin_registry.list_plugins(tmp_path / "data")[0]["version"] == "1.0.0"


def test_catalog_payload_merges_enabled_plugins(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src"))
    without = adaptive_deploy.catalog_payload()
    with_plugins = adaptive_deploy.catalog_payload(data)
    assert len(with_plugins["capabilities"]) == len(without["capabilities"]) + 1
    assert with_plugins["plugins"][0]["id"] == "demo.workflow-pack"
    assert with_plugins["counts"]["plugins"] == 1


def test_cli_lifecycle(tmp_path, capsys):
    data = tmp_path / "data"
    source = make_plugin(tmp_path / "src")
    assert plugin_registry.main(["--data-dir", str(data), "install", "--source", str(source)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["version"] == "1.0.0"
    assert plugin_registry.main(["--data-dir", str(data), "disable", "--id", "demo.workflow-pack"]) == 0
    assert plugin_registry.main(["--data-dir", str(data), "remove", "--id", "demo.workflow-pack"]) == 0
    assert plugin_registry.main(["--data-dir", str(data), "remove", "--id", "demo.workflow-pack"]) == 2

def test_configure_validates_and_stores_settings(tmp_path):
    data = tmp_path / "data"
    source = make_plugin(tmp_path / "src", settings={"schema": {
        "type": "object",
        "properties": {"quality": {"type": "string", "enum": ["standard", "high"]},
                       "steps": {"type": "integer"}},
    }})
    plugin_registry.install(data, source)
    result = plugin_registry.configure(data, "demo.workflow-pack", {"quality": "high", "steps": 8})
    assert result["settings"] == {"quality": "high", "steps": 8}
    row = plugin_registry.list_plugins(data)[0]
    assert row["settings"] == {"quality": "high", "steps": 8}
    assert row["settings_schema"]["properties"]["quality"]["enum"] == ["standard", "high"]
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.configure(data, "demo.workflow-pack", {"quality": "ultra"})
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.configure(data, "demo.workflow-pack", {"steps": "eight"})
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.configure(data, "demo.workflow-pack", {"unknown": 1})

def _zip_plugin(source: Path, archive: Path) -> str:
    import hashlib
    with zipfile.ZipFile(archive, "w") as bundle:
        for path in source.rglob("*"):
            if path.is_file():
                bundle.write(path, path.relative_to(source).as_posix())
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def test_zip_install_verifies_the_caller_digest(tmp_path):
    source = make_plugin(tmp_path / "src")
    archive = tmp_path / "plugin.zip"
    digest = _zip_plugin(source, archive)
    plugin_registry.install(tmp_path / "data", archive, expected_sha256=digest)
    row = plugin_registry.list_plugins(tmp_path / "data")[0]
    assert row["sha256"] == digest
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(tmp_path / "data2", archive, expected_sha256="0" * 64)

def test_expected_digest_is_enforced(tmp_path):
    source = make_plugin(tmp_path / "src")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(tmp_path / "data", source, expected_sha256="not-hex")


def test_scaffold_produces_an_installable_package(tmp_path):
    package = plugin_registry.scaffold(tmp_path / "generated", "demo.scaffold", kind="capability-adapter")
    manifest = json.loads((Path(package["path"]) / "manifest.json").read_text(encoding="utf-8"))
    plugin_registry.validate_manifest(manifest)
    assert manifest["entry"] == "adapter.py" and manifest["protocol"] == "stdin-json/1"
    plugin_registry.install(tmp_path / "data", Path(package["path"]))
    row = plugin_registry.list_plugins(tmp_path / "data")[0]
    assert row["id"] == "demo.scaffold" and row["kind"] == "capability-adapter"
    health = plugin_registry.run(tmp_path / "data", "demo.scaffold", {"op": "health"})
    assert health["ok"] is True and health["status"] == "ready"

def test_local_index_install_verifies_the_digest(tmp_path):
    source = make_plugin(tmp_path / "src")
    archive = tmp_path / "index" / "pack.zip"
    archive.parent.mkdir()
    digest = _zip_plugin(source, archive)
    index = tmp_path / "index" / "plugin-index.json"
    index.write_text(json.dumps({"schema": "ls5-plugin-index/1", "entries": [
        {"id": "demo.workflow-pack", "name": "Demo", "version": "1.0.0",
         "kind": "workflow-template", "license": "GPL-3.0-only",
         "sha256": digest, "source": {"path": "pack.zip"}},
    ]}), encoding="utf-8")
    entries = plugin_registry.load_index(index)
    assert entries[0]["id"] == "demo.workflow-pack"
    plugin_registry.install_from_index(tmp_path / "data", index, "demo.workflow-pack")
    row = plugin_registry.list_plugins(tmp_path / "data")[0]
    assert row["sha256"] == digest

    index.write_text(json.dumps({"schema": "ls5-plugin-index/1", "entries": [
        {"id": "demo.workflow-pack", "sha256": "0" * 64, "source": {"path": "pack.zip"}},
    ]}), encoding="utf-8")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install_from_index(tmp_path / "data2", index, "demo.workflow-pack")


def test_index_rejects_bad_entries_and_escapes(tmp_path):
    index = tmp_path / "plugin-index.json"
    index.write_text(json.dumps({"schema": "other/1", "entries": []}), encoding="utf-8")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.load_index(index)
    index.write_text(json.dumps({"schema": "ls5-plugin-index/1", "entries": [
        {"id": "demo.x", "sha256": "not-a-digest", "source": {"path": "x.zip"}},
    ]}), encoding="utf-8")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.load_index(index)
    index.write_text(json.dumps({"schema": "ls5-plugin-index/1", "entries": [
        {"id": "demo.x", "sha256": "0" * 64, "source": {"path": "../escape.zip"}},
    ]}), encoding="utf-8")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install_from_index(tmp_path / "data", index, "demo.x")

def test_control_sets_lock_priority_and_mode(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "src"))
    result = plugin_registry.control(data, "demo.workflow-pack", locked=True, priority=500, mode="manual")
    assert result == {"plugin": "demo.workflow-pack", "locked": True, "priority": 500, "mode": "manual"}
    row = plugin_registry.list_plugins(data)[0]
    assert row["locked"] is True and row["priority"] == 500 and row["mode"] == "manual"
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.control(data, "demo.workflow-pack", priority=-1)
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.control(data, "demo.workflow-pack", mode="sometimes")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.control(data, "missing", locked=True)


def test_selection_prefers_locked_then_priority(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "a", id="demo.alpha", capabilities=["cap.demo"]))
    plugin_registry.install(data, make_plugin(tmp_path / "b", id="demo.beta", capabilities=["cap.demo"]))
    plugin_registry.control(data, "demo.alpha", priority=10)
    plugin_registry.control(data, "demo.beta", priority=900)
    assert plugin_registry.select_plugin(data, "cap.demo")["id"] == "demo.beta"
    plugin_registry.control(data, "demo.alpha", locked=True)
    assert plugin_registry.select_plugin(data, "cap.demo")["id"] == "demo.alpha"
    plugin_registry.set_enabled(data, "demo.alpha", False)
    assert plugin_registry.select_plugin(data, "cap.demo")["id"] == "demo.beta"
    assert plugin_registry.select_plugin(data, "cap.absent") is None

def test_cli_select_reports_the_chosen_plugin(tmp_path, capsys):
    data = tmp_path / "data"
    plugin_registry.install(data, make_plugin(tmp_path / "a", id="demo.alpha", capabilities=["cap.demo"]))
    plugin_registry.install(data, make_plugin(tmp_path / "b", id="demo.beta", capabilities=["cap.demo"]))
    plugin_registry.control(data, "demo.beta", priority=700)
    assert plugin_registry.main(["--data-dir", str(data), "select", "--capability", "cap.demo"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["plugin"]["id"] == "demo.beta"
    assert plugin_registry.main(["--data-dir", str(data), "select", "--capability", "cap.absent"]) == 0
    missing = json.loads(capsys.readouterr().out)
    assert missing["plugin"] is None

def test_distribution_check_passes_a_clean_package(tmp_path):
    source = make_plugin(tmp_path / 'src')
    result = plugin_registry.validate_for_distribution(source)
    assert result['ok'] is True and result['problems'] == []


def test_distribution_check_rejects_private_assets_and_licences(tmp_path):
    source = make_plugin(tmp_path / 'src', license='Proprietary')
    (source / 'workflows' / 'take.wav').write_bytes(b'x')
    result = plugin_registry.validate_for_distribution(source)
    assert result['ok'] is False
    joined = ' | '.join(result['problems'])
    assert 'licence not allowed' in joined
    assert 'workflows/take.wav' in joined


def test_distribution_check_rejects_credential_markers(tmp_path):
    source = make_plugin(tmp_path / 'src')
    (source / 'notes.md').write_text('api_key = sk-live-123', encoding='utf-8')
    result = plugin_registry.validate_for_distribution(source)
    assert result['ok'] is False
    assert any('credential marker' in problem for problem in result['problems'])