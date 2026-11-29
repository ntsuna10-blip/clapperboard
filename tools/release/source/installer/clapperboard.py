#!/usr/bin/env python3
"""Clapperboard portable control tool (install layout aware, standard library only).

This script ships at <install-root>/bin/clapperboard.py and is run by the bundled
CPython. It owns the per-user lifecycle that the release package promises:

  start      start the Studio backend on loopback (opens the browser by default)
  status     show product version, current build, data directory and runtime
  verify     verify the installed program files against MANIFEST.sha256
  update     install a newer package build beside the current one and switch
  rollback   switch back to the previous build (data is never touched)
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
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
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


def require_no_pending(root: Path) -> None:
    marker = root / "staging" / PENDING_TRANSACTION
    if marker.exists():
        raise SystemExit("interrupted update or rollback: " + str(marker) +
                         "; preserve the installation and inspect it before recovery")


def begin_transaction(root: Path, action: str, current: str, target: str) -> Path:
    require_no_pending(root)
    marker = root / "staging" / PENDING_TRANSACTION
    write_json(marker, {"action": action, "current": current, "target": target,
                        "at": utc_now()})
    return marker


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
    temporary.write_bytes(payload)
    os.replace(temporary, path)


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


class FileTransaction:
    """Capture file bytes before a multi-file commit and restore them on failure."""

    def __init__(self) -> None:
        self.saved = {}

    def capture(self, path: Path) -> None:
        key = str(path)
        if key in self.saved:
            return
        self.saved[key] = path.read_bytes() if path.is_file() else None

    def restore(self) -> None:
        for key, payload in self.saved.items():
            path = Path(key)
            try:
                if payload is None:
                    if path.is_file():
                        path.unlink()
                else:
                    write_bytes_atomic(path, payload)
            except OSError:
                pass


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


def bootstrap_plugins(root: Path, build_id: str) -> dict:
    """Install the payload bundled optional plugins into <root>/data/plugins."""
    app = app_dir(root, build_id)
    data = Path(os.environ.get("LS5_DATA_DIR") or (root / "data")).resolve()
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
    incoming_build = str(incoming.get("build_id") or "")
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
    staging = root / "staging" / ("update-" + incoming_build + "-" + str(os.getpid()))
    target = app_dir(root, incoming_build)
    backup_target = staging / "previous-app"
    payload_committed = False
    metadata_committed = False
    if staging.exists():
        shutil.rmtree(staging)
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
        transaction = FileTransaction()
        receipt_path = root / "receipts" / ("update-" + incoming_build + ".json")
        for path in (root_version_path, root_manifest_path, root / "install.json", receipt_path,
                     *snapshot_paths(root, current_build), *snapshot_paths(root, incoming_build)):
            transaction.capture(path)
        marker = begin_transaction(root, "update", current_build, incoming_build)
        if target.exists():
            if target.is_dir():
                target.rename(backup_target)
            else:
                target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        staged_app.rename(target)
        payload_committed = True
        report = bootstrap_plugins(root, incoming_build)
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
        try:
            save_snapshot(root, current_build, old_manifest_bytes, old_version_bytes)
            write_bytes_atomic(root_version_path, version_bytes)
            write_bytes_atomic(root_manifest_path, new_manifest_bytes)
            write_json(receipt_path, receipt)
            save_snapshot(root, incoming_build, new_manifest_bytes, version_bytes)
            write_json(root / "install.json", state)
        except BaseException:
            transaction.restore()
            raise
        metadata_committed = True
        marker.unlink()
        print(json.dumps({"action": "update", "build_id": incoming_build,
                          "product_version": product_version, "files": copied,
                          "previous": current_build}, ensure_ascii=False, indent=2))
        print_bootstrap_report(report)
        return 0
    except BaseException:
        if payload_committed and not metadata_committed:
            shutil.rmtree(target, ignore_errors=True)
            if backup_target.exists():
                backup_target.rename(target)
        raise
    finally:
        if not (root / "staging" / PENDING_TRANSACTION).exists():
            shutil.rmtree(staging, ignore_errors=True)


def rollback_install(root: Path, state: dict) -> int:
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
    marker = begin_transaction(root, "rollback", from_build, previous)
    report = bootstrap_plugins(root, previous)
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
    receipt_path = root / "receipts" / ("rollback-" + previous + ".json")
    transaction = FileTransaction()
    for path in (root / VERSION_NAME, root / MANIFEST_NAME, root / "install.json", receipt_path):
        transaction.capture(path)
    try:
        write_bytes_atomic(root / VERSION_NAME, snapshot_version)
        write_bytes_atomic(root / MANIFEST_NAME, snapshot_manifest)
        write_json(receipt_path, rollback_receipt)
        write_json(root / "install.json", state)
    except BaseException:
        transaction.restore()
        raise
    marker.unlink()
    print(json.dumps({"action": "rollback", "previous": from_build, "current": previous},
                     ensure_ascii=False, indent=2))
    print_bootstrap_report(report)
    return 0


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
    bootstrap = sub.add_parser("bootstrap-plugins",
                               help="install the payload bundled optional plugins")
    bootstrap.set_defaults(handler=command_bootstrap_plugins)
    uninstall = sub.add_parser("uninstall", help="remove program files (data kept by default)")
    uninstall.add_argument("--purge", action="store_true")
    uninstall.add_argument("--yes", action="store_true")
    uninstall.set_defaults(handler=command_uninstall)
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
