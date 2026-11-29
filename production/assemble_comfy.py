"""Assemble verified Comfy pictures with locked first-episode dialogue and subtitles."""
import argparse
from contextlib import closing
from hashlib import file_digest, sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, time

from pydantic import TypeAdapter

from comfy_reconcile import canonical_id
from episode_animatic import bounded_read
from episode_assembly import CutSegment, preflight
from episode_audio import complete_track
from episode_review import (
    COMFY_BUNDLE, COMFY_REVIEW, FILES, FOLEY_NAME, MANIFEST, MP4_NAME, SOURCES_NAME, SRT_NAME, WAV_NAME,
    publish_comfy_review,
)
from gpu_guard import quiet_hours
from media_runtime import BIN, read_verified_video
from production.retired_film_versions import load_retired_versions
from production.episode_score import render_scored_foley
from production.export_animatic import verify_video
from production.review_subtitles import ANIMATION_VERSION, VERSION as SUBTITLE_VERSION, retime_subtitles
from production.review_video_qc import delivery_color_enabled
from production_plan import read_first_episode
from video_conform import select_filter
from windows_process_job import attach_decoder_job


import release_env
ASSEMBLY_SECONDS = 30 * 60
MIN_FREE_BYTES = 1024**3
LOUDNORM_FILTER = "loudnorm=I=-14:TP=-1.5:LRA=11"

# BT.709 delivery color tags (P1-2, 2026-12-01). One authority for every encoder site
# that produces master/delivery picture; production.review_video_qc's delivery verdict
# asserts the same field/value mapping on the delivered file. Tagging is metadata only:
# it does not convert pixels, and legacy untagged masters stay readable (version-gated
# by DELIVERY_VERDICT_SCHEMA / receipt schema).
# LS5_DELIVERY_COLOR=0 (2026-12-01) gates every use off: the encoder then runs with the
# exact pre-det-core argument list so the approved untagged master can be reproduced
# byte-for-byte. The default (unset/1) keeps the tagged delivery unchanged.
DELIVERY_COLOR_ARGS = ("-color_primaries", "bt709", "-color_trc", "bt709",
                       "-colorspace", "bt709", "-color_range", "tv")
DELIVERY_X264_COLOR_ARGS = ("-x264-params",
                            "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=tv")


def delivery_color_args() -> tuple[str, ...]:
    """FFmpeg stream color tags for the current mode (copy/mux sites)."""
    return DELIVERY_COLOR_ARGS if delivery_color_enabled() else ()


def delivery_encode_color_args() -> tuple[str, ...]:
    """FFmpeg stream plus x264 color metadata for the current mode (encode sites)."""
    return (*DELIVERY_COLOR_ARGS, *DELIVERY_X264_COLOR_ARGS) if delivery_color_enabled() else ()


def boundary_afade_filter(duration_s: float, fade_s: float = 0.12) -> str:
    """Return an FFmpeg audio fade-in/out filter preventing clip-boundary clicks (comfyui-auto-drama, MIT)."""
    if duration_s <= 0:
        raise ValueError("Clip duration must be positive")
    d = min(float(fade_s), duration_s / 3.0)
    out_st = max(0.0, duration_s - d)
    return f"afade=t=in:st=0:d={d:.3f},afade=t=out:st={out_st:.3f}:d={d:.3f}"


def extract_tail_frame(video_path: Path, output_png: Path, *, timeout: int = 30) -> Path:
    """Extract the last frame of a verified video clip as PNG for next-shot tail-frame chaining."""
    if not video_path.is_file():
        raise FileNotFoundError(f"Missing source video: {video_path}")
    ffmpeg_exe = BIN / "ffmpeg.exe"
    if not ffmpeg_exe.is_file():
        ffmpeg_exe = release_env.ffmpeg_exe()
    output_png.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [str(ffmpeg_exe), "-v", "error", "-y", "-sseof", "-0.10", "-i", str(video_path),
         "-update", "1", "-frames:v", "1", str(output_png)],
        check=True, capture_output=True, timeout=timeout,
    )
    if not output_png.is_file() or output_png.stat().st_size == 0:
        raise ValueError(f"Failed to extract tail frame from {video_path}")
    return output_png


