"""Prepare a local LTX approval from the exact first/last images frozen by a story trial."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from uuid import UUID

from comfy_ltx import add_dialogue_guide, add_motion_guides
from comfy_reconcile import json_sha256
from comfy_submit import (
    UNBOUND_START_IMAGE, LocalApproval, graph_blocker, graph_dependencies, pinned_shots, read_local,
)
from development.local_comfy_trial import write_new
from episode_library import plain_entry
from job_queue import JobQueue
from reference_image import STORY_KEYFRAME_MAX_BYTES
from story_production import checked_asset


def stage(jobs, job_id, graph, output, input_dir, port, frames, requested_mib, *, voice=None):
    if not input_dir.is_absolute() or any(plain_entry(path, S_ISDIR) is None for path in (input_dir, *input_dir.parents)):
        raise ValueError("Expected the isolated Comfy input directory")
    with closing(jobs.connect()) as db:
        db.execute("BEGIN")
        job = jobs.find(db, job_id)
        if job is None or job["status"] not in {"QUEUED", "PAUSED"}:
            raise ValueError("Expected an active story trial")
        snapshot = json.loads(job["snapshot"])
        trial = snapshot["story_trial"]
        node_id, = (node["id"] for node in snapshot["workflow"]["nodes"] if node["kind"] == "video")
        storyboard = pinned_shots(db, snapshot, job_id, node_id)
        if storyboard is None:
            raise ValueError("Wait for the local storyboard artifact")
        source = {"story_operation_id": snapshot["story_operation_id"], "story_sha256": trial["source_sha256"]}
        images, evidence = [], []
        for suffix in ("start", "end"):
            pin = trial["assets"][f"shot-{trial['number']:02}-{suffix}"]
            row = db.execute("""
                SELECT slot, operation_id, revision, receipt, media FROM story_asset_receipts_v1 WHERE operation_id=?
            """, (pin["operation_id"],)).fetchone()
            if checked_asset(row, source) != pin or pin["asset"]["media_type"] != "image/png":
                raise ValueError("Missing or changed frozen PNG")
            digest = pin["asset"]["sha256"]
            images.append((f"ls4-i2v-{digest}.png", row[4]))
            evidence.append({**pin["generation"], "sha256": digest})

        nodes = {kind: [key for key, item in graph.items() if item["class_type"] == kind] for kind in (
            "LoadImage", "EmptyLTXVLatentVideo", "LTXVEmptyLatentAudio", "SaveVideo", "LTXVConditioning",
        )}
        load, = nodes["LoadImage"]
        if graph[load]["inputs"]["image"] != UNBOUND_START_IMAGE:
            raise ValueError("Expected an unbound LTX template")
        graph[load]["inputs"]["image"] = images[0][0]
        latent_key, = nodes["EmptyLTXVLatentVideo"]
        audio_key, = nodes["LTXVEmptyLatentAudio"]
        save_key, = nodes["SaveVideo"]
        conditioning, = nodes["LTXVConditioning"]
        positive = graph[conditioning]["inputs"]["positive"][0]
        graph[positive]["inputs"]["text"] = trial["shot"]["prompt"]
        latent = graph[latent_key]["inputs"]
        latent["length"] = frames
        graph[audio_key]["inputs"]["frames_number"] = frames
        graph[save_key]["inputs"]["filename_prefix"] = f"ls4-lantern-trial-{job_id}"
        add_motion_guides(graph, [(frames - 1, images[1][0])])
        inputs = list(images)
        if voice is not None:
            voice_digest = sha256(voice).hexdigest()
            name = f"ls4-a2v-{voice_digest}.wav"
            add_dialogue_guide(graph, name)
            inputs.append((name, voice))
        active = graph_dependencies(graph, save_key)
        graph = {node: definition for node, definition in graph.items() if node in active}
        scale = 2 if any(node["class_type"] == "LTXVLatentUpsampler" for node in graph.values()) else 1
        approval = LocalApproval.model_validate_json(json.dumps({
            "operation_id": job_id, "node_id": node_id, "plan_sha256": snapshot["plan_sha256"],
            "graph_sha256": json_sha256(graph), "input_sha256s": {"shots": storyboard["evidence_sha256"]},
            "shot_number": trial["number"], "prompt_node_id": positive, "output_node_id": save_key,
            "video_spec": {"width": latent["width"] * scale, "height": latent["height"] * scale,
                           "frames": frames, "fps": trial["fps"]},
            "port": port, "comfyui_version": "0.45.0", "requested_mib": requested_mib,
            "timeout_seconds": 420, "approval_ref": "已採用原稿與首尾幀的本機試鏡",
            "start_image_generation": evidence[0],
            "motion_keyframes": [{"frame": frames - 1, "generation": evidence[1]}],
        }))
        if reason := graph_blocker(approval, graph, storyboard["payload"], snapshot=snapshot, db=db):
            raise ValueError(reason)

    for filename, body in inputs:
        path = input_dir / filename
        try:
            with path.open("xb") as stream:
                stream.write(body)
        except FileExistsError:
            info = plain_entry(path, S_ISREG)
            if info is None or info.st_nlink != 1 or sha256(read_local(path, STORY_KEYFRAME_MAX_BYTES)).digest() != sha256(body).digest():
                raise ValueError("Existing trial input differs from the frozen source") from None
    output.mkdir(exist_ok=False)
    write_new(output / "approval.json", approval.model_dump(mode="json"))
    write_new(output / "workflow.json", graph)
    return {"status": "STAGED_NOT_SUBMITTED", "operation_id": job_id, "shot_number": trial["number"],
            "frames": frames, "graph_sha256": approval.graph_sha256}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", type=UUID)
    for path_arg in ("data-dir", "template", "output", "input-dir"):
        parser.add_argument("--" + path_arg, type=Path, required=True)
    parser.add_argument("--port", type=int, choices=(18716, 18717), required=True)
    parser.add_argument("--frames", type=int, required=True)
    parser.add_argument("--requested-mib", type=int, required=True)
    args = parser.parse_args()
    db = (args.data_dir.resolve() / "receipts.sqlite3").as_uri()
    result = stage(JobQueue(db), str(args.operation), json.loads(args.template.read_bytes()), args.output,
                   args.input_dir.resolve(), args.port, args.frames, args.requested_mib)
    print(json.dumps(result))
