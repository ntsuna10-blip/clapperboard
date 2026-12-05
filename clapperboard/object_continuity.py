"""Resolve shot continuity from the shared scene and verify deterministic frame evidence."""
from copy import deepcopy
from hashlib import sha256
import json
import math


def checksum(value):
    if __package__:
        from clapperboard import scene_plan
    else:
        import scene_plan
    return scene_plan.checksum(value)


def validate(plan):
    contract = plan.get("object_continuity")
    if contract is None:
        return
    objects = {row["id"]: row for row in plan["objects"]}
    materials = {row["id"]: row for row in plan["materials"]}
    shots = {row["id"] for row in plan["shots"]}
    protected = set()
    stock_locations = {}
    for row in contract["objects"]:
        identity = row["id"]
        if identity not in objects or identity in protected:
            raise ValueError(f"Object continuity: unknown or duplicate object {identity}")
        if "asset" in objects[identity] and not objects[identity]["asset"].get("sha256"):
            raise ValueError(f"Object continuity: {identity} needs a pinned asset version")
        if set(row["shots"]) - shots or len(set(row["shots"])) != len(row["shots"]):
            raise ValueError(f"Object continuity: {identity} has an unknown shot or duplicate shot")
        if product := row.get("product"):
            if product["packaging_sha256"] != asset_version(objects[identity], materials):
                raise ValueError(f"Object continuity: packaging version does not match asset {identity}")
            location = product["stock_location"]
            if location == identity or location not in objects:
                raise ValueError(f"Object continuity: {identity} has an invalid stock location")
            stock_locations[identity] = location
        protected.add(identity)
    seen = set()
    event_ids = set()
    for event in sorted(contract["changes"], key=lambda item: item["frame"]):
        key = (event["id"], event["frame"])
        if (key[0] not in protected or key[1] >= plan["total_frames"] or key in seen
                or not any(field in event for field in ("visible", "location", "rotation_deg", "event"))):
            raise ValueError("Object continuity: invalid or duplicate timed change")
        if "motion" in objects[key[0]] and any(field in event for field in ("location", "rotation_deg")):
            raise ValueError("Object continuity: a timed transform conflicts with authored motion")
        if change := event.get("event"):
            identity = key[0]
            destination = change.get("stock_location")
            if identity not in stock_locations or change["id"] in event_ids:
                raise ValueError("Object continuity: inventory event needs a tracked unit and a unique event ID")
            if destination is not None and (destination == identity or destination not in objects):
                raise ValueError("Object continuity: inventory event has an invalid stock location")
            stock_locations[identity] = _stock_after(stock_locations[identity], change)
            event_ids.add(change["id"])
        seen.add(key)


def _stock_after(location, event):
    kind, destination = event["kind"], event.get("stock_location")
    if kind == "sale":
        if location is None:
            raise ValueError("Object continuity: cannot sell an item that is not in stock")
        if destination is not None:
            raise ValueError("Object continuity: a sale cannot set a stock destination")
        return None
    if kind == "restock":
        if location is not None or destination is None:
            raise ValueError("Object continuity: a restock needs an out-of-stock item and a stock destination")
    elif destination is None or location is None or destination == location:
        raise ValueError("Object continuity: a transfer needs two distinct stock locations")
    return destination


def verify_approvals(plan, work_root):
    """Bind each timed change to its approval or locked story proof."""
    from clapperboard import director_receipts, story_events

    changes = plan.get("object_continuity", {}).get("changes", ())
    if not changes:
        return
    work_id = json.loads((work_root / "work.json").read_bytes()).get("work_id")
    if not isinstance(work_id, str):
        raise ValueError("Object continuity: work manifest needs a work ID")
    # Older tracked manifests store the display form of the CLI slug.
    work_id = work_id.lower().replace("_", "-")
    for event in changes:
        approval = event["approval"]
        path = director_receipts.attempt_directory(work_id, approval["key"]) / "receipt.json"
        raw = path.read_bytes()
        if path.resolve() != path or sha256(raw).hexdigest() != approval["sha256"]:
            raise ValueError("Object continuity: director approval receipt changed")
        receipt = director_receipts.load(work_id, approval["key"])
        if receipt and receipt["task"] == story_events.TASK:
            story_events.verify(plan, work_root, event, receipt)
            continue
        change_id = checksum({key: value for key, value in event.items() if key != "approval"})
        if (not receipt or receipt["task"] != "art_review"
                or receipt["report"].get("object_change_sha256") != change_id
                or receipt["plan"].get("continuity", {}).get("decision") != "ADOPT"):
            raise ValueError("Object continuity: timed change lacks a matching director ADOPT")


def asset_version(obj, materials):
    if "asset" in obj:
        return checksum(obj["asset"])
    return checksum({"primitive": obj["primitive"], "material": materials[obj["material_id"]]}
                    | ({"recess": obj["recess"]} if "recess" in obj else {}))


