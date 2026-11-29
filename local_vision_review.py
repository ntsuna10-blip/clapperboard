"""Review a batch of LS4 Comfy image receipts with a local vision model."""

import argparse
import base64
from contextlib import ExitStack, closing, contextmanager
from hashlib import file_digest
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import os
from pathlib import Path
from ls5_paths import VISION_ROOT
import secrets
import socket
import sqlite3
import subprocess
from time import monotonic, sleep
from typing import Annotated, Literal
from uuid import uuid4

from gpu_guard import GPUResourceGuard

from pydantic import Field, StringConstraints, TypeAdapter, ValidationError
from PIL import Image

from content_index import digest_json
from image_node_evidence import ImageNodeEvidenceArgs, read_image_for_use


class ReviewItem(ImageNodeEvidenceArgs):
    check: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    expect: Literal["yes", "no"] = "yes"
    crop_percent: tuple[int, int, int, int] | None = Field(default=None, exclude_if=lambda value: value is None)


Batch = TypeAdapter(Annotated[list[ReviewItem], Field(min_length=1, max_length=64)])
MODEL = "gemma-4-e4b-it-q4-k-m"
WEIGHTS = "gemma-4-E4B-it-Q4_K_M.gguf"
PROJECTOR = "mmproj-gemma-4-E4B-it-BF16.gguf"
PROVENANCE = {
    "llama-server.exe": "da5dfb2b58dbd84ec59438fde4f846368308c545874b6955b2f8e5e96659635a",
    "llama-b12532-dll-set": "dddf1659f04a5e30f5b83097f268a8d70e1ca9d34a201aefc87179db95b122b5",
    WEIGHTS: "0ffb122c8b6921f13cbc34186e052524d0b5803b17f4867b7197a561400b3770",
    PROJECTOR: "bdfc4935857658dfdc8d1adebfa3897c2fec8b3323410f4f73ade36d6efa02be",
}
VERDICTS = {"yes", "no", "unclear"}
VERDICT_GRAMMAR = 'root ::= "yes" | "no" | "unclear"'


class ModelAdmissionDeferred(ValueError):
    pass


class ModelExitUnknown(RuntimeError):
    pass


def request(port, key, path, payload=None, timeout=3):
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as connection:
        connection.request("POST" if payload else "GET", path, body=payload, headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read(65537))


def sha256_path(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@contextmanager
def local_model(runtime, log, *, data_dir=None, parent=None, low_load_cpu=False,
                profile=None, before_spawn=None):
    binary = runtime / "llama-b12532" / "llama-server.exe"
    weights = runtime / "gemma-4-e4b"
    model = weights / WEIGHTS
    projector = weights / PROJECTOR
    alias, provenance, dll_key, layers, threads, context = MODEL, PROVENANCE, "llama-b12532-dll-set", 0, 2, 2048
    if profile is not None:
        binary, model, projector, alias, provenance, dll_key, layers, threads, context = profile
    for path in (binary, model, projector):
        if sha256_path(path) != provenance[path.name]:
            raise OSError("Local vision runtime SHA-256 changed")
    dlls = {path.name: sha256_path(path) for path in binary.parent.glob("*.dll")}
    if digest_json(dlls) != provenance[dll_key]:
        raise OSError("Local vision DLL set SHA-256 changed")
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    key = secrets.token_urlsafe()
    env = {name: value for name, value in os.environ.items()
           if not name.upper().startswith("LLAMA_ARG_")}
    env["LLAMA_API_KEY"] = key
    threads = "1" if low_load_cpu else str(threads)
    command = [
        str(binary), "--model", str(model), "--mmproj", str(projector), "--alias", alias,
        "--offline", "--host", "127.0.0.1", "--port", str(port), "--parallel", "1",
        "--n-gpu-layers", str(layers), "--threads", threads, "--threads-batch", threads,
        "--ctx-size", str(context), "--reasoning", "off", "--no-warmup",
    ]
    if layers:
        command.extend(("--device", "CUDA0", "--fit", "off"))
    else:
        command.append("--no-mmproj-offload")
    flags = subprocess.CREATE_NO_WINDOW
    if low_load_cpu:
        command.extend(["--device", "none", "--poll", "0", "--poll-batch", "0"])
        env["CUDA_VISIBLE_DEVICES"] = "-1"
        env.pop("MTMD_BACKEND_DEVICE", None)
        flags |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
    data = data_dir or Path(__file__).resolve().parent / "data"
    # GPU refinement already owns the parent lease in VisionBatches.
    guard = None
    operation = str(uuid4())
    if not layers:
        guard = GPUResourceGuard((data.resolve() / "receipts.sqlite3").as_uri())
        claim = guard.admit_local_review(operation, parent, low_load_cpu=low_load_cpu)
        if claim != "CLAIMED":
            raise ModelAdmissionDeferred(f"VISION_RESOURCE_BUSY: {claim}")
    worker = None
    outcome = "FAILED"
    try:
        if before_spawn is not None:
            before_spawn()
        with log.open("xb") as stream:
            worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                      env=env, cwd=binary.parent, creationflags=flags)
            try:
                deadline = monotonic() + (110 if profile else 45)
                while worker.poll() is None and monotonic() < deadline:
                    try:
                        status, _ = request(port, "", "/v1/models")
                        if status == 401:
                            status, models = request(port, key, "/v1/models")
                            if status == 200 and any(row.get("id") == alias for row in models.get("data", [])):
                                break
                    except (OSError, HTTPException, ValueError):
                        pass
                    sleep(0.25)
                else:
                    raise RuntimeError("Local vision model did not become ready")
                yield port, key
            finally:
                if worker.poll() is None:
                    try:
                        worker.terminate()
                        try:
                            worker.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            worker.kill()
                            worker.wait(timeout=10)
                    except (OSError, subprocess.TimeoutExpired) as error:
                        if worker.poll() is None:
                            raise ModelExitUnknown("Local vision worker exit could not be confirmed") from error
        outcome = "COMPLETED"
    finally:
        if guard is not None and (worker is None or worker.poll() is not None):
            guard.resolve_terminal(operation, operation, outcome)


