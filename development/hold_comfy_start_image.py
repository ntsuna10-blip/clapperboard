"""Hold a registered ComfyUI input open for shared reads until its attempt settles."""

import argparse
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
from time import sleep

from comfy_reconcile import json_sha256
from comfy_submit import LocalApproval, MAX_START_IMAGE_BYTES, valid_media_header, video_input_bindings
from dispatch import COMFY_NAMESPACE
from episode_library import plain_entry
from reference_image import MAX_BYTES


FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
TERMINAL = {"PROVIDER_COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED"}


def process_birth_token(handle):
    import ctypes
    from ctypes import wintypes

    filetime = ctypes.POINTER(wintypes.FILETIME)
    times = ctypes.WinDLL("kernel32", use_last_error=True).GetProcessTimes
    times.argtypes = [wintypes.HANDLE, filetime, filetime, filetime, filetime]
    times.restype = wintypes.BOOL
    created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
    if not times(int(handle), ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
        raise ctypes.WinError(ctypes.get_last_error())
    return str((created.dwHighDateTime << 32) | created.dwLowDateTime)


@contextmanager
def dispatch_owner(pid, created):
    import win32api
    import win32con

    access = win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION
    owner = win32api.OpenProcess(access, False, pid)
    try:
        if process_birth_token(owner) != created:
            raise ValueError("Dispatch owner process identity changed")
        yield owner
    finally:
        owner.Close()


def owner_exited(owner):
    import pywintypes
    import win32event

    try:
        status = win32event.WaitForSingleObject(owner, 0)
    except pywintypes.error:
        return None
    if status == win32event.WAIT_OBJECT_0:
        return True
    if status == win32event.WAIT_TIMEOUT:
        return False
    return None


def no_durable_attempt(db_uri, operation, node, attempt):
    try:
        with closing(sqlite3.connect(db_uri + "?mode=rw", uri=True, timeout=1)) as db:
            db.execute("BEGIN IMMEDIATE")
            return db.execute("SELECT 1 FROM node_dispatch_v1 WHERE job_id=? AND node_id=? AND attempt=?",
                              (operation, node, attempt)).fetchone() is None
    except sqlite3.Error:
        return False


@contextmanager
def verified_input_lock(path, digest, *, media_type="image/png"):
    import win32con
    import win32file

    if any(plain_entry(folder, S_ISDIR) is None for folder in path.parents) or plain_entry(path, S_ISREG) is None:
        raise ValueError("The staged start image has an unsafe path")
    handle = win32file.CreateFile(str(path), win32con.GENERIC_READ, win32con.FILE_SHARE_READ, None,
                                  win32con.OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        attributes = win32file.GetFileInformationByHandle(handle)[0]
        size = win32file.GetFileSize(handle)
        maximum = MAX_START_IMAGE_BYTES if media_type == "image/png" else MAX_BYTES
        if attributes & FILE_ATTRIBUTE_REPARSE_POINT or not 0 < size <= maximum:
            raise ValueError("The staged start image is unsafe")
        _, content = win32file.ReadFile(handle, size)
        if len(content) != size or not valid_media_header(content, media_type) or sha256(content).hexdigest() != digest:
            raise ValueError("The staged start image differs from the registered SHA-256")
        yield
    finally:
        handle.Close()


def hold_until_settled(path, digest, observe, ready, pause, *, media_type="image/png"):
    with verified_input_lock(path, digest, media_type=media_type):
        ready()
        while (result := observe()) is None:
            pause()
        return result


def read_terminal(db_uri, operation, node, attempt, graph_sha256):
    try:
        with closing(sqlite3.connect(db_uri, uri=True, timeout=2)) as db:
            row = db.execute("""
                SELECT provider_job_id,status,intent,evidence_sha256 FROM node_dispatch_v1
                WHERE job_id=? AND node_id=? AND attempt=? AND namespace=?
            """, (operation, node, attempt, COMFY_NAMESPACE)).fetchone()
        if row is not None and row[1] in TERMINAL and row[3]:
            intent = json.loads(row[2])
            if intent["approval"]["graph_sha256"] == graph_sha256 and intent["provider_job_id"] == row[0]:
                return {"provider_job_id": row[0], "status": row[1], "evidence_sha256": row[3]}
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        pass
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", type=Path)
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("approval", type=Path, help="Approval JSON already registered by comfy_submit")
    parser.add_argument("report", type=Path, help="New JSON Lines file for lock and settlement evidence")
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--owner-pid", type=int)
    parser.add_argument("--owner-created")
    args = parser.parse_args()
    if args.attempt < 1:
        parser.error("An attempt must be positive")
    if (args.owner_pid is None) != (args.owner_created is None):
        parser.error("Dispatch owner PID and creation time must be supplied together")
    approval = LocalApproval.model_validate_json(args.approval.read_bytes())
    operation, node = str(approval.operation_id), str(approval.node_id)
    db_uri = (args.data_dir.resolve() / "receipts.sqlite3").as_uri()
    read_uri = db_uri + "?mode=ro"
    with closing(sqlite3.connect(read_uri, uri=True)) as db:
        binding = db.execute("SELECT approval,graph FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?",
                             (operation, node)).fetchone()
    if binding is None or LocalApproval.model_validate_json(binding[0]) != approval:
        parser.error("The exact approval must be registered before locking its input")
    graph = json.loads(binding[1])
    images, voice, motion = video_input_bindings(graph, approval.output_node_id)
    if not images or json_sha256(graph) != approval.graph_sha256:
        parser.error("The registered workflow must identify its start image")
    with args.report.open("x", encoding="utf-8") as report:
        def record(state, **result):
            event = {"state": state, "at": datetime.now(UTC).isoformat(), "pid": os.getpid(),
                     "operation_id": operation, "node_id": node, "attempt": args.attempt,
                     "graph_sha256": approval.graph_sha256, "start_image_sha256": images[0][2],
                     "frames": [{"frame": frame, "sha256": digest} for frame, _, digest in images], **result}
            if voice is not None:
                event["dialogue_guide_sha256"] = voice[1]
            if motion is not None:
                event["motion_guide_sha256"] = motion[1]
            if args.owner_pid is not None:
                event["owner_pid"] = args.owner_pid
                event["owner_created"] = args.owner_created
            report.write(json.dumps(event) + "\n")
            report.flush()
            os.fsync(report.fileno())

        with ExitStack() as locks:
            owner = locks.enter_context(dispatch_owner(args.owner_pid, args.owner_created)) if args.owner_pid is not None else None
            if owner is not None and owner_exited(owner) is not False:
                raise ValueError("Dispatch owner's active state could not be verified before locking inputs")
            for filename, digest in dict.fromkeys((filename, digest) for _, filename, digest in images):
                locks.enter_context(verified_input_lock(args.input_dir.absolute() / filename, digest))
            if voice is not None:
                locks.enter_context(verified_input_lock(args.input_dir.absolute() / voice[0], voice[1], media_type="audio/wav"))
            if motion is not None:
                locks.enter_context(verified_input_lock(args.input_dir.absolute() / motion[0], motion[1], media_type="video/mp4"))
            record("LOCKED")
            while (settled := read_terminal(read_uri, operation, node, args.attempt, approval.graph_sha256)) is None:
                if (owner is not None and owner_exited(owner) is True
                        and no_durable_attempt(db_uri, operation, node, args.attempt)):
                    settled = {"status": "ORPHANED_BEFORE_INTENT"}
                    break
                sleep(1)
        record("RELEASED", **settled)


if __name__ == "__main__":
    main()
