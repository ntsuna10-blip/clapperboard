"""Install transactions: per-operation staging, cross-process lock, atomic placement."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import threading
import time
import warnings
import zipfile

import pytest

from production import plugin_registry

ADAPTER = """import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": request.get("op") == "health", "status": "ready"}))
"""


def manifest(plugin_id: str, version: str = "0.1.0") -> dict:
    return {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": version, "name": plugin_id,
        "author": "local", "license": "MIT", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {"type": "object", "properties": {}}},
        "permissions": {"exec": True}, "capabilities": [], "entry": "adapter.py",
        "protocol": "stdin-json/1", "resources": {"timeout_s": 30},
        "failure_class": ["timeout"],
    }


def adapter(root: Path, plugin_id: str = "demo.adapter", *, version: str = "0.1.0") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest(plugin_id, version)), encoding="utf-8")
    (root / "adapter.py").write_text(ADAPTER, encoding="utf-8")
    return root


def versions(data: Path, plugin_id: str = "demo.adapter") -> list[str]:
    root = data / "plugins" / plugin_id / "versions"
    return sorted(path.name for path in root.iterdir()) if root.is_dir() else []


def staging_leftovers(data: Path) -> list[str]:
    root = data / "plugins"
    if not root.is_dir():
        return []
    return sorted(path.name for path in root.iterdir() if path.name.startswith(".stage"))


def assert_transaction_clean(data: Path) -> None:
    assert staging_leftovers(data) == []
    assert not (data / "plugins" / ".install.lock").exists()
    state = json.loads((data / "plugins" / "state.json").read_text(encoding="utf-8"))
    assert state["schema"] == "ls5-plugin-state/1"


def test_concurrent_install_and_deploy_never_share_staging(tmp_path, monkeypatch):
    data = tmp_path / "data"
    first = adapter(tmp_path / "first", "demo.first")
    second = adapter(tmp_path / "second", "demo.second")
    real_copytree = shutil.copytree
    staged: list[str] = []
    record = threading.Lock()

    def slow_copytree(source, destination, **kwargs):
        with record:
            staged.append(str(destination))
        time.sleep(0.1)
        return real_copytree(source, destination, **kwargs)

    monkeypatch.setattr(plugin_registry.shutil, "copytree", slow_copytree)
    errors: list[BaseException] = []

    def run(function):
        try:
            function()
        except BaseException as exc:  # the assertion below reports the concrete failure
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(lambda: plugin_registry.install(data, first),)),
        threading.Thread(target=run, args=(lambda: plugin_registry.deploy(data, sources=[second]),)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    assert sorted(row["id"] for row in plugin_registry.list_plugins(data)) == ["demo.first", "demo.second"]
    assert len(staged) == 2 and len(set(staged)) == 2
    assert all(not Path(path).exists() for path in staged)
    assert_transaction_clean(data)


def test_dead_pid_lock_is_reclaimed(tmp_path):
    data = tmp_path / "data"
    root = data / "plugins"
    root.mkdir(parents=True)
    lock = root / ".install.lock"
    lock.write_text(json.dumps({"pid": 99999999, "token": "dead",
                                "created_at": time.time()}), encoding="utf-8")
    assert plugin_registry._pid_alive(99999999) is False
    with plugin_registry._install_lock(data):
        assert lock.exists()
    assert not lock.exists()
    assert staging_leftovers(data) == []


def test_expired_lock_is_reclaimed_even_when_its_pid_lives(tmp_path):
    data = tmp_path / "data"
    root = data / "plugins"
    root.mkdir(parents=True)
    lock = root / ".install.lock"
    expired = time.time() - plugin_registry.INSTALL_LOCK_STALE_SECONDS - 5
    lock.write_text(json.dumps({"pid": os.getpid(), "token": "old",
                                "created_at": expired}), encoding="utf-8")
    with plugin_registry._install_lock(data, timeout=5.0):
        assert lock.exists()
    assert not lock.exists()


def test_live_lock_is_respected_with_a_bounded_wait(tmp_path):
    data = tmp_path / "data"
    root = data / "plugins"
    root.mkdir(parents=True)
    lock = root / ".install.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "token": "other",
                                "created_at": time.time()}), encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(plugin_registry.PluginError, match="lock is busy"):
        with plugin_registry._install_lock(data, timeout=0.3):
            pytest.fail("a live lock must not be acquired")
    assert 0.2 <= time.monotonic() - started < 5
    lock.unlink()


def test_failed_copy_keeps_the_installed_version_and_no_partial_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    source = adapter(tmp_path / "source")
    plugin_registry.install(data, source)
    before = versions(data)

    def broken_copytree(*args, **kwargs):
        raise OSError("simulated copy failure")

    monkeypatch.setattr(plugin_registry.shutil, "copytree", broken_copytree)
    with pytest.raises(OSError, match="simulated copy failure"):
        plugin_registry.install(data, source)
    assert versions(data) == before == ["0.1.0"]
    installed = data / "plugins" / "demo.adapter" / "versions" / "0.1.0"
    assert (installed / "adapter.py").is_file() and (installed / "manifest.json").is_file()
    assert plugin_registry.list_plugins(data)[0]["version"] == "0.1.0"
    assert plugin_registry.run(data, "demo.adapter", {"op": "health"})["ok"] is True
    assert_transaction_clean(data)


def test_rejected_archive_leaves_no_version_dir_or_staging(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "source"))
    before = versions(data)
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as bundle:
        bundle.writestr("../escape.txt", "x")
        bundle.writestr("manifest.json", json.dumps(manifest("demo.adapter", "0.2.0")))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, evil)
    assert versions(data) == before
    assert plugin_registry.list_plugins(data)[0]["version"] == "0.1.0"
    assert_transaction_clean(data)


def test_failure_after_extraction_keeps_previous_version_runnable(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "v1"))
    newer = adapter(tmp_path / "v2", version="0.2.0")

    def broken_registration(*args, **kwargs):
        raise plugin_registry.PluginError("simulated failure before registration")

    monkeypatch.setattr(plugin_registry, "_record_install", broken_registration)
    with pytest.raises(plugin_registry.PluginError, match="before registration"):
        plugin_registry.install(data, newer)
    assert versions(data) == ["0.1.0"]
    assert [(row["id"], row["version"]) for row in plugin_registry.list_plugins(data)] == [
        ("demo.adapter", "0.1.0")]
    assert plugin_registry.run(data, "demo.adapter", {"op": "health"})["ok"] is True
    assert_transaction_clean(data)


def test_state_save_failure_removes_the_staged_version(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "v1"))
    newer = adapter(tmp_path / "v2", version="0.2.0")

    def failing_save(*args, **kwargs):
        raise OSError("simulated state write failure")

    monkeypatch.setattr(plugin_registry, "_save_state", failing_save)
    with pytest.raises(OSError, match="state write failure"):
        plugin_registry.install(data, newer)
    monkeypatch.undo()
    assert versions(data) == ["0.1.0"]
    assert plugin_registry.list_plugins(data)[0]["version"] == "0.1.0"
    assert_transaction_clean(data)


def test_remove_is_idempotent_and_keeps_version_files(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "source"))
    first = plugin_registry.remove(data, "demo.adapter")
    assert first == {"plugin": "demo.adapter", "removed": True, "versions_kept": ["0.1.0"]}
    assert versions(data) == ["0.1.0"]
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.remove(data, "demo.adapter")
    second = plugin_registry.remove(data, "demo.adapter", missing_ok=True)
    assert second["removed"] is False and second["versions_kept"] == ["0.1.0"]
    assert plugin_registry.list_plugins(data) == []
    assert_transaction_clean(data)


# --- bounded ZIP extraction (48 MiB total, 512 KiB per file, 256 entries) ---

BASE_VERSION = "0.1.0"


def installed_for_upgrade(tmp_path: Path) -> tuple[Path, list[str]]:
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "base"))
    assert versions(data) == [BASE_VERSION]
    return data, versions(data)


def write_archive(path: Path, populate) -> Path:
    """Write a ZIP whose first member is a valid next-version manifest."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest("demo.adapter", "0.2.0")))
        populate(bundle)
    return path


