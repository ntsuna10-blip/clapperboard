"""Bind a scripted sale to an existing, immutable storyboard beat."""
from copy import deepcopy
from hashlib import sha256 as sha_bytes
import json
import re

from clapperboard import director_receipts, object_continuity, scene_plan, work
from clapperboard.produce import sha256


TASK = "locked_story_event"


def _beat(plan, shot_id, frame):
    shot = next((shot for shot in plan["shots"] if shot["id"] == shot_id), None)
    if shot and shot["start"] <= frame < shot["end"]:
        return next((beat for beat in shot.get("beats", ()) if beat["frame"] == frame), None)
    return None


def _proof(plan, locked_plan, event, shot_id):
    frame = event["frame"]
    beat = _beat(locked_plan, shot_id, frame)
    note = beat["note"].lower() if beat else ""
    # Only an explicit positive dispensing action qualifies for automatic proof.
    if (event.get("event", {}).get("kind") != "sale" or beat != _beat(plan, shot_id, frame)
            or not re.search(r"\b(?:rolls out|dispenses|is dispensed)\b", note)
            or re.search(r"\b(?:no|not|never|fails?)\b", note)):
        raise ValueError("Sale needs a matching locked dispensing beat")
    contract = object_continuity.for_shot(plan)
    unit = event["id"]
    before = object_continuity.at_frame(contract, frame - 1)[unit]["product"]
    after = object_continuity.at_frame(contract, frame)[unit]["product"]
    if before["stock_location"] is None or after != before | {"stock_location": None}:
        raise ValueError("Sale needs a stocked unit with unchanged packaging")

    def quantity(at):
        return sum(row["quantity"] for row in object_continuity.inventory_at_frame(contract, at)
                   if all(row[key] == value for key, value in before.items()))

    stock_before, stock_after = quantity(frame - 1), quantity(frame)
    if stock_after != stock_before - 1:
        raise ValueError("Locked sale must reduce inventory by exactly one")
    return {"shot": shot_id, "beat": beat, "quantity": {"before": stock_before, "after": stock_after}}


def authorize_sale(work_id, candidate, event, shot_id):
    """Record core validation of an unsigned sale without making an artistic decision."""
    spec = work.manifest(work_id)
    root = work.manifest_path(work_id).parent.resolve()
    source = work.external_path(root, spec["production"]["scene_plan"])
    locked = spec["locked"]
    raw = source.read_bytes()
    locked_plan = scene_plan.validate(json.loads(raw), locked)
    plan = deepcopy(candidate)
    plan["object_continuity"]["changes"].append(event | {"approval": {"key": "0" * 64, "sha256": "0" * 64}})
    scene_plan.validate(plan, locked)
    report = _proof(plan, locked_plan, event, shot_id) | {
        "source": {"path": source.relative_to(root).as_posix(), "sha256": sha_bytes(raw).hexdigest()},
        "object_change_sha256": scene_plan.checksum(event),
    }
    key = director_receipts.key(work_id, TASK, report)
    director_receipts.save(work_id, key, TASK, {"event": event}, report, create_only=True)
    path = director_receipts.attempt_directory(work_id, key) / "receipt.json"
    return {"key": key, "sha256": sha256(path)}


def verify(plan, root, change, receipt):
    report = receipt["report"]
    reference = report["source"]
    path = work.external_path(root.resolve(), reference["path"])
    raw = path.read_bytes()
    event = {key: value for key, value in change.items() if key != "approval"}
    if (sha_bytes(raw).hexdigest() != reference["sha256"] or receipt["plan"].get("event") != event
            or report["object_change_sha256"] != scene_plan.checksum(event)):
        raise ValueError("Locked story event receipt or source changed")
    proof = _proof(plan, json.loads(raw), event, report["shot"])
    if any(report[key] != value for key, value in proof.items()):
        raise ValueError("Locked story event proof changed")
