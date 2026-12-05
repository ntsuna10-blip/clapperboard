"""Deterministic patch-displacement evidence for generated motion."""
from __future__ import annotations

import colorsys
import math
from collections import Counter
from pathlib import Path
import subprocess

from clapperboard import headless
from clapperboard.produce import FFMPEG


def compare_framing(planned, observed, width, height):
    if not planned or len(planned) != len(observed):
        raise ValueError("Subject projection must cover every frame")

    def center(box):
        return [(box[i] + box[i + 2]) / 2 for i in range(2)]

    def delta(box, origin):
        return [round(a - b, 2) for a, b in zip(center(box), center(origin))]

    def margins(box):
        return [box[0], box[1], width - box[2], height - box[3]]

    first = observed[0]
    tolerance = max(2, height * 0.025)
    safe = height * 0.02
    rows, edge, unsafe, overshoot, missing = [], [], [], [], []
    for index, (expected, actual) in enumerate(zip(planned, observed)):
        row = {"frame": index, "planned_bounds_px": expected, "observed_bounds_px": actual,
               "planned_delta_px": delta(expected, planned[0])}
        if actual is None:
            missing.append(index)
        else:
            current = margins(actual)
            # A director-planned close crop may intentionally relax a margin on one side.
            if any(value <= 0 < limit for value, limit in zip(current, margins(expected))):
                edge.append(index)
            if any(value < min(safe, limit) for value, limit in zip(current, margins(expected))):
                unsafe.append(index)
            if first is not None:
                row["observed_delta_px"] = delta(actual, first)
                row["position_error_px"] = round(math.dist(row["observed_delta_px"], row["planned_delta_px"]), 2)
                if row["position_error_px"] >= tolerance:
                    overshoot.append(index)
        rows.append(row)
    groups = ((edge, "subject touches an unplanned frame edge"), (unsafe, "subject crosses a framing safety margin"),
              (overshoot, "subject travel differs from the scene plan"), (missing, "subject tracking is uncertain"))
    warnings = [f"{len(indices)} frame(s): {message}" for indices, message in groups if indices]
    if first is None:
        warnings.append("Subject displacement unavailable because the first frame could not be tracked")
    return {"status": "measured" if len(missing) < len(planned) else "unavailable", "warnings": warnings,
            "edge_frames": edge, "unsafe_frames": unsafe, "deviation_frames": overshoot, "untracked_frames": missing,
            "tolerance_px": tolerance, "safety_margin_px": safe, "frames": rows,
            "peak_position_error_px": max((row["position_error_px"] for row in rows if "position_error_px" in row), default=None)}


def preview_pixels(path, width, height, *, pixel_format="rgb24", crop=None):
    filters = f"scale={width}:{height}:flags=area,format={pixel_format}"
    if crop is not None:
        filters += ",crop=" + ":".join(map(str, crop)) + ":exact=1"
    return subprocess.run(
        [str(FFMPEG), "-v", "error", "-nostdin", "-i", str(path), "-frames:v", "1",
         "-vf", filters, "-f", "rawvideo", "-threads", "1", "pipe:1"],
        capture_output=True, check=True, timeout=30, **headless.options()).stdout


def rgb_preview(path, width, height):
    pixels = preview_pixels(path, width, height)
    if len(pixels) != width * height * 3:
        raise ValueError("Unexpected RGB frame size")
    return pixels


def chromatic_hue(red, green, blue):
    bright, dark = max(red, green, blue), min(red, green, blue)
    if bright < 90 or bright - dark < bright * 0.50:
        return None
    hue, _, _ = colorsys.rgb_to_hsv(red, green, blue)
    return int(hue * 24) % 24


def subject_components(pixels, width, height, hue):
    mask = set()
    for i, rgb in enumerate(zip(pixels[0::3], pixels[1::3], pixels[2::3])):
        value = chromatic_hue(*rgb)
        if value is not None and (value - hue + 2) % 24 <= 4:
            mask.add(i)
    components = []
    while mask:
        i = mask.pop()
        queue = [i]
        xs, ys = [], []
        for i in queue:
            x, y = i % width, i // width
            xs.append(x)
            ys.append(y)
            for neighbor in (i - width, i + width, i - 1 if x else -1, i + 1 if x + 1 < width else -1):
                if neighbor in mask:
                    mask.remove(neighbor)
                    queue.append(neighbor)
        if len(queue) >= 6:
            components.append(([min(xs), min(ys), max(xs) + 1, max(ys) + 1], len(queue)))
    return components


