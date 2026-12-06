"""Repair ladder for shots that failed review: fix first, regenerate last.

The ladder only spends on the defect a structured REVISE names.  It composes the
existing production pieces instead of adding a second pipeline:

* L0 editorial rescue (FFmpeg): hold, trim, reframe, speed, insert.
* L1 deterministic signal repair (FFmpeg): colour match, deflicker, stabilize,
  texture match, audio cleanup/loudness.
* L2 frame-level AI (ComfyUI): interpolate a bad span from good neighbours, or
  repair one still frame through the existing scoped edit.
* L3 regional video repair (ComfyUI): VACE inpaint for replacement, VOID for
  removal, scoped H3 for action/hand/face.
* L4 full-shot regeneration: last resort, charged to the existing per-shot limit.

Every run keeps the source untouched, writes before/after/difference evidence and
seam measurements, and appends its outcome to the existing operational index so
the director can reuse the same model/shot-type experience (D5).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import subprocess
import sys
import time

from clapperboard import headless, visual
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, sha256

SCHEMA = "clapperboard-salvage/1"
FPS_LIMIT = (1, 120)
MAX_FRAMES = 100_000

# Ordered cheap-to-expensive.  A layer is only eligible when it can change the
# input the failure names; a prompt rewrite is never a route.
LAYERS = (
    {"layer": 0, "name": "editorial", "gpu": False, "cost": "zero",
     "operations": ("hold", "trim", "speed", "reframe", "insert")},
    {"layer": 1, "name": "signal", "gpu": False, "cost": "cpu",
     "operations": ("color_match", "deflicker", "stabilize", "texture", "audio", "chain")},
    {"layer": 2, "name": "frame-ai", "gpu": True, "cost": "gpu-seconds",
     "operations": ("interpolate", "still")},
    {"layer": 3, "name": "region-video", "gpu": True, "cost": "gpu-minutes",
     "operations": ("inpaint", "remove", "motion")},
    {"layer": 4, "name": "regenerate", "gpu": True, "cost": "full-shot",
     "operations": ("regenerate",)},
)

ROUTES = {
    "temporal": ((0, ("hold", "trim", "speed")), (2, ("interpolate",)), (4, ("regenerate",))),
    "pacing": ((0, ("trim", "speed", "insert")), (4, ("regenerate",))),
    "light": ((1, ("color_match", "deflicker", "chain")), (3, ("inpaint", "remove")), (4, ("regenerate",))),
    "audio": ((1, ("audio",)),),
    "motion": ((1, ("stabilize",)), (2, ("interpolate",)), (3, ("inpaint", "remove", "motion")),
               (4, ("regenerate",))),
    "spatial": ((0, ("reframe",)), (3, ("inpaint", "remove")), (4, ("regenerate",))),
    "identity": ((2, ("still",)), (3, ("inpaint", "remove", "motion")), (4, ("regenerate",))),
    "material": ((1, ("texture", "color_match")), (3, ("inpaint", "remove", "motion")),
                 (4, ("regenerate",))),
    "prop": ((3, ("inpaint", "remove", "motion")), (4, ("regenerate",))),
}

# Pinned on-demand models.  Nothing is downloaded implicitly; the run fails with
# this table so the operator can install exactly one verified copy under D:/models.
PINS = {
    "rife_v4.25_heavy": {
        "capability": "frame_interpolation",
        "target": "frame_interpolation/rife_v4.25_heavy.safetensors",
        "source": "https://huggingface.co/Comfy-Org/Frame-Interpolation",
        "revision": "aa7009be4d1471ea0bac91d6fe4d7e4b637cbbfc",
        "sha256": "40aa1838b91531f829caaac026f40d9d2e2f1eb12b65d1d6029a58ae4c703191",
        "size": 86669816,
        "license": "MIT (RIFE, hzwer/Practical-RIFE); repackaged by Comfy-Org",
    },
    "void_pass1": {
        "capability": "video_removal",
        "target": "diffusion_models/void_pass1.safetensors",
        "source": "https://huggingface.co/netflix/void-model",
        "revision": "1a0ed95d55ff6a85b7501ce82cde21d3be695943",
        "sha256": "78cec135c557afe063364602e1038170a49bd5bd3eb909f6b7e30a070173e935",
        "size": 11143042384,
        "license": "Apache-2.0",
    },
    "void_pass2": {
        "capability": "video_removal",
        "target": "diffusion_models/void_pass2.safetensors",
        "source": "https://huggingface.co/netflix/void-model",
        "revision": "1a0ed95d55ff6a85b7501ce82cde21d3be695943",
        "sha256": "4445d063c3044d0c827ca728387ecd2aecc5344274a4b73d7091e27ec290ec41",
        "size": 11143042384,
        "license": "Apache-2.0",
    },
    "raft_large": {
        "capability": "optical_flow",
        "target": "optical_flow/raft_large_C_T_SKHT_V2-ff5fadd5.pth",
        "source": "https://download.pytorch.org/models/raft_large_C_T_SKHT_V2-ff5fadd5.pth",
        "revision": "ff5fadd5",
        "sha256": "UNVERIFIED",
        "size": None,
        "license": "BSD-3-Clause (torchvision weights)",
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def layer(number):
    for item in LAYERS:
        if item["layer"] == number:
            return item
    raise ProduceError(f"未知修復層 L{number}；可用 0–4")


def route(failure):
    """Cheap-to-expensive eligible layers for one structured failure."""
    code = failure.get("code")
    if code not in ROUTES:
        raise ProduceError(f"未知失敗碼 {code!r}；須先用 D4 failure_codes 驗證")
    action = failure.get("action")
    routes = []
    for number, operations in ROUTES[code]:
        if action and action not in _action_operations(code, action):
            continue
        routes.append({"layer": number, "name": layer(number)["name"],
                       "operations": list(operations), "gpu": layer(number)["gpu"]})
    if not routes:
        # The action may need a higher layer than its own code lists; fall back to
        # the whole ladder for this code so the operator still sees a legal order.
        routes = [{"layer": number, "name": layer(number)["name"], "operations": list(operations),
                   "gpu": layer(number)["gpu"]} for number, operations in ROUTES[code]]
    return routes


def _action_operations(code, action):
    """D4 actions already name a concrete input change; keep the ladder honest."""
    try:
        from clapperboard import failure_codes
    except ImportError as exc:  # pragma: no cover - dependency order is explicit
        raise ProduceError(
            "修復階梯需要 D4 的 clapperboard.failure_codes（feat/director-no-rework 先併入 main）") from exc
    allowed = failure_codes.FIXES.get(code, ())
    if action not in allowed:
        raise ProduceError(f"{code} 的修正動作只能是 {', '.join(allowed)}；不能只改提示詞")
    return allowed


def validate_failure(item):
    try:
        from clapperboard import failure_codes
    except ImportError as exc:  # pragma: no cover
        raise ProduceError(
            "修復階梯需要 D4 的 clapperboard.failure_codes（feat/director-no-rework 先併入 main）") from exc
    checked, = failure_codes.validate([item])
    if checked["code"] not in ROUTES:
        raise ProduceError(f"失敗碼 {checked['code']} 沒有修復路線")
    return checked


def _load_failure(path):
    try:
        return validate_failure(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ProduceError(f"無法讀取失敗碼 JSON：{exc}") from exc


# ---------------------------------------------------------------------------
# media measurement helpers


def _run(args, *, timeout=1800, cwd=None):
    command = [str(FFMPEG), "-hide_banner", "-v", "error", "-nostdin", "-xerror", *map(str, args)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout, cwd=cwd, **headless.options())
    except subprocess.TimeoutExpired as exc:
        raise ProduceError(f"ffmpeg 逾時 {timeout}s") from exc
    if result.returncode:
        detail = next((line for line in reversed(result.stderr.splitlines()) if line.strip()), "")
        raise ProduceError(f"ffmpeg exit {result.returncode}: {detail}")
    return result


def _probe(path):
    result = subprocess.run(
        [str(FFPROBE), "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, **headless.options())
    if result.returncode:
        raise ProduceError(f"ffprobe exit {result.returncode}: {result.stderr.strip()[:300]}")
    data = json.loads(result.stdout)
    video = next((row for row in data["streams"] if row.get("codec_type") == "video"), None)
    if video is None:
        raise ProduceError(f"沒有影像串流：{path}")
    frames = video.get("nb_read_frames")
    if not isinstance(frames, str) or not frames.isdigit() or int(frames) < 1:
        raise ProduceError(f"無法量測完整影格數：{path}")
    try:
        num, den = (int(part) for part in video["avg_frame_rate"].split("/"))
        fps = num / den
    except (KeyError, ValueError, ZeroDivisionError):
        raise ProduceError(f"影片沒有有效影格率：{path}") from None
    if not FPS_LIMIT[0] <= fps <= FPS_LIMIT[1]:
        raise ProduceError(f"影格率超出範圍：{fps}")
    return {
        "frames": int(frames), "fps": fps, "width": int(video["width"]), "height": int(video["height"]),
        "pix_fmt": video.get("pix_fmt"), "codec": video.get("codec_name"),
        "duration": float(data["format"].get("duration") or 0),
        "has_audio": any(row.get("codec_type") == "audio" for row in data["streams"]),
    }


def _image_size(path):
    """Width/height for a still mask or reference; stills have no frame clock."""
    result = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "json", path], capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, **headless.options())
    if result.returncode:
        raise ProduceError(f"ffprobe exit {result.returncode}: {result.stderr.strip()[:300]}")
    streams = json.loads(result.stdout)["streams"]
    if not streams:
        raise ProduceError(f"沒有影像串流：{path}")
    return int(streams[0]["width"]), int(streams[0]["height"])


def _decode(path, width, height, pixel_format):
    import numpy as np

    result = subprocess.run(
        [str(FFMPEG), "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0",
         "-vf", f"scale={width}:{height},format={pixel_format}", "-f", "rawvideo", "pipe:1"],
        capture_output=True, timeout=900, **headless.options())
    if result.returncode:
        raise ProduceError(f"解碼失敗：{result.stderr.decode('utf-8', 'replace')[-300:]}")
    channel = 3 if pixel_format == "rgb24" else 1
    size = width * height * channel
    if not result.stdout or len(result.stdout) % size:
        raise ProduceError("解碼影格不完整")
    count = len(result.stdout) // size
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(count, height, width, channel)


def _color_stats(frames):
    import numpy as np

    flat = frames.reshape(-1, frames.shape[-1]).astype(np.float64) / 255.0
    return {"mean": flat.mean(axis=0).round(6).tolist(), "std": flat.std(axis=0).round(6).tolist()}


def _luma(frames):
    """Per-frame mean luma in 0-1, which is what flicker is measured on."""
    import numpy as np

    weights = np.array([0.2126, 0.7152, 0.0722])
    return ((frames.astype(np.float64) @ weights) / 255.0).reshape(len(frames), -1).mean(axis=1)


def _flicker(frames):
    import numpy as np

    luma = _luma(frames)
    if len(luma) < 2:
        return 0.0
    return round(float(np.abs(np.diff(luma)).mean()), 6)


def _sharpness(path, width=160, height=90):
    import numpy as np

    gray = _decode(path, width, height, "gray").astype(np.float64)[:, :, :, 0] / 255.0
    lap = np.abs(4 * gray[:, 1:-1, 1:-1] - gray[:, :-2, 1:-1] - gray[:, 2:, 1:-1]
                 - gray[:, 1:-1, :-2] - gray[:, 1:-1, 2:])
    return round(float(lap.mean()), 6)


def _ssim(first, second):
    import numpy as np

    a = first.astype(np.float64)
    b = second.astype(np.float64)
    mu_a, mu_b = a.mean(), b.mean()
    var_a, var_b = a.var(), b.var()
    cov = ((a - mu_a) * (b - mu_b)).mean()
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    return float(((2 * mu_a * mu_b + c1) * (2 * cov + c2))
                 / ((mu_a ** 2 + mu_b ** 2 + c1) * (var_a + var_b + c2)))


def _lab(frames):
    """sRGB 0-255 to CIE L*a*b* (D65), vectorised and deterministic."""
    import numpy as np

    rgb = frames.astype(np.float64) / 255.0
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    matrix = np.array([[0.4124564, 0.3575761, 0.1804375],
                       [0.2126729, 0.7151522, 0.0721750],
                       [0.0193339, 0.1191920, 0.9503041]])
    xyz = linear @ matrix.T
    white = np.array([0.95047, 1.0, 1.08883])
    ratio = xyz / white
    delta = 6 / 29
    f = np.where(ratio > delta ** 3, np.cbrt(ratio), ratio / (3 * delta ** 2) + 4 / 29)
    lab = np.stack((116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]),
                    200 * (f[..., 1] - f[..., 2])), axis=-1)
    return lab


def delta_e(first, second):
    """Mean-colour difference to the adjacent shot (CIE76, D65).

    Adjacent shots do not contain the same objects, so a per-pixel comparison
    would measure content.  The ladder matches the grade, therefore it compares
    the mean Lab of each clip; the distribution width is kept in rgb_std.
    """
    import numpy as np

    if len(first) < 1 or len(second) < 1:
        return None
    lab_first = _lab(first.reshape(-1, 3).mean(axis=0, keepdims=True))[0]
    lab_second = _lab(second.reshape(-1, 3).mean(axis=0, keepdims=True))[0]
    return round(float(np.sqrt(((lab_first - lab_second) ** 2).sum())), 4)


def analyze(path):
    result = _probe(path)
    result["frames"] = min(result["frames"], MAX_FRAMES)
    rgb = _decode(path, 32, 18, "rgb24")
    stats = _color_stats(rgb)
    result.update({"luma_mean": round(float(_luma(rgb).mean()), 6),
                   "flicker": _flicker(rgb), "rgb_mean": stats["mean"], "rgb_std": stats["std"],
                   "sharpness": _sharpness(path)})
    return result


def seam(path, frame, window=2):
    """T0: temporal continuity at a repaired boundary in a short window."""
    import numpy as np

    info = _probe(path)
    gray = _decode(path, 160, 90, "gray").astype(np.float64)[:, :, :, 0]
    low, high = max(0, frame - window), min(len(gray), frame + window + 1)
    pairs = [(i, i + 1) for i in range(low, high - 1)]
    if not pairs:
        pairs = [(max(0, len(gray) - 2), max(0, len(gray) - 1))]
    values = [_ssim(gray[a], gray[b]) for a, b in pairs]
    luma = gray.reshape(len(gray), -1).mean(axis=1) / 255.0
    flicker = float(np.abs(np.diff(luma[low:high])).mean()) if high - low > 1 else 0.0
    return {"frame": frame, "window": [low, high - 1], "frame_count": info["frames"],
            "ssim_min": round(min(values), 6), "ssim_mean": round(sum(values) / len(values), 6),
            "flicker": round(flicker, 6)}


def _segment(source, target, start, end, fps):
    """Encode only the repaired span plus two-frame handles for T2."""
    info = _probe(source)
    start = max(0, start - 2)
    end = min(info["frames"], end + 2)
    _run(["-y", "-i", source, "-vf", f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS",
          "-an", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-r", fps, target])
    return _probe(target)


# ---------------------------------------------------------------------------
# run directory and receipt


def _recipe(failure, number, operation, source, parameters, reference=None):
    return {"schema": SCHEMA, "layer": number, "operation": operation, "failure": failure,
            "source": source, "parameters": parameters, "reference": reference}


def _run_key(recipe):
    return visual.digest(visual.stable_json(recipe).encode("utf-8"))


def _write_receipt(directory, receipt):
    directory.mkdir(parents=True, exist_ok=True)
    with visual.exclusive(directory / ".receipt.lock"):
        path = directory / "receipt.json"
        visual.save(path, receipt)
    return path


def _check_source(source, expected):
    if not source.is_file() or sha256(source) != expected:
        raise ProduceError("修復來源在執行中改變；原檔保持不變，請重跑")


def _estimate(layer_number, operation, source_info, parameters):
    frames = source_info["frames"]
    if operation == "trim":
        return frames - (parameters["end"] - parameters["start"])
    if operation == "insert":
        return frames + parameters["count"]
    if operation == "speed":
        return max(1, round(frames / parameters["factor"]))
    return frames


# ---------------------------------------------------------------------------
# L0: editorial rescue


def _audio_passthrough(graph, info, label="a"):
    if not info["has_audio"]:
        return None
    graph.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=N/SR/TB[{label}]")
    return f"[{label}]"


def editorial(source, info, operation, parameters):
    """FFmpeg-only frame surgery.  Audio stays frame-locked to the same edit."""
    fps, total = info["fps"], info["frames"]
    tb = max(1, round(fps))
    graph, sequence, audio = [], [], []
    spf = 48000 // tb if 48000 % tb == 0 else 0
    if not spf:
        raise ProduceError("影格率無法整除 48000，不能進行影格鎖定音訊剪輯")

    def part(label, start, end):
        if start >= end:
            return
        graph.append(f"[0:v]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,"
                     f"settb=1/{tb},setpts=N[v{label}]")
        sequence.append(f"[v{label}]")

    if operation == "trim":
        start, end = parameters["start"], parameters["end"]
        part("a", 0, start)
        part("b", end, total)
        if info["has_audio"]:
            for label, low, high in (("a", 0, start), ("b", end, total)):
                if low < high:
                    graph.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo,"
                                 f"atrim=start_sample={low * spf}:end_sample={high * spf},"
                                 f"asetpts=N/SR/TB[a{label}]")
                    audio.append(f"[a{label}]")
    elif operation == "hold":
        start, end = parameters["start"], parameters["end"]
        count = end - start
        if start > 0:
            hold_frame = start - 1
        elif end < total:
            hold_frame = end
        else:
            raise ProduceError("整段都是壞幀，無法凍結單一好幀")
        part("a", 0, start)
        graph.append(f"[0:v]trim=start_frame={hold_frame}:end_frame={hold_frame + 1},setpts=PTS-STARTPTS,"
                     f"tpad=stop_mode=clone:stop={count - 1},trim=end_frame={count},"
                     f"settb=1/{tb},setpts=N[vh]")
        sequence.append("[vh]")
        part("b", end, total)
        if info["has_audio"]:
            audio = []
            for label, low, high in (("a", 0, start), ("b", end, total)):
                if low < high:
                    graph.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo,"
                                 f"atrim=start_sample={low * spf}:end_sample={high * spf},"
                                 f"asetpts=N/SR/TB[a{label}]")
                    audio.append(f"[a{label}]")
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=end_sample={count * spf},asetpts=N/SR/TB[ah]")
            index = 1 if start > 0 else 0
            audio.insert(index, "[ah]")
    elif operation == "speed":
        factor = parameters["factor"]
        graph.append(f"[0:v]setpts=(PTS-STARTPTS)/{factor},fps={fps},settb=1/{tb},setpts=N[v]")
        sequence = ["[v]"]
        if info["has_audio"]:
            graph.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo,atempo={factor}[a]")
            audio = ["[a]"]
    elif operation == "reframe":
        x, y, width, height = parameters["crop"]
        graph.append(f"[0:v]crop={width}:{height}:{x}:{y},"
                     f"scale={info['width']}:{info['height']}:flags=lanczos,setsar=1[v]")
        sequence = ["[v]"]
        audio = [_audio_passthrough(graph, info)] if info["has_audio"] else []
    elif operation == "insert":
        start, count = parameters["start"], parameters["count"]
        graph.append(f"[1:v]fps={fps},trim=end_frame={count},setpts=PTS-STARTPTS,"
                     f"scale={info['width']}:{info['height']}:force_original_aspect_ratio=decrease,"
                     f"pad={info['width']}:{info['height']}:(ow-iw)/2:(oh-ih)/2,"
                     f"format=yuv420p,settb=1/{tb},setpts=N[vi]")
        part("a", 0, start)
        sequence.append("[vi]")
        part("b", start, total)
        if info["has_audio"]:
            inserted = _probe(parameters["insert_source"])["has_audio"]
            for label, low, high in (("a", 0, start), ("b", start, total)):
                if low < high:
                    graph.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo,"
                                 f"atrim=start_sample={low * spf}:end_sample={high * spf},"
                                 f"asetpts=N/SR/TB[a{label}]")
                    audio.append(f"[a{label}]")
            if inserted:
                graph.append(f"[1:a]aresample=48000,aformat=channel_layouts=stereo,"
                             f"atrim=end_sample={count * spf},asetpts=N/SR/TB[ai]")
            else:
                graph.append(f"anullsrc=r=48000:cl=stereo,atrim=end_sample={count * spf},asetpts=N/SR/TB[ai]")
            audio.insert(1 if start > 0 else 0, "[ai]")
    else:
        raise ProduceError(f"L0 不支援 {operation}")

    if not sequence:
        raise ProduceError("修復後沒有剩餘影格")
    graph.append(f"{''.join(sequence)}concat=n={len(sequence)}:v=1:a=0,"
                 f"settb=1/{tb},setpts=N,format=yuv420p[v]")
    if audio and len(audio) > 1:
        graph.append(f"{''.join(audio)}concat=n={len(audio)}:v=0:a=1[a]")
    elif audio:
        graph.append(f"{audio[0]}anull[a]")
    return graph, (["-i", str(parameters["insert_source"])] if operation == "insert" else [])


# ---------------------------------------------------------------------------
# L1: deterministic signal repair


def _color_expressions(source_stats, reference_stats):
    """Per-channel mean/std transfer (Reinhard shape) as an exact linear LUT."""
    expressions = []
    for channel in range(3):
        reference_std = reference_stats["std"][channel]
        ratio = source_stats["std"][channel] / reference_std if reference_std > 1e-6 else 1.0
        gain = min(4.0, max(0.25, ratio))
        expressions.append(
            f"clip((val/255-{source_stats['mean'][channel]:.6f})*{gain:.6f}+"
            f"{reference_stats['mean'][channel]:.6f}\\,0\\,1)*255")
    return f"lutrgb=r='{expressions[0]}':g='{expressions[1]}':b='{expressions[2]}'"


def _audio_filters(parameters):
    filters = []
    if parameters.get("denoise", True):
        filters.append("afftdn=nf=-25")
    if parameters.get("declick", True):
        filters.append("adeclick")
    return filters


def signal_repair(source, target, info, operation, parameters, reference=None):
    graph = []
    args = []
    mode = "video"
    if operation == "color_match":
        reference_stats = parameters["reference_stats"]
        graph.append(f"[0:v]format=rgb24,{_color_expressions(parameters['source_stats'], reference_stats)},"
                     f"format=yuv420p,settb=1/{max(1, round(info['fps']))},setpts=N[v]")
    elif operation == "deflicker":
        size = parameters.get("size", 5)
        graph.append(f"[0:v]deflicker=mode=am:size={size},settb=1/{max(1, round(info['fps']))},setpts=N[v]")
    elif operation == "stabilize":
        transforms = parameters["transforms"]
        graph.append(f"[0:v]vidstabtransform=input='{transforms}':smoothing=10:optzoom=0:zoom=2:"
                     f"interpol=bilinear,settb=1/{max(1, round(info['fps']))},setpts=N[v]")
    elif operation == "texture":
        amount = parameters["unsharp"]
        sigma = parameters["blur"]
        filters = []
        if amount > 0:
            filters.append(f"unsharp=5:5:{amount:.3f}:5:5:0")
        if sigma > 0:
            filters.append(f"gblur=sigma={sigma:.3f}")
        if not filters:
            filters.append("null")
        graph.append(f"[0:v]{','.join(filters)},settb=1/{max(1, round(info['fps']))},setpts=N[v]")
    elif operation == "audio":
        mode = "audio"
    elif operation == "chain":
        steps = []
        if parameters.get("stabilize"):
            steps.append(f"vidstabtransform=input='{parameters['transforms']}':smoothing=10:optzoom=0:"
                         f"zoom=2:interpol=bilinear")
        steps.append(f"deflicker=mode=am:size={parameters.get('flicker_size', 5)}")
        steps.append(f"format=rgb24,{_color_expressions(parameters['source_stats'], parameters['reference_stats'])}")
        if parameters.get("unsharp", 0) > 0:
            steps.append(f"unsharp=5:5:{parameters['unsharp']:.3f}:5:5:0")
        graph.append(f"[0:v]{','.join(steps)},format=yuv420p,settb=1/{max(1, round(info['fps']))},setpts=N[v]")
    else:
        raise ProduceError(f"L1 不支援 {operation}")
    if mode == "video":
        # The filter graph only carries [v]; source audio is copied by the encoder.
        if not any(line.endswith("[a]") for line in graph):
            graph = [line for line in graph if not line.endswith("anullsink")]
    return graph, [], mode


def _encode(directory, source, info, graph, extra_inputs, target, *, mode="video"):
    script = directory / "graph.ffgraph"
    script.write_text(";\n".join(graph), encoding="utf-8")
    args = ["-i", source, *extra_inputs, "-/filter_complex", script.name, "-map", "[v]"]
    if mode == "video":
        if info["has_audio"]:
            args += ["-map", "0:a?", "-c:a", "aac", "-b:a", "256k"]
    args += ["-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
             "-r", info["fps"], "-movflags", "+faststart", "-y", target]
    _run(args, cwd=directory)
    return target


def _encode_audio(directory, source, info, operation, parameters, target):
    filters = _audio_filters(parameters)
    stats = None
    if parameters.get("normalize", True):
        first = subprocess.run(
            [str(FFMPEG), "-hide_banner", "-nostdin", "-v", "info", "-i", str(source), "-map", "0:a:0",
             "-af", ",".join([*filters, "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json"]),
             "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=900, **headless.options())
        if first.returncode:
            raise ProduceError(f"音訊量測失敗：{first.stderr.strip()[-300:]}")
        from clapperboard import audio_check
        measure = audio_check.loudnorm_stats(first.stderr)
        stats = measure
        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11"
                       f":measured_I={measure['input_i']}:measured_TP={measure['input_tp']}"
                       f":measured_LRA={measure['input_lra']}:measured_thresh={measure['input_thresh']}"
                       f":offset={measure['target_offset']}:linear=true:print_format=summary")
    args = ["-i", source, "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
            "-af", ",".join(filters or ["anull"]), "-c:a", "aac", "-b:a", "256k", "-y", target]
    _run(args)
    return stats


# ---------------------------------------------------------------------------
# 2/3: AI layers


def _model_root():
    from clapperboard import dependencies
    return dependencies.model_search_roots()[0]


def _require_pin(name):
    from clapperboard import dependencies

    pin = PINS[name]
    target = dependencies.safe_model_path(_model_root() / pin["target"])
    if not target.is_file():
        raise ProduceError(
            f"缺少 {pin['capability']} 權重 {pin['target']}。請以 aria2 單一下載者安裝到 D:/models，"
            f"釘選 revision {pin['revision']}、SHA-256 {pin['sha256']}、授權 {pin['license']}：{pin['source']}")
    if pin["sha256"] == "UNVERIFIED":
        raise ProduceError(f"{pin['target']} 尚未取得可核實 SHA-256；先完成釘選再載入")
    if sha256(target) != pin["sha256"]:
        raise ProduceError(f"{pin['target']} SHA-256 與釘選不符；不載入未核實權重")
    return target


def frame_interpolation_workflow(video_name, model_name, multiplier):
    add = visual.add_node
    graph = {}
    video = add(graph, "LoadVideo", file=video_name)
    frames = add(graph, "GetVideoComponents", video=video)
    model = add(graph, "FrameInterpolationModelLoader", model_name=model_name)
    interpolated = add(graph, "FrameInterpolate", interp_model=model, images=frames, multiplier=multiplier)
    output = add(graph, "SaveImage", images=interpolated, filename_prefix="salvage-interp")
    return graph, output[0]


def interpolation_plan(start, end):
    """Which RIFE indices replace frames [start, end) between good neighbours."""
    gap = end - start + 1
    multiplier = 1
    while multiplier < gap:
        multiplier *= 2
    picks = []
    for frame in range(start, end):
        position = (frame - (start - 1)) / (end - (start - 1))
        picks.append(max(1, min(multiplier - 1, round(position * multiplier))))
    return multiplier, picks


def _interpolate_span(source, directory, info, start, end, model_path, timeout):
    """Replace [start, end) with RIFE frames interpolated from the two neighbours."""
    if start < 1 or end >= info["frames"]:
        raise ProduceError("L2 插幀需要前後各一個好幀；貼邊的壞幀改用 L3 區域修補")
    multiplier, picks = interpolation_plan(start, end)
    left, right = start - 1, end
    pair_dir = directory / "pair"
    pair_dir.mkdir(parents=True)
    _run(["-y", "-i", source, "-vf",
          f"select='eq(n\\,{left})+eq(n\\,{right})',setpts=N/TB", "-vsync", "0",
          str(pair_dir / "%04d.png")])
    pair_frames = sorted(pair_dir.glob("*.png"))
    if len(pair_frames) != 2:
        raise ProduceError("插幀取樣沒有取得前後兩個好幀")
    pair_mp4 = directory / "pair.mp4"
    _run(["-y", "-framerate", info["fps"], "-i", str(pair_dir / "%04d.png"),
          "-frames:v", 2, "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", pair_mp4])
    from clapperboard import dependencies

    model = dependencies.safe_model_path(model_path)
    workflow_dir = directory / "workflow"
    workflow_dir.mkdir()
    inputs = workflow_dir / "input"
    inputs.mkdir()
    import shutil
    shutil.copyfile(pair_mp4, inputs / "pair.mp4")
    graph, output = frame_interpolation_workflow("pair.mp4", model.name, multiplier)
    visual.save(workflow_dir / "workflow.json", graph)
    python = visual.DEFAULT_PYTHON
    with visual.comfy_server(python, _model_root(), workflow_dir, model_files={"frame_interpolation": str(model)}) as base:
        frames = visual.run_workflow(base, graph, workflow_dir, multiplier + 1, timeout, output=output)
    if len(frames) != multiplier + 1:
        raise ProduceError(f"插幀輸出 {len(frames)} 幀，預期 {multiplier + 1}")
    # Copy the whole source as numbered frames, then overwrite the bad span.
    all_frames = directory / "frames"
    all_frames.mkdir()
    _run(["-y", "-i", source, "-vsync", "0", "-start_number", "0", str(all_frames / "%04d.png")])
    if len(list(all_frames.glob("*.png"))) != info["frames"]:
        raise ProduceError("來源影格抽取不完整")
    import shutil
    for frame, pick in zip(range(start, end), picks):
        shutil.copyfile(workflow_dir / frames[pick]["path"], all_frames / f"{frame:04d}.png")
    output_mp4 = directory / "video.mp4"
    args = ["-y", "-framerate", info["fps"], "-i", str(all_frames / "%04d.png")]
    if info["has_audio"]:
        args += ["-i", source, "-map", "0:v:0", "-map", "1:a?", "-c:a", "aac", "-b:a", "256k"]
    args += ["-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-r", info["fps"],
             "-frames:v", info["frames"], output_mp4]
    _run(args)
    return output_mp4


def inpaint_workflow(video_name, mask_name, length, models, prompt, negative, width, height, seed, steps, cfg):
    add = visual.add_node
    graph = {}
    unet = add(graph, "UNETLoader", unet_name=Path(models["unet"]).name, weight_dtype="default")
    clip = add(graph, "CLIPLoader", clip_name=Path(models["clip"]).name, type="wan", device="default")
    vae = add(graph, "VAELoader", vae_name=Path(models["vae"]).name)
    positive = add(graph, "CLIPTextEncode", text=prompt, clip=clip)
    negative = add(graph, "CLIPTextEncode", text=negative, clip=clip)
    video = add(graph, "LoadVideo", file=video_name)
    frames = add(graph, "GetVideoComponents", video=video)
    mask = add(graph, "LoadImage", image=mask_name)
    repeated = add(graph, "RepeatImageBatch", image=mask, amount=length)
    mask_batch = add(graph, "ImageToMask", image=repeated, channel="red")
    # WanVaceToVideo has four outputs; visual.add_node only addresses the first.
    vace_key = str(len(graph) + 1)
    graph[vace_key] = {"class_type": "WanVaceToVideo", "inputs": {
        "positive": positive, "negative": negative, "vae": vae,
        "width": width, "height": height, "length": length, "batch_size": 1, "strength": 1.0,
        "control_video": frames, "control_masks": mask_batch}}
    conditioning, negative_out, latent = [vace_key, 0], [vace_key, 1], [vace_key, 2]
    sampled = add(graph, "KSampler", model=unet, positive=conditioning, negative=negative_out,
                  latent_image=latent, seed=seed, steps=steps, cfg=cfg,
                  sampler_name="uni_pc", scheduler="simple", denoise=1.0)
    decoded = add(graph, "VAEDecode", samples=sampled, vae=vae)
    output = add(graph, "SaveImage", images=decoded, filename_prefix="salvage-inpaint")
    return graph, output[0]


def _vace_inpaint(source, directory, info, start, end, mask, timeout, parameters):
    from clapperboard import dependencies

    if mask is None:
        raise ProduceError("L3 替換/補畫需要遮罩：優先用劇場道具/角色遮罩，或提供同尺寸灰階 PNG")
    mask_size = _image_size(mask)
    if mask_size != (info["width"], info["height"]):
        raise ProduceError("遮罩尺寸必須與來源相同")
    capability = dependencies.require("video_inpaint", preferred="wan-vace-1.3b")
    models = capability["files"]
    span = max(1, end - start)
    length = ((span - 1 + 3) // 4) * 4 + 1
    workflow_dir = directory / "workflow"
    workflow_dir.mkdir()
    inputs = workflow_dir / "input"
    inputs.mkdir()
    import shutil
    shutil.copyfile(source, inputs / "source.mp4")
    shutil.copyfile(mask, inputs / "mask.png")
    graph, output = inpaint_workflow(
        "source.mp4", "mask.png", length, models,
        parameters.get("prompt", "clean background, keep the surrounding detail"),
        parameters.get("negative", "blur, artifacts, distorted geometry, flicker"),
        info["width"], info["height"], parameters.get("seed", 1701),
        parameters.get("steps", 20), parameters.get("cfg", 6.0))
    visual.save(workflow_dir / "workflow.json", graph)
    with visual.comfy_server(visual.DEFAULT_PYTHON, _model_root(), workflow_dir,
                             model_files=models) as base:
        frames = visual.run_workflow(base, graph, workflow_dir, length, timeout, output=output)
    if len(frames) < length:
        raise ProduceError(f"VACE 只回傳 {len(frames)} 幀，少於修復跨度 {length}")
    # Composite generated frames only inside the mask; never trust generative output
    # outside the authored scope.
    composite = directory / "frames"
    composite.mkdir()
    _run(["-y", "-i", source, "-vsync", "0", "-start_number", "0", str(composite / "%04d.png")])
    import numpy as np
    from PIL import Image
    mask_image = Image.open(mask).convert("L")
    alpha = np.asarray(mask_image, dtype=np.uint8) > 0
    for offset, k in enumerate(range(start, min(end, info["frames"]))):
        base_frame = Image.open(composite / f"{k:04d}.png").convert("RGB")
        generated = Image.open(workflow_dir / frames[offset]["path"]).convert("RGB")
        if generated.size != base_frame.size:
            generated = generated.resize(base_frame.size, Image.Resampling.LANCZOS)
        base_pixels = np.asarray(base_frame).copy()
        generated_pixels = np.asarray(generated)
        base_pixels[alpha] = generated_pixels[alpha]
        Image.fromarray(base_pixels).save(composite / f"{k:04d}.png")
    output_mp4 = directory / "video.mp4"
    args = ["-y", "-framerate", info["fps"], "-i", str(composite / "%04d.png")]
    if info["has_audio"]:
        args += ["-i", source, "-map", "0:v:0", "-map", "1:a?", "-c:a", "aac", "-b:a", "256k"]
    args += ["-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-r", info["fps"],
             "-frames:v", info["frames"], output_mp4]
    _run(args)
    return output_mp4


# ---------------------------------------------------------------------------
# plan / repair / review / verify


def plan(review_path, work_id=None):
    receipt = json.loads(Path(review_path).read_text(encoding="utf-8-sig"))
    failures = _failures_from_receipt(receipt)
    if not failures:
        raise ProduceError("此收據沒有 D4 結構化失敗碼；請用 T2 REVISE 產出的 failures，或提供失敗碼 JSON")
    work = work_id or receipt.get("work")
    items = [{"failure": failure, "routes": route(failure)} for failure in failures]
    return {"schema": SCHEMA, "kind": "salvage-plan", "work": work, "review": str(Path(review_path).resolve()),
            "review_sha256": sha256(Path(review_path)), "created_at": _now(), "failures": items}


def _failures_from_receipt(receipt):
    found = []
    candidates = []
    plan_data = receipt.get("plan") or {}
    if isinstance(plan_data, dict):
        fit = plan_data.get("fit") if isinstance(plan_data.get("fit"), dict) else {}
        candidates.extend(fit.get("failures") or [])
        for decision in plan_data.get("decisions") or []:
            if isinstance(decision, dict):
                candidates.extend(decision.get("failures") or [])
    report = receipt.get("report") or {}
    if isinstance(report, dict):
        fit = report.get("fit") if isinstance(report.get("fit"), dict) else {}
        candidates.extend(fit.get("failures") or [])
        for decision in report.get("decisions") or []:
            if isinstance(decision, dict):
                candidates.extend(decision.get("failures") or [])
    for item in candidates:
        if not isinstance(item, dict):
            continue
        try:
            checked = validate_failure(item)
        except (ValueError, ProduceError):
            continue
        if checked not in found:
            found.append(checked)
    return found


def _review_cost_keys(report):
    """W1 cost keys for D5; T1/T2 review_usage already carries the measured amounts."""
    total = dict.fromkeys(("elapsed_seconds", "gpu_seconds", "tokens", "peak_vram_mib", "retries"), 0)
    for tier in ("T1", "T2"):
        usage = (report.get(tier) or {}).get("review_usage") or {}
        for name in total:
            value = usage.get(name)
            if type(value) in (int, float) and math.isfinite(value):
                if name == "peak_vram_mib":
                    total[name] = max(total[name], value)
                else:
                    total[name] += value
    return {name: round(value, 3) for name, value in total.items()}


def _experience_details(receipt, metrics=None, attempt=None, t2=None):
    """Caller-owned D5 details; keeps ladder levels out of the D4 action vocabulary."""
    failure = receipt.get("failure") or {}
    operation = receipt.get("operation", "")
    repair = {"stabilize": "vidstab", "interpolate": "rife", "inpaint": "vace",
              "remove": "void", "motion": "h3_scoped"}.get(operation)
    if repair is None:
        repair = "edit" if receipt.get("layer") == 0 else operation
    details = {"ladder": f"L{receipt.get('layer')}", "repair": repair, "operation": operation,
               "before_sha256": receipt.get("source", {}).get("sha256"),
               "after_sha256": receipt.get("output", {}).get("sha256")}
    values = metrics if metrics is not None else _receipt_metrics(receipt)
    if values:
        details["metrics"] = values
    if attempt is not None:
        details["attempt"] = attempt
    if t2 is not None:
        details["t2"] = t2
    return {key: value for key, value in details.items() if value is not None}


def _receipt_metrics(receipt):
    before = (receipt.get("metrics") or {}).get("before") or {}
    after = (receipt.get("metrics") or {}).get("after") or {}
    seam = receipt.get("seam") or {}
    values = {}
    ssim = (seam.get("output") or {}).get("ssim_min")
    if type(ssim) in (int, float):
        values["ssim"] = ssim
    delta = after.get("delta_e_reference")
    if type(delta) in (int, float):
        values["dE"] = delta
    flicker = after.get("flicker")
    if type(flicker) in (int, float):
        values["flicker"] = flicker
    if type(before.get("flicker")) in (int, float):
        values["flicker_before"] = before["flicker"]
    return values


def _cost_keys(cost):
    return {"elapsed_seconds": cost.get("wall_seconds", cost.get("elapsed_seconds", 0)) or 0,
            "gpu_seconds": cost.get("gpu_seconds") or 0,
            "tokens": cost.get("tokens") or 0,
            "peak_vram_mib": cost.get("peak_vram_mib") or 0,
            "retries": cost.get("retries") or 0}


def _remember(receipt, outcome, cost, *, details=None, metrics=None, attempt=None, t2=None):
    try:
        from clapperboard import operational_knowledge
        record = getattr(operational_knowledge, "record_experience", None)
        if record is None:
            print("WARN: operational_knowledge.record_experience 尚未併入（D5）；修復收據已保存",
                  file=sys.stderr)
            return
        failure = receipt.get("failure") or {}
        record(
            work_id=receipt.get("work"), model=receipt.get("engine", "ffmpeg"),
            mode="salvage", shot_type=receipt.get("shot_type") or "unknown",
            control_signals=[f"layer:{receipt.get('layer')}", receipt.get("operation", "")],
            outcome=outcome, failure_codes=[failure.get("code")] if failure.get("code") else [],
            fix_actions=[failure.get("action")] if failure.get("action") else [],
            cost=_cost_keys(cost), receipt=receipt.get("run_key"),
            details=details if details is not None else _experience_details(
                receipt, metrics=metrics, attempt=attempt, t2=t2))
    except (OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        print(f"WARN: 無法寫入修復經驗：{exc}", file=sys.stderr)


def repair(*, work, shot, source, out, layer_number, operation, failure, parameters=None,
           reference=None, mask=None, timeout=1800):
    info = layer(layer_number)
    if operation not in info["operations"]:
        raise ProduceError(f"L{layer_number} 不支援 {operation}；可用 {', '.join(info['operations'])}")
    allowed = {item for row in route(failure) if row["layer"] == layer_number for item in row["operations"]}
    if operation not in allowed:
        raise ProduceError(f"失敗碼 {failure['code']} 的 L{layer_number} 不處理 {operation}；"
                           f"可用 {', '.join(sorted(allowed)) or '（無）'}")
    parameters = parameters or {}
    source = Path(source).resolve(strict=True)
    out = Path(out).resolve()
    if not source.is_file():
        raise ProduceError(f"來源不存在：{source}")
    if out == source or source.is_relative_to(out) or out.is_relative_to(source / "frames"):
        raise ProduceError("輸出不得覆寫來源或包住來源")
    info_source = _probe(source)
    reference_path = Path(reference).resolve(strict=True) if reference else None
    reference_info = _probe(reference_path) if reference_path else None
    if reference_path is not None and reference_path == source:
        raise ProduceError("參考鏡不得是來源本身")
    recipe = _recipe(failure, layer_number, operation,
                     {"path": str(source), "sha256": sha256(source)}, parameters,
                     {"path": str(reference_path), "sha256": sha256(reference_path)} if reference_path else None)
    key = _run_key(recipe)
    out.mkdir(parents=True, exist_ok=True)
    receipt_path = out / "receipt.json"
    if receipt_path.is_file():
        prior = visual.load(receipt_path)
        if prior.get("recipe") != recipe:
            raise ProduceError("輸出目錄已綁定其他修復輸入；請換 --out")
        if sha256(Path(prior["output"]["path"])) != prior["output"]["sha256"]:
            raise ProduceError("先前的修復輸出已改變")
        return prior

    started = time.monotonic()
    graph, extra_inputs, mode = [], [], "video"
    repair_span = None
    audio_stats = None
    try:
        if layer_number == 0:
            parameters = _normalize_editorial(parameters, operation, info_source)
            graph, extra_inputs = editorial(source, info_source, operation, parameters)
            expected = _estimate(0, operation, info_source, parameters)
            span_start = parameters.get("start", 0)
            span_end = parameters.get("end", span_start + parameters.get("count", 0))
            repair_span = [span_start, span_end]
        elif layer_number == 1:
            parameters = _normalize_signal(parameters, operation, source, info_source,
                                           reference_path, reference_info, out)
            graph, extra_inputs, mode = signal_repair(source, out / "video.part.mp4", info_source,
                                                      operation, parameters, reference_info)
            expected = info_source["frames"]
            if operation == "audio":
                mode = "audio"
        elif layer_number == 2:
            expected = info_source["frames"]
            if operation == "still":
                raise ProduceError(
                    "L2 單幀修補走既有的 scoped_visual 影像修補（work/shot/layer-run），不在此重造；"
                    "先以 workflow layers + 候選圖執行，再用 salvage review 記錄")
            model = _require_pin("rife_v4.25_heavy")
            parameters = _normalize_span(parameters, operation, info_source)
            produced = _interpolate_span(source, out, info_source, parameters["start"], parameters["end"],
                                         model, timeout)
            repair_span = [parameters["start"], parameters["end"]]
        elif layer_number == 3:
            expected = info_source["frames"]
            if operation == "inpaint":
                parameters = _normalize_span(parameters, operation, info_source)
                produced = _vace_inpaint(source, out, info_source, parameters["start"], parameters["end"],
                                         mask, timeout, parameters)
                repair_span = [parameters["start"], parameters["end"]]
            elif operation == "remove":
                _require_pin("void_pass1")
                _require_pin("raft_large")
                raise ProduceError(
                    "VOID 權重已釘選但尚未納入 ComfyUI 工作流建置；先用 VACE inpaint 做替換，"
                    "移除路線待 VOID 追蹤載入完成後啟用")
            elif operation == "motion":
                raise ProduceError(
                    "L3 動作/手部/臉走既有 clapperboard visual scoped-motion；"
                    "先產 scoped 片段並以 review_cascade 採納，再回 salvage review 記錄")
        else:
            raise ProduceError("L4 不下場生成；請用 salvage escalate 交給既有導演流程並計入重做上限")
    except ProduceError:
        raise

    target = out / ("audio.mp4" if mode == "audio" else "video.mp4")
    if mode == "audio":
        audio_stats = _encode_audio(out, source, info_source, operation, parameters, target)
        produced = target
    elif layer_number == 0:
        produced = target
        script = out / "graph.ffgraph"
        script.write_text(";\n".join(graph), encoding="utf-8")
        maps = ["-map", "[v]", "-map", "[a]"] if any(line.endswith("[a]") for line in graph) else ["-map", "[v]", "-an"]
        audio_args = ["-c:a", "aac", "-b:a", "256k"] if "[a]" in maps else []
        _run(["-i", source, *[str(item) for item in extra_inputs], "-/filter_complex", script.name,
              *maps, "-c:v", "libx264", "-preset", "fast", "-crf", "16",
              "-pix_fmt", "yuv420p", "-r", info_source["fps"], *audio_args,
              "-movflags", "+faststart", "-y", produced], cwd=out)
    elif layer_number in (2, 3):
        # The AI layer already wrote the fully assembled, audio-muxed MP4.
        produced = target
    else:
        produced = _encode(out, source, info_source, [line for line in graph
                                                      if not line.endswith("anullsink")],
                           extra_inputs, target, mode=mode)
    produced_info = _probe(produced)
    if produced_info["frames"] != expected and not (operation == "speed" and abs(produced_info["frames"] - expected) <= 2):
        raise ProduceError(f"修復輸出 {produced_info['frames']} 幀，預期 {expected}")
    _check_source(source, recipe["source"]["sha256"])
    after = analyze(produced)
    before = analyze(source)
    metrics = {"before": _summary(before), "after": _summary(after)}
    if reference_info is not None:
        ref_rgb = _decode(reference_path, 32, 18, "rgb24")
        metrics["before"]["delta_e_reference"] = delta_e(_decode(source, 32, 18, "rgb24"), ref_rgb)
        metrics["after"]["delta_e_reference"] = delta_e(_decode(produced, 32, 18, "rgb24"), ref_rgb)
    seam_result = None
    if repair_span:
        seam_result = {"output": seam(produced, repair_span[0]),
                       "source": seam(source, min(repair_span[0], info_source["frames"] - 1))}
    difference = out / "difference.png"
    _difference_contact(source, produced, difference, info_source["fps"])
    receipt = {
        "schema": SCHEMA, "kind": "salvage-repair", "work": work, "shot": shot,
        "shot_type": _shot_type(work, shot),
        "layer": layer_number, "layer_name": info["name"], "operation": operation,
        "failure": failure, "recipe": recipe, "run_key": key,
        "engine": "comfyui" if layer_number >= 2 else "ffmpeg",
        "source": {"path": str(source), "sha256": sha256(source), "frames": info_source["frames"],
                   "fps": info_source["fps"], "width": info_source["width"], "height": info_source["height"]},
        "output": {"path": str(produced), "sha256": sha256(produced), "frames": produced_info["frames"],
                   "fps": produced_info["fps"], "width": produced_info["width"],
                   "height": produced_info["height"]},
        "repair_span": repair_span, "parameters": parameters,
        "metrics": metrics, "seam": seam_result,
        "evidence": {"difference": {"path": str(difference), "sha256": sha256(difference)}},
        "audio": audio_stats,
        "cost": {"wall_seconds": round(time.monotonic() - started, 3),
                 "gpu_seconds": 0 if layer_number < 2 else None},
        "verification": {"source_unchanged": True, "decoded": True,
                         "frame_count": produced_info["frames"] == expected},
        "decision": {"state": "PENDING", "t2": None},
        "created_at": _now(),
    }
    path = _write_receipt(out, receipt)
    _remember(receipt, "REPAIRED", receipt["cost"])
    return visual.load(path)


def _summary(info):
    return {key: info[key] for key in ("frames", "fps", "width", "height", "luma_mean", "flicker",
                                       "sharpness", "rgb_mean", "rgb_std")}


def _shot_type(work_id, shot_id):
    """Reuse the director's shot taxonomy when D4 exposed it; never guess one."""
    from clapperboard.produce import ProduceError

    try:
        from clapperboard import object_continuity, scene_plan, work as work_module

        taxonomy = getattr(scene_plan, "shot_type", None)
        if taxonomy is None:
            return "unknown"
        spec = work_module.manifest(work_id)
        source = work_module.manifest_path(work_id).parent
        plan = object_continuity.current_plan(source, spec)
        shot = next(row for row in plan.get("shots", ()) if row["id"] == shot_id)
        return taxonomy(shot)
    except (OSError, ValueError, KeyError, TypeError, ImportError, StopIteration, ProduceError):
        return "unknown"