def _ass_ts(ms: int) -> str:
    h = ms // 3_600_000
    m = (ms % 3_600_000) // 60_000
    s = (ms % 60_000) // 1000
    cs = (ms % 1000) // 10
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_bilingual_ass(
    cues: list[dict],
    out_ass: Path,
    *,
    play_res_x: int = 1080,
    play_res_y: int = 1920,
    zh_font_size: int = 46,
    en_font_size: int = 32,
    zh_margin_v: int = 145,
    en_margin_v: int = 95,
) -> Path:
    """Write a compact 1-line ZH + 1-line EN bottom-center ASS subtitle file."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: ZH,Microsoft JhengHei,{zh_font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2.5,1,2,60,60,{zh_margin_v},1\n"
        f"Style: EN,Arial,{en_font_size},&H00E8F0FF,&H000000FF,&H00000000,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2,1,2,60,60,{en_margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    for cue in cues:
        start = _ass_ts(int(cue["start_ms"]))
        end = _ass_ts(int(cue["end_ms"]))
        zh = " ".join(str(cue.get("zh") or "").splitlines()).strip()
        en = " ".join(str(cue.get("en") or "").splitlines()).strip()
        if zh:
            events.append(f"Dialogue: 0,{start},{end},ZH,,0,0,0,,{zh}")
        if en:
            events.append(f"Dialogue: 0,{start},{end},EN,,0,0,0,,{en}")
    out_ass.parent.mkdir(parents=True, exist_ok=True)
    out_ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_ass


def run_encoder(arguments, *, folder, timeout):
    return subprocess.run([str(BIN / "ffmpeg.exe"), "-v", "error", "-xerror", "-nostdin", "-n", *arguments],
                          cwd=folder, check=True, capture_output=True, timeout=timeout)


def trim_and_normalize(source, target, segment, delivery, *, timeout, overlay=()):
    first = segment["in_frame"]
    last = first + segment["frames"]
    width, height = delivery["width"], delivery["height"]
    if indices := segment.get("frame_indices"):
        selection = select_filter(indices)
        timing = f"setpts=N/({delivery['fps']}*TB)"
    else:
        selection = f"trim=start_frame={first}:end_frame={last}"
        timing = "setpts=PTS-STARTPTS"
    filters = ",".join(filter(None, (selection, timing, f"scale={width}:{height}:flags=lanczos", "setsar=1", *overlay)))
    run_encoder(["-threads", "2", "-noautorotate", "-i", str(source), "-map", "0:v:0", "-an", "-sn", "-dn",
                 "-filter_threads", "2", "-vf", filters, "-fps_mode", "passthrough", "-c:v", "libx264",
                 "-threads:v", "2", "-preset", "veryfast", "-bf", "0", "-video_track_timescale", "24000",
                 "-pix_fmt", "yuv420p", "-crf", "17", *delivery_encode_color_args(),
                 "-maxrate", "5M", "-bufsize", "10M", str(target)], folder=target.parent, timeout=timeout)


def mux(normalized, mix_path, output, *, timeout):
    # Only local filenames created by this assembly job enter the concat manifest.
    if not normalized or any(path.parent != mix_path.parent or path.name != f"cut-{index:04}.mp4"
                             for index, path in enumerate(normalized, 1)):
        raise ValueError("Invalid staged cut")
    playlist = mix_path.parent / "concat.txt"
    playlist.write_text("ffconcat version 1.0\n" + "".join(f"file {path.name}\n" for path in normalized), encoding="ascii")
    run_encoder(["-f", "concat", "-safe", "1", "-i", playlist.name, "-i", mix_path.name,
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", *delivery_color_args(),
                 "-bsf:v", "setts=pts=N*1000:dts=N*1000:duration=1000:time_base=1/24000",
                 "-video_track_timescale", "24000", "-c:a", "aac", "-b:a", "128k",
                 "-movflags", "+faststart", str(output)], folder=playlist.parent, timeout=timeout)


def stage_end_card(folder, plan, font):
    """Prepare the locked script's title overlay at vertical delivery size."""
    body = bounded_read(font, 32 * 1024 * 1024)
    (folder / "end-card.ttf").write_bytes(body)
    filters = ["fade=t=out:s=30:n=100"]
    row_styles = [(72, ".17"), (52, ".23"), (46, ".30")]
    for index, (line, (size, position)) in enumerate(zip(plan["end_card"], row_styles, strict=True)):
        name = f"end-card-{index}.txt"
        (folder / name).write_text(line, encoding="utf-8")
        filters.append(f"drawtext=fontfile=end-card.ttf:textfile={name}:expansion=none:"
                       f"fontsize={size}:x=(w-tw)/2:y=h*{position}:fontcolor=0xffebcf:"
                       "borderw=2:bordercolor=0xffebcf:shadowcolor=black@0.8:shadowx=2:shadowy=3:"
                       "alpha='clip((t-0.66)/0.55,0,1)'")
    return tuple(filters), {"text": plan["end_card"], "font_sha256": sha256(body).hexdigest(),
                            "font": font.name, "fade_in_start_frame": plan["shots"][-1]["start_frame"] + 16}