def assert_rejected_archive(data: Path, before: list[str], archive: Path, match: str) -> None:
    with pytest.raises(plugin_registry.PluginError, match=match):
        plugin_registry.install(data, archive)
    assert versions(data) == before, "no version directory may appear for a rejected archive"
    assert plugin_registry.list_plugins(data)[0]["version"] == BASE_VERSION
    assert_transaction_clean(data)


def test_high_ratio_archive_is_rejected_before_writing(tmp_path):
    data, before = installed_for_upgrade(tmp_path)
    archive = write_archive(
        tmp_path / "high-ratio.zip", lambda bundle: bundle.writestr("payload.bin", b"\0" * (300 * 1024)))
    assert_rejected_archive(data, before, archive, "compression ratio")


def test_archive_with_too_many_entries_is_rejected(tmp_path):
    data, before = installed_for_upgrade(tmp_path)

    def populate(bundle):
        for index in range(plugin_registry.MAX_ARCHIVE_ENTRIES):
            bundle.writestr(f"f{index:03d}.txt", "x")

    archive = write_archive(tmp_path / "too-many.zip", populate)
    assert_rejected_archive(data, before, archive, "entries")


def test_oversized_member_is_rejected(tmp_path):
    data, before = installed_for_upgrade(tmp_path)
    payload = os.urandom(plugin_registry.MAX_ARCHIVE_FILE_BYTES + 1)
    archive = write_archive(
        tmp_path / "oversized.zip", lambda bundle: bundle.writestr("big.bin", payload))
    assert_rejected_archive(data, before, archive, "per-file limit")


def test_symlink_member_is_rejected(tmp_path):
    data, before = installed_for_upgrade(tmp_path)

    def populate(bundle):
        link = zipfile.ZipInfo("link.py")
        link.external_attr = 0o120777 << 16
        bundle.writestr(link, "adapter.py")

    archive = write_archive(tmp_path / "symlink.zip", populate)
    assert_rejected_archive(data, before, archive, "symbolic link")


def test_duplicate_member_is_rejected(tmp_path):
    data, before = installed_for_upgrade(tmp_path)

    def populate(bundle):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            bundle.writestr("dup.txt", "first")
            bundle.writestr("dup.txt", "second")

    archive = write_archive(tmp_path / "duplicate.zip", populate)
    assert_rejected_archive(data, before, archive, "duplicate path")


def test_rejected_archive_creates_no_state_or_version_on_a_fresh_data_dir(tmp_path):
    data = tmp_path / "data"
    archive = write_archive(
        tmp_path / "bomb.zip", lambda bundle: bundle.writestr("payload.bin", b"\0" * (300 * 1024)))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(data, archive)
    assert versions(data) == []
    assert plugin_registry.list_plugins(data) == []
    assert staging_leftovers(data) == []
    assert not (data / "plugins" / ".install.lock").exists()


def test_valid_small_archive_still_installs(tmp_path):
    data = tmp_path / "data"
    source = adapter(tmp_path / "source")
    archive = tmp_path / "plugin.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                bundle.write(path, path.relative_to(source).as_posix())
    plugin_registry.install(data, archive)
    assert versions(data) == [BASE_VERSION]
    assert plugin_registry.run(data, "demo.adapter", {"op": "health"})["ok"] is True
    assert_transaction_clean(data)
