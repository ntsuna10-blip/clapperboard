"""Materialize locked episode planning outputs inside the queue transaction."""
import json
import sqlite3

from dispatch import DispatchWorker
from job_queue import (
    EPISODE_BOUND_CAPABILITIES, EPISODE_IMAGE_CAPABILITIES, EPISODE_PLANNING_CAPABILITIES, EPISODE_SOURCE,
    LOCAL_PLAN_NAMESPACE,
)


class EpisodePlanning:
    namespace = LOCAL_PLAN_NAMESPACE
    capabilities = EPISODE_PLANNING_CAPABILITIES | EPISODE_BOUND_CAPABILITIES

    @staticmethod
    def authorize(_job_id, snapshot, node):
        trial = snapshot.get("story_trial")
        if trial and node["kind"] in {"script", "board"} and not node.get("prompt", "").strip():
            return {"source_sha256": trial["source_sha256"]}
        if node["kind"] == "camera" and node.get("prompt", "").strip():
            return None
        if snapshot.get("source") == EPISODE_SOURCE and (node["kind"] != "voice" or snapshot.get("dialogue_track")):
            approval = {"source_sha256": snapshot["episode"]["source_sha256"]}
            if node["kind"] in EPISODE_BOUND_CAPABILITIES:
                binding = snapshot.get("composition_binding")
                if not binding or (node["kind"] == "music" and (not binding.get("music") or node.get("prompt", "").strip())):
                    return None
                approval["composition_operation_id"] = binding["operation_id"]
            if node["kind"] in EPISODE_IMAGE_CAPABILITIES:
                binding = snapshot.get("image_bindings", {}).get(node["id"])
                if binding is None or node.get("prompt", "").strip():
                    return None
                approval["image_binding"] = binding
            if node["kind"] == "voice":
                approval["dialogue_track"] = snapshot["dialogue_track"]
            return approval
        return None

    @staticmethod
    def build(intent, snapshot):
        if trial := snapshot.get("story_trial"):
            payload = {"schema_version": 1, "source_sha256": trial["source_sha256"],
                       "story_operation_id": snapshot["story_operation_id"], "plan_sha256": intent["plan_sha256"]}
            if intent["node"]["kind"] == "script":
                payload["shot"] = trial["shot"]
            else:
                payload.update(script_sha256=intent["inputs"]["script"], fps=trial["fps"],
                               aspect_ratio=trial["aspect_ratio"], shots=[trial["shot"]])
            return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        episode = snapshot["episode"]
        plan = episode["plan"]
        record = {
            "schema_version": 1,
            "source_sha256": episode["source_sha256"],
            "plan_sha256": intent["plan_sha256"],
        }
        if intent["node"]["kind"] == "script":
            record["plan"] = plan
        elif intent["node"]["kind"] == "voice":
            record.update(script_sha256=intent["inputs"]["script"], dialogue_track=snapshot["dialogue_track"])
        elif intent["node"]["kind"] == "camera":
            record.update(
                role="LOCKED_CAMERA_DIRECTION",
                shot_list_sha256=intent["inputs"]["shots"],
                fps=plan["video"]["fps"],
                continuity=plan["continuity"],
                shots=[{
                    "number": shot["number"], "start_frame": shot["start_frame"], "end_frame": shot["end_frame"],
                    "direction": shot["picture"], "references": shot["references"],
                } for shot in plan["shots"]],
            )
        elif intent["node"]["kind"] in EPISODE_IMAGE_CAPABILITIES:
            record.update(role="REUSED_COMFY_IMAGE", image=intent["approval"]["image_binding"], inputs=intent["inputs"])
        elif intent["node"]["kind"] == "music":
            binding = snapshot["composition_binding"]
            record.update(role="LOCKED_COMPOSITION_SCORE", composition_operation_id=binding["operation_id"],
                          bundle_sha256=binding["bundle_sha256"], **binding["music"], inputs=intent["inputs"])
        elif intent["node"]["kind"] == "video":
            binding = snapshot["composition_binding"]
            record.update(role="VERIFIED_COMFY_CUT", composition_operation_id=binding["operation_id"],
                          cut_sha256=binding["cut_sha256"], segments=binding["segments"], inputs=intent["inputs"])
        elif intent["node"]["kind"] == "compose":
            binding = snapshot["composition_binding"]
            record.update(role="REUSED_VERIFIED_COMPOSITION", composition_operation_id=binding["operation_id"],
                          bundle_sha256=binding["bundle_sha256"], files=binding["files"], inputs=intent["inputs"])
        else:
            bindings = snapshot.get("reference_bindings")
            if bindings is not None:
                record["reference_bindings"] = bindings
            record.update(script_sha256=intent["inputs"]["script"], video=plan["video"], shots=[
                {
                    **shot,
                    **({"reference_assets": {ref: bindings[ref] for ref in shot["references"]}} if bindings is not None else {}),
                    "prompt": "\n".join([
                        plan["style"], shot["picture"], *plan["continuity"],
                        *(plan["references"][ref]["brief"] for ref in shot["references"]),
                    ]),
                }
                for shot in plan["shots"]
            ])
        return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def run_episode_planning(jobs, stop):
    adapter = EpisodePlanning()
    worker = DispatchWorker(jobs, adapter)
    while not stop.is_set():
        try:
            if worker.claim(build_local=adapter.build) is not None:
                continue
        except sqlite3.Error:
            # A failed transaction leaves the stage eligible on the next pass.
            pass
        stop.wait(1)
