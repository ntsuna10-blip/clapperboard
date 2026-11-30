"""Batch local VoxCPM2 dialogue synthesis for LS5 auto_producer custom stories."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import release_env
VOX_PY = release_env.tools("vox-native-tts") / "Scripts" / "python.exe"
LLAMA_TTS = Path(os.environ.get("LS5_VOXCPM2_TTS") or "llama-tts.exe")
MAINLINE_MODEL = Path(os.environ.get("LS5_VOXCPM2_MODEL") or "VoxCPM2.gguf")
MAINLINE_MMPROJ = Path(os.environ.get("LS5_VOXCPM2_MMPROJ") or "mmproj-VoxCPM2.gguf")
VOX_MODEL = release_env.models("VoxCPM2")
DEFAULT_VOICE_FEMALE = Path(
    release_env.data("voices", "female-reference.wav")
)
DEFAULT_VOICE_MALE = Path(
    release_env.data("voices", "male-reference.wav")
)
RATE = 48000


def _resolve_voice_ref(characters: dict, speaker: str) -> Path:
    info = characters.get(speaker) or {}
    ref = info.get("voice_ref")
    if ref and Path(ref).is_file():
        return Path(ref)
    gender = str(info.get("gender") or "").lower()
    if gender in {"female", "spirit", "f"} and DEFAULT_VOICE_FEMALE.is_file():
        return DEFAULT_VOICE_FEMALE
    if DEFAULT_VOICE_MALE.is_file():
        return DEFAULT_VOICE_MALE
    return DEFAULT_VOICE_FEMALE


def synthesize_job_dialogue(ws: Path, data_dir: Path) -> dict[str, int]:
    """Synthesize all missing dialogue WAVs in `ws/inputs/dialogue/` under `gpu_lock`."""
    spec = json.loads((ws / "inputs" / "story_spec.json").read_text(encoding="utf-8"))
    dialogue = spec.get("dialogue", [])
    characters = spec.get("characters", {})
    dlg_dir = ws / "inputs" / "dialogue"
    dlg_dir.mkdir(parents=True, exist_ok=True)

    tasks: list[dict[str, str | int]] = []
    for i, cue in enumerate(dialogue):
        text = str(cue.get("text") or "").strip()
        out_wav = dlg_dir / f"line-{i:04d}.wav"
        if not text or (out_wav.is_file() and out_wav.stat().st_size > 44):
            continue
        ref_wav = _resolve_voice_ref(characters, str(cue.get("speaker") or ""))
        tasks.append(
            {
                "index": i,
                "text": text,
                "ref_wav": str(ref_wav),
                "out_wav": str(out_wav),
                "seed": 170000 + i * 37,
            }
        )
    if not tasks:
        return {"synthesized": 0}

    if str(os.environ.get("LS5_VOICE_ENGINE") or "").lower() in {"llama-tts", "mainline"}:
        from production.auto_producer import gpu_lock
        with gpu_lock(data_dir):
            return _synthesize_mainline(tasks, data_dir)

    if not VOX_PY.is_file() or not (VOX_MODEL / "model.safetensors").is_file():
        raise FileNotFoundError(f"Local VoxCPM2 runtime missing: {VOX_PY} / {VOX_MODEL}")

    manifest_path = ws / "inputs" / "voice_batch.json"
    manifest_path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")

    from production.auto_producer import gpu_lock

    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    with gpu_lock(data_dir):
        subprocess.run(
            [str(VOX_PY), "-X", "utf8", "-B", "-m", "production.local_voice_exec", "worker", str(manifest_path)],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=env,
            check=True,
            timeout=600,
        )
    return {"synthesized": len(tasks)}


def _synthesize_mainline(tasks: list[dict], data_dir: Path) -> dict[str, int]:
    """Optional mainline llama-tts path; Python worker remains the fallback."""
    if not LLAMA_TTS.is_file() or not MAINLINE_MODEL.is_file() or not MAINLINE_MMPROJ.is_file():
        raise FileNotFoundError("mainline llama-tts / VoxCPM2 GGUF missing")
    for item in tasks:
        text = str(item["text"]).replace("\n", "")
        out_wav = Path(str(item["out_wav"]))
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        cmd = [str(LLAMA_TTS), "-m", str(MAINLINE_MODEL), "-mm", str(MAINLINE_MMPROJ),
               "-p", text, "-o", str(out_wav), "-s", str(int(item["seed"])), "-t", "8"]
        if str(os.environ.get("LS5_VOICE_DEVICE") or "cpu").lower() != "cuda":
            cmd += ["-ngl", "0"]
        ref = Path(str(item.get("ref_wav") or ""))
        if ref.is_file():
            cmd += ["--tts-speaker-file", str(ref)]
        subprocess.run(cmd, check=True, timeout=280,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not out_wav.is_file() or out_wav.stat().st_size <= 44:
            raise RuntimeError(f"mainline TTS produced no WAV for line {item['index']}")
    return {"synthesized": len(tasks)}


def _worker(manifest_path: Path) -> int:
    from math import gcd
    import wave
    import numpy as np
    import torch
    from scipy.signal import resample_poly
    from voxcpm import VoxCPM

    tasks = json.loads(manifest_path.read_text(encoding="utf-8"))
    torch.set_num_threads(2)
    engine = VoxCPM.from_pretrained(str(VOX_MODEL), load_denoiser=False, optimize=False)
    try:
        src_rate = engine.tts_model.sample_rate
        common = gcd(src_rate, RATE)
        for item in tasks:
            seed = int(item["seed"])
            np.random.seed(seed)
            torch.manual_seed(seed)
            sound = np.asarray(
                engine.generate(
                    text=str(item["text"]).replace("\n", ""),
                    reference_wav_path=str(item["ref_wav"]),
                    cfg_value=2.0,
                    inference_timesteps=10,
                ),
                dtype=np.float32,
            )
            if sound.ndim != 1 or not sound.size or not np.isfinite(sound).all():
                raise ValueError(f"Invalid VoxCPM2 audio for line {item['index']}")
            if src_rate != RATE:
                sound = resample_poly(sound, RATE // common, src_rate // common)
            pcm = np.round(np.clip(sound, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
            with wave.open(str(item["out_wav"]), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(RATE)
                wf.writeframes(pcm)
    finally:
        del engine
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "worker":
        raise SystemExit(_worker(Path(sys.argv[2])))
