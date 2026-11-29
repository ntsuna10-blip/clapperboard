"""Deterministic skill contracts & retiming rules persisted from LS5 skills."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

CONTRACTS_PATH = Path(__file__).resolve().with_name("skill_contracts.json")


def load_contracts(path: Path | None = None) -> dict[str, Any]:
    target = path or CONTRACTS_PATH
    return json.loads(target.read_text(encoding="utf-8"))


_ACTION_BEAT_SPLIT = re.compile(r"[，,、；;。！？!?…]+")


def action_beats(text: Any) -> int:
    """Count physical action beats in a direction line (clauses are beats).

    A beat is one clause the performer has to play; separators are the CJK/ASCII
    sentence and list punctuation used by story beats and blocking notes.
    """
    clauses = [part for part in _ACTION_BEAT_SPLIT.split(str(text or "")) if part.strip()]
    return max(1, len(clauses))


def compute_retimed_shot_frames(
    wav_ms_by_shot: dict[int, int],
    *,
    num_shots: int = 8,
    base_frames: int = 90,
    base_frames_by_shot: dict[int, int] | None = None,
    fps: int = 24,
    quantum: int = 6,
    pad_ms: int = 500,
) -> dict[str, int]:
    """Extend any shot whose dialogue WAV exceeds base window; never truncate WAV.

    ``base_frames_by_shot`` lets a content-derived plan raise the base of individual
    shots (plan duration in frames). A shot always keeps the larger of its base and
    its retimed dialogue window, so a longer plan never truncates a WAV and a short
    plan never pulls the voice window below its own need.
    """
    out: dict[str, int] = {}
    for num in range(1, num_shots + 1):
        planned = int((base_frames_by_shot or {}).get(num, 0) or 0)
        base = max(int(base_frames), planned)
        wav_ms = int(wav_ms_by_shot.get(num, 0) or 0)
        if wav_ms <= 0:
            out[str(num)] = base
            continue
        needed = math.ceil(((wav_ms + pad_ms) / 1000.0) * fps)
        rounded = math.ceil(needed / quantum) * quantum
        out[str(num)] = max(base, rounded)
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
