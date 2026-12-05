"""Optional, deterministic appearance evidence for approved shot representatives."""
from __future__ import annotations

import colorsys
from pathlib import Path
from tempfile import TemporaryDirectory

from clapperboard import art_direction, motion_measure, visual, work
from clapperboard.produce import sha256


def appearance(pixels):
    bins = [0] * 24
    for red, green, blue in zip(pixels[0::3], pixels[1::3], pixels[2::3]):
        hue, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
        if saturation >= 0.25 and value >= 0.16:
            bins[min(int(hue * len(bins)), len(bins) - 1)] += 1
    total = sum(bins)
    return {"chromatic_pixels": total, "hue_histogram": [round(n / total, 6) if total else 0 for n in bins]}


def overlap(first, second):
    if not first["chromatic_pixels"] or not second["chromatic_pixels"]:
        return None
    return round(sum(map(min, first["hue_histogram"], second["hue_histogram"])), 4)


def image_appearance(path, roi):
    x, y, w, h = roi
    # First normalize the canvas so user-specified normalized ROIs do not depend on image dimensions.
    left, top = int(x * 320), int(y * 180)
    width, height = max(1, round((x+w)*320)-left), max(1, round((y+h)*180)-top)
    pixels = motion_measure.preview_pixels(path, 320, 180, crop=(width, height, left, top))
    if len(pixels) != 3 * width * height:
        raise ValueError("Unexpected consistency sample dimensions")
    return appearance(pixels)


def evidence(work_id, kind, anchor_roi, rois, representatives):
    direction = art_direction.active(work.manifest(work_id))
    anchors = art_direction.anchor_references(direction, work.manifest_path(work_id).parent)
    matches = [anchor for anchor in anchors if anchor["kind"] == kind]
    if len(matches) != 1 or len(matches[0]["outputs"]) != 1:
        raise ValueError("Consistency evidence requires one matching adopted anchor image")
    names = {row["id"] for row in representatives}
    if rois.keys() != names:
        raise ValueError("Supply one consistency ROI per approved shot")
    anchor = matches[0]
    reference = anchor["outputs"][0]
    snap = Path(reference["path"])
    reference_stats = image_appearance(snap, anchor_roi)
    inputs = {snap: reference["sha256"], Path(anchor["path"]): anchor["sha256"]}
    rows = []
    for row in representatives:
        path = Path(row["path"])
        stats = image_appearance(path, rois[row["id"]])
        rows.append(row | {"roi": rois[row["id"]], **stats, "hue_overlap": overlap(reference_stats, stats)})
        inputs[path] = row["sha256"]
    if any(sha256(path) != digest for path, digest in inputs.items()):
        raise ValueError("Consistency inputs changed during measurement")
    result = {"method": "24-bin hue histogram intersection on chromatic ROI pixels", "gate": False,
              "anchor": reference | {"receipt": anchor["path"], "receipt_sha256": anchor["sha256"],
                                      "roi": anchor_roi, **reference_stats}, "shots": rows}
    key = visual.digest(visual.stable_json(result).encode("utf-8"))
    folder = work.ROOT / "runs" / "works" / work_id / "visual-evidence" / key
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "representatives.jpg"
    if not path.exists():
        with TemporaryDirectory(dir=folder) as tmp:
            stage = Path(tmp)
            stills = []
            for index, row in enumerate(rows):
                still = stage / f"shot_{index+1:02d}.png"
                work.storyboard_renderer.materialize(Path(row["path"]), still, row["sha256"])
                stills.append(still)
            work.contact_sheet(stills, stage / path.name, stage / "ffmpeg.log")
            (stage / path.name).replace(path)
    digest = sha256(path)
    result["representatives"] = {"path": str(path), "sha256": digest}
    return result, inputs | {path: digest}
