"""LS5 Control Center: lightweight, read-only-first operational overview & CLI."""

from __future__ import annotations

import argparse
from collections import deque
import ctypes
import json
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
from typing import Any

import release_env
READ_ONLY_ACTIONS = frozenset({"overview", "services", "logs", "resources", "versions"})
MUTATING_ACTIONS = frozenset({"start", "stop", "restart", "resume_schedule", "enqueue", "switch_live"})

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:voai|openai|anthropic|gemini|hf|github|api|access|secret|auth)[_-]?(?:key|token|secret|password)\s*[=:]\s*)[^\s\"',;]+"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,})\b"), "[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\"',;<>|]+"), "[REDACTED_PATH]"),
    (re.compile(r"(?<!\w)/(?:Users|home|var|etc|tmp|mnt|workspace)/[^\s\"',;<>|]+"), "[REDACTED_PATH]"),
)


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _check_port(host: str, port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def service_registry(*, probe_ports: bool = False) -> list[dict[str, Any]]:
    """Return canonical LS5 service definitions without mutating any service."""
    services = [
        {
            "id": "studio",
            "name": "LS5 Studio",
            "kind": "core_http",
            "host": "127.0.0.1",
            "port": 18656,
            "entrypoint": "development/Start-HostAdmission.ps1",
            "optional": False,
        },
        {
            "id": "comfy_flux",
            "name": "ComfyUI Flux3 Quality",
            "kind": "comfy_image",
            "host": "127.0.0.1",
            "port": 18717,
            "version": "0.45.0",
            "optional": True,
        },
        {
            "id": "comfy_h3",
            "name": "ComfyUI H3 Flex Quality",
            "kind": "comfy_video",
            "host": "127.0.0.1",
            "port": 18718,
            "version": "0.46.0",
            "optional": True,
        },
        {
            "id": "prompt_opt_venv",
            "name": "Prompt Optimization Toolchain (DSPy/GEPA/lm-eval)",
            "kind": "offline_tool",
            "path": str(release_env.tools("ls5-prompt-opt-venv")),
            "optional": True,
        },
        {
            "id": "heretic_venv",
            "name": "Heretic Model Behavior Toolchain (AGPL-3.0 Isolated)",
            "kind": "offline_tool",
            "path": str(release_env.tools("ls5-heretic-venv")),
            "optional": True,
        },
    ]
    for svc in services:
        if "port" in svc:
            svc["listening"] = _check_port(svc["host"], svc["port"]) if probe_ports else None
        if "path" in svc:
            svc["installed"] = Path(svc["path"]).exists()
    return services


def _is_studio_process(proc: dict[str, Any]) -> bool:
    cmd = str(proc.get("cmdline") or "").lower()
    name = str(proc.get("name") or "").lower()
    return (
        "studio.py" in cmd
        or "start-hostadmission.ps1" in cmd
        or ("studio" in name and "python" in cmd)
    )


def classify_studio_processes(processes: list[dict[str, Any]]) -> dict[str, Any]:
    """Group Studio processes by parent-child lineage so venv shims are 1 writer tree."""
    studio_procs = [p for p in processes if _is_studio_process(p)]
    pids = {int(p["pid"]) for p in studio_procs if p.get("pid") is not None}
    roots: list[dict[str, Any]] = []
    children: list[dict[str, Any]] = []
    for proc in studio_procs:
        ppid = proc.get("ppid")
        if ppid is not None and int(ppid) in pids and int(ppid) != int(proc["pid"]):
            children.append(proc)
        else:
            roots.append(proc)
    return {
        "process_count": len(studio_procs),
        "writer_tree_count": len(roots),
        "duplicate_writers": len(roots) > 1,
        "roots": [{"pid": p.get("pid"), "ppid": p.get("ppid"), "name": p.get("name")} for p in roots],
        "shim_children": [{"pid": p.get("pid"), "ppid": p.get("ppid"), "name": p.get("name")} for p in children],
    }


def _list_windows_processes() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
        "ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            return []
        raw = json.loads(completed.stdout)
        items = raw if isinstance(raw, list) else [raw]
        return [
            {
                "pid": item.get("ProcessId"),
                "ppid": item.get("ParentProcessId"),
                "name": item.get("Name"),
                "cmdline": item.get("CommandLine") or "",
            }
            for item in items
            if isinstance(item, dict)
        ]
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []


def read_resources(disk_root: Path | str | None = None) -> dict[str, Any]:
    """Read RAM, disk, and GPU status with graceful fallback."""
    ram: dict[str, Any] = {"available": False}
    if sys.platform == "win32":
        try:
            mem = _MemoryStatusEx()
            mem.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                ram = {
                    "available": True,
                    "total_mib": round(mem.ullTotalPhys / (1024 * 1024)),
                    "avail_mib": round(mem.ullAvailPhys / (1024 * 1024)),
                    "load_percent": int(mem.dwMemoryLoad),
                }
        except OSError:
            pass

    disk: dict[str, Any] = {"available": False}
    try:
        anchor = Path(disk_root) if disk_root else release_env.root()
        target = anchor if anchor.exists() else Path(anchor.anchor or ".")
        usage = shutil.disk_usage(target)
        disk = {
            "available": True,
            "path": str(target),
            "total_gib": round(usage.total / (1024**3), 2),
            "free_gib": round(usage.free / (1024**3), 2),
        }
    except OSError:
        pass

    gpu: dict[str, Any] = {"available": False}
    try:
        smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
        )
        if smi.returncode == 0 and smi.stdout.strip():
            parts = [p.strip() for p in smi.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 4:
                gpu = {
                    "available": True,
                    "name": parts[0],
                    "vram_used_mib": int(parts[1]),
                    "vram_total_mib": int(parts[2]),
                    "util_percent": int(parts[3]),
                }
    except (OSError, ValueError, subprocess.SubprocessError):
        pass

    return {"ram": ram, "disk": disk, "gpu": gpu}


def redact_secrets(text: str) -> tuple[str, int]:
    """Redact API keys, bearer tokens, and passwords from log text."""
    redacted_count = 0
    out = text
    for pattern, replacement in _SECRET_PATTERNS:
        out, n = pattern.subn(replacement, out)
        redacted_count += n
    return out, redacted_count


ALLOWED_LOG_IDS: dict[str, str] = {
    "studio": "studio.log",
    "host_admission": "host-admission.log",
    "auto_producer": "auto-producer.log",
}


def read_service_log_by_id(data_dir: Path, log_id: str, *, max_lines: int = 80, max_bytes: int = 32768) -> dict[str, Any]:
    """Read bounded tail of an allowlisted log ID inside data_dir without exposing host filesystem paths."""
    filename = ALLOWED_LOG_IDS.get(log_id)
    if filename is None:
        raise ValueError(f"Unknown log_id: {log_id}")
    res = read_service_log(data_dir / filename, max_lines=max_lines, max_bytes=max_bytes)
    res.pop("path", None)
    if isinstance(res.get("error"), str):
        cleaned_err, extra = redact_secrets(res["error"])
        res["error"] = cleaned_err
        res["redacted_count"] = int(res.get("redacted_count", 0)) + extra
    return {"log_id": log_id, **res}


def read_service_log(log_path: Path, *, max_lines: int = 80, max_bytes: int = 32768) -> dict[str, Any]:
    """Read bounded tail of a log file with secret redaction."""
    if not log_path.exists() or not log_path.is_file():
        return {"path": str(log_path), "exists": False, "lines": [], "redacted_count": 0}
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read().decode("utf-8", errors="replace")
        tail_lines = list(deque(raw.splitlines(), maxlen=max(1, max_lines)))
        cleaned_lines: list[str] = []
        total_redacted = 0
        for line in tail_lines:
            cleaned, count = redact_secrets(line)
            cleaned_lines.append(cleaned)
            total_redacted += count
        return {
            "path": str(log_path),
            "exists": True,
            "size_bytes": size,
            "truncated": size > max_bytes,
            "lines": cleaned_lines,
            "redacted_count": total_redacted,
        }
    except OSError as exc:
        return {"path": str(log_path), "exists": True, "error": str(exc), "lines": [], "redacted_count": 0}


def read_versions(repo_root: Path, data_dir: Path | None = None) -> dict[str, Any]:
    """Collect read-only runtime, repo, and startup metadata."""
    startup_info: dict[str, Any] = {"present": False}
    if data_dir is not None:
        startup_file = data_dir / "host-startup.json"
        if startup_file.exists():
            try:
                data = json.loads(startup_file.read_text(encoding="utf-8"))
                startup_info = {
                    "present": True,
                    "schema": data.get("schema") or data.get("version"),
                    "host": data.get("host"),
                    "port": data.get("port"),
                }
            except (OSError, json.JSONDecodeError):
                startup_info = {"present": True, "parse_error": True}

    return {
        "python": sys.version.split()[0],
        "repo_root": str(repo_root),
        "repo_exists": repo_root.exists(),
        "data_dir": str(data_dir) if data_dir else None,
        "data_dir_exists": bool(data_dir and data_dir.exists()),
        "host_startup": startup_info,
    }


def _read_queue_summary_ro(data_dir: Path | None) -> dict[str, Any]:
    if data_dir is None:
        return {"available": False, "reason": "no_data_dir"}
    db_path = data_dir / "receipts.sqlite3"
    if not db_path.exists():
        return {"available": False, "reason": "missing_db"}
    uri = f"file:{db_path.as_posix()}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=1.0) as conn:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            counts: dict[str, int] = {}
            for tbl in ("story_queue_items", "story_queue_held_revisions_v1", "receipts"):
                if tbl in tables:
                    counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            return {"available": True, "read_only": True, "counts": counts}
    except sqlite3.Error as exc:
        return {"available": False, "reason": str(exc)}


def validate_control_action(action: str, *, authorized: bool = False) -> dict[str, Any]:
    """Enforce read-only-by-default guardrails on Control Center actions."""
    norm = (action or "").strip().lower()
    if norm in READ_ONLY_ACTIONS:
        return {"allowed": True, "action": norm, "mutating": False}
    if norm in MUTATING_ACTIONS:
        if authorized:
            return {"allowed": True, "action": norm, "mutating": True}
        return {
            "allowed": False,
            "action": norm,
            "mutating": True,
            "reason_code": "AUTHORIZATION_REQUIRED",
            "message": f"Action '{norm}' mutates host state and requires explicit authorization.",
        }
    return {
        "allowed": False,
        "action": norm,
        "reason_code": "UNKNOWN_ACTION",
        "message": f"Unknown control center action '{norm}'.",
    }


def build_overview(
    repo_root: Path,
    data_dir: Path | None = None,
    *,
    processes: list[dict[str, Any]] | None = None,
    probe_ports: bool = False,
) -> dict[str, Any]:
    """Assemble full read-only Control Center snapshot without mutating formal state."""
    proc_list = processes if processes is not None else _list_windows_processes()
    proc_summary = classify_studio_processes(proc_list)
    versions = read_versions(repo_root, data_dir)
    queue_summary = _read_queue_summary_ro(data_dir)
    degraded = (not versions["repo_exists"]) or (data_dir is not None and not versions["data_dir_exists"])
    return {
        "status": "degraded" if degraded else "ok",
        "read_only": True,
        "scheduled_tasks": {"paused_by_policy": True},
        "services": service_registry(probe_ports=probe_ports),
        "processes": proc_summary,
        "resources": read_resources(repo_root if repo_root.exists() else Path(".")),
        "versions": versions,
        "queue_summary": queue_summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Control Center (read-only CLI)")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--action", default="overview")
    parser.add_argument("--log-path", type=Path, default=None)
    parser.add_argument("--probe-ports", action="store_true")
    parser.add_argument("--authorized", action="store_true")
    args = parser.parse_args(argv)

    gate = validate_control_action(args.action, authorized=args.authorized)
    if not gate["allowed"]:
        print(json.dumps(gate, ensure_ascii=False, indent=2))
        return 2

    if gate["action"] == "services":
        payload: Any = {"services": service_registry(probe_ports=args.probe_ports)}
    elif gate["action"] == "resources":
        payload = read_resources(args.repo_root)
    elif gate["action"] == "versions":
        payload = read_versions(args.repo_root, args.data_dir)
    elif gate["action"] == "logs":
        if args.log_path is None:
            payload = {"error": "--log-path is required for logs action"}
        else:
            payload = read_service_log(args.log_path)
    else:
        payload = build_overview(args.repo_root, args.data_dir, probe_ports=args.probe_ports)

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
