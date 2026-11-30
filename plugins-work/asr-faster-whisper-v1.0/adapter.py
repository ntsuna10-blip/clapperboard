"""stdin-json/1 adapter: local faster-whisper ASR through the pinned vox python runtime."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

VOX_PY = r"<tools-dir>\vox-native-tts\Scripts\python.exe"
DEFAULT_MODEL = r"<tools-dir>\faster-whisper-small\536b0662742c02347bc0e980a01041f333bce120"


def main() -> int:
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        print(json.dumps({"ok": False, "failure": "protocol_error"}))
        return 0
    audio = Path(request.get("audio") or "")
    if not audio.is_file():
        print(json.dumps({"ok": False, "failure": "protocol_error", "error": "audio file missing"}))
        return 0
    python = Path(os.environ.get("LS5_VOX_PYTHON") or VOX_PY)
    if not python.is_file():
        print(json.dumps({"ok": False, "failure": "spawn_error", "error": "vox python runtime missing"}))
        return 0
    model_dir = os.environ.get("LS5_ASR_MODEL") or DEFAULT_MODEL
    worker = Path(__file__).with_name("worker.py")
    payload = json.dumps({"audio": str(audio), "model_dir": model_dir,
                          "language": request.get("language") or "zh"})
    try:
        proc = subprocess.run([str(python), "-B", "-X", "utf8", str(worker)], input=payload,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=540)
    except subprocess.TimeoutExpired:
        print(json.dumps({"ok": False, "failure": "timeout", "error": "ASR timed out"}))
        return 0
    if proc.returncode != 0:
        print(json.dumps({"ok": False, "failure": "nonzero_exit",
                          "error": (proc.stderr or "").strip()[-800:]}, ensure_ascii=False))
        return 0
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        print(json.dumps({"ok": False, "failure": "protocol_error", "error": "bad worker output"}))
        return 0
    result["model"] = model_dir
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
