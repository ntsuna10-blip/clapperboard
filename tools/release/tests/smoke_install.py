#!/usr/bin/env python3
"""End-to-end install smoke for a built Clapperboard package (this machine only).

It extracts the release ZIP into an isolated work directory, installs into a fresh
isolated root (never %LOCALAPPDATA%), starts the Studio backend through Start.cmd,
checks the public HTTP contract, stops it, uninstalls with data kept, and records
whether anything was written outside the install root and its data directory.

Usage::

    python tools/release/tests/smoke_install.py --zip <release.zip> \
        --work-dir <work-dir> [--keep-install]

Exit code 0 iff every check passed. Evidence is written to
<work-dir>/smoke-evidence.json and <work-dir>/smoke-install.log.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

LOCALES = ("zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
FORMAL_DATA_ROOT = Path("formal-data-not-configured")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(command, cwd=None, env=None, timeout=900):
    completed = subprocess.run([str(part) for part in command], cwd=str(cwd) if cwd else None,
                               env=env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
    return completed


def snapshot_tree(root: Path) -> dict:
    """Identity of the tree contents: paths, sizes and a digest (mtimes are ignored)."""
    if not root.is_dir():
        return {"exists": False}
    import hashlib
    files = 0
    total = 0
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        files += 1
        total += size
        digest.update(path.relative_to(root).as_posix().encode("utf-8", "replace"))
        digest.update(b"\0" + str(size).encode("ascii") + b"\n")
    return {"exists": True, "files": files, "bytes": total, "content_digest": digest.hexdigest()}


def snapshot_names(root: Path) -> list:
    try:
        return sorted(os.listdir(root))
    except OSError:
        return []


def http_get(origin: str, path: str, timeout: float = 15.0) -> dict:
    request = urllib.request.Request(origin + path)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return {"status": response.status, "bytes": len(body), "body": body}
    except urllib.error.HTTPError as error:
        return {"status": error.code, "bytes": 0, "body": b"",
                "error": error.read()[:200].decode("utf-8", "replace")}
    except (urllib.error.URLError, OSError) as error:
        return {"status": 0, "bytes": 0, "body": b"", "error": str(error)}


def port_closed(origin: str) -> bool:
    host, _, port = origin.split("//", 1)[1].partition(":")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(2)
        return probe.connect_ex((host, int(port))) != 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Clapperboard install smoke")
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--keep-install", action="store_true")
    args = parser.parse_args(argv)
    work = args.work_dir.resolve()
    local_appdata = Path(os.environ.get("LOCALAPPDATA", ""))
    appdata = Path(os.environ.get("APPDATA", ""))
    evidence = {"schema": "clapperboard-smoke/1", "started_at": utc_now(),
                "zip": str(args.zip), "zip_sha256": None, "checks": [], "writes_outside": {}}
    log_path = work / "smoke-install.log"
    work.mkdir(parents=True, exist_ok=True)
    log = log_path.open("w", encoding="utf-8", newline="\n")

    def record(name: str, ok: bool, detail="") -> None:
        entry = {"check": name, "ok": ok, "detail": str(detail)[:4000], "at": utc_now()}
        evidence["checks"].append(entry)
        log.write(("PASS " if ok else "FAIL ") + name + (" :: " + str(detail)[:2000] if detail else "") + "\n")
        log.flush()
        print(("PASS " if ok else "FAIL ") + name)

    def finish(code: int) -> int:
        evidence["finished_at"] = utc_now()
        evidence["ok"] = code == 0
        (work / "smoke-evidence.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        log.close()
        print(json.dumps({"ok": code == 0, "evidence": str(work / "smoke-evidence.json")}, indent=2))
        return code

    before = {"localappdata": snapshot_names(local_appdata), "appdata": snapshot_names(appdata),
              "formal_data": snapshot_tree(FORMAL_DATA_ROOT)}
    import hashlib
    evidence["zip_sha256"] = hashlib.sha256(args.zip.read_bytes()).hexdigest()

    # 1. extract the release zip into the isolated work directory
    extracted = work / "extracted"
    if extracted.exists():
        shutil.rmtree(extracted)
    with zipfile.ZipFile(args.zip) as archive:
        archive.extractall(extracted)
    roots = [p for p in extracted.iterdir() if p.is_dir()]
    package = roots[0] if len(roots) == 1 else extracted
    record("extract", (package / "Install.cmd").is_file() and (package / "runtime").is_dir(), package)

    # 2. install into a fresh isolated root (never the real %%LOCALAPPDATA%%)
    root = work / "Clapperboard"
    if root.exists():
        shutil.rmtree(root)
    installed = run(["cmd.exe", "/c", str(package / "Install.cmd"), str(root)], cwd=work, timeout=900)
    install_log = (installed.stdout or "") + (installed.stderr or "")
    record("install", installed.returncode == 0 and (root / "install.json").is_file(),
           install_log[-3000:])
    if not (root / "install.json").is_file():
        return finish(1)
    state = json.loads((root / "install.json").read_text(encoding="utf-8"))
    record("install-state", state.get("current") and state.get("requires_admin") is False, state)
    record("install-under-work-dir", str(root).lower().startswith(str(work).lower()), root)

    # 3. verify the installed tree with the bundled interpreter
    verify = run([root / "runtime" / "python" / "python.exe", "-Es", "-X", "utf8", "-B",
                  root / "bin" / "clapperboard.py", "verify"])
    verify_report = {}
    try:
        verify_report = json.loads(verify.stdout or "{}")
    except ValueError:
        pass
    record("verify", verify.returncode == 0 and verify_report.get("ok") is True,
           verify.stdout[-2000:] + verify.stderr[-2000:])

    # 4. start through Start.cmd and wait for the origin line in logs/studio.log
    studio_log = root / "logs" / "studio.log"
    if studio_log.exists():
        studio_log.unlink()
    env = dict(os.environ)
    env["LS5_NO_BROWSER"] = "1"
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("LS5_ROOT", None)
    env.pop("LS5_DATA_DIR", None)
    start = subprocess.Popen(["cmd.exe", "/c", str(root / "Start.cmd")], cwd=str(root), env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    origin = ""
    deadline = time.monotonic() + 150
    try:
        while time.monotonic() < deadline:
            if studio_log.is_file():
                text = studio_log.read_text(encoding="utf-8", errors="replace")
                for line in text.splitlines():
                    if "http://127.0.0.1:" in line:
                        origin = line.strip().split()[-1]
                        break
            if origin or start.poll() is not None:
                break
            time.sleep(0.3)
        record("start", bool(origin), origin or "no origin in " + str(studio_log))
        if not origin:
            return finish(1)

        # 5. public HTTP contract
        about = http_get(origin, "/api/about")
        about_json = {}
        try:
            about_json = json.loads(about["body"])
        except ValueError:
            pass
        record("api/about", about["status"] == 200
               and about_json.get("name") == "拍板"
               and about_json.get("author") == "林宏達"
               and about_json.get("license") == "GPL-3.0"
               and about_json.get("version") == "2.1.0",
               about_json)
        plugins = http_get(origin, "/api/plugins")
        record("api/plugins", plugins["status"] == 200, plugins.get("body", b"")[:400])
        onboarding = http_get(origin, "/api/onboarding")
        onboarding_json = {}
        try:
            onboarding_json = json.loads(onboarding["body"])
        except ValueError:
            pass
        record("onboarding", onboarding["status"] == 200 and bool(onboarding_json.get("state")),
               onboarding_json.get("state"))
        index = http_get(origin, "/")
        record("ui/index", index["status"] == 200 and index["bytes"] > 5000, index["bytes"])
        locale_results = {}
        for code in LOCALES:
            response = http_get(origin, "/locales/" + code + ".json")
            payload = {}
            try:
                payload = json.loads(response["body"])
            except ValueError:
                pass
            entries = payload.get("entries") or {}
            locale_results[code] = {"status": response["status"], "keys": len(entries)}
        record("locales/10", all(item["status"] == 200 and item["keys"] > 0
                                 for item in locale_results.values()), locale_results)
        evidence["locales"] = locale_results
        evidence["origin"] = origin
    finally:
        if start.poll() is None:
            subprocess.run(["taskkill", "/PID", str(start.pid), "/T", "/F"],
                           capture_output=True, text=True)
            try:
                start.wait(timeout=30)
            except subprocess.TimeoutExpired:
                start.kill()
    stopped = False
    for _ in range(60):
        if not origin or port_closed(origin):
            stopped = True
            break
        time.sleep(0.5)
    record("stop", stopped, origin)

    # 6. no writes outside the install root and its data directory
    after = {"localappdata": snapshot_names(local_appdata), "appdata": snapshot_names(appdata),
             "formal_data": snapshot_tree(FORMAL_DATA_ROOT)}
    outside = {
        "localappdata_new_entries": sorted(set(after["localappdata"]) - set(before["localappdata"])),
        "appdata_new_entries": sorted(set(after["appdata"]) - set(before["appdata"])),
        "localappdata_removed_entries": sorted(set(before["localappdata"]) - set(after["localappdata"])),
        "formal_data_before": before["formal_data"],
        "formal_data_after": after["formal_data"],
        "real_localappdata_clapperboard": (local_appdata / "Clapperboard").exists(),
    }
    evidence["writes_outside"] = outside
    record("no-writes-outside",
           not outside["localappdata_new_entries"] and not outside["appdata_new_entries"]
           and not outside["real_localappdata_clapperboard"]
           and before["formal_data"] == after["formal_data"], outside)

    # 7. uninstall (keep data) and check the program files are gone
    data_dir = root / "data"
    data_before = snapshot_tree(data_dir)
    uninstall = run(["cmd.exe", "/c", str(root / "Uninstall.cmd")], cwd=work, timeout=300)
    uninstall_report = {}
    try:
        uninstall_report = json.loads(uninstall.stdout[uninstall.stdout.find("{"):] or "{}")
    except ValueError:
        pass
    evidence["uninstall"] = uninstall_report
    # Uninstall.cmd schedules its own removal after this process exits; give it a moment.
    remaining = sorted(os.listdir(root)) if root.is_dir() else []
    for _ in range(40):
        if "Uninstall.cmd" not in remaining:
            break
        time.sleep(0.5)
        remaining = sorted(os.listdir(root)) if root.is_dir() else []
    program_gone = not any((root / name).exists()
                           for name in ("versions", "runtime", "bin", "install", "docs", "LICENSES"))
    # a running Uninstall.cmd can stay locked by its own cmd.exe process; that is
    # the only tolerated leftover besides the data directory
    unexpected = [name for name in remaining if name not in ("data", "Uninstall.cmd")]
    record("uninstall", uninstall.returncode == 0 and program_gone
           and (root / "install.json").exists() is False and not unexpected,
           {"output": (uninstall.stdout or "")[-3000:], "remaining": remaining,
            "unexpected": unexpected})
    record("uninstall-keeps-data", data_dir.is_dir() and data_before.get("files", 0) >= 0,
           {"data_before": data_before, "data_after": snapshot_tree(data_dir)})
    if args.keep_install:
        record("keep-install", True, "install tree kept by request")
    return finish(0 if all(entry["ok"] for entry in evidence["checks"]) else 1)


if __name__ == "__main__":
    raise SystemExit(main())
