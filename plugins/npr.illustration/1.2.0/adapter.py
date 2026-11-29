"""stdin-json/1 adapter around the original NPR illustration renderer (v1.2).

Version 1.2 consumes the optional params.creative block written by
production/creative_binding.py (schema ls5-creative-binding/1).  Per shot it passes
the whitelisted look to picture.frame(): palette recolours the existing background()
top/bottom gradient, kelvin applies a warm/cool channel shift, lens_mm/framing widen
the existing zoom/crop.  Without params.creative the request runs the exact 1.1.0
code path (same frames, same ffmpeg arguments), so output bytes are identical; the
adapter also never fails a render because creative data is malformed, it reports the
shots it applied instead.

Accepts the LS5 v2 stage request (shots as a list of {shot,start_frame,end_frame})
and the legacy comma-string shots ("1,2,3"). Each requested shot is rendered with
picture.frame() at the requested fps and frame count and encoded as H.264. The
adapter never raises past main().
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

def _ffmpeg_candidates() -> list[str]:
    """FFmpeg locations derived from the installed Clapperboard environment."""
    candidates: list[str] = []
    for name in ("LS5_FFMPEG", "LS5_FFMPEG_EXE"):
        value = os.environ.get(name)
        if value:
            candidates.append(value)
    runtime = os.environ.get("LS5_RUNTIME_DIR")
    if runtime:
        candidates.append(str(Path(runtime) / "ffmpeg" / "bin" / "ffmpeg.exe"))
    root = os.environ.get("LS5_ROOT")
    if root:
        candidates.append(str(Path(root) / "runtime" / "ffmpeg" / "bin" / "ffmpeg.exe"))
    return candidates

DEFAULT_FRAMES = 96
MAX_FRAMES = 24 * 120
ENCODE_TIMEOUT_S = 300
LOOK_TEXT_FIELDS = ("framing", "lighting", "palette")
LOOK_INT_RANGES = {"lens_mm": (8, 300), "kelvin": (1000, 20000)}


class AdapterFailure(Exception):
    def __init__(self, failure: str, message: str):
        super().__init__(message)
        self.failure = failure


def reply(payload: dict) -> int:
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def fail(failure: str, error: str) -> int:
    return reply({"ok": False, "failure": failure, "error": error[:300]})


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def find_ffmpeg() -> str | None:
    for candidate in _ffmpeg_candidates():
        if Path(candidate).is_file():
            return candidate
    return shutil.which("ffmpeg")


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


def parse_shots(raw) -> list[tuple[int, int]]:
    """Return [(shot_number, frame_count)] from v2 list or legacy comma string."""
    if raw is None or raw == "" or raw == []:
        raw = "1,2,3"
    plan: list[tuple[int, int]] = []
    if isinstance(raw, (str, int)):
        for value in str(raw).split(","):
            if value.strip():
                try:
                    plan.append((int(value.strip()), DEFAULT_FRAMES))
                except ValueError:
                    raise AdapterFailure("protocol_error", "bad legacy shot value: %r" % value.strip()[:20])
    elif isinstance(raw, list):
        for index, item in enumerate(raw, start=1):
            if isinstance(item, bool):
                raise AdapterFailure("protocol_error", "bad shot entry")
            if isinstance(item, (int, str)):
                try:
                    plan.append((int(item), DEFAULT_FRAMES))
                except ValueError:
                    raise AdapterFailure("protocol_error", "bad shot entry")
                continue
            if not isinstance(item, dict):
                raise AdapterFailure("protocol_error", "shot entries must be objects")
            try:
                shot = int(item.get("shot", index))
                start, end = item.get("start_frame"), item.get("end_frame")
                frames = int(end) - int(start) if start is not None and end is not None else DEFAULT_FRAMES
            except (TypeError, ValueError):
                raise AdapterFailure("protocol_error", "shot bounds must be integers")
            if frames <= 0:
                raise AdapterFailure("protocol_error", "shot %d has empty frame range" % shot)
            plan.append((shot, frames))
    else:
        raise AdapterFailure("protocol_error", "shots must be a list or comma string")
    if not plan:
        raise AdapterFailure("protocol_error", "no shots requested")
    for shot, frames in plan:
        if shot < 1:
            raise AdapterFailure("protocol_error", "shot numbers start at 1")
        if frames > MAX_FRAMES:
            raise AdapterFailure("protocol_error", "shot %d exceeds %d frames" % (shot, MAX_FRAMES))
    if len({shot for shot, _ in plan}) != len(plan):
        raise AdapterFailure("protocol_error", "duplicate shot numbers")
    return plan


def parse_look(request: dict) -> dict[int, dict]:
    """Whitelist-validate the creative look per shot; malformed data is skipped, never fatal."""
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    block = params.get("creative")
    if not isinstance(block, dict):
        return {}
    stage = block.get("stage")
    if stage is not None and stage != request.get("stage"):
        return {}
    rows = block.get("shots")
    if not isinstance(rows, list):
        return {}
    look: dict[int, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        shot = row.get("shot")
        if isinstance(shot, bool) or not isinstance(shot, int) or shot < 1:
            continue
        values: dict[str, object] = {}
        for name in LOOK_TEXT_FIELDS:
            value = row.get(name)
            if isinstance(value, str) and 0 < len(value) <= 4000:
                values[name] = value
        for name, (low, high) in LOOK_INT_RANGES.items():
            value = row.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
                values[name] = value
        if values:
            look[shot] = values
    return look


def render(picture, ffmpeg: str, shot: int, frames: int, out_dir: Path, fps: int,
           look: dict | None = None) -> Path:
    target = out_dir / ("shot-%d.mp4" % shot)
    partial = out_dir / ("shot-%d.partial.mp4" % shot)
    command = [ffmpeg, "-v", "error", "-xerror", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", "%dx%d" % (picture.WIDTH, picture.HEIGHT), "-r", str(fps), "-i", "pipe:0", "-an",
               "-c:v", "libx264", "-threads:v", "2", "-preset", "veryfast", "-bf", "0",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(partial)]
    try:
        worker = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE)
    except OSError as exc:
        raise AdapterFailure("nonzero_exit", "ffmpeg spawn failed: " + type(exc).__name__)
    try:
        try:
            for index in range(frames):
                worker.stdin.write(picture.frame(shot, index, fps, look).tobytes())
            worker.stdin.close()
        except (BrokenPipeError, OSError):
            pass  # ffmpeg exited early; its exit status and stderr explain why
        try:
            _, err = worker.communicate(timeout=ENCODE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise AdapterFailure("timeout", "ffmpeg encode timed out for shot %d" % shot)
        if worker.returncode != 0:
            tail = (err or b"").decode("utf-8", "replace").strip()[-200:]
            raise AdapterFailure("nonzero_exit", "ffmpeg failed for shot %d: %s" % (shot, tail))
        os.replace(partial, target)
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()
        if partial.exists():
            partial.unlink()
    return target


def main() -> int:
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
    except ValueError:
        return fail("protocol_error", "bad request json")
    written: list[Path] = []
    try:
        out_dir = Path(str(request.get("out_dir") or ""))
        if not str(request.get("out_dir") or "") or not out_dir.is_absolute():
            raise AdapterFailure("protocol_error", "absolute out_dir required")
        fps = parse_fps(request)
        plan = parse_shots(request.get("shots"))
        look = parse_look(request)
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise AdapterFailure("protocol_error", "ffmpeg unavailable")
        try:
            import picture  # imported late so a missing font/Pillow becomes a reported failure
        except Exception as exc:
            raise AdapterFailure("nonzero_exit", "picture import failed: " + type(exc).__name__)
        out_dir.mkdir(parents=True, exist_ok=True)
        clips = []
        for shot, frames in plan:
            path = render(picture, ffmpeg, shot, frames, out_dir, fps, look.get(shot))
            written.append(path)
            clips.append({"shot": shot, "mp4": str(path.resolve()), "sha256": digest(path),
                          "bytes": path.stat().st_size, "frames": frames})
    except AdapterFailure as exc:
        cleanup(written)
        return fail(exc.failure, str(exc))
    except Exception as exc:  # report rather than crash the host
        cleanup(written)
        return fail("nonzero_exit", type(exc).__name__ + ": " + str(exc))
    result = {"ok": True, "clips": clips, "resolution": [picture.WIDTH, picture.HEIGHT], "fps": fps}
    if look:
        result["creative"] = {"stage": (request.get("params") or {}).get("creative", {}).get("stage")
                              if isinstance(request.get("params"), dict) else None,
                              "applied_shots": sorted(look)}
    return reply(result)


def cleanup(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # last-resort guard: never raise uncaught
        print(json.dumps({"ok": False, "failure": "nonzero_exit", "error": type(exc).__name__}))
        raise SystemExit(0)