def for_shot(plan, shot_id=None):
    contract = plan.get("object_continuity")
    if contract is None:
        return {}
    objects = {row["id"]: row for row in plan["objects"]}
    materials = {row["id"]: row for row in plan["materials"]}
    result = {}
    for row in contract["objects"]:
        identity = row["id"]
        if shot_id is not None and shot_id not in row["shots"]:
            continue
        obj = objects[identity]
        result[identity] = {
            "asset_sha256": asset_version(obj, materials),
            "base": deepcopy({key: obj[key] for key in ("location", "rotation_deg", "scale", "motion", "ground_snap")
                              if key in obj}) | {"visible": True},
            "changes": sorted((deepcopy(change) for change in contract["changes"] if change["id"] == identity),
                              key=lambda change: change["frame"]),
        }
        if "product" in row:
            result[identity]["base"]["product"] = deepcopy(row["product"])
    return result


def at_frame(contract, frame):
    states = {}
    for identity, item in contract.items():
        state = dict(item["base"])
        if "product" in state:
            state["product"] = dict(state["product"])
        for change in item["changes"]:
            if change["frame"] <= frame:
                state.update({key: change[key] for key in ("visible", "location", "rotation_deg") if key in change})
                if event := change.get("event"):
                    stock = state["product"]
                    stock["stock_location"] = _stock_after(stock["stock_location"], event)
        states[identity] = state | {"asset_sha256": item["asset_sha256"]}
    return states


def inventory_at_frame(contract, frame):
    """Count distinct stocked units in the complete, work-wide contract."""
    groups = {}
    for identity, state in at_frame(contract, frame).items():
        if (product := state.get("product")) and product["stock_location"] is not None:
            key = (product["stock_location"], product["sku"], product["packaging_sha256"])
            groups.setdefault(key, []).append(identity)
    return [{"stock_location": location, "sku": sku, "packaging_sha256": packaging,
             "units": sorted(units), "quantity": len(units)}
            for (location, sku, packaging), units in sorted(groups.items())]


def require_generation(renderer, shot_id):
    shot = next((row for row in renderer["shots"] if row["id"] == shot_id), {})
    if shot.get("object_continuity"):
        raise ValueError(f"{shot_id}: protected objects require the deterministic Blender shot")


def current_plan(source, spec):
    from clapperboard import scene_plan
    from clapperboard.storyboard_renderer import source_file

    reference = spec["production"].get("scene_plan")
    if not reference:
        return {}
    path = source_file(source, reference, ".json")
    plan = scene_plan.validate(json.loads(path.read_bytes()), spec["locked"])
    verify_approvals(plan, source)
    return plan


def frame_record(contract, frame, frame_sha256):
    return {"frame": frame, "frame_sha256": frame_sha256, "state": at_frame(contract, frame)}


def apply_frame(scene, contract, frame):
    """Check pinning against the Blender bundle and apply only approved changes."""
    for identity, item in contract.items():
        obj = scene.objects.get("Mesh:" + identity) or scene.objects.get("Asset:" + identity)
        if obj is None or obj.get("clapperboard_asset_version") != item["asset_sha256"]:
            raise ValueError(f"{identity}: missing scene object or wrong asset version")
        def matches(actual, expected):
            return all(math.isclose(a, b, abs_tol=1e-5) for a, b in zip(actual, expected))

        base = item["base"]
        if not matches(obj.scale, base["scale"]):
            raise ValueError(f"{identity}: scene object changed scale")
        if not item["changes"] and "motion" not in base:
            if (obj.hide_render or not matches(obj.location, obj["clapperboard_base_location"])
                    or not matches(obj.rotation_euler, map(math.radians, base["rotation_deg"]))):
                raise ValueError(f"{identity}: scene object changed without director approval")
        if item["changes"]:
            state = at_frame({identity: item}, frame)[identity]
            active = {key for event in item["changes"] if event["frame"] <= frame for key in event}
            changed = {key for event in item["changes"] for key in event}
            if "product" in base and "motion" not in base:
                actual = {"location": matches(obj.location, obj["clapperboard_base_location"]),
                          "rotation_deg": matches(obj.rotation_euler, map(math.radians, base["rotation_deg"])),
                          "visible": not obj.hide_render}
                if any(not matches_base for key, matches_base in actual.items() if key not in changed):
                    raise ValueError(f"{identity}: scene object changed without director approval")
            if "location" in changed:
                obj.location = state["location"] if "location" in active else obj["clapperboard_base_location"]
            if "rotation_deg" in changed:
                obj.rotation_euler = tuple(map(math.radians, state["rotation_deg"]))
            if "visible" in changed:
                obj.hide_render = not state["visible"]


def verify_frame(cache, contract, frame, frame_sha256):
    if not contract:
        return True
    path = cache.with_name(cache.name + ".objects.json")
    try:
        return path.resolve() == path and json.loads(path.read_bytes()) == frame_record(contract, frame, frame_sha256)
    except (OSError, ValueError):
        return False
