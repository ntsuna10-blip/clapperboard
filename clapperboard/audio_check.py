"""Measure delivery audio without writing media or changing the cut."""
from __future__ import annotations

import argparse
from array import array
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from clapperboard import edit, headless, produce, scene_plan

TARGET = (-16.0, -14.0, -1.0)
WINDOW = 4800
STEM_LAYOUT = (
    "join=inputs=3:channel_layout=5.1:"
    "map=0.FL-FL|0.FR-FR|1.FL-FC|1.FR-LFE|2.FL-BL|2.FR-BR"
)
AUDIO_INPUTS = {".wav": "wav", ".mp4": "mov", ".m4a": "mov", ".mov": "mov"}


@dataclass(frozen=True)
class _AudioSnapshot:
    path: Path
    sha256: str


@contextmanager
def _snapshot_inputs():
    """Keep every decoder pass on the same seekable, privately copied bytes."""
    with TemporaryDirectory(prefix="clapperboard-audio-check-") as directory:
        captured = {}

        def capture(path):
            if path not in captured:
                copy = Path(directory) / f"{len(captured)}{path.suffix}"
                shutil.copyfile(path, copy)
                captured[path] = copy
            return captured[path]

        yield capture


def tools(cmd):
    proc = subprocess.run([str(arg) for arg in cmd], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=120,
                          **headless.options())
    if proc.returncode:
        detail = next((line for line in reversed(proc.stderr.splitlines()) if line.strip()), "")
        raise produce.ProduceError(f"{Path(cmd[0]).name} exit {proc.returncode}: {detail}")
    return proc


def input_args(path: Path) -> list:
    kind = AUDIO_INPUTS.get(path.suffix.lower())
    if not kind or not path.is_file():
        raise produce.ProduceError(f"音訊來源須為既有 WAV、MP4、M4A 或 MOV：{path.name}")
    # Limit probing to the expected demuxer and disable MOV external data references.
    extra = ["-enable_drefs", "0"] if kind == "mov" else []
    return ["-protocol_whitelist", "file", "-f", kind, *extra, "-i", path]


def has_audio(path: Path) -> bool:
    return bool(tools([produce.FFPROBE, "-v", "error", "-select_streams", "a:0",
                       "-show_entries", "stream=index", "-of", "csv=p=0", *input_args(path)]).stdout.strip())


