"""Resolve the LS5 Gemini key without logging or exporting it."""
import os
from pathlib import Path


def gemini_key():
    if value := os.environ.get("GEMINI_API_KEY"):
        return value
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        return None
    path = Path(os.environ["LOCALAPPDATA"]) / "LS5/director-review/gemini-key.dpapi"
    try:
        encrypted = bytes.fromhex(path.read_text(encoding="ascii"))
    except FileNotFoundError:
        return None
    import win32crypt  # Windows project dependency

    _, plaintext = win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)
    return plaintext.decode("utf-16-le").strip() or None
