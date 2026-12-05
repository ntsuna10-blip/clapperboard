"""Low-resolution reference motion evidence for an explicitly selected frame span."""
from fractions import Fraction
from hashlib import sha256 as digest
from pathlib import Path
import json
import subprocess
import time

from clapperboard import ai_review, headless, work
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, sha256, write_json

WIDTH, HEIGHT = 96, 54
PIXELS = WIDTH * HEIGHT
SCHEMA = "clapperboard-reference-motion/1"
PROMPT_NAME = "motion-reference"


def summarize(raw, start):
    if len(raw) < 2 * PIXELS or len(raw) % PIXELS:
        raise ProduceError("Motion evidence needs at least two complete frames")
    counts = [0] * PIXELS
    samples = 0
    breaks = []
    previous = raw[:PIXELS]
    for offset in range(PIXELS, len(raw), PIXELS):
        current = raw[offset:offset + PIXELS]
        delta = [abs(a - b) for a, b in zip(previous, current, strict=True)]
        previous = current
        if sum(d >= 32 for d in delta) >= 0.65 * PIXELS:
            breaks.append(start + offset // PIXELS)
            continue
        samples += 1
        for position, d in enumerate(delta):
            counts[position] += d >= 12
    heat = [n / max(samples, 1) for n in counts]
    regions = []
    for row in range(3):
        for column in range(4):
            x, y, w, h = column * 24, row * 18, 24, 18
            values = [heat[j * WIDTH + i] for j in range(y, y+h) for i in range(x, x+w)]
            regions.append({"column": column, "row": row, "activity": round(sum(values) / len(values), 5)})
    regions.sort(key=lambda cell: -cell["activity"])
    return heat, {"valid_pairs": samples, "possible_cuts_excluded": breaks, "regions": regions}


def board(raw, heat):
    middle = len(raw) // PIXELS // 2 * PIXELS
    gray = raw[middle:middle + PIXELS]
    pixels = bytearray()
    for row in range(HEIGHT):
        sl = slice(row * WIDTH, (row + 1) * WIDTH)
        for lum in gray[sl]:
            pixels.extend((lum, lum, lum))
        for value in heat[sl]:
            hot = min(1., value * 4)
            pixels.extend((round(240 * hot), round(220 * hot * hot), round(24 * (1 - hot))))
    return f"P6\n{WIDTH * 2} {HEIGHT}\n255\n".encode("ascii") + pixels


def path_for(run, shot):
    if not run.is_relative_to(work.ROOT / "runs" / "works") or run.name != "render":
        return None
    return work.external_path(run.parents[1], f"motion-evidence/{run.parent.name}/{shot}/receipt.json")


def read(run, shot, representative):
    receipt = path_for(run, shot)
    if receipt is None or not receipt.is_file():
        return None
    try:
        data = json.loads(receipt.read_bytes())
        if data["schema"] != SCHEMA or data["representative"] != representative:
            return None
        image = work.external_path(receipt.parent, data["board"]["path"])
        if sha256(image) != data["board"]["sha256"]:
            return None
        analysis, verdict = data["analysis"], data["vision"]
        if type(analysis["valid_pairs"]) is not int or verdict["status"] not in ("REVIEWED", "UNREVIEWED"):
            return None
        if verdict["status"] == "REVIEWED" and not isinstance(verdict["result"]["summary"], str):
            return None
    except (OSError, KeyError, TypeError, ValueError, ProduceError):
        # Auxiliary evidence can expire or be corrupt without affecting a shot decision.
        return None
    return {"receipt": str(receipt), **data}


def vision(image, begin, end, fps, endpoint, timeout):
    url = ai_review.validate_endpoint(endpoint, allow_remote=False)
    model = ai_review.DEFAULT_MODEL_ALIAS
    level = {"name": PROMPT_NAME, "start_frame": begin, "end_frame_exclusive": end,
             "contact_sheet": str(image)}
    payload, prompt_sha = ai_review.build_level_request(work="Reference motion QC", take="evidence",
                                                        fps=fps, level=level, model=model)
    result = {"status": "UNREVIEWED", "model": model, "endpoint": url, "prompt_sha256": prompt_sha,
              "image_sha256": sha256(image), "gate": False}
    try:
        raw = ai_review.post_chat(url, payload, timeout_s=timeout)
        return result | {"status": "REVIEWED", "result": ai_review.parse_level_verdict(raw),
                         "response_id": raw.get("id"), "usage": raw.get("usage")}
    except (ProduceError, OSError, ValueError, TypeError) as exc:
        return result | {"reason": str(exc)}


def measure(run, shot, representative, source, start, end, endpoint=None, timeout=60):
    if not 0 <= start < end - 1 or end - start > 2400 or not 0 < timeout <= 600:
        raise ValueError("Select a 2–2400 frame reference span and a valid timeout")
    receipt = path_for(run, shot)
    if receipt is None:
        raise ProduceError("Reference motion requires a structured work take")
    if endpoint:
        ai_review.validate_endpoint(endpoint, allow_remote=False)
    source = Path(source).resolve(strict=True)
    checksum = sha256(source)
    clock = time.monotonic()
    rate = subprocess.run([str(FFPROBE), "-v", "error", "-select_streams", "v:0",
                           "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0", str(source)],
                          check=True, capture_output=True, timeout=30, **headless.options()).stdout.strip()
    fps = float(Fraction(rate.decode("ascii")))
    if fps <= 0:
        raise ValueError("Reference video has no usable average frame rate")
    raw = subprocess.run([str(FFMPEG), "-v", "error", "-nostdin", "-i", str(source),
                          "-map", "0:v:0", "-an", "-vf",
                          f"trim=start_frame={start}:end_frame={end},scale={WIDTH}:{HEIGHT},format=gray",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                         check=True, capture_output=True, timeout=120, **headless.options()).stdout
    if len(raw) != (end - start) * PIXELS or sha256(source) != checksum:
        raise ProduceError("Reference changed or does not contain the complete requested frame span")
    heat, result = summarize(raw, start)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    encoded = subprocess.run([str(FFMPEG), "-v", "error", "-f", "image2pipe", "-c:v", "ppm", "-i", "-",
                              "-vf", "scale=576:162:flags=neighbor", "-frames:v", "1",
                              "-c:v", "png", "-f", "image2pipe", "-"],
                             input=board(raw, heat), check=True, capture_output=True,
                             timeout=30, **headless.options()).stdout
    image = receipt.parent / f"heatmap-{digest(encoded).hexdigest()[:16]}.png"
    if not image.is_file():
        image.write_bytes(encoded)
    data = {"schema": SCHEMA, "representative": representative,
            "source": {"path": str(source), "sha256": checksum, "start": start, "end": end, "fps": fps},
            "board": {"path": image.name, "sha256": sha256(image)}, "analysis": result,
            "settings": {"size": [WIDTH, HEIGHT], "pixel_delta": 12, "cut_delta": 32, "cut_area": 0.65},
            "cpu_seconds": round(time.monotonic() - clock, 3), "gate": False}
    if endpoint and result["valid_pairs"]:
        data["vision"] = vision(image, start, end, fps, endpoint, timeout)
    else:
        data["vision"] = {"status": "UNREVIEWED", "reason": "No eligible pairs or vision was not requested"}
    write_json(receipt, data)
    return {"receipt": str(receipt), **data}
