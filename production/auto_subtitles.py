"""Zero-coding-agent-token subtitle condensation & story scaffolding."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any


def condense_zh_deterministic(text: str, max_chars: int = 12) -> str:
    """Condense Chinese dialogue into one crisp <=12-char line."""
    clean = " ".join(str(text or "").splitlines()).strip()
    if len(clean) <= max_chars:
        return clean
    for sep in ("！", "？", "。", "，", "；", "、"):
        if sep in clean:
            parts = [p.strip() for p in clean.split(sep) if p.strip()]
            if parts:
                candidate = parts[0] + (sep if sep in ("！", "？", "。") and len(parts[0]) < max_chars else "")
                if 4 <= len(candidate) <= max_chars:
                    return candidate
    return clean[:max_chars].rstrip("，、； ")


def condense_en_deterministic(text: str, max_chars: int = 44) -> str:
    """Normalize English subtitle into a single compact line."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return "..."
    if len(clean) <= max_chars:
        return clean
    return clean[: max_chars - 1].rstrip() + "…"


def generate_subtitles(
    cues: list[dict[str, Any]],
    cache_path: Path | None = None,
) -> list[dict[str, str]]:
    """Produce 1-line ZH (<=12 chars) + 1-line EN subtitles with cache reuse."""
    if cache_path is not None and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, list) and len(cached) == len(cues):
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    results: list[dict[str, str]] = []
    for idx, cue in enumerate(cues):
        raw_zh = str(cue.get("text_zh_raw") or cue.get("text") or "")
        raw_en = str(cue.get("text_en") or f"Dialogue line {idx + 1}.")
        results.append({
            "zh": condense_zh_deterministic(raw_zh, 12),
            "en": condense_en_deterministic(raw_en),
        })

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return results


def scaffold_story_from_topic(title: str, topic: str) -> dict[str, Any]:
    """Create a deterministic 8-shot story/dialogue template without a coding agent."""
    cues = [
        {"shot": 2, "speaker": "C01", "text": f"{title[:6]}開場準備好了！", "text_en": "Opening scene ready!"},
        {"shot": 4, "speaker": "C02", "text": f"這波{topic[:6]}真精彩！", "text_en": "Things are heating up!"},
        {"shot": 7, "speaker": "C01", "text": "完美收尾，準時交付！", "text_en": "Clean finish, right on time!"},
    ]
    return {
        "title": title,
        "topic": topic,
        "shots": [{"number": n, "frames": 90} for n in range(1, 9)],
        "dialogue": cues,
    }
