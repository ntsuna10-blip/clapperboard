"""Verify and register a completed ComfyUI video from its original attempt."""
import argparse
from contextlib import ExitStack, closing
from errno import ENOSPC
from fractions import Fraction
from hashlib import file_digest, sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import shutil
import sqlite3
from stat import S_ISDIR, S_ISREG
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlencode

from comfy_identity import verify_identity
from comfy_reconcile import ComfyReadback, NAMESPACE, canonical_id, json_sha256
from comfy_submit import LocalApproval, graph_weights
from dispatch import DispatchWorker, Observation
from episode_animatic import bounded_read
from episode_library import plain_entry
from gpu_guard import quiet_hours
from job_queue import JobQueue
from media_runtime import BIN, MAX_VIDEO_BYTES, VIDEO_DIR, MissingMediaTool, read_verified_video, require_media_tool
from receipts import DEFAULT_DATA_DIR
from windows_process_job import attach_decoder_job


def output_query(job, node_id):
    entries = job["outputs"][node_id]["images"]
    if not isinstance(entries, list) or len(entries) != 1:
        raise ValueError("Expected exactly one SaveVideo output")
    selected = entries[0]
    filename, folder = selected["filename"], selected.get("subfolder", "").replace("\\", "/")
    parts = [filename, *folder.split("/")] if folder else [filename]
    if (selected["type"] != "output" or not filename.lower().endswith(".mp4")
            or any(not part or part in {".", ".."} or any(c in part for c in '/\\:<>|"*?')
                   or any(ord(c) < 32 for c in part) for part in parts)):
        raise ValueError("Unsafe provider output")
    return "/view?" + urlencode({"filename": filename, "subfolder": folder, "type": "output"})


def download(connection, query, destination):
    started = time.monotonic()
    digest = sha256()
    connection.request("GET", query)
    with connection.getresponse() as response:
        if response.status != 200 or response.headers.get_content_type() not in {"video/mp4", "application/octet-stream"}:
            raise ValueError("Provider output unavailable")
        length = int(response.getheader("Content-Length", "0"))
        if not 0 < length <= MAX_VIDEO_BYTES:
            raise ValueError("Provider output exceeds its size limit")
        with destination.open("xb") as sink:
            remaining = length
            while remaining:
                if time.monotonic() - started > 25:
                    raise TimeoutError("Provider output transfer timed out")
                block = response.read(min(remaining, 256 * 1024))
                if not block:
                    raise ValueError("Provider output truncated")
                sink.write(block)
                digest.update(block)
                remaining -= len(block)
    with destination.open("rb") as stream:
        if stream.read(8)[4:8] != b"ftyp":
            raise ValueError("Expected an MP4 container")
    return digest.hexdigest(), length