def cut_audio(path: Path, data, resolve) -> tuple[list, list[str], int, bool, bool]:
    data = edit.object_value(data, "cut")
    if data.get("schema") != edit.SCHEMA:
        raise produce.ProduceError("需要 clapperboard-cut/1 剪輯表")
    fps = edit.integer(data["fps"], "fps", 1)
    if edit.AUDIO_RATE % fps:
        raise produce.ProduceError("fps must divide 48000")
    items = data["clips"]
    if not isinstance(items, list) or not items:
        raise produce.ProduceError("clips must be nonempty")
    clips = [edit.read_clip(item, path.parent) for item in items]
    if clips[0].overlap or any(
        clip.overlap + (clips[i + 1].overlap if i + 1 < len(clips) else 0) > clip.count
        for i, clip in enumerate(clips)
    ):
        raise produce.ProduceError("invalid dissolve overlap")
    total = sum(clip.count - clip.overlap for clip in clips)
    samples = edit.AUDIO_RATE // fps
    args, graph, channels = [], [], []
    indexes = {}

    def source(file, expected=None):
        file = resolve(file)
        if expected and produce.sha256(file) != expected:
            raise produce.ProduceError(f"音訊來源 SHA-256 不符：{file.name}")
        if file not in indexes:
            indexes[file] = len(indexes)
            args.extend(input_args(file))
        return f"[{indexes[file]}:a:0]"

    if any(clip.audio is not None for clip in clips):
        audio = ""
        embedded = {}
        for i, clip in enumerate(clips):
            signal = ""
            if isinstance(clip.audio, Path):
                signal = source(clip.audio, clip.expected.get(clip.audio))
            elif clip.audio is not None:
                file = resolve(clip.path)
                if file not in embedded:
                    embedded[file] = has_audio(file)
                if embedded[file]:
                    signal = source(file, clip.expected.get(clip.path))
                elif clip.audio == "embedded":
                    raise produce.ProduceError(f"沒有內嵌音訊：{file.name}")
            count = clip.count * samples
            start = clip.audio_start * samples
            if signal:
                filters = (f"{signal}aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo,apad,"
                           f"atrim=start_sample={start}:end_sample={start + count},"
                           f"volume={clip.volume},asetpts=N/SR/TB")
            else:
                filters = f"anullsrc=r=48000:cl=stereo,atrim=end_sample={count}"
            part = f"[part{i}]"
            graph.append(f"{filters}{part}")
            if i:
                op = f"acrossfade=ns={clip.overlap * samples}" if clip.overlap else "concat=n=2:v=0:a=1"
                graph.append(f"{audio}{part}{op}[join{i}]")
                audio = f"[join{i}]"
            else:
                audio = part
        channels.append(audio)

    tracks = data.get("audio_tracks", [])
    if not isinstance(tracks, list) or len(tracks) > 2:
        raise produce.ProduceError("音軌需為至多兩條 WAV")
    roles, track_paths = set(), set()
    for item in tracks:
        item = edit.object_value(item, "audio track")
        role = item["role"]
        file = edit.media_path(path.parent, item["path"])
        if (role not in ("music", "dialogue") or role in roles
                or file.suffix.lower() != ".wav" or file in track_paths):
            raise produce.ProduceError("混音需要各自獨立的音樂與對白 WAV")
        roles.add(role)
        track_paths.add(file)
        signal = source(file, edit.expected_sha256(item["sha256"]))
        filters = edit.track_filter(edit.audio_cues(item, total), samples, total)
        graph.append(f"{signal}{filters}[{role}]")
    both = roles == {"music", "dialogue"}
    duck = "ducking" in data
    if duck and (not both or data["ducking"] != edit.DUCKING):
        raise produce.ProduceError("需要既有的 ducking 預設和音樂／對白雙軌")
    if both:
        if duck:
            config = edit.DUCKING
            graph.extend([
                "[music]asplit=2[score_in][reference]",
                "[dialogue]asplit=3[sidechain][voice][detect]",
                f"[score_in][sidechain]sidechaincompress=threshold={config['threshold']}:"
                f"ratio={config['ratio']}:attack={config['attack_ms']}:"
                f"release={config['release_ms']}[score]",
                "[score]asplit=2[music_mix][monitor]",
            ])
        else:
            graph.extend(["[music]asplit=3[music_mix][reference][monitor]",
                          "[dialogue]asplit=2[voice][detect]"])
        channels.extend(["[music_mix]", "[voice]"])
        graph.append(f"[reference][monitor][detect]{STEM_LAYOUT},asetnsamples=n={WINDOW}:p=0,"
                     "astats=metadata=1:reset=1:measure_perchannel=RMS_level:measure_overall=none,"
                     "ametadata=mode=print:file=-,anullsink")
    elif roles:
        channels.append(f"[{next(iter(roles))}]")

    if len(channels) > 1:
        graph.append(f"{''.join(channels)}amix=inputs={len(channels)}:duration=first:normalize=1[mix]")
    elif channels:
        graph.append(f"{channels[0]}asetpts=N/SR/TB[mix]")
    else:
        graph.append(f"anullsrc=r=48000:cl=stereo,atrim=end_sample={total * samples}[mix]")
    return args, graph, total * samples, both, duck


def finite(value):
    number = float(value)
    return number if math.isfinite(number) else None


def loudnorm_stats(stderr: str) -> dict:
    match = re.search(r'\{\s*"input_i"\s*:[^{}]*\}', stderr)
    if not match:
        raise produce.ProduceError("FFmpeg 未回傳 loudnorm 量測結果")
    return json.loads(match[0])


def loudness(stderr: str) -> dict:
    result = loudnorm_stats(stderr)
    return {"integrated_lufs": finite(result["input_i"]), "true_peak_dbtp": finite(result["input_tp"])}


def window_levels(stdout: str):
    values = []
    for line in stdout.splitlines():
        if line.startswith("frame:"):
            values = []
        elif match := re.fullmatch(r"lavfi\.astats\.[1-6]\.RMS_level=(.+)", line):
            db = finite(match[1])
            values.append(10 ** (db / 10) if db is not None else 0.0)
            if len(values) == 6:
                yield tuple((values[i] + values[i + 1]) / 2 for i in (0, 2, 4))


def ducking_metrics(stdout: str, length: int, enabled: bool) -> dict:
    groups = {True: [0, 0.0, 0.0], False: [0, 0.0, 0.0]}
    for i, (reference, music, dialogue) in enumerate(window_levels(stdout)):
        if reference < 10 ** (-60 / 10):
            continue  # No music to compare in this block.
        weight = min(WINDOW, length - i * WINDOW)
        if weight <= 0:
            break
        group = groups[dialogue >= 10 ** (-45 / 10)]
        group[0] += weight
        group[1] += reference * weight
        group[2] += music * weight
    result = {"enabled_in_cut": enabled, "basis": "reconstructed_cut_stems",
              "dialogue_threshold_dbfs": -45, "window_ms": 100}
    levels = []
    for spoken, name in ((True, "dialogue"), (False, "non_dialogue")):
        count, reference, processed = groups[spoken]
        level = 10 * math.log10(processed / count) if count and processed else None
        attenuation = 10 * math.log10(reference / processed) if processed else None
        result[name] = {"duration_s": round(count / edit.AUDIO_RATE, 3),
                        "music_dbfs": round(level, 2) if level is not None else None,
                        "attenuation_db": round(attenuation, 2) if attenuation is not None else None}
        levels.append((level, attenuation))
    if any(level is None for level, _ in levels):
        return result | {"status": "insufficient_windows"}
    voiced, unvoiced = levels
    return result | {"status": "measured", "music_difference_db": round(unvoiced[0] - voiced[0], 2),
                     "relative_attenuation_db": round(voiced[1] - unvoiced[1], 2)}


