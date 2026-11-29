"""stdin-json/1 adapter: build and render the NPR shop film with Blender 5.3 (v0.4).

Version 0.4 renders each scene shot for the frames the host requested.  0.3.0 rendered a
fixed 96 frames per scene shot (4 s at 24 fps) and padded every longer shot by cloning the
last frame with ffmpeg tpad; new-work shots are 13-14 s, so 79 % of the master in
quality-20261130-0143 was frozen.  The adapter now derives one render length per scene
shot (the longest requested shot that maps onto it), passes it to scene.py through
LS5_SCENE_FRAMES, and trims each requested shot to its own frame count.  frame cloning
survives only as an explicit fallback for a renderer that produced too few frames; if it
is used the reply records rendered_frames / cloned_frames per clip.  A 96-frame request
keeps the exact 0.3.0 behaviour so old requests and the factory render stay byte-identical.

Version 0.3 consumes the optional params.creative block written by
production/creative_binding.py (schema ls5-creative-binding/1, stage CLIPS) and the
validated request["settings"] supplied by plugin_registry.run.  Only renderer
primitives that exist in scene.py are honoured:

    camera      -> camera lens (NNmm token) and camera move path (locked/push/pull/pan)
    entry/exit  -> character entry/exit timing and direction over the shot
    performance -> gesture (arm rotation) amplitude scale
    settings    -> engine (workbench only), resolution (540x960) and samples
                   (Workbench render AA -> scene.display.render_aa)

The CLIPS creative whitelist is performance/camera/entry/exit/sound; text values are
interpreted only through the documented ASCII vocabulary below.  Values that the
renderer cannot honour are reported in reply["creative"]["unsupported_fields"] /
["ignored_values"] and are never silently mapped onto an unrelated primitive:
"sound" has no audio primitive here (the clips are encoded -an), palette/kelvin/
lighting are KEYFRAMES-whitelist fields and are not read by this adapter.

Without params.creative and without settings the request runs the exact 0.2.0 code
path (no creative.json, same Blender command, same env, same ffmpeg arguments), so
output bytes are identical.  A malformed creative block never fails a render; the
adapter reports the shots/fields it applied instead.  The adapter never raises past
main().
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

DEFAULT_BLENDER = r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"
SCENE_FRAMES = 96  # authored animation length; per shot render length is request driven
SCENE_SHOTS = 3
DEFAULT_SHOTS = [{"shot": 1, "start_frame": 1, "end_frame": 96},
                 {"shot": 2, "start_frame": 96, "end_frame": 192},
                 {"shot": 3, "start_frame": 192, "end_frame": 288}]
MAX_FRAMES = 24 * 120
BLENDER_TIMEOUT_S = 1500
ENCODE_TIMEOUT_S = 600

CLIPS_FIELDS = ("performance", "camera", "entry", "exit", "sound")
CAMERA_MOVES = {
    "locked": "locked", "static": "locked",
    "slow-push": "push", "push-in": "push", "push": "push", "dolly-in": "push",
    "slow-pull": "pull", "pull-back": "pull", "pull-out": "pull", "dolly-out": "pull",
    "pan-left": "pan-left", "pan-right": "pan-right",
}
ENTRY_TOKENS = {"from-left": "from-left", "from-right": "from-right",
                "delayed": "delayed", "immediate": "immediate"}
EXIT_TOKENS = {"exit-left": "exit-left", "exit-right": "exit-right",
               "holds": "holds", "hold": "holds", "stays": "holds"}
PERFORMANCE_SCALES = {"subtle": 0.6, "restrained": 0.6,
                      "exaggerated": 1.5, "emphatic": 1.5, "big": 1.5}
LENS_RE = re.compile(r"(\d{2,3})mm", re.IGNORECASE)
SAMPLES_TO_AA = ((1, "OFF"), (2, "FXAA"), (5, "5"), (8, "8"), (11, "11"),
                 (16, "16"), (32, "32"))
UNSUPPORTED_SETTINGS = {"engine": "only the Workbench engine is rendered by scene.py"}


class AdapterFailure(Exception):
    def __init__(self, failure: str, message: str):
        super().__init__(message)
        self.failure = failure


def reply(payload: dict) -> int:
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _ffmpeg_candidates() -> list[Path]:
    """ffmpeg locations: explicit env, the bundled runtime, then PATH."""
    candidates: list[Path] = []
    for key in ("LS5_FFMPEG", "LS5_FFMPEG_EXE"):
        value = os.environ.get(key)
        if value:
            candidates.append(Path(value))
    runtime = os.environ.get("LS5_RUNTIME_DIR")
    if runtime:
        candidates.append(Path(runtime) / "ffmpeg" / "bin" / "ffmpeg.exe")
    root = os.environ.get("LS5_ROOT")
    if root:
        candidates.append(Path(root) / "runtime" / "ffmpeg" / "bin" / "ffmpeg.exe")
    return candidates


def find_ffmpeg() -> str | None:
    for candidate in _ffmpeg_candidates():
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffmpeg")


def find_blender() -> Path | None:
    for candidate in (os.environ.get("LS5_BLENDER"), os.environ.get("BLENDER"),
                      DEFAULT_BLENDER, shutil.which("blender")):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def parse_fps(request: dict) -> int:
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    raw = request.get("fps") or params.get("fps") or 24
    try:
        fps = int(round(float(raw)))
    except (TypeError, ValueError):
        raise AdapterFailure("protocol_error", "fps must be a number")
    if not 1 <= fps <= 120:
        raise AdapterFailure("protocol_error", "fps out of range")
    return fps


def parse_shots(raw) -> list[dict]:
    """Return [{shot, frames, scene_shot}] for each requested shot."""
    if raw is None or raw == "" or raw == []:
        raw = DEFAULT_SHOTS
    if isinstance(raw, str):  # tolerate legacy "1,2,3"
        try:
            raw = [{"shot": int(value)} for value in raw.split(",") if value.strip()]
        except ValueError:
            raise AdapterFailure("protocol_error", "bad legacy shots string")
    if not isinstance(raw, list):
        raise AdapterFailure("protocol_error", "shots must be a list")
    plan = []
    for index, item in enumerate(raw, start=1):
        if isinstance(item, int) and not isinstance(item, bool):
            item = {"shot": item}
        if not isinstance(item, dict):
            raise AdapterFailure("protocol_error", "shot entries must be objects")
        try:
            shot = int(item.get("shot", index))
            start, end = item.get("start_frame"), item.get("end_frame")
            frames = int(end) - int(start) if start is not None and end is not None else SCENE_FRAMES
        except (TypeError, ValueError):
            raise AdapterFailure("protocol_error", "shot bounds must be integers")
        if shot < 1:
            raise AdapterFailure("protocol_error", "shot numbers start at 1")
        if not 0 < frames <= MAX_FRAMES:
            raise AdapterFailure("protocol_error", "shot %d frame range out of bounds" % shot)
        plan.append({"shot": shot, "frames": frames, "scene_shot": (shot - 1) % SCENE_SHOTS + 1})
    if not plan:
        raise AdapterFailure("protocol_error", "no shots requested")
    if len({row["shot"] for row in plan}) != len(plan):
        raise AdapterFailure("protocol_error", "duplicate shot numbers")
    return plan


def scene_frame_plan(plan: list[dict]) -> dict[int, int]:
    """Frames to render per scene shot: the longest requested shot that maps onto it.

    One scene shot can serve several requested shots (requested shots map cyclically onto
    scene shots 1..3); rendering it once at the longest length and trimming each requested
    clip keeps one Blender invocation per needed scene shot, exactly like 0.3.0.
    """
    frames: dict[int, int] = {}
    for row in plan:
        scene_shot = row["scene_shot"]
        frames[scene_shot] = max(frames.get(scene_shot, 0), int(row["frames"]))
    return frames

def _words(value: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", value.lower()) if word]


def _find_token(value: str, table: dict[str, str]) -> str | None:
    """Longest documented token that appears as a whole word group in value."""
    lowered = value.lower()
    for token in sorted(table, key=len, reverse=True):
        if re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", lowered):
            return table[token]
    return None


def parse_row(row: dict) -> tuple[dict, list[dict], list[str]]:
    """Map one CLIPS creative row onto scene primitives; never fail on bad data."""
    look: dict = {}
    ignored: list[dict] = []
    unsupported: list[str] = []
    camera = row.get("camera")
    if isinstance(camera, str) and camera.strip():
        text = camera.strip()[:300]
        match = LENS_RE.search(text)
        if match and 8 <= int(match.group(1)) <= 300:
            look["lens_mm"] = int(match.group(1))
        move = _find_token(text, CAMERA_MOVES)
        if move:
            look["camera"] = move
        elif "lens_mm" not in look:
            ignored.append({"field": "camera", "value": text[:120]})
        elif not LENS_RE.search(text):
            ignored.append({"field": "camera", "value": text[:120]})
    for field, table, name in (("entry", ENTRY_TOKENS, "entry"), ("exit", EXIT_TOKENS, "exit")):
        value = row.get(field)
        if isinstance(value, str) and value.strip():
            token = _find_token(value, table)
            if token:
                look[name] = token
            else:
                ignored.append({"field": field, "value": value.strip()[:120]})
    performance = row.get("performance")
    if isinstance(performance, str) and performance.strip():
        lowered = performance.lower()
        scale = None
        for token, value in PERFORMANCE_SCALES.items():
            if re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", lowered):
                scale = value
                break
        if scale is None and re.search(r"\b(\d{1,2})%?\b", lowered):
            scale = None  # numeric amplitudes are not a documented primitive
        if scale is not None:
            look["performance_scale"] = scale
        else:
            ignored.append({"field": "performance", "value": performance.strip()[:120]})
    for field in row:
        if field == "shot":
            continue
        if field not in CLIPS_FIELDS:
            unsupported.append(field)
        elif field == "sound":
            unsupported.append("sound")
    return look, ignored, sorted(set(unsupported))


def parse_creative(request: dict, plan: list[dict]) -> tuple[dict[int, dict], dict, bool]:
    """Return ({requested_shot: look}, report, block_present)."""
    report = {"stage": None, "ignored_values": [], "unsupported_fields": [],
              "shared_scene_shots": []}
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    block = params.get("creative")
    if not isinstance(block, dict):
        return {}, report, False
    report["stage"] = block.get("stage") if isinstance(block.get("stage"), str) else None
    if report["stage"] not in (None, request.get("stage")):
        return {}, report, False
    rows = block.get("shots")
    if not isinstance(rows, list):
        return {}, report, True
    for row in rows:
        if not isinstance(row, dict):
            continue
        shot = row.get("shot")
        if isinstance(shot, bool) or not isinstance(shot, int) or shot < 1:
            continue
        look, ignored, unsupported = parse_row(row)
        report["ignored_values"].extend({"shot": shot, **item} for item in ignored)
        report["unsupported_fields"].extend(unsupported)
        if look:
            report.setdefault("looks", {})[shot] = look
    report["unsupported_fields"] = sorted(set(report["unsupported_fields"]))
    return report.pop("looks", {}) or {}, report, True


def parse_settings(request: dict) -> tuple[dict, dict]:
    """Validate request.settings; fail closed on a setting the renderer cannot honour."""
    raw = request.get("settings")
    if not isinstance(raw, dict) or not raw:
        return {}, {}
    settings: dict = {}
    engine = raw.get("engine")
    if engine is not None:
        if engine != "workbench":
            raise AdapterFailure(
                "unsupported_setting",
                "engine %r is not rendered: scene.py only builds the Workbench scene" % (engine,))
        settings["engine"] = "workbench"
    resolution = raw.get("resolution")
    if resolution is not None:
        if resolution != "540x960":
            raise AdapterFailure("unsupported_setting",
                                 "resolution %r is not rendered: scene.py is 540x960" % (resolution,))
        settings["resolution"] = resolution
    samples = raw.get("samples")
    if samples is not None:
        if isinstance(samples, bool) or not isinstance(samples, int):
            raise AdapterFailure("protocol_error", "settings.samples must be an integer")
        level = min(max(samples, 1), 32)
        render_aa = min(SAMPLES_TO_AA, key=lambda item: abs(item[0] - level))[1]
        settings["samples"] = samples
        settings["render_aa"] = render_aa
    return settings, dict(settings)


def creative_payload(plan: list[dict], looks: dict[int, dict], report: dict,
                     rendered: dict[str, dict]) -> dict | None:
    applied = []
    for row in plan:
        look = looks.get(row["shot"])
        if not look:
            continue
        actual = rendered.get("shot-%d" % row["scene_shot"]) or {}
        actual = actual.get("creative") if isinstance(actual.get("creative"), dict) else actual
        applied.append({"shot": row["shot"], "scene_shot": row["scene_shot"], **look,
                        "lens_actual": actual.get("lens_mm"),
                        "camera_start": actual.get("camera_start"),
                        "camera_end": actual.get("camera_end"),
                        "entry_actual": actual.get("entry"),
                        "exit_actual": actual.get("exit"),
                        "performance_actual": actual.get("performance_scale")})
    payload = {
        "stage": report.get("stage"),
        "schema": "ls5-blender-creative-reply/1",
        "applied_shots": sorted(look for look in looks),
        "applied": applied,
        "unsupported_fields": report.get("unsupported_fields") or [],
        "ignored_values": report.get("ignored_values") or [],
        "shared_scene_shots": report.get("shared_scene_shots") or [],
    }
    return payload


def write_creative_json(out_dir: Path, plan: list[dict], looks: dict[int, dict],
                        report: dict) -> dict:
    scene_shots: dict[str, dict] = {}
    for row in plan:
        look = looks.get(row["shot"])
        if not look:
            continue
        key = str(row["scene_shot"])
        if key in scene_shots:
            scene_shots[key]["requested_shots"].append(row["shot"])
            if scene_shots[key]["look"] != look:
                report["shared_scene_shots"].append({"scene_shot": row["scene_shot"],
                                                     "requested_shots":
                                                     scene_shots[key]["requested_shots"]})
        else:
            scene_shots[key] = {"look": look, "requested_shots": [row["shot"]]}
    payload = {"schema": "ls5-blender-creative/1", "scene_shots": scene_shots}
    (out_dir / "creative.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def count_frames(frames_dir: Path) -> int:
    """Rendered PNG frames that actually exist in a scene shot frame directory."""
    try:
        return sum(1 for path in frames_dir.glob("frame-*.png") if path.is_file())
    except OSError:
        return 0


def encode(ffmpeg: str, frames_dir: Path, target: Path, fps: int, frames: int,
           available: int) -> int:
    """Encode exactly `frames` frames; return how many were cloned as a fallback.

    0.4.0 normally renders the full shot, so available >= frames and no padding happens.
    If a renderer produced fewer frames than requested (defensive only) the last frame is
    cloned with tpad, and the count is reported to the host instead of hiding it.
    """
    cloned = max(0, int(frames) - max(0, int(available)))
    partial = target.with_name(target.stem + ".partial.mp4")
    video_filter = "format=yuv420p"
    if cloned:
        video_filter = "tpad=stop_mode=clone:stop=%d,format=yuv420p" % cloned
    command = [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(fps), "-start_number", "1",
               "-i", str(frames_dir / "frame-%04d.png"), "-vf", video_filter, "-frames:v", str(frames),
               "-r", str(fps), "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16",
               "-movflags", "+faststart", "-f", "mp4", str(partial)]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=ENCODE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise AdapterFailure("timeout", "ffmpeg encode timed out for " + target.name)
    except OSError as exc:
        raise AdapterFailure("nonzero_exit", "ffmpeg spawn failed: " + type(exc).__name__)
    if proc.returncode != 0 or not partial.is_file():
        if partial.exists():
            partial.unlink()
        raise AdapterFailure("nonzero_exit", "ffmpeg failed for %s: %s"
                             % (target.name, (proc.stderr or "").strip()[-200:]))
    os.replace(partial, target)
    return cloned


def run(request: dict, written: list[Path]) -> dict:
    out_text = str(request.get("out_dir") or "")
    out_dir = Path(out_text)
    if not out_text or not out_dir.is_absolute():
        raise AdapterFailure("protocol_error", "absolute out_dir required")
    fps = parse_fps(request)
    plan = parse_shots(request.get("shots"))
    looks, report, block_present = parse_creative(request, plan)
    settings, settings_reply = parse_settings(request)
    blender = find_blender()
    if blender is None:
        raise AdapterFailure("not_configured", "Blender not found (set LS5_BLENDER)")
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise AdapterFailure("protocol_error", "ffmpeg unavailable")
    out_dir.mkdir(parents=True, exist_ok=True)
    creative_path = out_dir / "creative.json"
    if looks:
        write_creative_json(out_dir, plan, looks, report)
    elif creative_path.exists():
        creative_path.unlink()  # a stale file must never steer a no-card render
    scene = Path(__file__).with_name("scene.py")
    result_path = out_dir / "blender-result.json"
    if result_path.exists():
        result_path.unlink()
    scene_frames = scene_frame_plan(plan)
    needed = sorted(scene_frames)
    env = dict(os.environ)
    env["LS5_SHOTS"] = ",".join("shot-%d" % index for index in needed)
    env["LS5_SCENE_FRAMES"] = ",".join("%d:%d" % (index, scene_frames[index])
                                      for index in needed)
    if settings.get("render_aa"):
        env["LS5_RENDER_AA"] = settings["render_aa"]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [str(blender), "--background", "--factory-startup", "--python", str(scene),
             "--", str(out_dir), str(result_path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=BLENDER_TIMEOUT_S, env=env,
        )
    except subprocess.TimeoutExpired:
        raise AdapterFailure("timeout", "Blender render timed out")
    except OSError as exc:
        raise AdapterFailure("nonzero_exit", "Blender spawn failed: " + type(exc).__name__)
    render_s = round(time.monotonic() - started, 2)
    if proc.returncode != 0:
        raise AdapterFailure("nonzero_exit", (proc.stderr or proc.stdout or "").strip()[-300:])
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
        rendered = {row["shot"]: row for row in result.get("shots", [])}
        frames_dirs = {row["shot"]: Path(row["frames_dir"]) for row in result.get("shots", [])}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AdapterFailure("protocol_error", "bad Blender result: " + type(exc).__name__)
    clips = []
    for row in plan:
        name = "shot-%d" % row["scene_shot"]
        frames_dir = frames_dirs.get(name)
        if frames_dir is None or not (frames_dir / "frame-0001.png").is_file():
            raise AdapterFailure("protocol_error", "scene shot %d produced no frames" % row["scene_shot"])
        target = out_dir / ("shot-%d.mp4" % row["shot"])
        rendered_row = rendered.get(name) or {}
        rendered_frames = int(rendered_row.get("frames") or 0)
        available = max(rendered_frames, count_frames(frames_dir))
        cloned = encode(ffmpeg, frames_dir, target, fps, row["frames"], available)
        written.append(target)
        clips.append({"shot": row["shot"], "mp4": str(target.resolve()), "sha256": digest(target),
                      "bytes": target.stat().st_size, "frames": row["frames"],
                      "scene_shot": row["scene_shot"], "rendered_frames": available,
                      "cloned_frames": cloned})
    payload = {"ok": True, "clips": clips, "resolution": [540, 960], "fps": fps,
               "scene_frames": {str(index): scene_frames[index] for index in needed},
               "render_s": render_s, "elapsed_s": round(time.monotonic() - started, 2)}
    if block_present:
        payload["creative"] = creative_payload(plan, looks, report, rendered)
    if settings_reply:
        payload["settings"] = {"requested": dict(request.get("settings") or {}),
                               "applied": settings_reply}
    return payload


def main() -> int:
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
    except ValueError:
        return reply({"ok": False, "failure": "protocol_error", "error": "bad request json"})
    written: list[Path] = []
    try:
        return reply(run(request, written))
    except AdapterFailure as exc:
        failure, error = exc.failure, str(exc)
    except Exception as exc:  # report rather than crash the host
        failure, error = "nonzero_exit", type(exc).__name__ + ": " + str(exc)
    for path in written:  # no partial clip set on failure
        try:
            path.unlink()
        except OSError:
            pass
    return reply({"ok": False, "failure": failure, "error": error[:300]})


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # last-resort guard: never raise uncaught
        print(json.dumps({"ok": False, "failure": "nonzero_exit", "error": type(exc).__name__}))
        raise SystemExit(0)
