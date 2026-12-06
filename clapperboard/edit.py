"""Assemble a clapperboard-cut/1 timeline through the production QC and receipt.

Example cut.json (paths are relative to the cut file):
{
  "schema": "clapperboard-cut/1",
  "fps": 24, "width": 1920, "height": 1080,
  "clips": [
    {"source": {"take": "takes/take-001"}, "range": {"in": 0, "out": 48},
     "audio": {"source": "score.wav", "start_frame": 0, "volume": 0.8}},
    {"source": {"mp4": "delivery/shot.mp4"}, "range": {"in": 12, "out": 60},
     "transition": {"type": "dissolve", "frames": 8}}
  ]
}

Ranges are zero-based and end-exclusive at timeline fps. MP4s are conformed to
that rate before trimming. A take uses timeline.json and frames/0000.png and
must have the same fps. A transition joins a clip to its predecessor, with
frames of overlap for a dissolve. The default transition is a hard cut.
Each dissolve shortens the assembled timeline by its overlap.
Audio defaults to the MP4's first audio stream if present, or silence for a
take. Set source to "silence", "embedded" (MP4 only), or an audio file path.
Audio starts at the clip's in point unless start_frame is specified. Volume is
a linear multiplier. The result is AAC stereo at 48 kHz; fps must divide 48000.
Each input revision writes its video, cover, QC and receipt under cut.edit/.
To pin inputs, use source.sha256 as a hex digest for an MP4, or as an object
mapping timeline.json and each selected frames/NNNN.png to its hex digest
for a take. Use audio.sha256 to pin an external audio file.

Cut-wide audio_tracks can specify role (music or dialogue), path, sha256,
in_frame, out_frame, at_frame, fade_in_frames, fade_out_frames and gain_db.
With both roles present, ducking can enable the dialogue sidechain preset.

An optional cut-wide "subtitles" object accepts source (SRT or WebVTT), optional
sha256, soft (default false), sidecar (default true), burn_in, font, language.
Cues are aligned to fps frames, written as video.srt/video.vtt, and optionally
muxed as mov_text or burned in with the subtitles filter.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from clapperboard import integrity
from clapperboard import produce, scene_plan
from clapperboard import subtitles as subtitle_io

SCHEMA = "clapperboard-cut/1"
AUDIO_RATE = 48000
TRACK_OPTIONS = {
    "in_frame": ("in", int),
    "out_frame": ("out", int),
    "at_frame": ("at", int),
    "fade_in_frames": ("fade-in", int),
    "fade_out_frames": ("fade-out", int),
    "gain_db": ("gain-db", float),
}
DUCKING = {"threshold": 0.025, "ratio": 8, "attack_ms": 5, "release_ms": 55}


@dataclass(frozen=True)
class Clip:
    path: Path
    take: bool
    start: int
    end: int
    overlap: int
    audio: Path | str | None
    audio_start: int
    volume: float
    expected: dict[Path, str]
    frames_dir: str = "frames"
    transition_out: dict | None = None

    @property
    def count(self) -> int:
        return self.end - self.start


def integer(value, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise produce.ProduceError(f"{field} must be an integer >= {minimum}")
    return value


def audio_cues(item: dict, total: int) -> dict:
    options = item.keys() & TRACK_OPTIONS.keys()
    if not options:
        return {}
    start = integer(item.get("in_frame", 0), "audio in_frame")
    at = integer(item.get("at_frame", 0), "audio at_frame")
    end = integer(item.get("out_frame", start + total - at), "audio out_frame")
    length = end - start
    if length < 1 or at + length > total or end > (2**63 - 1) // AUDIO_RATE:
        raise produce.ProduceError("audio cue must have a positive duration and fit inside the cut")
    fade_in = integer(item.get("fade_in_frames", 0), "audio fade_in_frames")
    fade_out = integer(item.get("fade_out_frames", 0), "audio fade_out_frames")
    if fade_in + fade_out > length:
        raise produce.ProduceError("audio fades exceed the cue duration")
    gain = item.get("gain_db", 0)
    if type(gain) not in (int, float) or not -60 <= gain <= 12:
        raise produce.ProduceError("audio gain_db must be a number between -60 and 12")
    return {"in_frame": start, "out_frame": end, "at_frame": at, "fade_in_frames": fade_in,
            "fade_out_frames": fade_out, "gain_db": gain}


def track_filter(item: dict, samples_per_frame: int, total: int) -> str:
    filters = [f"aresample={AUDIO_RATE}:async=1:first_pts=0", "aformat=channel_layouts=stereo"]
    if "out_frame" in item:
        start, end = (item[key] * samples_per_frame for key in ("in_frame", "out_frame"))
        length = end - start
        filters += [f"atrim=start_sample={start}:end_sample={end}", "asetpts=N/SR/TB",
                    f"apad=whole_len={length}"]
        if item["gain_db"]:
            filters.append(f"volume={item['gain_db']}dB")
        if fade_in := item["fade_in_frames"] * samples_per_frame:
            filters.append(f"afade=t=in:ss=0:ns={fade_in}")
        if fade_out := item["fade_out_frames"] * samples_per_frame:
            filters.append(f"afade=t=out:ss={length - fade_out}:ns={fade_out}")
        if delay := item["at_frame"] * samples_per_frame:
            filters.append(f"adelay={delay}S:all=1")
    filters += ["apad", f"atrim=end_sample={total * samples_per_frame}", "asetpts=N/SR/TB"]
    return ",".join(filters)


def object_value(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise produce.ProduceError(f"{field} must be an object")
    return value


def media_path(base: Path, value) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise produce.ProduceError("source path must be a nonempty string")
    return (base / value).resolve()


def expected_sha256(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise produce.ProduceError("expected a 64-digit SHA-256 hex digest")
    return value.lower()


def take_inputs(start: int, end: int, frames_dir: str = "frames") -> list[str]:
    return ["timeline.json", *(f"{frames_dir}/{i:04d}.png" for i in range(start, end))]


def read_clip(data, base: Path) -> Clip:
    data = object_value(data, "clip")
    source = object_value(data["source"], "source")
    if set(source) - {"sha256"} not in ({"mp4"}, {"take"}, {"take", "frames_dir"}):
        raise produce.ProduceError("source must specify one of mp4 or take")
    take = "take" in source
    path = media_path(base, source["take" if take else "mp4"])

    frames_dir = source.get("frames_dir", "frames")
    if frames_dir not in ("frames", "renderer-work/frames"):
        raise produce.ProduceError("unsupported take frames directory")
    if frames_dir != "frames" and "sha256" not in source:
        raise produce.ProduceError("renderer frames require pinned sources")

    bounds = object_value(data["range"], "range")
    start = integer(bounds["in"], "range.in")
    end = integer(bounds["out"], "range.out", start + 1)
    transition = object_value(data.get("transition", {"type": "cut"}), "transition")
    kind = transition["type"]
    overlap = integer(transition.get("frames", 0), "transition.frames")
    if (kind == "cut" and overlap != 0) or (kind == "dissolve" and overlap == 0):
        raise produce.ProduceError("cut requires zero overlap; dissolve requires positive overlap")
    if kind not in ("cut", "dissolve"):
        raise produce.ProduceError(f"unknown transition: {kind!r}")

    audio = object_value(data.get("audio", {}), "audio")
    selection = audio.get("source")
    if "source" not in audio:
        audio_source = None if take else "auto"
    elif selection == "silence":
        audio_source = None
    elif selection == "embedded":
        if take:
            raise produce.ProduceError("take audio must specify a file or silence")
        audio_source = selection
    else:
        audio_source = media_path(base, selection)
    volume = audio.get("volume", 1)
    if type(volume) not in (int, float) or not 0 <= volume <= sys.float_info.max:
        raise produce.ProduceError("audio.volume must be a finite, nonnegative number")
    expected = {}
    if "sha256" in source:
        if take:
            hashes = object_value(source["sha256"], "take source.sha256")
            if set(hashes) != set(take_inputs(start, end, frames_dir)):
                raise produce.ProduceError("take source.sha256 must cover timeline.json and every selected frame")
            expected.update({path / name: expected_sha256(sha) for name, sha in hashes.items()})
        else:
            expected[path] = expected_sha256(source["sha256"])
    if "sha256" in audio:
        if not isinstance(audio_source, Path):
            raise produce.ProduceError("audio.sha256 requires an external audio file")
        audio_sha = expected_sha256(audio["sha256"])
        if expected.get(audio_source, audio_sha) != audio_sha:
            raise produce.ProduceError(f"conflicting expected SHA-256 for {audio_source}")
        expected[audio_source] = audio_sha
    return Clip(path, take, start, end, overlap, audio_source,
                integer(audio.get("start_frame", start), "audio.start_frame"), volume, expected, frames_dir,
                object_value(data["transition_out"], "transition_out") if "transition_out" in data else None)


def verify_timelines(clips: list[Clip], fps: int) -> None:
    for clip in clips:
        if clip.take:
            timeline = clip.path / "timeline.json"
            metadata = object_value(json.loads(timeline.read_bytes()), "take timeline")
            if metadata["fps"] != fps or clip.end > integer(metadata["count"], "take count", 1):
                raise produce.ProduceError(f"take fps or frame range does not match: {clip.path}")


def source_files(clips: list[Clip]) -> list[Path]:
    files = []
    for clip in clips:
        if clip.take:
            files.extend(clip.path / name for name in take_inputs(clip.start, clip.end, clip.frames_dir))
        else:
            files.append(clip.path)
        if isinstance(clip.audio, Path):
            files.append(clip.audio)
    return list(dict.fromkeys(files))


def fingerprints(files: list[Path]) -> list[dict]:
    return [{"frame": str(path), "sha256": produce.sha256(path)} for path in files]


def video_graph(clips: list[Clip], graph: list[str], fps: int, burn: str | None = None,
                output: str = "v") -> None:
    """Split each clip into its overlaps and its unblended middle."""
    if any(clip.transition_out is not None for clip in clips):
        authored_video_graph(clips, graph, fps, output)
        return
    sequence = []
    for i, clip in enumerate(clips):
        outgoing = clips[i + 1].overlap if i + 1 < len(clips) else 0
        spans = [(f"head{i}", 0, clip.overlap),
                 (f"body{i}", clip.overlap, clip.count - outgoing),
                 (f"tail{i}", clip.count - outgoing, clip.count)]
        spans = [(label, start, end) for label, start, end in spans if start < end]
        if len(spans) > 1:
            outputs = "".join(f"[split{label}]" for label, _, _ in spans)
            graph.append(f"[clip{i}]split={len(spans)}{outputs}")
        for label, start, end in spans:
            source = f"split{label}" if len(spans) > 1 else f"clip{i}"
            graph.append(f"[{source}]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS[{label}]")
        if clip.overlap:
            weight = f"N/{clip.overlap + 1}"
            graph.append(f"[tail{i - 1}][head{i}]blend=all_expr=A*(1-{weight})+B*{weight}:shortest=1[mix{i}]")
            sequence.append(f"[mix{i}]")
        if clip.overlap < clip.count - outgoing:
            sequence.append(f"[body{i}]")
    graph.append(f"{''.join(sequence)}concat=n={len(sequence)}:v=1:a=0,settb=1/{fps},setpts=N"
                 f"{',' + burn if burn else ''}[{output}]")


def authored_video_graph(clips: list[Clip], graph: list[str], fps: int, output: str = "v") -> None:
    """Hold the outgoing frame during a dissolve and retain all timeline frames."""
    sequence = []
    incoming = 0
    for i, clip in enumerate(clips):
        transition = clip.transition_out or {"type": "cut", "duration_frames": 0}
        kind, frames = transition["type"], transition["duration_frames"]
        source = f"clip{i}"
        if kind == "dissolve":
            source = f"main{i}"
            graph.append(f"[clip{i}]split[{source}][last{i}]")
            graph.append(f"[last{i}]trim=start_frame={clip.count - 1},setpts=PTS-STARTPTS,"
                         f"tpad=stop_mode=clone:stop={frames - 1}[held{i}]")
        if incoming:
            if incoming < clip.count:
                graph.append(f"[{source}]split[early{i}][late{i}]")
                graph.append(f"[late{i}]trim=start_frame={incoming},setpts=PTS-STARTPTS[rest{i}]")
                source = f"early{i}"
            graph.append(f"[{source}]trim=end_frame={incoming},setpts=PTS-STARTPTS[head{i}]")
            weight = f"N/{incoming + 1}"
            graph.append(f"[held{i - 1}][head{i}]blend=all_expr=A*(1-{weight})+B*{weight}:"
                         f"shortest=1[mix{i}]")
            source = f"mix{i}"
            if incoming < clip.count:
                source = f"joined{i}"
                graph.append(f"[mix{i}][rest{i}]concat=n=2:v=1:a=0,settb=1/{fps},setpts=N[{source}]")
        if kind == "fade_black":
            graph.append(f"[{source}]fade=t=out:s={clip.count - frames}:n={frames - 1}[faded{i}]")
            source = f"faded{i}"
        sequence.append(f"[{source}]")
        incoming = frames if kind == "dissolve" else 0
    graph.append(f"{''.join(sequence)}concat=n={len(sequence)}:v=1:a=0,settb=1/{fps},setpts=N[{output}]")


class EditRun(produce.Run):
    """Supply edit inputs and encode; use the producer's lock, QC and receipt."""

    def __init__(self, job_path: Path, directory: Path, clips: list[Clip],
                 files: list[Path], hashes: list[dict], locked: dict,
                 publish_dir: Path | None = None, audio_tracks: tuple[Path, ...] = (),
                 subtitle: subtitle_io.Subtitle | None = None, artwork_path: Path | None = None):
        super().__init__(job_path, directory)
        self.clips = clips
        self.files = files
        self.hashes = hashes
        self.locked = locked
        self.publish_dir = publish_dir
        self.audio_tracks = audio_tracks
        self.subtitle = subtitle
        self.artwork_path = artwork_path

    def _sidecar_outputs(self) -> list[str]:
        sub = self.job.get("subtitles")
        if not sub or not sub.get("sidecar"):
            return []
        return [self.job["outputs"][name] for name in ("subtitles_srt", "subtitles_vtt")]

    def _encoded_outputs_done(self) -> bool:
        stage = self.state["stages"].get("encode", {})
        for name in [self.job["outputs"]["video"], *self._sidecar_outputs()]:
            expected = stage.get("outputs", {}).get(name)
            path = self.dir / name
            if integrity.verify_file(path, expected)["state"] != "COMPLETED":
                return False
        return True

    def frame_count(self) -> int:
        return self.locked["frames"]

    def verify(self) -> dict:
        video = self.dir / self.job["outputs"]["video"]
        return {"locked": self.locked, "frames": self.hashes,
                "cover_sha256": produce.sha256(video) if video.is_file() else None}

    def encode(self, v: dict) -> str:
        key = self.stage_key(self.job["edit_digest"], produce.FFMPEG, __file__, subtitle_io.__file__)
        out = self.job["outputs"]["video"]
        sub = self.job.get("subtitles")
        if self.done("encode", key, out) and self._encoded_outputs_done():
            return "skipped"
        if sub and self.subtitle is None:
            raise produce.ProduceError("subtitle input is missing for this edit")

        fps = self.locked["fps"]
        width, height = self.locked["width"], self.locked["height"]
        samples_per_frame = AUDIO_RATE // fps
        stem = Path(out).stem
        srt_path, vtt_path = self.dir / f"{stem}.srt", self.dir / f"{stem}.vtt"
        burn = None
        if self.subtitle is not None:
            paths = subtitle_io.write_sidecars(self.subtitle, self.dir, stem)
            srt_path, vtt_path = paths["srt"], paths["vtt"]
            if sub["burn_in"]:
                font = Path(sub["font"]) if sub.get("font") else None
                burn = subtitle_io.burn_filter(self.subtitle, srt_path, font)
        args, graph = [], []
        next_input = 0
        for i, clip in enumerate(self.clips):
            video_input = next_input
            next_input += 1
            if clip.take:
                args.extend(["-framerate", fps, "-start_number", clip.start,
                             "-i", clip.path / clip.frames_dir / "%04d.png"])
                video_start = 0
            else:
                args.extend(["-i", clip.path])
                video_start = clip.start
            graph.append(
                f"[{video_input}:v:0]fps={fps}:start_time=0,"
                f"trim=start_frame={video_start}:end_frame={video_start + clip.count},"
                f"setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease"
                f":force_divisible_by=2:reset_sar=1,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
                f"format=yuv420p[clip{i}]"
            )

            if isinstance(clip.audio, Path):
                args.extend(["-i", clip.audio])
                audio_filter = f"[{next_input}:a:0]"
                next_input += 1
            elif clip.audio is not None and self.has_embedded_audio(clip):
                audio_filter = f"[{video_input}:a:0]"
            else:
                audio_filter = None
            start = clip.audio_start * samples_per_frame
            length = clip.count * samples_per_frame
            if audio_filter:
                audio_filter += (f"aresample={AUDIO_RATE}:async=1:first_pts=0,"
                                 f"aformat=channel_layouts=stereo,apad,"
                                 f"atrim=start_sample={start}:end_sample={start + length},"
                                 f"volume={clip.volume},asetpts=N/SR/TB")
            else:
                audio_filter = f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end_sample={length}"
            graph.append(f"{audio_filter}[audio{i}]")

        if self.artwork_path is not None:
            video_graph(self.clips, graph, fps, output="vbase")
        else:
            video_graph(self.clips, graph, fps, burn)
        audio = "[audio0]"
        for i, clip in enumerate(self.clips[1:], 1):
            operation = (f"acrossfade=ns={clip.overlap * samples_per_frame}"
                         if clip.overlap else "concat=n=2:v=0:a=1")
            graph.append(f"{audio}[audio{i}]{operation}[join{i}]")
            audio = f"[join{i}]"
        channels = [audio] if any(clip.audio is not None for clip in self.clips) else []
        if self.audio_tracks and not channels:
            graph.append(f"{audio}anullsink")
        labels = {}
        for track, item in zip(self.audio_tracks, self.job["audio"].get("tracks", []), strict=True):
            args.extend(["-i", track])
            label = f"[track{next_input}]"
            filters = track_filter(item, samples_per_frame, self.frame_count())
            graph.append(f"[{next_input}:a:0]{filters}{label}")
            labels[item["role"]] = label
            next_input += 1
        if ducking := self.job["audio"].get("ducking"):
            graph.append(f"{labels['dialogue']}asplit=2[sidechain][voice]")
            graph.append(f"{labels['music']}[sidechain]sidechaincompress=threshold={ducking['threshold']}:"
                         f"ratio={ducking['ratio']}:attack={ducking['attack_ms']}:"
                         f"release={ducking['release_ms']}[score]")
            channels.extend(("[score]", "[voice]"))
        else:
            channels.extend(labels.values())
        if len(channels) > 1:
            graph.append(f"{''.join(channels)}amix=inputs={len(channels)}:duration=first:normalize=1[a]")
        else:
            graph.append(f"{(channels or [audio])[0]}asetpts=N/SR/TB[a]")

        tmp = self.dir / "video.part.mp4"
        soft_tmp = self.dir / "video.part.soft.mp4"
        script = self.dir / "assembly.ffgraph"
        prefix = [produce.FFMPEG, "-hide_banner", "-v", "error", "-nostdin", "-xerror", "-y",
                  "-filter_complex_threads", "2"]
        suffix = ["-/filter_complex", script, "-map", "[v]", "-map", "[a]", "-fps_mode", "passthrough",
                  "-c:v", "libx264", "-preset", "fast", "-crf", "16",
                  "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", tmp]
        if self.artwork_path is not None:
            from clapperboard import motion_graphics, plugins

            execution = plugins.plan(motion_graphics.plan, self.job["motion_graphic"] | {"fps": fps},
                                     self.dir, "compose", {"graph": graph, "inputs": args, "index": next_input,
                                                           "prefix": prefix, "suffix": suffix, "script": script,
                                                           "source": self.artwork_path, "burn": burn})
            command = execution.cmd
        else:
            script.write_text(";\n".join(graph), encoding="utf-8")
            command = [*prefix, *args, *suffix]
        try:
            produce.run(command, self.log)
            if self.publish_dir is None:
                if fingerprints(self.files) != self.hashes:
                    raise produce.ProduceError("edit sources changed during encoding; rerun the cut")
                spec = self.job["production_spec"]
                if produce.sha256(Path(spec["path"])) != spec["sha256"]:
                    raise produce.ProduceError("cut changed during encoding; rerun the cut")
            current = tmp
            if sub and sub["soft"]:
                subtitle_io.mux_soft(tmp, srt_path, soft_tmp, self.log, sub.get("language", "und"))
                current = soft_tmp
            os.replace(current, self.dir / out)
        finally:
            tmp.unlink(missing_ok=True)
            soft_tmp.unlink(missing_ok=True)
        outputs = [out]
        if sub:
            if sub["sidecar"]:
                outputs.extend([srt_path.name, vtt_path.name])
            else:
                srt_path.unlink(missing_ok=True)
                vtt_path.unlink(missing_ok=True)
        self.mark("encode", key, outputs)
        return "done"

    def has_embedded_audio(self, clip: Clip) -> bool:
        result = produce.run([produce.FFPROBE, "-v", "error", "-select_streams", "a:0",
                              "-show_entries", "stream=index", "-of", "csv=p=0", clip.path], self.log)
        if not result.strip() and clip.audio == "embedded":
            raise produce.ProduceError(f"no embedded audio in {clip.path}")
        return bool(result.strip())

    def _check_outputs(self, v: dict) -> dict:
        result = super()._check_outputs(v)
        sub = self.job.get("subtitles")
        if sub:
            checks = result["checks"]
            if sub.get("soft"):
                checks["subtitle_track"] = any(
                    stream.get("codec_type") == "subtitle" and stream.get("codec_name") == "mov_text"
                    for stream in result["streams"])
            if sub.get("sidecar"):
                checks["subtitle_sidecars"] = all(
                    (self.dir / self.job["outputs"][name]).is_file()
                    for name in ("subtitles_srt", "subtitles_vtt"))
            result["pass"] = all(checks.values())
        return result

    def cover(self, v: dict) -> str:
        v["cover_sha256"] = produce.sha256(self._cover_source())
        return super().cover(v)

    def _cover_source(self) -> Path:
        return self.dir / self.job["outputs"]["video"]

    def receipt(self, v: dict, stages: dict, qc: dict) -> Path:
        path = super().receipt(v, stages, qc)
        receipt = json.loads(path.read_bytes())
        receipt["job_path"] = self.job_path.name
        if "tracks" in self.job["audio"]:
            receipt["audio_tracks"] = self.job["audio"]["tracks"]
        if "ducking" in self.job["audio"]:
            receipt["ducking"] = self.job["audio"]["ducking"]
        for name in ("transitions", "audio_cues", "art_direction_by_clip", "visual_consistency", "object_consistency",
                     "motion_graphic"):
            if name in self.job:
                receipt[name] = self.job[name]
        if "subtitles" in self.job:
            receipt["subtitles"] = self.job["subtitles"]
            receipt["inputs"]["subtitles"] = self.job["subtitles"]
        if self.publish_dir is not None:
            for kind, artifact in receipt["outputs"].items():
                artifact["path"] = str(self.publish_dir / self.job["outputs"][kind])
        produce.write_json(path, receipt)
        return path


