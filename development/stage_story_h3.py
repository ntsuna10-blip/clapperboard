"""Admit, stage or dispatch a formal story shot through the LS4 queue."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from tempfile import TemporaryDirectory

import comfy_h3
from comfy_reconcile import canonical_id, json_sha256
from comfy_submit import (
    BrowserDispatch, LocalApproval, MAX_START_IMAGE_BYTES, attempt_receipt, graph_blocker, pinned_shots, read_local,
    register_approval, submit_registered, valid_media_header,
)
from development.local_comfy_trial import DATA, write_new
from development.plan_pika_h3_production import planned_shot
from development.run_ltx_candidate import start_lock, video_attempt
from episode_library import plain_entry
from gpu_guard import GPUResourceGuard, quiet_hours
from job_queue import JobQueue
from story_production import current_asset, read_source


def admit(jobs, operation, template, number, mode, package):
    source_id = canonical_id(package["story_operation_id"])
    with closing(jobs.connect("ro")) as db:
        db.execute("BEGIN")
        _, draft = read_source(db, source_id)
        if draft is None:
            # An original replay remains queryable even when the story has moved to a newer revision.
            current = jobs.get(operation, verify_artifacts=False)
            if "snapshot" not in current:
                return {"operation_id": operation, "status": "STORY_H3_INPUT_STALE"}
        rows = [row for row in package["shots"] if row["shot"] == number]
        if len(rows) != 1:
            raise ValueError("Expected exactly one prompt record for the selected shot")
        row = rows[0]
        if draft is not None:
            shot, = (shot for shot in draft.shots if shot.number == number)
            planned_shot(row, shot, {})
    return jobs.admit(operation, template, story_operation_id=source_id, story_trial_shot=number,
                      story_video_route={"model": comfy_h3.MODEL, "mode": mode, "prompt": row[mode]["prompt"]})


def stage(jobs, operation, output, input_dir, *, voice=None):
    if not input_dir.is_absolute() or any(plain_entry(path, S_ISDIR) is None for path in (input_dir, *input_dir.parents)):
        raise ValueError("Expected the isolated H3 input directory")
    with closing(jobs.connect("ro")) as db:
        db.execute("BEGIN")
        row = jobs.find(db, operation)
        if row is None or row["status"] not in {"QUEUED", "PAUSED"}:
            raise ValueError("Expected an active H3 story trial")
        snapshot = json.loads(row["snapshot"])
        trial = snapshot["story_trial"]
        route = trial["video_route"]
        node, = (node["id"] for node in snapshot["workflow"]["nodes"] if node["kind"] == "video")
        board = pinned_shots(db, snapshot, operation, node)
        if board is None:
            raise ValueError("Wait for the original queue operation to finish the storyboard node")
        voice_sha256 = sha256(voice).hexdigest() if voice is not None else None
        if voice_sha256 != trial.get("dialogue_sha256"):
            raise ValueError("H3 reference WAV differs from the frozen operation")
        graph = comfy_h3.story_graph(route, trial["assets"], operation, dialogue_sha256=voice_sha256)
        approval = LocalApproval.model_validate_json(json.dumps({
            "operation_id": operation, "node_id": node, "plan_sha256": snapshot["plan_sha256"],
            "graph_sha256": json_sha256(graph), "input_sha256s": {"shots": board["evidence_sha256"]},
            "shot_number": trial["number"], "prompt_node_id": comfy_h3.PROMPT_NODE, "output_node_id": comfy_h3.OUTPUT_NODE,
            "video_spec": {"width": route["width"], "height": route["height"], "fps": route["fps"],
                           "frames": route["native_frames"]},
            "port": comfy_h3.PORT, "comfyui_version": comfy_h3.VERSION, "requested_mib": comfy_h3.reservation_for(route),
            "timeout_seconds": comfy_h3.TIMEOUT, "approval_ref": "Locally adopted story, mode, prompt and references",
        }))
        if reason := graph_blocker(approval, graph, board["payload"], snapshot=snapshot, db=db):
            raise ValueError(reason)
        source = {"story_operation_id": snapshot["story_operation_id"], "story_sha256": trial["source_sha256"]}
        images = {}
        for slot in route["slots"]:
            pin, media = current_asset(db, source, slot)
            if len(media) > MAX_START_IMAGE_BYTES or not valid_media_header(media, "image/png"):
                raise ValueError(f"H3 requires a bounded PNG: {slot}")
            images[comfy_h3.image_filename(pin["asset"]["sha256"])] = media

    if voice is not None:
        images[f"ls4-a2v-{voice_sha256}.wav"] = voice
    for filename, media in images.items():
        destination = input_dir / filename
        try:
            with destination.open("xb") as stream:
                stream.write(media)
        except FileExistsError:
            info = plain_entry(destination, S_ISREG)
            if info is None or info.st_nlink != 1 or read_local(destination, MAX_START_IMAGE_BYTES) != media:
                raise ValueError("Existing H3 media is unsafe or differs from the frozen asset") from None
    result = {"status": "STAGED_NOT_SUBMITTED", "operation_id": operation, "node_id": node,
              "graph_sha256": approval.graph_sha256, "prompt_sha256": route["prompt_sha256"],
              "model": route["model"], "mode": route["mode"], "native_frames": route["native_frames"],
              "delivery_frames": route["delivery_frames"], "seed": route["seed"]}
    if not output.exists():
        with TemporaryDirectory(prefix=".h3-stage-", dir=output.parent) as scratch:
            bundle = Path(scratch) / "bundle"
            bundle.mkdir()
            write_new(bundle / "approval.json", approval.model_dump(mode="json"))
            write_new(bundle / "workflow.json", graph)
            write_new(bundle / "staging.json", result)
            try:
                bundle.rename(output)
            except FileExistsError:
                pass
    saved, saved_graph = read_bundle(output)
    if (saved != approval or saved_graph != graph
            or json.loads(read_local(output / "staging.json", 8192)) != result):
        raise ValueError("Existing H3 approval bundle differs from the original")
    return result


def read_bundle(bundle):
    if (any(plain_entry(path, S_ISDIR) is None for path in (bundle, *bundle.parents))
            or any((entry := plain_entry(bundle / name, S_ISREG)) is None or entry.st_nlink != 1
                   for name in ("approval.json", "workflow.json", "staging.json"))):
        raise ValueError("The H3 approval bundle path is unsafe or missing")
    return (LocalApproval.model_validate_json(read_local(bundle / "approval.json", 8192)),
            json.loads(read_local(bundle / "workflow.json", 65_536)))


def dispatch_story_h3(jobs, guard, operation, node, change, *, bundle=None):
    def blocked(reason):
        return {"operation_id": operation, "status": "BLOCKED", "reason": reason}

    job, prior = video_attempt(jobs, operation, node)
    if (original := attempt_receipt(job, node, change.attempt)) is not None:
        return original
    snapshot = job.get("snapshot", {})
    if (not snapshot.get("story_trial", {}).get("video_route")
            or not any(item["id"] == node and item["kind"] == "video" for item in snapshot["workflow"]["nodes"])):
        return blocked("JOB_OR_NODE_MISMATCH")
    if (job["status"], job["revision"], change.attempt) != (
        "QUEUED", change.revision, 1 if prior is None else prior["attempt"] + 1
    ):
        return blocked("DISPATCH_STATE_CHANGED")
    if jobs.get(operation).get("execution_nodes", {}).get(node, {}).get("state") != "PREFLIGHT_REQUIRED":
        return blocked("NODE_NOT_READY_OR_ALREADY_DISPATCHED")
    if quiet_hours(guard.clock(), comfy_h3.TIMEOUT):
        return blocked("QUIET_HOURS")
    data = Path.from_uri(jobs.db_uri).parent
    runtime = DATA / comfy_h3.SESSION
    try:
        if bundle is None:
            folder = data / "story-h3-staging"
            folder.mkdir(exist_ok=True)
            if plain_entry(folder, S_ISDIR) is None:
                return blocked("STORY_H3_STAGING_UNSAFE")
            bundle = folder / operation
            stage(jobs, operation, bundle, runtime / "input")
        approval, graph = read_bundle(bundle)
        if (str(approval.operation_id), str(approval.node_id)) != (operation, node):
            return blocked("JOB_OR_NODE_MISMATCH")
        registered = register_approval(jobs, approval, graph, expected_revision=change.revision)
        if registered["status"] != "REGISTERED":
            observed = attempt_receipt(jobs.get(operation, verify_artifacts=False), node, change.attempt)
            return observed or registered
        holder = start_lock(data, runtime, bundle, bundle, operation, attempt=change.attempt, guard_owner=True)
    except (OSError, ValueError, TypeError, KeyError) as error:
        if str(error) == "STORY_H3_INPUT_STALE":
            return blocked("STORY_H3_INPUT_STALE")
        return blocked("STORY_H3_STAGING_UNAVAILABLE")
    try:
        return submit_registered(jobs, guard, operation, node,
                                 BrowserDispatch(revision=registered["revision"], attempt=change.attempt))
    finally:
        observed = jobs.get(operation, verify_artifacts=False)
        if attempt_receipt(observed, node, change.attempt) is None and holder.poll() is None:
            holder.terminate()
            holder.wait(timeout=10)


def dispatch(jobs, bundle):
    approval, _ = read_bundle(bundle)
    operation, node = str(approval.operation_id), str(approval.node_id)
    job, _ = video_attempt(jobs, operation, node)
    if "revision" not in job:
        return {"operation_id": operation, "status": job["status"]}
    return dispatch_story_h3(jobs, GPUResourceGuard(jobs.db_uri), operation, node,
                             BrowserDispatch(revision=job["revision"], attempt=1), bundle=bundle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    admission = actions.add_parser("admit")
    admission.add_argument("operation", type=canonical_id)
    admission.add_argument("--template", required=True, type=canonical_id)
    admission.add_argument("--shot", type=int, required=True)
    admission.add_argument("--mode", choices=tuple(comfy_h3.MODES), required=True)
    admission.add_argument("--prompts", type=Path, required=True)
    staging = actions.add_parser("stage")
    staging.add_argument("operation", type=canonical_id)
    staging.add_argument("--bundle", type=Path, required=True)
    sending = actions.add_parser("dispatch")
    sending.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args()
    data = args.data_dir.resolve()
    try:
        uri = (data / "receipts.sqlite3").resolve(strict=True).as_uri()
        jobs = JobQueue(uri)
        if args.action == "admit":
            result = admit(jobs, args.operation, args.template, args.shot, args.mode,
                           json.loads(read_local(args.prompts, 128 * 1024)))
            result.pop("snapshot", None)
        elif args.action == "stage":
            result = stage(jobs, args.operation, args.bundle.absolute(), DATA / comfy_h3.SESSION / "input")
        else:
            result = dispatch(jobs, args.bundle.absolute())
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