def measure(path: Path, *, cut: Path | None = None, targets: tuple = TARGET, resolve=Path.resolve,
            beat_frames=None, beat_radius=6, beat_tolerance=1) -> dict:
    low, high, peak = targets
    if not all(math.isfinite(value) for value in targets) or low > high:
        raise ValueError("音量目標需為有限數，且 LUFS 下限不得超過上限")
    path = resolve(path)
    if path.suffix.lower() == ".json":
        if cut is not None:
            raise ValueError("輸入已是 cut.json")
        cut = path
    with _snapshot_inputs() as capture:
        master_path = None if path.suffix.lower() == ".json" else capture(path)
        master = _AudioSnapshot(master_path, produce.sha256(master_path)) if master_path is not None else None
        cut_path = resolve(cut) if cut is not None else None
        cut_snapshot = capture(cut_path) if cut_path is not None else None
        document = json.loads(cut_snapshot.read_bytes()) if cut_snapshot is not None else None
        report = _measure(path, master, cut_path, document, targets, lambda original: capture(resolve(original)))
        if beat_frames is not None:
            if master is None:
                raise ValueError("Beat comparison requires an exported video with a frame clock")
            expected = beat_frames or [cue["frame"] for cue in (document or {}).get("audio_cues", [])
                                      if cue["kind"] == "beat"]
            report["beat_offsets"] = beat_offsets(master, expected, beat_radius, beat_tolerance, cut=document)
        return report


def _measure(path, master, cut, document, targets, resolve):
    low, high, peak = targets
    meter = "loudnorm=print_format=json"
    base = [produce.FFMPEG, "-hide_banner", "-nostdin", "-xerror", "-filter_complex_threads", "2"]
    duck = {"status": "unavailable", "reason": "需要剪輯表與可對齊的音樂、對白分軌"}
    scores = None
    if cut is not None:
        args, graph, length, both, enabled = cut_audio(cut, document, resolve)
        graph.append(f"[mix]{meter}[meter]")
        if master is None or both:
            measured = tools([*base, *args, "-filter_complex", ";".join(graph),
                              "-map", "[meter]", "-f", "null", "-"])
            scores = loudness(measured.stderr)
            if both:
                duck = ducking_metrics(measured.stdout, length, enabled)
    if master is not None:
        measured = tools([*base, *input_args(master.path), "-map", "0:a:0", "-af", meter, "-f", "null", "-"])
        scores = loudness(measured.stderr)

    warnings = []
    integrated, true_peak = scores["integrated_lufs"], scores["true_peak_dbtp"]
    if integrated is None or not low <= integrated <= high:
        warnings.append("整體音量超出參考範圍，或無可量測音訊")
    if true_peak is not None and true_peak > peak:
        warnings.append("真峰值高於參考上限")
    if duck.get("enabled_in_cut") and duck.get("relative_attenuation_db", 0) < 3:
        warnings.append("可量測的對白壓低量未達 3 dB 參考值")
    return {"schema": "clapperboard-audio-check/1", "source": str(path),
            **({"source_sha256": master.sha256} if master is not None else {}),
            "basis": "decoded_delivery" if master is not None else "cut_mix_before_encoding",
            **scores, "targets": {"lufs_min": low, "lufs_max": high, "true_peak_max_dbtp": peak},
            "ducking": duck, "warnings": warnings}


BEAT_RATE = 12000


def match_beats(levels, expected, radius, tolerance):
    rises = [max(0., level - (levels[i - 1] if i else 0.)) for i, level in enumerate(levels)]
    matches = []
    used = set()
    for frame in expected:
        bounds = range(max(0, frame - radius), min(len(levels), frame + radius + 1))
        candidates = [i for i in bounds if i not in used and rises[i] >= max(100., levels[i] * .15)]
        if not candidates:
            matches.append({"expected_frame": frame, "observed_frame": None, "offset_frames": None,
                            "status": "UNRESOLVED"})
            continue
        candidate = max(candidates, key=lambda i: (rises[i], -abs(i - frame), -i))
        used.add(candidate)
        offset = candidate - frame
        matches.append({"expected_frame": frame, "observed_frame": candidate, "offset_frames": offset,
                        "status": "WITHIN_TOLERANCE" if abs(offset) <= tolerance else "OUTSIDE_TOLERANCE"})
    return matches


