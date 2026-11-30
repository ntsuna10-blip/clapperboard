"""Studio-free scheduled production runner for the approved internal sample three-shot master.

This CLI is safe to invoke from Windows Task Scheduler. It never contacts Studio,
ComfyUI, a local LLM, a paid API or the network, and it never regenerates approved
story, script, storyboard or sound artifacts. The only writes are under --out-root.

Pipeline (one run directory per immutable source manifest; the success receipt
records the seven ordered formal stages):

STORY      validate the approved work/store provenance: work_id and
           story_operation_id must agree across receipt.json,
           audio/audio-receipt.json and the optional data/assembly-report.json;
           the approved story sha256 is recorded and the formal receipts database
           is cross-checked read-only when present. Marked reused_approved.
SCRIPT     validate the approved subtitle/script artifact: its sha256 must match
           the audio receipt (and the master receipt when present), the SRT cues
           are parsed, and their timing must agree with the approved voice takes.
           Marked reused_approved.
STORYBOARD probe the approved clips (per-shot frame counts derive the 288-frame
           timeline), verify receipt.shots[].source_sha256 against the approved
           clip hashes, cross-check the optional assembly report, and record a
           storyboard digest. Marked reused_approved.
SOUND      copy the approved narration/subtitle/soundtrack files; verify their
           sha256 against the approved audio receipt (and the master receipt when
           present); verify every voice take against its approved 48 kHz recording
           and its shot window; cross-check the formal voice receipts read-only;
           validate the approved 48 kHz mono PCM16 audio contract (WAV header rate,
           header duration vs approved cue, header samples vs approved receipt)
           through production.output_sanity and fail closed on a hard mismatch.
           Marked reused_approved; no audio is synthesized.
ANIMATION  build the documented v2 plugin-stage request and re-render the three
           shots through the installed gen.npr_illustration capability-adapter in
           the isolated plugin host (existing logic). If no enabled, compatible
           NPR plugin is installed the run fails; there is deliberately no
           ComfyUI/LLaMA/core fallback. Every re-rendered clip is checked to live
           inside the stage out_dir, match its declared sha256, cover the approved
           frame count, and is compared against the approved source hash.
           Marked regenerated.
EDIT       normalize every re-rendered clip to 540x960@24fps with the approved
           shot frames (production.assemble_comfy primitives), mux the approved
           soundtrack.wav to AAC 48kHz mono, burn the approved sound-captions.srt
           through an ASS conversion plus the ass filter, and write
           master/shots-01-03.mp4 with H.264 yuv420p and faststart. The master is
           compared against the approved master hash when the approved receipt
           records one. Marked assembled.
QC         ffprobe spec/frames/fps/duration/delivery color plus a full audio+video
           decode and the approved-master comparison; decodes the delivered audio
           and validates it against the approved soundtrack contract (rate, mono,
           duration, sample count), records local-ASR recognition of the delivered
           dialogue windows as advisory-only evidence, and emits the shared
           versioned ls5-delivery-verdict/1 object with additive
           voice_output/recognition blocks (old check ids unchanged); bounded
           retries for probe/decode flake. Marked validated.
RECEIPT    receipt.json (schema ls5-scheduled-master/3) with source hashes, the
           seven ordered stage evidence blocks, the shared ls5-delivery-verdict/1
           object, the delivery color mode, the master sha256 and the
           studio_used/comfy_used/llama_used false flags. Failures write a failed
           receipt and leave no master file.

Delivery color mode (2026-12-01): LS5_DELIVERY_COLOR selects the encoder pipeline for
NEW runs. The default (unset/1) keeps the tagged BT.709 delivery; "0" runs the exact
pre-det-core argument list (no color tags) so an approved untagged master is reproduced
byte-for-byte. The mode is folded into the untagged run id (tagged runs keep the
pre-existing run id) so a run can never SKIP or overwrite a run directory produced in
the other mode. The mode is recorded in the receipt (delivery_color) and in the
delivery verdict (color.enabled/color.mode); QC skips the BT.709 tag assertion when the
mode is untagged while still requiring the full decode and the spec checks.

Audio output contract (2026-11-30): the chain reuses the approved P0 Microsoft
TTS recordings, so their WAV headers, approved cue durations and approved sample
counts are a hard contract (48 kHz mono PCM16). SOUND fails closed with failure
"audio_contract" when production.output_sanity finds a hard mismatch, instead of
reusing a mislabelled recording. QC decodes the delivered master audio and requires
the approved soundtrack's rate/mono/duration/sample contract ("qc_output_contract"),
then records local-ASR recognition of the delivered dialogue windows as ADVISORY
only: pre-approved audio can never be rejected by a weak ASR transcript. New
evidence is additive: stages.SOUND.audio_contract, stages.QC.voice_output /
stages.QC.recognition, the same voice_output/recognition fields plus one
checks[].id == "voice_output" row inside the unchanged ls5-delivery-verdict/1
object, and evidence/audio-contract.json / evidence/delivery-audio.json under the
run directory. SCRIPT_VERSION 4 invalidates runs that predate the contract.

Provenance database: the formal <data-dir>/receipts.sqlite3 is opened through a
read-only sqlite URI (mode=ro) and never written. Story tables are discovered by
a story_operation_id column (plus story_* tables carrying operation_id) and voice
receipt tables by a request/receipt text column on a voice/dialogue/take/sound
table. Rows that record a conflicting work_id or story_sha256 fail the run closed;
an absent, unrelated or empty database is recorded as evidence and the stage stays
reused_approved with the approved artifact hashes.

Idempotency: run_id is the first 16 hex characters of
sha256(source_manifest_sha256 + newline + SCRIPT_VERSION). A run directory whose
receipt validates (schema, script_version, run_id, source manifest, the seven
ordered stages, master sha) and whose master still fully decodes prints SKIP and
exits 0 without rendering. SCRIPT_VERSION is bumped whenever the recorded formal
chain changes, so earlier run directories are never silently reused.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any

# Version 4 (2026-11-30): SOUND and QC also enforce the approved audio output contract
# through production.output_sanity (48 kHz/mono/header duration/handoff sample count;
# delivered master audio vs approved soundtrack) and emit additive voice_output /
# recognition evidence in the unchanged ls5-delivery-verdict/1 object. Bumping
# SCRIPT_VERSION keeps earlier run directories (whose receipts carry no audio-contract
# evidence) from being skipped; they stay readable as pre-version-4 evidence.
SCRIPT_VERSION = "ls5-scheduled-production/4"
RECEIPT_SCHEMA = "ls5-scheduled-master/3"
SOURCE_SCHEMA = "ls5-scheduled-source/2"
CAPABILITY = "gen.npr_illustration"
TITLE = "\u6162\u4e00\u683c\u7684\u9418 \u6392\u7a0b\u7522\u7dda"
MASTER_NAME = "shots-01-03.mp4"
FPS = 24
WIDTH, HEIGHT = 540, 960
DELIVERY = {"width": WIDTH, "height": HEIGHT, "fps": FPS}
SOURCE_CLIPS = ("shot-1.mp4", "shot-2.mp4", "shot-3.mp4")
AUDIO_FILES = ("2-48k.wav", "3-48k.wav", "soundtrack.wav", "sound-captions.srt", "audio-receipt.json")
SOURCE_REQUIRED = tuple(["clips/" + name for name in SOURCE_CLIPS]
                        + ["audio/" + name for name in AUDIO_FILES]
                        + ["receipt.json"])
SOURCE_OPTIONAL = ("data/assembly-report.json", "master/receipt.json")
STAGE_ORDER = ("STORY", "SCRIPT", "STORYBOARD", "SOUND", "ANIMATION", "EDIT", "QC")
REQUIRED_STAGES = STAGE_ORDER
REUSED_APPROVED_STAGES = ("STORY", "SCRIPT", "STORYBOARD", "SOUND")
PROVENANCE_DB_NAME = "receipts.sqlite3"
DB_ROW_LIMIT = 200
DB_TIMEOUT_S = 5.0
DEFAULT_TIMEOUT_S = 1800.0
QC_RETRIES = 2
QC_RETRY_DELAY_S = 0.5
LOCK_STALE_SECONDS = 2 * 60 * 60
TOOL_TAIL_CHARS = 500
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                     r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
SRT_TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})")
STORY_SHA256_RE = re.compile(r'"story_sha256"\s*:\s*"([0-9a-fA-F]{64})"')
WORK_ID_RE = re.compile(r'"work_id"\s*:\s*"([^"]{1,200})"')
VOICE_TABLE_TOKENS = ("voice", "voai", "dialogue", "speech", "take", "sound")
VOICE_TEXT_TOKENS = ("request", "receipt", "result", "snapshot", "evidence", "payload")
# The approved P0 audio is adopted at 48 kHz; output_sanity validates the actual
# headers/handoffs and only a true contract violation fails the run closed.
AUDIO_CONTRACT_RATE = 48000
VOICE_OUTPUT_CHECK = "voice_output"
OUTPUT_CONTRACT_FAILURES = ("audio_contract", "qc_output_contract")


class ScheduledError(RuntimeError):
    """A classified failure: stable failure code, message and stage."""

    def __init__(self, failure: str, message: str, stage: str = "") -> None:
        super().__init__(message)
        self.failure = failure
        self.message = message
        self.stage = stage


def _review_video_qc():
    """Lazy import of the one delivery-verdict authority (keeps this module's import light)."""
    from production import review_video_qc
    return review_video_qc


def _output_sanity():
    """Lazy import of the shared audio output-sanity gate (generated and approved audio)."""
    from production import output_sanity
    return output_sanity


def _delivery_color() -> dict[str, Any]:
    """The delivery color mode this run records (LS5_DELIVERY_COLOR, default tagged)."""
    module = _review_video_qc()
    return module.color_mode(module.delivery_color_enabled())


# --------------------------------------------------------------------------- helpers


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tail(process: Any) -> str:
    data = getattr(process, "stderr", b"") or b""
    if isinstance(data, str):
        text = data
    else:
        text = data.decode("utf-8", "replace")
    text = text.strip()
    return text[-TOOL_TAIL_CHARS:] if text else ""


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _rate(value: Any) -> float | None:
    """Parse an ffprobe rational frame rate such as 24/1."""
    if not isinstance(value, str) or "/" not in value:
        return None
    top, bottom = value.split("/", 1)
    try:
        numerator, denominator = float(top), float(bottom)
    except ValueError:
        return None
    if denominator == 0:
        return None
    return numerator / denominator


def _hex_sha256(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _uuid_like(value: Any) -> bool:
    return isinstance(value, str) and UUID_RE.fullmatch(value) is not None


def _filter_escape(path: Path) -> str:
    """Escape an absolute Windows path for an ffmpeg filtergraph option value.

    The filtergraph parser treats a colon as an option separator, so a Windows
    drive colon must be escaped (C\\:/...); backslashes are normalised to forward
    slashes, which the pinned Windows ffmpeg accepts, so the value never needs
    fragile double-backslash escaping. Callers wrap the value in single quotes.
    """
    text = str(Path(path).resolve()).replace("\\", "/")
    return text.replace(":", "\\:").replace("'", "\\'")


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _row_text(row: Any) -> str:
    """Flatten one sqlite row into searchable text (BLOBs are skipped)."""
    parts: list[str] = []
    for value in tuple(row):
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (bytes, bytearray)):
            continue
        elif value is not None:
            parts.append(str(value))
    return "\n".join(parts)


def media_tools() -> tuple[Path, Path]:
    """Return the pinned ffmpeg/ffprobe pair, preferring the repo runtime bundle."""
    bin_dir: Path | None = None
    try:
        from media_runtime import BIN  # project-pinned runtime bundle
        bin_dir = Path(BIN)
    except (ImportError, OSError, ValueError):
        bin_dir = None
    if bin_dir is not None and (bin_dir / "ffmpeg.exe").is_file() \
            and (bin_dir / "ffprobe.exe").is_file():
        return bin_dir / "ffmpeg.exe", bin_dir / "ffprobe.exe"
    from production.auto_producer import FFMPEG_DEFAULT, FFPROBE_DEFAULT
    ffmpeg, ffprobe = Path(FFMPEG_DEFAULT), Path(FFPROBE_DEFAULT)
    if not ffmpeg.is_file() or not ffprobe.is_file():
        raise ScheduledError("media_tools_missing",
                             "ffmpeg/ffprobe are unavailable; install the pinned runtime bundle",
                             "SETUP")
    return ffmpeg, ffprobe


def _run_tool(args: list[Any], *, timeout: float, stage: str) -> subprocess.CompletedProcess:
    command = [str(argument) for argument in args]
    try:
        process = subprocess.run(command, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ScheduledError("tool_timeout",
                             f"{Path(command[0]).name} timed out after {timeout:.0f}s", stage) from exc
    except OSError as exc:
        raise ScheduledError("tool_spawn_failed",
                             f"{Path(command[0]).name} could not start: {exc}", stage) from exc
    if process.returncode != 0:
        raise ScheduledError("tool_failed",
                             f"{Path(command[0]).name} exited {process.returncode}: {_tail(process)}",
                             stage)
    return process


def _probe_media(ffprobe: Path, path: Path, *, timeout: float, stage: str) -> dict[str, Any]:
    entries = ("stream=codec_name,codec_type,width,height,pix_fmt,avg_frame_rate,r_frame_rate,"
               "nb_read_frames,sample_rate,channels,start_time,"
               "color_primaries,color_transfer,color_space,color_range"
               ":format=duration,format_name")
    process = _run_tool([ffprobe, "-v", "error", "-count_frames",
                         "-show_entries", entries, "-of", "json", path],
                        timeout=timeout, stage=stage)
    try:
        probe = json.loads(process.stdout.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ScheduledError("ffprobe_invalid_json",
                             f"ffprobe returned invalid JSON for {path}", stage) from exc
    if not isinstance(probe, dict):
        raise ScheduledError("ffprobe_invalid_json", f"ffprobe returned no object for {path}", stage)
    return probe


def _video_stream(probe: dict[str, Any]) -> dict[str, Any] | None:
    streams = probe.get("streams")
    if not isinstance(streams, list):
        return None
    for stream in streams:
        if isinstance(stream, dict) and stream.get("codec_type") == "video":
            return stream
    return None


def _audio_stream(probe: dict[str, Any]) -> dict[str, Any] | None:
    streams = probe.get("streams")
    if not isinstance(streams, list):
        return None
    for stream in streams:
        if isinstance(stream, dict) and stream.get("codec_type") == "audio":
            return stream
    return None


def _probe_summary(probe: dict[str, Any]) -> dict[str, Any]:
    keys = ("codec_name", "codec_type", "width", "height", "pix_fmt", "avg_frame_rate",
            "r_frame_rate", "nb_read_frames", "sample_rate", "channels", "start_time",
            "color_primaries", "color_transfer", "color_space", "color_range")
    streams = []
    color_keys = ("color_primaries", "color_transfer", "color_space", "color_range")
    for stream in probe.get("streams") or []:
        if isinstance(stream, dict):
            entry = {key: stream[key] for key in keys if key in stream}
            if stream.get("codec_type") == "video":
                # Record the probed delivery color explicitly, including the untagged
                # (None) case, so the receipt shows which mode produced the master.
                for key in color_keys:
                    entry.setdefault(key, None)
            streams.append(entry)
    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    return {"streams": streams,
            "format": {key: fmt[key] for key in ("duration", "format_name") if key in fmt}}


class RunLog:
    """Append-only run log: stdout plus run_dir/logs.txt."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: Any = None

    def __enter__(self) -> "RunLog":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a", encoding="utf-8", newline="\n")
        return self

    def write(self, message: str) -> None:
        line = f"{_now_iso()} {message}"
        print(line, flush=True)
        self._handle.write(line + "\n")
        self._handle.flush()

    def __exit__(self, *exc_info: Any) -> None:
        self._handle.close()


class RunContext:
    """Per-run state shared by the stages."""

    def __init__(self, *, data_dir: Path, source_dir: Path, out_root: Path, run_dir: Path,
                 manifest: dict[str, Any], timeout_s: float, log: RunLog) -> None:
        self.data_dir = data_dir
        self.source_dir = source_dir
        self.out_root = out_root
        self.run_dir = run_dir
        self.manifest = manifest
        self.run_id = manifest["run_id"]
        self.delivery_color = manifest.get("delivery_color") or _delivery_color()
        self.timeout_s = float(timeout_s)
        self.logger = log
        self.started_at = _now_iso()
        self._deadline = time.monotonic() + self.timeout_s
        self.stage = "SOURCE"
        self.shots: list[dict[str, int]] = []
        self.approved_source_sha256: dict[int, str] = {}
        self.master_path: Path | None = None
        self.stage_results: dict[str, Any] = {}
        self.root_receipt: dict[str, Any] | None = None
        self.audio_receipt: dict[str, Any] | None = None
        self.assembly_report: dict[str, Any] | None = None
        self.approved_master_receipt: dict[str, Any] | None = None
        # Approved dialogue cues (time window + primary subtitle line) for the
        # audio-contract duration check and the advisory recognition comparison.
        self.audio_cues: list[dict[str, Any]] = []

    @property
    def total_frames(self) -> int:
        return self.shots[-1]["end_frame"] if self.shots else 0

    @property
    def delivery_color_enabled(self) -> bool:
        return bool(self.delivery_color.get("enabled"))

    def log(self, message: str) -> None:
        self.logger.write(message)

    def remaining(self, limit: float, stage: str | None = None) -> float:
        left = min(float(limit), self._deadline - time.monotonic())
        if left <= 1.0:
            raise ScheduledError("timeout",
                                 f"the {self.timeout_s:.0f}s run budget is exhausted",
                                 stage or self.stage)
        return left


# ------------------------------------------------------------------ source manifest


def build_source_manifest(source_dir: Path) -> dict[str, Any]:
    """Hash the approved source inputs and derive the deterministic run id.

    Missing required inputs are recorded rather than raised so the caller can still
    write a bounded failure receipt in a deterministic run directory.
    """
    source_dir = Path(source_dir)
    files: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for relative in SOURCE_REQUIRED:
        path = source_dir / relative
        if path.is_file():
            files[relative] = {"sha256": _sha256_file(path), "bytes": path.stat().st_size}
        else:
            files[relative] = {"sha256": None, "bytes": None}
            missing.append(relative)
    for relative in SOURCE_OPTIONAL:
        path = source_dir / relative
        if path.is_file():
            files[relative] = {"sha256": _sha256_file(path), "bytes": path.stat().st_size}
    canonical = json.dumps({relative: files[relative]["sha256"] for relative in sorted(files)},
                           sort_keys=True, separators=(",", ":"))
    manifest_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    # A tagged run keeps the pre-existing run id; only the untagged reproduction mode
    # gets a distinct id so it can never SKIP or overwrite a tagged run directory.
    color = _delivery_color()
    identity = f"{manifest_sha256}\n{SCRIPT_VERSION}" + (
        "" if color["enabled"] else "\n" + color["mode"])
    run_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return {"schema": SOURCE_SCHEMA, "script_version": SCRIPT_VERSION, "run_id": run_id,
            "manifest_sha256": manifest_sha256, "missing": missing, "files": files,
            "delivery_color": color, "dir": str(source_dir)}


# ------------------------------------------------------------------ receipt checks


def receipt_problems(receipt: Any, *, run_id: str | None = None,
                     source_manifest_sha256: str | None = None,
                     master_path: Path | None = None,
                     delivery_color: dict[str, Any] | None = None) -> list[str]:
    """Return every structural problem that makes a success receipt unusable.

    Used by the idempotent skip path and by tests that must reject malformed or
    incomplete receipts. An empty list means the receipt can be trusted, and when
    master_path is supplied that file exists and its bytes match the receipt.
    """
    problems: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    require(isinstance(receipt, dict), "receipt must be a JSON object")
    if not isinstance(receipt, dict):
        return problems
    require(receipt.get("schema") == RECEIPT_SCHEMA, f"schema must be {RECEIPT_SCHEMA}")
    require(receipt.get("status") == "ok", "status must be ok")
    require(receipt.get("script_version") == SCRIPT_VERSION,
            f"script_version must be {SCRIPT_VERSION}")
    if run_id is not None:
        require(receipt.get("run_id") == run_id, "run_id does not match the source manifest")
    for flag in ("studio_used", "comfy_used", "llama_used"):
        require(receipt.get(flag) is False, f"{flag} must be false")

    stages = receipt.get("stages")
    require(isinstance(stages, dict), "stages must be an object")
    stages = stages if isinstance(stages, dict) else {}
    require(list(stages) == list(STAGE_ORDER),
            "stages must be exactly " + ", ".join(STAGE_ORDER) + " in that order")
    for name in STAGE_ORDER:
        require(isinstance(stages.get(name), dict) and bool(stages.get(name)),
                f"stages.{name} is missing")

    chain = receipt.get("chain")
    require(isinstance(chain, dict), "chain must be an object")
    if isinstance(chain, dict):
        require(chain.get("order") == list(STAGE_ORDER),
                "chain.order must list the seven formal stages in order")
        require(chain.get("reused_approved") == list(REUSED_APPROVED_STAGES),
                "chain.reused_approved must list the four reused approved stages")

    story = stages.get("STORY") if isinstance(stages.get("STORY"), dict) else {}
    require(story.get("mode") == "reused_approved", "stages.STORY.mode must be reused_approved")
    require(story.get("regenerated") is False, "stages.STORY.regenerated must be false")
    require(isinstance(story.get("work_id"), str) and bool(story["work_id"].strip()),
            "stages.STORY.work_id is missing")
    require(_uuid_like(story.get("story_operation_id")),
            "stages.STORY.story_operation_id must be a UUID")
    require(_hex_sha256(story.get("story_sha256")), "stages.STORY.story_sha256 is invalid")
    require(isinstance(story.get("db_cross_check"), dict),
            "stages.STORY.db_cross_check evidence is missing")

    script = stages.get("SCRIPT") if isinstance(stages.get("SCRIPT"), dict) else {}
    require(script.get("mode") == "reused_approved", "stages.SCRIPT.mode must be reused_approved")
    require(script.get("regenerated") is False, "stages.SCRIPT.regenerated must be false")
    require(_hex_sha256(script.get("script_sha256")), "stages.SCRIPT.script_sha256 is invalid")
    require(isinstance(script.get("cues"), int) and not isinstance(script.get("cues"), bool)
            and script["cues"] > 0, "stages.SCRIPT.cues must be a positive integer")

    storyboard = stages.get("STORYBOARD") if isinstance(stages.get("STORYBOARD"), dict) else {}
    require(storyboard.get("mode") == "reused_approved",
            "stages.STORYBOARD.mode must be reused_approved")
    require(storyboard.get("regenerated") is False,
            "stages.STORYBOARD.regenerated must be false")
    require(_hex_sha256(storyboard.get("storyboard_sha256")),
            "stages.STORYBOARD.storyboard_sha256 is invalid")
    board_shots = storyboard.get("shots")
    require(isinstance(board_shots, list) and len(board_shots) == len(SOURCE_CLIPS),
            "stages.STORYBOARD.shots must list the three approved shots")
    if isinstance(board_shots, list):
        covered = []
        for entry in board_shots:
            require(isinstance(entry, dict) and _hex_sha256(entry.get("source_sha256")),
                    "stages.STORYBOARD.shots entries need a source_sha256")
            if isinstance(entry, dict):
                covered.append(entry.get("shot"))
                require(isinstance(entry.get("frames"), int) and entry.get("frames", 0) > 0,
                        "stages.STORYBOARD.shots entries need a positive frame count")
        require(sorted(shot for shot in covered if isinstance(shot, int)) == [1, 2, 3],
                "stages.STORYBOARD.shots must cover shots 1..3")

    sound = stages.get("SOUND") if isinstance(stages.get("SOUND"), dict) else {}
    require(sound.get("mode") == "reused_approved", "stages.SOUND.mode must be reused_approved")
    require(sound.get("regenerated") is False, "stages.SOUND.regenerated must be false")
    require(sound.get("voice_regenerated") is False, "stages.SOUND.voice_regenerated must be false")
    sound_files = sound.get("files")
    require(isinstance(sound_files, dict), "stages.SOUND.files must be an object")
    if isinstance(sound_files, dict):
        for name in AUDIO_FILES:
            entry = sound_files.get(name)
            require(isinstance(entry, dict) and _hex_sha256(entry.get("sha256")),
                    f"stages.SOUND.files.{name} is missing a sha256")
    voice_takes = sound.get("voice_takes")
    require(isinstance(voice_takes, list) and bool(voice_takes),
            "stages.SOUND.voice_takes must list the approved voice takes")
    if isinstance(voice_takes, list):
        for entry in voice_takes:
            require(isinstance(entry, dict) and _hex_sha256(entry.get("sha256")),
                    "stages.SOUND.voice_takes entries need a sha256")

    animation = stages.get("ANIMATION") if isinstance(stages.get("ANIMATION"), dict) else {}
    require(animation.get("mode") == "regenerated", "stages.ANIMATION.mode must be regenerated")
    require(isinstance(animation.get("plugin"), str) and bool(animation["plugin"].strip()),
            "stages.ANIMATION.plugin is missing")
    clips = animation.get("clips")
    require(isinstance(clips, list) and len(clips) == len(SOURCE_CLIPS),
            "stages.ANIMATION.clips must list the three rendered clips")
    if isinstance(clips, list):
        covered = []
        for clip in clips:
            require(isinstance(clip, dict) and _hex_sha256(clip.get("sha256")),
                    "stages.ANIMATION.clips entries need a sha256")
            if isinstance(clip, dict):
                covered.append(clip.get("shot"))
        require(sorted(shot for shot in covered if isinstance(shot, int)) == [1, 2, 3],
                "stages.ANIMATION.clips must cover shots 1..3")

    edit = stages.get("EDIT") if isinstance(stages.get("EDIT"), dict) else {}
    require(edit.get("mode") == "assembled", "stages.EDIT.mode must be assembled")
    require(isinstance(edit.get("bytes"), int) and edit.get("bytes", 0) > 0,
            "stages.EDIT.bytes must be a positive integer")
    require(isinstance(edit.get("master_stage"), str), "stages.EDIT.master_stage is missing")

    qc = stages.get("QC") if isinstance(stages.get("QC"), dict) else {}
    require(qc.get("mode") == "validated", "stages.QC.mode must be validated")
    require(qc.get("full_decode") == "passed", "stages.QC.full_decode must be passed")
    require(isinstance(qc.get("ffprobe"), dict), "stages.QC.ffprobe summary is missing")
    voice_output = qc.get("voice_output")
    require(isinstance(voice_output, dict), "stages.QC.voice_output is missing")
    if isinstance(voice_output, dict):
        require(voice_output.get("ok") is True, "stages.QC.voice_output.ok must be true")
        require(voice_output.get("mode") == "pre_approved",
                "stages.QC.voice_output.mode must be pre_approved")
        require(not voice_output.get("hard_failures"),
                "stages.QC.voice_output must record no hard failures")
    recognition = qc.get("recognition")
    require(isinstance(recognition, dict), "stages.QC.recognition is missing")
    if isinstance(recognition, dict):
        require(recognition.get("mode") == "advisory",
                "stages.QC.recognition.mode must be advisory for pre-approved audio")

    master = receipt.get("master")
    require(isinstance(master, dict), "master must be an object")
    if isinstance(master, dict):
        require(_hex_sha256(master.get("sha256")), "master.sha256 is invalid")
        require(isinstance(master.get("bytes"), int) and master.get("bytes", 0) > 0,
                "master.bytes is invalid")
        if master_path is not None:
            expected = Path(master_path)
            recorded = master.get("path")
            try:
                same = isinstance(recorded, str) and Path(recorded).resolve() == expected.resolve()
            except (OSError, ValueError):
                same = False
            require(same, "master.path does not match the run master path")
            if expected.is_file():
                require(_sha256_file(expected) == master.get("sha256"),
                        "master file bytes disagree with the receipt sha256")
            else:
                require(False, "master file is missing")

    module = _review_video_qc()
    verdict = receipt.get("delivery_verdict")
    require(isinstance(verdict, dict), "delivery_verdict is missing")
    if isinstance(verdict, dict):
        require(verdict.get("schema") == module.DELIVERY_VERDICT_SCHEMA,
                "delivery_verdict.schema must be " + module.DELIVERY_VERDICT_SCHEMA)
        require(verdict.get("ok") is True, "delivery_verdict.ok must be true")
        require(_hex_sha256(verdict.get("master_sha256")),
                "delivery_verdict.master_sha256 is invalid")
        if isinstance(master, dict):
            require(verdict.get("master_sha256") == master.get("sha256"),
                    "delivery_verdict.master_sha256 must match master.sha256")
        require(type(verdict.get("frames")) is int and verdict.get("frames") > 0,
                "delivery_verdict.frames is invalid")
        require(verdict.get("fps") == FPS, f"delivery_verdict.fps must be {FPS}")
        require(isinstance(verdict.get("audio"), dict), "delivery_verdict.audio is missing")
        checks = verdict.get("checks")
        require(isinstance(checks, list) and bool(checks) and all(
            isinstance(check, dict) and check.get("status") == "PASS" for check in checks),
            "delivery_verdict.checks must all pass")
        check_ids = [check.get("id") for check in checks] if isinstance(checks, list) else []
        for legacy_id in ("probe", "duration", "audio", "full_decode", "color"):
            require(legacy_id in check_ids,
                    "delivery_verdict.checks must keep the legacy check ids")
        require(VOICE_OUTPUT_CHECK in check_ids,
                "delivery_verdict.checks must append the additive voice_output check")
        recorded_output = verdict.get("voice_output")
        require(isinstance(recorded_output, dict),
                "delivery_verdict.voice_output is missing")
        if isinstance(recorded_output, dict):
            require(recorded_output.get("ok") is True,
                    "delivery_verdict.voice_output.ok must be true")
            require(not recorded_output.get("hard_failures"),
                    "delivery_verdict.voice_output must record no hard failures")
            if isinstance(voice_output, dict):
                require(recorded_output == voice_output,
                        "delivery_verdict.voice_output must match stages.QC.voice_output")
        require(isinstance(verdict.get("recognition"), dict),
                "delivery_verdict.recognition is missing")
        verdict_color = verdict.get("color")
        require(isinstance(verdict_color, dict), "delivery_verdict.color is missing")
        if isinstance(verdict_color, dict):
            required = module.color_required(verdict_color)
            if required:
                require(verdict_color.get("bt709") is True,
                        "delivery_verdict.color must be BT.709 tagged")
            recorded_mode = receipt.get("delivery_color")
            if isinstance(recorded_mode, dict) and "enabled" in recorded_mode:
                require(recorded_mode.get("enabled") is required,
                        "delivery_color.enabled disagrees with delivery_verdict.color")
            if delivery_color is not None:
                require(required is bool(delivery_color.get("enabled")),
                        "delivery_verdict.color mode differs from the run delivery color mode")

    source = receipt.get("source")
    require(isinstance(source, dict) and isinstance(source.get("manifest_sha256"), str),
            "source.manifest_sha256 is missing")
    if source_manifest_sha256 is not None and isinstance(source, dict):
        require(source.get("manifest_sha256") == source_manifest_sha256,
                "source manifest changed since this receipt was written")
    return problems


# ------------------------------------------------------------- provenance database


def _open_provenance_db(data_dir: Path, *, stage: str) -> tuple[sqlite3.Connection | None,
                                                              dict[str, Any]]:
    """Open the formal receipts database read-only, or record why that is impossible."""
    path = Path(data_dir) / PROVENANCE_DB_NAME
    evidence: dict[str, Any] = {"path": str(path), "read_only": True, "uri_mode": "ro"}
    try:
        stat = path.stat()
    except OSError:
        evidence["status"] = "absent"
        return None, evidence
    if not path.is_file():
        evidence["status"] = "absent"
        return None, evidence
    evidence["size_bytes"] = stat.st_size
    evidence["mtime_ns"] = stat.st_mtime_ns
    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True,
                                     timeout=DB_TIMEOUT_S)
        connection.row_factory = sqlite3.Row
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except (sqlite3.Error, OSError) as exc:
        evidence["status"] = "unavailable"
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        raise ScheduledError("provenance_db_unavailable",
                             f"cannot read {path} through a read-only sqlite URI: "
                             f"{evidence['error']}", stage) from exc
    evidence["status"] = "opened"
    return connection, evidence


def _discover_tables(connection: sqlite3.Connection) -> dict[str, list[str]]:
    tables: dict[str, list[str]] = {}
    for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        name = str(row[0])
        try:
            columns = [str(item[1]) for item in
                       connection.execute(f"PRAGMA table_info({_quote_identifier(name)})")]
        except sqlite3.Error:
            continue
        tables[name] = columns
    return tables


def _story_tables(tables: dict[str, list[str]]) -> list[str]:
    selected: list[str] = []
    for name, columns in sorted(tables.items()):
        lowered = {column.lower() for column in columns}
        if "story_operation_id" in lowered:
            selected.append(name)
        elif name.lower().startswith("story_") and "operation_id" in lowered:
            selected.append(name)
    return selected


def _voice_tables(tables: dict[str, list[str]]) -> list[tuple[str, list[str]]]:
    selected: list[tuple[str, list[str]]] = []
    for name, columns in sorted(tables.items()):
        if name.lower().startswith("story_"):
            continue  # story tables are the STORY stage's evidence, not voice receipts
        if not any(token in name.lower() for token in VOICE_TABLE_TOKENS):
            continue
        text_columns = [column for column in columns
                        if any(token in column.lower() for token in VOICE_TEXT_TOKENS)]
        if text_columns:
            selected.append((name, text_columns))
    return selected


def _conflicts(recorded_hashes: list[str], recorded_work_ids: list[str], *,
               work_id: str, story_sha256: str) -> list[str]:
    problems: list[str] = []
    for value in sorted(set(recorded_hashes)):
        if value.lower() != story_sha256:
            problems.append(f"story_sha256={value}")
    for value in sorted(set(recorded_work_ids)):
        if value != work_id:
            problems.append(f"work_id={value}")
    return problems


def _story_db_cross_check(data_dir: Path, *, story_operation_id: str, work_id: str,
                          story_sha256: str, stage: str) -> dict[str, Any]:
    connection, evidence = _open_provenance_db(data_dir, stage=stage)
    if connection is None:
        return evidence
    try:
        try:
            tables = _discover_tables(connection)
        except sqlite3.Error as exc:
            raise ScheduledError("provenance_db_unavailable",
                                 f"cannot discover tables in {evidence['path']}: "
                                 f"{type(exc).__name__}: {exc}", stage) from exc
        selected = _story_tables(tables)
        evidence["discovered_tables"] = selected
        evidence["tables"] = {}
        evidence["rows"] = 0
        recorded_hashes: list[str] = []
        recorded_work_ids: list[str] = []
        for table in selected:
            columns = tables[table]
            lowered = {column.lower(): column for column in columns}
            clauses: list[str] = []
            params: list[Any] = []
            if "story_operation_id" in lowered:
                column = _quote_identifier(lowered["story_operation_id"])
                clauses.append(f"CAST({column} AS TEXT) = ?")
                params.append(story_operation_id)
            if "operation_id" in lowered:
                column = _quote_identifier(lowered["operation_id"])
                clauses.append(f"CAST({column} AS TEXT) = ?")
                params.append(story_operation_id)
            if not clauses:
                evidence["tables"][table] = 0
                continue
            try:
                rows = connection.execute(
                    f"SELECT * FROM {_quote_identifier(table)} WHERE "
                    + " OR ".join(clauses) + " LIMIT ?",
                    (*params, DB_ROW_LIMIT)).fetchall()
            except sqlite3.Error as exc:
                evidence["tables"][table] = {"error": f"{type(exc).__name__}: {exc}"}
                continue
            evidence["tables"][table] = len(rows)
            evidence["rows"] += len(rows)
            for row in rows:
                text = _row_text(row)
                recorded_hashes.extend(STORY_SHA256_RE.findall(text))
                recorded_work_ids.extend(WORK_ID_RE.findall(text))
        evidence["story_sha256_recorded"] = sorted({value.lower() for value in recorded_hashes})
        evidence["work_id_recorded"] = sorted(set(recorded_work_ids))
        conflicts = _conflicts(recorded_hashes, recorded_work_ids,
                               work_id=work_id, story_sha256=story_sha256)
        if conflicts:
            evidence["status"] = "conflict"
            evidence["conflicts"] = conflicts[:10]
            raise ScheduledError(
                "provenance_conflict",
                "the formal receipts database contradicts the approved provenance for "
                f"story_operation_id {story_operation_id}: {', '.join(conflicts[:3])} "
                f"(approved work_id {work_id}, story_sha256 {story_sha256})", stage)
        if not selected:
            evidence["status"] = "tables_not_found"
        elif evidence["rows"]:
            evidence["status"] = "matched"
        else:
            evidence["status"] = "no_matching_rows"
        return evidence
    finally:
        connection.close()


def _voice_db_cross_check(data_dir: Path, *, work_id: str, story_operation_id: str,
                          story_sha256: str, stage: str) -> dict[str, Any]:
    connection, evidence = _open_provenance_db(data_dir, stage=stage)
    if connection is None:
        return evidence
    try:
        try:
            tables = _discover_tables(connection)
        except sqlite3.Error as exc:
            raise ScheduledError("provenance_db_unavailable",
                                 f"cannot discover tables in {evidence['path']}: "
                                 f"{type(exc).__name__}: {exc}", stage) from exc
        selected = _voice_tables(tables)
        evidence["discovered_tables"] = [name for name, _columns in selected]
        evidence["tables"] = {}
        evidence["rows"] = 0
        recorded_hashes: list[str] = []
        recorded_work_ids: list[str] = []
        needles = (work_id, story_operation_id, story_sha256)
        for table, text_columns in selected:
            clauses: list[str] = []
            params: list[Any] = []
            for column in text_columns:
                for needle in needles:
                    clauses.append(f"CAST({_quote_identifier(column)} AS TEXT) LIKE ?")
                    params.append(f"%{needle}%")
            try:
                rows = connection.execute(
                    f"SELECT * FROM {_quote_identifier(table)} WHERE "
                    + " OR ".join(clauses) + " LIMIT ?",
                    (*params, DB_ROW_LIMIT)).fetchall()
            except sqlite3.Error as exc:
                evidence["tables"][table] = {"error": f"{type(exc).__name__}: {exc}"}
                continue
            evidence["tables"][table] = len(rows)
            evidence["rows"] += len(rows)
            for row in rows:
                text = _row_text(row)
                recorded_hashes.extend(STORY_SHA256_RE.findall(text))
                recorded_work_ids.extend(WORK_ID_RE.findall(text))
        evidence["story_sha256_recorded"] = sorted({value.lower() for value in recorded_hashes})
        evidence["work_id_recorded"] = sorted(set(recorded_work_ids))
        conflicts = _conflicts(recorded_hashes, recorded_work_ids,
                               work_id=work_id, story_sha256=story_sha256)
        if conflicts:
            evidence["status"] = "conflict"
            evidence["conflicts"] = conflicts[:10]
            raise ScheduledError(
                "provenance_conflict",
                "the formal voice receipts contradict the approved provenance: "
                + ", ".join(conflicts[:3]) + f" (approved work_id {work_id}, "
                f"story_sha256 {story_sha256})", stage)
        if not selected:
            evidence["status"] = "tables_not_found"
        elif evidence["rows"]:
            evidence["status"] = "matched"
        else:
            evidence["status"] = "no_matching_rows"
        return evidence
    finally:
        connection.close()


# --------------------------------------------------------------- approved artifacts


def _read_json_object(path: Path, *, label: str, stage: str) -> dict[str, Any]:
    try:
        value = _read_json(path)
    except FileNotFoundError as exc:
        raise ScheduledError("source_missing",
                             f"approved provenance file is missing: {label}", stage) from exc
    except (OSError, ValueError) as exc:
        raise ScheduledError("source_invalid",
                             f"{label} cannot be read as JSON: {type(exc).__name__}: {exc}",
                             stage) from exc
    if not isinstance(value, dict):
        raise ScheduledError("source_invalid", f"{label} must be a JSON object", stage)
    return value


def _optional_json_object(path: Path, *, label: str, stage: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    return _read_json_object(path, label=label, stage=stage)


def _load_approved_provenance(ctx: RunContext) -> None:
    ctx.root_receipt = _read_json_object(ctx.source_dir / "receipt.json",
                                         label="receipt.json", stage="STORY")
    ctx.audio_receipt = _read_json_object(ctx.source_dir / "audio" / "audio-receipt.json",
                                          label="audio/audio-receipt.json", stage="STORY")
    ctx.assembly_report = _optional_json_object(ctx.source_dir / "data" / "assembly-report.json",
                                                label="data/assembly-report.json", stage="STORY")
    ctx.approved_master_receipt = _optional_json_object(
        ctx.source_dir / "master" / "receipt.json", label="master/receipt.json", stage="STORY")


def _require_sha256(value: Any, *, label: str, stage: str) -> str:
    if not _hex_sha256(value):
        raise ScheduledError("provenance_invalid",
                             f"{label} must be a lowercase sha256", stage)
    return value


def _require_integer(value: Any, *, label: str, stage: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ScheduledError("provenance_invalid",
                             f"{label} must be an integer >= {minimum}", stage)
    return value


def _require_object(value: Any, *, label: str, stage: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScheduledError("provenance_invalid", f"{label} must be a JSON object", stage)
    return value


def _artifact_hashes(ctx: RunContext, relatives: tuple[str, ...]) -> dict[str, str]:
    recorded: dict[str, str] = {}
    files = ctx.manifest.get("files") or {}
    for relative in relatives:
        entry = files.get(relative)
        if isinstance(entry, dict) and _hex_sha256(entry.get("sha256")):
            recorded[relative] = entry["sha256"]
    return recorded


def _approved_master_sha256(ctx: RunContext) -> str | None:
    if ctx.root_receipt is not None:
        candidate = ctx.root_receipt.get("video_sha256")
        if _hex_sha256(candidate):
            return candidate
    if ctx.approved_master_receipt is not None:
        files = ctx.approved_master_receipt.get("files")
        if isinstance(files, dict):
            candidate = files.get(MASTER_NAME)
            if _hex_sha256(candidate):
                return candidate
    return None


def _srt_milliseconds(value: str) -> int | None:
    match = SRT_TIME_RE.search(value.strip())
    if match is None:
        return None
    hours, minutes, seconds, millis = (int(part) for part in match.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def _parse_srt(data: bytes) -> list[dict[str, Any]]:
    text = data.decode("utf-8-sig", "replace")
    cues: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip()):
        lines = [line.strip() for line in block.splitlines()]
        if not lines:
            continue
        timing_index = next((index for index, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        start_text, end_text = lines[timing_index].split("-->", 1)
        start = _srt_milliseconds(start_text)
        end = _srt_milliseconds(end_text)
        if start is None or end is None or start >= end:
            raise ScheduledError("provenance_invalid",
                                 "approved subtitles contain an invalid cue: "
                                 f"{lines[timing_index]!r}", "SCRIPT")
        cue_text = "\n".join(line for line in lines[timing_index + 1:] if line)
        if not cue_text:
            raise ScheduledError("provenance_invalid",
                                 f"approved subtitle cue {len(cues) + 1} has no text", "SCRIPT")
        cues.append({"start_ms": start, "end_ms": end, "text": cue_text})
    return cues


# ---------------------------------------------------------------- audio contract


def _approved_audio_descriptors(ctx: RunContext) -> tuple[list[dict[str, Any]],
                                                          dict[str, Any]]:
    """The reused approved takes/soundtrack as approved-audio contract inputs."""
    audio = ctx.audio_receipt or {}
    dialogue = [take for take in audio.get("dialogue") or []
                if isinstance(take, dict)]
    cues = ctx.audio_cues
    takes: list[dict[str, Any]] = []
    for index, take in enumerate(dialogue, 1):
        cue = cues[index - 1] if index <= len(cues) else {}
        takes.append({
            "index": index, "shot": take.get("shot"),
            "wav": str(ctx.run_dir / "audio" / f"{take.get('shot')}-48k.wav"),
            "expected_ms": (int(take["end_ms"]) - int(take["start_ms"])
                            if isinstance(take.get("start_ms"), int)
                            and isinstance(take.get("end_ms"), int) else None),
            "declared_samples": take.get("samples"),
            "text": cue.get("text") or "",
        })
    return takes, {"wav": str(ctx.run_dir / "audio" / "soundtrack.wav")}


def _approved_audio_contract(ctx: RunContext, *,
                             master_audio: dict[str, Any] | None = None,
                             delivered: list[dict[str, Any]] | None = None,
                             transcriber: Any = None,
                             asr_skip_reason: str | None = None) -> dict[str, Any]:
    """Run the shared output-sanity gate over the approved/delivered audio."""
    module = _output_sanity()
    takes, soundtrack = _approved_audio_descriptors(ctx)
    return module.evaluate_pre_approved_audio(
        takes=takes, soundtrack=soundtrack, master_audio=master_audio,
        delivered=delivered, contract_rate=AUDIO_CONTRACT_RATE,
        transcriber=transcriber, asr_skip_reason=asr_skip_reason)


def _voice_output_detail(summary: dict[str, Any]) -> str:
    """One bounded checks[].detail line for the additive voice_output check."""
    takes = summary.get("takes") or []
    rates = sorted({row.get("header_rate") for row in takes if row.get("header_rate")})
    master = summary.get("master_audio") or {}
    recognition = summary.get("recognition") or {}
    parts = [f"{len(takes)} approved take(s) rate=" + (
        "/".join(str(rate) for rate in rates) if rates else "n/a"),
        f"master audio {master.get('duration_ms')}ms {master.get('sample_rate')}Hz/"
        f"{master.get('channels')}ch",
        f"recognition {recognition.get('status')} ({recognition.get('mode')})"]
    if summary.get("advisories"):
        parts.append("advisory " + ", ".join(summary["advisories"]))
    return "; ".join(parts)[:400]


def _decode_master_audio(ffmpeg: Path, master: Path, target: Path, *,
                         timeout: float, stage: str = "QC") -> dict[str, Any] | None:
    """Decode the delivered master audio to PCM and return its WAV header."""
    target.parent.mkdir(parents=True, exist_ok=True)
    _run_tool([ffmpeg, "-v", "error", "-nostdin", "-y", "-i", master,
               "-map", "0:a:0", "-c:a", "pcm_s16le", "-f", "wav", target],
              timeout=timeout, stage=stage)
    return _output_sanity().read_wav_header(target)


def _cut_dialogue_windows(ffmpeg: Path, audio: Path, cues: list[dict[str, Any]],
                          out_dir: Path, *, timeout: float,
                          stage: str = "QC") -> list[dict[str, Any]]:
    """Cut the delivered dialogue windows so recognition runs on the generated mix."""
    records: list[dict[str, Any]] = []
    for position, cue in enumerate(cues, 1):
        start_ms, end_ms = int(cue["start_ms"]), int(cue["end_ms"])
        target = out_dir / f"qc-dialogue-{position:02d}.wav"
        _run_tool([ffmpeg, "-v", "error", "-nostdin", "-y",
                   "-ss", f"{start_ms / 1000:.3f}", "-t", f"{(end_ms - start_ms) / 1000:.3f}",
                   "-i", audio, "-c:a", "pcm_s16le", "-f", "wav", target],
                  timeout=timeout, stage=stage)
        records.append({"index": position, "shot": cue.get("shot"),
                        "wav": str(target), "text": cue.get("text") or "",
                        "status": "measured"})
    return records


# ----------------------------------------------------------------------- run stages


def _bind_assembler() -> Any:
    """Return production.assemble_comfy pinned to the resolved ffmpeg bin directory."""
    from production import assemble_comfy
    ffmpeg, _ffprobe = media_tools()
    assemble_comfy.BIN = ffmpeg.parent
    return assemble_comfy


def story_stage(ctx: RunContext) -> dict[str, Any]:
    """Validate and record the approved story/work provenance (never regenerated)."""
    _load_approved_provenance(ctx)
    root = ctx.root_receipt
    audio = ctx.audio_receipt
    assert root is not None and audio is not None
    checks: list[dict[str, Any]] = []

    def require_check(label: str, condition: bool, *,
                      expected: Any = None, actual: Any = None) -> None:
        entry: dict[str, Any] = {"check": label, "ok": bool(condition)}
        if expected is not None:
            entry["expected"] = expected
        if actual is not None:
            entry["actual"] = actual
        checks.append(entry)
        if not condition:
            raise ScheduledError("provenance_mismatch",
                                 f"approved provenance conflict: {label}", "STORY")

    work_id = root.get("work_id")
    if not isinstance(work_id, str) or not work_id.strip():
        raise ScheduledError("provenance_invalid", "receipt.json has no work_id", "STORY")
    story_operation_id = root.get("story_operation_id")
    if not _uuid_like(story_operation_id):
        raise ScheduledError("provenance_invalid",
                             "receipt.json story_operation_id is not a UUID", "STORY")
    require_check("receipt.work_id == audio-receipt.work_id",
                  audio.get("work_id") == work_id,
                  expected=work_id, actual=audio.get("work_id"))
    require_check("receipt.story_operation_id == audio-receipt.story_operation_id",
                  audio.get("story_operation_id") == story_operation_id,
                  expected=story_operation_id, actual=audio.get("story_operation_id"))
    story_sha256 = _require_sha256(audio.get("story_sha256"),
                                   label="audio-receipt.story_sha256", stage="STORY")
    if ctx.assembly_report is not None:
        report = ctx.assembly_report
        require_check("assembly-report.work_id == receipt.work_id",
                      report.get("work_id") == work_id,
                      expected=work_id, actual=report.get("work_id"))
        require_check("assembly-report.story_operation_id == receipt.story_operation_id",
                      report.get("story_operation_id") == story_operation_id,
                      expected=story_operation_id,
                      actual=report.get("story_operation_id"))
        require_check("assembly-report.story_sha256 == audio-receipt.story_sha256",
                      report.get("story_sha256") == story_sha256,
                      expected=story_sha256, actual=report.get("story_sha256"))
    frames = _require_integer(audio.get("frames"), label="audio-receipt.frames",
                              stage="STORY", minimum=1)
    for field in ("video_sha256", "audio_sha256", "subtitles_sha256"):
        value = root.get(field)
        if value is not None:
            _require_sha256(value, label=f"receipt.json {field}", stage="STORY")
    if ctx.approved_master_receipt is not None:
        master_receipt = ctx.approved_master_receipt
        binding = master_receipt.get("binding")
        if binding is not None:
            _require_sha256(binding, label="master/receipt.json binding", stage="STORY")
        master_files = master_receipt.get("files")
        if not isinstance(master_files, dict):
            raise ScheduledError("provenance_invalid",
                                 "master/receipt.json has no files map", "STORY")
        recorded_master = master_files.get(MASTER_NAME)
        if recorded_master is not None:
            recorded_master = _require_sha256(
                recorded_master, label=f"master/receipt.json files.{MASTER_NAME}",
                stage="STORY")
            root_video = root.get("video_sha256")
            if root_video is not None:
                require_check("receipt.video_sha256 == master/receipt.json master sha",
                              recorded_master == root_video,
                              expected=root_video, actual=recorded_master)
    db_cross_check = _story_db_cross_check(
        ctx.data_dir, story_operation_id=story_operation_id, work_id=work_id,
        story_sha256=story_sha256, stage="STORY")
    ctx.log(f"STORY reused_approved work_id={work_id} "
            f"story_operation_id={story_operation_id} "
            f"story_sha256={story_sha256[:12]} db={db_cross_check.get('status')}")
    return {"mode": "reused_approved",
            "work_id": work_id,
            "story_operation_id": story_operation_id,
            "story_sha256": story_sha256,
            "frames": frames,
            "approved_artifacts": _artifact_hashes(
                ctx, ("receipt.json", "audio/audio-receipt.json",
                      "data/assembly-report.json", "master/receipt.json")),
            "cross_checks": checks,
            "db_cross_check": db_cross_check,
            "regenerated": False}


def script_stage(ctx: RunContext) -> dict[str, Any]:
    """Validate the approved script/subtitle artifact and its voice-cue timing."""
    audio = ctx.audio_receipt
    root = ctx.root_receipt
    assert audio is not None and root is not None
    path = ctx.source_dir / "audio" / "sound-captions.srt"
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ScheduledError("source_missing",
                             f"approved subtitles are unreadable: {path}", "SCRIPT") from exc
    digest = hashlib.sha256(data).hexdigest()
    checks: list[dict[str, Any]] = []
    receipt_files = _require_object(audio.get("files"),
                                    label="audio-receipt.files", stage="SCRIPT")
    expected_digest = receipt_files.get("sound-captions.srt")
    if expected_digest is not None:
        expected_digest = _require_sha256(expected_digest,
                                          label="audio-receipt.files.sound-captions.srt",
                                          stage="SCRIPT")
        checks.append({"field": "audio-receipt.files.sound-captions.srt",
                       "expected": expected_digest, "actual": digest,
                       "ok": digest == expected_digest})
        if digest != expected_digest:
            raise ScheduledError("provenance_mismatch",
                                 f"approved subtitles sha256 {digest} does not match the "
                                 f"approved audio receipt {expected_digest}", "SCRIPT")
    root_digest = root.get("subtitles_sha256")
    if root_digest is not None:
        root_digest = _require_sha256(root_digest, label="receipt.json subtitles_sha256",
                                      stage="SCRIPT")
        checks.append({"field": "receipt.json subtitles_sha256", "expected": root_digest,
                       "actual": digest, "ok": digest == root_digest})
        if digest != root_digest:
            raise ScheduledError("provenance_mismatch",
                                 f"approved subtitles sha256 {digest} does not match the "
                                 f"approved master receipt {root_digest}", "SCRIPT")
    cues = _parse_srt(data)
    if not cues:
        raise ScheduledError("provenance_invalid",
                             "approved sound-captions.srt has no cues", "SCRIPT")
    dialogue = audio.get("dialogue")
    if not isinstance(dialogue, list) or not dialogue:
        raise ScheduledError("provenance_invalid",
                             "audio receipt has no dialogue/voice evidence", "SCRIPT")
    if len(cues) != len(dialogue):
        raise ScheduledError("provenance_mismatch",
                             f"approved subtitles have {len(cues)} cues but the audio receipt "
                             f"lists {len(dialogue)} voice takes", "SCRIPT")
    voice_cues: list[dict[str, Any]] = []
    for index, (cue, take) in enumerate(zip(cues, dialogue), 1):
        take = _require_object(take, label=f"audio-receipt.dialogue[{index}]", stage="SCRIPT")
        shot = _require_integer(take.get("shot"), label=f"audio-receipt.dialogue[{index}].shot",
                                stage="SCRIPT", minimum=1)
        if shot not in (1, 2, 3):
            raise ScheduledError("provenance_invalid",
                                 f"audio-receipt.dialogue[{index}].shot must be 1..3", "SCRIPT")
        voice = take.get("voice")
        if not isinstance(voice, str) or not voice.strip():
            raise ScheduledError("provenance_invalid",
                                 f"audio-receipt.dialogue[{index}].voice is missing", "SCRIPT")
        _require_integer(take.get("samples"), label=f"audio-receipt.dialogue[{index}].samples",
                         stage="SCRIPT", minimum=1)
        start = _require_integer(take.get("start_ms"),
                                 label=f"audio-receipt.dialogue[{index}].start_ms", stage="SCRIPT")
        end = _require_integer(take.get("end_ms"),
                               label=f"audio-receipt.dialogue[{index}].end_ms",
                               stage="SCRIPT", minimum=1)
        if start >= end:
            raise ScheduledError("provenance_invalid",
                                 f"audio-receipt.dialogue[{index}] has an empty cue", "SCRIPT")
        if cue["start_ms"] != start or cue["end_ms"] != end:
            raise ScheduledError("provenance_mismatch",
                                 f"subtitle cue {index} runs {cue['start_ms']}-{cue['end_ms']}ms "
                                 f"but the approved voice take runs {start}-{end}ms", "SCRIPT")
        primary_text = (cue["text"].splitlines() or [""])[0].strip()
        voice_cues.append({"shot": shot, "voice": voice, "start_ms": start, "end_ms": end,
                           "text": primary_text})
    # The local zh ASR compares each delivered dialogue window against the primary
    # (first) subtitle line; the translation line would only dilute the similarity.
    ctx.audio_cues = [{"shot": take["shot"], "start_ms": take["start_ms"],
                       "end_ms": take["end_ms"], "text": take["text"]}
                      for take in voice_cues]
    ctx.log(f"SCRIPT reused_approved script_sha256={digest[:12]} cues={len(cues)} "
            f"voices={[cue['voice'] for cue in voice_cues]}")
    return {"mode": "reused_approved",
            "script_sha256": digest,
            "source": "audio/sound-captions.srt",
            "cues": len(cues),
            "voice_cues": voice_cues,
            "approved_receipt_checks": checks,
            "cue_timing_matches_voice": True,
            "regenerated": False}


def _probe_approved_clips(ctx: RunContext) -> dict[str, Any]:
    """Derive the approved timeline from the approved clips (no generation)."""
    ffmpeg, ffprobe = media_tools()
    ctx.log(f"media ffmpeg={ffmpeg}")  # recorded in logs.txt for provenance
    approved: list[dict[str, Any]] = []
    shots: list[dict[str, int]] = []
    start = 0
    for number, name in enumerate(SOURCE_CLIPS, 1):
        path = ctx.source_dir / "clips" / name
        probe = _probe_media(ffprobe, path, timeout=ctx.remaining(60), stage="STORYBOARD")
        video = _video_stream(probe)
        if video is None:
            raise ScheduledError("source_invalid",
                                 f"approved clip has no video stream: {name}", "STORYBOARD")
        try:
            frames = int(video.get("nb_read_frames"))
        except (TypeError, ValueError):
            frames = 0
        fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
        if frames <= 0:
            raise ScheduledError("source_invalid",
                                 f"approved clip frame count is invalid: {name}", "STORYBOARD")
        if fps is None or abs(fps - FPS) > 1e-6:
            raise ScheduledError("source_invalid",
                                 f"approved clip must be {FPS}fps, got "
                                 f"{video.get('avg_frame_rate')}: {name}", "STORYBOARD")
        approved.append({"shot": number, "file": f"clips/{name}",
                         "sha256": _sha256_file(path), "frames": frames,
                         "width": video.get("width"), "height": video.get("height")})
        shots.append({"shot": number, "start_frame": start, "end_frame": start + frames,
                      "frames": frames})
        start += frames
    ctx.shots = shots
    return {"approved_clips": approved, "shots": shots, "frames": start, "fps": FPS}


def storyboard_stage(ctx: RunContext) -> dict[str, Any]:
    """Validate the approved storyboard: shot hashes, timeline and assembly report."""
    probed = _probe_approved_clips(ctx)
    root = ctx.root_receipt
    audio = ctx.audio_receipt
    assert root is not None and audio is not None
    receipt_shots = root.get("shots")
    if not isinstance(receipt_shots, list) or not receipt_shots:
        raise ScheduledError("provenance_invalid", "receipt.json has no shots list",
                             "STORYBOARD")
    approved_source: dict[int, str] = {}
    for entry in receipt_shots:
        entry = _require_object(entry, label="receipt.shots[]", stage="STORYBOARD")
        shot = _require_integer(entry.get("shot"), label="receipt.shots[].shot",
                                stage="STORYBOARD", minimum=1)
        if shot not in (1, 2, 3) or shot in approved_source:
            raise ScheduledError("provenance_invalid",
                                 f"receipt.shots has an unexpected shot: {shot}", "STORYBOARD")
        approved_source[shot] = _require_sha256(
            entry.get("source_sha256"), label=f"receipt.shots[{shot}].source_sha256",
            stage="STORYBOARD")
    if sorted(approved_source) != [1, 2, 3]:
        raise ScheduledError("provenance_invalid",
                             "receipt.shots must cover shots 1..3", "STORYBOARD")
    shots: list[dict[str, Any]] = []
    for clip in probed["approved_clips"]:
        number = clip["shot"]
        timeline = probed["shots"][number - 1]
        expected = approved_source[number]
        if clip["sha256"] != expected:
            raise ScheduledError("provenance_mismatch",
                                 f"approved clip {clip['file']} sha256 {clip['sha256']} does "
                                 f"not match receipt.shots[{number}].source_sha256 {expected}",
                                 "STORYBOARD")
        shots.append({"shot": number, "source_sha256": expected,
                      "clip_sha256": clip["sha256"],
                      "start_frame": timeline["start_frame"],
                      "end_frame": timeline["end_frame"],
                      "frames": timeline["frames"]})
    checks: list[dict[str, Any]] = []
    if ctx.assembly_report is not None:
        report = ctx.assembly_report
        report_shots = report.get("shots")
        if not isinstance(report_shots, list) or len(report_shots) != len(SOURCE_CLIPS):
            raise ScheduledError("provenance_invalid",
                                 "data/assembly-report.json must list the three shots",
                                 "STORYBOARD")
        report_by_shot: dict[int, dict[str, Any]] = {}
        for entry in report_shots:
            entry = _require_object(entry, label="assembly-report.shots[]", stage="STORYBOARD")
            shot = _require_integer(entry.get("shot"), label="assembly-report.shots[].shot",
                                    stage="STORYBOARD", minimum=1)
            if shot not in (1, 2, 3) or shot in report_by_shot:
                raise ScheduledError("provenance_invalid",
                                     f"assembly report has an unexpected shot: {shot}",
                                     "STORYBOARD")
            report_by_shot[shot] = entry
        if sorted(report_by_shot) != [1, 2, 3]:
            raise ScheduledError("provenance_invalid",
                                 "assembly report must cover shots 1..3", "STORYBOARD")
        report_frames = report.get("frames")
        if report_frames is not None and report_frames != probed["frames"]:
            raise ScheduledError("provenance_mismatch",
                                 f"assembly report declares {report_frames} frames but the "
                                 f"approved clips total {probed['frames']}", "STORYBOARD")
        report_fps = report.get("fps")
        if report_fps is not None and report_fps != FPS:
            raise ScheduledError("provenance_mismatch",
                                 f"assembly report declares {report_fps}fps, expected {FPS}",
                                 "STORYBOARD")
        for entry in shots:
            report_entry = report_by_shot[entry["shot"]]
            expected_fields = {"start_frame": entry["start_frame"],
                               "end_frame": entry["end_frame"],
                               "used_frames": entry["frames"]}
            for field, expected in expected_fields.items():
                recorded = report_entry.get(field)
                if recorded is None:
                    continue
                checks.append({"field": f"assembly-report.shots[{entry['shot']}].{field}",
                               "expected": expected, "actual": recorded,
                               "ok": recorded == expected})
                if recorded != expected:
                    raise ScheduledError("provenance_mismatch",
                                         f"assembly report shot {entry['shot']} {field} is "
                                         f"{recorded}, expected {expected}", "STORYBOARD")
            recorded_source = report_entry.get("source_sha256")
            if recorded_source is not None:
                recorded_source = _require_sha256(
                    recorded_source,
                    label=f"assembly-report.shots[{entry['shot']}].source_sha256",
                    stage="STORYBOARD")
                checks.append({"field": f"assembly-report.shots[{entry['shot']}].source_sha256",
                               "expected": entry["source_sha256"],
                               "actual": recorded_source,
                               "ok": recorded_source == entry["source_sha256"]})
                if recorded_source != entry["source_sha256"]:
                    raise ScheduledError("provenance_mismatch",
                                         f"assembly report shot {entry['shot']} source sha256 "
                                         "does not match the approved receipt", "STORYBOARD")
    audio_frames = audio.get("frames")
    if audio_frames is not None and audio_frames != probed["frames"]:
        raise ScheduledError("provenance_mismatch",
                             f"approved clips total {probed['frames']} frames but the audio "
                             f"receipt declares {audio_frames}", "STORYBOARD")
    storyboard_sha256 = _sha256_text(json.dumps(
        [{key: entry[key] for key in ("shot", "source_sha256", "start_frame",
                                      "end_frame", "frames")} for entry in shots],
        sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    ctx.approved_source_sha256 = {entry["shot"]: entry["source_sha256"] for entry in shots}
    ctx.log(f"STORYBOARD reused_approved frames={probed['frames']} "
            f"shots={[(entry['shot'], entry['start_frame'], entry['end_frame']) for entry in shots]} "
            f"storyboard_sha256={storyboard_sha256[:12]}")
    return {"mode": "reused_approved",
            "storyboard_sha256": storyboard_sha256,
            "shots": shots,
            "frames": probed["frames"],
            "fps": FPS,
            "frame_source": "approved clips",
            "approved_receipt_checks": checks,
            "regenerated": False}


def sound_stage(ctx: RunContext) -> dict[str, Any]:
    """Copy and verify the approved sound artifacts and voice takes (never regenerated)."""
    audio = ctx.audio_receipt
    root = ctx.root_receipt
    assert audio is not None and root is not None
    destination = ctx.run_dir / "audio"
    destination.mkdir(parents=True, exist_ok=True)
    records: dict[str, dict[str, Any]] = {}
    for name in AUDIO_FILES:
        source = ctx.source_dir / "audio" / name
        if not source.is_file():
            raise ScheduledError("source_missing",
                                 f"approved audio input is missing: audio/{name}", "SOUND")
        target = destination / name
        temporary = target.with_name(target.name + ".tmp")
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
        records[name] = {"sha256": _sha256_file(target), "bytes": target.stat().st_size}
    checks: list[dict[str, Any]] = []

    def verify(label: str, expected: Any, name: str) -> None:
        if expected is None:
            return
        expected = _require_sha256(expected, label=label, stage="SOUND")
        actual = records[name]["sha256"]
        checks.append({"field": label, "file": name, "expected": expected,
                       "actual": actual, "ok": actual == expected})
        if actual != expected:
            raise ScheduledError("audio_hash_mismatch",
                                 f"{name} sha256 {actual} does not match approved "
                                 f"{label} {expected}", "SOUND")

    receipt_files = _require_object(audio.get("files"), label="audio-receipt.files",
                                    stage="SOUND")
    verify("audio-receipt.files.soundtrack.wav", receipt_files.get("soundtrack.wav"),
           "soundtrack.wav")
    verify("audio-receipt.files.sound-captions.srt",
           receipt_files.get("sound-captions.srt"), "sound-captions.srt")
    verify("receipt.audio_sha256", root.get("audio_sha256"), "soundtrack.wav")
    verify("receipt.subtitles_sha256", root.get("subtitles_sha256"), "sound-captions.srt")
    dialogue = audio.get("dialogue")
    if not isinstance(dialogue, list) or not dialogue:
        raise ScheduledError("provenance_invalid",
                             "audio receipt has no dialogue/voice evidence", "SOUND")
    shot_windows = {shot["shot"]: (shot["start_frame"] * 1000.0 / FPS,
                                   shot["end_frame"] * 1000.0 / FPS) for shot in ctx.shots}
    voice_takes: list[dict[str, Any]] = []
    for index, take in enumerate(dialogue, 1):
        take = _require_object(take, label=f"audio-receipt.dialogue[{index}]", stage="SOUND")
        shot = _require_integer(take.get("shot"), label=f"audio-receipt.dialogue[{index}].shot",
                                stage="SOUND", minimum=1)
        if shot not in shot_windows:
            raise ScheduledError("provenance_invalid",
                                 f"audio-receipt.dialogue[{index}].shot {shot} is not in the "
                                 "approved timeline", "SOUND")
        filename = f"{shot}-48k.wav"
        if filename not in records:
            raise ScheduledError("provenance_invalid",
                                 f"approved voice take file is missing: audio/{filename}", "SOUND")
        declared = _require_sha256(take.get("source_sha256"),
                                   label=f"audio-receipt.dialogue[{index}].source_sha256",
                                   stage="SOUND")
        actual = records[filename]["sha256"]
        if actual != declared:
            raise ScheduledError("audio_hash_mismatch",
                                 f"audio/{filename} sha256 {actual} does not match the approved "
                                 f"voice take {declared}", "SOUND")
        start = _require_integer(take.get("start_ms"),
                                 label=f"audio-receipt.dialogue[{index}].start_ms", stage="SOUND")
        end = _require_integer(take.get("end_ms"),
                               label=f"audio-receipt.dialogue[{index}].end_ms",
                               stage="SOUND", minimum=1)
        if start >= end:
            raise ScheduledError("provenance_invalid",
                                 f"audio-receipt.dialogue[{index}] has an empty cue", "SOUND")
        window_start, window_end = shot_windows[shot]
        if start < window_start or end > window_end:
            raise ScheduledError("provenance_mismatch",
                                 f"voice take {index} ({start}-{end}ms) falls outside the shot "
                                 f"{shot} window ({window_start:.0f}-{window_end:.0f}ms)", "SOUND")
        voice_takes.append({"shot": shot, "file": f"audio/{filename}", "sha256": actual,
                            "samples": take.get("samples"), "start_ms": start, "end_ms": end,
                            "voice": take.get("voice")})
    voice_status = audio.get("voice_status")
    if not isinstance(voice_status, str) or not voice_status.strip():
        raise ScheduledError("provenance_invalid",
                             "audio receipt has no voice_status evidence", "SOUND")
    db_voice_receipts = _voice_db_cross_check(
        ctx.data_dir, work_id=root.get("work_id") or "",
        story_operation_id=root.get("story_operation_id") or "",
        story_sha256=audio.get("story_sha256") or "", stage="SOUND")
    # Approved audio contract: the adopted recordings are 48 kHz mono PCM16, and
    # their header duration/sample count must agree with the approved cue/receipt.
    # A hard mismatch fails closed here, before any rendering or muxing.
    contract = _approved_audio_contract(
        ctx, asr_skip_reason="deferred to QC (delivered dialogue recognition)")
    _write_json(ctx.run_dir / "evidence" / "audio-contract.json", contract)
    ctx.log(f"SOUND audio_contract ok={contract['ok']} status={contract['status']} "
            f"hard={contract['hard_failures']} advisories={contract['advisories']}")
    if not contract["ok"]:
        raise ScheduledError(
            "audio_contract",
            _output_sanity().failure_message(
                contract, evidence="evidence/audio-contract.json"),
            "SOUND")
    ctx.log("SOUND reused_approved " + ", ".join(
        f"{name}={record['sha256'][:12]}" for name, record in sorted(records.items()))
        + f" voice_takes={len(voice_takes)} db={db_voice_receipts.get('status')}")
    return {"mode": "reused_approved",
            "files": records,
            "approved_receipt_checks": checks,
            "voice_takes": voice_takes,
            "voice_status": voice_status,
            "db_voice_receipts": db_voice_receipts,
            "audio_contract": _output_sanity().pre_approved_summary(contract),
            "soundtrack_matches_receipt": all(check["ok"] for check in checks),
            "regenerated": False,
            "voice_regenerated": False}


def _select_render_plugin(data_dir: Path) -> dict[str, Any] | None:
    """Pick the enabled, compatible capability-adapter for gen.npr_illustration.

    Uses the shared registry selector (never bypassing locks/priority) and the same
    compatibility checks as the auto-producer KEYFRAMES stage. Returns None when no
    usable plugin exists so the render stage can fail clearly instead of falling back.
    """
    try:
        from production import plugin_host, plugin_registry
        selected = plugin_registry.select_plugin(data_dir, CAPABILITY)
        if selected is None:
            return None
        plugin_id = str(selected["id"])
        version = str(selected.get("version"))
        directory = plugin_registry.plugins_root(data_dir) / plugin_id / "versions" / version
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            return None
        manifest = _read_json(manifest_path)
        if not isinstance(manifest, dict):
            return None
        info = plugin_host.describe_manifest(manifest)
        if not info.get("executable"):
            return None
        if CAPABILITY not in (manifest.get("capabilities") or []):
            return None
        entry = directory / str(info.get("entry"))
        if not entry.is_file():
            return None
        installed = plugin_registry.installed_versions(data_dir)
        if not plugin_registry.check_compatibility(manifest, installed=installed)["ok"]:
            return None
        timeout_s = float((manifest.get("resources") or {}).get("timeout_s") or 300)
        return {"plugin": plugin_id, "version": version, "directory": directory,
                "manifest": manifest, "timeout_s": min(timeout_s, 900.0)}
    except (ImportError, OSError, ValueError, KeyError):
        return None


def _call_plugin(plugin: dict[str, Any], request: dict[str, Any],
                 *, timeout: float) -> dict[str, Any]:
    """Run one stdin-json/1 request in the isolated plugin host."""
    from production import plugin_host
    return plugin_host.call(plugin["directory"], request, timeout=timeout,
                            manifest=plugin["manifest"])


@contextmanager
def _pinned_ffmpeg_path():
    """Put the pinned ffmpeg first on PATH for the adapter child process.

    The plugin host forwards only an allow-listed environment (PATH included), and
    the NPR adapter resolves its encoder through PATH. Pinning the directory keeps
    scheduled renders stable instead of depending on whatever ffmpeg a different
    launch context happens to expose first.
    """
    ffmpeg, _ffprobe = media_tools()
    previous = os.environ.get("PATH")
    os.environ["PATH"] = str(ffmpeg.parent) + (os.pathsep + previous if previous else "")
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = previous


def _render_request(ctx: RunContext, out_dir: Path) -> dict[str, Any]:
    request = {
        "stage": "KEYFRAMES",
        "job_id": f"scheduled-{ctx.run_id}",
        "workspace": str(ctx.run_dir),
        "data_dir": str(ctx.data_dir),
        "job": {"title": TITLE},
        "out_dir": str(out_dir),
        "fps": FPS,
        "shots": [{"shot": shot["shot"], "start_frame": shot["start_frame"],
                   "end_frame": shot["end_frame"]} for shot in ctx.shots],
        "params": {"fps": FPS, "total_frames": ctx.total_frames,
                   "num_shots": len(ctx.shots), "timeline": None},
    }
    from production import creative_binding
    creative_binding.attach(request, ctx.run_dir, "KEYFRAMES",
                            [shot["shot"] for shot in ctx.shots])
    return request


def animation_stage(ctx: RunContext) -> dict[str, Any]:
    """Re-render the approved shots through the installed NPR adapter (no fallback)."""
    plugin = _select_render_plugin(ctx.data_dir)
    if plugin is None:
        raise ScheduledError(
            "render_plugin_unavailable",
            f"no enabled, compatible capability-adapter offers {CAPABILITY} under "
            f"{ctx.data_dir}; the scheduled render requires the installed NPR plugin "
            "and never falls back to ComfyUI, LLaMA or a core renderer",
            "ANIMATION")
    out_dir = ctx.run_dir / "plugin-stages" / "keyframes"
    out_dir.mkdir(parents=True, exist_ok=True)
    request = _render_request(ctx, out_dir)
    creative = request["params"].get("creative")
    request_path = ctx.run_dir / "plugin-stages" / "request.json"
    _write_json(request_path, request)
    request_sha = _sha256_text(json.dumps(request, sort_keys=True, ensure_ascii=False,
                                          separators=(",", ":")))
    ctx.log(f"ANIMATION plugin={plugin['plugin']}@{plugin['version']} "
            f"shots={[shot['shot'] for shot in ctx.shots]} out_dir={out_dir}")
    timeout = ctx.remaining(plugin["timeout_s"], "ANIMATION")
    try:
        with _pinned_ffmpeg_path():
            reply = _call_plugin(plugin, request, timeout=timeout)
    except Exception as exc:  # plugin_host.HostError and adapter-level failures
        failure = getattr(exc, "failure", "render_plugin_error")
        raise ScheduledError("render_plugin_failed",
                             f"{plugin['plugin']}@{plugin['version']} failed: "
                             f"{failure}: {exc}", "ANIMATION") from exc
    clips = _materialize_render_clips(ctx, out_dir, reply)
    for clip in clips:
        approved_sha = ctx.approved_source_sha256.get(clip["shot"])
        clip["approved_source_sha256"] = approved_sha
        clip["matches_approved_source"] = approved_sha is not None and clip["sha256"] == approved_sha
    reproduces = all(clip["matches_approved_source"] for clip in clips)
    if not reproduces:
        ctx.log("ANIMATION warning: re-rendered clips differ from the approved source hashes; "
                "the EDIT/QC approved-master comparison records the consequence")
    ctx.log("ANIMATION regenerated " + ", ".join(
        f"shot{clip['shot']}={clip['sha256'][:12]} frames={clip['frames']}"
        for clip in clips) + f" reproduces_approved_source={reproduces}")
    stage = {"mode": "regenerated", "plugin": plugin["plugin"], "version": plugin["version"],
             "capability": CAPABILITY, "request_sha256": request_sha,
             "out_dir": out_dir.relative_to(ctx.run_dir).as_posix(),
             "clips": clips, "clip_sha256": [clip["sha256"] for clip in clips],
             "reproduces_approved_source": reproduces, "fallback": None}
    if creative:
        from production import creative_binding
        stage["creative_sha256"] = creative_binding.digest(creative)
    return stage


def _materialize_render_clips(ctx: RunContext, out_dir: Path, reply: Any) -> list[dict[str, Any]]:
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        detail: Any = reply if not isinstance(reply, dict) else {
            "failure": reply.get("failure"), "error": reply.get("error")}
        raise ScheduledError("render_incomplete",
                             "plugin did not report success: "
                             + json.dumps(detail, ensure_ascii=False)[:400], "ANIMATION")
    entries = reply.get("clips")
    if not isinstance(entries, list):
        raise ScheduledError("render_incomplete", "plugin reply has no clips list", "ANIMATION")
    root = out_dir.resolve()
    expected = {shot["shot"]: shot for shot in ctx.shots}
    found: dict[int, tuple[Path, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ScheduledError("render_incomplete", "clip entries must be objects", "ANIMATION")
        shot = entry.get("shot")
        if isinstance(shot, bool) or not isinstance(shot, int) or shot not in expected:
            raise ScheduledError("render_incomplete",
                                 f"unknown shot in plugin reply: {shot!r}", "ANIMATION")
        if shot in found:
            raise ScheduledError("render_incomplete", f"duplicate clip for shot {shot}",
                                 "ANIMATION")
        value = entry.get("mp4") or entry.get("path") or entry.get("file")
        if not isinstance(value, str) or not value.strip():
            raise ScheduledError("render_incomplete",
                                 f"shot {shot} clip path is missing", "ANIMATION")
        path = Path(value)
        source = path if path.is_absolute() else out_dir / path
        try:
            source.resolve().relative_to(root)
        except ValueError as exc:
            raise ScheduledError("render_incomplete",
                                 f"shot {shot} clip is outside the stage out_dir",
                                 "ANIMATION") from exc
        declared = entry.get("sha256")
        if not _hex_sha256(declared):
            raise ScheduledError("render_incomplete",
                                 f"shot {shot} clip has no sha256", "ANIMATION")
        if not source.is_file() or source.stat().st_size <= 0:
            raise ScheduledError("render_incomplete",
                                 f"shot {shot} clip is missing or empty", "ANIMATION")
        found[shot] = (source, declared)
    if sorted(found) != sorted(expected):
        raise ScheduledError("render_incomplete",
                             f"plugin returned shots {sorted(found)}, "
                             f"expected {sorted(expected)}", "ANIMATION")
    _ffmpeg, ffprobe = media_tools()
    clips_dir = ctx.run_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for shot in sorted(expected):
        source, declared = found[shot]
        destination = clips_dir / f"shot-{shot}.mp4"
        temporary = destination.with_name(destination.name + ".tmp")
        shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
        digest = _sha256_file(destination)
        if digest != declared.lower():
            raise ScheduledError("render_integrity_failed",
                                 f"shot {shot} clip sha256 changed while copying", "ANIMATION")
        probe = _probe_media(ffprobe, destination, timeout=ctx.remaining(60),
                             stage="ANIMATION")
        video = _video_stream(probe)
        if video is None:
            raise ScheduledError("render_invalid",
                                 f"shot {shot} rendered clip has no video", "ANIMATION")
        try:
            frames = int(video.get("nb_read_frames"))
        except (TypeError, ValueError):
            frames = 0
        fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
        if frames < expected[shot]["frames"]:
            raise ScheduledError("render_frame_shortfall",
                                 f"shot {shot} rendered {frames} frames, approved "
                                 f"{expected[shot]['frames']}", "ANIMATION")
        if fps is None or abs(fps - FPS) > 1e-6:
            raise ScheduledError("render_invalid",
                                 f"shot {shot} rendered at {video.get('avg_frame_rate')}, "
                                 f"expected {FPS}fps", "ANIMATION")
        records.append({"shot": shot, "sha256": digest,
                        "bytes": destination.stat().st_size, "frames": frames,
                        "approved_frames": expected[shot]["frames"],
                        "width": video.get("width"), "height": video.get("height"),
                        "source": str(source)})
    return records


def edit_stage(ctx: RunContext) -> dict[str, Any]:
    """Assemble the re-rendered picture with the approved sound and subtitles."""
    assemble_comfy = _bind_assembler()
    stage = ctx.run_dir / "stage"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    normalized: list[dict[str, Any]] = []
    parts: list[Path] = []
    for shot in ctx.shots:
        source = ctx.run_dir / "clips" / f"shot-{shot['shot']}.mp4"
        target = stage / f"cut-{shot['shot']:04d}.mp4"
        segment = {"in_frame": 0, "frames": shot["frames"]}
        ctx.log(f"EDIT normalize shot={shot['shot']} frames={shot['frames']}")
        try:
            assemble_comfy.trim_and_normalize(source, target, segment, DELIVERY,
                                              timeout=ctx.remaining(120))
        except subprocess.CalledProcessError as exc:
            raise ScheduledError("assemble_encode_failed",
                                 f"normalizing shot {shot['shot']} failed: {_tail(exc)}",
                                 "EDIT") from exc
        normalized.append({"shot": shot["shot"], "sha256": _sha256_file(target),
                           "bytes": target.stat().st_size})
        parts.append(target)
    mix = stage / "mix.wav"
    shutil.copyfile(ctx.run_dir / "audio" / "soundtrack.wav", mix)
    clean = stage / "clean.mp4"
    ctx.log("EDIT mux approved soundtrack to AAC 48kHz mono")
    try:
        assemble_comfy.mux(parts, mix, clean, timeout=ctx.remaining(120))
    except subprocess.CalledProcessError as exc:
        raise ScheduledError("assemble_mux_failed",
                             f"concatenating picture and sound failed: {_tail(exc)}",
                             "EDIT") from exc
    srt = (ctx.run_dir / "audio" / "sound-captions.srt").read_bytes()
    from production.story_quality import caption_ass
    try:
        ass_bytes = caption_ass(srt, WIDTH, HEIGHT)
    except ValueError as exc:
        raise ScheduledError("subtitle_invalid",
                             f"approved subtitles cannot be burned: {exc}", "EDIT") from exc
    captions = stage / "captions.ass"
    captions.write_bytes(ass_bytes)
    fonts = Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts"
    if not fonts.is_dir():
        raise ScheduledError("subtitle_font_missing",
                             f"Windows font directory is missing: {fonts}", "EDIT")
    subtitle_filter = (f"ass=filename='{_filter_escape(captions)}':"
                       f"fontsdir='{_filter_escape(fonts)}'")
    staged_master = stage / "master.mp4"
    ctx.log(f"EDIT burn subtitles and encode H.264 yuv420p {WIDTH}x{HEIGHT}@{FPS}")
    try:
        assemble_comfy.run_encoder(
            ["-i", "clean.mp4", "-map", "0:v:0", "-map", "0:a:0", "-filter_threads", "2",
             "-vf", subtitle_filter, "-c:v", "libx264", "-threads:v", "2",
             "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
             *assemble_comfy.delivery_encode_color_args(),
             "-video_track_timescale", "24000", "-c:a", "copy",
             "-movflags", "+faststart", str(staged_master)],
            folder=stage, timeout=ctx.remaining(180))
    except subprocess.CalledProcessError as exc:
        raise ScheduledError("assemble_encode_failed",
                             f"burning subtitles failed: {_tail(exc)}", "EDIT") from exc
    master_dir = ctx.run_dir / "master"
    master_dir.mkdir(parents=True, exist_ok=True)
    final_master = master_dir / MASTER_NAME
    os.replace(staged_master, final_master)
    ctx.master_path = final_master
    master_sha256 = _sha256_file(final_master)
    approved_master = _approved_master_sha256(ctx)
    matches_approved_master = (None if approved_master is None
                               else master_sha256 == approved_master)
    if approved_master is not None:
        ctx.log(f"EDIT approved_master_match={matches_approved_master} "
                f"expected={approved_master[:12]} actual={master_sha256[:12]}")
    ctx.log(f"EDIT master={final_master} bytes={final_master.stat().st_size} "
            f"sha256={master_sha256} "
            f"color_mode={ctx.delivery_color['mode']}")
    return {"mode": "assembled",
            "delivery_color": ctx.delivery_color,
            "bytes": final_master.stat().st_size,
            "normalized": normalized,
            "captions_sha256": _sha256_file(captions),
            "captions_filter": "ass",
            "subtitle_source": "audio/sound-captions.srt",
            "soundtrack_source": "audio/soundtrack.wav",
            "video": {"codec": "libx264", "width": WIDTH, "height": HEIGHT,
                      "fps": FPS, "pix_fmt": "yuv420p"},
            "audio": {"codec": "aac", "sample_rate": 48000, "channels": 1},
            "master_stage": "stage/master.mp4",
            "master_sha256": master_sha256,
            "approved_master_sha256": approved_master,
            "matches_approved_master": matches_approved_master}


def _validate_master_probe(probe: dict[str, Any], *, total_frames: int,
                           expected_duration: float,
                           expect_color: bool = True) -> dict[str, Any]:
    video = _video_stream(probe)
    audio = _audio_stream(probe)
    module = _review_video_qc()
    problems: list[str] = []
    if video is None:
        problems.append("master has no video stream")
    else:
        if video.get("codec_name") != "h264":
            problems.append(f"video codec {video.get('codec_name')} is not h264")
        if (video.get("width"), video.get("height")) != (WIDTH, HEIGHT):
            problems.append(f"video size {video.get('width')}x{video.get('height')} "
                            f"is not {WIDTH}x{HEIGHT}")
        if video.get("pix_fmt") != "yuv420p":
            problems.append(f"pixel format {video.get('pix_fmt')} is not yuv420p")
        fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
        if fps is None or abs(fps - FPS) > 1e-6:
            problems.append(f"frame rate {video.get('avg_frame_rate')} is not {FPS}")
        try:
            frames = int(video.get("nb_read_frames"))
        except (TypeError, ValueError):
            frames = -1
        if frames != total_frames:
            problems.append(f"master has {frames} frames, expected {total_frames}")
    if audio is None:
        problems.append("master has no audio stream")
    else:
        if audio.get("codec_name") != "aac":
            problems.append(f"audio codec {audio.get('codec_name')} is not aac")
        if str(audio.get("sample_rate")) != "48000":
            problems.append(f"audio sample rate {audio.get('sample_rate')} is not 48000")
        if str(audio.get("channels")) != "1":
            problems.append(f"audio channels {audio.get('channels')} is not mono")
    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    try:
        duration = float(fmt.get("duration"))
    except (TypeError, ValueError):
        duration = -1.0
    if duration < 0 or abs(duration - expected_duration) > 0.25:
        problems.append(f"duration {fmt.get('duration')} is not {expected_duration:.3f}s")
    if video is not None and expect_color:
        color = module.color_tags(video)
        if not color["bt709"]:
            problems.append("master color tags are not BT.709: " + json.dumps(
                {field: color[field] for field in module.DELIVERY_COLOR}))
    if problems:
        raise ScheduledError("qc_spec_mismatch", "; ".join(problems), "QC")
    summary = _probe_summary(probe)
    summary["frames"] = total_frames
    summary["fps"] = FPS
    summary["expected_duration_s"] = round(expected_duration, 3)
    return summary


def _decode_master(ffmpeg: Path, master: Path, *, timeout: float,
                   stage: str = "QC") -> None:
    _run_tool([ffmpeg, "-v", "error", "-xerror", "-nostdin", "-i", master,
               "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
              timeout=timeout, stage=stage)


def qc_stage(ctx: RunContext) -> dict[str, Any]:
    if ctx.master_path is None or not ctx.master_path.is_file():
        raise ScheduledError("qc_master_missing",
                             "assembled master is missing before QC", "QC")
    ffmpeg, ffprobe = media_tools()
    soundtrack = ctx.run_dir / "audio" / "soundtrack.wav"
    soundtrack_probe = _probe_media(ffprobe, soundtrack,
                                    timeout=ctx.remaining(60), stage="QC")
    sound_format = (soundtrack_probe.get("format")
                    if isinstance(soundtrack_probe.get("format"), dict) else {})
    try:
        audio_duration = float(sound_format.get("duration"))
    except (TypeError, ValueError):
        audio_duration = 0.0
    expected_duration = max(ctx.total_frames / float(FPS), max(audio_duration, 0.0))
    approved_master = _approved_master_sha256(ctx)
    master_sha256 = _sha256_file(ctx.master_path)
    last_error: ScheduledError | None = None
    for attempt in range(1, QC_RETRIES + 2):
        try:
            probe = _probe_media(ffprobe, ctx.master_path,
                                 timeout=ctx.remaining(60), stage="QC")
            summary = _validate_master_probe(probe, total_frames=ctx.total_frames,
                                             expected_duration=expected_duration,
                                             expect_color=ctx.delivery_color_enabled)
            _decode_master(ffmpeg, ctx.master_path,
                           timeout=ctx.remaining(300), stage="QC")
            # Delivered audio output contract: decode the generated master audio and
            # require the approved soundtrack's rate/mono/duration/sample contract.
            # Recognition of the generated dialogue windows is ADVISORY only because
            # the reused P0 narration was approved before this run; a weak ASR
            # transcript can never reject it. A hard contract finding fails closed.
            stage_dir = ctx.run_dir / "stage"
            master_audio_path = stage_dir / "qc-master-audio.wav"
            master_audio = _decode_master_audio(
                ffmpeg, ctx.master_path, master_audio_path,
                timeout=ctx.remaining(120), stage="QC")
            if master_audio is None:
                raise ScheduledError(
                    "qc_output_contract",
                    "the delivered master audio could not be measured as a PCM WAV header",
                    "QC")
            module = _review_video_qc()
            sanity = _output_sanity()
            transcriber, asr_skip_reason = sanity.resolve_transcriber(
                ctx.data_dir, enabled=sanity.asr_gate_enabled())
            delivered = _cut_dialogue_windows(
                ffmpeg, master_audio_path, ctx.audio_cues, stage_dir,
                timeout=ctx.remaining(120), stage="QC")
            audio_contract = _approved_audio_contract(
                ctx,
                master_audio={"source": "decoded master audio (pcm_s16le)",
                              "sample_rate": master_audio["rate"],
                              "channels": master_audio["channels"],
                              "frames": master_audio["frames"],
                              "duration_ms": master_audio["duration_ms"]},
                delivered=delivered, transcriber=transcriber,
                asr_skip_reason=asr_skip_reason)
            _write_json(ctx.run_dir / "evidence" / "delivery-audio.json", audio_contract)
            ctx.log(f"QC audio_contract ok={audio_contract['ok']} "
                    f"hard={audio_contract['hard_failures']} "
                    f"advisories={audio_contract['advisories']} "
                    f"recognition={audio_contract['recognition'].get('status')} "
                    f"master_audio={master_audio['rate']}Hz/"
                    f"{master_audio['duration_ms']}ms")
            if not audio_contract["ok"]:
                raise ScheduledError(
                    "qc_output_contract",
                    sanity.failure_message(audio_contract,
                                           evidence="evidence/delivery-audio.json"),
                    "QC")
            voice_output = sanity.pre_approved_summary(audio_contract)
            recognition = voice_output["recognition"]
            for leftover in (master_audio_path,
                             *(Path(row["wav"]) for row in delivered)):
                leftover.unlink(missing_ok=True)
            matches_approved_master = (None if approved_master is None
                                       else master_sha256 == approved_master)
            video_probe = _video_stream(probe) or {}
            audio_probe = _audio_stream(probe) or {}
            color = module.color_tags(video_probe)
            fps_probe = (_rate(video_probe.get("avg_frame_rate"))
                         or _rate(video_probe.get("r_frame_rate")) or 0.0)
            try:
                duration_value = round(float(summary["format"].get("duration")), 3)
            except (TypeError, ValueError):
                duration_value = None
            verdict = module.delivery_verdict(
                checks=[
                    module.delivery_check("probe", True,
                        f"{video_probe.get('codec_name')} {video_probe.get('width')}x"
                        f"{video_probe.get('height')} {video_probe.get('pix_fmt')} "
                        f"{fps_probe:g}fps {ctx.total_frames} frames"),
                    module.delivery_check("duration", True, f"{expected_duration:.3f}s"),
                    module.delivery_check("audio", True,
                        f"{audio_probe.get('codec_name')} {audio_probe.get('sample_rate')}Hz "
                        f"{audio_probe.get('channels')}ch"),
                    module.delivery_check("full_decode", True, "video and audio decoded to EOF"),
                    module.delivery_check(
                        "color",
                        color["bt709"] if ctx.delivery_color_enabled else True,
                        json.dumps({field: color[field] for field in module.DELIVERY_COLOR})),
                    # Additive output-contract check; the five legacy check ids above
                    # are unchanged. FAIL only on a true rate/duration contract breach.
                    module.delivery_check(VOICE_OUTPUT_CHECK, bool(voice_output["ok"]),
                                          _voice_output_detail(voice_output)),
                ],
                master_sha256=master_sha256, duration=duration_value,
                frames=ctx.total_frames, fps=FPS,
                audio={"stream": True, "codec": audio_probe.get("codec_name"),
                       "sample_rate": audio_probe.get("sample_rate"),
                       "channels": audio_probe.get("channels")},
                color={**color, "required": ctx.delivery_color_enabled,
                       **ctx.delivery_color},
            )
            # Additive evidence only: the verdict schema and every legacy check id are
            # unchanged, so pre-slice receipts stay readable through receipt_problems.
            verdict["voice_output"] = voice_output
            verdict["recognition"] = recognition
            ctx.log(f"QC passed attempt={attempt} full_decode=passed "
                    f"frames={ctx.total_frames} "
                    f"duration={summary['format'].get('duration')} "
                    f"color_bt709={color['bt709']} "
                    f"color_mode={ctx.delivery_color['mode']} "
                    f"approved_master_match={matches_approved_master}")
            return {"mode": "validated", "full_decode": "passed", "attempts": attempt,
                    "frames": ctx.total_frames,
                    "duration_s": summary["format"].get("duration"),
                    "ffprobe": summary,
                    "delivery_color": ctx.delivery_color,
                    "master_sha256": master_sha256,
                    "approved_master_sha256": approved_master,
                    "matches_approved_master": matches_approved_master,
                    "voice_output": voice_output,
                    "recognition": recognition,
                    "delivery_verdict": verdict}
        except ScheduledError as exc:
            last_error = exc
            ctx.log(f"QC attempt {attempt} failed: {exc.failure}: {exc.message}")
            if exc.failure in OUTPUT_CONTRACT_FAILURES:
                # Deterministic evidence mismatch: retrying the same bytes cannot help.
                raise
            if attempt <= QC_RETRIES:
                time.sleep(QC_RETRY_DELAY_S)
    assert last_error is not None
    raise last_error


# ------------------------------------------------------------------------ run flow


def _prepare_run_dir(run_dir: Path, log: RunLog, *, existed: bool) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    for name in ("clips", "audio", "plugin-stages", "stage", "master", "evidence"):
        target = run_dir / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink(missing_ok=True)
    log.write(f"run_dir {'reused' if existed else 'created'} {run_dir}")


def _remove_master(run_dir: Path) -> None:
    master_dir = run_dir / "master"
    if master_dir.is_dir():
        shutil.rmtree(master_dir, ignore_errors=True)


def _success_receipt(ctx: RunContext, stages: dict[str, Any]) -> dict[str, Any]:
    assert ctx.master_path is not None
    story = stages["STORY"]
    return {
        "schema": RECEIPT_SCHEMA,
        "status": "ok",
        "run_id": ctx.run_id,
        "script_version": SCRIPT_VERSION,
        "started_at": ctx.started_at,
        "finished_at": _now_iso(),
        "source": {"dir": str(ctx.source_dir),
                   "manifest_sha256": ctx.manifest["manifest_sha256"],
                   "files": ctx.manifest["files"]},
        "chain": {"order": list(STAGE_ORDER),
                  "reused_approved": list(REUSED_APPROVED_STAGES),
                  "work_id": story["work_id"],
                  "story_operation_id": story["story_operation_id"],
                  "story_sha256": story["story_sha256"]},
        "stages": {name: stages[name] for name in STAGE_ORDER},
        "delivery_color": ctx.delivery_color,
        "master": {"path": str(ctx.master_path),
                   "sha256": _sha256_file(ctx.master_path),
                   "bytes": ctx.master_path.stat().st_size},
        "delivery_verdict": stages["QC"]["delivery_verdict"],
        "studio_used": False,
        "comfy_used": False,
        "llama_used": False,
    }


def _failure_receipt(ctx: RunContext, error: ScheduledError) -> dict[str, Any]:
    stage = error.stage or ctx.stage or "UNKNOWN"
    stages = {name: ctx.stage_results[name] for name in ctx.stage_results}
    stages[stage] = {"status": "failed", "failure": error.failure,
                     "error": error.message[:2000]}
    return {
        "schema": RECEIPT_SCHEMA,
        "status": "failed",
        "run_id": ctx.run_id,
        "script_version": SCRIPT_VERSION,
        "started_at": ctx.started_at,
        "finished_at": _now_iso(),
        "source": {"dir": str(ctx.source_dir),
                   "manifest_sha256": ctx.manifest["manifest_sha256"],
                   "files": ctx.manifest["files"]},
        "chain": {"order": list(STAGE_ORDER),
                  "reused_approved": list(REUSED_APPROVED_STAGES),
                  "completed": list(ctx.stage_results),
                  "failed": stage},
        "stage": stage,
        "failure": error.failure,
        "error": error.message[:2000],
        "stages": stages,
        "delivery_color": ctx.delivery_color,
        "master": None,
        "studio_used": False,
        "comfy_used": False,
        "llama_used": False,
    }


def _lock_path(out_root: Path, run_id: str) -> Path:
    return out_root / f"run-{run_id}.lock"


def _acquire_lock(out_root: Path, run_id: str) -> Path:
    path = _lock_path(out_root, run_id)
    for attempt in (1, 2):
        try:
            handle = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                age = 0.0
            if attempt == 1 and age > LOCK_STALE_SECONDS:
                path.unlink(missing_ok=True)
                continue
            raise ScheduledError("run_locked",
                                 f"another scheduled run holds {path} ({age:.0f}s old)")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({"pid": os.getpid(), "at": _now_iso()}, stream, ensure_ascii=False)
        return path
    raise ScheduledError("run_locked", f"could not acquire {path}")


def _release_lock(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _valid_completed_run(run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any] | None:
    receipt_path = run_dir / "receipt.json"
    if not receipt_path.is_file():
        return None
    try:
        receipt = _read_json(receipt_path)
    except (OSError, ValueError):
        return None
    master = run_dir / "master" / MASTER_NAME
    problems = receipt_problems(receipt, run_id=manifest["run_id"],
                                source_manifest_sha256=manifest["manifest_sha256"],
                                master_path=master,
                                delivery_color=manifest["delivery_color"])
    if problems:
        return None
    ffmpeg, _ffprobe = media_tools()
    try:
        _decode_master(ffmpeg, master, timeout=300.0, stage="SKIP")
    except ScheduledError:
        return None
    return receipt


def run(*, data_dir: Path, source_dir: Path, out_root: Path,
        timeout_s: float = DEFAULT_TIMEOUT_S) -> int:
    """Execute one scheduled production run; return the process exit code."""
    source_dir = Path(source_dir).expanduser()
    data_dir = Path(data_dir).expanduser()
    out_root = Path(out_root).expanduser()
    try:
        manifest = build_source_manifest(source_dir)
    except OSError as exc:
        print(f"FAIL stage=SOURCE failure=source_unreadable "
              f"error={type(exc).__name__}: {exc}")
        return 1
    except ValueError as exc:
        print(f"FAIL stage=SOURCE failure=delivery_color_invalid error={exc}")
        return 1
    run_id = manifest["run_id"]
    try:
        out_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"FAIL stage=SETUP failure=out_root_unavailable "
              f"error={type(exc).__name__}: {exc}")
        return 1
    run_dir = out_root / f"run-{run_id}"
    run_dir_existed = run_dir.exists()

    if not manifest["missing"]:
        completed = _valid_completed_run(run_dir, manifest)
        if completed is not None:
            master = completed["master"]
            print(f"SKIP run_id={run_id} out_dir={run_dir} master={master['path']} "
                  f"sha256={master['sha256']}", flush=True)
            return 0

    try:
        lock = _acquire_lock(out_root, run_id)
    except ScheduledError as exc:
        print(f"FAIL stage=LOCK failure={exc.failure} error={exc.message}", flush=True)
        return 1
    try:
        with RunLog(run_dir / "logs.txt") as log:
            try:
                _prepare_run_dir(run_dir, log, existed=run_dir_existed)
                _write_json(run_dir / "source-manifest.json", manifest)
                log.write(f"scheduled production {SCRIPT_VERSION} run_id={run_id}")
                log.write(f"source={source_dir} data={data_dir} out={out_root}")
                log.write(f"source_manifest_sha256={manifest['manifest_sha256']}")
                ctx = RunContext(data_dir=data_dir, source_dir=source_dir,
                                 out_root=out_root, run_dir=run_dir,
                                 manifest=manifest, timeout_s=timeout_s, log=log)
                try:
                    if manifest["missing"]:
                        raise ScheduledError(
                            "source_missing",
                            "missing approved source inputs: " + ", ".join(manifest["missing"]),
                            "SOURCE")
                    stage_functions = (("STORY", story_stage),
                                       ("SCRIPT", script_stage),
                                       ("STORYBOARD", storyboard_stage),
                                       ("SOUND", sound_stage),
                                       ("ANIMATION", animation_stage),
                                       ("EDIT", edit_stage),
                                       ("QC", qc_stage))
                    for name, function in stage_functions:
                        ctx.stage = name
                        result = function(ctx)
                        ctx.stage_results[name] = result
                    receipt = _success_receipt(ctx, ctx.stage_results)
                    _write_json(run_dir / "receipt.json", receipt)
                    master = receipt["master"]
                    output_contract = receipt["stages"]["QC"]["voice_output"]
                    recognition = receipt["stages"]["QC"]["recognition"]
                    log.write(f"OK run_id={run_id} master={master['path']} "
                              f"sha256={master['sha256']} bytes={master['bytes']} "
                              f"frames={ctx.total_frames} decode=passed "
                              f"audio_contract={output_contract['status']} "
                              f"recognition={recognition.get('status')} "
                              f"stages={list(receipt['stages'])}")
                    print(f"OK run_id={run_id} master={master['path']} "
                          f"sha256={master['sha256']} bytes={master['bytes']} "
                          f"frames={ctx.total_frames} duration_s="
                          f"{receipt['stages']['QC']['duration_s']} full_decode=passed "
                          f"audio_contract={output_contract['status']} "
                          f"recognition={recognition.get('status')} "
                          f"stages={list(receipt['stages'])}", flush=True)
                    return 0
                except ScheduledError as exc:
                    _remove_master(run_dir)
                    failure = _failure_receipt(ctx, exc)
                    _write_json(run_dir / "receipt.json", failure)
                    log.write(f"FAIL stage={failure['stage']} failure={exc.failure} "
                              f"error={exc.message}")
                    print(f"FAIL stage={failure['stage']} failure={exc.failure} "
                          f"error={exc.message} run_id={run_id}", flush=True)
                    return 1
                except (OSError, ValueError, KeyError, sqlite3.Error,
                        subprocess.SubprocessError) as exc:
                    _remove_master(run_dir)
                    wrapped = ScheduledError("unexpected_error",
                                             f"{type(exc).__name__}: {exc}",
                                             ctx.stage or "UNKNOWN")
                    failure = _failure_receipt(ctx, wrapped)
                    _write_json(run_dir / "receipt.json", failure)
                    log.write(f"FAIL stage={failure['stage']} failure=unexpected_error "
                              f"error={type(exc).__name__}: {exc}")
                    print(f"FAIL stage={failure['stage']} failure=unexpected_error "
                          f"error={type(exc).__name__}: {exc} run_id={run_id}", flush=True)
                    return 1
            except (OSError, ValueError) as exc:
                print(f"FAIL stage=SETUP failure=run_dir_unavailable "
                      f"error={type(exc).__name__}: {exc} run_id={run_id}", flush=True)
                return 1
    finally:
        _release_lock(lock)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(
        prog="scheduled_production",
        description="Studio-free scheduled production of the approved three-shot master.")
    parser.add_argument("--data-dir", type=Path, required=True,
                        help="formal data dir holding the installed plugins and receipts db (read only)")
    parser.add_argument("--source-dir", type=Path, required=True,
                        help="approved source bundle with clips/, audio/, receipt.json and provenance")
    parser.add_argument("--out-root", type=Path, required=True,
                        help="root under which run-<run_id> directories are written")
    args = parser.parse_args(argv)
    try:
        return run(data_dir=args.data_dir, source_dir=args.source_dir,
                   out_root=args.out_root)
    except ScheduledError as exc:
        print(f"FAIL stage={exc.stage or 'UNKNOWN'} failure={exc.failure} "
              f"error={exc.message}", flush=True)
        return 1
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"FAIL stage=UNKNOWN failure=unexpected_error "
              f"error={type(exc).__name__}: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
