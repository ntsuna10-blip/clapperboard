#!/usr/bin/env python3
"""Clapperboard portable control tool (install layout aware, standard library only).

This script ships at <install-root>/bin/clapperboard.py and is run by the bundled
CPython. It owns the per-user lifecycle that the release package promises:

  start      start the Studio backend on loopback (opens the browser by default)
  status     show product version, current build, data directory and runtime
  verify     verify the installed program files against MANIFEST.sha256
  update     install a newer package build beside the current one and switch
  rollback   switch back to the previous build (data is never touched)
  migrate    one-shot migration of an older shipped install onto this package's
             control script and journaled updater (data is never touched)
  recover    finish or restore an interrupted lifecycle transaction
  uninstall  remove program files; data is kept unless --purge is given

The install layout is::

    <root>/install.json
    <root>/version.json              (build metadata of the current build)
    <root>/MANIFEST.sha256           (sha256 of every installed program file)
    <root>/versions/<build-id>/app/...
    <root>/receipts/manifests/       (per-build version.json + MANIFEST snapshots)
    <root>/runtime/python/python.exe
    <root>/runtime/ffmpeg/bin/ffmpeg.exe
    <root>/data/                     (created on demand; never removed by default)

update keeps the installed program tree covered by one MANIFEST.sha256: it adds
the incoming build payload and refreshes version.json/install.json, so status,
about and verify agree on the current build. rollback restores the previous
build's version.json and MANIFEST.sha256 from the per-build snapshots written by
update, and records a receipt under receipts/.

Nothing here writes outside <root> and the standard temporary directory, and
nothing needs administrator rights.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "clapperboard-install/1"
PROGRAM_DIRS = ("versions", "runtime", "bin", "install", "docs", "LICENSES")
STATE_DIRS = ("logs", "receipts", "staging")
DEFAULT_PORT = 18656
MANIFEST_NAME = "MANIFEST.sha256"
VERSION_NAME = "version.json"
SNAPSHOT_DIR = "manifests"
PENDING_TRANSACTION = "lifecycle-pending.json"
JOURNAL = "lifecycle-journal.json"
MIGRATION_SCHEMA = "clapperboard-migration/1"
MIGRATION_BACKUP_SCHEMA = "clapperboard-migration-backup/1"
MIGRATION_BACKUP = "migration-backup"
MIGRATION_CONTROL = ("bin/clapperboard.py", "install/Install.ps1", "install/Uninstall.ps1",
                     "Install.cmd", "Start.cmd", "Uninstall.cmd", "update.cmd")
MIGRATION_OPTIONAL = ("Migrate.cmd",)


def require_no_pending(root: Path) -> None:
    marker = root / "staging" / PENDING_TRANSACTION
    if marker.exists():
        raise SystemExit("interrupted update or rollback: " + str(marker) +
                         "; preserve the installation and inspect it before recovery")
    if (root / "staging" / JOURNAL).exists():
        raise SystemExit("interrupted update or rollback; run clapperboard.py recover")


@contextmanager
def lifecycle_lock(root: Path):
    """An OS-held lock: the PID is diagnostic; process exit releases the lock."""
    path = root / "staging" / "lifecycle.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("another lifecycle operation or Studio start is active: " + str(path))
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"pid": os.getpid(), "at": utc_now()}).encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())
        yield
    finally:
        handle.close()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, payload) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    write_bytes_atomic(path, text.encode("utf-8"))


def write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    flush_directory(path.parent)


def flush_directory(path: Path) -> None:
    # Directory fsync is available on POSIX; opening directories with os.open is
    # not generally supported on Windows. Do not imply a Windows power-loss
    # guarantee merely because the temporary file itself was flushed.
    if os.name != "nt":
        directory = os.open(path, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    else:
        # Windows filesystems may reject directory flushes. This is best effort,
        # not a guarantee about drive caches or rename ordering after power loss.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                       wintypes.HANDLE]
        kernel.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x02000000, None)
        if handle != ctypes.c_void_p(-1).value:
            try:
                kernel.FlushFileBuffers(handle)
            finally:
                kernel.CloseHandle(handle)


def find_root() -> Path:
    value = os.environ.get("LS5_ROOT")
    if value:
        return Path(value).resolve()
    return Path(__file__).resolve().parent.parent


def load_install(root: Path) -> dict:
    require_no_pending(root)
    path = root / "install.json"
    if not path.is_file():
        raise SystemExit("not installed: install.json is missing in " + str(root) +
                         " (run Install.cmd first)")
    state = read_json(path)
    if state.get("schema") != SCHEMA:
        raise SystemExit("unsupported install.json schema: " + repr(state.get("schema")))
    return state


def app_dir(root: Path, build_id: str) -> Path:
    return root / "versions" / build_id / "app"


def python_exe(root: Path) -> Path:
    return root / "runtime" / "python" / "python.exe"


def parse_manifest_text(text: str) -> dict:
    entries = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        digest, _, relative = line.partition("  ")
        relative = relative.strip()
        if not relative:
            continue
        entries[relative] = digest.strip()
    return entries


def read_manifest_file(path: Path) -> dict:
    return parse_manifest_text(path.read_text(encoding="utf-8"))


def read_manifest(root: Path) -> dict:
    path = root / MANIFEST_NAME
    if not path.is_file():
        raise SystemExit("MANIFEST.sha256 is missing in " + str(root))
    return read_manifest_file(path)


def format_manifest(entries: dict) -> str:
    return "".join(entries[relative] + "  " + relative + "\n" for relative in sorted(entries))


def write_manifest(path: Path, entries: dict) -> bytes:
    payload = format_manifest(entries).encode("utf-8")
    write_bytes_atomic(path, payload)
    return payload


def snapshot_paths(root: Path, build_id: str) -> tuple:
    base = root / "receipts" / SNAPSHOT_DIR
    return base / (build_id + "." + MANIFEST_NAME), base / (build_id + "." + VERSION_NAME)


def save_snapshot(root: Path, build_id: str, manifest_bytes: bytes, version_bytes: bytes) -> None:
    manifest_path, version_path = snapshot_paths(root, build_id)
    write_bytes_atomic(manifest_path, manifest_bytes)
    write_bytes_atomic(version_path, version_bytes)


def load_snapshot(root: Path, build_id: str) -> tuple:
    manifest_path, version_path = snapshot_paths(root, build_id)
    if not manifest_path.is_file() or not version_path.is_file():
        return None, None
    return manifest_path.read_bytes(), version_path.read_bytes()


def migration_receipt_relative(action: str, build_id: str) -> str:
    prefix = "rollback-migration-" if action == "migrate-rollback" else "migration-"
    return "receipts/" + prefix + build_id + ".json"


def tree_hashes(path: Path, *, plugin: bool = False) -> dict:
    result = {}
    if not path.exists():
        return result
    for item in sorted(path.rglob("*")):
        if item.is_symlink():
            raise SystemExit("cannot journal symlink: " + str(item))
        if item.is_file():
            relative = item.relative_to(path).as_posix()
            if plugin and relative == ".install.lock":
                continue
            result[relative] = sha256_file(item)
    return result


def safe_build(value: str) -> str:
    if not value or value in (".", "..") or any(c in value for c in "/\\:"):
        raise SystemExit("invalid build id: " + repr(value))
    return value


@contextmanager
def plugin_lock(app: Path, data: Path, *, required: bool = False):
    if not bundled_plugin_sources(app) and not required:
        yield
        return
    sys.path.insert(0, str(app))
    try:
        from production import plugin_registry
        lock = getattr(plugin_registry, "_install_lock", None)
        if lock is None:
            raise SystemExit("plugin manager has no compatible transaction lock")
        with lock(data):
            yield
    finally:
        sys.path.remove(str(app))


def journal_write(root: Path, journal: dict, phase: str) -> None:
    journal["phase"] = phase
    write_json(root / "staging" / JOURNAL, journal)


def journal_begin(root: Path, action: str, current: str, target: str,
                  staging: Path, metadata: list, target_app: Path | None,
                  new_hashes: dict, plugins: bool) -> dict:
    require_no_pending(root)
    current, target = safe_build(current), safe_build(target)
    staging.mkdir(parents=True, exist_ok=True)
    saved = {}
    for path in metadata:
        name = path.relative_to(root).as_posix()
        value = path.read_bytes() if path.is_file() else None
        saved[name] = None if value is None else {
            "bytes": base64.b64encode(value).decode("ascii"), "sha256": sha256_bytes(value)}
    data = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
    plugin_root = data / "plugins"
    if plugins:
        volume_probe = plugin_root
        while not volume_probe.exists() and volume_probe != volume_probe.parent:
            volume_probe = volume_probe.parent
        if os.stat(staging).st_dev != os.stat(volume_probe).st_dev:
            raise SystemExit("plugin transaction staging and data must be on the same volume")
    before = tree_hashes(plugin_root, plugin=True) if plugins else {}
    backup = staging / "plugin-before"
    if plugins:
        backup.mkdir(parents=True, exist_ok=True)
        for name in before:
            destination = backup / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(plugin_root / name, destination)
            with destination.open("r+b") as handle:
                os.fsync(handle.fileno())
        if tree_hashes(backup) != before or tree_hashes(plugin_root, plugin=True) != before:
            raise SystemExit("plugin snapshot changed while being copied")
    journal = {"schema": "clapperboard-lifecycle/1", "action": action,
               "current": current, "target": target,
               "staging": staging.relative_to(root).as_posix(),
               "metadata": saved, "target_existed": bool(target_app and target_app.exists()),
               "target_before": tree_hashes(target_app) if target_app else {},
               "target_after": new_hashes, "plugins": plugins, "data": str(data),
               "plugin_before": before, "plugin_after": None, "plugin_ops": []}
    journal_write(root, journal, "prepared")
    return journal


def validate_journal(root: Path, journal: dict) -> tuple:
    if not isinstance(journal, dict) or journal.get("schema") != "clapperboard-lifecycle/1":
        raise ValueError("unsupported journal schema")
    current = safe_build(journal["current"])
    target = safe_build(journal["target"])
    if journal.get("action") not in ("update", "rollback", "migrate", "migrate-rollback"):
        raise ValueError("invalid action")
    if journal.get("phase") not in {"prepared", "control-backed-up", "previous-app-moved",
                                    "payload-installed", "plugins-planned", "plugins-installed",
                                    "control-written", "snapshots-written", "version-written",
                                    "manifest-written", "receipt-written", "incoming-snapshot-written",
                                    "install-written", "committed", "cleanup"}:
        raise ValueError("invalid phase")
    if not isinstance(journal.get("plugins"), bool) or not isinstance(journal.get("target_existed"), bool):
        raise ValueError("invalid journal flags")
    if "recovered_old" in journal and not isinstance(journal["recovered_old"], bool):
        raise ValueError("invalid recovery marker")
    relative = Path(journal["staging"])
    if (len(relative.parts) != 2 or relative.parts[0] != "staging"
            or len(relative.parts[1]) != 36 or not relative.parts[1].startswith("txn-")
            or any(c not in "0123456789abcdef" for c in relative.parts[1][4:])):
        raise ValueError("invalid staging path")
    staging = root / relative
    allowed = {VERSION_NAME, MANIFEST_NAME, "install.json"}
    if journal["action"] in ("migrate", "migrate-rollback"):
        allowed.add(migration_receipt_relative(journal["action"], target))
        allowed.update(MIGRATION_CONTROL)
        allowed.update(MIGRATION_OPTIONAL)
    else:
        allowed.add("receipts/" + journal["action"] + "-" + target + ".json")
    if journal["action"] in ("update", "migrate"):
        for build in (current, target):
            allowed.update(p.relative_to(root).as_posix() for p in snapshot_paths(root, build))
    saved = journal["metadata"]
    if not isinstance(saved, dict):
        raise ValueError("invalid metadata paths")
    if journal["action"] in ("migrate", "migrate-rollback"):
        # Migrate.cmd is optional in packages built before this entry point existed.
        required = {VERSION_NAME, MANIFEST_NAME, "install.json",
                    migration_receipt_relative(journal["action"], target)}
        if not required <= set(saved) or not set(saved) <= allowed:
            raise ValueError("invalid metadata paths")
    elif set(saved) != allowed:
        raise ValueError("invalid metadata paths")
    for record in saved.values():
        if record is not None:
            value = base64.b64decode(record["bytes"], validate=True)
            if sha256_bytes(value) != record["sha256"]:
                raise ValueError("metadata snapshot checksum mismatch")
    for field in ("target_before", "target_after", "plugin_before", "plugin_after"):
        snapshot = journal.get(field)
        if field == "plugin_after" and snapshot is None:
            continue
        if not isinstance(snapshot, dict):
            raise ValueError("invalid snapshot")
        for name, digest in snapshot.items():
            parts = name.split("/") if isinstance(name, str) else []
            if (not parts or any(part in ("", ".", "..") or "\\" in part or ":" in part for part in parts)
                    or not isinstance(digest, str) or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                raise ValueError("invalid snapshot entry")
    data = Path(journal["data"]).resolve()
    configured = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
    if data != configured:
        raise ValueError("data directory differs from journal")
    if "plugin_ops" in journal:
        expected = plugin_operations(journal["plugin_before"], journal["plugin_after"])
        if journal["plugin_ops"] != expected:
            raise ValueError("invalid plugin operation journal")
    if journal["plugins"] and journal.get("phase") not in ("committed", "cleanup") and tree_hashes(staging / "plugin-before") != journal["plugin_before"]:
        raise ValueError("plugin snapshot checksum mismatch")
    return staging, data


def check_plugin_recovery(root: Path, staging: Path, data: Path, journal: dict) -> None:
    before = journal["plugin_before"]
    after = journal["plugin_after"]
    actual = tree_hashes(data / "plugins", plugin=True)
    if after is None:
        if actual != before:
            raise SystemExit("plugin recovery conflict: bootstrap was interrupted or data changed; preserve " + str(staging))
        return
    if not isinstance(after, dict):
        raise ValueError("invalid plugin-after snapshot")
    for name in set(actual) | set(before) | set(after):
        missing_planned_target = name not in actual and before.get(name) != after.get(name)
        if not missing_planned_target and actual.get(name) not in (before.get(name), after.get(name)):
            raise SystemExit("plugin recovery conflict at " + name + "; preserve " + str(staging))


def plugin_operations(before: dict, after: dict | None) -> list:
    if after is None:
        return []
    names = [name for name in sorted(set(before) | set(after))
             if before.get(name) != after.get(name)]
    return [{"target": name, "temp": "plugin-temps/" + str(index) + ".tmp",
             "before": before.get(name), "after": after.get(name)}
            for index, name in enumerate(names)]


def replace_plugin_file(staging: Path, data: Path, operation: dict, source: Path, digest: str) -> None:
    temporary = staging / operation["temp"]
    destination = data / "plugins" / operation["target"]
    temporary.parent.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = source.read_bytes()
    if sha256_bytes(payload) != digest:
        raise ValueError("plugin source checksum mismatch")
    with temporary.open("wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    flush_directory(temporary.parent)
    os.replace(temporary, destination)
    flush_directory(destination.parent)


def restore_plugins(staging: Path, data: Path, journal: dict) -> None:
    before = journal["plugin_before"]
    after = journal["plugin_after"] or before
    plugin_root = data / "plugins"
    for operation in journal.get("plugin_ops", plugin_operations(before, after)):
        name = operation["target"]
        path = plugin_root / name
        if name not in before:
            if path.is_file():
                path.unlink()
        elif not path.is_file() or sha256_file(path) != before[name]:
            replace_plugin_file(staging, data, operation, staging / "plugin-before" / name, before[name])
    if tree_hashes(plugin_root, plugin=True) != before:
        raise SystemExit("plugin restore verification failed; preserve " + str(staging))


def installed_consistent(root: Path) -> bool:
    state = read_json(root / "install.json")
    version = read_json(root / VERSION_NAME)
    entries = read_manifest(root)
    active = "versions/" + str(state.get("current")) + "/app/studio.py"
    return (verify_tree(root)["ok"] and bool(entries) and
            state.get("current") == state.get("build_id") == version.get("build_id") and
            state.get("product_version") == version.get("product_version") and
            (state.get("manifest") or {}).get("sha256") == sha256_file(root / MANIFEST_NAME) and
            entries.get(VERSION_NAME) == sha256_file(root / VERSION_NAME) and active in entries)


def normalize_legacy(root: Path) -> None:
    """Fill absent identity fields only after verifying the old installed tree."""
    path = root / "install.json"
    if not path.is_file():
        return
    state = read_json(path)
    if state.get("schema") != SCHEMA:
        return
    if all(key in state for key in ("build_id", "product_version", "bundled_plugins", "manifest")):
        return
    version = read_json(root / VERSION_NAME)
    current = safe_build(str(state.get("current") or ""))
    product = version.get("product_version")
    if (version.get("build_id") != current or not product or
            state.get("build_id", current) != current or
            state.get("product_version", product) != product):
        raise SystemExit("legacy installation identity is inconsistent; preserve evidence")
    entries = read_manifest(root)
    if (not verify_tree(root)["ok"] or entries.get(VERSION_NAME) != sha256_file(root / VERSION_NAME)
            or "versions/" + current + "/app/studio.py" not in entries):
        raise SystemExit("legacy installation failed verification; preserve evidence")
    manifest_info = {"path": MANIFEST_NAME, "sha256": sha256_file(root / MANIFEST_NAME),
                     "entries": len(entries)}
    if state.get("manifest") and state["manifest"].get("sha256") != manifest_info["sha256"]:
        raise SystemExit("installation manifest metadata is inconsistent; preserve evidence")
    changed = False
    for key, value in (("build_id", current), ("product_version", product),
                       ("bundled_plugins", []), ("manifest", manifest_info)):
        if key not in state:
            state[key] = value
            changed = True
    manifest_snapshot, version_snapshot = snapshot_paths(root, current)
    if not manifest_snapshot.exists():
        write_bytes_atomic(manifest_snapshot, (root / MANIFEST_NAME).read_bytes())
    if not version_snapshot.exists():
        write_bytes_atomic(version_snapshot, (root / VERSION_NAME).read_bytes())
    if changed:
        write_json(path, state)


def clean_orphan_staging(root: Path) -> None:
    """Remove only old, unreferenced transaction directories while holding the lock."""
    base = root / "staging"
    if not base.is_dir() or (base / JOURNAL).exists():
        return
    candidates = [p for p in base.glob("txn-*") if p.is_dir() and not p.is_symlink()
                  and len(p.name) == 36 and all(c in "0123456789abcdef" for c in p.name[4:])
                  and time.time() - p.stat().st_mtime >= 3600]
    if not candidates:
        return
    try:
        state_text = (root / "install.json").read_text(encoding="utf-8-sig")
        json.loads(state_text)
        manifest_text = (root / MANIFEST_NAME).read_text(encoding="utf-8")
        parse_manifest_text(manifest_text)
    except (OSError, ValueError) as error:
        raise SystemExit("cannot inspect orphan staging references; preserve evidence: " + str(error))
    references = (state_text + "\n" + manifest_text).replace("\\\\", "/").replace("\\", "/").lower()
    for candidate in candidates:
        if ("staging/" + candidate.name.lower()) in references or candidate.name.lower() in references:
            raise SystemExit("referenced orphan staging preserved: " + str(candidate))
        shutil.rmtree(candidate)


def recover(root: Path) -> bool:
    path = root / "staging" / JOURNAL
    if not path.exists():
        require_no_pending(root)
        return False
    try:
        journal = read_json(path)
        staging, data = validate_journal(root, journal)
        target = app_dir(root, journal["target"])
        backup = staging / "previous-app"
        registry_app = app_dir(root, journal["current"])
        if not registry_app.is_dir() and journal["current"] == journal["target"]:
            registry_app = backup
        with plugin_lock(registry_app, data, required=True) if journal["plugins"] else nullcontext():
            if journal["phase"] in ("committed", "cleanup") and journal["plugins"]:
                actual_plugins = tree_hashes(data / "plugins", plugin=True)
                expected_plugins = (journal["plugin_before"] if journal.get("recovered_old")
                                    else journal["plugin_after"])
                # Older cleanup journals did not say which state was restored.
                legacy_cleanup = (journal["phase"] == "cleanup" and "recovered_old" not in journal
                                  and actual_plugins == journal["plugin_before"])
                if actual_plugins != expected_plugins and not legacy_cleanup:
                    raise ValueError("committed plugin state differs from journal; preserve evidence")
            if journal["phase"] not in ("committed", "cleanup"):
                if journal["plugins"]:
                    check_plugin_recovery(root, staging, data, journal)
                    # Upgrade a pending journal from the previous candidate before
                    # any restoration write, keeping recovery restartable.
                    if "plugin_ops" not in journal:
                        journal["plugin_ops"] = plugin_operations(journal["plugin_before"], journal["plugin_after"])
                        journal_write(root, journal, journal["phase"])
                if journal["action"] in ("update", "migrate"):
                    current_hashes = tree_hashes(target) if target.exists() else None
                    backup_hashes = tree_hashes(backup) if backup.exists() else None
                    old = journal["target_before"] if journal["target_existed"] else None
                    new = journal["target_after"]
                    if backup_hashes is not None and backup_hashes != old:
                        raise ValueError("previous app snapshot mismatch")
                    if current_hashes is not None and current_hashes not in (old, new):
                        raise ValueError("target app changed outside transaction")
                    if old is not None and current_hashes != old and backup_hashes != old:
                        raise ValueError("previous app snapshot missing")
                    if current_hashes is not None and current_hashes != old:
                        trash = staging / "discard-app"
                        if trash.exists():
                            raise ValueError("discard target already exists")
                        target.rename(trash)
                    if old is not None and not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        backup.rename(target)
                    if (journal["action"] == "migrate" and not journal["target_existed"]
                            and not target.exists() and target.parent.is_dir()
                            and not any(target.parent.iterdir())):
                        target.parent.rmdir()
                if journal["plugins"]:
                    restore_plugins(staging, data, journal)
                for name, record in journal["metadata"].items():
                    destination = root / name
                    if record is None:
                        destination.unlink(missing_ok=True)
                    else:
                        write_bytes_atomic(destination, base64.b64decode(record["bytes"], validate=True))
            if not installed_consistent(root):
                raise ValueError("installed state failed verification")
            if journal["phase"] not in ("committed", "cleanup"):
                journal["recovered_old"] = True
            journal_write(root, journal, "cleanup")
            if staging.exists():
                shutil.rmtree(staging)
            path.unlink()
        return True
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit("cannot recover lifecycle journal; preserve evidence: " + str(error))


def command_recover(args) -> int:
    root = find_root()
    changed = recover(root)
    if not installed_consistent(root):
        raise SystemExit("installed state failed verification")
    print("recovered and verified" if changed else "no recovery needed; verified")
    return 0


def verify_tree(root: Path) -> dict:
    entries = read_manifest(root)
    missing, changed = [], []
    for relative, digest in entries.items():
        path = root / relative
        if not path.is_file():
            missing.append(relative)
            continue
        if sha256_file(path) != digest:
            changed.append(relative)
    return {"checked": len(entries), "missing": missing, "changed": changed,
            "ok": not missing and not changed}


def free_port(preferred: int = DEFAULT_PORT) -> int:
    for candidate in list(range(preferred, preferred + 40)) + [0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
            except OSError:
                continue
            return probe.getsockname()[1]
    return 0


def child_environment(root: Path) -> dict:
    env = dict(os.environ)
    env["LS5_ROOT"] = str(root)
    env["LS5_RUNTIME_DIR"] = str(root / "runtime")
    env["LS5_DATA_DIR"] = env.get("LS5_DATA_DIR") or str(root / "data")
    env.setdefault("LS5_MODEL_DIR", str(root / "models"))
    env["PYTHONUTF8"] = "1"
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(name, None)
    ffmpeg = str(root / "runtime" / "ffmpeg" / "bin")
    env["PATH"] = ffmpeg + os.pathsep + env.get("PATH", "")
    return env


def command_start(args) -> int:
    root = find_root()
    state = load_install(root)
    build = state["current"]
    app = app_dir(root, build)
    if not (app / "studio.py").is_file():
        raise SystemExit("current build payload is missing: " + str(app))
    interpreter = python_exe(root)
    if not interpreter.is_file():
        raise SystemExit("bundled interpreter is missing: " + str(interpreter))
    data = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
    data.mkdir(parents=True, exist_ok=True)
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    port = args.port
    if port is None:
        raw = os.environ.get("LS5_STUDIO_PORT")
        port = int(raw) if raw else free_port()
    command = [str(interpreter), "-Es", "-X", "utf8", "-B", "studio.py",
               "--data-dir", str(data), "--port", str(port)]
    log_path = logs / "studio.log"
    origin = ""
    with log_path.open("ab") as log:
        process = subprocess.Popen(command, cwd=str(app), env=child_environment(root),
                                   stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if log_path.is_file():
                text = log_path.read_text(encoding="utf-8", errors="replace")
                for line in text.splitlines():
                    if "http://127.0.0.1:" in line:
                        origin = line.strip().split()[-1]
                        break
            if origin or process.poll() is not None:
                break
            time.sleep(0.2)
    if not origin:
        process.kill()
        raise SystemExit("the Studio backend did not report its origin; see " + str(log_path))
    write_json(root / "logs" / "studio.json", {"pid": process.pid, "origin": origin,
                                               "build_id": build, "data_dir": str(data),
                                               "started_at": utc_now()})
    print("Clapperboard " + str(state.get("product_version", "")) + " build " + build)
    print("origin: " + origin)
    print("data:   " + str(data))
    if not args.no_browser and os.environ.get("LS5_NO_BROWSER") != "1":
        try:
            webbrowser.open(origin)
        except Exception:
            pass
    try:
        return process.wait()
    except KeyboardInterrupt:
        process.terminate()
        try:
            return process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            return 0
    finally:
        log.close()


def command_status(args) -> int:
    root = find_root()
    state = load_install(root)
    versions = sorted(p.name for p in (root / "versions").glob("*") if p.is_dir())
    payload = {
        "product": state.get("product"),
        "product_version": state.get("product_version"),
        "build_id": state.get("build_id"),
        "current": state.get("current"),
        "previous": state.get("previous"),
        "versions": versions,
        "bundled_plugins": state.get("bundled_plugins") or [],
        "manifest": state.get("manifest"),
        "root": str(root),
        "data_dir": state.get("data_dir"),
        "runtime": state.get("runtime"),
        "installed_at": state.get("installed_at"),
        "requires_admin": state.get("requires_admin"),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    print("Clapperboard " + str(payload["product_version"]) + " (build " + str(payload["current"]) + ")")
    print("root:    " + payload["root"])
    print("data:    " + str(payload["data_dir"]))
    print("versions: " + ", ".join(versions))
    return 0


def command_verify(args) -> int:
    root = find_root()
    require_no_pending(root)
    state = load_install(root)
    report = verify_tree(root)
    version = read_json(root / VERSION_NAME)
    entries = read_manifest(root)
    active_entry = "versions/" + str(state.get("current")) + "/app/studio.py"
    report["metadata_consistent"] = (
        state.get("current") == state.get("build_id") == version.get("build_id")
        and state.get("product_version") == version.get("product_version")
        and (state.get("manifest") or {}).get("sha256") == sha256_file(root / MANIFEST_NAME)
        and entries.get(VERSION_NAME) == sha256_file(root / VERSION_NAME)
        and active_entry in entries
        and report["checked"] > 0)
    report["ok"] = report["ok"] and report["metadata_consistent"]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def program_files(root: Path) -> list:
    files = []
    for relative in read_manifest(root):
        files.append(root / relative)
    return files


def remove_path(path: Path) -> list:
    problems = []
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        problems.append(str(path) + ": " + str(error))
    return problems


def command_uninstall(args) -> int:
    root = find_root()
    load_install(root)
    if args.purge and not args.yes:
        raise SystemExit("--purge removes the data directory too; re-run with --yes to confirm")
    data = (root / "data").resolve()
    removable = [path for path in program_files(root)
                 if data not in path.resolve().parents and path.resolve() != data]
    problems = []
    removed = 0
    for path in removable:
        if path.is_file():
            problems += remove_path(path)
            removed += 1
    for name in ("install.json",):
        problems += remove_path(root / name)
    for name in STATE_DIRS:
        target = root / name
        if target.is_dir():
            try:
                shutil.rmtree(target)
            except OSError as error:
                problems.append(str(target) + ": " + str(error))
    if args.purge:
        target = root / "data"
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    # remove now-empty directories, deepest first, but never the install root itself
    for directory in sorted((p for p in root.rglob("*") if p.is_dir()),
                            key=lambda p: len(p.parts), reverse=True):
        if directory.resolve() == data:
            continue
        try:
            if not any(directory.iterdir()):
                directory.rmdir()
        except OSError:
            pass
    receipt = {"schema": "clapperboard-uninstall/1", "action": "uninstall",
               "root": str(root), "removed_files": removed,
               "data_kept": not args.purge, "problems": problems, "at": utc_now()}
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0 if not problems else 1


def bundled_plugin_sources(app: Path) -> list:
    root = app / "plugins"
    if not root.is_dir():
        return []
    return sorted(path for path in root.glob("*/*") if (path / "manifest.json").is_file())


def _version_key(value: str) -> tuple:
    parts = []
    for piece in str(value).split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def bootstrap_plugins(root: Path, build_id: str, data_override: Path | None = None) -> dict:
    """Install the payload bundled optional plugins into <root>/data/plugins."""
    app = app_dir(root, build_id)
    data = (data_override or Path(os.environ.get("LS5_DATA_DIR") or (root / "data"))).resolve()
    sources = bundled_plugin_sources(app)
    report = []
    if sources:
        data.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(app))
        try:
            from production import plugin_registry  # noqa: PLC0415
        except Exception as error:  # noqa: BLE001 - report a clear installer error
            raise SystemExit("the bundled plugin manager is missing from build " + build_id +
                             ": " + repr(error))
        installed = dict(plugin_registry.installed_versions(data))
        for source in sources:
            try:
                manifest = read_json(source / "manifest.json")
            except (OSError, ValueError):
                raise SystemExit("bundled plugin manifest unreadable: " + str(source / "manifest.json"))
            plugin_id = str(manifest.get("id") or source.parent.name)
            version = str(manifest.get("version") or source.name)
            current = installed.get(plugin_id)
            if current and _version_key(current) >= _version_key(version):
                report.append({"id": plugin_id, "version": current, "bundled": version,
                               "action": "kept-installed"})
                continue
            try:
                result = plugin_registry.install(data, source)
            except Exception as error:  # noqa: BLE001 - fail the update instead of half-installing
                raise SystemExit("bundled plugin " + plugin_id + " " + version +
                                 " failed to install: " + repr(error))
            installed[plugin_id] = version
            digest = result.get("sha256") if isinstance(result, dict) else None
            report.append({"id": plugin_id, "version": version, "action": "installed",
                           "sha256": digest})
    return {"action": "bootstrap-plugins", "build_id": build_id,
            "data_dir": str(data), "plugins": report}


def transactional_bootstrap(root: Path, build_id: str, data: Path, staging: Path,
                            journal: dict) -> dict:
    """Plan registry mutations in a private copy before touching the real tree."""
    if not journal["plugins"]:
        return bootstrap_plugins(root, build_id)
    shadow = staging / "plugin-work"
    shadow_plugins = shadow / "plugins"
    shutil.copytree(staging / "plugin-before", shadow_plugins, dirs_exist_ok=True)
    report = bootstrap_plugins(root, build_id, shadow)
    # The production registry stores no data-root paths, but compatible registries
    # may store absolute paths in state.json. Translate only that JSON document.
    state_path = shadow_plugins / "state.json"
    if state_path.is_file():
        def relocate(value):
            if isinstance(value, str):
                return value.replace(str(shadow.resolve()), str(data))
            if isinstance(value, list):
                return [relocate(item) for item in value]
            if isinstance(value, dict):
                return {key: relocate(item) for key, item in value.items()}
            return value
        state = read_json(state_path)
        relocated = relocate(state)
        if relocated != state:
            write_json(state_path, relocated)
    after = tree_hashes(shadow_plugins, plugin=True)
    journal["plugin_after"] = after
    journal["plugin_ops"] = plugin_operations(journal["plugin_before"], after)
    journal_write(root, journal, "plugins-planned")
    before = journal["plugin_before"]
    actual = tree_hashes(data / "plugins", plugin=True)
    if actual != before:
        raise SystemExit("plugin recovery conflict: registry changed while planning")
    # Every file's pre/post checksum is persisted before the first real mutation.
    for operation in journal["plugin_ops"]:
        name = operation["target"]
        destination = data / "plugins" / name
        if name in after:
            replace_plugin_file(staging, data, operation, shadow_plugins / name, after[name])
        else:
            destination.unlink(missing_ok=True)
    if tree_hashes(data / "plugins", plugin=True) != after:
        raise SystemExit("plugin recovery conflict: registry changed while applying plan")
    report["data_dir"] = str(data)
    return report


def print_bootstrap_report(report: dict) -> None:
    print(json.dumps(report, ensure_ascii=False, indent=2))


def command_bootstrap_plugins(args) -> int:
    root = find_root()
    state = load_install(root)
    print_bootstrap_report(bootstrap_plugins(root, str(state.get("current"))))
    return 0


def parse_bundled_plugin(spec) -> tuple:
    if isinstance(spec, dict):
        return str(spec.get("id") or ""), str(spec.get("version") or "")
    text = str(spec or "")
    plugin_id, separator, version = text.rpartition("@")
    if not separator or not plugin_id or not version:
        return "", ""
    return plugin_id, version


def merge_bundled_plugins(state: dict, report: dict) -> list:
    """Union the recorded bundled plugins with the ones the bootstrap just confirmed."""
    merged = {}
    for spec in state.get("bundled_plugins") or []:
        plugin_id, version = parse_bundled_plugin(spec)
        if plugin_id and version:
            merged[plugin_id] = version
    for entry in report.get("plugins") or []:
        plugin_id = str(entry.get("id") or "")
        version = str(entry.get("version") or "")
        if plugin_id and version:
            merged[plugin_id] = version
    return [plugin_id + "@" + merged[plugin_id] for plugin_id in sorted(merged)]


def copy_payload_entries(source_app: Path, target_app: Path, expected: dict,
                         prefix: str) -> tuple:
    """Copy one build payload and hash it; return (count, entries, mismatch paths)."""
    copied = 0
    entries = {}
    problems = []
    for path in sorted(source_app.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source_app)
        target = target_app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        with target.open("r+b") as copied_file:
            os.fsync(copied_file.fileno())
        copied += 1
        key = prefix + relative.as_posix()
        digest = sha256_file(target)
        entries[key] = digest
        if key not in expected or expected[key] != digest:
            problems.append(key)
    if expected:
        for key in expected:
            if key.startswith(prefix) and key not in entries:
                problems.append(key + " (missing)")
    return copied, entries, problems


def merged_manifest(old_entries: dict, prefix: str, payload_entries: dict,
                    version_bytes: bytes) -> dict:
    """The installed-tree manifest: keep every retained file, replace the incoming build."""
    merged = {relative: digest for relative, digest in old_entries.items()
              if not relative.startswith(prefix)}
    merged.update(payload_entries)
    merged[VERSION_NAME] = sha256_bytes(version_bytes)
    return merged


def command_update(args) -> int:
    root = find_root()
    state = load_install(root)
    if args.rollback:
        return rollback_install(root, state)
    if not args.package:
        raise SystemExit("update needs a package directory: update.cmd <package-dir> or --rollback")
    package = Path(args.package).resolve()
    if (package / "versions").is_dir():
        pass
    elif (package / "app" / "studio.py").is_file():
        package = package.parent
    version_path = package / VERSION_NAME
    if not version_path.is_file():
        raise SystemExit("not a Clapperboard package: " + str(package))
    version_bytes = version_path.read_bytes()
    incoming = json.loads(version_bytes.decode("utf-8-sig"))
    incoming_build = safe_build(str(incoming.get("build_id") or ""))
    if not incoming_build:
        raise SystemExit("the incoming package has no build_id")
    product_version = str(incoming.get("product_version") or "").strip()
    if not product_version:
        raise SystemExit("the incoming package version.json has no product_version")
    incoming_app = package / "versions" / incoming_build / "app"
    if not (incoming_app / "studio.py").is_file():
        raise SystemExit("the incoming package payload is missing: " + str(incoming_app))
    installed_runtime = (state.get("runtime") or {}).get("manifest_sha256")
    incoming_runtime = package / "runtime" / "manifest.json"
    if incoming_runtime.is_file() and installed_runtime:
        if sha256_file(incoming_runtime) != installed_runtime:
            raise SystemExit("this update changes the bundled runtime; run the new package's "
                             "Install.cmd into a separate root or reinstall")
    root_manifest_path = root / MANIFEST_NAME
    if not root_manifest_path.is_file():
        raise SystemExit("MANIFEST.sha256 is missing in " + str(root))
    root_version_path = root / VERSION_NAME
    if not root_version_path.is_file():
        raise SystemExit(VERSION_NAME + " is missing in " + str(root) +
                         "; run Install.cmd again from the package")
    old_manifest_bytes = root_manifest_path.read_bytes()
    old_manifest = parse_manifest_text(old_manifest_bytes.decode("utf-8"))
    old_version_bytes = root_version_path.read_bytes()
    current_build = str(state["current"])
    expected = {}
    package_manifest_path = package / MANIFEST_NAME
    if not package_manifest_path.is_file():
        raise SystemExit("the incoming package MANIFEST.sha256 is missing")
    expected = read_manifest_file(package_manifest_path)
    if expected.get(VERSION_NAME) != sha256_bytes(version_bytes):
        raise SystemExit("the incoming package version.json does not match MANIFEST.sha256")
    prefix = "versions/" + incoming_build + "/app/"
    staging = root / "staging" / ("txn-" + uuid.uuid4().hex)
    target = app_dir(root, incoming_build)
    backup_target = staging / "previous-app"
    lock_context = None
    try:
        staging.mkdir(parents=True)
        staged_app = staging / "app"
        copied, payload_entries, problems = copy_payload_entries(incoming_app, staged_app,
                                                                 expected, prefix)
        if problems:
            raise SystemExit("the incoming package payload does not match "
                             "MANIFEST.sha256: " + ", ".join(problems[:5]))
        for key, digest in payload_entries.items():
            staged_file = staged_app / key[len(prefix):]
            if not staged_file.is_file() or sha256_file(staged_file) != digest:
                raise SystemExit("the staged package payload is corrupt: " + key)
        staged_keys = {prefix + path.relative_to(staged_app).as_posix()
                       for path in staged_app.rglob("*") if path.is_file()}
        if staged_keys != set(payload_entries):
            raise SystemExit("the staged package payload contains unexpected files")
        receipt_path = root / "receipts" / ("update-" + incoming_build + ".json")
        metadata = (root_version_path, root_manifest_path, root / "install.json", receipt_path,
                    *snapshot_paths(root, current_build), *snapshot_paths(root, incoming_build))
        data = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
        plugins = bool(bundled_plugin_sources(staged_app))
        pending_lock = plugin_lock(staged_app, data)
        pending_lock.__enter__()
        lock_context = pending_lock
        journal = journal_begin(root, "update", current_build, incoming_build, staging,
                                metadata, target,
                                {key[len(prefix):]: value for key, value in payload_entries.items()}, plugins)
        if target.exists():
            if not target.is_dir():
                raise SystemExit("target app is not a directory")
            target.rename(backup_target)
        journal_write(root, journal, "previous-app-moved")
        target.parent.mkdir(parents=True, exist_ok=True)
        staged_app.rename(target)
        journal_write(root, journal, "payload-installed")
        report = transactional_bootstrap(root, incoming_build, data, staging, journal)
        journal_write(root, journal, "plugins-installed")
        merged = merged_manifest(old_manifest, prefix, payload_entries, version_bytes)
        new_manifest_bytes = format_manifest(merged).encode("utf-8")
        state["previous"] = current_build
        state["current"] = incoming_build
        state["product_version"] = product_version
        state["build_id"] = incoming_build
        state["versions"] = sorted(set(state.get("versions") or []) | {incoming_build})
        state["updated_at"] = utc_now()
        state["bundled_plugins"] = merge_bundled_plugins(state, report)
        state["files_verified"] = len(merged)
        state["manifest"] = {"path": MANIFEST_NAME,
                             "sha256": sha256_bytes(new_manifest_bytes),
                             "entries": len(merged)}
        receipt = {
            "schema": "clapperboard-update/1",
            "action": "update",
            "build_id": incoming_build,
            "product_version": product_version,
            "previous": current_build,
            "current": incoming_build,
            "versions": state["versions"],
            "files": copied,
            "manifest": dict(state["manifest"]),
            "bundled_plugins": list(state["bundled_plugins"]),
            "plugins": report.get("plugins") or [],
            "data_kept": True,
            "at": state["updated_at"],
        }
        save_snapshot(root, current_build, old_manifest_bytes, old_version_bytes)
        journal_write(root, journal, "snapshots-written")
        write_bytes_atomic(root_version_path, version_bytes)
        journal_write(root, journal, "version-written")
        write_bytes_atomic(root_manifest_path, new_manifest_bytes)
        journal_write(root, journal, "manifest-written")
        write_json(receipt_path, receipt)
        journal_write(root, journal, "receipt-written")
        save_snapshot(root, incoming_build, new_manifest_bytes, version_bytes)
        journal_write(root, journal, "incoming-snapshot-written")
        write_json(root / "install.json", state)
        journal_write(root, journal, "install-written")
        if not installed_consistent(root):
            raise SystemExit("updated installation failed verification")
        journal_write(root, journal, "committed")
        recover(root)
        print(json.dumps({"action": "update", "build_id": incoming_build,
                          "product_version": product_version, "files": copied,
                          "previous": current_build}, ensure_ascii=False, indent=2))
        print_bootstrap_report(report)
        return 0
    finally:
        if lock_context is not None:
            lock_context.__exit__(*sys.exc_info())
        if not (root / "staging" / JOURNAL).exists():
            shutil.rmtree(staging, ignore_errors=True)


def rollback_install(root: Path, state: dict) -> int:
    previous = str(state.get("previous") or "")
    data = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
    with plugin_lock(app_dir(root, previous), data):
        return _rollback_install_locked(root, state, data)


def _rollback_install_locked(root: Path, state: dict, data: Path) -> int:
    previous = state.get("previous")
    if not previous or not app_dir(root, str(previous)).is_dir():
        raise SystemExit("no previous build is available to roll back to")
    previous = str(previous)
    from_build = str(state["current"])
    snapshot_manifest, snapshot_version = load_snapshot(root, previous)
    if snapshot_manifest is None or snapshot_version is None:
        raise SystemExit("cannot roll back to " + previous + ": the installer snapshot for that "
                         "build is missing (update to that build once before rolling back)")
    restored_version = json.loads(snapshot_version.decode("utf-8-sig"))
    if str(restored_version.get("build_id") or "") != previous:
        raise SystemExit("the installer snapshot for " + previous + " does not match its build id")
    product_version = str(restored_version.get("product_version") or "")
    previous_product_version = str(state.get("product_version") or "")
    updated_at_before = state.get("updated_at")
    manifest_entries = parse_manifest_text(snapshot_manifest.decode("utf-8"))
    staging = root / "staging" / ("txn-" + uuid.uuid4().hex)
    receipt_path = root / "receipts" / ("rollback-" + previous + ".json")
    plugins = bool(bundled_plugin_sources(app_dir(root, previous)))
    journal = journal_begin(root, "rollback", from_build, previous, staging,
                            (root / VERSION_NAME, root / MANIFEST_NAME,
                             root / "install.json", receipt_path), None, {}, plugins)
    report = transactional_bootstrap(root, previous, data, staging, journal)
    journal_write(root, journal, "plugins-installed")
    state["previous"] = from_build
    state["current"] = previous
    state["product_version"] = product_version
    state["build_id"] = previous
    state["versions"] = sorted(set(state.get("versions") or []) | {previous})
    state["updated_at"] = utc_now()
    state["bundled_plugins"] = merge_bundled_plugins(state, report)
    state["files_verified"] = len(manifest_entries)
    state["manifest"] = {"path": MANIFEST_NAME,
                         "sha256": sha256_bytes(snapshot_manifest),
                         "entries": len(manifest_entries)}
    rollback_receipt = {
        "schema": "clapperboard-rollback/1",
        "action": "rollback",
        "from": from_build,
        "to": previous,
        "current": previous,
        "previous": from_build,
        "product_version": product_version,
        "previous_product_version": previous_product_version,
        "files_restored": len(manifest_entries),
        "manifest": dict(state["manifest"]),
        "bundled_plugins": list(state["bundled_plugins"]),
        "plugins": report.get("plugins") or [],
        "data_kept": True,
        "data_dir": str(Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()),
        "from_updated_at": updated_at_before,
        "at": state["updated_at"],
    }
    write_bytes_atomic(root / VERSION_NAME, snapshot_version)
    journal_write(root, journal, "version-written")
    write_bytes_atomic(root / MANIFEST_NAME, snapshot_manifest)
    journal_write(root, journal, "manifest-written")
    write_json(receipt_path, rollback_receipt)
    journal_write(root, journal, "receipt-written")
    write_json(root / "install.json", state)
    journal_write(root, journal, "install-written")
    if not installed_consistent(root):
        raise SystemExit("rolled back installation failed verification")
    journal_write(root, journal, "committed")
    recover(root)
    print(json.dumps({"action": "rollback", "previous": from_build, "current": previous},
                     ensure_ascii=False, indent=2))
    print_bootstrap_report(report)
    return 0
# ---------------------------------------------------------------------------
# one-shot installer migration
#
# A shipped 2.1.3/2.1.4/2.1.5 install owns an older bin/clapperboard.py that only
# copies the incoming app payload. Running that old update.cmd keeps the old
# control script, so the journaled updater is never deployed. This entry point is
# run from the new package instead: it verifies the old root and the incoming
# package, then deploys the new control script, updater, metadata/manifest and
# bundled plugins through the same lifecycle journal that update/rollback use.
# Data, user plugins and projects are never touched.
# ---------------------------------------------------------------------------
def process_is_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: it exists
    kernel.CloseHandle(handle)
    return True


def process_image_path(pid: int):
    if os.name != "nt":
        try:
            return os.readlink("/proc/" + str(pid) + "/exe")
        except OSError:
            return None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                  wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        kernel.CloseHandle(handle)


def ensure_studio_stopped(root: Path, wait_seconds: float = 0.0) -> dict:
    """Refuse to migrate while a Studio backend recorded for this root is running.

    Only a process whose program path really is inside the install root is treated
    as this root's backend; a stale or reused pid outside the root is left alone.
    Nothing is killed: the operator stops the backend and reruns the migration.
    """
    report = {"recorded": False, "pid": None, "alive": False, "owned": False, "warning": None}
    path = root / "logs" / "studio.json"
    if not path.is_file():
        return report
    try:
        record = read_json(path)
        pid = int(record.get("pid") or 0)
    except (OSError, ValueError, TypeError):
        report["warning"] = "logs/studio.json could not be read; it was ignored"
        return report
    report["recorded"] = True
    report["pid"] = pid
    if pid <= 0 or not process_is_alive(pid):
        return report
    report["alive"] = True
    image = process_image_path(pid)
    if image is None:
        raise SystemExit("the Studio backend recorded in logs/studio.json (pid " + str(pid) +
                         ") is still running and its program path cannot be read; "
                         "stop it and rerun the migration")
    root_prefix = os.path.normcase(str(root.resolve()).rstrip("\\/") + os.sep)
    image_path = os.path.normcase(os.path.abspath(image))
    if not image_path.startswith(root_prefix):
        report["warning"] = ("logs/studio.json names pid " + str(pid) + " (" + image +
                             "), which is not part of " + str(root) + "; it was left untouched")
        return report
    report["owned"] = True
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while time.monotonic() < deadline and process_is_alive(pid):
        time.sleep(0.25)
    if process_is_alive(pid):
        origin = str(record.get("origin") or "")
        label = "the Studio backend (pid " + str(pid) + (", " + origin if origin else "") + ")"
        raise SystemExit(label + " is still running; stop it (close its Start.cmd window) "
                         "and rerun the migration")
    report["alive"] = False
    return report


def verify_migration_package(package: Path) -> dict:
    """Verify the incoming package identity, MANIFEST and the files this hop deploys."""
    package = package.resolve()
    version_path = package / VERSION_NAME
    if not version_path.is_file():
        raise SystemExit("not a Clapperboard package: " + str(package))
    version_bytes = version_path.read_bytes()
    try:
        incoming = json.loads(version_bytes.decode("utf-8-sig"))
    except ValueError as error:
        raise SystemExit("the incoming package version.json is unreadable: " + str(error))
    build_id = safe_build(str(incoming.get("build_id") or ""))
    if not build_id:
        raise SystemExit("the incoming package version.json has no build_id")
    product_version = str(incoming.get("product_version") or "").strip()
    if not product_version:
        raise SystemExit("the incoming package version.json has no product_version")
    incoming_app = package / "versions" / build_id / "app"
    if not (incoming_app / "studio.py").is_file():
        raise SystemExit("the incoming package payload is missing: " + str(incoming_app))
    manifest_path = package / MANIFEST_NAME
    if not manifest_path.is_file():
        raise SystemExit("the incoming package MANIFEST.sha256 is missing")
    expected = read_manifest_file(manifest_path)
    if expected.get(VERSION_NAME) != sha256_bytes(version_bytes):
        raise SystemExit("the incoming package version.json does not match MANIFEST.sha256")
    prefix = "versions/" + build_id + "/app/"
    payload = {}
    for path in sorted(incoming_app.rglob("*")):
        if not path.is_file():
            continue
        relative = prefix + path.relative_to(incoming_app).as_posix()
        digest = sha256_file(path)
        if expected.get(relative) != digest:
            raise SystemExit("the incoming package payload does not match MANIFEST.sha256: " + relative)
        payload[relative] = digest
    missing = sorted(key for key in expected if key.startswith(prefix) and key not in payload)
    if missing:
        raise SystemExit("the incoming package MANIFEST.sha256 lists missing payload: " + missing[0])
    controls = {}
    for relative in MIGRATION_CONTROL + MIGRATION_OPTIONAL:
        path = package / relative
        if not path.is_file():
            if relative in MIGRATION_CONTROL:
                raise SystemExit("the incoming package has no " + relative)
            continue
        digest = sha256_file(path)
        if expected.get(relative) != digest:
            raise SystemExit("the incoming package " + relative + " does not match MANIFEST.sha256")
        controls[relative] = path.read_bytes()
    return {"package": package, "version_bytes": version_bytes, "version": incoming,
            "build_id": build_id, "product_version": product_version,
            "manifest": expected, "payload": payload, "controls": controls}


def migration_control_paths(root: Path, incoming: dict) -> list:
    """Control files this hop snapshots; Migrate.cmd only when root or package has it."""
    paths = list(MIGRATION_CONTROL)
    if "Migrate.cmd" in incoming["controls"] or (root / "Migrate.cmd").exists():
        paths.append("Migrate.cmd")
    return paths


def write_migration_backup(root: Path, backup_dir: Path, journal: dict,
                           from_build: str, from_product: str, target_build: str) -> dict:
    """Write the durable pre-migration control-set backup used by --rollback-migration."""
    temporary = backup_dir.with_name(backup_dir.name + ".tmp")
    if temporary.exists():
        shutil.rmtree(temporary)
    files = {}
    absent = []
    for relative, record in journal["metadata"].items():
        if not (relative in (VERSION_NAME, MANIFEST_NAME, "install.json")
                or relative in MIGRATION_CONTROL or relative in MIGRATION_OPTIONAL):
            continue
        if record is None:
            absent.append(relative)
            continue
        payload = base64.b64decode(record["bytes"], validate=True)
        destination = temporary / "control" / relative
        write_bytes_atomic(destination, payload)
        if sha256_file(destination) != record["sha256"]:
            raise SystemExit("migration backup checksum mismatch: " + relative)
        files[relative] = record["sha256"]
    registry = {}
    registry_path = Path(journal["data"]) / "plugins" / "state.json"
    if registry_path.is_file():
        payload = registry_path.read_bytes()
        write_bytes_atomic(temporary / "plugin-registry" / "state.json", payload)
        registry["state.json"] = sha256_bytes(payload)
    backup = {"schema": MIGRATION_BACKUP_SCHEMA, "target": target_build,
              "from": {"build_id": from_build, "product_version": from_product},
              "files": files, "absent": absent,
              "plugin_state": journal["plugin_before"], "plugin_registry": registry,
              "at": utc_now()}
    write_json(temporary / "backup.json", backup)
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    temporary.rename(backup_dir)
    return {"path": backup_dir.relative_to(root).as_posix(), "files": sorted(files),
            "absent": sorted(absent), "plugin_files": len(journal["plugin_before"]),
            "at": backup["at"]}


def load_migration_backup(root: Path) -> tuple:
    backup_dir = root / "staging" / MIGRATION_BACKUP
    path = backup_dir / "backup.json"
    if not path.is_file():
        raise SystemExit("no migration backup found; --rollback-migration only restores a "
                         "completed Migrate.cmd hop")
    backup = read_json(path)
    if backup.get("schema") != MIGRATION_BACKUP_SCHEMA:
        raise SystemExit("unsupported migration backup schema: " + repr(backup.get("schema")))
    allowed = {VERSION_NAME, MANIFEST_NAME, "install.json",
               *MIGRATION_CONTROL, *MIGRATION_OPTIONAL}
    files = backup.get("files")
    absent = backup.get("absent") or []
    if not isinstance(files, dict) or not files:
        raise SystemExit("migration backup records no control files")
    for relative in list(files) + list(absent):
        if relative not in allowed:
            raise SystemExit("migration backup names an unexpected file: " + repr(relative))
    for relative, digest in files.items():
        source = backup_dir / "control" / relative
        if not source.is_file() or sha256_file(source) != digest:
            raise SystemExit("migration backup is incomplete or corrupt at " + relative)
    return backup, backup_dir


def migrate_install(root: Path, studio: dict, package: Path) -> int:
    state = load_install(root)
    current_build = safe_build(str(state.get("current") or ""))
    if not current_build:
        raise SystemExit("install.json has no current build")
    version_path = root / VERSION_NAME
    manifest_path = root / MANIFEST_NAME
    if not version_path.is_file() or not manifest_path.is_file():
        raise SystemExit("the installed root has no version.json or MANIFEST.sha256; "
                         "reinstall before migrating")
    package_dir = package.resolve()
    root_resolved = root.resolve()
    if package_dir == root_resolved or root_resolved in package_dir.parents:
        raise SystemExit("the incoming package must be a separate extracted package, "
                         "not the install root or a directory inside it")
    saved_state = read_json(root / "install.json")
    installed_version = read_json(version_path)
    installed_product = str(saved_state.get("product_version") or "")
    if str(installed_version.get("build_id") or "") != current_build:
        raise SystemExit("the installed version.json does not match install.json; "
                         "run verify and preserve evidence")
    if installed_product and str(installed_version.get("product_version") or "") != installed_product:
        raise SystemExit("the installed version.json does not match install.json; "
                         "run verify and preserve evidence")
    incoming = verify_migration_package(package_dir)
    if installed_product and _version_key(incoming["product_version"]) < _version_key(installed_product):
        raise SystemExit("the incoming package " + incoming["product_version"] +
                         " is older than the installed " + installed_product +
                         "; migration only moves forward")
    installed_runtime = (saved_state.get("runtime") or {}).get("manifest_sha256")
    incoming_runtime = package_dir / "runtime" / "manifest.json"
    if not incoming_runtime.is_file() or not installed_runtime:
        raise SystemExit("the incoming package or the installed root has no bundled runtime manifest")
    if sha256_file(incoming_runtime) != installed_runtime:
        raise SystemExit("this migration changes the bundled runtime; run the new package's "
                         "Install.cmd into a separate root or reinstall")
    tree = verify_tree(root)
    if not tree["ok"]:
        raise SystemExit("the installed root does not match MANIFEST.sha256; run verify and "
                         "preserve evidence: " + ", ".join((tree["missing"] + tree["changed"])[:5]))
    normalize_legacy(root)
    state = read_json(root / "install.json")
    current_build = safe_build(str(state["current"]))
    old_product = str(state.get("product_version") or "")
    incoming_build = incoming["build_id"]
    product_version = incoming["product_version"]
    control_paths = migration_control_paths(root, incoming)
    deployed = [relative for relative in control_paths if relative in incoming["controls"]]
    if incoming_build == current_build and version_path.read_bytes() == incoming["version_bytes"]:
        if all((root / relative).is_file() and sha256_file(root / relative) == sha256_bytes(incoming["controls"][relative])
               for relative in deployed):
            print(json.dumps({"action": "migrate", "status": "already-migrated",
                              "build_id": current_build, "product_version": old_product,
                              "root": str(root)}, ensure_ascii=False, indent=2))
            return 0
        raise SystemExit("the installed root already claims the incoming build but its control "
                         "files differ; run verify/recover and preserve evidence")
    data = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
    old_manifest_bytes = manifest_path.read_bytes()
    old_manifest = parse_manifest_text(old_manifest_bytes.decode("utf-8"))
    old_version_bytes = version_path.read_bytes()
    prefix = "versions/" + incoming_build + "/app/"
    backup_dir = root / "staging" / MIGRATION_BACKUP
    staging = root / "staging" / ("txn-" + uuid.uuid4().hex)
    target = app_dir(root, incoming_build)
    backup_target = staging / "previous-app"
    receipt_path = root / migration_receipt_relative("migrate", incoming_build)
    metadata = [version_path, manifest_path, root / "install.json", receipt_path,
                *snapshot_paths(root, current_build), *snapshot_paths(root, incoming_build)]
    metadata += [root / relative for relative in control_paths]
    lock_context = None
    try:
        staging.mkdir(parents=True)
        staged_app = staging / "app"
        copied, payload_entries, problems = copy_payload_entries(
            package_dir / "versions" / incoming_build / "app", staged_app, incoming["manifest"], prefix)
        if problems:
            raise SystemExit("the incoming package payload does not match MANIFEST.sha256: "
                             + ", ".join(problems[:5]))
        for key, digest in payload_entries.items():
            staged_file = staged_app / key[len(prefix):]
            if not staged_file.is_file() or sha256_file(staged_file) != digest:
                raise SystemExit("the staged package payload is corrupt: " + key)
        staged_keys = {prefix + path.relative_to(staged_app).as_posix()
                       for path in staged_app.rglob("*") if path.is_file()}
        if staged_keys != set(payload_entries):
            raise SystemExit("the staged package payload contains unexpected files")
        staged_controls = {}
        for relative in deployed:
            payload = incoming["controls"][relative]
            destination = staging / "control" / relative
            write_bytes_atomic(destination, payload)
            if sha256_file(destination) != sha256_bytes(payload):
                raise SystemExit("the staged control file is corrupt: " + relative)
            staged_controls[relative] = payload
        plugins = bool(bundled_plugin_sources(staged_app))
        pending_lock = plugin_lock(staged_app, data)
        pending_lock.__enter__()
        lock_context = pending_lock
        journal = journal_begin(root, "migrate", current_build, incoming_build, staging,
                                metadata, target,
                                {key[len(prefix):]: value for key, value in payload_entries.items()},
                                plugins)
        backup = write_migration_backup(root, backup_dir, journal, current_build,
                                        old_product, incoming_build)
        journal_write(root, journal, "control-backed-up")
        if target.exists():
            if not target.is_dir():
                raise SystemExit("target app is not a directory")
            target.rename(backup_target)
        journal_write(root, journal, "previous-app-moved")
        target.parent.mkdir(parents=True, exist_ok=True)
        staged_app.rename(target)
        journal_write(root, journal, "payload-installed")
        plugin_report = transactional_bootstrap(root, incoming_build, data, staging, journal)
        journal_write(root, journal, "plugins-installed")
        merged = merged_manifest(old_manifest, prefix, payload_entries, incoming["version_bytes"])
        for relative, payload in staged_controls.items():
            merged[relative] = sha256_bytes(payload)
        new_manifest_bytes = format_manifest(merged).encode("utf-8")
        state["previous"] = current_build
        state["current"] = incoming_build
        state["product_version"] = product_version
        state["build_id"] = incoming_build
        state["versions"] = sorted(set(state.get("versions") or []) | {incoming_build})
        state["updated_at"] = utc_now()
        state["bundled_plugins"] = merge_bundled_plugins(state, plugin_report)
        state["files_verified"] = len(merged)
        state["manifest"] = {"path": MANIFEST_NAME,
                             "sha256": sha256_bytes(new_manifest_bytes),
                             "entries": len(merged)}
        receipt = {
            "schema": MIGRATION_SCHEMA,
            "action": "migrate",
            "root": str(root),
            "package": {"path": str(package_dir),
                        "manifest_sha256": sha256_file(package_dir / MANIFEST_NAME),
                        "version_sha256": sha256_bytes(incoming["version_bytes"])},
            "from": {"build_id": current_build, "product_version": old_product},
            "to": {"build_id": incoming_build, "product_version": product_version},
            "current": incoming_build,
            "previous": current_build,
            "product_version": product_version,
            "files": copied,
            "control_files": sorted(staged_controls),
            "manifest": dict(state["manifest"]),
            "bundled_plugins": list(state["bundled_plugins"]),
            "plugins": plugin_report.get("plugins") or [],
            "backup": backup,
            "studio": studio,
            "data_kept": True,
            "data_dir": str(data),
            "at": state["updated_at"],
        }
        save_snapshot(root, current_build, old_manifest_bytes, old_version_bytes)
        journal_write(root, journal, "snapshots-written")
        write_bytes_atomic(version_path, incoming["version_bytes"])
        journal_write(root, journal, "version-written")
        write_bytes_atomic(manifest_path, new_manifest_bytes)
        journal_write(root, journal, "manifest-written")
        write_json(receipt_path, receipt)
        journal_write(root, journal, "receipt-written")
        save_snapshot(root, incoming_build, new_manifest_bytes, incoming["version_bytes"])
        journal_write(root, journal, "incoming-snapshot-written")
        for relative, payload in staged_controls.items():
            write_bytes_atomic(root / relative, payload)
        journal_write(root, journal, "control-written")
        write_json(root / "install.json", state)
        journal_write(root, journal, "install-written")
        if not installed_consistent(root):
            raise SystemExit("migrated installation failed verification")
        journal_write(root, journal, "committed")
        recover(root)
        print(json.dumps({"action": "migrate", "build_id": incoming_build,
                          "product_version": product_version, "previous": current_build,
                          "files": copied, "control_files": sorted(staged_controls),
                          "backup": backup["path"], "studio": studio},
                         ensure_ascii=False, indent=2))
        print_bootstrap_report(plugin_report)
        return 0
    finally:
        if lock_context is not None:
            lock_context.__exit__(*sys.exc_info())
        if not (root / "staging" / JOURNAL).exists():
            shutil.rmtree(staging, ignore_errors=True)


def rollback_migration(root: Path, studio: dict) -> int:
    state = load_install(root)
    backup, backup_dir = load_migration_backup(root)
    target = safe_build(str(backup.get("target") or ""))
    old_build = safe_build(str((backup.get("from") or {}).get("build_id") or ""))
    current = str(state.get("current") or "")
    if current != target:
        raise SystemExit("the installed build " + (current or "?") +
                         " is not the migrated build " + target + "; nothing to roll back")
    if not installed_consistent(root):
        raise SystemExit("the current installed state failed verification; "
                         "preserve evidence before rolling back")
    old_app = app_dir(root, old_build)
    if not (old_app / "studio.py").is_file():
        raise SystemExit("the original build payload is missing: " + str(old_app))
    receipt_path = root / migration_receipt_relative("migrate-rollback", old_build)
    metadata = [root / VERSION_NAME, root / MANIFEST_NAME, root / "install.json", receipt_path]
    metadata += [root / relative for relative in
                 list(backup["files"]) + list(backup.get("absent") or [])]
    staging = root / "staging" / ("txn-" + uuid.uuid4().hex)
    try:
        journal = journal_begin(root, "migrate-rollback", target, old_build, staging,
                                metadata, None, {}, False)
        receipt = {"schema": MIGRATION_SCHEMA, "action": "migrate-rollback", "root": str(root),
                   "from": {"build_id": target,
                            "product_version": str(state.get("product_version") or "")},
                   "to": {"build_id": old_build,
                          "product_version": str((backup.get("from") or {}).get("product_version") or "")},
                   "current": old_build, "previous": target,
                   "control_files": sorted(backup["files"]),
                   "backup": backup_dir.relative_to(root).as_posix(),
                   "studio": studio, "data_kept": True, "at": utc_now()}
        for relative, digest in backup["files"].items():
            payload = (backup_dir / "control" / relative).read_bytes()
            if sha256_bytes(payload) != digest:
                raise SystemExit("migration backup changed while restoring: " + relative)
            write_bytes_atomic(root / relative, payload)
        for relative in backup.get("absent") or []:
            (root / relative).unlink(missing_ok=True)
        journal_write(root, journal, "control-written")
        write_json(receipt_path, receipt)
        journal_write(root, journal, "receipt-written")
        if not installed_consistent(root):
            raise SystemExit("restored installation failed verification")
        journal_write(root, journal, "committed")
        recover(root)
        print(json.dumps({"action": "migrate-rollback", "from": target, "current": old_build,
                          "product_version": receipt["to"]["product_version"]},
                         ensure_ascii=False, indent=2))
        return 0
    finally:
        if not (root / "staging" / JOURNAL).exists():
            shutil.rmtree(staging, ignore_errors=True)


def resume_migration(root: Path) -> int:
    if (root / "staging" / JOURNAL).exists():
        recovered = recover(root)
    else:
        require_no_pending(root)
        recovered = False
    if not installed_consistent(root):
        raise SystemExit("installed state failed verification after resume")
    state = read_json(root / "install.json")
    print(json.dumps({"action": "resume", "recovered": recovered,
                      "status": "previous-state-restored" if recovered else "nothing-to-resume",
                      "build_id": state.get("build_id"), "current": state.get("current"),
                      "product_version": state.get("product_version")},
                     ensure_ascii=False, indent=2))
    return 0


def command_migrate(args) -> int:
    if not args.root:
        raise SystemExit("migration needs the installed root: "
                         "Migrate.cmd <installed-root> [<package-dir>]")
    root = Path(args.root).resolve()
    if not root.is_dir():
        raise SystemExit("the installed root does not exist: " + str(root))
    if not (root / "install.json").is_file():
        raise SystemExit("not installed at " + str(root) + ": install.json is missing "
                         "(run Install.cmd first)")
    with lifecycle_lock(root):
        if args.resume:
            return resume_migration(root)
        if (root / "staging" / JOURNAL).exists():
            raise SystemExit("an interrupted lifecycle transaction is pending in " + str(root) +
                             "; run Migrate.cmd <installed-root> --resume or clapperboard.py recover")
        studio = ensure_studio_stopped(root, args.wait_studio)
        if args.rollback_migration:
            return rollback_migration(root, studio)
        package = args.package
        if not package:
            candidate = Path(__file__).resolve().parent.parent
            if not (candidate / VERSION_NAME).is_file():
                raise SystemExit("migration needs the incoming package directory: "
                                 "Migrate.cmd <installed-root> <package-dir>")
            package = str(candidate)
        return migrate_install(root, studio, Path(package))




def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Clapperboard portable control tool")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the Studio backend on loopback")
    start.add_argument("--port", type=int)
    start.add_argument("--no-browser", action="store_true")
    start.set_defaults(handler=command_start)
    status = sub.add_parser("status", help="show the installed state")
    status.add_argument("--json", action="store_true")
    status.set_defaults(handler=command_status)
    verify = sub.add_parser("verify", help="verify the installed files against MANIFEST.sha256")
    verify.set_defaults(handler=command_verify)
    update = sub.add_parser("update", help="install a newer package build or roll back")
    update.add_argument("package", nargs="?")
    update.add_argument("--rollback", action="store_true")
    update.set_defaults(handler=command_update)
    migrate = sub.add_parser("migrate",
                             help="one-shot control-script migration of an older shipped install")
    migrate.add_argument("root", nargs="?", default=os.environ.get("LS5_INSTALL_ROOT"))
    migrate.add_argument("package", nargs="?")
    migrate.add_argument("--resume", action="store_true",
                         help="finish or restore an interrupted migration")
    migrate.add_argument("--rollback-migration", action="store_true",
                         help="restore the pre-migration control set and version")
    migrate.add_argument("--wait-studio", type=float, default=0.0,
                         help="seconds to wait for a recorded Studio backend to exit")
    migrate.set_defaults(handler=command_migrate)
    bootstrap = sub.add_parser("bootstrap-plugins",
                               help="install the payload bundled optional plugins")
    bootstrap.set_defaults(handler=command_bootstrap_plugins)
    uninstall = sub.add_parser("uninstall", help="remove program files (data kept by default)")
    uninstall.add_argument("--purge", action="store_true")
    uninstall.add_argument("--yes", action="store_true")
    uninstall.set_defaults(handler=command_uninstall)
    recovery = sub.add_parser("recover", help="recover an interrupted lifecycle transaction")
    recovery.set_defaults(handler=command_recover)
    args = parser.parse_args(argv)
    sys.dont_write_bytecode = True
    if args.command == "migrate":
        # The installed root is an explicit argument (or LS5_INSTALL_ROOT): the
        # control script runs from the new package, not from a package-root install.
        return args.handler(args)
    root = find_root()
    with lifecycle_lock(root):
        if args.command != "recover" and (root / "staging" / JOURNAL).exists():
            recover(root)
        if not (root / "staging" / JOURNAL).exists():
            require_no_pending(root)
            if args.command in {"start", "status", "verify", "update", "recover"}:
                normalize_legacy(root)
                clean_orphan_staging(root)
        return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