def beat_offsets(path, expected, radius=6, tolerance=1, *, cut=None):
    """Compare authored beat frames against amplitude onsets in the exported mix."""
    if isinstance(path, _AudioSnapshot):
        return _beat_offsets(path.path, expected, radius, tolerance, cut)
    with _snapshot_inputs() as capture:
        snapshot = capture(path.resolve(strict=True))
        return {"source_sha256": produce.sha256(snapshot), **_beat_offsets(snapshot, expected, radius, tolerance, cut)}


def _beat_offsets(path, expected, radius, tolerance, cut):
    if not 0 <= tolerance <= radius <= 24:
        raise ValueError("Beat tolerance and search radius must be ordered within 0–24 frames")
    if path.suffix.lower() not in {".mp4", ".mov"}:
        raise ValueError("Beat comparison requires an exported video with a frame clock")
    if (not expected or len(expected) > 256 or expected != sorted(set(expected))
            or not 0 <= expected[0] <= expected[-1] < scene_plan.MAX_FRAMES):
        raise ValueError("Select 1–256 unique, ascending beat frames within the supported timeline")
    video = json.loads(tools([produce.FFPROBE, "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "stream=avg_frame_rate,r_frame_rate,nb_frames,start_time",
                              "-of", "json", *input_args(path)]).stdout)["streams"][0]
    fps = Fraction(video["avg_frame_rate"])
    if not 0 < fps <= 120 or fps != Fraction(video["r_frame_rate"]) or float(video.get("start_time", 0)) != 0:
        raise ValueError("Beat comparison requires a constant-frame-rate video starting at frame zero")
    if video.get("nb_frames", "").isdigit() and expected[-1] >= int(video["nb_frames"]):
        raise ValueError("Beat frame is beyond the delivered video")
    if cut is not None and fps != cut["fps"]:
        raise ValueError("Cut fps differs from the delivered video")
    stop = expected[-1] + radius + 1
    samples = int(stop * BEAT_RATE / fps)
    audio = subprocess.run([str(arg) for arg in (
        produce.FFMPEG, "-v", "error", "-nostdin", "-xerror", *input_args(path), "-map", "0:a:0", "-ac", "1",
        "-af", f"aresample={BEAT_RATE}:async=1:first_pts=0,atrim=end_sample={samples}", "-f", "s16le", "-",
    )], capture_output=True, check=True, timeout=120, **headless.options()).stdout
    pcm = array("h")
    pcm.frombytes(audio)
    if sys.byteorder != "little":
        pcm.byteswap()
    levels = []
    for frame in range(stop):
        lo, hi = (int(n * BEAT_RATE / fps) for n in (frame, frame + 1))
        window = pcm[lo:hi]
        if not window:
            break
        levels.append(math.sqrt(sum(sample * sample for sample in window) / len(window)))
    return {"fps": str(fps), "gate": False, "search_radius_frames": radius,
            "tolerance_frames": tolerance, "method": "Positive frame RMS rise in decoded mixed audio; source ambiguous",
            "beats": match_beats(levels, expected, radius, tolerance)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="clapperboard audio-check", description="唯讀量測交付響度與 ducking")
    parser.add_argument("source", type=Path, help="cut.json、WAV 或成片")
    parser.add_argument("--cut", type=Path, help="成片對應的 cut.json，供分軌 ducking 檢查")
    parser.add_argument("--lufs-min", type=float, default=TARGET[0], help="整體響度下限 LUFS（預設 %(default)s）")
    parser.add_argument("--lufs-max", type=float, default=TARGET[1], help="整體響度上限 LUFS（預設 %(default)s）")
    parser.add_argument("--peak-max", type=float, default=TARGET[2], help="真峰值上限 dBTP（預設 %(default)s）")
    parser.add_argument("--beat-offsets", action="store_true", help="對照 cut 的 beat 標記與成片音訊起音")
    parser.add_argument("--beat-frame", type=int, action="append", help="明確指定成片幀，可重複")
    parser.add_argument("--beat-radius", type=int, default=6, help="搜尋起音的前後幀數")
    parser.add_argument("--beat-tolerance", type=int, default=1, help="參考容許偏移幀數")
    args = parser.parse_args(argv)
    try:
        beat_frames = args.beat_frame or ([] if args.beat_offsets else None)
        report = measure(args.source, cut=args.cut, targets=(args.lufs_min, args.lufs_max, args.peak_max),
                         beat_frames=beat_frames, beat_radius=args.beat_radius, beat_tolerance=args.beat_tolerance)
    except (produce.ProduceError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError,
            IndexError, ZeroDivisionError) as exc:
        print(f"音訊檢查失敗：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0
