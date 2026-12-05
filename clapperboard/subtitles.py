"""SRT/WebVTT subtitles: parse, align to frames, sidecars and mov_text muxing.

Only standard SRT and WebVTT are accepted. Timestamps are rounded to the
nearest frame at the cut fps; after rounding cues must stay ordered,
non-overlapping and inside the delivered frame count. Parsing never moves a
cue to fit a dialogue track: mismatches are reported as warnings.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import re

from clapperboard import produce

SRT_TIME = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})$")
VTT_TIME = re.compile(r"^(?:(\d{1,2}):)?(\d{2}):(\d{2})\.(\d{3})$")
CANDIDATES = ("subtitles.srt", "subtitles.vtt", "captions.srt", "captions.vtt",
              "dialogue.srt", "dialogue.vtt")


@dataclass(frozen=True)
class Cue:
    index: int
    start_ms: int
    end_ms: int
    start_frame: int
    end_frame: int
    text: str


@dataclass(frozen=True)
class Subtitle:
    path: Path
    format: str
    fps: int
    total_frames: int
    cues: tuple[Cue, ...]
    sha256: str

    @property
    def first_frame(self) -> int:
        return self.cues[0].start_frame

    @property
    def last_frame(self) -> int:
        return self.cues[-1].end_frame


def _error(path: Path, detail: str) -> produce.ProduceError:
    return produce.ProduceError(f"invalid subtitle {path}: {detail}")


def _parse_time(value: str, fmt: str, path: Path) -> int:
    value = value.strip()
    if fmt == "srt":
        match = SRT_TIME.fullmatch(value)
        if not match:
            raise _error(path, f"bad SRT timestamp {value!r}")
        hours, minutes, seconds, millis = map(int, match.groups())
    else:
        match = VTT_TIME.fullmatch(value)
        if not match:
            raise _error(path, f"bad WebVTT timestamp {value!r}")
        hours, minutes, seconds, millis = match.groups()
        hours = int(hours) if hours is not None else 0
        minutes, seconds, millis = int(minutes), int(seconds), int(millis)
    if minutes > 59 or seconds > 59:
        raise _error(path, f"timestamp component out of range: {value!r}")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def _to_frame(millis: int, fps: int) -> int:
    return int(math.floor(millis * fps / 1000 + 0.5))


def _blocks(text: str) -> list[list[str]]:
    blocks, current = [], []
    for line in text.split("\n"):
        if line.strip():
            current.append(line.rstrip("\r"))
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _split_cue(block: list[str], fmt: str, path: Path, number: int) -> tuple[int, int, str]:
    index = 0
    if len(block) > 1 and "-->" not in block[0] and "-->" in block[1]:
        index = 1
    if index >= len(block) or "-->" not in block[index]:
        raise _error(path, f"cue {number} has no timestamp line")
    left, _, right = block[index].partition("-->")
    end_token = right.strip().split()[0] if right.strip() else ""
    start_ms = _parse_time(left, fmt, path)
    end_ms = _parse_time(end_token, fmt, path)
    lines = block[index + 1:]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise _error(path, f"cue {number} has no text")
    return start_ms, end_ms, "\n".join(lines)


def _parse(text: str, fmt: str, path: Path) -> list[tuple[int, int, str]]:
    if "\x00" in text:
        raise _error(path, "NUL byte is not allowed")
    blocks = _blocks(text)
    if fmt == "vtt":
        if not blocks or not blocks[0][0].startswith("WEBVTT"):
            raise _error(path, "WebVTT must start with WEBVTT")
        blocks = blocks[1:]
    cues = []
    for block in blocks:
        if fmt == "vtt" and block[0].strip() in ("NOTE", "STYLE", "REGION"):
            continue
        if fmt == "vtt" and block[0].startswith(("NOTE ", "STYLE ", "REGION ")):
            continue
        cues.append(_split_cue(block, fmt, path, len(cues) + 1))
    return cues


def load(path: Path, fps: int, total_frames: int) -> Subtitle:
    path = Path(path).resolve()
    if not path.is_file():
        raise produce.ProduceError(f"subtitle file not found: {path}")
    fmt = path.suffix.lower().lstrip(".")
    if fmt not in ("srt", "vtt"):
        raise produce.ProduceError(f"subtitle must be .srt or .vtt: {path}")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise produce.ProduceError(f"subtitle must be UTF-8: {path}: {exc}") from exc
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    parsed = _parse(text, fmt, path)
    if not parsed:
        raise _error(path, "no cues found")
    cues, previous_end = [], 0
    for number, (start_ms, end_ms, cue_text) in enumerate(parsed, 1):
        start_frame, end_frame = _to_frame(start_ms, fps), _to_frame(end_ms, fps)
        if end_ms <= start_ms or end_frame <= start_frame:
            raise _error(path, f"cue {number} has no positive duration")
        if start_frame < 0 or start_frame >= total_frames:
            raise _error(path, f"cue {number} starts outside the cut")
        if end_frame > total_frames:
            raise _error(path, f"cue {number} ends after frame {total_frames}")
        if start_frame < previous_end:
            raise _error(path, f"cue {number} overlaps the previous cue")
        cues.append(Cue(number, start_ms, end_ms, start_frame, end_frame, cue_text))
        previous_end = end_frame
    return Subtitle(path, fmt, fps, total_frames, tuple(cues), hashlib.sha256(raw).hexdigest())


def _timecode(frame: int, fps: int, separator: str) -> str:
    millis = int(math.floor(frame * 1000 / fps + 0.5))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    seconds, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


def render(subtitle: Subtitle, fmt: str) -> str:
    if fmt == "srt":
        blocks = [f"{cue.index}\n{_timecode(cue.start_frame, subtitle.fps, ',')} --> "
                  f"{_timecode(cue.end_frame, subtitle.fps, ',')}\n{cue.text}"
                  for cue in subtitle.cues]
        return "\n\n".join(blocks) + "\n"
    if fmt == "vtt":
        blocks = [f"{_timecode(cue.start_frame, subtitle.fps, '.')} --> "
                  f"{_timecode(cue.end_frame, subtitle.fps, '.')}\n{cue.text}"
                  for cue in subtitle.cues]
        return "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"
    raise ValueError(f"unsupported subtitle format: {fmt}")


def write_sidecars(subtitle: Subtitle, directory: Path, stem: str) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = {"srt": directory / f"{stem}.srt", "vtt": directory / f"{stem}.vtt"}
    for fmt, path in paths.items():
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(render(subtitle, fmt))
    return paths


def discover(directory: Path, source: str | None = None) -> Path | None:
    if source:
        path = (directory / source).resolve()
        if not path.is_file():
            raise produce.ProduceError(f"subtitle file not found: {path}")
        return path
    found = [directory / name for name in CANDIDATES if (directory / name).is_file()]
    if not found and directory.is_dir():
        found = sorted(path for path in directory.iterdir()
                       if path.is_file() and path.suffix.lower() in (".srt", ".vtt"))
    if len(found) > 1:
        raise produce.ProduceError(
            f"multiple subtitle files found in {directory}: {', '.join(p.name for p in found)}")
    return found[0].resolve() if found else None


def flag(item: dict, name: str, default: bool) -> bool:
    value = item.get(name, default)
    if type(value) is not bool:
        raise produce.ProduceError(f"subtitles.{name} must be a boolean")
    return value


def entry(directory: Path, fps: int, total_frames: int, source: str | None = None,
          soft: bool = False, sidecar: bool = True, burn_in: bool = False,
          font: str | None = None, language: str = "und") -> dict | None:
    path = discover(directory, source)
    if path is None:
        return None
    subtitle = load(path, fps, total_frames)
    font_value = font_path(directory, font) if font else None
    result = {"source": str(path), "sha256": subtitle.sha256, "format": subtitle.format,
              "soft": soft, "sidecar": sidecar, "burn_in": burn_in, "language": language,
              "cue_count": len(subtitle.cues), "first_frame": subtitle.first_frame,
              "last_frame": subtitle.last_frame}
    if font_value is not None:
        result["font"] = str(font_value)
    return result


def font_path(base: Path, value) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise produce.ProduceError("subtitles.font must be a nonempty path")
    path = (base / value).resolve()
    if not path.is_file():
        raise produce.ProduceError(f"subtitle font not found: {path}")
    return path


def dialogue_warnings(subtitle: Subtitle, audio_tracks) -> list[str]:
    dialogue = next((item for item in audio_tracks.values()
                     if item.get("role") == "dialogue"), None)
    if not dialogue or "out_frame" not in dialogue:
        return []
    start = dialogue.get("at_frame", 0)
    end = start + dialogue["out_frame"] - dialogue.get("in_frame", 0)
    return [f"subtitle cue {cue.index} is outside the locked dialogue window "
            f"[{start}, {end})" for cue in subtitle.cues
            if cue.start_frame < start or cue.end_frame > end]


def _filter_path(path: Path) -> str:
    # FFmpeg filter arguments use ':' as a separator; escape Windows drive colons
    # and quotes, then keep forward slashes for readability.
    text = str(path.resolve()).replace("\\", "/").replace("'", "\\'")
    return text.replace(":", "\\:")


def burn_filter(subtitle: Subtitle, srt: Path, font: Path | None = None) -> str:
    parts = [f"filename='{_filter_path(srt)}'"]
    if font is not None:
        parts.append(f"fontsdir='{_filter_path(font.parent)}'")
        parts.append(f"force_style='FontName={font.stem}'")
    return "subtitles=" + ":".join(parts)


def mux_soft(video: Path, srt: Path, output: Path, log: Path, language: str = "und") -> None:
    produce.run([
        produce.FFMPEG, "-hide_banner", "-v", "error", "-nostdin", "-y",
        "-i", video, "-i", srt, "-map", "0:v:0", "-map", "0:a:0", "-map", "1:0",
        "-c", "copy", "-c:s", "mov_text", f"-metadata:s:s:0", f"language={language}",
        "-disposition:s:0", "default", "-movflags", "+faststart", output,
    ], log)
