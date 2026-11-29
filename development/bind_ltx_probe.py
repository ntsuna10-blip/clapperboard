"""Bind a prepared LTX probe to one real workbench job and an approved Comfy keyframe."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from comfy_reconcile import canonical_id, json_sha256
from comfy_submit import LocalApproval, approved_prompt, bound_prompt_suffix, pinned_local_input, pinned_shots, stage_keyframe
from episode_animatic import bounded_read
from episode_assembly import locked_episode
from job_queue import JobQueue


def bind(jobs, operation, node, candidate, manifest_path, stage, input_dir, output, *, port, requested_mib, timeout,
         reference, comfyui_version="0.45.0", motion_candidates=(), guide_from_dialogue=False, motion_source=None):
    manifest = json.loads(bounded_read(manifest_path, 64_000))
    if manifest["status"] != "UNBOUND_NO_SUBMISSION" or type(manifest["shot"]) is not int or not 1 <= manifest["shot"] <= 15:
        raise ValueError("Expected an unbound LS4 comparison manifest")
    if motion_candidates and len(motion_candidates) != 2:
        raise ValueError("Expected two motion keyframes")
    variant = manifest["variants"][str(stage)]
    basename = variant["workflow"]
    if Path(basename).name != basename:
        raise ValueError("Expected a workflow next to its manifest")
    graph = json.loads(bounded_read(manifest_path.with_name(basename), 512_000))
    if json_sha256(graph) != variant["graph_sha256"]:
        raise ValueError("Prepared probe workflow changed")
    prompt_node = graph[variant["prompt_node"]]
    if sha256(prompt_node["inputs"]["text"].encode()).hexdigest() != manifest["positive_prompt_sha256"]:
        raise ValueError("Prepared prompt hash changed")
    with closing(jobs.connect()) as db:
        db.execute("BEGIN")
        snapshot = locked_episode(db, operation)
        if snapshot["episode"]["source_sha256"] != manifest["source_sha256"]:
            raise ValueError("Probe and workbench episode versions differ")
        shots = pinned_shots(db, snapshot, operation, node)
        if shots is None:
            raise ValueError("Materialize the original storyboard output first")
        inputs = {"shots": shots["evidence_sha256"]}
        for port_name in ("camera", "image"):
            pinned = pinned_local_input(db, snapshot, operation, node, port_name)
            if pinned is not None:
                inputs[port_name] = pinned["evidence_sha256"]
        approval = LocalApproval(
            operation_id=UUID(operation), node_id=UUID(node), plan_sha256=snapshot["plan_sha256"],
            graph_sha256=variant["graph_sha256"], input_sha256s=inputs,
            shot_number=manifest["shot"], output_node_id=variant["output_node"], prompt_node_id=variant["prompt_node"],
            video_spec=variant["video_spec"], port=port, comfyui_version=comfyui_version, requested_mib=requested_mib,
            timeout_seconds=timeout, approval_ref=reference, prompt_profile=manifest["prompt_profile"],
        )
        original = approved_prompt(approval, shots["payload"])
        if original is None or prompt_node["inputs"]["text"] != original:
            raise ValueError("Prepared prompt differs from the pinned shot and profile")
        suffix, reason = bound_prompt_suffix(db, snapshot, approval)
        if reason:
            raise ValueError(reason)
        if suffix:
            prompt_node["inputs"]["text"] = approved_prompt(approval, shots["payload"], prompt_suffix=suffix)
            approval = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
    result = stage_keyframe(jobs, approval, graph, candidate, input_dir, output,
                            motion_candidates=motion_candidates, guide_from_dialogue=guide_from_dialogue,
                            motion_source=motion_source)
    return {**result, "approval": str(output / "approval.json"), "submitted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--job", type=canonical_id, required=True)
    parser.add_argument("--video-node", type=canonical_id, required=True)
    parser.add_argument("--candidate", type=canonical_id, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--stage", type=int, choices=(1, 2), required=True)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--requested-mib", type=int, required=True)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--approval-ref", required=True)
    args = parser.parse_args()
    try:
        store = (args.data_dir.resolve() / "receipts.sqlite3").as_uri()
        result = bind(JobQueue(store), args.job, args.video_node, args.candidate, args.manifest.resolve(),
                      args.stage, args.input_dir.resolve(), args.output, port=args.port, requested_mib=args.requested_mib,
                      timeout=args.timeout, reference=args.approval_ref)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
