"""Compare RGB tracks and full-scene object IDs against an isolated-subject reference."""
import argparse
import json
from pathlib import Path

from clapperboard.produce import sha256, write_json


def read(path):
    return json.loads(path.read_bytes())


def pixels(directory, record, expected_size=None):
    from PIL import Image
    import numpy as np
    path = (directory / record["mask"]).resolve(strict=True)
    if path.parent != directory or sha256(path) != record["mask_sha256"]:
        raise ValueError("Mask digest or location changed")
    with Image.open(path) as im:
        if im.mode != "L" or (expected_size and im.size != expected_size):
            raise ValueError("Incompatible mask dimensions or format")
        return np.asarray(im)


def measure(full, isolated, tracking=None):
    import numpy as np
    area = int(isolated.sum())
    seen = int(full.sum())
    if seen:
        visibility = "visible_in_id_pass"
    elif area:
        visibility = "occluded_in_id_pass"
    else:
        visibility = "not_visible_in_either_pass"
    result = {"visibility": visibility, "full_pixels": seen, "isolated_pixels": area}
    if area:
        y, x = np.nonzero(isolated)
        result["isolated_box_xyxy"] = [int(x.min()), int(y.min()), int(x.max()+1), int(y.max()+1)]
    if tracking is not None:
        union = int((tracking | isolated).sum())
        result.update(rgb_track_pixels=int(tracking.sum()),
                      rgb_track_to_isolated_iou=float((tracking & isolated).sum()/union) if union else None)
    return result


def compare(scene, isolation, groups, tracks=None):
    import numpy as np
    full, isolated = read(scene), read(isolation)
    keys = ("config_sha256", "frames_sha256", "object_ids", "worker_sha256")
    if any(full[k] != isolated[k] for k in keys) or full["camera_visible_subset"]:
        raise ValueError("Index passes must share the same full-scene inputs")
    subset = set(isolated["camera_visible_subset"])
    ids = full["object_ids"]
    codes = {}
    for subject, members in groups.items():
        if not members or not set(members) <= subset:
            raise ValueError("All subject parts must be in the isolated pass")
        codes[subject] = [ids[member] for member in members]
    if not codes:
        raise ValueError("Missing subject groups")
    observations = []
    tracked = {}
    if tracks:
        data = read(tracks)
        if data["schema"] != "clapperboard-observed-tracks/1":
            raise ValueError("Expected a track receipt")
        tracked = {(r["shot"], r["frame"], r["sha256"]): r for r in data["frames"]}
        if len(tracked) != len(data["frames"]):
            raise ValueError("Duplicate track frame")
    for a, b in zip(full["records"], isolated["records"], strict=True):
        key = (a["shot"], a["frame"], a["rgb_sha256"])
        if key != (b["shot"], b["frame"], b["rgb_sha256"]):
            raise ValueError("Reference and observation frame differ")
        first = pixels(scene.parent, a)
        size = (first.shape[1], first.shape[0])
        alone = pixels(isolation.parent, b, size)
        row = tracked.pop(key) if tracks else None
        masks = {t["seed_id"]: t for t in row["tracks"]} if row else {}
        subjects = {}
        for subject, codes_for_subject in codes.items():
            mask = pixels(tracks.parent, masks[subject], size) > 0 if subject in masks else None
            subjects[subject] = measure(np.isin(first, codes_for_subject), np.isin(alone, codes_for_subject), mask)
        observations.append({"shot": key[0], "frame": key[1], "rgb_sha256": key[2], "subjects": subjects})
    if tracked:
        raise ValueError("Unmatched track frames")
    return {"schema": "clapperboard-observed-comparison/1", "groups": groups,
            "sources": [{"path": str(p), "sha256": sha256(p)} for p in (scene, isolation, tracks) if p],
            "observations": observations}


def main(argv):
    parser = argparse.ArgumentParser(prog="clapperboard observe compare", description="比較同機位的物件 ID、隔離遮罩與 RGB 追蹤")
    parser.add_argument("scene", type=Path)
    parser.add_argument("isolated", type=Path)
    parser.add_argument("groups", type=Path, help="物件 ID 對應至部件 ID 清單的 JSON")
    parser.add_argument("output", type=Path)
    parser.add_argument("--tracks", type=Path)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    write_json(args.output, compare(args.scene.resolve(), args.isolated.resolve(), read(args.groups),
                                    args.tracks.resolve() if args.tracks else None))
    print(args.output)
