"""Deterministic output-sanity gate for generated speech (reusable audio evidence).

The failure this closes: voice.voxcpm2 1.0.0/1.1.0 wrote the model's 48 kHz waveform
into a 16 kHz WAV header. The dialogue played 3x slow and unintelligible, yet the
delivery verdict passed 9/9 because it only checked that an audio stream existed with
the expected sample count; the master duration agreed with its own inflated timeline.
Three deterministic signals already existed and were never cross-checked:

1. text length -> expected speech duration (180 ms/char planning estimate);
2. director plan -> dialogue-window budget per shot;
3. the plugin reply's WAV rate/sample count -> the file's actual WAV header.

This module cross-checks them without any model, and optionally adds a local-ASR
recognition gate. Findings are structured ({code, severity, field, expected, actual,
file, line_index}) so the same evidence is recorded in the receipt/quality block and
can be reused by the delivery verdict instead of growing a second QC path.

Thresholds are broad sanity bands, not creative rules. Measured on the real takes:
    valid voice.voxcpm2 1.1.1 (48 kHz): speech 0.81-1.29x of the 180 ms/char estimate,
    16 kHz-mislabelled 1.0.0:           2.4-4.8x;
    valid dialogue window vs plan:      0.82-0.89x (shot windows);
    mislabelled 1.0.0 window vs plan:   2.4-3.0x.
A dialogue window may legitimately be much *shorter* than the plan (action beats),
so only "window far longer than planned" is a hard failure.

Only hard findings fail closed; softer deviations and a skipped/unavailable ASR are
recorded as advisories. No paid call, no model download, no new platform: stdlib,
production.plugin_dispatch/plugin_registry for the installed ASR plugin, and the
shared production.text_similarity normalization.

The scheduled chain reuses pre-approved audio instead of generating it, so a second
entry point (evaluate_pre_approved_audio) enforces the approved recording contract:
each reused take must still be a 48 kHz mono PCM16 WAV whose header duration and
sample count agree with the approved cue/receipt, and the delivered master audio
must preserve the approved soundtrack's rate/mono/duration/sample contract. On that
path recognition is ADVISORY only -- the audio was approved before the run, so an
ASR transcript can never reject it. pre_approved_summary is the compact additive
evidence block the scheduled delivery verdict records.
"""
from __future__ import annotations

import array
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from production.text_similarity import text_similarity

SCHEMA = "ls5-output-sanity/1"
DEFAULT_SPEECH_MS_PER_CHAR = 180
# Voice stage speech-extent measurement (moved here from the new-work runner so the
# gate and the dialogue window measure the same samples the same way).
SILENCE_ABS_THRESHOLD = 184
SPEECH_EDGE_PAD_MS = 20
MIN_SIGNAL_PEAK = 1000
# Per-line measured speech vs len(text) * ms_per_char. The core retimes each shot to
# the measured dialogue window instead of speeding or truncating voice, so expressive
# VoxCPM2 takes up to ~2.2x are accepted here; the 16 kHz mislabel bug measured 2.4-4.8x
# and still fails closed.
DURATION_HARD_RATIO = (0.5, 2.2)
DURATION_ADVISORY_RATIO = (0.67, 1.35)
RAW_PADDING_ADVISORY_RATIO = 2.2
# Per-shot measured speech vs the director plan duration. Only gross over-plan windows
# are hard; the core extends shot frames to the measured window (never truncates WAV),
# and a long action beat with one short line legitimately has window << plan.
WINDOW_HARD_MAX_RATIO = 1.75
WINDOW_ADVISORY_MAX_RATIO = 1.25
# A delivered master's duration vs the sum of planned shot durations. The timeline is
# max(plan, window) per shot, so a real master is >= the plan; >1.5x means the speech
# inflated the timeline (reusable by the delivery verdict; this slice does not wire it).
MASTER_HARD_MAX_RATIO = 1.5
MASTER_HARD_MIN_RATIO = 0.5
# Recognition: only "every line is unintelligible" fails closed. Known-good measured
# takes: clean TTS 0.667/0.583/1.0/0.4; music master 0.667/0.917/0.818/0.182
# (max 0.917); mislabelled 16 kHz 0.0/0.071/0.0/0.167 (max 0.167).
RECOGNITION_FAIL_MEAN = 0.2
RECOGNITION_FAIL_MAX = 0.35
RECOGNITION_ADVISORY_MEAN = 0.5
ASR_CAPABILITY = "asr.faster_whisper"
ASR_GATE_ENV = "LS5_VOICE_ASR_GATE"
ASR_LANGUAGE = "zh"

REASON_RATE_CONTRACT = "AUDIO_RATE_CONTRACT"
REASON_DURATION_SUSPECT = "AUDIO_DURATION_SUSPECT"
REASON_RECOGNITION_LOW = "AUDIO_RECOGNITION_LOW"
REASON_WAV_INVALID = "AUDIO_WAV_INVALID"
REASON_UNVERIFIED = "AUDIO_CONTRACT_UNVERIFIED"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_wav_header(wav: Path) -> dict[str, int] | None:
    """Rate/sample count straight from the WAV header; None when unreadable."""
    try:
        import wave

        with wave.open(str(wav), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
            channels = handle.getnchannels()
            width = handle.getsampwidth()
    except (OSError, wave.Error):
        return None
    if rate <= 0 or frames <= 0:
        return None
    return {"rate": rate, "frames": frames, "channels": channels,
            "sampwidth": width, "duration_ms": round(frames * 1000 / rate)}


def measure_speech_extent(wav: Path) -> dict[str, int]:
    """Measure the spoken extent of one TTS line (trailing silence is padding).

    The voice plugin writes the whole model output; VoxCPM2 can leave seconds of
    trailing near-silence that is not performance. The last sample above -45 dBFS
    (plus a 20 ms guard) is the line's speech window. Unreadable/too-quiet WAVs keep
    their raw duration rather than inventing a shorter dialogue.
    """
    import wave

    try:
        with wave.open(str(wav), "rb") as handle:
            rate = handle.getframerate()
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            frames = handle.getnframes()
            raw = handle.readframes(frames)
    except (OSError, wave.Error):
        return {}
    if rate <= 0 or channels != 1 or width != 2 or frames <= 0 or len(raw) != frames * 2:
        return {}
    samples = array.array("h")
    samples.frombytes(raw)
    if len(samples) != frames:
        return {}
    peak = max(abs(value) for value in samples)
    raw_ms = round(frames * 1000 / rate)
    if peak < MIN_SIGNAL_PEAK:
        return {"raw_ms": raw_ms, "speech_ms": raw_ms, "peak": peak}
    last = len(samples) - 1
    while last >= 0 and abs(samples[last]) <= SILENCE_ABS_THRESHOLD:
        last -= 1
    if last < 0:
        return {"raw_ms": raw_ms, "speech_ms": raw_ms, "peak": peak}
    pad = int(SPEECH_EDGE_PAD_MS * rate / 1000)
    last = min(len(samples) - 1, last + pad)
    speech_ms = round((last + 1) * 1000 / rate)
    return {"raw_ms": raw_ms, "speech_ms": min(speech_ms, raw_ms), "peak": peak}


def _finding(code: str, severity: str, message: str, *,
             file: str | None = None, field: str | None = None,
             expected: Any = None, actual: Any = None,
             line_index: int | None = None, shot: int | None = None) -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": message,
            "file": file, "field": field, "expected": expected, "actual": actual,
            "line_index": line_index, "shot": shot}


