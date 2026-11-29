"""stdin-json/1 adapter: VoxCPM2 local speech synthesis via the pinned vox runtime."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

import sys

VOX_PY = r"<tools-dir>\vox-native-tts\Scripts\python.exe"


def main() -> int:
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        print(json.dumps({"ok": False, "failure": "protocol_error"}))
        return 0
    text = (request.get("text") or "").strip()
    out_wav = Path(request.get("out_wav") or "")
    if not text or not out_wav.is_absolute():
        print(json.dumps({"ok": False, "failure": "protocol_error", "error": "text and out_wav are required"}))
        return 0
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    python = Path(os.environ.get("LS5_VOX_PYTHON") or VOX_PY)
    if not python.is_file():
        print(json.dumps({"ok": False, "failure": "spawn_error", "error": "vox python runtime missing"}))
        return 0
    payload = json.dumps({"text": text, "out_wav": str(out_wav),
                          "device": request.get("device") or "cuda",
                          "timesteps": request.get("timesteps") or 10})
    worker = Path(__file__).with_name("worker.py")
    try:
        proc = subprocess.run([str(python), "-B", "-X", "utf8", str(worker)], input=payload,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=280)
    except subprocess.TimeoutExpired:
        print(json.dumps({"ok": False, "failure": "timeout", "error": "synthesis timed out"}))
        return 0
    if proc.returncode != 0:
        print(json.dumps({"ok": False, "failure": "nonzero_exit",
                          "error": (proc.stderr or "").strip()[-800:]}, ensure_ascii=False))
        return 0
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(json.dumps({"ok": False, "failure": "protocol_error", "error": "bad worker output"}))
        return 0
    if result.get("ok") and out_wav.is_file():
        result["sha256"] = hashlib.sha256(out_wav.read_bytes()).hexdigest()
        result["bytes"] = out_wav.stat().st_size
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