MP4_INPUT = ["-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]


def probe_mp4(path):
    probe = subprocess.run([
        str(require_media_tool(BIN / "ffprobe.exe")), *MP4_INPUT, "-show_streams", "-show_format", "-of", "json", str(path),
    ], capture_output=True, check=True, timeout=10)
    return json.loads(probe.stdout)


def decode_mp4(path, frames):
    decoded = subprocess.run([
        str(require_media_tool(BIN / "ffmpeg.exe")), "-nostdin", "-xerror", "-threads", "1", *MP4_INPUT, "-i", str(path),
        "-map", "0:v:0", "-map", "0:a:0?", "-progress", "pipe:1", "-f", "null", "-",
    ], capture_output=True, check=True, timeout=20)
    progress = dict(line.split("=", 1) for line in decoded.stdout.decode("ascii").splitlines())
    if progress.get("progress") != "end" or int(progress["frame"]) != frames:
        raise ValueError("Decode did not reach the approved frame count")


def verify_file(path, provider_id, expected, execution_identity=None):
    data = probe_mp4(path)
    tags = {str(key).lower(): value for key, value in data["format"].get("tags", {}).items()}
    marker = tags.get("ls4_provider_job_id")
    if marker not in {provider_id, json.dumps(provider_id)}:
        raise ValueError("MP4 does not contain the original provider job ID")
    if execution_identity is not None and tags.get("ls4_execution_identity") not in {
        execution_identity, json.dumps(execution_identity),
    }:
        raise ValueError("MP4 does not contain the original execution identity")
    tracks = data["streams"]
    videos = [item for item in tracks if item["codec_type"] == "video"]
    audios = [item for item in tracks if item["codec_type"] == "audio"]
    if len(videos) != 1 or len(audios) > 1 or len(tracks) != len(videos) + len(audios):
        raise ValueError("Unexpected video stream layout")
    picture = videos[0]
    if (picture["codec_name"], picture["pix_fmt"], picture["width"], picture["height"],
        Fraction(picture["avg_frame_rate"]), int(picture["nb_frames"])) != (
        "h264", "yuv420p", expected.width, expected.height, expected.fps, expected.frames,
    ):
        raise ValueError("Video stream differs from approval")
    if abs(Fraction(picture["duration"]) - Fraction(expected.frames, expected.fps)) > Fraction(1, expected.fps):
        raise ValueError("Video duration differs from approval")
    decode_mp4(path, expected.frames)


def register_video(jobs, operation_id, provider_id, *, clock=time.time, identity_dir=None):
    data_dir = Path.from_uri(jobs.db_uri).parent
    worker = DispatchWorker(jobs, ComfyReadback())
    current = worker.read(provider_id)

    def outcome(status, reason):
        return {"operation_id": operation_id, "provider_job_id": provider_id, "status": status, "reason": reason}

    def disk_blocked():
        persisted = False
        try:
            with closing(jobs.connect()) as db, db:
                changed = db.execute("""
                    UPDATE node_dispatch_v1 SET issue_code='DISK_SPACE_LIMIT'
                    WHERE job_id=? AND provider_job_id=? AND namespace=?
                      AND status='PROVIDER_COMPLETED' AND evidence_sha256=?
                """, (operation_id, provider_id, NAMESPACE, current["evidence_sha256"]))
            persisted = changed.rowcount == 1
        except sqlite3.Error:
            pass
        return {**outcome("BLOCKED", "DISK_SPACE_LIMIT"), "issue_persisted": persisted}

    def already_verified(record):
        try:
            read_verified_video(data_dir, record["evidence_sha256"])
        except (ValueError, OSError):
            return outcome("BLOCKED", "VERIFIED_ARTIFACT_CHANGED")
        return {**outcome("SUCCEEDED", "ALREADY_VERIFIED"), "sha256": record["evidence_sha256"]}

    if current is None or (current.get("job_id"), current.get("adapter")) != (operation_id, NAMESPACE):
        return outcome("UNKNOWN", "ORIGINAL_PROVIDER_BINDING_MISSING")
    saved_artifact = None
    if current["status"] == "SUCCEEDED":
        checked = already_verified(current)
        if checked["status"] == "SUCCEEDED":
            return checked
        receipt = jobs.get(operation_id, verify_artifacts=False)
        saved_artifact = next((attempt["artifact"] for attempt in receipt.get("node_attempts", ())
                               if attempt["provider_job_id"] == provider_id and "artifact" in attempt), {})
        if (saved_artifact.get("provider_job_id"), saved_artifact.get("sha256"), saved_artifact.get("full_decode")) != (
            provider_id, current["evidence_sha256"], "PASS",
        ):
            return checked
    elif current["status"] != "PROVIDER_COMPLETED":
        return outcome(current["status"], "NEEDS_ORIGINAL_COMPLETION")
    if quiet_hours(clock(), 60):
        return outcome("BLOCKED", "QUIET_HOURS")
    stack = ExitStack()
    try:
        approval = LocalApproval.model_validate_json(json.dumps(current["approval"]))
        if str(approval.operation_id) != operation_id or str(approval.node_id) != current["node"]["id"]:
            return outcome("BLOCKED", "ORIGINAL_PROVIDER_BINDING_MISMATCH")
        if saved_artifact is None and approval.reuse_context is not None and identity_dir is None:
            return outcome("BLOCKED", "EXECUTION_IDENTITY_REQUIRED")
        folder = data_dir / VIDEO_DIR
        if plain_entry(data_dir, S_ISDIR) is None:
            return outcome("BLOCKED", "OUTPUT_FOLDER_UNSAFE")
        folder.mkdir(exist_ok=True)
        if plain_entry(folder, S_ISDIR) is None:
            return outcome("BLOCKED", "OUTPUT_FOLDER_UNSAFE")
        if shutil.disk_usage(folder).free < MAX_VIDEO_BYTES:
            return disk_blocked()
        gate_path = folder / ".verification.sqlite3"
        try:
            gate_path.lstat()
        except FileNotFoundError:
            pass
        else:
            if plain_entry(gate_path, S_ISREG) is None:
                return outcome("BLOCKED", "OUTPUT_FOLDER_UNSAFE")
        gate = stack.enter_context(closing(sqlite3.connect(gate_path.as_uri() + "?mode=rwc", uri=True, timeout=0)))
        try:
            # A separate SQLite file serializes decodes across Studio/CLI processes without locking receipts.
            gate.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                return outcome("BLOCKED", "VERIFICATION_BUSY")
            raise
        latest = worker.read(provider_id)
        if latest is not None and latest["status"] == "SUCCEEDED":
            checked = already_verified(latest)
            if saved_artifact is None or checked["status"] == "SUCCEEDED":
                return checked
        if latest != current:
            return outcome("BLOCKED", "ORIGINAL_ATTEMPT_CHANGED")
        with TemporaryDirectory(dir=folder, prefix=".verify-") as scratch:
            staged = Path(scratch) / "output.mp4"
            with closing(HTTPConnection("127.0.0.1", approval.port, timeout=4)) as connection:
                info = ComfyReadback.get(connection, "/system_stats")
                if info["system"]["comfyui_version"] != approval.comfyui_version:
                    return outcome("BLOCKED", "PROVIDER_VERSION_MISMATCH")
                detail = ComfyReadback.get(connection, "/api/jobs/" + provider_id)
                provider_digest = (current["evidence_sha256"] if saved_artifact is None
                                   else saved_artifact.get("provider_result_sha256"))
                if detail.get("id") != provider_id or json_sha256(detail) != provider_digest:
                    return outcome("BLOCKED", "ORIGINAL_PROVIDER_RESULT_CHANGED")
                if saved_artifact is None and approval.reuse_context is not None:
                    try:
                        graph = detail["workflow"]["prompt"]
                        verify_identity(identity_dir, approval, graph_weights(graph, approval.output_node_id),
                                        quiet=lambda: quiet_hours(clock(), 60))
                    except (OSError, ValueError, KeyError, TypeError):
                        return outcome("BLOCKED", "EXECUTION_IDENTITY_UNVERIFIED")
                digest, file_size = download(connection, output_query(detail, approval.output_node_id), staged)
            if quiet_hours(clock(), 35):
                return outcome("BLOCKED", "QUIET_HOURS")
            if saved_artifact is not None and (digest, file_size) != (
                saved_artifact["sha256"], saved_artifact.get("bytes"),
            ):
                return outcome("BLOCKED", "VERIFIED_ARTIFACT_CHANGED")
            identity = json_sha256(approval.reuse_context.model_dump()) if approval.reuse_context is not None else None
            verify_file(staged, provider_id, approval.video_spec, identity)
            final = folder / f"{digest}.mp4"
            if saved_artifact is not None:
                if sha256(bounded_read(staged, MAX_VIDEO_BYTES)).hexdigest() != digest:
                    return outcome("BLOCKED", "STAGED_ARTIFACT_CHANGED")
                try:
                    info = final.lstat()
                except FileNotFoundError:
                    pass
                else:
                    if info.st_nlink != 1 or plain_entry(final, S_ISREG) is None:
                        return outcome("BLOCKED", "OUTPUT_FOLDER_UNSAFE")
                staged.replace(final)
                read_verified_video(data_dir, digest)
                return {**outcome("SUCCEEDED", "RESTORED_VERIFIED_ARTIFACT"), "sha256": digest, "bytes": file_size}
            with staged.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != digest:
                    return outcome("BLOCKED", "STAGED_ARTIFACT_CHANGED")
            try:
                staged.rename(final)
            except FileExistsError:
                read_verified_video(data_dir, digest)
            artifact = {
                "provider_job_id": provider_id, "provider_result_sha256": current["evidence_sha256"],
                "sha256": digest, "bytes": file_size, "media_type": "video/mp4", "full_decode": "PASS",
                "video": approval.video_spec.model_dump(),
            }
            if identity is not None:
                artifact["execution_identity_sha256"] = identity
            committed = worker.settle(provider_id, Observation(provider_id, "SUCCEEDED", digest), artifact=artifact)
            if committed is not None and committed["status"] == "SUCCEEDED" and committed["evidence_sha256"] == digest:
                return {**outcome("SUCCEEDED", "VERIFIED"), "sha256": digest, "bytes": file_size}
    except sqlite3.Error as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            return disk_blocked()
        raise
    except MissingMediaTool as error:
        return {**outcome("BLOCKED", "ARTIFACT_VALIDATION_FAILED"), "message": str(error)}
    except OSError as error:
        if error.errno == ENOSPC or getattr(error, "winerror", None) in {39, 112}:
            return disk_blocked()
        return outcome("BLOCKED", "ARTIFACT_VALIDATION_FAILED")
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError, HTTPException,
            subprocess.SubprocessError):
        return outcome("BLOCKED", "ARTIFACT_VALIDATION_FAILED")
    finally:
        stack.close()
    return outcome("BLOCKED", "ORIGINAL_ATTEMPT_CHANGED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--identity-dir", type=Path)
    parser.add_argument("operation_id", type=canonical_id)
    parser.add_argument("provider_job_id", type=canonical_id)
    args = parser.parse_args()
    root = args.data_dir.resolve()
    path = root / "receipts.sqlite3"
    if not path.is_file():
        parser.error("The existing LS4 receipts.sqlite3 is missing")
    try:
        attach_decoder_job()
    except OSError:
        parser.error("Unable to contain the Windows decoder process tree")
    print(json.dumps(register_video(JobQueue(path.as_uri()), args.operation_id, args.provider_job_id,
                                    identity_dir=args.identity_dir)))


def run_video_verification(jobs, operation_id, provider_id):
    command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_artifact", "--data-dir",
               str(Path.from_uri(jobs.db_uri).parent), operation_id, provider_id]
    try:
        result = subprocess.run(command, cwd=Path(__file__).resolve().parent, capture_output=True,
                                timeout=80, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        receipt = json.loads(result.stdout)
        if (receipt["operation_id"], receipt["provider_job_id"]) == (operation_id, provider_id):
            return receipt
    except (OSError, subprocess.SubprocessError, TypeError, ValueError, KeyError):
        pass
    return {"operation_id": operation_id, "provider_job_id": provider_id,
            "status": "BLOCKED", "reason": "VERIFIER_UNAVAILABLE"}


if __name__ == "__main__":
    main()
