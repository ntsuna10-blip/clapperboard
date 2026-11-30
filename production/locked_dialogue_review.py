"""Audit the exact picture-independent dialogue that will enter the MOVA edit."""

import argparse
from contextlib import closing
from difflib import SequenceMatcher
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4, uuid5


REVISION = 1
FPS = 24
SECONDS = 5
RATE = 16000
MAX_RETAKE_SAMPLES = RATE * SECONDS - RATE // 5
POLICY_VERSION = "zh-audio-evidence-v1"
# These observations are produced from ASR, not independent audio evidence.
RETAKE_FLAGS = {"confirmed_missing_line", "confirmed_silence", "confirmed_wrong_role"}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def assess(expected, heard, language, probability):
    if not expected:
        return (["unexpected_speech"] if heard else []), None
    if not heard:
        return ["missing_speech"], 0.0
    joined = "".join(expected)
    score = round(SequenceMatcher(None, joined, heard, autojunk=False).ratio(), 3)
    findings = []
    if probability < 0.75:
        findings.append("language_uncertain")
    elif language != "zh":
        findings.append("non_mandarin_candidate")
    if any(line and heard.count(line) > expected.count(line) for line in set(expected)):
        findings.append("repeated_line")
    if score < 0.8:
        findings.append("script_mismatch")
    return findings, score


def transcribe(model, samples, expected):
    from production.text_similarity import normalize_text as normalize

    segments, info = model.transcribe(samples, language=None, beam_size=3,
                                      condition_on_previous_text=False, vad_filter=True, word_timestamps=True)
    spans = [{"start": round(span.start, 3), "end": round(span.end, 3), "text": span.text.strip()}
             for span in segments if span.text.strip()]
    heard = normalize("".join(item["text"] for item in spans))
    flags, score = assess([normalize(line) for line in expected], heard, info.language, info.language_probability)
    if spans and not flags and score != 1:
        flags.append("words_need_listening")
    return {"spans": spans, "language": info.language, "language_probability": round(info.language_probability, 3),
            "text_similarity": score, "flags": flags, "warnings": list(flags),
            "policy_version": POLICY_VERSION, "expected": list(expected),
            "transcript": "".join(item["text"] for item in spans), "normalized_asr": heard,
            "normalized_expected": [normalize(line) for line in expected]}


def decode(ffmpeg, wav):
    import numpy as np

    raw = subprocess.check_output([
        str(ffmpeg), "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-i", str(wav),
        "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-",
    ], timeout=30)
    return np.frombuffer(raw, dtype="<f4")


def review(dialogue, output, ffmpeg):
    from production.last_day_audio_scan import WEIGHTS, WhisperModel

    manifest = dialogue / "dialogue.json"
    locked = json.loads(manifest.read_bytes())
    wav = dialogue / "dialogue.wav"
    if locked["status"] != "DIALOGUE_LOCKED" or locked["files"]["dialogue.wav"] != digest(wav):
        raise ValueError("Locked dialogue WAV differs from its receipt")
    if locked["shots"] != list(range(1, len(locked["shots"]) + 1)):
        raise ValueError("Dialogue shots must follow the locked timeline")
    binding = {"dialogue_manifest_sha256": digest(manifest), "wav_sha256": locked["files"]["dialogue.wav"],
               "story_sha256": locked["story_sha256"], "revision": REVISION, "asr_revision": WEIGHTS.name}
    if output.exists():
        archived = json.loads(output.read_bytes())
        if archived["binding"] != binding:
            raise ValueError("Dialogue review binding changed")
        return archived
    samples = decode(ffmpeg, wav)
    shot_size = RATE * SECONDS
    if len(samples) != len(locked["shots"]) * shot_size:
        raise ValueError("Dialogue sample count differs from the locked timeline")
    model = WhisperModel(str(WEIGHTS), device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)
    reviewed = []
    for number in locked["shots"]:
        first = (number - 1) * shot_size
        cues = sorted((cue for cue in locked["bindings"] if cue["shot"] == number), key=lambda cue: cue["line"])
        expected = [cue["text"] for cue in cues]
        report = transcribe(model, samples[first:first + shot_size], expected)
        reviewed.append({"shot": number, "first_frame": (number - 1) * SECONDS * FPS, "expected": expected,
                         "take_ids": [cue["operation"] for cue in cues], **report})
    report = {"status": "LOCAL_DIALOGUE_SCREEN_COMPLETE", "binding": binding, "shots": reviewed}
    with TemporaryDirectory(prefix=".dialogue-screen-", dir=output.parent) as temporary:
        result = Path(temporary) / "screen.json"
        result.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        result.rename(output)
    return report


