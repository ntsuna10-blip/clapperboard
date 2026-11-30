"""stdin-json/1 adapter: VoxCPM2 local speech synthesis via the pinned vox runtime.

1.1.0 adds a stable seed to the worker payload.  The seed is, in order:

    request["seed"]                  explicit caller seed (the new-work runner sends the
                                     sha256(story spec sha + line index + text) seed)
    request["settings"]["seed"]      optional manifest setting, for non-runner callers
    sha256(line_id + NUL + text)     derived per-line seed when the caller sends neither

1.1.1 fixes the WAV sample rate: the worker writes the model's own output rate
(48 kHz for VoxCPM2) instead of the 16 kHz that 1.1.0 hardcoded.  An optional
`sample_rate` (request or settings) is passed through as a validated diagnostic
override; when it is absent the payload is byte-identical to 1.1.0, so the outer wire
format stays backward compatible.  A 1.0.0 request (text / out_wav / device /
timesteps only) is accepted and gets the derived stable seed and the correct rate.

The result echoes seed / seed_source from the worker plus rate / sample_rate /
sample_rate_source, so the runner can verify the seed was applied and the WAV is not
mislabelled.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

import sys

VOX_PY = r"<tools-dir>\vox-native-tts\Scripts\python.exe"
SEED_MODULUS = 2 ** 31
SAMPLE_RATE_MIN = 8000
SAMPLE_RATE_MAX = 192000


def derive_seed(text: str, line_id: str = "") -> int:
    """Same derivation as worker.py: sha256(line_id + NUL + text) mod 2**31."""
    material = f"{line_id}\x00{text}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest(), "big") % SEED_MODULUS


def resolve_seed(request: dict, text: str) -> tuple[int, str]:
    """Pick the request seed, the optional settings seed, or the derived per-line seed."""
    settings = request.get("settings")
    settings = settings if isinstance(settings, dict) else {}
    for value, source in ((request.get("seed"), "request"), (settings.get("seed"), "settings")):
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value % SEED_MODULUS, source
    line_id = request.get("line_id")
    if line_id in (None, ""):
        line_index = request.get("line_index")
        line_id = str(line_index) if line_index is not None else ""
    return derive_seed(text, str(line_id)), "derived"


def resolve_sample_rate(request: dict) -> int | None:
    """Validated explicit sample-rate override, or None to let the worker resolve it.

    The override is diagnostic only (see worker.py); an unusable value is a caller error
    and must not silently become a different rate.
    """
    settings = request.get("settings")
    settings = settings if isinstance(settings, dict) else {}
    for value in (request.get("sample_rate"), settings.get("sample_rate")):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("sample_rate must be an integer")
        if value < SAMPLE_RATE_MIN or value > SAMPLE_RATE_MAX:
            raise ValueError(f"sample_rate must be {SAMPLE_RATE_MIN}..{SAMPLE_RATE_MAX}")
        return value
    return None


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
    seed, seed_source = resolve_seed(request, text)
    try:
        sample_rate = resolve_sample_rate(request)
    except ValueError as exc:
        print(json.dumps({"ok": False, "failure": "protocol_error", "error": str(exc)}))
        return 0
    line_id = request.get("line_id")
    if line_id in (None, "") and request.get("line_index") is not None:
        line_id = str(request.get("line_index"))
    payload: dict[str, object] = {"text": text, "out_wav": str(out_wav),
                                  "device": request.get("device") or "cuda",
                                  "timesteps": request.get("timesteps") or 10,
                                  "seed": seed, "seed_source": seed_source,
                                  "line_id": str(line_id or "")}
    if sample_rate is not None:
        # Only present when the caller asked for an explicit override, so an ordinary
        # 1.0.0/1.1.0 request keeps the exact previous worker payload.
        payload["sample_rate"] = sample_rate
    worker = Path(__file__).with_name("worker.py")
    try:
        proc = subprocess.run([str(python), "-B", "-X", "utf8", str(worker)], input=json.dumps(payload),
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
        result.setdefault("seed", seed)
        result.setdefault("seed_source", seed_source)
        result.setdefault("sample_rate", result.get("rate"))
        result.setdefault("sample_rate_source", "worker")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
