"""Prepare or start a separate, local-only ComfyUI instance for LS4 trials."""
import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
from stat import S_ISDIR, S_ISREG
import subprocess
from time import monotonic, sleep, time
from uuid import uuid4

from comfy_reconcile import ComfyReadback
from episode_library import plain_entry
from gpu_guard import GPUResourceGuard, quiet_hours, read_gpu
from host_admission import admission_enabled, configured_host, prompt_headers


VERSION = "0.45.0"
DATA = Path(os.environ.get("LS5_COMFY_SESSION_ROOT") or Path(__file__).resolve().parents[1] / "data").resolve()
FOLDERS = ("input", "output", "temp", "user")
MODEL_FOLDERS = (
    "diffusion_models", "text_encoders", "vae", "latent_upscale_models", "clip_vision", "background_removal", "loras",
)


def plan(source, models, session, port, *, version=VERSION):
    if not 1024 <= port <= 65535 or session.parent != DATA:
        raise ValueError("Expected an isolated direct child of LS4 data and a non-privileged port")
    if any(not path.is_absolute() or any(plain_entry(folder, S_ISDIR) is None for folder in (path, *path.parents))
           for path in (source, models, DATA)):
        raise ValueError("Expected absolute paths through ordinary source, models and LS4 data folders")
    files = {
        "main": source / "main.py", "python": source / ".venv" / "Scripts" / "python.exe",
        "version": source / "comfyui_version.py", "cli": source / "comfy" / "cli_args.py",
    }
    if any(plain_entry(path, S_ISREG) is None for path in files.values()):
        raise ValueError("Local runtime files are missing or unsafe")
    if version not in (VERSION, "0.46.0") or '__version__ = "' + version + '"' not in files["version"].read_text(encoding="utf-8"):
        raise ValueError("Installed source is outside the verified ComfyUI version")
    config = session / "model-paths.yaml"
    model_paths = {"base_path": models.as_posix()}
    for name in MODEL_FOLDERS:
        if plain_entry(models / name, S_ISDIR) is not None:
            model_paths[name] = name
    if not {"diffusion_models", "text_encoders", "vae"} <= model_paths.keys():
        raise ValueError("Required model categories are not available")
    options = [
        str(files["main"]), "--listen", "127.0.0.1", "--port", str(port), "--base-directory", str(session),
        "--input-directory", str(session / "input"), "--output-directory", str(session / "output"),
        "--temp-directory", str(session / "temp"), "--user-directory", str(session / "user"),
        "--extra-model-paths-config", str(config), "--database-url", "sqlite:///" + (session / "comfy.sqlite3").as_posix(),
        "--disable-auto-launch", "--disable-assets", "--disable-all-custom-nodes", "--offline",
        "--vram-headroom", "1.0",
    ]
    return {
        "version": version, "command": [str(files["python"]), *options], "cwd": str(source), "port": port,
        "source_sha256": {name: sha256(files[name].read_bytes()).hexdigest() for name in ("main", "version", "cli")},
        "model_paths": {"ls4": model_paths}, "config": str(config), "session": str(session),
    }


