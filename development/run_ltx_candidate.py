"""Run one prepared LTX candidate through the LS4 queue, preserving the original operation."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep, time

from comfy_artifact import run_video_verification
from comfy_reconcile import canonical_id, reconcile
from comfy_submit import BrowserDispatch, LocalApproval, register_approval, submit_registered
from development.bind_ltx_probe import bind
from development.local_comfy_trial import creation_date, verify_ready, write_new
from dispatch import DispatchWorker
from episode_dag import EpisodePlanning
from gpu_guard import GPUResourceGuard, RESERVE_MIB, quiet_hours, read_gpu
from job_queue import JobQueue, PROVIDER_UNRESOLVED


class VideoMemoryLimit(ValueError):
    """The approved job's VRAM reservation cannot be made."""


def wait_gpu(approval, launch, ready, release):
    if quiet_hours(time(), approval.timeout_seconds):
        raise ValueError("QUIET_HOURS")
    if creation_date(ready["pid"]) != ready["creation_date"]:
        raise ValueError("Comfy process changed")
    with closing(HTTPConnection("127.0.0.1", launch["port"], timeout=6)) as conn:
        if verify_ready(conn, launch) != "READY":
            raise ValueError("Comfy process must be idle and match its original launch")
        if release:
            conn.request("POST", "/free", b'{"unload_models":true,"free_memory":true}',
                         {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ValueError("The idle provider did not accept model-cache release")
    for _ in range(30):
        reading = read_gpu()
        if reading is not None and reading.free_mib >= approval.requested_mib + RESERVE_MIB:
            return
        sleep(1)
    raise VideoMemoryLimit("VRAM_LIMIT")


def start_lock(root, runtime, bundle, output, operation, *, attempt=1, guard_owner=False):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    report = output / f"lock-{stamp}.jsonl"
    command = [sys.executable, "-u", "-X", "utf8", "-m", "development.hold_comfy_start_image",
               str(root), str(runtime / "input"), str(bundle / "approval.json"), str(report), "--attempt", str(attempt)]
    if guard_owner:
        import win32api
        from development.hold_comfy_start_image import process_birth_token

        command.extend(["--owner-pid", str(os.getpid()), "--owner-created", process_birth_token(win32api.GetCurrentProcess())])
    holder = subprocess.Popen(command)
    try:
        for _ in range(80):
            if report.exists():
                line = report.read_bytes().partition(b"\n")
                if line[1]:
                    event = json.loads(line[0])
                    if event["state"] == "LOCKED" and event["operation_id"] == operation and event["attempt"] == attempt:
                        return holder
                    break
            if holder.poll() is not None:
                break
            sleep(0.1)
    except (KeyError, OSError, ValueError):
        pass
    if holder.poll() is None:
        holder.terminate()
    raise ValueError("Start-image lock unavailable")


def video_attempt(jobs, operation, node):
    receipt = jobs.get(operation, verify_artifacts=False)
    attempt = next((item for item in reversed(receipt.get("node_attempts", ())) if item["node_id"] == node), None)
    return receipt, attempt


def run(args):
    root, runtime, output = (getattr(args, field).resolve() for field in ("data_dir", "runtime", "output"))
    launch = json.loads((runtime / "launch-plan.json").read_bytes())
    ready = json.loads((runtime / "readiness.json").read_bytes())
    if Path(launch["session"]) != runtime or ready["status"] != "READY":
        raise ValueError("Expected a prepared isolated Comfy instance")
    request = {"operation": args.operation, "source_job": args.source_job, "candidate": args.candidate,
               "manifest": str(args.manifest.resolve()), "runtime": str(runtime), "data_dir": str(root),
               "stage": args.stage, "requested_mib": args.requested_mib, "timeout": args.timeout}
    if args.motion_keyframe:
        request["motion_keyframes"] = args.motion_keyframe
    if args.guide_from_dialogue:
        request["guide_from_dialogue"] = True
    motion_source = getattr(args, "motion_source", None)
    if motion_source is not None:
        request["motion_source"] = str(motion_source.resolve())
    output.mkdir(exist_ok=True)
    request_file = output / "request.json"
    if request_file.exists():
        if json.loads(request_file.read_bytes()) != request:
            raise ValueError("Original candidate request changed")
    else:
        write_new(request_file, request)
    jobs = JobQueue((root / "receipts.sqlite3").as_uri())
    source = jobs.get(args.source_job, verify_artifacts=False)
    snapshot = source.get("snapshot")
    if not snapshot or not snapshot.get("dialogue_track"):
        raise ValueError("The source job must have a frozen episode and dialogue track")
    job = jobs.admit(args.operation, source["template_id"], source=snapshot["source"],
                     dialogue_track_id=snapshot["dialogue_track"]["operation_id"])
    if "snapshot" not in job:
        return job
    node, = (item["id"] for item in job["snapshot"]["workflow"]["nodes"] if item["kind"] == "video")
    bundle = output / "bound"
    if not bundle.exists():
        planning = DispatchWorker(jobs, EpisodePlanning())
        for _ in job["snapshot"]["order"]:
            state = jobs.get(args.operation, verify_artifacts=False)
            if planning.claim(expected=(args.operation, state["revision"], 1), build_local=EpisodePlanning.build) is None:
                break
        bind(jobs, args.operation, node, args.candidate, args.manifest.resolve(), args.stage, runtime / "input", bundle,
             port=launch["port"], comfyui_version=launch["version"], requested_mib=args.requested_mib, timeout=args.timeout,
             reference=f"LS4 local LTX candidate {args.operation}",
             motion_candidates=request.get("motion_keyframes", ()), guide_from_dialogue=args.guide_from_dialogue,
             motion_source=motion_source)
    approval = LocalApproval.model_validate_json((bundle / "approval.json").read_bytes())
    if (str(approval.operation_id), str(approval.node_id)) != (args.operation, node):
        raise ValueError("Original bound approval differs")
    graph = json.loads((bundle / "workflow.json").read_bytes())
    current, attempt = video_attempt(jobs, args.operation, node)
    if getattr(args, "prepare_only", False):
        if attempt is not None:
            return {"operation_id": args.operation, "provider_job_id": attempt["provider_job_id"],
                    "status": attempt["status"]}
        return register_approval(jobs, approval, graph)
    guard = GPUResourceGuard(jobs.db_uri)
    if attempt is None:
        registration = register_approval(jobs, approval, graph)
        if registration["status"] != "REGISTERED":
            return registration
        wait_gpu(approval, launch, ready, args.release_idle_cache)
        holder = start_lock(root, runtime, bundle, output, args.operation)
        try:
            current, attempt = video_attempt(jobs, args.operation, node)
            if attempt is None:
                result = submit_registered(jobs, guard, args.operation, node,
                                           BrowserDispatch(revision=current["revision"], attempt=1))
                print(json.dumps(result), flush=True)
                if not result.get("provider_job_id"):
                    return result
        finally:
            _, attempt = video_attempt(jobs, args.operation, node)
            if attempt is None and holder.poll() is None:
                holder.terminate()
    if attempt is None:
        raise ValueError("Provider receipt lost after submission")
    provider = attempt["provider_job_id"]
    deadline = monotonic() + args.observe_seconds
    while attempt["status"] in PROVIDER_UNRESOLVED and monotonic() < deadline:
        reconcile(jobs, args.operation, provider, gpu_guard=guard)
        _, attempt = video_attempt(jobs, args.operation, node)
        if attempt["status"] in PROVIDER_UNRESOLVED:
            sleep(4)
    if attempt["status"] in {"PROVIDER_COMPLETED", "SUCCEEDED"}:
        result = run_video_verification(jobs, args.operation, provider)
        if result["status"] == "SUCCEEDED" and not (output / "verified.json").exists():
            write_new(output / "verified.json", result)
        return result
    return {"operation_id": args.operation, "provider_job_id": provider, "status": attempt["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data-dir", "runtime", "manifest", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("operation", "source-job", "candidate"):
        parser.add_argument("--" + name, type=canonical_id, required=True)
    parser.add_argument("--stage", type=int, choices=(1, 2), default=1)
    parser.add_argument("--requested-mib", type=int, required=True)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--observe-seconds", type=int, default=500)
    parser.add_argument("--prepare-only", action="store_true", help="Save the workbench job and approval without dispatch")
    parser.add_argument("--release-idle-cache", action="store_true")
    parser.add_argument("--motion-keyframe", metavar=("FRAME", "CANDIDATE"), nargs=2, action="append", default=[])
    parser.add_argument("--guide-from-dialogue", action="store_true", help="Drive lip movement with the frozen per-shot VOAI audio")
    parser.add_argument("--motion-source", type=Path, help="Use a prepared Blender P01 motion guide as the latent input")
    args = parser.parse_args()
    if args.motion_source and (args.motion_keyframe or args.guide_from_dialogue):
        parser.error("The P01 motion video uses its own continuous guide")
    try:
        args.motion_keyframe = [[int(frame), canonical_id(operation)] for frame, operation in args.motion_keyframe]
    except ValueError as error:
        parser.error(str(error))
    if args.motion_keyframe and (len(args.motion_keyframe) != 2
                                 or not 8 <= args.motion_keyframe[0][0] < args.motion_keyframe[1][0] <= 2399
                                 or any(frame % 8 for frame, _ in args.motion_keyframe)):
        parser.error("Supply two ordered motion keyframes on multiples of eight")
    result = run(args)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if result["status"] != ("REGISTERED" if args.prepare_only else "SUCCEEDED"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
