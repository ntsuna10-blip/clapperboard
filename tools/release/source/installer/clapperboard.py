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
    <root>/versions/<build-id>/app/...
    <root>/runtime/python/python.exe
    <root>/runtime/ffmpeg/bin/ffmpeg.exe
    <root>/data/                     (created on demand; never removed by default)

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
import tempfile
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "clapperboard-install/1"
PROGRAM_DIRS = ("versions", "runtime", "bin", "install", "docs", "LICENSES")
STATE_DIRS = ("logs", "receipts", "staging")
DEFAULT_PORT = 18656


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, payload) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                          encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def find_root() -> Path:
    value = os.environ.get("LS5_ROOT")
    if value:
        return Path(value).resolve()
    return Path(__file__).resolve().parent.parent


def load_install(root: Path) -> dict:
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


def read_manifest(root: Path) -> dict:
    path = root / "MANIFEST.sha256"
    entries = {}
    if not path.is_file():
        raise SystemExit("MANIFEST.sha256 is missing in " + str(root))
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, relative = line.partition("  ")
        entries[relative] = digest.strip()
    return entries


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
    print("Clapperboard " + state.get("product_version", "") + " build " + build)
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
        "current": state.get("current"),
        "previous": state.get("previous"),
        "versions": versions,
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
    report = verify_tree(root)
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


def copy_payload(source_app: Path, target_app: Path) -> int:
    copied = 0
    for path in sorted(source_app.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source_app)
        target = target_app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        copied += 1
    return copied


def command_update(args) -> int:
    root = find_root()
    state = load_install(root)
    if args.rollback:
        previous = state.get("previous")
        if not previous or not app_dir(root, previous).is_dir():
            raise SystemExit("no previous build is available to roll back to")
        old_current = state["current"]
        state["previous"] = old_current
        state["current"] = previous
        state["updated_at"] = utc_now()
        write_json(root / "install.json", state)
        print(json.dumps({"action": "rollback", "previous": old_current,
                          "current": previous}, ensure_ascii=False, indent=2))
        return 0
    if not args.package:
        raise SystemExit("update needs a package directory: update.cmd <package-dir> or --rollback")
    package = Path(args.package).resolve()
    if (package / "versions").is_dir():
        pass
    elif (package / "app" / "studio.py").is_file():
        package = package.parent
    if not (package / "version.json").is_file():
        raise SystemExit("not a Clapperboard package: " + str(package))
    incoming = read_json(package / "version.json")
    incoming_build = incoming.get("build_id")
    if not incoming_build:
        raise SystemExit("the incoming package has no build_id")
    incoming_app = package / "versions" / incoming_build / "app"
    if not (incoming_app / "studio.py").is_file():
        raise SystemExit("the incoming package payload is missing: " + str(incoming_app))
    installed_runtime = (state.get("runtime") or {}).get("manifest_sha256")
    incoming_runtime = (package / "runtime" / "manifest.json")
    if incoming_runtime.is_file() and installed_runtime:
        if sha256_file(incoming_runtime) != installed_runtime:
            raise SystemExit("this update changes the bundled runtime; run the new package's "
                             "Install.cmd into a separate root or reinstall")
    target = app_dir(root, incoming_build)
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    copied = copy_payload(incoming_app, target)
    receipt = {"schema": "clapperboard-update/1", "build_id": incoming_build,
               "files": copied, "at": utc_now()}
    (root / "receipts").mkdir(parents=True, exist_ok=True)
    write_json(root / "receipts" / ("update-" + incoming_build + ".json"), receipt)
    state["previous"] = state.get("current")
    state["current"] = incoming_build
    state["versions"] = sorted(set(state.get("versions") or []) | {incoming_build})
    state["updated_at"] = utc_now()
    write_json(root / "install.json", state)
    print(json.dumps({"action": "update", "build_id": incoming_build, "files": copied,
                      "previous": state["previous"]}, ensure_ascii=False, indent=2))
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
    uninstall = sub.add_parser("uninstall", help="remove program files (data kept by default)")
    uninstall.add_argument("--purge", action="store_true")
    uninstall.add_argument("--yes", action="store_true")
    uninstall.set_defaults(handler=command_uninstall)
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