def _contract_of(manifest: Any) -> dict[str, Any] | None:
    if not isinstance(manifest, Mapping):
        return None
    contract = manifest.get("output")
    return dict(contract) if isinstance(contract, Mapping) else None


def _declared_enum(contract: Mapping[str, Any], name: str, *,
                   strings: bool = False) -> list[Any] | None:
    """Declared enum for one output property, or None when the manifest declares none."""
    properties = contract.get("properties")
    schema = properties.get(name) if isinstance(properties, Mapping) else None
    declared = schema.get("enum") if isinstance(schema, Mapping) else None
    if not isinstance(declared, list):
        return None
    if strings:
        values = [value for value in declared if isinstance(value, str)]
    else:
        values = [value for value in declared if _as_int(value) is not None]
    return values or None


def _contract_view(contract: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compact additive view of the declared media contract for the gate evidence."""
    if contract is None:
        return {}
    view: dict[str, Any] = {}
    for name in ("sample_rate", "rate", "channels", "format"):
        declared = _declared_enum(contract, name, strings=name == "format")
        if declared is not None:
            view[name] = declared
    return view


def _check_manifest_contract(reply: Mapping[str, Any], contract: Mapping[str, Any] | None,
                             header: Mapping[str, Any], index: int,
                             wav: str, findings: list[dict[str, Any]]) -> list[str]:
    """Enforce the optional declarative `output` contract against the generated file.

    Declared required fields must appear in the reply; a declared sample_rate/rate enum
    must agree with BOTH the reply and the WAV header; a declared channel enum and
    container/format enum must agree with the generated WAV. Only what the manifest
    declares is enforced, so a plugin (or an old installed manifest) without an `output`
    block takes the exact pre-contract path.
    """
    if contract is None:
        return []
    hard_codes: list[str] = []
    required = contract.get("required")
    required = [name for name in required if isinstance(name, str)] \
        if isinstance(required, list) else []
    missing = [name for name in required if name not in reply]
    if missing:
        hard_codes.append("AUDIO_REPLY_CONTRACT_MISSING")
        findings.append(_finding(
            "AUDIO_REPLY_CONTRACT_MISSING", "hard",
            f"line {index}: plugin reply is missing required output field(s) {missing}",
            file=wav, field=", ".join(missing), expected="declared by manifest output schema",
            actual="absent", line_index=index))

    def violation(field: str, expected: Any, actual: Any, message: str) -> None:
        hard_codes.append("AUDIO_REPLY_CONTRACT_VIOLATION")
        findings.append(_finding(
            "AUDIO_REPLY_CONTRACT_VIOLATION", "hard", f"line {index}: {message}",
            file=wav, field=field, expected=expected, actual=actual, line_index=index))

    sample_rate = _declared_enum(contract, "sample_rate")
    rate = _declared_enum(contract, "rate")
    for name, declared in (("sample_rate", sample_rate), ("rate", rate)):
        if declared is None:
            continue
        reported = _as_int(reply.get(name))
        if reported is not None and reported not in declared:
            violation(name, declared, reported,
                      f"reply {name} {reported} is not in the manifest's declared {declared}")
    rate_contract = sample_rate or rate
    header_rate = _as_int(header.get("rate"))
    if rate_contract is not None and header_rate is not None and header_rate not in rate_contract:
        field = "header.sample_rate" if sample_rate is not None else "header.rate"
        violation(field, rate_contract, header_rate,
                  f"WAV header rate {header_rate} is not in the manifest's declared "
                  f"{rate_contract}")
    channels = _declared_enum(contract, "channels")
    header_channels = _as_int(header.get("channels"))
    if channels is not None and header_channels is not None and header_channels not in channels:
        violation("header.channels", channels, header_channels,
                  f"WAV header has {header_channels} channel(s), not in the manifest's "
                  f"declared {channels}")
    formats = _declared_enum(contract, "format", strings=True)
    if formats is not None and "wav" not in formats:
        violation("format", formats, "wav",
                  f"generated file is a WAV container, not in the manifest's declared "
                  f"{formats}")
    return hard_codes


def _heard_text(reply: Any) -> str:
    if not isinstance(reply, Mapping):
        return ""
    segments = reply.get("segments")
    if isinstance(segments, list):
        return "".join(str(row.get("text") or "") for row in segments
                       if isinstance(row, Mapping))
    return str(reply.get("text") or "")


def _evaluate_recognition(records: list[dict[str, Any]],
                          transcriber: Callable[[Path, str], Any] | None,
                          language: str,
                          skip_reason: str | None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status": "skipped", "available": transcriber is not None,
        "language": language, "per_line": [], "mean": None, "max": None,
        "low_lines": [], "reason": skip_reason, "errors": [],
        "thresholds": {"fail_mean": RECOGNITION_FAIL_MEAN,
                       "fail_max": RECOGNITION_FAIL_MAX,
                       "advisory_mean": RECOGNITION_ADVISORY_MEAN},
    }
    if transcriber is None:
        return base
    usable = [row for row in records if row.get("wav") and row.get("text")
              and row.get("status") == "measured"]
    if not usable:
        return {**base, "reason": "no measurable line to transcribe"}
    per_line: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for row in usable:
        try:
            reply = transcriber(Path(str(row["wav"])), language)
            heard = _heard_text(reply)
            score = text_similarity(str(row["text"]), heard)
            per_line.append({"index": row["index"], "shot": row.get("shot"),
                             "similarity": score, "transcript": heard})
        except Exception as exc:  # advisory by design: ASR failure is not evidence of bad speech
            errors.append({"index": row["index"],
                           "error": f"{type(exc).__name__}: {exc}"[:300]})
    if not per_line:
        return {**base, "reason": "ASR produced no transcript", "errors": errors}
    scores = [row["similarity"] for row in per_line]
    mean = round(sum(scores) / len(scores), 3)
    worst = max(scores)
    low = [row["index"] for row in per_line
           if row["similarity"] < RECOGNITION_FAIL_MAX]
    result = {**base, "per_line": per_line, "errors": errors,
              "mean": mean, "max": worst, "low_lines": low}
    if errors or len(per_line) < len([row for row in records if row.get("text")]):
        result["status"] = "partial"
        result["reason"] = (f"{len(errors)} line(s) failed ASR; no fail-closed decision"
                            if errors else "not every line was transcribed")
        return result
    if mean < RECOGNITION_FAIL_MEAN and worst < RECOGNITION_FAIL_MAX:
        result["status"] = "failed"
        result["reason"] = "aggregate recognition is below the fail band"
    elif mean < RECOGNITION_ADVISORY_MEAN:
        result["status"] = "advisory"
        result["reason"] = "aggregate recognition is weak"
    else:
        result["status"] = "passed"
        result["reason"] = None
    return result


def asr_gate_enabled() -> bool:
    """Formal runs enable the recognition gate unless explicitly disabled for isolation."""
    import os

    value = os.environ.get(ASR_GATE_ENV, "1").strip().lower()
    return value not in ("0", "false", "off", "no")


def resolve_transcriber(data_dir: Path, *, enabled: bool = True
                        ) -> tuple[Callable[[Path, str], dict[str, Any]] | None, str | None]:
    """Return one installed-ASR transcriber (or None + the skip reason).

    The availability decision is recorded, not silently dropped: the gate marks the
    recognition check "skipped" and keeps the deterministic checks authoritative.
    """
    if not enabled:
        return None, f"disabled by {ASR_GATE_ENV}=0"
    from production import plugin_dispatch, plugin_registry

    try:
        selected = plugin_registry.select_plugin(Path(data_dir), ASR_CAPABILITY)
    except (OSError, plugin_registry.PluginError) as exc:
        return None, f"{ASR_CAPABILITY} unavailable: {type(exc).__name__}"
    if selected is None:
        return None, f"{ASR_CAPABILITY} plugin is not installed/enabled"

    def unavailable() -> Any:
        raise RuntimeError(f"{ASR_CAPABILITY} plugin unavailable")

    def transcribe(wav: Path, language: str) -> dict[str, Any]:
        outcome = plugin_dispatch.dispatch(
            Path(data_dir), ASR_CAPABILITY,
            {"audio": str(wav), "language": language}, unavailable)
        reply = outcome.get("result")
        if outcome.get("via") != "plugin" or not isinstance(reply, Mapping):
            raise RuntimeError(f"ASR plugin did not answer: {outcome.get('fallback_reason')}")
        if reply.get("ok") is not True:
            raise RuntimeError(f"ASR plugin rejected the line: {reply.get('error') or reply}")
        return dict(reply)

    return transcribe, None


def evaluate_voice_prep(*, lines: Any, plan_ms_by_shot: Mapping[Any, Any] | None = None,
                        voice_manifest: Mapping[str, Any] | None = None,
                        transcriber: Callable[[Path, str], Any] | None = None,
                        language: str = ASR_LANGUAGE,
                        ms_per_char: int = DEFAULT_SPEECH_MS_PER_CHAR,
                        asr_skip_reason: str | None = None) -> dict[str, Any]:
    """Cross-check TTS WAV headers, durations and (optionally) ASR recognition.

    lines: iterable of {index, shot, wav, text, reply} where reply is the plugin reply
    (or the persisted equivalent: ok/sample_rate/rate/samples/sha256). Returns the
    structured gate result; callers fail closed when result["ok"] is false.
    """
    findings: list[dict[str, Any]] = []
    hard: list[str] = []
    advisories: list[str] = []
    records: list[dict[str, Any]] = []
    shot_totals: dict[int, dict[str, int]] = {}
    contract = _contract_of(voice_manifest)
    if contract is None:
        advisories.append("AUDIO_MANIFEST_CONTRACT_ABSENT")
        findings.append(_finding(
            "AUDIO_MANIFEST_CONTRACT_ABSENT", "advisory",
            "voice plugin manifest declares no output schema; only replay/header checks "
            "and the text/plan budgets are enforced",
            field="manifest.output", expected="object schema", actual="absent"))

    for position, raw_line in enumerate(lines or []):
        line = raw_line if isinstance(raw_line, Mapping) else {}
        index = _as_int(line.get("index"))
        index = position if index is None else index
        shot = _as_int(line.get("shot"))
        wav_path = str(line.get("wav") or "")
        wav = Path(wav_path)
        text = str(line.get("text") or "").strip()
        reply = line.get("reply") if isinstance(line.get("reply"), Mapping) else {}
        header = read_wav_header(wav) if wav_path else None
        if header is None:
            hard.append("AUDIO_WAV_INVALID")
            findings.append(_finding(
                "AUDIO_WAV_INVALID", "hard",
                f"line {index}: WAV header is unreadable ({wav_path or 'no path'})",
                file=wav_path, field="wav", expected="readable PCM WAV",
                actual="unreadable", line_index=index, shot=shot))
            records.append({"index": index, "shot": shot, "wav": wav_path, "text": text,
                            "status": "unreadable", "text_chars": len(text)})
            continue
        measured = measure_speech_extent(wav)
        if not measured:
            hard.append("AUDIO_WAV_LAYOUT")
            findings.append(_finding(
                "AUDIO_WAV_LAYOUT", "hard",
                f"line {index}: {header['rate']} Hz / {header['channels']} ch / "
                f"{header['sampwidth'] * 8}-bit WAV is not measurable mono PCM16",
                file=wav_path, field="wav.layout",
                expected="mono 16-bit PCM", actual=f"{header['channels']}ch/"
                f"{header['sampwidth'] * 8}bit", line_index=index, shot=shot))
            records.append({"index": index, "shot": shot, "wav": wav_path, "text": text,
                            "header": header, "status": "unmeasurable",
                            "text_chars": len(text)})
            continue

        reported_rate = _as_int(reply.get("sample_rate"))
        if reported_rate is None:
            reported_rate = _as_int(reply.get("rate"))
        reported_samples = _as_int(reply.get("samples"))
        actual_sha = _sha256_file(wav)
        record: dict[str, Any] = {
            "index": index, "shot": shot, "wav": wav_path,
            "wav_sha256": actual_sha, "text": text, "text_chars": len(text),
            "header": header, "header_rate": header["rate"],
            "header_frames": header["frames"], "duration_ms": header["duration_ms"],
            "reported_rate": reported_rate, "reported_samples": reported_samples,
            "raw_ms": measured["raw_ms"], "speech_ms": measured["speech_ms"],
            "peak": measured["peak"], "status": "measured",
        }

        if reply.get("ok") is False:
            hard.append("AUDIO_REPLY_REJECTED")
            findings.append(_finding(
                "AUDIO_REPLY_REJECTED", "hard",
                f"line {index}: plugin reply is not ok", file=wav_path,
                field="reply.ok", expected=True, actual=reply.get("ok"),
                line_index=index, shot=shot))
        if reported_rate is None:
            advisories.append("AUDIO_REPLY_RATE_MISSING")
            findings.append(_finding(
                "AUDIO_REPLY_RATE_MISSING", "advisory",
                f"line {index}: plugin reply carries no sample_rate, so the rate can "
                f"only be checked against the duration budget",
                file=wav_path, field="reply.sample_rate", expected="integer",
                actual="absent", line_index=index, shot=shot))
        elif reported_rate != header["rate"]:
            hard.append("AUDIO_RATE_MISMATCH")
            findings.append(_finding(
                "AUDIO_RATE_MISMATCH", "hard",
                f"line {index}: plugin reported {reported_rate} Hz but the WAV header "
                f"says {header['rate']} Hz",
                file=wav_path, field="sample_rate", expected=reported_rate,
                actual=header["rate"], line_index=index, shot=shot))
        if reported_samples is not None and reported_samples != header["frames"]:
            hard.append("AUDIO_SAMPLE_COUNT_MISMATCH")
            findings.append(_finding(
                "AUDIO_SAMPLE_COUNT_MISMATCH", "hard",
                f"line {index}: plugin reported {reported_samples} samples but the WAV "
                f"header says {header['frames']}",
                file=wav_path, field="samples", expected=reported_samples,
                actual=header["frames"], line_index=index, shot=shot))
        reply_sha = reply.get("sha256")
        if isinstance(reply_sha, str) and reply_sha != actual_sha:
            hard.append("AUDIO_SHA_MISMATCH")
            findings.append(_finding(
                "AUDIO_SHA_MISMATCH", "hard",
                f"line {index}: plugin reply sha256 does not match the WAV bytes",
                file=wav_path, field="sha256", expected=reply_sha,
                actual=actual_sha, line_index=index, shot=shot))
        hard.extend(_check_manifest_contract(
            reply, contract, header, index, wav_path, findings))

        expected_ms = len(text) * int(ms_per_char) if text else 0
        speech_ms = measured["speech_ms"]
        raw_ms = measured["raw_ms"]
        record["expected_ms"] = expected_ms
        record["speech_ratio"] = round(speech_ms / expected_ms, 3) if expected_ms else None
        record["raw_ratio"] = round(raw_ms / expected_ms, 3) if expected_ms else None
        if expected_ms <= 0:
            advisories.append("AUDIO_TEXT_MISSING")
            findings.append(_finding(
                "AUDIO_TEXT_MISSING", "advisory",
                f"line {index}: no expected text, so the duration budget cannot be checked",
                file=wav_path, field="text", expected="dialogue text", actual="",
                line_index=index, shot=shot))
        else:
            ratio = speech_ms / expected_ms
            low, high = DURATION_HARD_RATIO
            if ratio < low or ratio > high:
                hard.append("AUDIO_DURATION_SUSPECT")
                findings.append(_finding(
                    "AUDIO_DURATION_SUSPECT", "hard",
                    f"line {index}: measured speech {speech_ms} ms vs expected "
                    f"{expected_ms} ms ({ratio:.2f}x; hard band {low}-{high}x)",
                    file=wav_path, field="speech_ms", expected=expected_ms,
                    actual=speech_ms, line_index=index, shot=shot))
            else:
                soft_low, soft_high = DURATION_ADVISORY_RATIO
                if ratio < soft_low or ratio > soft_high:
                    advisories.append("AUDIO_DURATION_DEVIATION")
                    findings.append(_finding(
                        "AUDIO_DURATION_DEVIATION", "advisory",
                        f"line {index}: speech {speech_ms} ms is {ratio:.2f}x the "
                        f"{expected_ms} ms text budget (soft band {soft_low}-{soft_high}x)",
                        file=wav_path, field="speech_ms", expected=expected_ms,
                        actual=speech_ms, line_index=index, shot=shot))
            if raw_ms / expected_ms > RAW_PADDING_ADVISORY_RATIO:
                advisories.append("AUDIO_RAW_PADDING")
                findings.append(_finding(
                    "AUDIO_RAW_PADDING", "advisory",
                    f"line {index}: raw WAV {raw_ms} ms includes "
                    f"{raw_ms - speech_ms} ms of non-speech padding",
                    file=wav_path, field="raw_ms", expected=expected_ms, actual=raw_ms,
                    line_index=index, shot=shot))
        if measured["peak"] < MIN_SIGNAL_PEAK:
            advisories.append("AUDIO_LOW_SIGNAL")
            findings.append(_finding(
                "AUDIO_LOW_SIGNAL", "advisory",
                f"line {index}: peak {measured['peak']} is near silence; recognition "
                f"may be impossible",
                file=wav_path, field="peak", expected=f">= {MIN_SIGNAL_PEAK}",
                actual=measured["peak"], line_index=index, shot=shot))

        if shot is not None:
            bucket = shot_totals.setdefault(shot, {"raw_ms": 0, "speech_ms": 0, "lines": 0})
            bucket["raw_ms"] += raw_ms
            bucket["speech_ms"] += speech_ms
            bucket["lines"] += 1
        records.append(record)

    plan: dict[int, int] = {}
    for key, value in (plan_ms_by_shot or {}).items():
        shot_number, duration = _as_int(key), _as_int(value)
        if shot_number is not None and duration is not None and duration > 0:
            plan[shot_number] = duration
    window_shots: dict[str, dict[str, Any]] = {}
    if plan:
        for shot, totals in sorted(shot_totals.items()):
            planned = plan.get(shot)
            entry: dict[str, Any] = {"planned_ms": planned, "raw_ms": totals["raw_ms"],
                                     "speech_ms": totals["speech_ms"],
                                     "lines": totals["lines"]}
            if planned is None:
                advisories.append("AUDIO_PLAN_SHOT_MISSING")
                findings.append(_finding(
                    "AUDIO_PLAN_SHOT_MISSING", "advisory",
                    f"shot {shot}: director plan has no duration, window budget unchecked",
                    field="director_plan.duration_ms", expected="positive integer",
                    actual="absent", shot=shot))
            else:
                ratio = totals["speech_ms"] / planned
                entry["speech_ratio"] = round(ratio, 3)
                if ratio > WINDOW_HARD_MAX_RATIO:
                    hard.append("AUDIO_WINDOW_OVER_PLAN")
                    findings.append(_finding(
                        "AUDIO_WINDOW_OVER_PLAN", "hard",
                        f"shot {shot}: dialogue window {totals['speech_ms']} ms vs "
                        f"planned {planned} ms ({ratio:.2f}x; hard max "
                        f"{WINDOW_HARD_MAX_RATIO}x)",
                        field="dialogue_window.speech_ms", expected=planned,
                        actual=totals["speech_ms"], shot=shot))
                elif ratio > WINDOW_ADVISORY_MAX_RATIO:
                    advisories.append("AUDIO_WINDOW_ABOVE_PLAN")
                    findings.append(_finding(
                        "AUDIO_WINDOW_ABOVE_PLAN", "advisory",
                        f"shot {shot}: dialogue window is {ratio:.2f}x the plan",
                        field="dialogue_window.speech_ms", expected=planned,
                        actual=totals["speech_ms"], shot=shot))
            window_shots[str(shot)] = entry
    elif shot_totals:
        advisories.append("AUDIO_PLAN_MISSING")
        findings.append(_finding(
            "AUDIO_PLAN_MISSING", "advisory",
            "no director-plan durations were supplied; window budget unchecked",
            field="director_plan", expected="per-shot duration_ms", actual="absent"))
        for shot, totals in sorted(shot_totals.items()):
            window_shots[str(shot)] = {"planned_ms": None, **totals}

    recognition = _evaluate_recognition(records, transcriber, language, asr_skip_reason)
    if recognition["status"] == "failed":
        hard.append("AUDIO_RECOGNITION_LOW")
        findings.append(_finding(
            "AUDIO_RECOGNITION_LOW", "hard",
            f"aggregate ASR similarity mean {recognition['mean']} / max "
            f"{recognition['max']} is below the fail band "
            f"(mean < {RECOGNITION_FAIL_MEAN} and max < {RECOGNITION_FAIL_MAX})",
            field="recognition", expected={"mean_min": RECOGNITION_FAIL_MEAN,
                                           "max_min": RECOGNITION_FAIL_MAX},
            actual={"mean": recognition["mean"], "max": recognition["max"]}))
    elif recognition["status"] == "partial":
        advisories.append("AUDIO_RECOGNITION_PARTIAL")
        findings.append(_finding(
            "AUDIO_RECOGNITION_PARTIAL", "advisory",
            f"recognition could not cover every line: {recognition.get('reason')}",
            field="recognition", expected="all lines transcribed",
            actual=f"{len(recognition['per_line'])}/{len(records)}"))
    elif recognition["status"] == "advisory":
        advisories.append("AUDIO_RECOGNITION_WEAK")
        findings.append(_finding(
            "AUDIO_RECOGNITION_WEAK", "advisory",
            f"aggregate ASR similarity mean {recognition['mean']} is weak "
            f"(advisory below {RECOGNITION_ADVISORY_MEAN})",
            field="recognition", expected=f">= {RECOGNITION_ADVISORY_MEAN}",
            actual=recognition["mean"]))
    elif recognition["status"] == "skipped":
        advisories.append("AUDIO_RECOGNITION_SKIPPED")
        findings.append(_finding(
            "AUDIO_RECOGNITION_SKIPPED", "advisory",
            f"recognition gate skipped: {recognition.get('reason') or 'ASR unavailable'}",
            field="recognition", expected="local ASR transcript",
            actual="skipped"))

    if not records:
        advisories.append("AUDIO_SANITY_NO_VOICE")
        findings.append(_finding(
            "AUDIO_SANITY_NO_VOICE", "advisory",
            "no voice lines were supplied; the output-sanity gate had nothing to check",
            field="voice", expected="one TTS line", actual="none"))

    unique_hard = list(dict.fromkeys(hard))
    unique_advisory = list(dict.fromkeys(advisories))
    status = "skipped" if not records else ("fail" if unique_hard else "pass")
    return {
        "schema": SCHEMA,
        "generated_at": _now(),
        "ok": not unique_hard,
        "status": status,
        "thresholds": {
            "speech_ms_per_char": int(ms_per_char),
            "duration_hard_ratio": list(DURATION_HARD_RATIO),
            "duration_advisory_ratio": list(DURATION_ADVISORY_RATIO),
            "raw_padding_advisory_ratio": RAW_PADDING_ADVISORY_RATIO,
            "window_hard_max_ratio": WINDOW_HARD_MAX_RATIO,
            "window_advisory_max_ratio": WINDOW_ADVISORY_MAX_RATIO,
            "recognition_fail_mean": RECOGNITION_FAIL_MEAN,
            "recognition_fail_max": RECOGNITION_FAIL_MAX,
            "recognition_advisory_mean": RECOGNITION_ADVISORY_MEAN,
        },
        "lines": records,
        "window": {"shots": window_shots, "planned_shots": sorted(plan)},
        "manifest": {
            "output_contract": "present" if contract is not None else "absent",
            "required": list((contract or {}).get("required") or [])
            if contract is not None else [],
            **({"declared": _contract_view(contract)} if contract is not None else {}),
        },
        "recognition": recognition,
        "findings": findings,
        "hard_failures": unique_hard,
        "advisories": unique_advisory,
    }


# ---------------------------------------------------------------------------
# Pre-approved audio bundle (scheduled chain).
#
# The scheduled chain never synthesizes speech: it reuses the approved 48 kHz
# recordings and the approved soundtrack. The determinism defect this closes is
# the same class S1 closes for generated takes (a 48 kHz waveform labelled
# 16 kHz), but here the contract is the approved recording itself: every approved
# take must still be a 48 kHz mono PCM16 WAV whose header duration agrees with
# the approved cue and whose header sample count agrees with the approved
# receipt. The delivered master's decoded audio must preserve the approved
# soundtrack's rate, channel count, duration and sample count.
#
# Recognition on pre-approved audio is advisory only: the audio was approved
# before this run, so a weak local-ASR transcript is evidence, never a rejection.
# Only the deterministic header/duration contract can hard-fail the chain.
# ---------------------------------------------------------------------------
APPROVED_CONTRACT_RATE = 48000
TAKE_DURATION_TOLERANCE_MS = 120
MASTER_DURATION_TOLERANCE_MS = 250
MASTER_SAMPLE_TOLERANCE = 2048
PRE_APPROVED_MODE = "pre_approved"


def _pre_approved_take(raw: Any, position: int, *, contract_rate: int,
                       tolerance_ms: int, findings: list[dict[str, Any]],
                       hard: list[str]) -> dict[str, Any]:
    """Measure one approved take against the approved 48 kHz recording contract."""
    line = raw if isinstance(raw, Mapping) else {}
    index = _as_int(line.get("index"))
    index = position if index is None else index
    shot = _as_int(line.get("shot"))
    wav_path = str(line.get("wav") or "")
    expected_ms = _as_int(line.get("expected_ms"))
    declared = _as_int(line.get("declared_samples"))
    header = read_wav_header(Path(wav_path)) if wav_path else None
    if header is None:
        hard.append("AUDIO_WAV_INVALID")
        findings.append(_finding(
            "AUDIO_WAV_INVALID", "hard",
            f"approved take {index}: WAV header is unreadable ({wav_path or 'no path'})",
            file=wav_path, field="wav", expected="readable PCM WAV", actual="unreadable",
            line_index=index, shot=shot))
        return {"index": index, "shot": shot, "file": wav_path, "status": "unreadable"}
    record: dict[str, Any] = {
        "index": index, "shot": shot, "file": wav_path,
        "wav_sha256": _sha256_file(Path(wav_path)),
        "header": header, "header_rate": header["rate"],
        "header_frames": header["frames"], "duration_ms": header["duration_ms"],
        "expected_ms": expected_ms, "declared_samples": declared,
        "text": str(line.get("text") or "").strip(), "status": "measured",
    }
    if not measure_speech_extent(Path(wav_path)):
        hard.append("AUDIO_WAV_LAYOUT")
        findings.append(_finding(
            "AUDIO_WAV_LAYOUT", "hard",
            f"approved take {index}: {header['rate']} Hz / {header['channels']} ch / "
            f"{header['sampwidth'] * 8}-bit WAV is not measurable mono PCM16",
            file=wav_path, field="wav.layout", expected="mono 16-bit PCM",
            actual=f"{header['channels']}ch/{header['sampwidth'] * 8}bit",
            line_index=index, shot=shot))
        record["status"] = "unmeasurable"
        return record
    if header["rate"] != contract_rate:
        hard.append("AUDIO_RATE_MISMATCH")
        findings.append(_finding(
            "AUDIO_RATE_MISMATCH", "hard",
            f"approved take {index}: WAV header rate {header['rate']} Hz is not the "
            f"approved {contract_rate} Hz recording contract",
            file=wav_path, field="header.sample_rate", expected=contract_rate,
            actual=header["rate"], line_index=index, shot=shot))
    if declared is not None and declared != header["frames"]:
        hard.append("AUDIO_SAMPLE_COUNT_MISMATCH")
        findings.append(_finding(
            "AUDIO_SAMPLE_COUNT_MISMATCH", "hard",
            f"approved take {index}: WAV header has {header['frames']} samples but the "
            f"approved receipt declares {declared}",
            file=wav_path, field="header.frames", expected=declared,
            actual=header["frames"], line_index=index, shot=shot))
    if expected_ms is not None and expected_ms > 0:
        delta = abs(header["duration_ms"] - expected_ms)
        record["duration_delta_ms"] = delta
        if delta > tolerance_ms:
            hard.append("AUDIO_DURATION_SUSPECT")
            findings.append(_finding(
                "AUDIO_DURATION_SUSPECT", "hard",
                f"approved take {index}: WAV duration {header['duration_ms']} ms does not "
                f"match the approved cue {expected_ms} ms (hard tolerance {tolerance_ms} ms)",
                file=wav_path, field="duration_ms", expected=expected_ms,
                actual=header["duration_ms"], line_index=index, shot=shot))
    return record


def _pre_approved_soundtrack(soundtrack: Any, *, contract_rate: int,
                             tolerance_ms: int, findings: list[dict[str, Any]],
                             hard: list[str]) -> dict[str, Any] | None:
    if soundtrack is None:
        return None
    source = soundtrack if isinstance(soundtrack, Mapping) else {}
    path = str(source.get("wav") or "")
    header = read_wav_header(Path(path)) if path else None
    summary: dict[str, Any] = {"file": path, "expected_ms": _as_int(source.get("expected_ms")),
                               "header": header}
    if header is None:
        hard.append("AUDIO_WAV_INVALID")
        findings.append(_finding(
            "AUDIO_WAV_INVALID", "hard",
            f"approved soundtrack WAV header is unreadable ({path or 'no path'})",
            file=path, field="wav", expected="readable PCM WAV", actual="unreadable"))
        return summary
    if header["rate"] != contract_rate:
        hard.append("AUDIO_RATE_MISMATCH")
        findings.append(_finding(
            "AUDIO_RATE_MISMATCH", "hard",
            f"approved soundtrack header rate {header['rate']} Hz is not the approved "
            f"{contract_rate} Hz recording contract",
            file=path, field="header.sample_rate", expected=contract_rate,
            actual=header["rate"]))
    expected_ms = summary["expected_ms"]
    if expected_ms is not None and expected_ms > 0:
        delta = abs(header["duration_ms"] - expected_ms)
        summary["duration_delta_ms"] = delta
        if delta > tolerance_ms:
            hard.append("AUDIO_DURATION_SUSPECT")
            findings.append(_finding(
                "AUDIO_DURATION_SUSPECT", "hard",
                f"approved soundtrack is {header['duration_ms']} ms but the approved "
                f"timeline is {expected_ms} ms (hard tolerance {tolerance_ms} ms)",
                file=path, field="duration_ms", expected=expected_ms,
                actual=header["duration_ms"]))
    return summary


def _pre_approved_master_audio(master_audio: Any, soundtrack_summary: dict[str, Any] | None,
                               *, contract_rate: int, tolerance_ms: int,
                               findings: list[dict[str, Any]], hard: list[str],
                               advisories: list[str]) -> dict[str, Any] | None:
    if master_audio is None:
        advisories.append("AUDIO_MASTER_AUDIO_UNVERIFIED")
        findings.append(_finding(
            "AUDIO_MASTER_AUDIO_UNVERIFIED", "advisory",
            "the delivered master audio was not measured against the approved soundtrack",
            field="master_audio", expected="decoded PCM header", actual="absent"))
        return None
    source = master_audio if isinstance(master_audio, Mapping) else {}
    sample_rate = _as_int(source.get("sample_rate"))
    channels = _as_int(source.get("channels"))
    frames = _as_int(source.get("frames"))
    duration_ms = _as_int(source.get("duration_ms"))
    summary: dict[str, Any] = {"source": str(source.get("source") or "decoded master audio"),
                               "sample_rate": sample_rate, "channels": channels,
                               "frames": frames, "duration_ms": duration_ms}
    if sample_rate is None or duration_ms is None:
        hard.append("AUDIO_WAV_INVALID")
        findings.append(_finding(
            "AUDIO_WAV_INVALID", "hard",
            "the decoded master audio carries no measurable PCM header",
            file=summary["source"], field="master_audio", expected="PCM header",
            actual="unreadable"))
        return summary
    if sample_rate != contract_rate:
        hard.append("AUDIO_RATE_MISMATCH")
        findings.append(_finding(
            "AUDIO_RATE_MISMATCH", "hard",
            f"delivered master audio is {sample_rate} Hz, not the approved "
            f"{contract_rate} Hz contract",
            file=summary["source"], field="master_audio.sample_rate",
            expected=contract_rate, actual=sample_rate))
    if channels != 1:
        hard.append("AUDIO_WAV_LAYOUT")
        findings.append(_finding(
            "AUDIO_WAV_LAYOUT", "hard",
            f"delivered master audio is {channels}-channel, not mono",
            file=summary["source"], field="master_audio.channels", expected=1,
            actual=channels))
    header = (soundtrack_summary or {}).get("header")
    if isinstance(header, Mapping):
        expected_ms = _as_int(header.get("duration_ms"))
        if expected_ms is not None:
            delta = abs(duration_ms - expected_ms)
            summary["expected_ms"] = expected_ms
            summary["duration_delta_ms"] = delta
            if delta > tolerance_ms:
                hard.append("AUDIO_DURATION_SUSPECT")
                findings.append(_finding(
                    "AUDIO_DURATION_SUSPECT", "hard",
                    f"delivered master audio is {duration_ms} ms but the approved "
                    f"soundtrack is {expected_ms} ms (hard tolerance {tolerance_ms} ms)",
                    file=summary["source"], field="master_audio.duration_ms",
                    expected=expected_ms, actual=duration_ms))
        expected_frames = _as_int(header.get("frames"))
        if frames is not None and expected_frames is not None \
                and abs(frames - expected_frames) > MASTER_SAMPLE_TOLERANCE:
            hard.append("AUDIO_SAMPLE_COUNT_MISMATCH")
            findings.append(_finding(
                "AUDIO_SAMPLE_COUNT_MISMATCH", "hard",
                f"delivered master audio has {frames} samples but the approved "
                f"soundtrack has {expected_frames}",
                file=summary["source"], field="master_audio.frames",
                expected=expected_frames, actual=frames))
    return summary


def evaluate_pre_approved_audio(
        *,
        takes: Any,
        soundtrack: Any = None,
        master_audio: Any = None,
        delivered: Any = None,
        contract_rate: int = APPROVED_CONTRACT_RATE,
        take_duration_tolerance_ms: int = TAKE_DURATION_TOLERANCE_MS,
        master_duration_tolerance_ms: int = MASTER_DURATION_TOLERANCE_MS,
        transcriber: Callable[[Path, str], Any] | None = None,
        language: str = ASR_LANGUAGE,
        asr_skip_reason: str | None = None) -> dict[str, Any]:
    """Validate the reused approved audio and the delivered master audio contract.

    takes: {index, shot, wav, expected_ms, declared_samples, text}; the text is used
    for recognition only. soundtrack: {wav, expected_ms}. master_audio: the decoded
    delivered audio header {sample_rate, channels, frames, duration_ms, source}.
    delivered: optional recognition rows for the delivered master dialogue windows
    {index, shot, wav, text}; they fall back to the approved takes. Returns the
    structured evidence block; callers fail closed when result["ok"] is false.
    """
    findings: list[dict[str, Any]] = []
    hard: list[str] = []
    advisories: list[str] = []
    rate = _as_int(contract_rate) or APPROVED_CONTRACT_RATE
    records = [_pre_approved_take(row, position, contract_rate=rate,
                                  tolerance_ms=int(take_duration_tolerance_ms),
                                  findings=findings, hard=hard)
               for position, row in enumerate(takes or [])]
    soundtrack_summary = _pre_approved_soundtrack(
        soundtrack, contract_rate=rate,
        tolerance_ms=int(master_duration_tolerance_ms), findings=findings, hard=hard)
    master_summary = _pre_approved_master_audio(
        master_audio, soundtrack_summary, contract_rate=rate,
        tolerance_ms=int(master_duration_tolerance_ms), findings=findings, hard=hard,
        advisories=advisories)

    if delivered is not None:
        rows = [row for row in delivered if isinstance(row, Mapping)]
    else:
        rows = [{"index": row.get("index"), "shot": row.get("shot"),
                 "wav": row.get("file"), "text": row.get("text"), "status": "measured"}
                for row in records
                if row.get("status") == "measured" and row.get("text")]
    recognition = _evaluate_recognition(rows, transcriber, language, asr_skip_reason)
    recognition = {**recognition, "mode": "advisory", "gate": "advisory",
                   "applies_to": ("delivered_master_dialogue" if delivered is not None
                                  else "approved_dialogue")}
    status = recognition.get("status")
    if status in ("failed", "advisory", "partial", "skipped"):
        code = {"failed": "AUDIO_RECOGNITION_ADVISORY",
                "advisory": "AUDIO_RECOGNITION_WEAK",
                "partial": "AUDIO_RECOGNITION_PARTIAL",
                "skipped": "AUDIO_RECOGNITION_SKIPPED"}[status]
        advisories.append(code)
        findings.append(_finding(
            code, "advisory",
            f"pre-approved audio: recognition {status} "
            f"(mean {recognition.get('mean')}, max {recognition.get('max')}) is advisory "
            f"only and never fails the scheduled chain",
            field="recognition", expected="informational",
            actual={"status": status, "mean": recognition.get("mean"),
                    "max": recognition.get("max")}))

    measurable = bool(records) or soundtrack_summary is not None or master_summary is not None
    if not measurable:
        advisories.append("AUDIO_SANITY_NO_AUDIO")
        findings.append(_finding(
            "AUDIO_SANITY_NO_AUDIO", "advisory",
            "no approved or delivered audio was supplied; the output-sanity gate had "
            "nothing to check", field="audio", expected="approved takes",
            actual="none"))
    unique_hard = list(dict.fromkeys(hard))
    unique_advisory = list(dict.fromkeys(advisories))
    return {
        "schema": SCHEMA,
        "generated_at": _now(),
        "mode": PRE_APPROVED_MODE,
        "ok": not unique_hard,
        "status": "skipped" if not measurable else ("fail" if unique_hard else "pass"),
        "contract_rate": rate,
        "thresholds": {
            "contract_rate": rate,
            "take_duration_tolerance_ms": int(take_duration_tolerance_ms),
            "master_duration_tolerance_ms": int(master_duration_tolerance_ms),
            "master_sample_tolerance": MASTER_SAMPLE_TOLERANCE,
            "recognition_mode": "advisory",
            "recognition_fail_mean": RECOGNITION_FAIL_MEAN,
            "recognition_fail_max": RECOGNITION_FAIL_MAX,
        },
        "takes": records,
        "soundtrack": soundtrack_summary,
        "master_audio": master_summary,
        "recognition": recognition,
        "findings": findings,
        "hard_failures": unique_hard,
        "advisories": unique_advisory,
    }


def pre_approved_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """Compact pre-approved audio evidence for receipts/verdicts (full block on disk)."""
    recognition = result.get("recognition") or {}

    def rows(key: str) -> list[dict[str, Any]]:
        return [row for row in result.get(key) or [] if isinstance(row, Mapping)]

    return {
        "schema": SCHEMA,
        "mode": result.get("mode"),
        "ok": result.get("ok"),
        "status": result.get("status"),
        "contract_rate": result.get("contract_rate"),
        "thresholds": result.get("thresholds"),
        "hard_failures": list(result.get("hard_failures") or []),
        "advisories": list(result.get("advisories") or []),
        "takes": [{"index": row.get("index"), "shot": row.get("shot"),
                   "file": row.get("file"), "header_rate": row.get("header_rate"),
                   "header_frames": row.get("header_frames"),
                   "duration_ms": row.get("duration_ms"),
                   "expected_ms": row.get("expected_ms"),
                   "declared_samples": row.get("declared_samples"),
                   "duration_delta_ms": row.get("duration_delta_ms"),
                   "status": row.get("status")} for row in rows("takes")],
        "soundtrack": result.get("soundtrack"),
        "master_audio": result.get("master_audio"),
        "recognition": {
            "status": recognition.get("status"),
            "available": recognition.get("available"),
            "mode": recognition.get("mode"),
            "gate": recognition.get("gate"),
            "applies_to": recognition.get("applies_to"),
            "mean": recognition.get("mean"), "max": recognition.get("max"),
            "low_lines": recognition.get("low_lines"),
            "reason": recognition.get("reason"),
            "per_line": [{"index": row.get("index"), "shot": row.get("shot"),
                          "similarity": row.get("similarity")}
                         for row in recognition.get("per_line") or []
                         if isinstance(row, Mapping)],
            "errors": list(recognition.get("errors") or []),
        },
        "findings": [row for row in result.get("findings") or []
                     if isinstance(row, Mapping)],
    }


def failure_reason(result: Mapping[str, Any]) -> str:
    """Map the first hard finding to one stable AutoStageError reason code."""
    for code in result.get("hard_failures") or []:
        if code in ("AUDIO_WAV_INVALID", "AUDIO_WAV_LAYOUT"):
            return REASON_WAV_INVALID
        if code.startswith(("AUDIO_RATE", "AUDIO_REPLY", "AUDIO_SAMPLE", "AUDIO_SHA")):
            return REASON_RATE_CONTRACT
        if code.startswith(("AUDIO_DURATION", "AUDIO_WINDOW", "AUDIO_RAW",
                            "AUDIO_MASTER_DURATION")):
            return REASON_DURATION_SUSPECT
        if code.startswith("AUDIO_RECOGNITION"):
            return REASON_RECOGNITION_LOW
    return REASON_UNVERIFIED


def failure_message(result: Mapping[str, Any], *, evidence: str | None = None) -> str:
    """One bounded, evidence-carrying message for the job failure row."""
    hard = [row for row in result.get("findings") or []
            if row.get("severity") == "hard"]
    parts = []
    for row in hard[:3]:
        location = row.get("file") or ""
        if row.get("line_index") is not None:
            location = f"line {row['line_index']} {location}".strip()
        detail = row.get("message") or row.get("code")
        parts.append(f"{row.get('code')}: {detail}" + (f" [{location}]" if location else ""))
    if len(hard) > 3:
        parts.append(f"+{len(hard) - 3} more hard finding(s)")
    text = ("voice output sanity failed ("
            + ", ".join(result.get("hard_failures") or ["UNKNOWN"]) + "): "
            + "; ".join(parts))
    if evidence:
        text += f"; evidence: {evidence}"
    return text[:900]


def recognition_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """Aggregate recognition evidence (per-line scores stay in the gate result)."""
    recognition = result.get("recognition") or {}
    return {key: recognition.get(key) for key in
            ("status", "available", "mean", "max", "low_lines", "reason")}


def summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """Compact evidence block for stage/receipt/quality records."""
    recognition = result.get("recognition") or {}
    return {
        "schema": SCHEMA,
        "ok": result.get("ok"),
        "status": result.get("status"),
        "hard_failures": list(result.get("hard_failures") or []),
        "advisories": list(result.get("advisories") or []),
        "thresholds": result.get("thresholds"),
        "lines": [{"index": row.get("index"), "shot": row.get("shot"),
                   "header_rate": row.get("header_rate"),
                   "reported_rate": row.get("reported_rate"),
                   "raw_ms": row.get("raw_ms"), "speech_ms": row.get("speech_ms"),
                   "expected_ms": row.get("expected_ms"),
                   "speech_ratio": row.get("speech_ratio"),
                   "recognized": next((item.get("similarity") for item in
                                       recognition.get("per_line") or []
                                       if item.get("index") == row.get("index")), None)}
                  for row in result.get("lines") or []],
        "window": result.get("window"),
        "manifest": result.get("manifest"),
        "recognition": {
            "status": recognition.get("status"),
            "available": recognition.get("available"),
            "mean": recognition.get("mean"),
            "max": recognition.get("max"),
            "low_lines": recognition.get("low_lines"),
            "reason": recognition.get("reason"),
            "per_line": recognition.get("per_line"),
        },
    }


def evaluate_master_duration(*, actual_ms: int, plan_ms_by_shot: Mapping[Any, Any],
                             label: str = "master") -> dict[str, Any]:
    """Whole-file duration vs the plan sum; reusable by the delivery-verdict slice.

    The formal timeline is max(plan, dialogue window) per shot, so a valid master is
    never shorter than the plan and should not exceed the plan by more than half.
    """
    plan_total = 0
    for value in plan_ms_by_shot.values():
        duration = _as_int(value)
        if duration is not None and duration > 0:
            plan_total += duration
    findings: list[dict[str, Any]] = []
    if plan_total <= 0:
        return {"schema": SCHEMA, "ok": True, "status": "skipped",
                "actual_ms": actual_ms, "plan_ms": None, "ratio": None,
                "findings": [], "hard_failures": []}
    ratio = actual_ms / plan_total
    hard = []
    if ratio > MASTER_HARD_MAX_RATIO:
        hard.append("AUDIO_MASTER_DURATION_SUSPECT")
        findings.append(_finding(
            "AUDIO_MASTER_DURATION_SUSPECT", "hard",
            f"{label} {actual_ms} ms vs planned shots {plan_total} ms "
            f"({ratio:.2f}x; hard max {MASTER_HARD_MAX_RATIO}x)",
            field="duration_ms", expected=plan_total, actual=actual_ms))
    elif ratio < MASTER_HARD_MIN_RATIO:
        hard.append("AUDIO_MASTER_DURATION_SUSPECT")
        findings.append(_finding(
            "AUDIO_MASTER_DURATION_SUSPECT", "hard",
            f"{label} {actual_ms} ms is only {ratio:.2f}x the planned {plan_total} ms "
            f"(hard min {MASTER_HARD_MIN_RATIO}x)",
            field="duration_ms", expected=plan_total, actual=actual_ms))
    return {"schema": SCHEMA, "ok": not hard,
            "status": "fail" if hard else "pass",
            "actual_ms": actual_ms, "plan_ms": plan_total,
            "ratio": round(ratio, 3), "findings": findings,
            "hard_failures": hard}


def load_plan_ms_by_shot(path: Path) -> dict[int, int]:
    """Read per-shot duration_ms from a director plan JSON (empty when unavailable)."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    shots = document.get("shots") if isinstance(document, dict) else None
    if not isinstance(shots, list):
        return {}
    plan: dict[int, int] = {}
    for position, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            continue
        number = _as_int(shot.get("shot")) or position
        duration = _as_int(shot.get("duration_ms"))
        if duration is not None and duration > 0:
            plan[number] = duration
    return plan
