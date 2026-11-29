"""Assemble a local review bundle from Comfy clips selected for an adopted story."""
import argparse
from array import array
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
from stat import S_ISDIR
import sys
from tempfile import TemporaryDirectory
from time import monotonic, time
import wave

from PIL import ImageFont

from comfy_reconcile import json_sha256
from development.local_comfy_trial import write_new
from episode_animatic import bounded_read
from episode_library import plain_entry
from gpu_guard import cpu_worker, quiet_hours
from host_admission import admission_enabled
from job_queue import JobQueue
from media_runtime import BIN, read_verified_video
from production.assemble_comfy import MIN_FREE_BYTES, mux, run_encoder, trim_and_normalize
from production.episode_foley import RATE
from production.review_subtitles import RANGE, milliseconds
from production.review_video_qc import compare_sound, decode_story_scan, require_zero_origin
from production.retired_film_versions import load_retired_versions
from production.segment_cache import SegmentCache, digest_file
from production.story_quality import caption_ass, pcm
from story_cut import Cut, CutReceipts, check
from story_candidate import operation_id
from story_review import ASS_NAME, AUDIO_NAME, DIALOGUE_NAME, SUBTITLE_NAME, VIDEO_NAME, bundle_dir, read_file, read_receipt
from video_conform import conform_indices


SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}


def cut_segment(shot):
    segment = {"in_frame": 0, "frames": shot["used_frames"]}
    if "conform_index_sha256" in shot:
        indices = conform_indices(shot["source_spec"]["frames"], shot["used_frames"])
        if json_sha256(indices) != shot["conform_index_sha256"]:
            raise ValueError("The frozen conform selection changed")
        segment["frame_indices"] = indices
    return segment


def load_sound(audio, report):
    receipt = json.loads(bounded_read(audio / "audio-receipt.json", 128 * 1024))
    if any(receipt.get(key) != report[key] for key in ("story_operation_id", "story_sha256", "frames")):
        raise ValueError("Sound receipt does not match the adopted story revision and timeline")
    expected = report["frames"] * RATE // report["fps"]
    sound = bounded_read(audio / AUDIO_NAME, expected * 2 + 4096)
    subtitles = bounded_read(audio / SUBTITLE_NAME, 128 * 1024)
    for name, body in ((AUDIO_NAME, sound), (SUBTITLE_NAME, subtitles)):
        if sha256(body).hexdigest() != receipt["files"].get(name):
            raise ValueError(f"Approved sound or subtitle bytes changed: {name}")
    with wave.open(BytesIO(sound), "rb") as wav:
        if wav.getparams()[:5] != (1, 2, RATE, expected, "NONE"):
            raise ValueError("Expected one complete mono PCM16 soundtrack at 48 kHz")
        samples = array("h", wav.readframes(expected))
    if len(samples) != expected:
        raise ValueError("Incomplete soundtrack")
    if sys.byteorder != "little":
        samples.byteswap()
    previous = 0
    text = subtitles.decode("utf-8-sig").replace("\r\n", "\n").strip()
    cues = text.split("\n\n") if text or receipt.get("caption_style") != "white-v1" else ()
    for index, cue in enumerate(cues, 1):
        lines = cue.splitlines()
        if len(lines) < 3:
            raise ValueError("Invalid subtitle cue")
        number, times, *caption = lines
        match = RANGE.fullmatch(times)
        if number != str(index) or not match or not any(line.strip() for line in caption):
            raise ValueError("Invalid subtitle cue")
        start, end = milliseconds(match.groups()[:4]), milliseconds(match.groups()[4:])
        if not previous <= start < end <= report["frames"] * 1000 // report["fps"]:
            raise ValueError("Subtitle cue is outside the cut timeline or overlaps the preceding cue")
        previous = end
    return sound, subtitles, samples, receipt


