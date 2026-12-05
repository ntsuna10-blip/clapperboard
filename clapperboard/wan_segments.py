"""Verified Wan segment continuation and advisory seam measurements."""
from pathlib import Path
import math
import shutil
import subprocess

from clapperboard import motion_measure, visual, work
from clapperboard.produce import sha256


def seam_metrics(before, after, width, height, roi=None):
    def summarize(rgb):
        histogram = [[0] * 16 for _ in range(3)]
        grey = bytearray()
        for pixel in zip(rgb[::3], rgb[1::3], rgb[2::3]):
            for bins, value in zip(histogram, pixel):
                bins[value // 16] += 1
            r, g, b = pixel
            grey.append((54*r + 183*g + 19*b) // 256)
        return histogram, grey

    a, left = summarize(before)
    b, right = summarize(after)
    distance = sum(abs(x-y) for u, v in zip(a, b) for x, y in zip(u, v)) / (6 * len(left))
    brightness = (sum(right) - sum(left)) / len(left)
    warnings = []
    if distance > 0.2:
        warnings.append("color histogram jump")
    if abs(brightness) > 12:
        warnings.append("mean luminance jump")
    subject = {"status": "UNTRACKED"}
    if roi:
        x, y, w, h = roi
        l, t = int(x * width), int(y * height)
        box = l, t, max(1, round((x+w)*width)-l), max(1, round((y+h)*height)-t)
        match = motion_measure.track_patch(left, right, width, height, box)
        if match["correlation"] is not None and match["correlation"] >= 0.65:
            subject = {"status": "MEASURED", **match}
            if math.hypot(match["dx"], match["dy"]) > height * 0.05:
                warnings.append("subject position jump")
    if subject["status"] == "UNTRACKED":
        warnings.append("subject displacement unavailable")
    return {"histogram_distance": round(distance, 4), "luminance_delta_255": round(brightness, 2),
            "subject": subject, "analysis_size": [width, height], "warnings": warnings}


def checked_previous(prior, segments, identity, redo):
    if not 1 <= redo <= len(segments):
        raise ValueError("Segment number is outside the shot")
    raw = prior / "receipt.json"
    old = visual.load(raw)
    if any(old.get(key) != value for key, value in identity.items()):
        raise ValueError("Previous segment run has different locked inputs; retain the original settings and seed")
    records = old.get("segments", [])
    if [(row["first_frame"], row["last_frame"]) for row in records] != segments:
        raise ValueError("Previous segment boundaries differ")
    verified = []
    for index, row in enumerate(records, 1):
        path = work.external_path(prior, row["receipt"])
        if sha256(path) != row["receipt_sha256"]:
            raise ValueError("Previous segment receipt changed")
        piece = visual.load(path)
        if sha256(path.with_name("workflow.json")) != piece["workflow_sha256"]:
            raise ValueError("Previous segment workflow changed")
        if len(piece["outputs"]) != row["last_frame"] - row["first_frame"] + 1:
            raise ValueError("Previous segment has incorrect output length")
        if index != redo:
            for frame in piece["outputs"]:
                if sha256(work.external_path(path.parent, frame["path"])) != frame["sha256"]:
                    raise ValueError("A retained segment frame changed")
        verified.append((path, piece))
    return verified


def generate(run, segments, keys, identity, render, *, prior=None, redo=None, segment_seed=None,
             subject_roi=None, projected=(), start_only=False, segment_start=None):
    if segment_start is not None and prior is None:
        raise ValueError("A replacement segment start requires a segment revision")
    old = checked_previous(prior.resolve(), segments, identity, redo) if prior else None
    cloud = identity["params"].get("visual_backend") == "comfy-cloud"
    run.mkdir(parents=True, exist_ok=cloud)
    records, outputs, seams = [], [], []
    seed = identity["params"]["seed"]
    width = min(160, identity["params"]["width"])
    height = max(1, round(width * identity["params"]["height"] / identity["params"]["width"]))
    for index, (first, last) in enumerate(segments, 1):
        directory = run / f"segment-{index}"
        receipt = directory / "receipt.json"
        reused = old is not None and redo != index
        if reused:
            source, piece = old[index - 1]
            directory.mkdir(exist_ok=cloud)
            for row in piece["outputs"]:
                target = work.external_path(directory, row["path"])
                if target.is_file() and cloud:
                    if sha256(target) != row["sha256"]:
                        raise ValueError("Resumed cloud segment contains a different source frame")
                else:
                    work.storyboard_renderer.materialize(work.external_path(source.parent, row["path"]), target, row["sha256"])
            shutil.copyfile(source, receipt)
            shutil.copyfile(source.with_name("workflow.json"), receipt.with_name("workflow.json"))
        else:
            previous = (outputs[-1] | {"path": str(run / outputs[-1]["path"])}) if outputs else None
            refs = [segment_start if segment_start is not None and index == redo else keys.get(first, previous)]
            if not start_only and last in keys:
                refs.append(keys[last])
            piece = render(directory, refs, last - first + 1, seed if segment_seed is None else segment_seed)
            visual.save(receipt, piece)
        if len(piece["outputs"]) != last - first + 1:
            raise ValueError("Wan segment length differs from the locked timeline")
        records.append({"first_frame": first, "last_frame": last, "reused": reused,
                        "receipt": receipt.relative_to(run).as_posix(), "receipt_sha256": sha256(receipt),
                        "workflow_sha256": piece["workflow_sha256"], "metrics": piece["metrics"]})
        selected = piece["outputs"][1:] if outputs else piece["outputs"]
        if outputs:
            try:
                previews = [motion_measure.rgb_preview(path, width, height) for path in
                            (run / outputs[-1]["path"], directory / selected[0]["path"])]
                roi = subject_roi
                if roi is None and first < len(projected):
                    x, y, right, bottom = (max(0, min(1, value)) for value in projected[first])
                    if right > x and bottom > y:
                        roi = x, y, right - x, bottom - y
                evidence = seam_metrics(*previews, width, height, roi) | {"subject_roi": roi}
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                evidence = {"warnings": [f"seam measurement unavailable: {exc}"]}
            seams.append({"before_frame": first, "after_frame": first + 1, **evidence})
        outputs.extend(row | {"path": (directory.relative_to(run) / row["path"]).as_posix()} for row in selected)
    if len(outputs) != identity["params"]["frames"]:
        raise ValueError("Joined Wan length differs from the locked timeline")
    measured = [row["metrics"] for row in records if not row["reused"]]
    return {**identity, "schema": 1, "engine": "comfy-cloud" if cloud else "comfyui", "purpose": visual.FORMAL_VISUAL,
            "decision": {"state": "PENDING", "locks": {}}, "outputs": outputs, "segments": records,
            "seam_evidence": {"gate": False, "seams": seams, "subject_roi": subject_roi,
                              "warnings": [f"Seam {row['after_frame']}: {warning}"
                                           for row in seams for warning in row["warnings"]]},
            "metrics": {"elapsed_seconds": round(sum(m["elapsed_seconds"] for m in measured), 2),
                        "peak_gpu_used_mib": max((m["peak_gpu_used_mib"] for m in measured
                                                 if m["peak_gpu_used_mib"] is not None), default=None),
                        "gpu_baseline_mib": measured[0]["gpu_baseline_mib"]}}