def write_job(directory: Path, data: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    job_path = directory / "edit.job.json"
    if not job_path.is_file() or job_path.read_bytes() != data:
        with NamedTemporaryFile(dir=directory, delete=False) as handle:
            pending = Path(handle.name)
            handle.write(data)
        try:
            os.replace(pending, job_path)
        finally:
            pending.unlink(missing_ok=True)
    return job_path


def verify_expected(expected: dict[Path, str], actual: dict[Path, str]) -> None:
    for path, sha in expected.items():
        check = integrity.compare_sha256(path, sha, actual.get(path))
        if check["reason"]:
            raise produce.ProduceError(f"source SHA-256 mismatch: {check['reason']}")


def snapshot_inputs(clips: list[Clip], root: Path, inputs: dict[Path, str], audio_tracks,
                    subtitle_path: Path | None = None, artwork_path: Path | None = None):
    anchors = {}

    def mirror(path: Path) -> Path:
        anchor = Path(path.anchor)
        number = anchors.setdefault(anchor, len(anchors))
        return root / str(number) / path.relative_to(anchor)

    for path, sha in inputs.items():
        target = mirror(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        check = integrity.verify_file(target, sha)
        if check["reason"]:
            raise produce.ProduceError(f"source SHA-256 mismatch while staging {path}: {check['reason']}")
    staged = [replace(clip, path=mirror(clip.path),
                      audio=mirror(clip.audio) if isinstance(clip.audio, Path) else clip.audio)
              for clip in clips]
    return (staged, tuple(mirror(path) for path in audio_tracks),
            mirror(subtitle_path) if subtitle_path is not None else None,
            mirror(artwork_path) if artwork_path is not None else None)


def reuse_published(directory: Path, data: bytes, clips: list[Clip],
                    files: list[Path], hashes: list[dict], locked: dict) -> Path:
    produce.check_existing_delivery(directory)
    job_path = directory / "edit.job.json"
    if job_path.is_file() and job_path.read_bytes() == data:
        run = EditRun(job_path, directory, clips, files, hashes, locked)
        if run.state_path.is_file():
            run.state = json.loads(run.state_path.read_bytes())
            receipt = directory / "receipt.json"
            if run._reusable_receipt(receipt, run.verify()):
                return receipt
    raise produce.ProduceError(f"published edit revision is incomplete or has changed: {directory}")


def assemble(cut_path: Path, *, cut_data: bytes | None = None, upstream_cost=None) -> Path:
    """Deliver a cut, optionally publishing a new cut and its outputs together."""
    cut_path = cut_path.resolve()
    raw = cut_path.read_bytes() if cut_data is None else cut_data
    cut = object_value(json.loads(raw), "cut")
    if cut.get("schema") != SCHEMA:
        raise produce.ProduceError(f"unsupported cut schema: {cut.get('schema')!r}")
    fps = integer(cut["fps"], "fps", 1)
    width = integer(cut["width"], "width", 2)
    height = integer(cut["height"], "height", 2)
    if AUDIO_RATE % fps or width % 2 or height % 2:
        raise produce.ProduceError("fps must divide 48000 and both dimensions must be even")
    items = cut["clips"]
    if not isinstance(items, list) or not items:
        raise produce.ProduceError("clips must be a nonempty array")
    clips = [read_clip(item, cut_path.parent) for item in items]
    transitions = []
    for i, clip in enumerate(clips):
        if clip.transition_out is not None:
            following = clips[i + 1].count if i + 1 < len(clips) else 0
            transitions.append({"clip": i} | scene_plan.transition(clip.transition_out, clip.count, following))
    if transitions and any(clip.overlap for clip in clips):
        raise produce.ProduceError("authored transitions cannot be combined with overlapping dissolves")
    if clips[0].overlap:
        raise produce.ProduceError("the first clip cannot start with a dissolve")
    for i, clip in enumerate(clips):
        outgoing = clips[i + 1].overlap if i + 1 < len(clips) else 0
        if clip.overlap + outgoing > clip.count:
            raise produce.ProduceError(f"dissolve overlaps exceed the length of clip {i + 1}")

    expected = {}
    for clip in clips:
        for path, sha in clip.expected.items():
            if expected.get(path, sha) != sha:
                raise produce.ProduceError(f"conflicting expected SHA-256 for {path}")
            expected[path] = sha
    total = sum(clip.count - clip.overlap for clip in clips)
    graphic = artwork_path = None
    if "motion_graphic" in cut:
        from clapperboard import motion_graphics

        item = object_value(cut["motion_graphic"], "motion_graphic")
        art = motion_graphics.artwork(cut_path.parent, item.get("artwork"))
        cue = scene_plan.motion_graphic(item.get("cue"), total)
        graphic = {"artwork": art, "cue": cue, "plugin": motion_graphics.identity()}
        artwork_path = Path(art["source"])
        if expected.get(artwork_path, art["sha256"]) != art["sha256"]:
            raise produce.ProduceError("conflicting expected SHA-256 for motion artwork")
        expected[artwork_path] = art["sha256"]
    audio_items = cut.get("audio_tracks", [])
    if not isinstance(audio_items, list) or len(audio_items) > 2:
        raise produce.ProduceError("audio_tracks must contain up to two pinned WAV tracks")
    audio_tracks = {}
    track_roles = set()
    for item in audio_items:
        item = object_value(item, "audio track")
        role = item["role"]
        path = media_path(cut_path.parent, item["path"])
        sha = expected_sha256(item["sha256"])
        if role not in ("music", "dialogue") or role in track_roles or path in audio_tracks:
            raise produce.ProduceError("audio tracks must have distinct music or dialogue roles and paths")
        if path.suffix.lower() != ".wav" or expected.get(path, sha) != sha:
            raise produce.ProduceError(f"WAV track or its expected SHA-256 is invalid: {path}")
        track_roles.add(role)
        audio_tracks[path] = {"role": role, "path": str(path), "sha256": sha} | audio_cues(item, total)
        expected[path] = sha
    ducking = cut.get("ducking")
    if "ducking" in cut and (ducking != DUCKING or track_roles != {"music", "dialogue"}):
        raise produce.ProduceError("ducking requires supported settings and both music and dialogue tracks")

    subtitle_item = cut.get("subtitles")
    subtitle_obj = subtitle_path = subtitle_meta = None
    if subtitle_item is not None:
        if isinstance(subtitle_item, str):
            subtitle_item = {"source": subtitle_item}
            cut["subtitles"] = subtitle_item
        item = object_value(subtitle_item, "subtitles")
        source_value = item.get("source", item.get("path", item.get("file")))
        if source_value is None:
            raise produce.ProduceError("subtitles.source is required")
        subtitle_path = media_path(cut_path.parent, source_value)
        supplied_sha = item.get("sha256")
        if supplied_sha is not None:
            supplied_sha = expected_sha256(supplied_sha)
        soft = subtitle_io.flag(item, "soft", False)
        sidecar = subtitle_io.flag(item, "sidecar", True)
        burn_in = subtitle_io.flag(item, "burn_in", False)
        language = item.get("language", "und")
        if not isinstance(language, str) or not language.strip():
            raise produce.ProduceError("subtitles.language must be a nonempty string")
        font = subtitle_io.font_path(cut_path.parent, item.get("font"))
        subtitle_obj = subtitle_io.load(subtitle_path, fps, total)
        if supplied_sha is not None and supplied_sha != subtitle_obj.sha256:
            raise produce.ProduceError(f"subtitle SHA-256 mismatch: {subtitle_path}")
        item["sha256"] = subtitle_obj.sha256
        warnings = subtitle_io.dialogue_warnings(subtitle_obj, audio_tracks)
        subtitle_meta = {
            "source": str(subtitle_path), "sha256": subtitle_obj.sha256,
            "format": subtitle_obj.format, "fps": fps, "total_frames": total,
            "cue_count": len(subtitle_obj.cues), "first_frame": subtitle_obj.first_frame,
            "last_frame": subtitle_obj.last_frame, "soft": soft, "sidecar": sidecar,
            "burn_in": burn_in, "font": str(font) if font else None,
            "language": language, "warnings": warnings,
        }
        if supplied_sha is not None:
            expected[subtitle_path] = supplied_sha

    pinned = bool(expected)
    if cut_data is not None and not pinned:
        raise produce.ProduceError("publishing a generated cut requires pinned sources")
    if pinned and "approval_evidence" in cut:
        evidence = object_value(cut["approval_evidence"], "approval_evidence")
        for name, value in evidence.items():
            path = media_path(cut_path.parent, name)
            sha = expected_sha256(value)
            if expected.get(path, sha) != sha:
                raise produce.ProduceError(f"conflicting expected SHA-256 for {path}")
            expected[path] = sha

    if not pinned:
        verify_timelines(clips, fps)
    files = list(dict.fromkeys([*source_files(clips), *audio_tracks,
                                *(path for path in (subtitle_path, artwork_path) if path is not None)]))
    hashes = fingerprints(files)
    actual = {Path(item["frame"]): item["sha256"] for item in hashes}
    extra = {path: produce.sha256(path) for path in expected.keys() - actual.keys()}
    verify_expected(expected, actual | extra)
    cut_hash = hashlib.sha256(raw).hexdigest()
    if (cut_data is None or cut_path.exists()) and cut_path.read_bytes() != raw:
        raise produce.ProduceError("cut changed while reading its sources; rerun the cut")
    recipe = {"recipe": "edit/1", "cut": cut_hash, "sources": hashes}
    if graphic is not None:
        recipe["motion_graphic"] = graphic["plugin"]
    key = produce.digest(recipe)
    directory = (cut_path.with_suffix(".edit") / key).resolve()
    if any(clip.take and directory.is_relative_to(clip.path) for clip in clips):
        raise produce.ProduceError("edit output cannot be inside a source take")
    if any(path.resolve().is_relative_to(directory) for path in [cut_path, *files, *expected]):
        raise produce.ProduceError("edit output cannot contain a source file")
    locked = {
        "frames": total,
        "fps": fps, "width": width, "height": height, "pixel_format": "yuv420p",
        "video_codec": "h264", "audio_codec": "aac", "audio_rate": AUDIO_RATE, "audio_channels": 2,
        "cover": {"width": width, "height": height},
    }
    job = {
        "schema": "clapperboard-job/1", "job_id": f"edit-{key}", "edit_digest": key,
        "final": True, "scope": "cut assembly",
        "production_spec": {"path": str(cut_path), "sha256": cut_hash},
        "frames": {"files": [str(path) for path in files], "hold": 1},
        "audio": {"clips": [
            {"source": str(clip.audio) if clip.audio is not None else "silence",
             "start_frame": clip.audio_start, "volume": clip.volume}
            for clip in clips
        ]},
        "cover": {"file": str(directory / "video.mp4")},
        "outputs": {"video": "video.mp4", "cover": "cover.jpg"},
    }
    if subtitle_meta is not None:
        job["subtitles"] = subtitle_meta
        if subtitle_meta["sidecar"]:
            job["outputs"]["subtitles_srt"] = "video.srt"
            job["outputs"]["subtitles_vtt"] = "video.vtt"
    if graphic is not None:
        job["motion_graphic"] = graphic
    if audio_tracks:
        job["audio"]["tracks"] = list(audio_tracks.values())
    if "audio_cues" in cut:
        job["audio_cues"] = scene_plan.audio_intent(cut["audio_cues"], total)
    if transitions:
        job["transitions"] = transitions
    direction_versions = [{"clip": i, "sha256": expected_sha256(item["art_direction_sha256"])}
                          for i, item in enumerate(items) if "art_direction_sha256" in item]
    if direction_versions:
        job["art_direction_by_clip"] = direction_versions
    if ducking:
        job["audio"]["ducking"] = DUCKING
    if "director" in cut:
        job["director"] = cut["director"]
    if "visual_consistency" in cut:
        job["visual_consistency"] = cut["visual_consistency"]
    if "object_consistency" in cut:
        job["object_consistency"] = cut["object_consistency"]
    job_bytes = json.dumps(job, indent=2, ensure_ascii=False).encode("utf-8")
    if not pinned:
        job_path = write_job(directory, job_bytes)
        return EditRun(job_path, directory, clips, files, hashes, locked,
                       subtitle=subtitle_obj).produce()
    if directory.exists():
        return reuse_published(directory, job_bytes, clips, files, hashes, locked)

    destination = directory if cut_data is None else cut_path.parent
    staging_parent = cut_path.parent if cut_data is None else destination.parent
    staging_parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=staging_parent, prefix=".edit-") as temporary:
        temporary = Path(temporary)
        revision = temporary / "revision"
        staged_run = revision / directory.relative_to(destination)
        staged_clips, staged_audio, staged_subtitle_path, staged_artwork = snapshot_inputs(
            clips, temporary / "inputs", actual, audio_tracks, subtitle_path, artwork_path)
        staged_subtitle = (replace(subtitle_obj, path=staged_subtitle_path)
                           if subtitle_obj is not None and staged_subtitle_path is not None else None)
        verify_timelines(staged_clips, fps)
        job_path = write_job(staged_run, job_bytes)
        if cut_data is not None:
            (revision / cut_path.name).write_bytes(raw)
        encoder = EditRun(job_path, staged_run, staged_clips, files, hashes, locked, directory,
                          staged_audio, staged_subtitle, staged_artwork)
        encoder.upstream_cost = upstream_cost or {}
        encoder.produce()
        verify_expected(actual | extra, {path: produce.sha256(path) for path in actual | extra})
        if (cut_data is None or cut_path.exists()) and cut_path.read_bytes() != raw:
            raise produce.ProduceError("cut changed during encoding; rerun the cut")
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(revision, destination)
        except OSError:
            if not directory.is_dir() or cut_path.read_bytes() != raw:
                raise
            return reuse_published(directory, job_bytes, clips, files, hashes, locked)
    receipt = directory / "receipt.json"
    produce.Run._archive_receipt(receipt)
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="clapperboard edit", description="依剪輯表組接影片與音訊",
        epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("cut", type=Path)
    args = parser.parse_args(argv)
    try:
        path = assemble(args.cut)
        receipt = json.loads(path.read_bytes())
    except (produce.ProduceError, OSError, KeyError, ValueError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"receipt": str(path), "outputs": receipt["outputs"],
                      "technical_qc": receipt["technical_qc"]["pass"]}, ensure_ascii=False, indent=2))
    return 0
