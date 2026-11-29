"""Content checks for the locked episode's decoded review video."""
from array import array
from fractions import Fraction
from hashlib import file_digest
from math import sqrt
from pathlib import Path
import json
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from media_runtime import BIN
from production.episode_foley import RATE, read_pcm


VERSION = "ep01-video-qc-v1"
BLACK_MIN = .15
QUIET_MIN = .35
ENVELOPE_MAX_ERROR = .12
AUDIBLE_RMS = 500
MAX_MUTED_FRAMES = 4
NUMBER = r"(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
BLACK = re.compile(r"\bblack_start:" + NUMBER + r"\s+black_end:" + NUMBER)
QUIET = re.compile(r"\bsilence_(start|end):\s*" + NUMBER)
FREEZE = re.compile(r"\blavfi\.freezedetect\.freeze_(start|end):\s*" + NUMBER)


def detected_intervals(log, duration):
    def interval(start, end):
        bounds = [round(float(value) * 1000) for value in (start, end)]
        limit = round(duration * 1000)
        if not -50 <= bounds[0] < bounds[1] <= limit + 50:
            raise ValueError("Invalid media quality interval")
        return [max(0, bounds[0]), min(bounds[1], limit)]

    black = [interval(first, last) for first, last in BLACK.findall(log)]
    if len(black) != log.count("black_start:"):
        raise ValueError("Invalid black-frame detector output")
    quiet = []
    start = None
    for edge, value in QUIET.findall(log):
        if edge == "start" and start is None:
            start = value
        elif edge == "end" and start is not None:
            quiet.append(interval(start, value))
            start = None
        else:
            raise ValueError("Invalid silence detector sequence")
    if start is not None or 2 * len(quiet) != log.count("silence_start:") + log.count("silence_end:"):
        raise ValueError("Silence detector did not reach the audio end")
    return black, quiet


def freeze_intervals(log, duration):
    end_ms = round(duration * 1000)
    intervals = []
    start = None
    events = FREEZE.findall(log)
    if len(events) != log.count("lavfi.freezedetect.freeze_start:") + log.count("lavfi.freezedetect.freeze_end:"):
        raise ValueError("Invalid freeze detector output")
    for edge, value in events:
        point = round(float(value) * 1000)
        if not 0 <= point <= end_ms:
            raise ValueError("Freeze interval falls outside the media")
        if edge == "start" and start is None and (not intervals or point >= intervals[-1][1]):
            start = point
        elif edge == "end" and start is not None and point > start:
            intervals.append([start, point])
            start = None
        else:
            raise ValueError("Invalid freeze detector sequence")
    if start is not None:
        if start >= end_ms:
            raise ValueError("Freeze interval is empty")
        intervals.append([start, end_ms])
    return intervals


def decode_scan(video: Path, *, frames, fps, timeout):
    return _decode_scan(video, frames=frames, fps=fps, timeout=timeout, scan_freezes=False)[:3]


def decode_story_scan(video: Path, *, frames, fps, timeout):
    return _decode_scan(video, frames=frames, fps=fps, timeout=timeout, scan_freezes=True)


