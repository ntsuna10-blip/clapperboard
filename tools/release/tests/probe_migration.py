#!/usr/bin/env python3
r"""Real-package migration probe (released ZIPs, isolated install root).

This is a manual probe, not part of unittest discovery. It extracts the released
2.1.3 and 2.1.6 ZIPs, installs 2.1.3 as shipped, then runs the new package's
Migrate.cmd entry point from a migration-tool directory (the shipped launcher plus
the new control script with the released 2.1.6 package's runtime) against the
installed root. It checks the resulting About/version/plugins/data, that the
deployed updater performs a normal update and rollback to a synthetic build, and
that --rollback-migration restores the 2.1.3 control set with data untouched.

Nothing here writes to %LOCALAPPDATA%, <data-dir> or the published packages: the
work directory is an isolated scratch directory and the released ZIPs are only
read.

Usage:
  python tools/release/tests/probe_migration.py --work-dir <migration-workdir>-probe-<id> \
      --package-2.1.3 <clapperboard-2.1.3-...zip> --package-2.1.6 <clapperboard-2.1.6-...zip>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE_INSTALLER = HERE.parent / "source" / "installer"
OLD_PRODUCT = "2.1.3"
NEW_PRODUCT = "2.1.6"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def clean_env() -> dict:
    env = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "LS5_DATA_DIR", "LS5_ROOT"):
        env.pop(name, None)
    env["LS5_NO_BROWSER"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def run(command, timeout: float = 900, cwd: Path | None = None, env=None):
    return subprocess.run([str(part) for part in command], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          cwd=str(cwd) if cwd else None, env=env)


def pid_alive(pid: int) -> bool:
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
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    kernel.CloseHandle(handle)
    return True


def http_json(url: str, timeout: float = 10.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def extract_package(zip_path: Path, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(destination)
    candidates = [path for path in destination.iterdir()
                  if path.is_dir() and (path / "version.json").is_file()]
    if len(candidates) != 1:
        raise SystemExit("unexpected archive layout in " + str(zip_path))
    return candidates[0]


def start_studio(root: Path, timeout: float = 180.0):
    log = root / "logs" / "probe-studio-start.log"
    log.write_bytes(b"")
    process = subprocess.Popen(
        [str(root / "runtime" / "python" / "python.exe"), "-Es", "-X", "utf8", "-B",
         str(root / "bin" / "clapperboard.py"), "start", "--no-browser"],
        cwd=str(root), env=clean_env(), stdin=subprocess.DEVNULL,
        stdout=log.open("ab"), stderr=subprocess.STDOUT)
    deadline = time.monotonic() + timeout
    record = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SystemExit("the Studio backend exited before reporting its origin; see " + str(log))
        state = root / "logs" / "studio.json"
        if state.is_file():
            try:
                record = read_json(state)
            except (OSError, ValueError):
                record = None
        if record and record.get("origin"):
            try:
                about = http_json(str(record["origin"]).rstrip("/") + "/api/about")
                return process, record, about
            except OSError:
                pass
        time.sleep(0.5)
    process.kill()
    raise SystemExit("the Studio backend did not answer /api/about in time; see " + str(log))


def stop_studio(root: Path, process) -> None:
    state = root / "logs" / "studio.json"
    pid = 0
    if state.is_file():
        try:
            pid = int(read_json(state).get("pid") or 0)
        except (OSError, ValueError, TypeError):
            pid = 0
    if pid > 0:
        run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=60)
    try:
        process.wait(timeout=90)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
    deadline = time.monotonic() + 30
    while pid > 0 and time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.25)


def make_synthetic_package(package: Path, destination: Path) -> dict:
    """Copy the released package as a forward build with the same payload."""
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(package, destination)
    version = read_json(destination / "version.json")
    old_build = version["build_id"]
    new_build = old_build + "-probe2"
    (destination / "versions" / old_build).rename(destination / "versions" / new_build)
    prefix = "versions/" + old_build + "/"
    replacement = "versions/" + new_build + "/"
    version["build_id"] = new_build
    version["synthetic"] = "migration probe forward-update package (same payload)"
    version["files"] = {(replacement + key[len(prefix):]) if key.startswith(prefix) else key: value
                        for key, value in (version.get("files") or {}).items()}
    version["install"]["app_dir"] = replacement + "app"
    for plugin in (version.get("plugins") or {}).get("bundled") or []:
        plugin["destination"] = str(plugin["destination"]).replace(prefix, replacement)
    (destination / "version.json").write_text(
        json.dumps(version, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8", newline="\n")
    lines = []
    for path in sorted(destination.rglob("*")):
        if path.is_file() and path.name != "MANIFEST.sha256":
            lines.append(sha256_file(path) + "  " + path.relative_to(destination).as_posix())
    (destination / "MANIFEST.sha256").write_text("\n".join(sorted(lines)) + "\n",
                                                 encoding="utf-8", newline="\n")
    return {"build_id": new_build, "product_version": version["product_version"],
            "dir": str(destination)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Real released-package migration probe.")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--package-2.1.3", dest="package_old", type=Path, required=True)
    parser.add_argument("--package-2.1.6", dest="package_new", type=Path, required=True)
    args = parser.parse_args(argv)

    work = args.work_dir.resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit("probe work directory is not empty: " + str(work))
    work.mkdir(parents=True, exist_ok=True)
    checks = []

    def check(name: str, ok: bool, detail=None) -> bool:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + ("" if ok or detail is None
                                                     else " :: " + repr(detail)[:2000]))
        return bool(ok)

    evidence = {"schema": "clapperboard-migration-probe/1", "at": utc_now(),
                "work_dir": str(work), "packages": {}, "checks": checks}

    for label, path in (("2.1.3", args.package_old), ("2.1.6", args.package_new)):
        if not path.is_file():
            raise SystemExit(label + " package zip is missing: " + str(path))
        evidence["packages"][label] = {"path": str(path), "bytes": path.stat().st_size,
                                       "sha256": sha256_file(path)}

    package13 = extract_package(args.package_old.resolve(), work / "extract-2.1.3")
    package16 = extract_package(args.package_new.resolve(), work / "extract-2.1.6")
    version13 = read_json(package13 / "version.json")
    version16 = read_json(package16 / "version.json")
    check("package-identities", version13.get("product_version") == OLD_PRODUCT
          and version16.get("product_version") == NEW_PRODUCT,
          {"2.1.3": version13.get("product_version"), "2.1.6": version16.get("product_version")})
    check("runtime-manifests-equal",
          sha256_file(package13 / "runtime" / "manifest.json")
          == sha256_file(package16 / "runtime" / "manifest.json"))
    old_control = sha256_file(package13 / "bin" / "clapperboard.py")
    new_control = sha256_file(package16 / "bin" / "clapperboard.py")
    evidence["control_sha256"] = {"shipped_2.1.3": old_control, "shipped_2.1.6": new_control}
    check("shipped-control-scripts-differ", old_control != new_control)
    check("shipped-2.1.3-control-matches-known-old-updater",
          old_control == "9a32874083af0e873e1254bbdd191d34dea90c125d66ad2c8ccaa5d26a383e6f",
          old_control)

    # 1. install the released 2.1.3 package as shipped
    root = work / "installed-2.1.3"
    installed = run(["cmd.exe", "/c", package13 / "Install.cmd", root], env=clean_env())
    check("install-2.1.3", installed.returncode == 0,
          (installed.stdout + installed.stderr)[-3000:])
    if installed.returncode != 0:
        return finish(work, evidence)
    state13 = read_json(root / "install.json")
    check("installed-2.1.3-metadata",
          state13.get("product_version") == OLD_PRODUCT
          and state13.get("current") == version13.get("build_id")
          and "manifest" not in state13,
          {"product_version": state13.get("product_version"),
           "current": state13.get("current"), "legacy_no_manifest": "manifest" not in state13})
    check("installed-control-is-shipped-2.1.3",
          sha256_file(root / "bin" / "clapperboard.py") == old_control)
    check("installed-2.1.3-has-both-plugins",
          (root / "data" / "plugins" / "npr.illustration" / "versions" / "1.2.0" /
           "manifest.json").is_file()
          and (root / "data" / "plugins" / "blender.npr-scene" / "versions" / "0.4.0" /
               "manifest.json").is_file())

    marker = root / "data" / "probe-marker.json"
    marker.write_text('{"probe": "released-2.1.3-to-2.1.6", "round": 1}\n', encoding="utf-8")
    project = root / "data" / "projects" / "probe-project" / "scene.txt"
    project.parent.mkdir(parents=True, exist_ok=True)
    project.write_text("user project data that migration must keep\n", encoding="utf-8")
    user_plugin = root / "data" / "plugins" / "user-notes" / "README.md"
    user_plugin.parent.mkdir(parents=True, exist_ok=True)
    user_plugin.write_text("user plugin file\n", encoding="utf-8")
    marker_before = marker.read_bytes()
    project_before = project.read_bytes()
    user_plugin_before = user_plugin.read_bytes()

    # 2. a running shipped Studio backend must block the migration
    studio, record, about13 = start_studio(root)
    check("studio-2.1.3-about", str(about13.get("version")) == OLD_PRODUCT, about13)
    tool = work / "migration-tool"
    (tool / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE_INSTALLER / "clapperboard.py", tool / "bin" / "clapperboard.py")
    shutil.copyfile(SOURCE_INSTALLER / "cmd" / "Migrate.cmd", tool / "Migrate.cmd")
    if (tool / "runtime").exists():
        (tool / "runtime").unlink()
    linked = run(["cmd.exe", "/c", "mklink", "/J", tool / "runtime", package16 / "runtime"])
    check("migration-tool-runtime-junction", linked.returncode == 0,
          (linked.stdout + linked.stderr)[-800:])
    refused = run(["cmd.exe", "/c", tool / "Migrate.cmd", root, package16], env=clean_env())
    check("migrate-refuses-running-studio", refused.returncode != 0
          and "still running" in (refused.stdout + refused.stderr),
          {"rc": refused.returncode, "output": (refused.stdout + refused.stderr)[-1500:]})
    check("refused-migration-changed-nothing",
          read_json(root / "install.json").get("product_version") == OLD_PRODUCT
          and not (root / "staging" / "lifecycle-journal.json").exists()
          and not (root / "receipts" / ("migration-" + version16["build_id"] + ".json")).exists())
    stop_studio(root, studio)

    # 3. migrate; the shipped entry point defaults to the package it runs from
    migrated = run(["cmd.exe", "/c", tool / "Migrate.cmd", root, package16], env=clean_env())
    check("migrate-2.1.3-to-2.1.6", migrated.returncode == 0,
          (migrated.stdout + migrated.stderr)[-4000:])
    if migrated.returncode != 0:
        return finish(work, evidence)
    migrated_output = migrated.stdout
    check("migration-reported", '"action": "migrate"' in migrated_output
          and version16["build_id"] in migrated_output,
          migrated_output[-1500:])
    state16 = read_json(root / "install.json")
    check("migrated-install-metadata",
          state16.get("current") == version16["build_id"]
          and state16.get("build_id") == version16["build_id"]
          and state16.get("previous") == version13["build_id"]
          and state16.get("product_version") == NEW_PRODUCT,
          {key: state16.get(key) for key in
           ("current", "build_id", "previous", "product_version", "bundled_plugins")})
    check("migrated-root-version-json",
          (root / "version.json").read_bytes() == (package16 / "version.json").read_bytes())
    check("migrated-new-control-script",
          sha256_file(root / "bin" / "clapperboard.py") == new_control)
    check("migrated-updater-scripts",
          sha256_file(root / "install" / "Install.ps1")
          == sha256_file(package16 / "install" / "Install.ps1")
          and sha256_file(root / "update.cmd") == sha256_file(package16 / "update.cmd"))
    verified = run([root / "runtime" / "python" / "python.exe", "-Es", "-X", "utf8", "-B",
                    root / "bin" / "clapperboard.py", "verify"], cwd=root, env=clean_env())
    verify_report = {}
    try:
        verify_report = json.loads(verified.stdout)
    except ValueError:
        verify_report = {"raw": verified.stdout[-1500:]}
    check("migrated-verify-with-new-control", verified.returncode == 0
          and verify_report.get("ok") is True, verify_report)
    status = run([root / "runtime" / "python" / "python.exe", "-Es", "-X", "utf8", "-B",
                  root / "bin" / "clapperboard.py", "status", "--json"], env=clean_env())
    status_report = json.loads(status.stdout) if status.returncode == 0 else {}
    check("migrated-status", status_report.get("product_version") == NEW_PRODUCT
          and status_report.get("current") == version16["build_id"],
          {key: status_report.get(key) for key in ("product_version", "current", "previous")})
    check("migrated-both-plugins",
          all((root / "data" / "plugins" / plugin_id / "versions" / version /
               "manifest.json").is_file()
              for plugin_id, version in (("npr.illustration", "1.2.0"),
                                          ("blender.npr-scene", "0.4.0"))))
    registry = read_json(root / "data" / "plugins" / "state.json") if (
        root / "data" / "plugins" / "state.json").is_file() else {}
    registered = registry.get("plugins") or {}
    if isinstance(registered, dict):
        registered_ids = set(registered)
    else:
        registered_ids = {item.get("id") for item in registered if isinstance(item, dict)}
    check("plugin-registry-lists-both",
          {"npr.illustration", "blender.npr-scene"} <= registered_ids,
          sorted(registered_ids))
    check("migration-kept-data",
          marker.read_bytes() == marker_before and project.read_bytes() == project_before
          and user_plugin.read_bytes() == user_plugin_before)
    receipt_path = root / "receipts" / ("migration-" + version16["build_id"] + ".json")
    receipt = read_json(receipt_path) if receipt_path.is_file() else {}
    check("migration-receipt",
          receipt.get("schema") == "clapperboard-migration/1"
          and receipt.get("from", {}).get("build_id") == version13["build_id"]
          and receipt.get("to", {}).get("build_id") == version16["build_id"]
          and receipt.get("package", {}).get("manifest_sha256")
          == sha256_file(package16 / "MANIFEST.sha256")
          and receipt.get("data_kept") is True,
          {key: receipt.get(key) for key in ("schema", "from", "to", "data_kept")})
    backup_dir = root / "staging" / "migration-backup"
    backup = read_json(backup_dir / "backup.json") if (
        backup_dir / "backup.json").is_file() else {}
    check("migration-backup",
          backup.get("target") == version16["build_id"]
          and backup.get("files", {}).get("bin/clapperboard.py") == old_control
          and (backup_dir / "control" / "bin" / "clapperboard.py").read_bytes()
          == (package13 / "bin" / "clapperboard.py").read_bytes()
          and (backup_dir / "control" / "version.json").read_bytes()
          == (package13 / "version.json").read_bytes(),
          {"target": backup.get("target"), "files": sorted(backup.get("files") or {})})
    check("migration-journal-clean",
          not (root / "staging" / "lifecycle-journal.json").exists()
          and not list((root / "staging").glob("txn-*")))

    # 4. About after migration with the shipped 2.1.6 runtime and plugin manager
    studio16, record16, about16 = start_studio(root)
    try:
        plugins16 = http_json(str(record16["origin"]).rstrip("/") + "/api/plugins")
    finally:
        stop_studio(root, studio16)
    plugin_ids = json.dumps(plugins16)
    check("studio-2.1.6-about", str(about16.get("version")) == NEW_PRODUCT
          and about16.get("name") == "拍板",
          {"about": about16, "origin": record16.get("origin")})
    check("studio-2.1.6-plugins", "npr.illustration" in plugin_ids
          and "blender.npr-scene" in plugin_ids, plugins16)

    # 5. the deployed updater updates to a synthetic build and rolls back
    synthetic = make_synthetic_package(package16, work / "synthetic-package")
    evidence["synthetic"] = synthetic
    updated = run(["cmd.exe", "/c", root / "update.cmd", synthetic["dir"]], env=clean_env())
    check("new-updater-update-synthetic", updated.returncode == 0,
          (updated.stdout + updated.stderr)[-3000:])
    state_synth = read_json(root / "install.json")
    check("update-synthetic-state",
          state_synth.get("current") == synthetic["build_id"]
          and state_synth.get("previous") == version16["build_id"]
          and (root / "version.json").read_bytes()
          == (Path(synthetic["dir"]) / "version.json").read_bytes())
    verify_synth = run([root / "runtime" / "python" / "python.exe", "-Es", "-X", "utf8", "-B",
                        root / "bin" / "clapperboard.py", "verify"], env=clean_env())
    check("update-synthetic-verify", verify_synth.returncode == 0)
    rolled = run(["cmd.exe", "/c", root / "update.cmd", "--rollback"], env=clean_env())
    check("new-updater-rollback", rolled.returncode == 0,
          (rolled.stdout + rolled.stderr)[-3000:])
    state_rolled = read_json(root / "install.json")
    check("rollback-restored-2.1.6",
          state_rolled.get("current") == version16["build_id"]
          and (root / "version.json").read_bytes()
          == (package16 / "version.json").read_bytes())

    # 6. rollback the migration itself: restore the backed-up 2.1.3 control set
    rolled_migration = run(["cmd.exe", "/c", tool / "Migrate.cmd", root,
                            "--rollback-migration"], env=clean_env())
    check("rollback-migration", rolled_migration.returncode == 0,
          (rolled_migration.stdout + rolled_migration.stderr)[-3000:])
    if rolled_migration.returncode == 0:
        check("rollback-migration-restored-2.1.3-metadata",
              (root / "version.json").read_bytes()
              == (package13 / "version.json").read_bytes()
              and (root / "MANIFEST.sha256").read_bytes()
              == (package13 / "MANIFEST.sha256").read_bytes()
              and read_json(root / "install.json").get("product_version") == OLD_PRODUCT,
              {key: read_json(root / "install.json").get(key)
               for key in ("current", "product_version")})
        check("rollback-migration-restored-control",
              sha256_file(root / "bin" / "clapperboard.py") == old_control
              and sha256_file(root / "install" / "Install.ps1")
              == sha256_file(package13 / "install" / "Install.ps1"))
        old_verify = run([root / "runtime" / "python" / "python.exe", "-Es", "-X", "utf8",
                          "-B", root / "bin" / "clapperboard.py", "verify"],
                         env=clean_env())
        check("rollback-migration-old-control-verifies", old_verify.returncode == 0,
              (old_verify.stdout + old_verify.stderr)[-1500:])
        check("rollback-migration-kept-data",
              marker.read_bytes() == marker_before and project.read_bytes() == project_before
              and user_plugin.read_bytes() == user_plugin_before
              and (root / "data" / "plugins" / "npr.illustration" / "versions" / "1.2.0" /
                   "manifest.json").is_file())
        rollback_receipt = root / "receipts" / ("rollback-migration-" +
                                                version13["build_id"] + ".json")
        check("rollback-migration-receipt", rollback_receipt.is_file()
              and read_json(rollback_receipt).get("action") == "migrate-rollback")
        # Re-migrating after the rollback must work again.
        again = run(["cmd.exe", "/c", tool / "Migrate.cmd", root, package16], env=clean_env())
        check("re-migrate-after-rollback", again.returncode == 0,
              (again.stdout + again.stderr)[-3000:])
        check("re-migrated-state",
              read_json(root / "install.json").get("current") == version16["build_id"]
              and sha256_file(root / "bin" / "clapperboard.py") == new_control)

    return finish(work, evidence)


def finish(work: Path, evidence: dict) -> int:
    failures = [check for check in evidence["checks"] if not check["ok"]]
    evidence["result"] = "PASS" if not failures else "FAIL"
    evidence["failed"] = [check["check"] for check in failures]
    evidence["at"] = evidence.get("at") or utc_now()
    path = work / "migration-probe-evidence.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"result": evidence["result"], "checks": len(evidence["checks"]),
                      "failed": evidence["failed"], "evidence": str(path)},
                     ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
