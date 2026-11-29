"""Bind existing Comfy images to the locked episode without a new submission."""

from hashlib import sha256
import json
import re

from content_index import digest_json
from reference_image import MAX_BYTES


def pin_comfy_image(db, operation, episode, bindings):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='comfy_reference_candidates_v1'").fetchone() is None:
        return None
    row = db.execute("""
        SELECT approval, evidence_sha256, image, image_sha256 FROM comfy_reference_candidates_v1
        WHERE operation_id=? AND status='READY_FOR_REVIEW'
    """, (operation,)).fetchone()
    if row is None:
        return None
    encoded, evidence, image, digest = row
    if (not isinstance(evidence, str) or not re.fullmatch(r"[a-f0-9]{64}", evidence)
            or not isinstance(image, bytes) or not 0 < len(image) <= MAX_BYTES
            or sha256(image).hexdigest() != digest):
        return None
    try:
        approval = json.loads(encoded)
        slot = approval["slot"]
        if (approval["operation_id"], approval["source_sha256"]) != (operation, episode["source_sha256"]):
            return None
        result = {"operation_id": operation, "sha256": digest, "provider_evidence_sha256": evidence,
                  "approval_sha256": digest_json(approval), "graph_sha256": approval["graph_sha256"],
                  "media_type": "image/png"}
        if slot == "SHOT":
            shot_number = approval["shot_number"]
            if approval["variant"] != "keyframe" or type(shot_number) is not int:
                return None
            shot = next(item for item in episode["plan"]["shots"] if item["number"] == shot_number)
            anchors = [{"slot": ref, "asset_operation_id": bindings[ref]["operation_id"],
                        "sha256": bindings[ref]["sha256"], "media_type": bindings[ref]["media_type"]}
                       for ref in shot["references"]]
            if approval["shot_anchors"] != anchors:
                return None
            if approval.get("keyframe_input"):
                result["keyframe_input"] = approval["keyframe_input"]
            if approval.get("edit_mask"):
                mask = db.execute("SELECT mask FROM comfy_edit_masks_v1 WHERE operation_id=?", (operation,)).fetchone()
                if not mask or sha256(mask[0]).hexdigest() != approval["edit_mask"]["sha256"]:
                    return None
                result["edit_mask"] = {"sha256": approval["edit_mask"]["sha256"], "outside_pixels_verified": True}
            return {**result, "shot_number": shot_number, "anchors": anchors}
        binding = bindings[slot]
        if (binding["generation"], binding["sha256"], binding["media_type"]) != (
                {"engine": "Comfy", "evidence": "Comfy prompt " + operation}, digest, "image/png"):
            return None
        return {**result, "asset_anchor": {"slot": slot, "asset_operation_id": binding["operation_id"],
                                          "sha256": digest, "media_type": "image/png"}}
    except (ValueError, KeyError, TypeError, StopIteration, RecursionError):
        return None


def keyframe_edit_input(binding):
    return {"slot": "EDIT", "operation_id": binding["operation_id"], "shot_number": binding["shot_number"],
            "sha256": binding["sha256"], "media_type": binding["media_type"]}


def edit_source_matches(parent, child):
    if "shot_number" in parent:
        return (parent["shot_number"] == child.get("shot_number")
                and child.get("keyframe_input") == keyframe_edit_input(parent))
    return (parent.get("asset_anchor") in child.get("anchors", ())
            and not child.get("keyframe_input"))


def edit_source_receipt(node_id, binding):
    anchor = ({"keyframe_input": keyframe_edit_input(binding)} if "shot_number" in binding
              else {"asset_anchor": binding["asset_anchor"]})
    return {"node_id": node_id, "operation_id": binding["operation_id"], **anchor}


def image_pin_matches(db, snapshot, node_id):
    binding = snapshot.get("image_bindings", {}).get(node_id)
    return bool(binding and pin_comfy_image(db, binding["operation_id"], snapshot["episode"],
                                            snapshot["reference_bindings"]) == binding)


def generated_image_output(db, snapshot, operation, payload, digest):
    if not isinstance(payload, bytes) or sha256(payload).hexdigest() != digest:
        return None
    try:
        record = json.loads(payload)
        if (record["role"] not in {"GENERATED_COMFY_KEYFRAME", "EDITED_COMFY_KEYFRAME"}
                or (record["plan_sha256"], record["image"]["operation_id"]) != (snapshot["plan_sha256"], operation)):
            return None
        pin = pin_comfy_image(db, operation, snapshot["episode"], snapshot["reference_bindings"])
        if pin and record["role"] == "EDITED_COMFY_KEYFRAME":
            edit = record["edit_source"]
            binding = snapshot["image_bindings"][edit["node_id"]]
            if (edit != edit_source_receipt(edit["node_id"], binding) or not edit_source_matches(binding, pin)
                    or not image_pin_matches(db, snapshot, edit["node_id"])):
                return None
        return pin if pin and pin == record["image"] else None
    except (ValueError, KeyError, TypeError):
        return None