def _decode_scan(video: Path, *, frames, fps, timeout, scan_freezes):
    filters = f"blackdetect=d={BLACK_MIN}:pic_th=.995:pix_th=.018"
    if scan_freezes:
        # Screen for near-static intervals. Reviewers distinguish still staging from accidental freezes.
        filters += ",scale=w='min(iw,256)':h=-2:flags=area,freezedetect=n=-60dB:d=0.35"
    with TemporaryDirectory(prefix=".ls4-decode-", dir=video.parent) as scratch:
        pcm = Path(scratch) / "sound.pcm"
        decoded = subprocess.run([
            str(BIN / "ffmpeg.exe"), "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-xerror",
            "-threads", "2", "-filter_threads", "2", "-protocol_whitelist", "file", "-f", "mov",
            "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(video), "-progress", "pipe:1",
            "-map", "0:v:0", "-vf", filters, "-f", "null", "-",
            "-map", "0:a:0", "-af", f"silencedetect=n=-48dB:d={QUIET_MIN}",
            "-c:a", "pcm_s16le", "-f", "s16le", str(pcm),
        ], check=True, capture_output=True, timeout=timeout)
        progress = dict(line.split("=", 1) for line in decoded.stdout.decode("ascii").splitlines())
        if progress.get("progress") != "end" or int(progress["frame"]) != frames:
            raise ValueError("Full decode did not reach the final frame")
        expected_samples = frames * RATE // fps
        sample_count, trailing_byte = divmod(pcm.stat().st_size, 2)
        if trailing_byte or not expected_samples - 2048 <= sample_count <= expected_samples + 2048:
            raise ValueError("Decoded audio length differs from the timeline")
        samples = array("h", pcm.read_bytes())
        if sys.byteorder != "little":
            samples.byteswap()
        log = decoded.stderr.decode("utf-8", errors="backslashreplace")
        black, quiet = detected_intervals(log, frames / fps)
        frozen = freeze_intervals(log, frames / fps) if scan_freezes else []
    return samples, black, quiet, frozen


def envelope(samples, stride, frames):
    return [sqrt(sum(sample * sample for sample in samples[i * stride:(i + 1) * stride]) / stride)
            for i in range(frames)]


def compare_sound(references, actual, *, fps, frames):
    stride = RATE // fps
    original = envelope(references, stride, frames)
    output = envelope(actual, stride, frames)
    energy = sum(original)
    if energy == 0 or max(original) < AUDIBLE_RMS:
        raise ValueError("Approved mix has no usable audio activity")

    def aligned_level(index, offset):
        return output[index + offset] if 0 <= index + offset < frames else 0

    def alignment(offset):
        return sum(abs(value - aligned_level(i, offset)) for i, value in enumerate(original)) / energy

    error, offset = min(((alignment(offset), offset) for offset in range(-4, 5)),
                        key=lambda match: (match[0], abs(match[1])))
    if abs(offset) > 1 or error > ENVELOPE_MAX_ERROR:
        raise ValueError("Decoded audio activity differs from the approved mix or timing")
    muted = 0
    for i, level in enumerate(original):
        muted = muted + 1 if level >= AUDIBLE_RMS and aligned_level(i, offset) < level * .3 else 0
        if muted >= MAX_MUTED_FRAMES:
            raise ValueError(f"Unexpected loss of audio activity near frame {i - muted + 1}")
    return {"audio_offset_frames": offset, "envelope_error": round(error, 5)}


def quality_check(video, reference_wav, *, frames, fps, timeout):
    actual, black, quiet = decode_scan(video, frames=frames, fps=fps, timeout=timeout)
    if black:
        raise ValueError(f"Unexpected near-black video intervals in milliseconds: {black[:6]}")
    alignment = compare_sound(read_pcm(reference_wav), actual, fps=fps, frames=frames)
    return {"version": VERSION, "black_intervals_ms": black, "quiet_intervals_ms": quiet, **alignment}


def require_zero_origin(probe):
    # Raw PCM has no timestamps; assert that presentation start offsets cannot vanish in that conversion.
    if Fraction(probe["format"]["start_time"]) != 0 or any(
        type(stream["start_pts"]) is not int or stream["start_pts"] != 0 or Fraction(stream["start_time"]) != 0
        for stream in probe["streams"]
    ):
        raise ValueError("Review audio and video must start on the same zero-based timestamp")