def write_new(path, body):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(body, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def prepare(info):
    folder = Path(info["session"])
    folder.mkdir(exist_ok=False)
    for name in FOLDERS:
        (folder / name).mkdir()
    write_new(Path(info["config"]), info["model_paths"])
    write_new(folder / "launch-plan.json", info)


def verify_ready(connection, info):
    if admission_enabled():
        prompt_headers(connection)
    stats = ComfyReadback.get(connection, "/system_stats")
    expected = info["command"][1:]
    system = stats.get("system", {})
    if system.get("comfyui_version") != info["version"] or system.get("argv") != expected:
        return "SERVICE_IDENTITY_MISMATCH"
    if not any(device.get("type") == "cuda" for device in stats.get("devices", ())):
        return "CUDA_NOT_AVAILABLE"
    queue = ComfyReadback.get(connection, "/queue")
    if queue.get("queue_running") != [] or queue.get("queue_pending") != []:
        return "PROVIDER_QUEUE_BUSY_OR_UNAVAILABLE"
    return "READY"


def creation_date(pid):
    """Format native process creation time like existing WMI launch receipts."""
    if type(pid) is not int or pid <= 0 or os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    from datetime import datetime, timedelta, timezone

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            return None
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        local = (datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)).astimezone()
        offset = int(local.utcoffset().total_seconds() // 60)
        return local.strftime("%Y%m%d%H%M%S.%f") + f"{offset:+04d}"
    finally:
        kernel.CloseHandle(handle)


def validate_prepared(info):
    folder = Path(info["session"])
    config = Path(info["config"])
    if (any(plain_entry(path, S_ISDIR) is None for path in (folder, *(folder / name for name in FOLDERS)))
            or json.loads((folder / "launch-plan.json").read_bytes()) != info
            or plain_entry(config, S_ISREG) is None or json.loads(config.read_bytes()) != info["model_paths"]):
        raise ValueError("Prepared session or runtime no longer matches its plan")


class ProviderStartupWaiting(ValueError):
    pass


@contextmanager
def provider_startup():
    host = configured_host()
    if host is None:
        yield None
        return
    from receipts import Receipts

    root = host.path.parent / "provider-startup"
    guard = GPUResourceGuard(Receipts.open(root).db_uri, host=host)
    operation = str(uuid4())
    host.wait_for_telemetry()
    reason = guard.admit(operation, operation, 1, 180)
    if reason != "CLAIMED":
        raise ProviderStartupWaiting(reason)
    state = {"spawned": False, "terminal": None}
    try:
        yield state
    finally:
        if state["terminal"] or not state["spawned"]:
            guard.resolve_terminal(operation, operation, state["terminal"] or "FAILED")


def start(info, *, deadline_seconds=45, startup=None):
    if startup is not None or not admission_enabled():
        return start_with_reservation(info, deadline_seconds, startup)
    with provider_startup() as reserved:
        return start_with_reservation(info, deadline_seconds, reserved)


def start_with_reservation(info, deadline_seconds, startup):
    if quiet_hours(time(), deadline_seconds):
        raise ValueError("Comfy GPU startup must fit inside the LS4 daytime window")
    validate_prepared(info)
    if read_gpu() is None:
        raise ValueError("Local GPU measurement unavailable")
    folder = Path(info["session"])
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as check:
        check.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        check.bind(("127.0.0.1", info["port"]))
    log_path = folder / "provider.log"
    with log_path.open("xb") as log:
        if quiet_hours(time(), deadline_seconds):
            raise ValueError("Comfy GPU startup window changed")
        command = info["command"]
        if configured_host() is not None:
            launcher = Path(__file__).with_name("managed_comfy.py")
            command = [command[0], *command[1:command.index(str(Path(info["cwd"]) / "main.py"))],
                       str(launcher), *command[command.index(str(Path(info["cwd"]) / "main.py")):]]
        child = subprocess.Popen(command, cwd=info["cwd"], stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
    if startup is not None:
        startup["spawned"] = True
    launched = {"pid": child.pid, "port": info["port"], "log": str(log_path),
                "creation_date": creation_date(child.pid)}
    write_new(folder / "process.json", launched)
    status = "STARTUP_UNCONFIRMED"
    end = monotonic() + deadline_seconds
    while monotonic() < end:
        if child.poll() is not None:
            status = "PROCESS_EXITED"
            break
        try:
            with closing(HTTPConnection("127.0.0.1", info["port"], timeout=2)) as connection:
                status = verify_ready(connection, info)
            if status == "READY" and launched["creation_date"] is None:
                status = "PROCESS_IDENTITY_UNCONFIRMED"
            break
        except (HTTPException, OSError, ValueError, TypeError):
            sleep(1)
    result = {**launched, "status": status, "exit_code": child.poll(), "submitted_jobs": 0}
    write_new(folder / "readiness.json", result)
    if startup is not None:
        if status == "READY":
            startup["terminal"] = "COMPLETED"
        elif child.poll() is not None:
            startup["terminal"] = "FAILED"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "start"))
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--version", choices=(VERSION, "0.46.0"), default=VERSION)
    args = parser.parse_args()
    try:
        info = plan(args.source, args.models, args.session, args.port, version=args.version)
        if args.action == "prepare":
            prepare(info)
            result = {"status": "PREPARED", "plan": str(args.session / "launch-plan.json")}
        else:
            result = start(info)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))
    if result["status"] not in {"PREPARED", "READY"}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
