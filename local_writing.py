"""One-shot, host-admitted local writing provider. Never contacts a remote host."""
from contextlib import closing
from hashlib import file_digest, sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

from gpu_guard import GPUResourceGuard
from windows_process_job import decoder_job_only_self


ROOT = Path(os.environ.get("LS5_LOCAL_WRITING_ROOT") or Path(__file__).resolve().parent)
MODEL_ROOT = Path(os.environ.get("LS5_LOCAL_MODEL_ROOT") or Path.home() / "models")
SCANNER = ROOT / ".venv/Scripts/python.exe"
PROFILES = (
    {
        "alias": "bonsai-2.5-27b-ptq1_0-mtp",
        "model": MODEL_ROOT / "prism-ml/Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf",
        "model_sha256": "e0fc5f3d47b9c926d52677d303b19df356a2376614b3e1cb9973865fc04ca431",
        "binary": ROOT / ".runtime/prism-b12232/cuda-13.3/llama-server.exe",
        "binary_sha256": "98b87f2b4ff40da3087a4e942aa70ed8eae8086edad834a15941920fae3c0557",
        "dll_sha256": "ea8ab5e96d260a5a9456530ae847b152e2f73b21801575398ed66194f6c64d93",
        "mib": 8500, "context": 16384,
        "extra": ["--spec-type", "draft-mtp", "--spec-draft-n-max", "3",
                  "--spec-draft-p-min", "0.1", "--jinja"],
    },
    {
        "alias": "bonsai-2.5-27b-ptq1_0-mtp-cpu",
        "model": MODEL_ROOT / "prism-ml/Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf",
        "model_sha256": "e0fc5f3d47b9c926d52677d303b19df356a2376614b3e1cb9973865fc04ca431",
        "binary": ROOT / ".runtime/prism-b12232/cuda-13.3/llama-server.exe",
        "binary_sha256": "98b87f2b4ff40da3087a4e942aa70ed8eae8086edad834a15941920fae3c0557",
        "dll_sha256": "ea8ab5e96d260a5a9456530ae847b152e2f73b21801575398ed66194f6c64d93",
        "mib": 1, "context": 8192, "cpu_only": True, "ngl": 0, "fa": "off", "extra": [],
    },
    {
        "alias": "qwen3.5-4b-q4-k-m",
        "model": MODEL_ROOT / "Qwen3.5-4B-Q4_K_M.gguf",
        "model_sha256": "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
        "binary": ROOT / ".runtime/prism-b12232/cuda-13.3/llama-server.exe",
        "binary_sha256": "98b87f2b4ff40da3087a4e942aa70ed8eae8086edad834a15941920fae3c0557",
        "dll_sha256": "ea8ab5e96d260a5a9456530ae847b152e2f73b21801575398ed66194f6c64d93",
        "mib": 3400, "context": 8192, "extra": [],
    },
)

def available():
    if os.name != "nt" or not SCANNER.is_file():
        return "LOCAL_RUNTIME_NOT_CONFIGURED"
    if os.environ.get("LS5_HOST_ADMISSION") != "1":
        return "HOST_ADMISSION_REQUIRED"
    if not any(p["binary"].is_file() and p["model"].is_file() for p in PROFILES):
        return "LOCAL_RUNTIME_NOT_CONFIGURED"
    return None


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify(profile):
    binary = profile["binary"]
    if digest(binary) != profile["binary_sha256"]:
        raise ValueError("RUNTIME_INTEGRITY")
    dlls = {p.name: digest(p) for p in binary.parent.glob("*.dll")}
    encoded = json.dumps(dlls, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if sha256(encoded).hexdigest() != profile["dll_sha256"]:
        raise ValueError("RUNTIME_INTEGRITY")
    check = subprocess.run(
        [str(SCANNER), "-m", "model_supply_chain_guard", "scan", str(profile["model"]), "--defender"],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1200,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if check.returncode:
        raise ValueError("MODEL_SECURITY")
    result = json.loads(check.stdout)
    rows = result.get("results", [])
    if (len(rows) != 1 or rows[0].get("verdict") != "CLEAN"
            or rows[0].get("sha256") != profile["model_sha256"]
            or rows[0].get("defender_status") != "CLEAN"):
        raise ValueError("MODEL_SECURITY")


def request(port, key, path, body=None, timeout=3):
    with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
        conn.request("POST" if body is not None else "GET", path, body,
                     {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, json.loads(response.read(200001))


STORY_JSON_SCHEMA = {
    "type": "object",
    "required": ["title", "characters", "settings", "shots", "dialogue"],
    "properties": {
        "title": {"type": "string"},
        "characters": {"type": "object", "minProperties": 1},
        "settings": {"type": "object", "minProperties": 1},
        "conflict": {"type": "string"},
        "style": {"type": "object"},
        "shots": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["shot", "beat"], "properties": {
            "shot": {"type": "integer"}, "beat": {"type": "string"}, "purpose": {"type": "string"},
            "blocking": {"type": "string"}, "framing": {"type": "string"}, "lighting": {"type": "string"},
            "kelvin": {"type": "integer"}, "move": {"type": "string"}, "lens_mm": {"type": "integer"},
            "entry": {"type": "string"}, "exit": {"type": "string"}, "cut_reason": {"type": "string"}}}},
        "dialogue": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["shot", "speaker", "text", "text_en", "text_zh_compact"], "properties": {
            "shot": {"type": "integer"}, "speaker": {"type": "string"}, "text": {"type": "string"},
            "text_en": {"type": "string"}, "text_zh_compact": {"type": "string"}}}},
    },
    "additionalProperties": True,
}


