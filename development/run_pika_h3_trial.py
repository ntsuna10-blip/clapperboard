"""Run one prepared native Pika H3 Flex trial on the dedicated local ComfyUI session."""
import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from types import SimpleNamespace

import win32con
import win32file

from comfy_artifact import download, output_query, verify_file
from comfy_reconcile import ComfyReadback, canonical_id, json_sha256
from development.local_comfy_trial import DATA, creation_date, verify_ready, write_new
from development.pika_h3_runtime import MIN_RAM_BYTES, free_ram
from development.prepare_pika_h3_trial import MODE_INPUTS, api_graph, check_native_graph
from episode_animatic import bounded_read
from host_admission import prompt_headers
from gpu_guard import GPUResourceGuard, quiet_hours
from media_runtime import MAX_VIDEO_BYTES
from story_production import current_asset, read_source
from windows_process_job import attach_decoder_job


PORT = 18718
RESERVATION_MIB = 9000
TIMEOUT = 900


def hold_inputs(stack, input_dir, pins):
    for reference, body in pins:
        file = input_dir / reference["filename"]
        try:
            with file.open("xb") as sink:
                sink.write(body)
        except FileExistsError:
            pass
        held = win32file.CreateFile(str(file), win32con.GENERIC_READ, win32con.FILE_SHARE_READ, None,
                                    win32con.OPEN_EXISTING, 0x00200000, None)
        stack.callback(held.Close)
        if sha256(bounded_read(file, 5 * 1024 * 1024)).hexdigest() != reference["sha256"]:
            raise ValueError("Prepared input differs from the current approved asset")


def publish_receipt(path, body):
    with TemporaryDirectory(prefix=".ls4-pika-receipt-", dir=path.parent) as work:
        staging = Path(work) / path.name
        write_new(staging, body)
        staging.rename(path)


def record_terminal(path, evidence):
    try:
        publish_receipt(path, evidence)
    except FileExistsError:
        if json.loads(bounded_read(path, 32_768)) != evidence:
            raise ValueError("Existing receipt differs from provider evidence") from None


def retain_verified_video(staging, destination, digest, size):
    try:
        staging.rename(destination)
    except FileExistsError:
        body = bounded_read(destination, MAX_VIDEO_BYTES)
        if len(body) != size or sha256(body).hexdigest() != digest:
            raise ValueError("Existing trial video differs from provider output") from None


