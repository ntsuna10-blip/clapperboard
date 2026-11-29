"""Preflight the first episode cut using the original, verified Comfy attempts."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from pydantic import Field, TypeAdapter, UUID4

from comfy_identity import WEIGHTS
from comfy_reconcile import canonical_id, json_sha256
from comfy_submit import LocalApproval, graph_dependencies, resolve_shot_list
from dispatch import COMFY_NAMESPACE
from episode_animatic import bounded_read
from episode_assets import checked_reference, has_image_generation
from job_queue import EPISODE_SOURCE, JobQueue
from media_runtime import read_verified_video
from production_plan import PlanRecord, read_first_episode


class CutSegment(PlanRecord):
    shot: int = Field(ge=1, le=15)
    provider_job_id: UUID4
    in_frame: int = Field(ge=0, le=2399)
    frames: int = Field(ge=1, le=2112)


def locked_episode(db, job_id):
    row = db.execute("SELECT snapshot FROM production_queue_v1 WHERE operation_id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown LS4 production operation")
    snapshot = json.loads(row[0])
    if snapshot.get("source") != EPISODE_SOURCE or snapshot.get("episode") != read_first_episode():
        raise ValueError("Operation does not use the locked first episode")
    return snapshot


def check_episode_media(db, snapshot):
    episode = snapshot["episode"]
    source = episode["source_sha256"]
    bindings = snapshot.get("reference_bindings", {})
    blockers = []
    for slot in episode["plan"]["references"]:
        binding = bindings.get(slot)
        row = db.execute("""SELECT operation_id, revision, receipt_json, media FROM first_episode_assets
                             WHERE operation_id=? AND source_sha256=? AND slot=?""",
                         (binding["operation_id"], source, slot)).fetchone() if binding else None
        if row is None or checked_reference(row, source_sha256=source, slot=slot) != binding:
            blockers.append("REFERENCE_UNAVAILABLE:" + slot)
        elif not has_image_generation(binding):
            blockers.append("REFERENCE_GENERATOR_UNVERIFIED:" + slot)
    dialogue = snapshot.get("dialogue_track")
    if not dialogue or JobQueue.pin_dialogue(db, dialogue["operation_id"], episode) != dialogue:
        blockers.append("DIALOGUE_UNAVAILABLE")
    return blockers


def render_provenance(db, approval):
    record = {"engine": "ComfyUI", "version": approval.comfyui_version}
    if approval.prompt_profile:
        record["prompt_profile"] = approval.prompt_profile
    if approval.start_image_generation:
        record["start_image"] = approval.start_image_generation.model_dump(mode="json")
    if approval.dialogue_guide:
        record["dialogue_guide"] = approval.dialogue_guide.model_dump(mode="json")
    if approval.motion_video:
        record["motion_video"] = approval.motion_video.model_dump(mode="json")
    registered = db.execute("SELECT 1 FROM sqlite_schema WHERE name='comfy_browser_approvals_v1'").fetchone()
    row = db.execute("SELECT graph FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?",
                     (str(approval.operation_id), str(approval.node_id))).fetchone() if registered else None
    if row is None:
        record["registered_workflow_details"] = "UNAVAILABLE"
        return record
    graph = json.loads(row[0])
    if json_sha256(graph) != approval.graph_sha256:
        raise ValueError("Registered Comfy graph differs from the original shot receipt")
    active = [graph[node] for node in graph_dependencies(graph, approval.output_node_id)]
    record["registered_workflow_details"] = "VERIFIED"
    record["weight_filenames"] = sorted({
        value for node in active for value in node["inputs"].values()
        if isinstance(value, str) and Path(value).suffix.lower() in WEIGHTS
    })
    record["sampling_stages"] = sum(node["class_type"] in {"SamplerCustomAdvanced", "KSampler", "KSamplerAdvanced"}
                                    for node in active)
    record["seeds"] = sorted({value for node in active for field, value in node["inputs"].items()
                              if field in {"seed", "noise_seed"} and type(value) is int})
    return record


def read_clip(db, root, snapshot, segment, shot):
    provider_id = str(segment.provider_job_id)
    row = db.execute("""SELECT * FROM node_dispatch_v1 JOIN verified_artifacts_v1 USING (provider_job_id)
                        WHERE provider_job_id=? AND namespace=? AND status='SUCCEEDED'""",
                     (provider_id, COMFY_NAMESPACE)).fetchone()
    if row is None:
        raise ValueError("An original Comfy video verification receipt is required")
    if row["retry_requested"]:
        raise ValueError("The selected attempt has a pending retry")
    original = locked_episode(db, row["job_id"])
    for slot in shot["references"]:
        if original.get("reference_bindings", {}).get(slot) != snapshot.get("reference_bindings", {}).get(slot):
            raise ValueError("Clip reference versions differ from the selected episode cut")
    intent = json.loads(row["intent"])
    approval = LocalApproval.model_validate_json(json.dumps(intent["approval"]))
    if (str(approval.operation_id), str(approval.node_id), approval.shot_number, approval.plan_sha256) != (
        row["job_id"], row["node_id"], shot["number"], original["plan_sha256"],
    ) or (intent["provider_job_id"], intent["adapter"], intent["node"]["kind"]) != (
        provider_id, COMFY_NAMESPACE, "video",
    ):
        raise ValueError("Comfy attempt does not match its original shot binding")
    _, reason = resolve_shot_list(db, original, approval, None)
    if reason:
        raise ValueError("Original verified shot plan is unavailable: " + reason)
    receipt = json.loads(row["receipt_json"])
    digest = row["evidence_sha256"]
    spec = approval.video_spec
    if (receipt.get("provider_job_id"), receipt.get("sha256"), receipt.get("full_decode"), receipt.get("media_type"),
        receipt.get("video")) != (provider_id, digest, "PASS", "video/mp4", spec.model_dump()):
        raise ValueError("Clip verification receipt does not match its original attempt")
    delivery = snapshot["episode"]["plan"]["video"]
    if spec.fps != delivery["fps"] or spec.width * delivery["height"] != spec.height * delivery["width"]:
        raise ValueError("Clip frame rate or aspect ratio differs from the locked cut")
    if segment.in_frame + segment.frames > spec.frames:
        raise ValueError("Selected interval exceeds the verified Comfy clip")
    if len(read_verified_video(root, digest)) != receipt.get("bytes"):
        raise ValueError("Verified Comfy clip byte count was changed")
    clip = {"sha256": digest, "graph_sha256": approval.graph_sha256, "job_id": row["job_id"],
            "video": spec.model_dump(), "provider_result_sha256": receipt["provider_result_sha256"],
            "render_provenance": render_provenance(db, approval)}
    if approval.motion_keyframes:
        clip["motion_keyframes"] = [item.model_dump(mode="json") for item in approval.motion_keyframes]
    return clip


def check_cut(db, root, job_id, segments):
    snapshot = locked_episode(db, job_id)
    episode = snapshot["episode"]
    blockers = check_episode_media(db, snapshot)
    shots = {shot["number"]: shot for shot in episode["plan"]["shots"]}
    cursor = {number: shot["start_frame"] for number, shot in shots.items()}
    provider_ids = set()
    cut = []
    for segment in segments:
        shot = shots[segment.shot]
        provider = str(segment.provider_job_id)
        if provider in provider_ids:
            raise ValueError("A Comfy attempt may appear only once in a cut")
        provider_ids.add(provider)
        start = cursor[segment.shot]
        end = start + segment.frames
        if end > shot["end_frame"]:
            raise ValueError("Clip selection crosses the locked shot boundary")
        clip = read_clip(db, root, snapshot, segment, shot)
        cut.append({**segment.model_dump(mode="json"), **clip, "start_frame": start, "end_frame": end})
        cursor[segment.shot] = end
    missing = {number: shot["end_frame"] - cursor[number] for number, shot in shots.items()
               if cursor[number] < shot["end_frame"]}
    return {"schema_version": 1, "operation_id": job_id,
            "status": "BLOCKED" if missing or blockers else "READY_FOR_ASSEMBLY",
            "source_sha256": episode["source_sha256"], "plan_sha256": snapshot["plan_sha256"],
            "video": episode["plan"]["video"], "dialogue_track": snapshot.get("dialogue_track"),
            "reference_bindings": snapshot.get("reference_bindings", {}),
            "missing_frames_by_shot": missing, "blockers": blockers,
            "segments": sorted(cut, key=lambda segment: segment["start_frame"])}


def preflight(root, job_id, segments):
    root = root.resolve()
    with closing(sqlite3.connect((root / "receipts.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return check_cut(db, root, job_id, segments)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("operation_id", type=canonical_id)
    parser.add_argument("--selection", type=Path)
    args = parser.parse_args()
    try:
        raw = bounded_read(args.selection, 1024 * 1024) if args.selection else b"[]"
        selections = TypeAdapter(list[CutSegment]).validate_json(raw)
        if len(selections) > 2112:
            raise ValueError("Too many clip selections")
        result = preflight(args.data_dir, args.operation_id, selections)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