def run_one(profile, guard, operation, payload):
    try:
        verify(profile)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"status": "BLOCKED", "reason": "LOCAL_INTEGRITY_OR_SECURITY"}
    lease = str(uuid4())
    claim = guard.admit_local_review(lease, operation, requested_mib=profile["mib"], strict_empty=True, cpu_only=bool(profile.get("cpu_only")))
    if claim != "CLAIMED":
        return {"status": "BLOCKED", "reason": claim}
    worker = None
    dispatched = False
    result = {"status": "BLOCKED", "reason": "LOCAL_START_FAILED"}
    outcome = "FAILED"
    try:
        with closing(socket.socket()) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        key = secrets.token_urlsafe(32)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("LLAMA_")}
        env["LLAMA_API_KEY"] = key
        cmd = [str(profile["binary"]), "--model", str(profile["model"]), "--alias", profile["alias"],
               "--offline", "--host", "127.0.0.1", "--port", str(port), "-ngl", str(profile.get("ngl", 999)),
               "-fa", str(profile.get("fa") or "on"), "-c", str(profile["context"]), "-np", "1", "-t", "8", *profile["extra"]]
        worker = subprocess.Popen(cmd, cwd=profile["binary"].parent, env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        deadline = monotonic() + 180
        while worker.poll() is None and monotonic() < deadline:
            try:
                status, _ = request(port, "", "/v1/models")
                if status == 401:
                    status, models = request(port, key, "/v1/models")
                    if status == 200 and any(m.get("id") == profile["alias"] for m in models.get("data", [])):
                        break
            except (OSError, HTTPException, ValueError):
                pass
            sleep(.25)
        else:
            return result
        system = payload["instructions"] + " 只輸出一個合法 JSON 物件；不得有 markdown、說明或 JSON 以外的文字。"
        body = json.dumps({
            "model": profile["alias"], "max_tokens": 6000,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": payload["input"]}],
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "ls5_story", "strict": True, "schema": STORY_JSON_SCHEMA}},
        }, ensure_ascii=False).encode("utf-8")
        dispatched = True
        status, reply = request(port, key, "/v1/chat/completions", body, timeout=900)
        if status != 200:
            return {"status": "UNKNOWN", "reason": "LOCAL_INFERENCE_RESPONSE"}
        choice = reply["choices"][0]
        text = choice["message"]["content"].strip()
        raw_usage = reply["usage"]
        usage = {"input_tokens": int(raw_usage["prompt_tokens"]),
                 "output_tokens": int(raw_usage["completion_tokens"])}
        if choice.get("finish_reason") != "stop" or not text or len(text) > 16000:
            return {"status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        result = {"status": "DRAFT", "text": text, "model": profile["alias"],
                  "response_id": str(reply["id"]), "usage": usage,
                  "local_receipt": {"lease_operation_id": lease,
                                    "model_sha256": profile["model_sha256"],
                                    "runtime_sha256": profile["binary_sha256"],
                                    "runtime_dll_sha256": profile["dll_sha256"],
                                    "transport": "loopback", "host_admission": "CLAIMED"}}
        outcome = "COMPLETED"
        return result
    except (OSError, HTTPException, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return {"status": "UNKNOWN" if dispatched else "BLOCKED",
                "reason": "LOCAL_INFERENCE_UNKNOWN" if dispatched else "LOCAL_START_FAILED"}
    finally:
        if worker is not None and worker.poll() is None:
            try:
                worker.terminate()
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=10)
        if (worker is not None and worker.poll() is None) or not decoder_job_only_self(lease):
            raise RuntimeError("local worker descendants not confirmed stopped")
        if not guard.resolve_terminal(lease, lease, outcome):
            raise RuntimeError("local worker lease could not be resolved")
        if not guard.host.release_own_terminal(guard.db_uri, lease, lease):
            raise RuntimeError("local worker host slot could not be released")


def execute(db_uri, operation, payload):
    reason = available()
    if reason:
        return {"status": "BLOCKED", "reason": reason}
    for index, profile in enumerate(PROFILES):
        if not profile["binary"].is_file() or not profile["model"].is_file():
            continue
        try:
            child = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--attempt", str(index)],
                input=json.dumps({"db_uri": db_uri, "operation_id": operation, "payload": payload},
                                 ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2400,
                creationflags=subprocess.CREATE_NO_WINDOW)
            result = json.loads(child.stdout) if child.returncode == 0 else {"status": "UNKNOWN"}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"status": "UNKNOWN", "reason": "LOCAL_WORKER_FAILURE"}
        if result.get("reason") not in ("LOCAL_START_FAILED", "LOCAL_INTEGRITY_OR_SECURITY", "VRAM_LIMIT"):
            return result
    return {"status": "BLOCKED", "reason": "LOCAL_MODELS_UNAVAILABLE"}


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if len(sys.argv) == 3 and sys.argv[1] == "--attempt":
            guard = GPUResourceGuard(data["db_uri"])
            if guard.host is None:
                result = {"status": "BLOCKED", "reason": "HOST_ADMISSION_REQUIRED"}
            else:
                result = run_one(PROFILES[int(sys.argv[2])], guard, data["operation_id"], data["payload"])
        else:
            result = execute(data["db_uri"], data["operation_id"], data["payload"])
    except Exception:
        result = {"status": "UNKNOWN", "reason": "LOCAL_WORKER_FAILURE"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