def run(stage):
    stage = stage.resolve(strict=True)
    stage.relative_to(DATA)
    plan = json.loads(bounded_read(stage / "plan.json", 32_768))
    graph = json.loads(bounded_read(stage / "graph.json", 64_000))
    operation = canonical_id(plan["operation_id"])
    mode = plan["mode"]
    expected_files = [f'ls4-pika-{ref["sha256"]}.png' for ref in plan["references"]]
    if (tuple(ref["slot"] for ref in plan["references"]) != MODE_INPUTS[mode]
            or expected_files != [ref["filename"] for ref in plan["references"]]
            or graph != api_graph(mode, expected_files, operation)
            or json_sha256(graph) != plan["graph_sha256"]
            or (plan["width"], plan["height"], plan["native_frames"], plan["fps"]) != (288, 512, 124, 24)):
        raise ValueError("Prepared probe does not match the known local template")

    result_path = stage / "result.json"
    if result_path.is_file():
        return json.loads(bounded_read(result_path, 32_768))
    if quiet_hours(time(), TIMEOUT):
        return {"status": "WAITING_FOR_DAYLIGHT", "operation_id": operation}
    session = DATA / "LS4-pika-h3-flex-runtime-v1"
    launch = json.loads(bounded_read(session / "launch-plan.json", 16_000))
    process = json.loads(bounded_read(session / "process.json", 16_000))
    if (launch["port"], process["port"], launch["version"], launch["session"]) != (
            PORT, PORT, plan["comfyui_version"], str(session)) or (
                not process["creation_date"] or creation_date(process["pid"]) != process["creation_date"]):
        raise ValueError("Dedicated ComfyUI identity differs from the prepared run")

    db_uri = (DATA / "receipts.sqlite3").as_uri()
    guard = GPUResourceGuard(db_uri)
    reader = ComfyReadback(
        {"port": PORT, "comfyui_version": plan["comfyui_version"], "graph_sha256": plan["graph_sha256"]},
        registered_graph=graph,
    )
    intent = stage / "submit-intent.json"
    if not intent.exists():
        memory = free_ram()
        if memory < MIN_RAM_BYTES:
            return {"status": "RAM_LIMIT", "free_ram_bytes": memory, "operation_id": operation}
        with ExitStack() as stack:
            conn = stack.enter_context(closing(HTTPConnection("127.0.0.1", PORT, timeout=8)))
            if (readiness := verify_ready(conn, launch)) != "READY":
                return {"status": readiness, "operation_id": operation}
            check_native_graph(graph, reader.get(conn, "/object_info"))
            with closing(guard.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                source, story = read_source(db, plan["story_operation_id"])
                if story is None or source["story_sha256"] != plan["story_sha256"]:
                    raise ValueError("The story revision is no longer current")
                pins = []
                for reference in plan["references"]:
                    saved, body = current_asset(db, source, reference["slot"])
                    if (saved["operation_id"], saved["asset"]["sha256"]) != (
                            reference["asset_operation_id"], reference["sha256"]):
                        raise ValueError("The approved reference changed")
                    pins.append((reference, body))
                hold_inputs(stack, session / "input", pins)
                if (lease := guard.reserve(db, operation, operation, RESERVATION_MIB, TIMEOUT)) != "CLAIMED":
                    return {"status": lease, "operation_id": operation}
            publish_receipt(intent, {**plan, "status": "REQUESTING", "port": PORT, "free_ram_bytes": memory})
            payload = {"prompt_id": operation, "prompt": graph, "partial_execution_targets": ["15"],
                       "extra_data": {"extra_pnginfo": {"ls4_provider_job_id": operation}}}
            try:
                conn.request("POST", "/prompt", json.dumps(payload, ensure_ascii=False).encode(),
                             prompt_headers(conn))
                with conn.getresponse() as response:
                    reply = json.loads(response.read(64_000))
                    if response.status == 400 and isinstance(reply.get("node_errors"), dict) and reply.get("error"):
                        evidence = {"status": "REJECTED", "operation_id": operation, "validation": reply}
                        record_terminal(result_path, evidence)
                        guard.resolve_terminal(operation, operation, "REJECTED")
                        return evidence
            except (OSError, HTTPException, ValueError):
                pass
            observation = wait_terminal(reader, operation)
    else:
        observation = reader.lookup(operation)
        if observation is not None and observation.status in {"PROVIDER_QUEUED", "RUNNING"}:
            observation = wait_terminal(reader, operation)
    if observation is None or observation.status not in {"PROVIDER_COMPLETED", "FAILED", "CANCELLED"}:
        return {"status": getattr(observation, "status", "UNKNOWN"), "operation_id": operation}
    terminal = {"status": observation.status, "operation_id": operation,
                "provider_evidence_sha256": observation.evidence_sha256}
    outcome = "COMPLETED" if observation.status == "PROVIDER_COMPLETED" else observation.status
    guard.resolve_terminal(operation, operation, outcome)
    if outcome == "COMPLETED":
        with TemporaryDirectory(prefix=".ls4-pika-readback-", dir=stage) as scratch:
            video = Path(scratch) / "probe.mp4"
            with closing(HTTPConnection("127.0.0.1", PORT, timeout=8)) as conn:
                job = reader.get(conn, "/api/jobs/" + operation)
                if json_sha256(job) != observation.evidence_sha256:
                    raise ValueError("Provider output changed during verification")
                digest, size = download(conn, output_query(job, "15"), video)
            spec = SimpleNamespace(width=288, height=512, frames=124, fps=24)
            verify_file(video, operation, spec)
            retain_verified_video(video, stage / "probe.mp4", digest, size)
        terminal.update(status="PASS_TECHNICAL", sha256=digest, bytes=size, full_decode="PASS", human_review="PENDING")
    record_terminal(result_path, terminal)
    return terminal


def wait_terminal(reader, operation):
    deadline = monotonic() + TIMEOUT
    while monotonic() < deadline:
        current = reader.lookup(operation)
        if current is not None and current.status in {"PROVIDER_COMPLETED", "FAILED", "CANCELLED"}:
            return current
        sleep(3)
    return reader.lookup(operation)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    args = parser.parse_args()
    attach_decoder_job()
    print(json.dumps(run(args.stage), ensure_ascii=False))
