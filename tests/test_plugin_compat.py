"""Plugin compatibility: manifest ranges, platform probe and the deterministic resolver."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from production import plugin_registry


def manifest(**overrides):
    base = {
        "schema": "ls5-plugin/1",
        "id": "compat.demo",
        "version": "1.0.0",
        "name": "Compat demo",
        "author": "local",
        "license": "GPL-3.0-only",
        "source": {"kind": "local-folder"},
        "kind": "workflow-template",
        "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {"type": "object", "properties": {}}},
        "permissions": {},
        "capabilities": [],
    }
    base.update(overrides)
    return base


def package(root: Path, plugin_id: str = "compat.demo", *, version: str = "1.0.0", **overrides) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    payload = manifest(id=plugin_id, version=version, **overrides)
    (root / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    return root


def entry(version: str = "1.0.0", plugin_id: str = "compat.demo", **overrides) -> dict:
    return {"id": plugin_id, "version": version,
            "manifest": manifest(id=plugin_id, version=version, **overrides)}


def _zip_package(source: Path, archive: Path) -> str:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w") as bundle:
        for path in source.rglob("*"):
            if path.is_file():
                bundle.write(path, path.relative_to(source).as_posix())
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def _write_index(index_dir: Path, entries: list[dict]) -> Path:
    index_dir.mkdir(parents=True, exist_ok=True)
    index = index_dir / "plugin-index.json"
    index.write_text(json.dumps({"schema": "ls5-plugin-index/1", "entries": entries}),
                     encoding="utf-8")
    return index


def test_manifest_validation_accepts_and_rejects_new_fields():
    plugin_registry.validate_manifest(manifest(
        requires_core=">=2.0,<3",
        contracts={"plugin_api": ">=1.0,<2", "capability": "1.0.0", "data": "~=1.0"},
        platform={"os": ["windows", "linux"], "arch": ["x86_64"]},
        conflicts=["compat.other"],
        deps=[{"id": "compat.dep", "version": ">=1.0"}, "compat.plain-dep"],
    ))
    bad_fields = [
        {"requires_core": "banana"},
        {"contracts": {"unknown_api": ">=1"}},
        {"contracts": {"plugin_api": "not a range"}},
        {"contracts": "plugin_api"},
        {"platform": {"os": ["android"]}},
        {"platform": {"os": "windows"}},
        {"platform": {"arch": ["x86_64"]}},
        {"conflicts": ["Bad ID"]},
        {"deps": [{"id": "compat.dep", "version": "banana"}]},
    ]
    for bad in bad_fields:
        with pytest.raises(plugin_registry.PluginError):
            plugin_registry.validate_manifest(manifest(**bad))


def test_core_range_pass_and_fail():
    assert plugin_registry.check_compatibility(manifest(requires_core=">=2.0,<3")) == {
        "ok": True, "reasons": []}
    rejected = plugin_registry.check_compatibility(manifest(requires_core=">=3.0,<4"))
    assert rejected["ok"] is False
    assert any("requires core" in reason for reason in rejected["reasons"])
    legacy = plugin_registry.check_compatibility(manifest())
    assert legacy["ok"] is True


def test_contracts_pass_and_unknown_contract_fails():
    accepted = plugin_registry.check_compatibility(
        manifest(contracts={"plugin_api": ">=1.0,<2", "capability": "1.0.0"}))
    assert accepted["ok"] is True
    rejected = plugin_registry.check_compatibility(manifest(contracts={"plugin_api": ">=9.0"}))
    assert rejected["ok"] is False and any("contract plugin_api" in reason for reason in rejected["reasons"])
    unknown = plugin_registry.check_compatibility(
        manifest(contracts={"plugin_api": ">=1", "quantum_api": ">=1"}))
    assert unknown["ok"] is False
    assert any("unknown contract" in reason and "quantum_api" in reason for reason in unknown["reasons"])


def test_platform_mismatch_fails_and_match_passes():
    declared = manifest(platform={"os": ["windows", "linux"], "arch": ["x86_64"]})
    assert plugin_registry.check_compatibility(
        declared, platform={"os": "linux", "arch": "x86_64"})["ok"] is True
    os_mismatch = plugin_registry.check_compatibility(
        manifest(platform={"os": ["linux"]}), platform={"os": "windows", "arch": "x86_64"})
    assert os_mismatch["ok"] is False
    assert any("platform os" in reason for reason in os_mismatch["reasons"])
    arch_mismatch = plugin_registry.check_compatibility(
        manifest(platform={"os": ["windows"], "arch": ["arm64"]}),
        platform={"os": "windows", "arch": "x86_64"})
    assert arch_mismatch["ok"] is False
    assert any("platform arch" in reason for reason in arch_mismatch["reasons"])


def test_platform_probe_maps_known_hosts(monkeypatch):
    monkeypatch.setattr(plugin_registry.sys, "platform", "win32")
    monkeypatch.setattr(plugin_registry.platform, "machine", lambda: "AMD64")
    assert plugin_registry.current_platform() == {"os": "windows", "arch": "x86_64"}
    monkeypatch.setattr(plugin_registry.sys, "platform", "darwin")
    monkeypatch.setattr(plugin_registry.platform, "machine", lambda: "arm64")
    assert plugin_registry.current_platform() == {"os": "darwin", "arch": "arm64"}
    monkeypatch.setattr(plugin_registry.sys, "platform", "linux")
    monkeypatch.setattr(plugin_registry.platform, "machine", lambda: "aarch64")
    assert plugin_registry.current_platform() == {"os": "linux", "arch": "arm64"}


def test_conflict_with_installed_plugin_fails_and_absent_conflict_passes():
    declared = manifest(conflicts=["compat.other"])
    assert plugin_registry.check_compatibility(declared, installed={})["ok"] is True
    rejected = plugin_registry.check_compatibility(declared, installed={"compat.other": "1.0.0"})
    assert rejected["ok"] is False
    assert any("conflict" in reason for reason in rejected["reasons"])


def test_dependency_version_range_is_enforced():
    declared = manifest(deps=[{"id": "compat.dep", "version": ">=2.0,<3"}])
    assert plugin_registry.check_compatibility(declared, installed={"compat.dep": "2.1.0"})["ok"] is True
    rejected = plugin_registry.check_compatibility(declared, installed={"compat.dep": "1.4.0"})
    assert rejected["ok"] is False
    assert any("dependency compat.dep" in reason for reason in rejected["reasons"])
    # A dependency that is not installed yet is installed by deploy(); the gate cannot judge it.
    assert plugin_registry.check_compatibility(declared, installed={})["ok"] is True


def test_legacy_manifests_without_new_fields_still_install(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "legacy"))
    assert plugin_registry.list_plugins(data)[0]["version"] == "1.0.0"
    other = tmp_path / "data2"
    result = plugin_registry.deploy(other, sources=[package(tmp_path / "legacy-deploy", "compat.legacy")])
    assert result["count"] == 1
    assert plugin_registry.list_plugins(other)[0]["id"] == "compat.legacy"


def test_resolve_candidate_picks_the_highest_stable_version():
    result = plugin_registry.resolve_candidate(
        [entry(version="1.0.0"), entry(version="2.0.0"), entry(version="1.5.0")])
    assert result["entry"]["version"] == "2.0.0"
    assert result["reasons"] == [] and result["skipped"] == []


def test_resolve_candidate_skips_prereleases_when_a_stable_exists():
    result = plugin_registry.resolve_candidate(
        [entry(version="2.0.0-rc.1"), entry(version="1.0.0")])
    assert result["entry"]["version"] == "1.0.0"
    only_prerelease = plugin_registry.resolve_candidate([entry(version="2.0.0-rc.1")])
    assert only_prerelease["entry"]["version"] == "2.0.0-rc.1"


def test_resolve_candidate_falls_back_to_an_older_compatible_version():
    result = plugin_registry.resolve_candidate([
        entry(version="2.0.0", requires_core=">=3.0,<4"),
        entry(version="1.5.0"),
        entry(version="1.0.0"),
    ])
    assert result["entry"]["version"] == "1.5.0"
    assert [row["version"] for row in result["skipped"]] == ["2.0.0"]
    assert any("requires core" in reason for reason in result["reasons"])


def test_resolve_candidate_returns_reasons_when_nothing_is_compatible():
    result = plugin_registry.resolve_candidate([
        entry(version="2.0.0", requires_core=">=3.0,<4"),
        entry(version="1.0.0", requires_core=">=9.0"),
    ])
    assert result["entry"] is None
    assert result["reasons"] and all("requires core" in reason for reason in result["reasons"])
    assert {row["version"] for row in result["skipped"]} == {"1.0.0", "2.0.0"}


def test_deploy_accepts_a_fully_declared_compatible_plugin(tmp_path):
    source = package(
        tmp_path / "declared", "compat.declared",
        requires_core=">=2.0,<3",
        contracts={"plugin_api": ">=1.0,<2", "capability": "1.0.0", "data": "~=1.0"},
        platform={"os": ["windows", "linux", "darwin"]},
        conflicts=["compat.absent"],
        deps=[{"id": "compat.dep"}],
    )
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "dep", "compat.dep"))
    result = plugin_registry.deploy(data, sources=[source])
    assert result["count"] == 1
    assert plugin_registry.list_plugins(data), "declared-compatible plugin was installed"


def test_deploy_refuses_an_incompatible_source(tmp_path):
    data = tmp_path / "data"
    source = package(tmp_path / "src", "compat.core", requires_core=">=99.0")
    with pytest.raises(plugin_registry.PluginError) as excinfo:
        plugin_registry.deploy(data, sources=[source])
    assert "requires core" in str(excinfo.value)
    assert plugin_registry.list_plugins(data) == []


def test_deploy_checks_zip_sources_before_installing(tmp_path):
    source = package(tmp_path / "src", "compat.zip", requires_core=">=99.0")
    archive = tmp_path / "plugin.zip"
    _zip_package(source, archive)
    with pytest.raises(plugin_registry.PluginError) as excinfo:
        plugin_registry.deploy(tmp_path / "data", sources=[archive])
    assert "requires core" in str(excinfo.value)
    assert plugin_registry.list_plugins(tmp_path / "data") == []


def test_deploy_refuses_a_plugin_that_conflicts_with_an_installed_one(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "other", "compat.other"))
    with pytest.raises(plugin_registry.PluginError) as excinfo:
        plugin_registry.deploy(data, sources=[
            package(tmp_path / "main", "compat.main", conflicts=["compat.other"])])
    assert "conflict" in str(excinfo.value)
    assert sorted(row["id"] for row in plugin_registry.list_plugins(data)) == ["compat.other"]


def test_deploy_enforces_installed_dependency_ranges(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "dep", "compat.dep", version="1.0.0"))
    with pytest.raises(plugin_registry.PluginError) as excinfo:
        plugin_registry.deploy(data, sources=[
            package(tmp_path / "main", "compat.main", deps=[{"id": "compat.dep", "version": ">=2.0"}])])
    assert "dependency compat.dep" in str(excinfo.value)


def test_deploy_index_falls_back_to_an_older_compatible_version(tmp_path):
    index_dir = tmp_path / "index"
    newest = package(tmp_path / "newest", "compat.indexed", version="2.0.0", requires_core=">=3.0")
    older = package(tmp_path / "older", "compat.indexed", version="1.0.0")
    newest_digest = _zip_package(newest, index_dir / "newest.zip")
    older_digest = _zip_package(older, index_dir / "older.zip")
    index = _write_index(index_dir, [
        {"id": "compat.indexed", "version": "2.0.0", "license": "GPL-3.0-only",
         "sha256": newest_digest, "source": {"path": "newest.zip"}},
        {"id": "compat.indexed", "version": "1.0.0", "license": "GPL-3.0-only",
         "sha256": older_digest, "source": {"path": "older.zip"}},
    ])
    result = plugin_registry.deploy(tmp_path / "data", ids=["compat.indexed"], index_path=index)
    assert result["count"] == 1
    assert plugin_registry.list_plugins(tmp_path / "data")[0]["version"] == "1.0.0"


def test_deploy_index_reports_reasons_when_no_version_is_compatible(tmp_path):
    index_dir = tmp_path / "index"
    newest = package(tmp_path / "newest", "compat.indexed", version="2.0.0", requires_core=">=3.0")
    older = package(tmp_path / "older", "compat.indexed", version="1.0.0", requires_core=">=4.0")
    index = _write_index(index_dir, [
        {"id": "compat.indexed", "version": "2.0.0", "license": "GPL-3.0-only",
         "sha256": _zip_package(newest, index_dir / "newest.zip"), "source": {"path": "newest.zip"}},
        {"id": "compat.indexed", "version": "1.0.0", "license": "GPL-3.0-only",
         "sha256": _zip_package(older, index_dir / "older.zip"), "source": {"path": "older.zip"}},
    ])
    with pytest.raises(plugin_registry.PluginError) as excinfo:
        plugin_registry.deploy(tmp_path / "data", ids=["compat.indexed"], index_path=index)
    assert "no compatible version for compat.indexed" in str(excinfo.value)
    assert "requires core" in str(excinfo.value)
    assert plugin_registry.list_plugins(tmp_path / "data") == []
