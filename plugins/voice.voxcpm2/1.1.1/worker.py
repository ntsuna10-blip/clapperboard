"""VoxCPM2 stdin-json worker (plugin 1.1.1): one text request -> one WAV at the
model's output sample rate (48 kHz for VoxCPM2), no resampling.

Sample-rate selection
---------------------
VoxCPM2's audio VAE encodes at 16 kHz but *decodes at 48 kHz*
(`audio_vae_config.sample_rate=16000`, `out_sample_rate=48000`), and
`voxcpm.VoxCPM2Model` exposes the decode rate as `tts_model.sample_rate`.  The
`VoxCPM` wrapper object has no rate attribute at all, so 1.1.0's
`getattr(model, "sample_rate", 0) or 16000` wrote every 48 kHz waveform into a
16 kHz WAV header.  The waveform was never resampled; it was only mislabelled, so
playback was 3x slow/low and local ASR could not transcribe it.

1.1.1 resolves the rate in this order and never falls back to 16 kHz:

1. explicit request/settings `sample_rate` (diagnostic override, validated)
2. `model.tts_model.sample_rate`   (VoxCPM2: 48000; VoxCPM v1: 16000)
3. `model.sample_rate`             (model-level fallback)
4. VoxCPM2 default 48000

The generated waveform is written as-is: this worker never resamples, so a wrong
override produces a deliberately wrong WAV instead of silently changing speech.

Deterministic seeding (1.1.0)
-----------------------------
VoxCPM2's flow-matching decoder draws a fresh `torch.randn` latent at every
autoregressive patch step and neither `model.generate` nor the runtime exposes a seed
parameter, so two identical requests normally stop at different lengths (and the shot
duration, cut rhythm and timeline therefore change between takes).  This worker reseeds
the process RNGs immediately before its single `model.generate` call:

    random / numpy / torch CPU / every CUDA device

The seed comes from the request (`seed`, a stable non-negative integer) or is derived
from `sha256(line_id + NUL + text) mod 2**31`, so a caller that only sends text still gets
a stable seed.  Model construction (including the runner's warm-up generate) happens
before the seed is applied, so weight loading cannot shift the generator state.

Deterministic *algorithms* are intentionally not forced: the pinned runtime runs the model
with `torch.compile(mode="reduce-overhead")` (CUDA graphs + Triton kernels), where
`torch.use_deterministic_algorithms(True)` has no deterministic implementation for every
op and would abort mid-generation.  RNG seeding removes the dominant stochastic term; any
residual kernel-level variance is measured by tools/voice_determinism_probe.py instead of
being claimed away.

Wire compatibility: a 1.0.0 request (text / out_wav / device / timesteps, no seed) is
still accepted; it now receives the derived stable seed and the correct WAV rate.
`optimize` is an optional measurement knob (default true = 1.0.0 behaviour, compiled path).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import sys

import numpy as np

SEED_MODULUS = 2 ** 31
DEFAULT_MODEL = os.environ.get("LS5_VOX_MODEL", "").strip()
VOXCPM2_DEFAULT_SAMPLE_RATE = 48000
SAMPLE_RATE_MIN = 8000
SAMPLE_RATE_MAX = 192000


def derive_seed(text: str, line_id: str = "") -> int:
    """Stable text seed: sha256(line_id + NUL + text) mod 2**31."""
    material = f"{line_id}\x00{text}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest(), "big") % SEED_MODULUS


def normalized_seed(value: object, text: str, line_id: str = "") -> tuple[int, str]:
    """Resolve (seed, source): explicit request seed first, derived text seed second."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value % SEED_MODULUS, "request"
    return derive_seed(text, line_id), "derived"


def valid_sample_rate(value: object) -> int | None:
    """Return a sane integer sample rate, or None when the value is not usable."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < SAMPLE_RATE_MIN or value > SAMPLE_RATE_MAX:
        return None
    return value


def resolve_sample_rate(model: object, override: object = None) -> tuple[int, str]:
    """Resolve the WAV sample rate of the generated waveform and where it came from.

    Order: explicit override -> model.tts_model.sample_rate -> model.sample_rate ->
    VoxCPM2 default 48000.  There is deliberately no 16000 fallback: for VoxCPM2 a
    16 kHz header means a 3x slow, unintelligible take.
    """
    rate = valid_sample_rate(override)
    if rate is not None:
        return rate, "request"
    tts_model = getattr(model, "tts_model", None)
    for candidate, source in ((getattr(tts_model, "sample_rate", None), "tts_model"),
                              (getattr(model, "sample_rate", None), "model")):
        rate = valid_sample_rate(candidate)
        if rate is not None:
            return rate, source
    return VOXCPM2_DEFAULT_SAMPLE_RATE, "default"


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

    model_ref = request.get("model") or DEFAULT_MODEL
    if not model_ref or not os.path.isdir(model_ref):
        print(json.dumps({"ok": False, "failure": "not_configured",
                          "error": "set LS5_VOX_MODEL to the VoxCPM2 model directory"}))
        return 0
    started = time.monotonic()
    optimize = bool(request.get("optimize", True))
    model = voxcpm.VoxCPM.from_pretrained(
        model_ref,
        load_denoiser=False, local_files_only=True,
        device=request.get("device") or "cuda",
        optimize=optimize)
    loaded = time.monotonic()
    rng = seed_rng(seed)
    audio = model.generate(text=text, cfg_value=2.0,
                           inference_timesteps=int(request.get("timesteps") or 10))
    generated = time.monotonic()
    rate, rate_source = resolve_sample_rate(model, request.get("sample_rate"))
    pcm = np.clip(np.asarray(audio).reshape(-1), -1.0, 1.0)
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((pcm * 32767).astype(np.int16).tobytes())
    print(json.dumps({"ok": True, "wav": out, "rate": rate, "sample_rate": rate,
                      "sample_rate_source": rate_source, "samples": int(pcm.shape[0]),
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
