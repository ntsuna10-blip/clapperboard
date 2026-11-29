"""Run prepared local Comfy reference requests one at a time, resuming by original ID."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import monotonic, sleep

from comfy_reference import ImageApproval, ImageCandidates, check_graph
from development.local_comfy_trial import DATA, creation_date, verify_ready, write_new
from episode_animatic import bounded_read
from gpu_guard import GPUResourceGuard
from local_vision_review import Batch
from vision_batches import VisionBatch, VisionBatches


OBSERVING = {"UNKNOWN", "PROVIDER_QUEUED", "RUNNING", "PROVIDER_COMPLETED"}


def prepared(manifest_path):
    manifest = json.loads(bounded_read(manifest_path, 64_000))
    items = []
    for item in manifest["items"]:
        relatives = [Path(item[key]) for key in ("approval", "graph")]
        if any(p.anchor or ".." in p.parts for p in relatives):
            raise ValueError("Batch paths must stay below their manifest directory")
        paths = [manifest_path.parent / p for p in relatives]
        approval = ImageApproval.model_validate_json(bounded_read(paths[0], 64_000))
        if approval.story_operation_id is not None and (
            manifest.get("story_operation_id"), item.get("operation_id"), item.get("slot")
        ) != (str(approval.story_operation_id), str(approval.operation_id), approval.slot):
            raise ValueError("Batch approval differs from its manifest operation, slot, or story")
        if approval.story_operation_id is None and (
            "story_operation_id" in manifest
            or "operation_id" in item and item["operation_id"] != str(approval.operation_id)
            or "slot" in item and item["slot"] != approval.slot
        ):
            raise ValueError("Batch approval differs from its manifest operation, slot, or story")
        graph = json.loads(bounded_read(paths[1], 512_000))
        check_graph(approval, graph)
        items.append((approval, graph))
    if not 1 <= len(items) <= 20 or len({item[0].operation_id for item in items}) != len(items):
        raise ValueError("Expected up to 20 distinct prepared operations")
    if len({(item[0].port, item[0].comfyui_version) for item in items}) != 1:
        raise ValueError("Batch references must use the same local provider")
    return items


def model_stack(graph):
    return sorted(json.dumps(node, sort_keys=True) for node in graph.values()
                  if node["class_type"] in {"UNETLoader", "CLIPLoader", "VAELoader", "LatentUpscaleModelLoader"})


def check_release_session(session, items, input_dir):
    if session.parent != DATA or input_dir != session / "input":
        raise ValueError("Batch model release requires its dedicated LS4 Comfy input directory")
    launch = json.loads(bounded_read(session / "launch-plan.json", 16_000))
    process = json.loads(bounded_read(session / "process.json", 16_000))
    approval = items[0][0]
    if (launch["session"] != str(session) or approval.port != launch["port"]
            or process["port"] != launch["port"] or approval.comfyui_version != launch["version"]):
        raise ValueError("Batch approvals must target the dedicated Comfy session")
    stack = model_stack(items[0][1])
    if any(model_stack(graph) != stack for _, graph in items):
        raise ValueError("Batch model residency requires one model, encoder and VAE configuration")
    return launch, process


def release_models(store, launch, process, output, operations):
    receipt = {"port": launch["port"], "operation_ids": operations, "status": "SKIPPED"}
    intent = output / "model-release-intent.json"
    result = output / "model-release-result.json"
    with closing(store.guard.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if intent.exists():
            previous = json.loads(bounded_read(result, 16_000)) if result.is_file() else {}
            if previous.get("operation_ids") == operations and previous.get("port") == launch["port"]:
                return previous
            return {**receipt, "status": "ALREADY_REQUESTED"}
        if db.execute("SELECT 1 FROM gpu_operations_v1 WHERE is_active=1").fetchone():
            return {**receipt, "status": "GPU_BUSY"}
        if not process["creation_date"] or creation_date(process["pid"]) != process["creation_date"]:
            return {**receipt, "status": "PROCESS_CHANGED"}
        with closing(HTTPConnection("127.0.0.1", launch["port"], timeout=6)) as conn:
            readiness = verify_ready(conn, launch)
            if readiness != "READY":
                return {**receipt, "status": readiness}
            write_new(intent, {**receipt, "status": "REQUESTING", "pid": process["pid"]})
            try:
                conn.request("POST", "/free", b'{"unload_models":true,"free_memory":true}',
                             {"Content-Type": "application/json"})
                with conn.getresponse() as response:
                    receipt["status"] = "ACCEPTED" if response.status == 200 else "REJECTED"
            except (OSError, HTTPException):
                receipt["status"] = "UNKNOWN"
        write_new(result, receipt)
    return receipt


def submit_locked(store, approval, graph, input_dir, output):
    operation = str(approval.operation_id)
    root = Path.from_uri(store.guard.db_uri).parent
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    locks = output / f"locks-{operation}-{stamp}"
    locks.mkdir()
    approval_path = locks / "approval.json"
    approval_path.write_text(approval.model_dump_json(), encoding="utf-8")
    children = []
    try:
        for anchor in approval.input_anchors:
            report = locks / f"{anchor.slot}.jsonl"
            command = [sys.executable, "-u", "-X", "utf8", "-m", "comfy_reference", "--data-dir", str(root),
                       "hold-edit", str(approval_path), str(input_dir), "--slot", anchor.slot]
            with report.open("xb") as stream:
                child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)
            children.append(child)
            for _ in range(80):
                line, separator, _ = report.read_bytes().partition(b"\n")
                if separator or child.poll() is not None:
                    break
                sleep(0.1)
            lock = json.loads(line)
            if (lock.get("status"), lock.get("operation_id"), lock.get("slot")) != ("LOCKED", operation, anchor.slot):
                raise ValueError("The original reference input lock was not acquired")
        return store.submit(approval, graph)
    finally:
        if store.get(operation)["status"] == "NOT_FOUND":
            for child in children:
                if child.poll() is None:
                    child.terminate()


def run(store, items, output, *, poll_interval=2, input_dir=None):
    for approval, graph in items:
        operation = str(approval.operation_id)
        wanted = approval.model_dump(mode="json")
        receipt = store.get(operation)
        if receipt["status"] == "NOT_FOUND":
            receipt = (submit_locked(store, approval, graph, input_dir, output)
                       if input_dir is not None and approval.input_anchors
                       else store.submit(approval, graph))
        if "approval" in receipt and receipt["approval"] != wanted:
            return {"operation_id": operation, "status": "CONFLICT"}
        end = monotonic() + approval.timeout_seconds
        while receipt["status"] in OBSERVING and monotonic() < end:
            try:
                receipt = store.reconcile(operation)
            except (OSError, HTTPException):
                pass
            if receipt["status"] in OBSERVING:
                sleep(poll_interval)
        if receipt["status"] != "READY_FOR_REVIEW":
            return receipt
        checked, body = store.reviewed_bytes(operation)
        path = output / f"{approval.slot}-{operation}.png"
        try:
            with path.open("xb") as stream:
                stream.write(body)
        except FileExistsError:
            if sha256(bounded_read(path, 5 * 1024 * 1024)).hexdigest() != checked["image_sha256"]:
                raise ValueError("Existing reference preview changed") from None
        print(json.dumps({"operation_id": operation, "status": checked["status"], "preview": str(path)}), flush=True)
    return {"status": "BATCH_READY_FOR_REVIEW", "candidates": len(items)}


def prepare_review(path, bundle):
    spec = VisionBatch.model_validate_json(bounded_read(path, 24_000))
    operations = {approval.operation_id for approval, _ in bundle}
    if {item.image_operation_id for item in spec.items} != operations or any(
        item.operation_id is not None for item in spec.items
    ):
        raise ValueError("The review must cover exactly this standalone Comfy batch")
    return spec


def check_local_review_inputs(manifest, review, receipt, bundle):
    """Match the full offline check list to the original prepared batch."""
    evidence = json.loads(bounded_read(receipt.absolute(), 64_000))
    checks = bounded_read(review.absolute(), 64_000)
    if (evidence["status"] != "PREPARED_NOT_SUBMITTED"
            or sha256(bounded_read(manifest.absolute(), 64_000)).hexdigest() != evidence["manifest_sha256"]
            or sha256(checks).hexdigest() != evidence["vision_checks_sha256"]):
        raise ValueError("The prepared manifest or local review checks changed")
    approved = {(str(approval.story_operation_id), approval.source_sha256) for approval, _ in bundle}
    if approved != {(evidence["story_operation_id"], evidence["source_sha256"])}:
        raise ValueError("The prepared local review belongs to a different story revision")
    items = Batch.validate_json(checks)
    if ({item.image_operation_id for item in items} != {approval.operation_id for approval, _ in bundle}
            or any(item.operation_id is not None for item in items)):
        raise ValueError("The local review must cover exactly this standalone Comfy batch")
    return len(items)


def run_with_idle_releases(store, items, output, input_dir, release):
    """Resume blocked, unsubmitted items after releasing only the dedicated idle cache."""
    result = run(store, items, output, input_dir=input_dir)
    planned = {str(approval.operation_id) for approval, _ in items}
    attempted = set()
    while result.get("reason") == "VRAM_LIMIT":
        operation = result.get("operation_id")
        if (operation not in planned or operation in attempted
                or store.get(operation)["status"] != "NOT_FOUND"):
            break
        finished = sorted(op for op in planned if store.get(op)["status"] == "READY_FOR_REVIEW")
        if not finished:
            break
        attempted.add(operation)
        evidence = output / f"cache-before-{operation}"
        evidence.mkdir(exist_ok=True)
        cleared = release_models(store, *release, evidence, finished)
        if cleared["status"] != "ACCEPTED":
            return {**result, "model_release": cleared}
        sleep(1)
        result = run(store, items, output, input_dir=input_dir)
    return result


def trial_review_gate(items, trial_folder, review_path):
    from development.record_pika_h3_trial_review import verify_review

    result = verify_review(trial_folder, review_path)
    expected = {(str(approval.story_operation_id), approval.source_sha256) for approval, _ in items}
    if expected != {(result["story_operation_id"], result["story_sha256"])}:
        raise ValueError("首尾幀批次與人工選片的故事版本不一致。")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--input-dir", type=Path, help="Automatically lock any bound reference in this input directory")
    parser.add_argument("--release-models-after-batch", type=Path, metavar="COMFY_SESSION",
                        help="Release the dedicated Comfy session's cached models after a verified complete batch")
    parser.add_argument("--release-if-vram-blocked", action="store_true",
                        help="Resume an unsubmitted item after releasing the dedicated idle cache if required")
    parser.add_argument("--review-plan", type=Path,
                        help="Run a saved local image review for this exact batch after Comfy readback")
    parser.add_argument("--local-review-plan", type=Path, help="Verify the prepared offline checks for the entire batch")
    parser.add_argument("--preflight-receipt", type=Path, help="Original manifest and offline review checks digests")
    parser.add_argument("--trial-folder", type=Path, help="Original local H3 trial pair for a gated story batch")
    parser.add_argument("--trial-review", type=Path, help="Human selection receipt required before dispatch")
    parser.add_argument("--preflight-only", action="store_true", help="Check the batch and gate without submitting work")
    args = parser.parse_args()
    try:
        database = (args.data_dir.resolve() / "receipts.sqlite3").as_uri()
        bundle = prepared(args.manifest.resolve())
        review_plan = prepare_review(args.review_plan, bundle) if args.review_plan else None
        if bool(args.local_review_plan) != bool(args.preflight_receipt):
            raise ValueError("Provide both --local-review-plan and --preflight-receipt")
        local_checks = (check_local_review_inputs(args.manifest, args.local_review_plan, args.preflight_receipt, bundle)
                        if args.local_review_plan else None)
        if local_checks is not None and (not args.trial_folder or not args.trial_review):
            raise ValueError("The prepared offline review requires the original trial pair and human receipt")
        if bool(args.trial_folder) != bool(args.trial_review):
            raise ValueError("Provide both --trial-folder and --trial-review")
        trial_review = trial_review_gate(bundle, args.trial_folder.resolve(), args.trial_review) if args.trial_folder else None
        details = {"candidates": len(bundle)}
        if local_checks is not None:
            details["local_review_checks"] = local_checks
        if trial_review and trial_review["status"] == "WAITING_FOR_HUMAN_TRIAL_REVIEW":
            print(json.dumps({**trial_review, **details}), flush=True)
            if not args.preflight_only:
                raise SystemExit(2)
            return
        if args.preflight_only:
            summary = {"status": "BATCH_PREFLIGHT_READY", **details}
            if trial_review:
                summary["selected_operation_id"] = trial_review["selected_operation_id"]
            print(json.dumps(summary), flush=True)
            return
        args.output.mkdir(exist_ok=True)
        input_dir = args.input_dir.resolve() if args.input_dir is not None else None
        release = (check_release_session(args.release_models_after_batch.resolve(), bundle, input_dir)
                   if args.release_models_after_batch else None)
        if args.release_if_vram_blocked and not release:
            raise ValueError("VRAM recovery needs a verified dedicated Comfy session")
        store = ImageCandidates(GPUResourceGuard(database))
        result = (run_with_idle_releases(store, bundle, args.output.resolve(), input_dir, release)
                  if args.release_if_vram_blocked else run(store, bundle, args.output.resolve(), input_dir=input_dir))
        if release and result["status"] == "BATCH_READY_FOR_REVIEW":
            operations = [str(approval.operation_id) for approval, _ in bundle]
            result["model_release"] = release_models(store, *release, args.output.resolve(), operations)
        if review_plan and result["status"] == "BATCH_READY_FOR_REVIEW" and (
            not release or result["model_release"]["status"] == "ACCEPTED"
        ):
            result["vision_review"] = VisionBatches(args.data_dir).submit(review_plan, foreground=True)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps({key: value for key, value in result.items() if key in
                      {"status", "reason", "operation_id", "candidates", "model_release", "vision_review"}}), flush=True)
    if result["status"] != "BATCH_READY_FOR_REVIEW" or (
        release and result["model_release"]["status"] != "ACCEPTED"
    ):
        raise SystemExit(1)
    if review_plan:
        evidence = result["vision_review"]
        if evidence["status"] != "REVIEW_READY" or any(
            item.get("vision", {}).get("status") != "NO_FLAG" for item in evidence["review"]["items"]
        ):
            raise SystemExit(2)


if __name__ == "__main__":
    main()
