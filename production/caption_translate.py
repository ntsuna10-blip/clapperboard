"""Local Gemma translation of locked Taiwan Mandarin dialogue into English subtitle lines."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

from episode_animatic import bounded_read

ROOT = Path(__file__).resolve().parents[1]
PROMPT_VERSION = "zh-hant-en-subtitle-v1"
RECEIPT = "captions-en.json"
CONTEXT = 3
# One short subtitle sentence: printable ASCII without ASS/HTML markup characters.
GRAMMAR = ("root ::= [A-Za-z0-9\\x22'(] [A-Za-z0-9 .,!?'\\x22():;&%$#*/+=~_-]{0,79}")


class TranslationWaiting(ValueError):
    pass


def model_files():
    from ls5_paths import VISION_ROOT
    from vision_two_stage import GEMMA_FILES
    return VISION_ROOT, [VISION_ROOT / "llama-b12532" / "llama-server.exe",
                         *(VISION_ROOT / "gemma-4-12b" / name for name in GEMMA_FILES)]


def missing_runtime():
    _, files = model_files()
    return ["TRANSLATION_MODEL"] if any(not path.is_file() for path in files) else []


def binding(operation, cues):
    from production.story_queue import child_id
    return {"operation_id": child_id(operation, "captions:en"), "prompt_version": PROMPT_VERSION,
            "lines": [{"shot": cue.shot, "speaker": cue.speaker, "text": cue.text} for cue in cues]}


def prompt(lines, index):
    spoken = [f"{line['speaker']}: {''.join(line['text'].split())}" for line in lines]
    before = spoken[max(0, index - CONTEXT):index]
    after = spoken[index + 1:index + 1 + CONTEXT]
    return (
        "You subtitle a short animated film. Translate Taiwan Mandarin dialogue into natural, concise English "
        "that a viewer can read in the same time. Keep the meaning, tone and character names. "
        "Output only the English subtitle, no quotes around it, no notes.\n"
        + ("Earlier lines:\n" + "\n".join(before) + "\n" if before else "")
        + ("Later lines:\n" + "\n".join(after) + "\n" if after else "")
        + f"Line to translate ({spoken[index]}):\n{''.join(lines[index]['text'].split())}\nEnglish subtitle:"
    )


def ask(port, key, alias, text, max_tokens=48):
    from local_vision_review import request
    payload = json.dumps({"model": alias, "temperature": 0, "max_tokens": max_tokens, "grammar": GRAMMAR,
                          "messages": [{"role": "user", "content": text}]}).encode()
    status, output = request(port, key, "/v1/chat/completions", payload, timeout=120)
    if status != 200:
        raise RuntimeError(f"Local translation HTTP {status}")
    return output["choices"][0]["message"]["content"]


def subtitle(port, key, alias, lines, index):
    from production.story_quality import english_caption, wrap_english
    question = prompt(lines, index)
    for attempt in range(2):
        answer = " ".join(ask(port, key, alias, question).split())
        try:
            folded = wrap_english(answer)
        except ValueError:
            question += "\n(Keep it under 70 characters.)"
            continue
        if english_caption(folded):
            return folded, attempt
    raise ValueError(f"Shot {lines[index]['shot']}: English subtitle did not fit two lines after one retry")


def worker(data_dir, operation, request_path, output_path):
    from local_vision_review import ModelAdmissionDeferred, local_model
    from vision_two_stage import GEMMA, profile

    request = json.loads(bounded_read(request_path, 1024 * 1024))
    runtime, _ = model_files()
    config = profile(runtime, GEMMA, cpu=True)
    log = output_path.with_suffix(".log")
    log.unlink(missing_ok=True)
    rows = []
    low_load = False
    while True:
        try:
            with local_model(runtime, log, profile=config, data_dir=data_dir, parent=operation,
                             low_load_cpu=low_load) as (port, key):
                for index, line in enumerate(request["lines"]):
                    started = monotonic()
                    text_en, retries = subtitle(port, key, GEMMA, request["lines"], index)
                    rows.append({"index": index, "text_sha256": sha256(line["text"].encode()).hexdigest(),
                                 "text_en": text_en, "retries": retries,
                                 "seconds": round(monotonic() - started, 2)})
            break
        except ModelAdmissionDeferred as error:
            # Quiet hours admit only the one-thread, below-normal CPU profile.
            if "QUIET_HOURS" in str(error) and not low_load:
                low_load = True
                log.unlink(missing_ok=True)
                continue
            print(f"LOCAL_TRANSLATION_DEFERRED: {error}")
            return 3
        except FileNotFoundError:
            print("MISSING_LOCAL_AUDIO_DEPENDENCIES: TRANSLATION_MODEL")
            return 3
    receipt = {"binding": request, "status": "ACCEPTED", "model": GEMMA,
               "device": "CPU-low-load" if low_load else "CPU",
               "runtime_sha256": config[4], "lines": rows}
    output_path.write_bytes(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=1).encode())
    return 0


def read_receipt(path, expected):
    if not path.exists():
        return None
    receipt = json.loads(bounded_read(path, 1024 * 1024))
    if receipt.get("binding") != expected:
        raise ValueError("English subtitle receipt no longer matches the locked dialogue")
    if receipt.get("status") != "ACCEPTED" or len(receipt["lines"]) != len(expected["lines"]):
        raise ValueError("English subtitle receipt is incomplete")
    return [row["text_en"] for row in receipt["lines"]]


def translate(data_dir, audio, operation, cues, publish):
    """Return one English line per cue, reusing the frozen receipt of the original operation."""
    if not cues:
        return []
    expected = binding(operation, cues)
    target = audio / RECEIPT
    if (found := read_receipt(target, expected)) is not None:
        return found
    if missing := missing_runtime():
        raise TranslationWaiting("MISSING_LOCAL_AUDIO_DEPENDENCIES: " + ", ".join(missing))
    work = audio / "translation"
    work.mkdir(exist_ok=True)
    request_path, output_path = work / "request.json", work / "receipt.json"
    publish(request_path, json.dumps(expected, ensure_ascii=False, sort_keys=True).encode())
    output_path.unlink(missing_ok=True)
    launch = [sys.executable, "-X", "utf8", "-B", "-m", "production.caption_translate",
              str(data_dir), operation, str(request_path), str(output_path)]
    try:
        result = subprocess.run(launch, cwd=ROOT, capture_output=True, timeout=300 + 240 * len(cues),
                                env=dict(os.environ, HF_HUB_OFFLINE="1"),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise TranslationWaiting("LOCAL_TRANSLATION_TIMEOUT") from error
    if result.returncode:
        reason = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
        if result.returncode == 3 and reason:
            raise TranslationWaiting(reason[-1])
        error = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise ValueError(error[-1][:240] if error else "LOCAL_TRANSLATION_FAILED")
    publish(target, bounded_read(output_path, 1024 * 1024))
    return read_receipt(target, expected)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit("usage: python -m production.caption_translate <data-dir> <work-id> <request.json> <receipt.json>")
    raise SystemExit(worker(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])))