def validate_quality_record(record, *, duration_ms):
    if (not isinstance(record, dict) or set(record) != {"version", "black_intervals_ms", "quiet_intervals_ms",
            "audio_offset_frames", "envelope_error"} or record["version"] != VERSION
            or record["black_intervals_ms"] != []
            or type(record["audio_offset_frames"]) is not int or abs(record["audio_offset_frames"]) > 1
            or type(record["envelope_error"]) not in (int, float)
            or not 0 <= record["envelope_error"] <= ENVELOPE_MAX_ERROR
            or not isinstance(record["quiet_intervals_ms"], list)):
        raise ValueError("Invalid exported media quality receipt")
    last = 0
    for interval in record["quiet_intervals_ms"]:
        if (not isinstance(interval, list) or len(interval) != 2 or any(type(value) is not int for value in interval)
                or not last <= interval[0] < interval[1] <= duration_ms):
            raise ValueError("Invalid exported quiet interval")
        last = interval[1]


# ---------------------------------------------------------------------------
# Unified deterministic delivery verdict (P0-1, 2026-12-01).
#
# One versioned answer to "is this delivered file acceptable". Every producer path
# (production/auto_producer.py QC, tools/scheduled_production.py QC) emits this exact
# object, and a COMPLETED job is re-validated against it before it can be trusted
# again. The delivery receipt schema is additive: receipts written before it remain
# readable through delivery_receipt_problems(..., legacy_ok=True), but a resumed job
# is never trusted from the receipt alone.
# ---------------------------------------------------------------------------
DELIVERY_VERDICT_SCHEMA = "ls5-delivery-verdict/1"
DELIVERY_RECEIPT_SCHEMA = "ls5-delivery-receipt/2"
# ffprobe field -> required BT.709 value. The encoder sites tag exactly these; the
# verdict asserts them (version-gated by expect_color so an older untagged master can
# still be re-read through a legacy receipt).
DELIVERY_COLOR = {"color_primaries": "bt709", "color_transfer": "bt709",
                  "color_space": "bt709", "color_range": "tv"}
# LS5_DELIVERY_COLOR (2026-12-01): the delivery color mode for NEW runs. The default is
# the tagged BT.709 mode; "0" selects the legacy untagged encoder path so the approved
# pre-det-core master is reproducible byte-for-byte. A recorded verdict carries its own
# mode (color.enabled / color.mode), so tagged and untagged receipts stay readable side
# by side and a resumed job is re-validated in the mode it was delivered in.
DELIVERY_COLOR_ENV = "LS5_DELIVERY_COLOR"
DELIVERY_COLOR_MODE_TAGGED = "bt709"
DELIVERY_COLOR_MODE_UNTAGGED = "untagged"
_DELIVERY_COLOR_VALUES = {"1": True, "true": True, "yes": True, "on": True,
                          "tagged": True, "0": False, "false": False, "no": False,
                          "off": False, "untagged": False}


def delivery_color_enabled() -> bool:
    """Whether NEW deliveries carry BT.709 tags; LS5_DELIVERY_COLOR defaults to tagged."""
    raw = os.environ.get(DELIVERY_COLOR_ENV)
    if raw is None or not raw.strip():
        return True
    value = _DELIVERY_COLOR_VALUES.get(raw.strip().lower())
    if value is None:
        raise ValueError(f"{DELIVERY_COLOR_ENV} must be 1 (tagged BT.709) or 0 "
                         f"(legacy untagged), not {raw!r}")
    return value


def color_mode(enabled: bool) -> dict:
    """The recorded delivery color mode block shared by verdicts and receipts."""
    return {"enabled": bool(enabled),
            "mode": DELIVERY_COLOR_MODE_TAGGED if enabled else DELIVERY_COLOR_MODE_UNTAGGED}


def color_required(recorded) -> bool:
    """Whether a recorded verdict/receipt demanded BT.709 tags (absent means tagged)."""
    if not isinstance(recorded, dict):
        return True
    for key in ("enabled", "required"):
        if key in recorded:
            return recorded[key] is not False
    return True


def delivery_check(check_id, ok, detail=""):
    """One deterministic check line in a delivery verdict."""
    return {"id": check_id, "status": "PASS" if ok else "FAIL", "detail": str(detail)[:400]}