def ask_vision(port, key, png, prompt, *, grammar, max_tokens, alias=MODEL):
    url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    payload = json.dumps({
        "model": alias, "temperature": 0, "max_tokens": max_tokens,
        "grammar": grammar,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": prompt},
        ]}],
    }).encode()
    status, output = request(port, key, "/v1/chat/completions", payload, timeout=80)
    if status != 200:
        raise ValueError("Local inference failed")
    return output["choices"][0]["message"]["content"]


def infer(port, key, png, check, *, alias=MODEL):
    model = {} if alias == MODEL else {"alias": alias}
    answer = ask_vision(port, key, png, "Answer with one word: yes, no or unclear. " + check,
                        grammar=VERDICT_GRAMMAR, max_tokens=32, **model)
    if not isinstance(answer, str) or answer not in VERDICTS:
        raise ValueError("Invalid vision response")
    return answer


def review_pixels(png, crop):
    if crop is None:
        return png
    left, top, right, bottom = crop
    if not (0 <= left < right <= 100 and 0 <= top < bottom <= 100):
        raise ValueError("Expected image crop percentages from 0 to 100")
    with Image.open(BytesIO(png)) as image:
        width, height = image.size
        region = image.crop((left * width // 100, top * height // 100,
                             right * width // 100, bottom * height // 100))
        result = BytesIO()
        region.save(result, format="PNG")
        return result.getvalue()


def review(data_dir, items, runtime, log, parent=None):
    rows = []
    model = None
    model_failed = False
    busy_reason = None
    fingerprints = None
    stack = ExitStack()
    try:
        for index, item in enumerate(items, start=1):
            row, png = read_image_for_use(data_dir, item)
            row["check_index"] = index
            rows.append(row)
            if row["status"] != "VERIFIED":
                continue
            if model is None and not model_failed:
                try:
                    model = stack.enter_context(local_model(runtime, log, data_dir=data_dir, parent=parent))
                    fingerprints = PROVENANCE
                except ValueError as error:
                    if not str(error).startswith("VISION_RESOURCE_BUSY:"):
                        raise
                    busy_reason = str(error)
                    model_failed = True
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    model_failed = True
            if model_failed:
                row["vision"] = {"status": "INCONCLUSIVE"}
                if busy_reason:
                    row["vision"]["reason"] = busy_reason
                continue
            started = monotonic()
            try:
                answer = infer(*model, review_pixels(png, item.crop_percent), item.check)
            except (KeyError, IndexError, TypeError, ValueError, OSError, HTTPException, sqlite3.Error):
                answer = "unclear"
            row["vision"] = {
                "answer": answer,
                "status": ("INCONCLUSIVE" if answer == "unclear" else
                           "NO_FLAG" if answer == item.expect else "REVIEW_REQUIRED"),
                "seconds": round(monotonic() - started, 2),
            }
            if item.crop_percent:
                row["vision"]["crop_percent"] = list(item.crop_percent)
    finally:
        try:
            stack.close()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # Keep completed checks when collecting the local process fails.
            pass
    disposition = ("NO_FLAG" if all(row.get("vision", {}).get("status") == "NO_FLAG" for row in rows)
                   else "REVIEW_REQUIRED")
    return {"model": MODEL, "items": rows, "disposition": disposition, "runtime_sha256": fingerprints}


def review_offline(data_dir, items, runtime, log):
    from vision_batches import studio_vision_pending, vision_worker_lock

    data_dir = data_dir.resolve(strict=True)
    with vision_worker_lock(data_dir) as acquired:
        if not acquired or studio_vision_pending(data_dir):
            return {"status": "REVIEW_BUSY"}
        return review(data_dir, items, runtime, log)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True, help="New local log path")
    options = parser.parse_args()
    runtime = VISION_ROOT
    try:
        items = Batch.validate_json(options.batch.read_bytes())
        result = review_offline(options.data_dir, items, runtime, options.log.resolve())
    except (OSError, ValidationError, sqlite3.Error):
        print(json.dumps({"status": "BATCH_UNAVAILABLE"}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("disposition") == "NO_FLAG" else 2


if __name__ == "__main__":
    raise SystemExit(main())
