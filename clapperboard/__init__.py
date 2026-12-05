"""Clapperboard package metadata and local release identity."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

__version__ = "3.0.0"


def utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _git_root(root: Path | None = None) -> Path | None:
    candidates = [root] if root is not None else []
    candidates += [Path(__file__).resolve().parent.parent, Path.cwd()]
    for candidate in candidates:
        if candidate is not None and (candidate / ".git").exists():
            return candidate
    return None


def git_commit(root: Path | None = None) -> str | None:
    """Short HEAD of the checkout, or None when no git metadata is available."""
    repo = _git_root(root)
    if repo is None:
        return None
    try:
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                           stdin=subprocess.DEVNULL,
                           creationflags=0x08000000 if sys.platform == "win32" else 0)
    except (OSError, subprocess.SubprocessError):
        return None
    commit = r.stdout.strip()
    return commit if r.returncode == 0 and commit else None


def version_string() -> str:
    return f"clapperboard {__version__} (git {git_commit() or 'unknown'})"