def verify_output(video, spec, samples, *, timeout):
    args = ["-v", "error", "-protocol_whitelist", "file", "-show_streams", "-show_format", "-of", "json"]
    probe = json.loads(subprocess.check_output([str(BIN / "ffprobe.exe"), *args, str(video)], timeout=20))
    require_zero_origin(probe)
    picture, sound = probe["streams"]
    if (picture["codec_name"], picture["width"], picture["height"], picture["avg_frame_rate"],
            int(picture["nb_frames"]), picture["pix_fmt"], sound["codec_name"],
            int(sound["sample_rate"]), sound["channels"]) != (
            "h264", spec["width"], spec["height"], f"{spec['fps']}/1", spec["frames"], "yuv420p", "aac", RATE, 1):
        raise ValueError("Review media does not match the picture and sound delivery format")
    actual, black, quiet, frozen = decode_story_scan(video, frames=spec["frames"], fps=spec["fps"], timeout=timeout)
    if black:
        raise ValueError(f"Near-black image intervals need review: {black[:6]}")
    alignment = compare_sound(samples, actual, frames=spec["frames"], fps=spec["fps"])
    return {"black_intervals_ms": black, "quiet_intervals_ms": quiet, "suspected_freeze_intervals_ms": frozen, **alignment}



def burn_ass(clean, target, ass, fonts, *, timeout):
    run_encoder(["-i", clean.name, "-map", "0:v:0", "-map", "0:a:0", "-filter_threads", "2",
                 "-vf", f"ass={ass}:fontsdir={fonts}", "-c:v", "libx264", "-threads:v", "2",
                 "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
                 "-video_track_timescale", "24000", "-c:a", "copy", "-movflags", "+faststart", str(target)],
                folder=clean.parent, timeout=timeout)


