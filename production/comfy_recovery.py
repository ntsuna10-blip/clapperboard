"""Reclaim an isolated LS5 Comfy instance between original GPU operations."""
from contextlib import closing
import json
from http.client import HTTPConnection
from pathlib import Path
import socket
import sqlite3
from stat import S_ISDIR, S_ISREG
import subprocess
from time import sleep, time

from development.local_comfy_trial import (
    DATA, ProviderStartupWaiting, creation_date, plan, provider_startup, start, validate_prepared, write_new,
)
from development.pika_h3_runtime import free_ram
from development.run_reference_batch import release_models
from episode_animatic import bounded_read
from episode_library import plain_entry
from gpu_guard import quiet_hours, read_gpu
from host_admission import DRAIN_ENDPOINT, admission_enabled, prompt_headers


def shortage(threshold, minimum_ram):
    reading = read_gpu()
    if reading is None:
        return "GPU_UNKNOWN"
    if minimum_ram and free_ram() < minimum_ram:
        return "RAM_LIMIT"
    return "VRAM_LIMIT" if reading.free_mib < threshold else None


def owned_runtime(launch):
    session = Path(launch["session"])
    return (session.parent == DATA and session.name.startswith("ls5-")
            and launch["port"] in {18717, 18718} and plain_entry(session, S_ISDIR) is not None)


def restart_blocker(folder, operation):
    evidence = folder / f"release-{operation}"
    if not (evidence / "restart-intent.json").is_file():
        return None
    result = evidence / "restart-result.json"
    if not result.is_file():
        return "RESTART_NEEDS_RECONCILIATION"
    status = json.loads(bounded_read(result, 16_000))["status"]
    return status if status != "READY" else None


def release_idle(store, launch, process, evidence, operation, threshold, minimum_ram):
    evidence.mkdir(exist_ok=True)
    if (evidence / "model-release-intent.json").exists():
        return
    reply = release_models(store, launch, process, evidence, [operation])
    if reply.get("status") == "ACCEPTED":
        for _ in range(3):
            if shortage(threshold, minimum_ram) is None:
                break
            sleep(1)


def restore_headroom(store, launch, process, folder, operation, threshold, *, minimum_ram=0, peer=None):
    reason = shortage(threshold, minimum_ram)
    if reason in {None, "GPU_UNKNOWN"} or not owned_runtime(launch):
        return reason
    evidence = folder / f"release-{operation}"
    release_idle(store, launch, process, evidence, operation, threshold, minimum_ram)
    reason = shortage(threshold, minimum_ram)
    if reason not in {None, "GPU_UNKNOWN"} and peer is not None and owned_runtime(peer):
        try:
            peer_process = json.loads(bounded_read(Path(peer["session"]) / "process.json", 24_000))
            release_idle(store, peer, peer_process, evidence / "idle-peer", operation, threshold, minimum_ram)
        except (FileNotFoundError, ConnectionRefusedError):
            return reason
        reason = shortage(threshold, minimum_ram)
    return reason


def process_departed(process):
    import pywintypes
    import win32api
    import win32con
    import win32event
    from winerror import ERROR_INVALID_PARAMETER

    pid = process.get("pid")
    birth = process.get("creation_date")
    if type(pid) is not int or pid <= 0 or not birth:
        return False
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except pywintypes.error as error:
        return error.winerror == ERROR_INVALID_PARAMETER
    try:
        status = win32event.WaitForSingleObject(handle, 0)
        if status == win32event.WAIT_OBJECT_0:
            return True
        if status == win32event.WAIT_TIMEOUT:
            current = creation_date(pid)
            return current is not None and current != birth
        return False
    except pywintypes.error:
        return False
    finally:
        handle.Close()


def drain_peer(launch):
    if not admission_enabled() or not owned_runtime(launch):
        return "OTHER_COMFY_NOT_OWNED"
    process = json.loads(bounded_read(Path(launch["session"]) / "process.json", 24_000))
    if process_departed(process):
        return None
    if creation_date(process["pid"]) != process["creation_date"] or process.get("port") != launch["port"]:
        return "OTHER_COMFY_IDENTITY_UNKNOWN"
    try:
        with closing(HTTPConnection("127.0.0.1", launch["port"], timeout=3)) as conn:
            headers = prompt_headers(conn)
            conn.request("POST", DRAIN_ENDPOINT, headers=headers)
            with conn.getresponse() as reply:
                if reply.status != 202:
                    return "OTHER_COMFY_BUSY"
                reply.read(128)
    except OSError:
        return "OTHER_COMFY_EXIT_UNCONFIRMED"
    return "COMFY_HANDOFF_DRAINING"


def restart_offline(store, launch, process, folder, operation):
    if not owned_runtime(launch):
        return "SERVICE_UNAVAILABLE"
    if quiet_hours(time(), 60):
        return "QUIET_HOURS"
    try:
        with provider_startup() as startup:
            return restart_original(store, launch, process, folder, operation, startup)
    except ProviderStartupWaiting as wait:
        return str(wait)


def restart_original(store, launch, process, folder, operation, startup):
    evidence = folder / f"release-{operation}"
    evidence.mkdir(exist_ok=True)
    intent = evidence / "restart-intent.json"
    try:
        write_new(intent, {"status": "REQUESTING", "operation_id": operation, "previous_pid": process["pid"]})
    except FileExistsError:
        return restart_blocker(folder, operation) or "RESTART_ALREADY_USED"
    try:
        result = restart_owned(store, launch, process, operation, startup=startup)
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        result = {"status": "RESTART_NEEDS_RECONCILIATION", "reason": type(error).__name__}
    write_new(evidence / "restart-result.json", result)
    return "RESTARTING_OWNED_COMFY" if result["status"] == "READY" else result["status"]


def restart_owned(store, launch, process, operation, *, startup=None):
    session = Path(launch["session"])
    if not owned_runtime(launch) or process.get("port") != launch["port"]:
        raise ValueError("Only a dedicated LS5 runtime can be reopened")
    models = Path(launch["model_paths"]["ls4"]["base_path"])
    if launch != plan(Path(launch["cwd"]), models, session, launch["port"], version=launch["version"]):
        raise ValueError("The runtime no longer matches the frozen launch plan")
    validate_prepared(launch)
    files = [session / name for name in ("provider.log", "process.json", "readiness.json")]
    if any(plain_entry(path, S_ISREG) is None for path in files) or read_gpu() is None:
        raise ValueError("The old runtime cannot be archived and relaunched")
    with closing(store.guard.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM gpu_operations_v1 WHERE is_active=1").fetchone():
            raise ValueError("A GPU operation is active or unknown")
        if (not process_departed(process)
                or json.loads(bounded_read(session / "process.json", 24_000)) != process):
            raise ValueError("The original runtime has not exited or its registration changed")
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", launch["port"]))
            if quiet_hours(time(), 55):
                raise ValueError("The new runtime must fit the daytime window")
            archive = session / f"restarted-{operation}"
            archive.mkdir(exist_ok=False)
            for path in files:
                path.rename(archive / path.name)
        result = start(launch) if startup is None else start(launch, startup=startup)
    return result