def candidate_leases(takes, rows):
    """Read original GPU lease evidence without claiming a job or changing its receipt."""
    path = takes.parent / "receipts.sqlite3"
    operations = [row["candidate_operation_id"] for row in rows]
    if not operations:
        return {}
    placeholders = ",".join("?" for _ in operations)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return {operation: (active, outcome) for operation, active, outcome in db.execute(
            f"SELECT operation_id, is_active, outcome FROM gpu_operations_v1 WHERE operation_id IN ({placeholders})",
            operations)}


def retake_state(receipt, lease):
    if lease == (0, "FAILED") and receipt.get("terminal") != "COMPLETED":
        return receipt.get("terminal") or "FAILED"
    if lease == (0, "COMPLETED") and receipt.get("terminal") == "COMPLETED":
        return "COMPLETED"
    if lease or receipt.get("terminal") or receipt.get("claim") == "CLAIMED":
        return "RECONCILE_ORIGINAL"
    return receipt.get("claim") or "WAITING_FOR_CANDIDATE"


def recovery_candidates(plan, results):
    """Allow one new seed after a proven failed take or a clear script mismatch."""
    by_operation = {record["operation_id"]: record for record in results}
    candidates = []
    for row in plan["candidates"]:
        original = row["candidate_operation_id"]
        observed = by_operation.get(original, {})
        status = observed.get("status")
        if not row["voice_reference"] or not (
            status in {"FAILED", "TIMED_OUT"}
            or status == "NEEDS_LISTENING" and RETAKE_FLAGS.intersection(observed.get("flags", []))
        ):
            continue
        candidates.append({**row, "candidate_operation_id": str(uuid5(UUID(original), "ls4-dialogue-recovery-v1")),
                           "seed": row["seed"] + 97, "previous_candidate_operation_id": original})
    return candidates


def compare_retakes(staged, takes, ffmpeg):
    from production.last_day_audio_scan import WEIGHTS, WhisperModel

    model = None
    result = []
    leases = candidate_leases(takes, staged["candidates"])
    for row in staged["candidates"]:
        operation = row["candidate_operation_id"]
        directory = takes / f"vox-{operation}"
        receipt = directory / "receipt.json"
        state = json.loads(receipt.read_bytes()) if receipt.exists() else {}
        status = retake_state(state, leases.get(operation))
        if status != "COMPLETED":
            result.append({"shot": row["shot"], "operation_id": operation,
                           "status": status})
            continue
        cue = json.loads((directory / "cue.json").read_bytes())
        audio = directory / "original.wav"
        reference = takes / f'vox-{row["voice_reference"]}' / "original.wav"
        if (state["operation_id"] != operation or state["sha256"] != digest(audio)
                or cue["story_sha256"] != staged["binding"]["story_sha256"]
                or any(cue[key] != row[key] for key in ("shot", "line", "speaker", "text", "seed"))
                or Path(cue["reference"]).resolve() != reference.resolve()
                or digest(reference) != row["voice_reference_sha256"]):
            raise ValueError("Retake result differs from the frozen candidate plan")
        evidence = directory / "locked-dialogue-candidate-screen.json"
        binding = {"audio_sha256": state["sha256"], "source_operation_id": operation, "asr_revision": WEIGHTS.name,
                   "review_revision": REVISION, "expected": row["text"]}
        if evidence.exists():
            report = json.loads(evidence.read_bytes())
            if report["binding"] != binding:
                raise ValueError("Retake review binding changed")
        else:
            if model is None:
                model = WhisperModel(str(WEIGHTS), device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)
            samples = decode(ffmpeg, audio)
            checks = transcribe(model, samples, [row["text"]])
            if len(samples) > MAX_RETAKE_SAMPLES:
                checks["flags"].append("exceeds_shot_duration")
            report = {"binding": binding, **checks}
            with TemporaryDirectory(prefix=".dialogue-retake-screen-", dir=directory) as temporary:
                path = Path(temporary) / "screen.json"
                path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                path.rename(evidence)
        result.append({"shot": row["shot"], "operation_id": operation, "status": "NEEDS_LISTENING" if report["flags"]
                       else "ASR_MATCH", "flags": report["flags"], "evidence": str(evidence)})
    return result