def assemble(root, job, selection, subtitle_source, output, *, end_card_font=None, animation_subtitles=False,
             assembly_request=None):
    report = preflight(root, job, selection)
    if report["status"] != "READY_FOR_ASSEMBLY":
        return report
    versions = load_retired_versions()
    versions.require_usable(job_id=job)
    for segment in report["segments"]:
        versions.require_usable(sha256=segment["sha256"])
    if quiet_hours(time(), ASSEMBLY_SECONDS):
        return {**report, "status": "BLOCKED", "blockers": ["QUIET_HOURS"]}
    root, output = root.resolve(), output.parent.resolve() / output.name
    if output.exists():
        raise FileExistsError("Choose a new output folder")
    if shutil.disk_usage(output.parent).free < MIN_FREE_BYTES:
        return {**report, "status": "BLOCKED", "blockers": ["DISK_SPACE_LIMIT"]}
    episode = read_first_episode()
    if episode["source_sha256"] != report["source_sha256"]:
        raise ValueError("Episode version changed during assembly")
    plan = episode["plan"]
    pin = report["dialogue_track"]
    with closing(sqlite3.connect((root / "receipts.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        observed, dialogue = complete_track(db, pin["operation_id"], episode)
    if observed != pin:
        raise ValueError("Dialogue changed during assembly")
    original_srt = bounded_read(subtitle_source, FILES[SRT_NAME][1])
    subtitles, _ = retime_subtitles(original_srt, plan, pin["sha256"], animation_beats=animation_subtitles)
    mixed, effects, sound_design = render_scored_foley(dialogue, plan)
    if end_card_font is not None:
        last_segment, last_shot = report["segments"][-1], plan["shots"][-1]
        if (last_segment["start_frame"], last_segment["end_frame"]) != (last_shot["start_frame"], last_shot["end_frame"]):
            raise ValueError("The end card requires the complete last shot as one segment")
    deadline = monotonic() + ASSEMBLY_SECONDS

    def remaining(limit):
        seconds = min(limit, deadline - monotonic())
        if seconds <= 0 or quiet_hours(time(), int(seconds) + 1):
            raise TimeoutError("Daylight assembly window has ended")
        return seconds

    with TemporaryDirectory(prefix=".ls4-comfy-cut-", dir=output.parent) as directory:
        stage = Path(directory)
        bundle = stage / "bundle"
        bundle.mkdir()
        end_card = None
        if end_card_font is not None:
            end_overlay, end_card = stage_end_card(stage, plan, end_card_font)
        normalized = []
        source = stage / "source.mp4"
        for index, segment in enumerate(report["segments"], 1):
            source.write_bytes(read_verified_video(root, segment["sha256"]))
            target = stage / f"cut-{index:04}.mp4"
            overlay = end_overlay if end_card is not None and index == len(report["segments"]) else ()
            trim_and_normalize(source, target, segment, report["video"], timeout=remaining(180), overlay=overlay)
            normalized.append(target)
        mix = stage / "mix.wav"
        mix.write_bytes(mixed)
        video = bundle / MP4_NAME
        mux(normalized, mix, video, timeout=remaining(90))
        remaining(325)
        probe, checks = verify_video(video, mixed)
        sources = {**report, "source": "VERIFIED_COMFY_ASSEMBLY",
                   "subtitle_timing": ANIMATION_VERSION if animation_subtitles else SUBTITLE_VERSION,
                   "input_subtitle_sha256": sha256(original_srt).hexdigest(), "mixed_audio_sha256": sha256(mixed).hexdigest(),
                   "sound_design": sound_design, "story": {"plan_sha256": report["source_sha256"]},
                   "dialogue": {"dry_wav_sha256": pin["sha256"]},
                   "subtitles": {"srt_sha256": sha256(subtitles).hexdigest()}}
        if end_card is not None:
            sources["end_card"] = end_card
        attachments = {WAV_NAME: dialogue, SRT_NAME: subtitles, FOLEY_NAME: effects,
                       SOURCES_NAME: (json.dumps(sources, ensure_ascii=False, indent=2) + "\n").encode("utf-8")}
        files = {}
        for name, body in attachments.items():
            (bundle / name).write_bytes(body)
        for name in FILES:
            path = bundle / name
            if not 0 < path.stat().st_size <= FILES[name][1]:
                raise ValueError("Assembly output exceeds the review bundle limits")
            with path.open("rb") as stream:
                files[name] = file_digest(stream, "sha256").hexdigest()
        versions.require_usable(sha256=files[MP4_NAME])
        source_manifest = {"plan_sha256": report["source_sha256"], "audio_review_sha256": pin["sha256"],
                           "sound_design": sound_design, "files": {"dialogue.srt": files[SRT_NAME],
                                                                  "effects.wav": files[FOLEY_NAME],
                                                                  "sources.json": files[SOURCES_NAME]}}
        manifest = {"status": COMFY_REVIEW, "operation_id": job, "source": source_manifest, "files": files,
                    "technical_checks": {"full_decode": "PASS", "content_qc": checks}, "probe": probe}
        if assembly_request is not None:
            manifest["assembly_request"] = assembly_request
        (bundle / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        published = output == root / COMFY_BUNDLE
        if published:
            publish_comfy_review(root, bundle, manifest)
        else:
            bundle.rename(output)
    return {"status": COMFY_REVIEW, "operation_id": job, "published_to_workbench": published, "files": files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation_id", type=canonical_id)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--subtitle-source", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="Default: publish to the current workbench data directory")
    parser.add_argument("--end-card-font", type=Path, help="Apply the locked script title using this local OpenType font")
    parser.add_argument("--animation-subtitles", action=argparse.BooleanOptionalAction, default=True,
                        help="Time approved dialogue by animation beats")
    args = parser.parse_args()
    try:
        segments = TypeAdapter(list[CutSegment]).validate_json(bounded_read(args.selection, 1024 * 1024))
        if len(segments) > 2112:
            raise ValueError("Too many clip selections")
        attach_decoder_job()
        result = assemble(args.data_dir, args.operation_id, segments, args.subtitle_source,
                          args.output or (args.data_dir / COMFY_BUNDLE), end_card_font=args.end_card_font,
                          animation_subtitles=args.animation_subtitles)
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
