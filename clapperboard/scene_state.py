"""State and editing scope compiled from the existing scene plan."""
import math


STRATEGIES = ("deterministic-first", "hybrid", "generative-first")


def validate(plan):
    objects = {obj["id"]: obj for obj in plan["objects"]}
    for identity, obj in objects.items():
        seen = {identity}
        parent = obj.get("parent")
        while parent:
            if parent in seen:
                raise ValueError(f"{identity}: hierarchy cycle")
            if parent not in objects:
                raise ValueError(f"{identity}: unknown object parent {parent}")
            seen.add(parent)
            parent = objects[parent].get("parent")
        if "rig" in obj and not (obj.get("asset", {}).get("sha256") and
                                 obj["asset"]["path"].lower().endswith(".blend")):
            raise ValueError(f"{identity}: a rig requires a pinned Blender asset")
        if "physics" in obj and "asset" in obj:
            raise ValueError(f"{identity}: asset physics is authored in its pinned Blender asset")

    for shot in plan["shots"]:
        strategy = shot.get("production_strategy")
        if not strategy:
            continue
        entries = strategy["allow"]
        if strategy["mode"] == "deterministic-first" and entries:
            raise ValueError(f"{shot['id']}: a deterministic-first strategy requires an empty edit scope")
        if strategy["mode"] != "deterministic-first" and not entries:
            raise ValueError(f"{shot['id']}: a generative strategy requires an explicit edit scope")
        for entry in entries:
            identity = entry.get("object")
            region = entry.get("region")
            if identity is not None and identity not in objects:
                raise ValueError(f"{shot['id']}: unknown object in edit scope: {identity}")
            if identity is None and region is None:
                raise ValueError(f"{shot['id']}: edit scope must name an object or a bounding rectangle")
            if region is not None:
                x, y, width, height = region
                if min(width, height) <= 0 or max(x + width, y + height) > 1.0 + 1e-9:
                    raise ValueError(f"{shot['id']}: edit scope rectangle is empty or outside the frame")


def authority(plan):
    """The renderer and receipts pin the same authored objects, cameras and timing."""
    if __package__:
        from clapperboard import scene_plan
    else:
        import scene_plan

    return scene_plan.checksum({key: plan[key] for key in (
        "fps", "resolution", "total_frames", "engine", "world", "materials",
        "objects", "lights", "shots", "object_continuity") if key in plan})


def h3_shot_pins(plan, shot):
    """Bind H3 to the shared world and to just this shot's authored inputs."""
    from clapperboard.produce import digest

    cues = [cue for cue in plan.get("audio_cues", ()) if shot["start"] <= cue["frame"] < shot["end"]]
    return {
        "h3_shared_sha256": digest({key: value for key, value in plan.items() if key not in {"shots", "audio_cues"}}),
        "shot_sha256": digest({"shot": shot, "audio_cues": cues}),
    }


def is_authored(plan):
    return (any(any(key in obj for key in ("physics", "parent", "rig")) for obj in plan["objects"])
            or any("production_strategy" in shot for shot in plan["shots"])
            or any("product" in item for item in plan.get("object_continuity", {}).get("objects", ())))


def requires_scoped_generation(shot):
    strategy = shot.get("production_strategy")
    if strategy is None:
        return False
    return strategy["mode"] != "generative-first" or not any(
        "object" not in entry and entry.get("region") == [0, 0, 1, 1] for entry in strategy["allow"])


def required_masks(strategy, protected):
    return sorted(set(protected) | {entry["object"] for entry in strategy["allow"] if "object" in entry})


def persistent_ids(plan, additional=()):
    """A protected assembly includes its descendants across the whole timeline."""
    selected = {entry["id"] for entry in plan.get("object_continuity", {}).get("objects", ())} | set(additional)
    while selected:
        children = {obj["id"] for obj in plan.get("objects", ()) if obj.get("parent") in selected}
        if children <= selected:
            break
        selected.update(children)
    return sorted(selected)


def protected_masks(masks, protected, through):
    return {name: bytes(a | b for a, b in zip(masks[name], through[name], strict=True))
            if name in through else masks[name] for name in protected}


def scope_mask(strategy, width, height, masks, protected=(), through=None, *, allow_empty=False):
    size = width * height
    for identity in required_masks(strategy, protected):
        if identity not in masks or len(masks[identity]) != size:
            raise ValueError(f"Missing or invalid Blender object mask: {identity}")

    result = bytearray(size)
    through = through or {}
    if any(len(mask) != size for mask in through.values()):
        raise ValueError("Transmission mask does not match the control frame")
    forbidden = list(protected_masks(masks, protected, through).values())
    for entry in strategy["allow"]:
        x, y, span_x, span_y = entry.get("region", (0, 0, 1, 1))
        left, top = math.ceil(width * x), math.ceil(height * y)
        right, bottom = math.floor(width * (x + span_x) + 1e-9), math.floor(height * (y + span_y) + 1e-9)
        identity = entry.get("object")
        wanted = masks.get(identity)
        for row in range(top, bottom):
            for column in range(left, right):
                index = row * width + column
                if (wanted is None or wanted[index] == 255) and not any(m[index] for m in forbidden):
                    result[index] = 255
    if not allow_empty and not any(result):
        raise ValueError("The edit scope has no authorized visible pixels in this frame")
    return bytes(result)


def composite(base, generated, mask, protected=None):
    """Apply a hard mask and count rejected changes in the untrusted generated image."""
    if len(base) != len(generated) or len(base) != len(mask) * 3:
        raise ValueError("Compositing requires matching RGB images and one byte per mask pixel")
    patched = bytearray(base)
    outside = 0
    changed = bytearray(len(mask)) if protected else None
    for pixel, allowed in enumerate(mask):
        start = pixel * 3
        stop = start + 3
        different = generated[start:stop] != base[start:stop]
        if changed is not None and different:
            changed[pixel] = 1
        if allowed == 255:
            patched[start:stop] = generated[start:stop]
        elif different:
            outside += 1
    proof = {"authorized_pixels": mask.count(255), "candidate_changes_outside_scope": outside,
             "output_changes_outside_scope": 0}
    if protected:
        proof["protected_objects"] = {}
        for name, layer in protected.items():
            if len(layer) != len(mask) or any(value and allowed for value, allowed in zip(layer, mask, strict=True)):
                raise ValueError(f"Edit mask overlaps protected object or dimensions differ: {name}")
            proof["protected_objects"][name] = {
                "candidate_changed_pixels": sum(drift for value, drift in zip(layer, changed, strict=True) if value),
                "output_changed_pixels": 0,
            }
    return bytes(patched), proof