def assemble_pilot(data, directory, audio, report, beats, *, automatic=False):
    """Render only contiguous verified pilot groups against the locked production mix."""
    from itertools import groupby
    from production.story_quality import caption_srt

    selected = [shot for shot in report["shots"] if shot["status"] == "READY"]
    versions = load_retired_versions()
    for shot in selected:
        versions.require_usable(shot.get("operation_id"), shot["source_sha256"])
    proof_path = directory / "receipt.json"
    binding = json_sha256({"shots": selected, "automatic": True} if automatic else selected)
    if directory.exists():
        proof = json.loads(bounded_read(proof_path, 64 * 1024))
        if proof["binding"] != binding or any(
            digest_file(directory / name) != digest for name, digest in proof["files"].items()
        ):
            raise ValueError("試鏡預覽與已驗原片不符")
        for digest in proof["files"].values():
            versions.require_usable(sha256=digest)
        return proof["files"]
    budget = 120 + 60 * len(selected)
    if quiet_hours(time(), budget):
        return None
    deadline = monotonic() + budget

    def remaining(limit):
        left = min(limit, deadline - monotonic())
        if left <= 0 or quiet_hours(time(), int(left) + 1):
            raise TimeoutError("試鏡預覽需等日間時段")
        return left
    _, _, samples, _ = load_sound(audio, report)
    spec = {"width": 540, "height": 960, "fps": report["fps"]}
    font = Path("C:/Windows/Fonts/msjh.ttc")
    with TemporaryDirectory(prefix=".pilot-", dir=directory.parent) as temporary:
        stage = Path(temporary)
        output = stage / "preview"
        output.mkdir()
        files = {}
        technical = []
        for _, items in groupby(enumerate(selected), lambda row: row[1]["shot"] - row[0]):
            group = [shot for _, shot in items]
            start, end = group[0]["start_frame"], group[-1]["end_frame"]
            fps = spec["fps"]
            offset = round(start * 100 / fps) * 10
            numbers = {shot["shot"] for shot in group}
            local_beats = [beat.model_copy(update={"start_ms": max(0, beat.start_ms - offset),
                                                   "end_ms": beat.end_ms - offset})
                           for beat in beats if beat.shot in numbers]
            work = stage / str(group[0]["shot"])
            work.mkdir()
            (work / "fonts").mkdir()
            shutil.copyfile(font, work / "fonts" / "caption.ttc")
            (work / "captions.ass").write_bytes(caption_ass(caption_srt(local_beats), spec["width"], spec["height"]))
            parts = []
            for index, shot in enumerate(group, 1):
                raw = work / "input.mp4"
                raw.write_bytes(read_verified_video(data, shot["source_sha256"]))
                part = work / f"cut-{index:04}.mp4"
                trim_and_normalize(raw, part, cut_segment(shot), spec, timeout=remaining(60))
                parts.append(part)
            mix = work / AUDIO_NAME
            with wave.open(str(mix), "wb") as stream:
                stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
                stream.writeframes(samples[start * RATE // fps:end * RATE // fps].tobytes())
            clean = work / "clean.mp4"
            mux(parts, mix, clean, timeout=remaining(30))
            target = output / f"shots-{group[0]['shot']:02}-{group[-1]['shot']:02}.mp4"
            burn_ass(clean, target, "captions.ass", "fonts", timeout=remaining(120))
            files[target.name] = digest_file(target)
            versions.require_usable(sha256=files[target.name])
            if automatic:
                measured = verify_output(target, {**spec, "frames": end - start},
                                         samples[start * RATE // fps:end * RATE // fps], timeout=remaining(60))
                technical.append({"file": target.name, "start_frame": start, "checks": measured})
        proof = {"binding": binding, "files": files}
        if automatic:
            proof["technical"] = technical
        write_new(output / "receipt.json", proof)
        output.rename(directory)
    return files


def run_assembly_request(request, timeout):
    with TemporaryDirectory(prefix="ls5-local-assembly-") as folder:
        path = Path(folder) / "request.json"
        path.write_text(json.dumps(request, default=str), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-m", "production.assemble_story_cut",
             "--worker-request", str(path)], encoding="utf-8", capture_output=True, check=True,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return json.loads(result.stdout)


def guarded_pilot(data, directory, audio, report, beats, operation, *, automatic=False):
    if not admission_enabled():
        return {"files": assemble_pilot(data, directory, audio, report, beats, automatic=automatic)}
    return run_assembly_request({
        "data": str(data), "output": str(directory), "audio": str(audio),
        "pilot": {"parent": operation, "report": report, "automatic": automatic,
                  "beats": [beat.model_dump(mode="json") for beat in beats]},
    }, 160 + 60 * len(report["shots"]))


def guarded_assembly(data, selection, audio, output, **options):
    if not admission_enabled():
        return assemble(data, selection, audio, output, **options)
    request = {
        "data": str(data), "selection": selection.model_dump(mode="json"),
        "audio": str(audio), "output": str(output), "options": options,
    }
    return run_assembly_request(request, 215 + 90 * len(selection.selected))


def assembly_worker(path):
    record = json.loads(path.read_bytes())
    data = Path(record["data"])
    if pilot := record.get("pilot"):
        from production.story_quality import DialogueBeat

        with cpu_worker(data, pilot["parent"]) as reason:
            if reason:
                return {"reason": reason}
            beats = [DialogueBeat.model_validate_json(json.dumps(beat)) for beat in pilot["beats"]]
            return {"files": assemble_pilot(data, Path(record["output"]), Path(record["audio"]), pilot["report"],
                                           beats, automatic=pilot["automatic"])}
    options = record["options"]
    if options.get("burn_font") is not None:
        options["burn_font"] = Path(options["burn_font"])
    if options.get("portrait_size") is not None:
        options["portrait_size"] = tuple(options["portrait_size"])
    selection = Cut.model_validate_json(json.dumps(record["selection"]))
    with cpu_worker(data, options.get("review_id") or str(selection.story_operation_id)) as reason:
        if reason:
            return {"status": "WAITING_FOR_HOST", "blockers": [reason]}
        return assemble(data, selection, Path(record["audio"]), Path(record["output"]), **options)


def require_usable_review(review):
    versions = load_retired_versions()
    versions.require_usable(sha256=review["files"][VIDEO_NAME])
    for shot in review.get("shots", ()):
        versions.require_usable(shot.get("operation_id"), shot["source_sha256"])
    for segment in review.get("segment_work", ()):
        versions.require_usable(sha256=segment["sha256"])


def assemble(data, selection, audio, output, *, saved_cut=None, review_id=None, reuse_segments=False,
             portrait_size=None, burn_font=None, styled=False):
    versions = load_retired_versions()
    if review_id is not None and (saved_cut is None or output.absolute() != bundle_dir(data, review_id)):
        raise ValueError("A published review requires a saved cut and its original review ID directory")
    if review_id is not None and output.exists():
        original = read_receipt(data, review_id)
        if styled != (original.get("caption_style") == "white-v1"):
            raise ValueError("Review operation ID is already bound to another caption style")
        if original["cut_operation_id"] != saved_cut["operation_id"]:
            raise ValueError("Review operation ID is already bound to another cut")
        _, _, _, supplied_sound = load_sound(audio, original)
        if supplied_sound != original["sound_source"]:
            raise ValueError("Review operation ID is already bound to another sound revision")
        require_usable_review(original)
        for name in original["files"]:
            read_file(data, review_id, name, receipt=original)
        return original
    report = check(data, selection)
    if report["status"] != "CUT_READY":
        return report
    for shot in report["shots"]:
        versions.require_usable(shot.get("operation_id"), shot["source_sha256"])
    if (portrait_size is not None or burn_font is not None) and (
        review_id is not None or report["aspect_ratio"] != "9:16" or portrait_size != (1440, 2560)
    ):
        raise ValueError("Custom size and subtitles are for a local 2K portrait export")
    if saved_cut is not None and saved_cut["preflight"] != report:
        raise ValueError("Selection no longer matches the saved picture and timeline. Save a new revision.")
    # Reserve a bounded daylight window and keep final outputs absent until complete.
    budget = 180 + 90 * len(report["shots"])
    if quiet_hours(time(), budget):
        return {**report, "status": "WAITING_FOR_DAYLIGHT"}
    output = output.absolute()
    if review_id is not None:
        output.parent.mkdir(exist_ok=True)
        if plain_entry(output.parent, S_ISDIR) is None:
            raise ValueError("Review storage folder is unsafe")
    if output.exists():
        raise FileExistsError("Choose a new cut folder")
    if shutil.disk_usage(output.parent).free < MIN_FREE_BYTES:
        return {**report, "status": "DISK_SPACE_LIMIT"}
    soundtrack, subtitles, samples, audio_receipt = load_sound(audio, report)
    if styled:
        burn_font = Path("C:/Windows/Fonts/msjh.ttc")
        dialogue = bounded_read(audio / DIALOGUE_NAME, len(samples) * 2 + 4096)
        if (sha256(dialogue).hexdigest() != audio_receipt["files"].get(DIALOGUE_NAME)
                or len(pcm(dialogue, "獨立對白")) != len(samples) * 2):
            raise ValueError("原獨立對白音軌已變更")
    width, height = portrait_size or SIZES[report["aspect_ratio"]]
    spec = {"width": width, "height": height, "fps": report["fps"], "frames": report["frames"]}
    cache = SegmentCache(data) if reuse_segments else None
    reuse_count = 0
    segment_work = []
    cache_write_failures = 0
    deadline = monotonic() + budget

    def remaining(limit):
        timeout = min(limit, deadline - monotonic())
        if timeout <= 0 or quiet_hours(time(), int(timeout) + 1):
            raise TimeoutError("Daylight assembly window has ended")
        return timeout

    with TemporaryDirectory(prefix=".ls4-story-cut-", dir=output.parent) as directory:
        stage = Path(directory)
        bundle = stage / "bundle"
        bundle.mkdir()
        source = stage / "source.mp4"
        parts = []
        for index, shot in enumerate(report["shots"], 1):
            raw = read_verified_video(data, shot["source_sha256"])
            part = stage / f"cut-{index:04}.mp4"
            segment = cut_segment(shot)
            binding = cache.binding(shot["source_sha256"], segment, spec) if cache else None
            cached_digest = cache.reuse(binding, part) if cache else None
            if cached_digest:
                versions.require_usable(sha256=cached_digest)
                reuse_count += 1
                segment_work.append({"shot": shot["shot"], "action": "reused", "sha256": cached_digest})
            else:
                source.write_bytes(raw)
                trim_and_normalize(source, part, segment, spec, timeout=remaining(90))
                if cache:
                    try:
                        digest = cache.save(binding, part)
                    except (OSError, ValueError):
                        cache_write_failures += 1
                        digest = digest_file(part)
                    segment_work.append({"shot": shot["shot"], "action": "encoded", "sha256": digest})
            parts.append(part)
        mix = stage / AUDIO_NAME
        mix.write_bytes(soundtrack)
        video = bundle / VIDEO_NAME
        if burn_font is None:
            mux(parts, mix, video, timeout=remaining(50))
        else:
            family = ImageFont.truetype(str(burn_font), 32).getname()[0]
            if not re.fullmatch(r"[\w .-]{1,128}", family):
                raise ValueError("Subtitle font family cannot be used in ASS style")
            clean = stage / "uncaptioned.mp4"
            mux(parts, mix, clean, timeout=remaining(50))
            (stage / "captions.srt").write_bytes(subtitles)
            fonts = stage / "fonts"
            fonts.mkdir()
            shutil.copyfile(burn_font, fonts / "caption.ttc")
            caption_filter = (
                "subtitles=captions.srt:fontsdir=fonts:force_style="
                f"'FontName={family},Alignment=2,FontSize=20,MarginV=54,Outline=2'"
            )
            if styled:
                ass = caption_ass(subtitles, width, height, family)
                (bundle / ASS_NAME).write_bytes(ass)
                (bundle / DIALOGUE_NAME).write_bytes(dialogue)
                caption_filter = f"ass=bundle/{ASS_NAME}:fontsdir=fonts"
            run_encoder(["-i", clean.name, "-map", "0:v:0", "-map", "0:a:0", "-filter_threads", "2",
                         "-vf", caption_filter,
                         "-c:v", "libx264", "-threads:v", "2", "-preset", "veryfast", "-crf", "17",
                         "-pix_fmt", "yuv420p", "-video_track_timescale", "24000", "-c:a", "copy",
                         "-movflags", "+faststart", str(video)], folder=stage, timeout=remaining(180))
        qc = verify_output(video, spec, samples, timeout=remaining(110))
        mix.rename(bundle / AUDIO_NAME)
        (bundle / SUBTITLE_NAME).write_bytes(subtitles)
        files = {}
        names = (VIDEO_NAME, AUDIO_NAME, SUBTITLE_NAME) + ((ASS_NAME, DIALOGUE_NAME) if styled else ())
        for name in names:
            with (bundle / name).open("rb") as stream:
                files[name] = file_digest(stream, "sha256").hexdigest()
        versions.require_usable(sha256=files[VIDEO_NAME])
        receipt = {**report, "status": "ASSEMBLED_FOR_REVIEW", "video": spec, "files": files,
                   "sound_source": audio_receipt,
                   "full_decode": "PASS", "technical_checks": qc, "human_review": "PENDING"}
        if burn_font is not None:
            receipt["burned_subtitle_font_sha256"] = sha256((fonts / "caption.ttc").read_bytes()).hexdigest()
            receipt["burned_subtitle_font_family"] = family
        if styled:
            receipt["caption_style"] = "white-v1"
        if cache:
            receipt["segment_reuse"] = {"reused": reuse_count, "encoded": len(parts) - reuse_count}
            receipt["segment_work"] = segment_work
            if cache_write_failures:
                receipt["segment_reuse"]["cache_write_failures"] = cache_write_failures
        if saved_cut is not None:
            receipt["cut_operation_id"] = saved_cut["operation_id"]
        if review_id is not None:
            receipt["review_operation_id"] = review_id
        write_new(bundle / "receipt.json", receipt)
        bundle.rename(output)
    return receipt


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker-request":
        print(json.dumps(assembly_worker(Path(sys.argv[2]))))
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data-dir", "audio"):
        parser.add_argument("--" + name, type=Path, required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output", type=Path)
    target.add_argument("--review-id", type=operation_id)
    selected = parser.add_mutually_exclusive_group(required=True)
    selected.add_argument("--selection", type=Path)
    selected.add_argument("--cut-id", type=operation_id)
    parser.add_argument("--reuse-segments", action="store_true", help="Reuse verified normalized segments from this data directory")
    args = parser.parse_args()
    data = args.data_dir.resolve(strict=True)
    if args.review_id and not args.cut_id:
        parser.error("--review-id requires --cut-id")
    output = bundle_dir(data, args.review_id) if args.review_id else args.output
    saved_cut = None
    if args.cut_id:
        jobs = JobQueue((data / "receipts.sqlite3").resolve(strict=True).as_uri())
        saved_cut = CutReceipts(jobs).get(args.cut_id)
        if saved_cut["status"] != "SAVED":
            parser.error("Cut receipt is unavailable; reconcile the original operation ID")
        source = {key: saved_cut[key] for key in ("story_operation_id", "selected")}
        selection = Cut.model_validate_json(json.dumps(source))
    else:
        selection = Cut.model_validate_json(bounded_read(args.selection.absolute(), 64 * 1024))
    with cpu_worker(data, args.review_id or str(selection.story_operation_id)) as blocker:
        if blocker:
            result = {"status": "BLOCKED", "blockers": [blocker]}
        else:
            result = assemble(data, selection, args.audio.absolute(), output, saved_cut=saved_cut,
                              review_id=args.review_id, reuse_segments=args.reuse_segments)
    print(json.dumps({key: result[key] for key in ("status", "review_operation_id", "story_operation_id", "shots_ready", "files", "segment_reuse", "blockers")
                      if key in result}))