def prepare_retakes(dialogue, evidence, takes, output):
    from collections import defaultdict

    screen = json.loads(evidence.read_bytes())
    source = json.loads((dialogue / "dialogue.json").read_bytes())
    if (screen["binding"]["dialogue_manifest_sha256"] != digest(dialogue / "dialogue.json")
            or screen["binding"]["wav_sha256"] != digest(dialogue / "dialogue.wav")):
        raise ValueError("Dialogue screen is stale")
    bound = {cue["operation"]: cue for cue in source["bindings"]}
    references = defaultdict(list)
    selected = {}
    for row in screen["shots"]:
        for take in row["take_ids"]:
            folder = takes / f"vox-{take}"
            cue = json.loads((folder / "cue.json").read_bytes())
            receipt = json.loads((folder / "receipt.json").read_bytes())
            original = bound[take]
            if (cue["story_sha256"] != source["story_sha256"] or cue["text"] != original["text"]
                    or cue["shot"] != original["shot"] or cue["line"] != original["line"]
                    or receipt["operation_id"] != take or receipt["terminal"] != "COMPLETED"
                    or receipt["sha256"] != digest(folder / "original.wav")):
                raise ValueError("Original selected dialogue take changed")
            selected[take] = cue
            if not RETAKE_FLAGS.intersection(row["flags"]):
                references[cue["speaker"]].append((take, receipt["sha256"]))
    binding = {"review_sha256": digest(evidence), "story_sha256": source["story_sha256"]}
    prior = None
    if output.exists():
        prior = json.loads(output.read_bytes())
        if prior["binding"] != binding:
            raise ValueError("Dialogue retake plan has a different source")
    rows = []
    for row in screen["shots"]:
        if not RETAKE_FLAGS.intersection(row["flags"]):
            continue
        for take in row["take_ids"]:
            cue = selected[take]
            candidates = references[cue["speaker"]]
            reference = candidates[0] if candidates else (None, None)
            rows.append({"shot": row["shot"], "line": cue["line"], "speaker": cue["speaker"], "text": cue["text"],
                         "original_take": take, "seed": 1219,
                         "voice_reference": reference[0], "voice_reference_sha256": reference[1]})
    if prior is not None:
        originals = [{key: value for key, value in row.items() if key != "candidate_operation_id"} for row in prior["candidates"]]
        operations = [row["candidate_operation_id"] for row in prior["candidates"]]
        if (originals != rows or len(set(operations)) != len(operations)
                or any(str(UUID(operation)) != operation for operation in operations)):
            raise ValueError("Frozen dialogue retake plan changed")
        return prior
    for row in rows:
        row["candidate_operation_id"] = str(uuid4())
    report = {"status": "RETAKE_CANDIDATES_STAGED", "binding": binding, "candidates": rows}
    with TemporaryDirectory(prefix=".dialogue-retake-", dir=output.parent) as temporary:
        result = Path(temporary) / "retakes.json"
        result.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        result.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dialogue", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--takes", type=Path)
    parser.add_argument("--retake-plan", type=Path)
    parser.add_argument("--compare-retakes", action="store_true")
    parser.add_argument("--compare-recovery", action="store_true")
    args = parser.parse_args()
    if bool(args.takes) != bool(args.retake_plan):
        parser.error("--takes and --retake-plan must be used together")
    if args.compare_retakes and not args.retake_plan:
        parser.error("--compare-retakes requires --retake-plan")
    if args.compare_recovery and not args.compare_retakes:
        parser.error("--compare-recovery requires --compare-retakes")
    result = review(args.dialogue.resolve(strict=True), args.output.resolve(), args.ffmpeg.resolve(strict=True))
    summary = {"status": result["status"], "reviewed": len(result["shots"]),
               "flagged": [{"shot": row["shot"], "flags": row["flags"]} for row in result["shots"] if row["flags"]]}
    if args.retake_plan:
        staged = prepare_retakes(args.dialogue, args.output, args.takes, args.retake_plan)
        summary["retake_shots"] = sorted({item["shot"] for item in staged["candidates"]})
        if args.compare_retakes:
            summary["retake_results"] = compare_retakes(staged, args.takes, args.ffmpeg)
            if args.compare_recovery:
                recovery = recovery_candidates(staged, summary["retake_results"])
                summary["recovery_results"] = compare_retakes({**staged, "candidates": recovery}, args.takes, args.ffmpeg)
    print(json.dumps(summary))