def _difference_contact(source, produced, target, fps):
    from PIL import Image
    import numpy as np

    first = _decode(source, 160, 90, "rgb24")
    second = _decode(produced, 160, 90, "rgb24")
    count = min(len(first), len(second))
    if count < 1:
        raise ProduceError("無足夠影格產生差異對照")
    picks = sorted({0, count // 2, count - 1})
    rows = []
    for index in picks:
        a, b = first[index].astype(np.int16), second[index].astype(np.int16)
        diff = np.abs(a - b).astype(np.uint8)
        rows.append(np.concatenate([a.astype(np.uint8), b.astype(np.uint8), diff], axis=1))
    Image.fromarray(np.concatenate(rows, axis=0)).save(target)


def _normalize_editorial(parameters, operation, info):
    total = info["frames"]
    if operation in ("trim", "hold"):
        start = int(parameters.get("start", -1))
        end = int(parameters.get("end", -1))
        if not 0 <= start < end <= total:
            raise ProduceError(f"{operation} 需要 0 <= start < end <= {total}")
        return {**parameters, "start": start, "end": end}
    if operation == "speed":
        factor = float(parameters.get("factor", 1.0))
        if not 0.5 <= factor <= 2.0:
            raise ProduceError("速度坡目前支援 0.5–2.0 倍（atempo 單段極限）")
        return {**parameters, "factor": factor}
    if operation == "reframe":
        crop = parameters.get("crop")
        if crop is None:
            zoom = float(parameters.get("zoom", 1.0))
            if not 1.0 <= zoom <= 2.0:
                raise ProduceError("推近倍率需在 1.0–2.0")
            width = int(info["width"] / zoom) // 2 * 2
            height = int(info["height"] / zoom) // 2 * 2
            x, y = (info["width"] - width) // 2, (info["height"] - height) // 2
            crop = [x, y, width, height]
        x, y, width, height = (int(value) for value in crop)
        if not (0 <= x and 0 <= y and width >= 2 and height >= 2
                and x + width <= info["width"] and y + height <= info["height"]):
            raise ProduceError("裁切範圍超出畫面")
        return {**parameters, "crop": [x, y, width, height]}
    if operation == "insert":
        start = int(parameters.get("start", -1))
        count = int(parameters.get("count", 0))
        insert_source = parameters.get("insert_source")
        if not 0 <= start <= total or count < 1 or not insert_source:
            raise ProduceError("insert 需要 start、count 與已存在的 insert_source")
        inserted = _probe(Path(insert_source))
        if inserted["fps"] != info["fps"] or count > inserted["frames"]:
            raise ProduceError("插入鏡的 fps 或長度不符")
        return {**parameters, "start": start, "count": count}
    return parameters


def _normalize_signal(parameters, operation, source, info, reference_path, reference_info, out):
    parameters = dict(parameters)
    if operation in ("color_match", "chain", "texture") and reference_path is None:
        raise ProduceError(f"{operation} 需要 --reference（相鄰已採納鏡或 D1 色卡量測）")
    if reference_info is not None and reference_info["fps"] != info["fps"]:
        raise ProduceError("參考鏡 fps 與來源不同")
    source_frames = _decode(source, 32, 18, "rgb24")
    parameters["source_stats"] = _color_stats(source_frames)
    if reference_path is not None:
        parameters["reference_stats"] = _color_stats(_decode(reference_path, 32, 18, "rgb24"))
    if operation == "stabilize":
        transforms = "transforms.trf"
        _run(["-y", "-i", source, "-vf", "vidstabdetect=result=" + transforms +
              ":shakiness=5:accuracy=9", "-f", "null", "-"], cwd=out)
        parameters["transforms"] = transforms
    if operation == "texture":
        target = _sharpness(reference_path)
        current = _sharpness(source)
        ratio = target / current if current > 1e-6 else 1.0
        parameters["unsharp"] = max(0.0, min(2.0, (ratio - 1.0) * 2.0)) if ratio > 1 else 0.0
        parameters["blur"] = max(0.0, min(0.8, (1.0 - ratio) * 2.0)) if ratio < 1 else 0.0
    if operation == "chain":
        current = _sharpness(source)
        ratio = _sharpness(reference_path) / current if current > 1e-6 else 1.0
        parameters.setdefault("unsharp", max(0.0, min(2.0, (ratio - 1.0) * 2.0)))
        parameters.setdefault("stabilize", True)
        transforms = "transforms.trf"
        _run(["-y", "-i", source, "-vf", "vidstabdetect=result=" + transforms +
              ":shakiness=5:accuracy=9", "-f", "null", "-"], cwd=out)
        parameters["transforms"] = transforms
    return parameters


def _normalize_span(parameters, operation, info):
    parameters = dict(parameters)
    start = int(parameters.get("start", -1))
    end = int(parameters.get("end", -1))
    if not 0 <= start < end <= info["frames"]:
        raise ProduceError(f"{operation} 需要 0 <= start < end <= {info['frames']}")
    return {**parameters, "start": start, "end": end}


def review(work_id, run_dir, note=None, timeout=180, top_k=1):
    from clapperboard import review_cascade, work

    directory = Path(run_dir).resolve()
    receipt_path = directory / "receipt.json"
    receipt = visual.load(receipt_path)
    if receipt.get("kind") != "salvage-repair":
        raise ProduceError("只重審修復收據，不審原始素材")
    spec = work.manifest(work_id)
    output = Path(receipt["output"]["path"])
    if sha256(output) != receipt["output"]["sha256"]:
        raise ProduceError("修復輸出已改變，不能以舊收據重審")
    review_media = output
    if receipt.get("repair_span"):
        start, end = receipt["repair_span"]
        review_media = directory / "review-segment.mp4"
        _segment(output, review_media, start, end, receipt["output"]["fps"])
    row = {
        "id": f"salvage-L{receipt['layer']}",
        "path": str(review_media),
        "sha256": sha256(review_media),
        "kind": "video",
        "shot": receipt.get("shot") or (receipt.get("failure") or {}).get("shot"),
        "mode": "salvage",
        "control_signals": [f"layer:{receipt['layer']}", receipt["operation"]],
        "critical": True,
        "detail_frames": [],
        "expected": {"frames": _probe(review_media)["frames"], "fps": receipt["output"]["fps"],
                     "width": receipt["output"]["width"], "height": receipt["output"]["height"]},
    }
    failure = receipt.get("failure") or {}
    text = note or (f"Only the repaired span of shot {row['shot']} was changed by L{receipt['layer']} "
                    f"{receipt['operation']}; verify {failure.get('element', 'the named element')} "
                    f"against the same direction. Do not claim user acceptance.")
    report = review_cascade.review(work_id, spec, [row], text, top_k=top_k, timeout=timeout)
    record = {"schema": SCHEMA, "kind": "salvage-review", "work": work_id, "run": str(directory),
              "run_receipt_sha256": sha256(receipt_path), "media": {"path": str(review_media),
              "sha256": row["sha256"]}, "report": report, "created_at": _now()}
    visual.save(directory / "review.json", record)
    if report.get("status") == "COMPLETE":
        decision = next((item for item in report.get("decisions", []) if item["id"] == row["id"]), {})
        value = decision.get("decision", "UNKNOWN")
        receipt["decision"] = {"state": value, "t2": report["key"]}
        visual.save(receipt_path, receipt)
        details = _experience_details(receipt, t2=report["key"])
        details["decision"] = value
        outcome = "ADOPTED" if value == "ADOPT" else "UNUSABLE" if value == "REVISE" else "REPAIRED"
        _remember(receipt, outcome, _review_cost_keys(report), details=details)
    return record


def escalate(work_id, shot, failure, note=""):
    from clapperboard import failure_codes

    count = failure_codes.require_redo_budget(work_id, shot)
    details = {"ladder": "L4", "repair": "regenerate", "attempt": count + 1}
    return {"schema": SCHEMA, "kind": "salvage-escalation", "work": work_id, "shot": shot,
            "layer": 4, "failure": failure, "redo_count": count, "details": details,
            "remaining_redo": failure_codes.REDO_LIMIT - count,
            "input_change": failure.get("input"),
            "note": note or "整鏡重生成是最後手段；先以同一失敗碼的修正輸入更新導演計畫。",
            "created_at": _now()}


def verify(run_dir):
    directory = Path(run_dir).resolve()
    receipt = visual.load(directory / "receipt.json")
    checks = {"source": sha256(Path(receipt["source"]["path"])) == receipt["source"]["sha256"],
              "output": sha256(Path(receipt["output"]["path"])) == receipt["output"]["sha256"],
              "difference": sha256(Path(receipt["evidence"]["difference"]["path"]))
              == receipt["evidence"]["difference"]["sha256"],
              "decoded": _probe(receipt["output"]["path"])["frames"] == receipt["output"]["frames"]}
    return {"schema": SCHEMA, "kind": "salvage-verify", "run": str(directory),
            "pass": all(checks.values()), "checks": checks}


# ---------------------------------------------------------------------------
# CLI


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="clapperboard salvage",
        description="依失敗碼只修點名範圍的後製修復階梯（L0 剪輯救援、L1 訊號修復、L2 幀級、L3 區域、L4 重生成）",
        epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)

    plan_parser = commands.add_parser("plan", help="從 T2 REVISE 收據列出失敗碼與便宜到昂貴的路線")
    plan_parser.add_argument("review", type=Path)
    plan_parser.add_argument("--work")

    repair_parser = commands.add_parser("repair", help="執行一層修復並寫入收據、對照與接縫量測")
    repair_parser.add_argument("--layer", type=int, required=True, choices=range(0, 5))
    repair_parser.add_argument("--operation", required=True)
    repair_parser.add_argument("--source", type=Path, required=True)
    repair_parser.add_argument("--failure", type=Path, required=True, help="D4 結構化失敗碼 JSON")
    repair_parser.add_argument("--out", type=Path, required=True)
    repair_parser.add_argument("--work", required=True)
    repair_parser.add_argument("--shot", required=True)
    repair_parser.add_argument("--reference", type=Path, help="相鄰已採納鏡（色/亮度與顆粒目標）")
    repair_parser.add_argument("--mask", type=Path, help="L3 區域遮罩，尺寸需與來源相同")
    repair_parser.add_argument("--start", type=int)
    repair_parser.add_argument("--end", type=int)
    repair_parser.add_argument("--count", type=int)
    repair_parser.add_argument("--factor", type=float)
    repair_parser.add_argument("--zoom", type=float)
    repair_parser.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    repair_parser.add_argument("--insert-source", type=Path)
    repair_parser.add_argument("--prompt")
    repair_parser.add_argument("--negative")
    repair_parser.add_argument("--steps", type=int, default=20)
    repair_parser.add_argument("--cfg", type=float, default=6.0)
    repair_parser.add_argument("--seed", type=int, default=1701)
    repair_parser.add_argument("--timeout", type=int, default=1800)

    review_parser = commands.add_parser("review", help="只重審修復區段（T0/T1/T2）")
    review_parser.add_argument("work")
    review_parser.add_argument("run", type=Path)
    review_parser.add_argument("--note")
    review_parser.add_argument("--timeout", type=int, default=180)
    review_parser.add_argument("--top-k", type=int, default=1)

    escalate_parser = commands.add_parser("escalate", help="L4：確認重做上限並交出改輸入的重生成單")
    escalate_parser.add_argument("work")
    escalate_parser.add_argument("--shot", required=True)
    escalate_parser.add_argument("--failure", type=Path, required=True)
    escalate_parser.add_argument("--note")

    verify_parser = commands.add_parser("verify", help="重新核對修復收據與輸出雜湊")
    verify_parser.add_argument("run", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.action == "plan":
            result = plan(args.review, args.work)
        elif args.action == "repair":
            failure = _load_failure(args.failure)
            parameters = {}
            for name in ("start", "end", "count", "factor", "zoom", "seed", "steps", "cfg"):
                value = getattr(args, name)
                if value is not None:
                    parameters[name] = value
            if args.crop:
                parameters["crop"] = args.crop
            if args.insert_source:
                parameters["insert_source"] = str(args.insert_source.resolve())
            if args.prompt:
                parameters["prompt"] = args.prompt
            if args.negative is not None:
                parameters["negative"] = args.negative
            result = repair(work=args.work, shot=args.shot, source=args.source, out=args.out,
                            layer_number=args.layer, operation=args.operation, failure=failure,
                            parameters=parameters, reference=args.reference, mask=args.mask,
                            timeout=args.timeout)
        elif args.action == "review":
            result = review(args.work, args.run, args.note, args.timeout, args.top_k)
        elif args.action == "escalate":
            result = escalate(args.work, args.shot, _load_failure(args.failure), args.note)
        else:
            result = verify(args.run)
    except (ProduceError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
