"""Shared dialogue-text normalization and similarity for ASR comparisons.

Local ASR returns Mandarin that can differ from the expected line in script
(simplified vs traditional), punctuation and homophones. Every recognisability
check must compare the same normalized form, so the rules live here once:

* LCMapStringEx (zh-TW, LCMAP_SIMPLIFIED_CHINESE) folds Traditional to Simplified;
* only alphanumeric characters are kept (punctuation/spaces are not speech);
* the second-person pronoun variant 妳 is folded to 你 (same sound and meaning).

No ASR or ML runtime is imported: this module is safe for the core production
path (production.output_sanity), while the older review scripts keep importing
the same function.
"""
from __future__ import annotations

from difflib import SequenceMatcher

_LCMAP_SIMPLIFIED_CHINESE = 0x02000000
_LOCALE = "zh-TW"


def _simplify(text: str) -> str:
    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(len(text) * 2 + 8)
        result = ctypes.windll.kernel32.LCMapStringEx(  # type: ignore[attr-defined]
            _LOCALE, _LCMAP_SIMPLIFIED_CHINESE, text, len(text), buffer,
            len(buffer), None, None, 0)
    except (AttributeError, ImportError, OSError):
        return text
    return buffer.value if result else text


def normalize_text(text: str) -> str:
    """Fold script/punctuation variation so ASR text can be compared to the line."""
    value = _simplify(str(text or "")).replace("什麽", "什么")
    return "".join(char for char in value if char.isalnum()).replace("妳", "你")


def text_similarity(expected: str, heard: str) -> float:
    """0..1 SequenceMatcher ratio over the normalized forms, rounded to 3 decimals."""
    left, right = normalize_text(expected), normalize_text(heard)
    if not left or not right:
        return 1.0 if not left and not right else 0.0
    return round(SequenceMatcher(None, left, right).ratio(), 3)
