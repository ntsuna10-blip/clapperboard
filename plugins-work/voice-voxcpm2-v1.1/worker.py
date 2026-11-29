"""VoxCPM2 stdin-json worker (plugin 1.1.0): one text request -> one 16 kHz mono WAV.

Deterministic seeding
---------------------
VoxCPM2's flow-matching decoder draws a fresh ``torch.randn`` latent at every
autoregressive patch step and neither ``model.generate`` nor the runtime exposes a seed
parameter, so two identical requests normally stop at different lengths (and the shot
duration, cut rhythm and timeline therefore change between takes).  This worker reseeds
the process RNGs immediately before its single ``model.generate`` call:

    random / numpy / torch CPU / every CUDA device

The seed comes from the request (``seed``, a stable non-negative integer) or is derived
from ``sha256(line_id + NUL + text) mod 2**31``, so a caller that only sends text still gets
a stable seed.  Model construction (including the runner's warm-up generate) happens
before the seed is applied, so weight loading cannot shift the generator state.

Deterministic *algorithms* are intentionally not forced: the pinned runtime runs the model
with ``torch.compile(mode="reduce-overhead")`` (CUDA graphs + Triton kernels), where
``torch.use_deterministic_algorithms(True)`` has no deterministic implementation for every
op and would abort mid-generation.  RNG seeding removes the dominant stochastic term; any
residual kernel-level variance is measured by tools/voice_determinism_probe.py instead of
being claimed away.

Wire compatibility: a 1.0.0 request (text / out_wav / device / timesteps, no seed) is
still accepted; it now receives the derived stable seed.  ``optimize`` is an optional
measurement knob (default true = 1.0.0 behaviour, compiled path).
"""
from __future__ import annotations

import hashlib
import json
import random
import sys

import numpy as np

SEED_MODULUS = 2 ** 31
DEFAULT_MODEL = r"<models-dir>/VoxCPM2"


def derive_seed(text: str, line_id: str = "") -> int:
    """Stable text seed: sha256(line_id + NUL + text) mod 2**31."""
    material = f"{line_id}\x00{text}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest(), "big") % SEED_MODULUS


def normalized_seed(value: object, text: str, line_id: str = "") -> tuple[int, str]:
    """Resolve (seed, source): explicit request seed first, derived text seed second."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value % SEED_MODULUS, "request"
    return derive_seed(text, line_id), "derived"


def seed_rng(seed: int) -> dict[str, int]:
    """Reseed every RNG the model can draw from and return the applied seed map."""
    random.seed(seed)
    np.random.seed(seed)
    import torch

    torch.manual_seed(seed)
    applied = {"python": seed, "numpy": seed, "torch": seed}
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
        applied["cuda"] = seed
    return applied


def main() -> int:
    request = json.loads(sys.stdin.read() or "{}")
    text = str(request.get("text") or "").strip()
    out = str(request.get("out_wav") or "")
    if not text or not out:
        print(json.dumps({"ok": False, "failure": "protocol_error",
                          "error": "text and out_wav are required"}))
        return 0
    line_id = str(request.get("line_id") or "")
    if not line_id and request.get("line_index") is not None:
        line_id = str(request.get("line_index"))
    seed, seed_source = normalized_seed(request.get("seed"), text, line_id)

    import time
    import wave

    import torch
    import voxcpm

    started = time.monotonic()
    optimize = bool(request.get("optimize", True))
    model = voxcpm.VoxCPM.from_pretrained(
        request.get("model") or DEFAULT_MODEL,
        load_denoiser=False, local_files_only=True,
        device=request.get("device") or "cuda",
        optimize=optimize)
    loaded = time.monotonic()
    rng = seed_rng(seed)
    audio = model.generate(text=text, cfg_value=2.0,
                           inference_timesteps=int(request.get("timesteps") or 10))
    generated = time.monotonic()
    rate = int(getattr(model, "sample_rate", 0) or 16000)
    pcm = np.clip(np.asarray(audio).reshape(-1), -1.0, 1.0)
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((pcm * 32767).astype(np.int16).tobytes())
    print(json.dumps({"ok": True, "wav": out, "rate": rate, "samples": int(pcm.shape[0]),
                      "seed": seed, "seed_source": seed_source, "rng": rng,
                      "optimize": optimize,
                      "torch": torch.__version__,
                      "device_name": (torch.cuda.get_device_name(0)
                                      if torch.cuda.is_available() else "cpu"),
                      "load_s": round(loaded - started, 3),
                      "generate_s": round(generated - loaded, 3)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