def color_tags(stream):
    """The delivery color tags a probed video stream carries, with the BT.709 gate."""
    found = {field: (stream or {}).get(field) for field in DELIVERY_COLOR}
    return {**found, "bt709": found == DELIVERY_COLOR}


def stream_of(probe, codec_type):
    for stream in probe.get("streams") or []:
        if isinstance(stream, dict) and stream.get("codec_type") == codec_type:
            return stream
    return None


def _frame_rate(stream):
    for field in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = Fraction(stream.get(field))
        except (AttributeError, TypeError, ValueError, ZeroDivisionError):
            continue
        if rate > 0:
            return rate
    return None


def probe_media(video, *, timeout=30):
    """The one probe call the delivery verdict reuses for duration/rate/color/audio."""
    process = subprocess.run(
        [str(BIN / "ffprobe.exe"), "-v", "error", "-show_streams", "-show_format", "-of", "json",
         str(video)],
        check=True, capture_output=True, timeout=timeout,
    )
    return json.loads(process.stdout)


def delivery_evidence(video, *, frames, fps=24, timeout=120):
    """One probe plus one full decode: the measurements a delivery verdict is built from."""
    video = Path(video)
    probe = probe_media(video)
    pcm, black, quiet, frozen = decode_story_scan(video, frames=frames, fps=fps, timeout=timeout)
    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    try:
        duration = round(float(fmt.get("duration")), 3)
    except (TypeError, ValueError):
        duration = None
    with video.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return {"sha256": digest, "bytes": video.stat().st_size, "probe": probe,
            "frames": frames, "fps": fps, "samples": len(pcm),
            "black": black, "quiet": quiet, "freeze": frozen, "duration": duration}


def delivery_checks(evidence, *, expect_color=True):
    """Deterministic check lines shared by every producer path that decodes the master."""
    probe, video = evidence["probe"], stream_of(evidence["probe"], "video")
    audio = stream_of(probe, "audio")
    frames, fps = evidence["frames"], evidence["fps"]
    color = color_tags(video)
    duration = evidence["duration"]
    fps_probe = _frame_rate(video) if video else None
    return [
        delivery_check("video", bool(video) and video.get("pix_fmt") == "yuv420p",
                       f"{video.get('codec_name')} {video.get('width')}x{video.get('height')} "
                       f"{video.get('pix_fmt')}" if video else "no video stream"),
        delivery_check("frames", True, f"full decode reached frame {frames}"),
        delivery_check("fps", fps_probe == fps, f"{fps_probe} vs {fps}"),
        delivery_check("duration", duration is not None and abs(duration - frames / fps) <= .25,
                       f"{duration} vs {frames / fps:.3f}"),
        delivery_check("audio", bool(audio) and
                       abs(evidence["samples"] - frames * RATE // fps) <= 2048,
                       f"{audio.get('codec_name') if audio else 'none'} "
                       f"{evidence['samples']} samples"),
        delivery_check("black", not evidence["black"], json.dumps(evidence["black"][:6])),
        delivery_check("quiet", True, json.dumps(evidence["quiet"])),
        delivery_check("freeze", True, json.dumps(evidence["freeze"])),
        delivery_check("color", color["bt709"] if expect_color else True,
                       json.dumps({field: color[field] for field in DELIVERY_COLOR})),
    ]


def delivery_verdict(*, checks, master_sha256, duration, frames, fps, audio, color=None):
    """THE versioned delivery verdict: the single acceptance object for a delivered file."""
    checks = [dict(check) for check in checks]
    verdict = {
        "schema": DELIVERY_VERDICT_SCHEMA,
        "ok": bool(checks) and all(check["status"] == "PASS" for check in checks),
        "checks": checks,
        "master_sha256": master_sha256,
        "duration": duration,
        "frames": frames,
        "fps": fps,
        "audio": audio,
    }
    if color is not None:
        verdict["color"] = color
    return verdict


def _audio_verdict(evidence):
    audio = stream_of(evidence["probe"], "audio")
    if not audio:
        return {"stream": False, "samples": evidence["samples"]}
    return {"stream": True, "codec": audio.get("codec_name"), "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"), "samples": evidence["samples"]}


