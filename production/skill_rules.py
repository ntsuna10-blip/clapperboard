"""Deterministic skill contracts & retiming rules persisted from LS5 skills."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

CONTRACTS_PATH = Path(__file__).resolve().with_name("skill_contracts.json")


def load_contracts(path: Path | None = None) -> dict[str, Any]:
    target = path or CONTRACTS_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def compute_retimed_shot_frames(
    wav_ms_by_shot: dict[int, int],
    *,
    num_shots: int = 8,
    base_frames: int = 90,
    fps: int = 24,
    quantum: int = 6,
    pad_ms: int = 500,
) -> dict[str, int]:
    """Extend any shot whose dialogue WAV exceeds base window; never truncate WAV."""
    out: dict[str, int] = {}
    for num in range(1, num_shots + 1):
        wav_ms = int(wav_ms_by_shot.get(num, 0) or 0)
        if wav_ms <= 0:
            out[str(num)] = base_frames
            continue
        needed = math.ceil(((wav_ms + pad_ms) / 1000.0) * fps)
        rounded = math.ceil(needed / quantum) * quantum
        out[str(num)] = max(base_frames, rounded)
    return out


def validate_subtitle_cue(zh: str, en: str, *, zh_max_chars: int = 12) -> tuple[bool, str]:
    """Verify 1-line ZH (<=12 chars) + 1-line EN subtitle contract."""
    if "\n" in zh or "\r" in zh:
        return False, "ZH must be a single line"
    if "\n" in en or "\r" in en:
        return False, "EN must be a single line"
    if not zh.strip() or not en.strip():
        return False, "Both ZH and EN must be non-empty"
    if len(zh.strip()) > zh_max_chars:
        return False, f"ZH exceeds {zh_max_chars} chars ({len(zh.strip())})"
    return True, "ok"