def measure_framing(frames, reference, width, height, projected, *, reflection_start=None):
    method = "dominant chromatic component from formal start image versus Blender-projected subject mesh"
    try:
        if not projected or len(projected) != len(frames):
            raise ValueError("no complete Blender projection for the shot subject")
        w = min(width, 320)
        h = max(1, round(height * w / width))
        visible_height = h
        if reflection_start is not None:
            if not max(box[3] for box in projected) < reflection_start < 1:
                raise ValueError("Reflection boundary must be below the planned subject")
            visible_height = min(h, math.ceil(reflection_start * h))
        x0, y0, x1, y1 = projected[0]
        pixels = rgb_preview(reference, w, h)
        hues = Counter()
        for y in range(max(0, int((y0 * 3 + y1) * h / 4)), min(h, math.ceil((y0 + y1 * 3) * h / 4))):
            for x in range(max(0, int((x0 * 3 + x1) * w / 4)), min(w, math.ceil((x0 + x1 * 3) * w / 4))):
                i = (y * w + x) * 3
                hue = chromatic_hue(*pixels[i:i + 3])
                if hue is not None:
                    hues[hue] += 1
        if sum(hues.values()) < 6:
            raise ValueError("formal reference has no distinct chromatic subject in the projected region")
        hue = max(sorted(hues), key=lambda value: sum(hues[(value + shift) % 24] for shift in (-1, 0, 1)))
        expected = [round(value * scale, 2) for value, scale in zip(projected[0], (w, h, w, h))]
        previous = expected
        boxes = []
        for path in frames:
            def score(candidate):
                box, area = candidate
                size = max(1, (previous[2] - previous[0]) * (previous[3] - previous[1]))
                offset = math.hypot((box[0] + box[2] - previous[0] - previous[2]) / 2,
                                    (box[1] + box[3] - previous[1] - previous[3]) / 2)
                return abs(math.log(max(1, area) / (size * 0.66))) + offset / math.sqrt(size) * 2

            pixels = rgb_preview(path, w, h)[:visible_height * w * 3]
            candidates = subject_components(pixels, w, visible_height, hue)
            best = min(candidates, key=lambda value: (score(value), value[0]), default=None)
            if best is None or score(best) > 2.2:
                boxes.append(None)
                continue
            previous = best[0]
            boxes.append([round(value * scale, 2) for value, scale in zip(previous, (width/w, height/h, width/w, height/h))])
        planned = [[round(value * scale, 2) for value, scale in zip(box, (width, height, width, height))] for box in projected]
        result = compare_framing(planned, boxes, width, height) | {"method": method, "analysis_size": [w, h], "hue_bin": hue}
        if reflection_start is not None:
            mask_y = round(visible_height * height / h, 2)
            masked = [i for i, box in enumerate(boxes) if box and box[3] >= mask_y]
            result["reflection_mask"] = {"start_y": reflection_start, "unmeasured_bottom_frames": masked}
            if masked:
                result["warnings"].append(f"{len(masked)} frame(s): subject bottom intersects the reflection boundary")
        return result
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "method": method, "warnings": [f"Motion framing unavailable: {exc}"]}


def track_patch(source, target, width, height, box):
    """Compare brightness-normalized patches and return a displacement and similarity."""
    x, y, w, h = box
    stride = max(1, max(w, h) // 14)
    points = [(dx, dy) for dy in range(0, h, stride) for dx in range(0, w, stride)]

    def sample(image, left, top):
        values = [image[(top + dy) * width + left + dx] for dx, dy in points]
        mean = sum(values) / len(values)
        return [value - mean for value in values]

    template = sample(source, x, y)
    norm = math.sqrt(sum(value * value for value in template))
    if norm == 0:
        return {"dx": None, "dy": None, "correlation": None}
    left, right = max(-x, -width // 4), min(width - x - w, width // 4)
    top, bottom = max(-y, -height // 5), min(height - y - h, height // 5)

    def score(dx, dy):
        values = sample(target, x + dx, y + dy)
        size = math.sqrt(sum(value * value for value in values))
        return sum(a * b for a, b in zip(template, values)) / (norm * size) if size else -1.0

    similarity, dx, dy = max(
        ((score(dx, dy), dx, dy) for dy in range(top, bottom + 1) for dx in range(left, right + 1)),
        key=lambda row: (row[0], -abs(row[1]) - abs(row[2])),
    )
    return {"dx": dx, "dy": dy, "correlation": round(similarity, 4)}


def measure(frames: list[Path], width: int, height: int, rois: dict) -> dict:
    preview_width = min(width, 320)
    preview_height = max(1, round(height * preview_width / width))
    source_indices = sorted({0, len(frames) // 2, len(frames) - 1})
    sx, sy = width / preview_width, height / preview_height

    def read(path):
        pixels = preview_pixels(path, preview_width, preview_height, pixel_format="gray")
        if len(pixels) != preview_width * preview_height:
            raise ValueError("Unexpected grayscale frame size")
        return pixels

    try:
        previews = [read(frames[index]) for index in source_indices]
        tracks = {}
        for name, (x, y, w, h) in rois.items():
            left, top = int(x * preview_width), int(y * preview_height)
            box = (left, top, max(1, round((x + w) * preview_width) - left),
                   max(1, round((y + h) * preview_height) - top))
            tracks[name] = []
            for index, preview in zip(source_indices, previews):
                match = track_patch(previews[0], preview, preview_width, preview_height, box)
                tracks[name].append(dict(frame=index, correlation=match["correlation"],
                                         dx=round(match["dx"] * sx, 2) if match["dx"] is not None else None,
                                         dy=round(match["dy"] * sy, 2) if match["dy"] is not None else None))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "error": str(exc)}
    relative = []
    for foreground, subject in zip(tracks.get("foreground", ()), tracks.get("subject", ())):
        if foreground["dx"] is not None and subject["dx"] is not None:
            relative.append({"frame": foreground["frame"], "dx": round(foreground["dx"] - subject["dx"], 2),
                             "dy": round(foreground["dy"] - subject["dy"], 2)})
    return {"status": "measured", "method": "normalized grayscale patch correlation against frame 0",
            "units": "output pixels, positive right/down", "analysis_size": [preview_width, preview_height],
            "rois": rois, "tracks": tracks, "foreground_minus_subject": relative}