def verify_delivery(video, *, frames, fps=24, expect_color=True, evidence=None):
    """Probe+decode a delivered file once and return the versioned delivery verdict.

    expect_color=False selects the legacy untagged mode: the color check is skipped and
    the recorded color block states enabled=false / mode=untagged instead of demanding
    BT.709 tags, so an approved untagged master reads back through its own mode.
    """
    evidence = evidence or delivery_evidence(video, frames=frames, fps=fps)
    color = color_tags(stream_of(evidence["probe"], "video"))
    return delivery_verdict(
        checks=delivery_checks(evidence, expect_color=expect_color),
        master_sha256=evidence["sha256"], duration=evidence["duration"],
        frames=evidence["frames"], fps=evidence["fps"], audio=_audio_verdict(evidence),
        color={**color, "required": expect_color, **color_mode(expect_color)},
    )


def delivery_receipt_problems(receipt, evidence, *, legacy_ok=True):
    """Every reason a persisted delivery-receipt.json cannot be trusted against fresh evidence."""
    problems = []
    if not isinstance(receipt, dict):
        return ["delivery receipt is not a JSON object"]
    schema, recorded = receipt.get("schema"), receipt.get("verdict")
    recorded_color = recorded.get("color") if isinstance(recorded, dict) else None
    expect_color = color_required(recorded_color)
    fresh = verify_delivery(None, frames=evidence["frames"], fps=evidence["fps"],
                            expect_color=expect_color, evidence=evidence)
    if schema is None and recorded is None:
        if not legacy_ok:
            problems.append("legacy delivery receipt without a versioned verdict is not accepted")
    elif schema == DELIVERY_RECEIPT_SCHEMA and isinstance(recorded, dict):
        if recorded.get("schema") != DELIVERY_VERDICT_SCHEMA:
            problems.append("delivery verdict schema is not " + DELIVERY_VERDICT_SCHEMA)
        if recorded.get("ok") is not True:
            problems.append("recorded delivery verdict is not ok")
        for field in ("master_sha256", "frames", "fps"):
            if recorded.get(field) != fresh[field]:
                problems.append(f"delivery verdict {field} differs from the delivered master")
        recorded_checks = {check.get("id"): check.get("status")
                           for check in recorded.get("checks") or [] if isinstance(check, dict)}
        for check in fresh["checks"]:
            if recorded_checks.get(check["id"]) != check["status"]:
                problems.append(f"delivery check {check['id']} differs from the delivered master")
        if expect_color and (recorded_color or {}).get("bt709") is not True:
            problems.append("recorded delivery verdict is not BT.709 tagged")
        if isinstance(recorded_color, dict) and {"enabled", "required"} <= set(recorded_color) \
                and recorded_color["enabled"] is not recorded_color["required"]:
            problems.append("recorded delivery verdict color mode is inconsistent")
    else:
        problems.append("delivery receipt has no supported versioned verdict")
    if receipt.get("sha256") != evidence["sha256"]:
        problems.append("delivery receipt sha256 differs from the delivered master")
    if receipt.get("bytes") != evidence["bytes"]:
        problems.append("delivery receipt bytes differ from the delivered master")
    video_qc = receipt.get("video_qc")
    if not isinstance(video_qc, dict):
        problems.append("delivery receipt video_qc evidence is missing")
    else:
        for field, evidence_key in (("black_intervals_ms", "black"),
                                    ("quiet_intervals_ms", "quiet"),
                                    ("suspected_freeze_intervals_ms", "freeze")):
            if video_qc.get(field) != evidence[evidence_key]:
                problems.append("delivery receipt " + field + " differs from the delivered master")
    return problems

