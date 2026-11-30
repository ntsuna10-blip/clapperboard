"""Locally transcribe original fallback clips and persist per-shot audio evidence."""

import argparse
from difflib import SequenceMatcher
from hashlib import file_digest
import json
from pathlib import Path
import subprocess

from faster_whisper import WhisperModel
import numpy as np

try:  # normal package import (tests, production callers)
    from production.text_similarity import normalize_text as normalize
except ImportError:  # direct script execution: production/ is sys.path[0]
    from text_similarity import normalize_text as normalize


ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = ROOT / ".tools" / "faster-whisper-small" / "536b0662742c02347bc0e980a01041f333bce120"


def transcribe(clip, model, ffmpeg):
    raw = subprocess.check_output([str(ffmpeg), "-v", "error", "-nostdin", "-i", str(clip), "-map", "0:a:0",
                                   "-t", "5", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], timeout=15)
    spans, _ = model.transcribe(np.frombuffer(raw, dtype="<f4"), language="zh", condition_on_previous_text=False,
                                beam_size=3, word_timestamps=True)
    return [{"start": max(span.start, 0), "end": min(5, span.end), "text": span.text.strip()}
            for span in spans if span.text.strip()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--script", type=Path, required=True, help="Frozen shot and dialogue JSON from the LS4 production plan")
    args = parser.parse_args()
    draft = json.loads(args.script.read_bytes())
    shot_directories = args.run / "shots"
    needs_review = [row for row in draft if row["dialogue"] and
                    (shot_directories / f'''shot-{row["shot"]:02}''' / "verified.json").is_file()]
    model = None
    flags = []
    for row in needs_review:
        number = row["shot"]
        stage = shot_directories / f"shot-{number:02}"
        source = stage / "video.mp4"
        receipt = json.loads((stage / "verified.json").read_bytes())
        with source.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != receipt["sha256"]:
                raise ValueError("Audio source changed")
        report = stage / "audio-review.json"
        if report.exists():
            audio = json.loads(report.read_bytes())
            if (audio["operation_id"], audio["source_sha256"], audio["expected"]) != (
                    receipt["operation_id"], receipt["sha256"], row["dialogue"]):
                raise ValueError("Original audio receipt no longer matches the clip")
        else:
            if model is None:
                model = WhisperModel(str(WEIGHTS), device="cpu", compute_type="int8", cpu_threads=2,
                                     local_files_only=True)
            spans = transcribe(source, model, args.ffmpeg)
            expected = "".join(line.partition("：")[2] for line in row["dialogue"].splitlines())
            heard = "".join(span["text"] for span in spans)
            score = round(SequenceMatcher(None, normalize(expected), normalize(heard)).ratio(), 3)
            audio = {"operation_id": receipt["operation_id"], "source_sha256": receipt["sha256"],
                     "expected": row["dialogue"], "spans": spans, "text_similarity": score}
            with report.open("x", encoding="utf-8") as file:
                json.dump(audio, file, ensure_ascii=False, indent=2)
        if audio["text_similarity"] < .8:
            flags.append(number)
    print(json.dumps({"audited": len(needs_review), "dialogue_candidates_for_review": flags}))


if __name__ == "__main__":
    main()
