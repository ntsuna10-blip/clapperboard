"""Resolve local tool and model paths without an installation-specific drive."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_ENV = "CLAPPERBOARD_MODELS"
BLENDER_ENV = "CLAPPERBOARD_BLENDER"
FFMPEG_DIR_ENV = "CLAPPERBOARD_FFMPEG_DIR"
FFMPEG_BIN_RELATIVE = Path("runtime/ffmpeg/bin")


def settings(tools: Path | None = None, root: Path = ROOT) -> dict:
    """Tracked defaults overlaid by the untracked machine-local config/tools.local.json."""
    config = tools or root / "config" / "tools.json"
    merged = json.loads(config.read_bytes()) if config.is_file() else {}
    local = config.with_name("tools.local.json")
    if local.is_file():
        merged |= json.loads(local.read_bytes())
    return merged


def models_root(tools: Path | None = None, root: Path = ROOT) -> Path:
    config = tools or root / "config" / "tools.json"
    value = os.environ.get(MODELS_ENV) or settings(tools, root).get("models", "models")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Set {MODELS_ENV} or specify a directory in {config} under models")
    return (root / Path(value).expanduser()).resolve()


def blender_path(tools: Path | None = None, root: Path = ROOT) -> Path:
    config = tools or root / "config" / "tools.json"
    setting = os.environ.get(BLENDER_ENV) or settings(tools, root)["blender"]
    if setting != "blender":
        return (root / Path(setting).expanduser()).resolve()
    if on_path := shutil.which("blender"):
        return Path(on_path).resolve()
    installed = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Blender Foundation"
    releases = []
    for exe in installed.glob("Blender */blender.exe"):
        match = re.fullmatch(r"Blender (\d+(?:\.\d+)*)", exe.parent.name)
        if match and exe.is_file():
            releases.append((tuple(map(int, match[1].split("."))), exe))
    return max(releases)[1] if releases else root / "blender.exe"
