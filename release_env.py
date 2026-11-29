"""Portable location defaults for the public LS5 / Clapperboard release build.

The development tree resolves external tools, model weights and runtime state
from fixed absolute paths. The public build resolves the same locations relative
to the installed application root, or from environment variables, so no
developer path is compiled into the release.

The installed layout is::

    <root>/versions/<build-id>/app/   application (this module lives here)
    <root>/runtime/python/            bundled CPython
    <root>/runtime/ffmpeg/bin/        bundled FFmpeg subset
    <root>/data/                      default data directory

LS5_ROOT, LS5_DATA_DIR, LS5_RUNTIME_DIR, LS5_TOOLS_DIR, LS5_MODEL_DIR and
LS5_FFMPEG / LS5_FFMPEG_EXE override the corresponding locations.

This module is part of the release overlay; it is not in the upstream tree.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def root() -> Path:
    value = _first_env("LS5_ROOT")
    if value:
        return Path(value).resolve()
    # <root>/versions/<build-id>/app -> <root>
    for candidate in (APP_ROOT.parent.parent.parent, APP_ROOT.parent):
        if (candidate / "runtime").is_dir() or (candidate / "data").is_dir():
            return candidate
    return APP_ROOT


def data_dir() -> Path:
    value = _first_env("LS5_DATA_DIR")
    return Path(value).resolve() if value else root() / "data"


def runtime_dir() -> Path:
    value = _first_env("LS5_RUNTIME_DIR")
    return Path(value).resolve() if value else root() / "runtime"


def tools_dir() -> Path:
    value = _first_env("LS5_TOOLS_DIR")
    return Path(value).resolve() if value else root() / ".tools"


def model_dir() -> Path:
    value = _first_env("LS5_MODEL_DIR")
    return Path(value).resolve() if value else root() / "models"


def data(*parts: str) -> Path:
    return data_dir().joinpath(*parts)


def runtime(*parts: str) -> Path:
    return runtime_dir().joinpath(*parts)


def tools(*parts: str) -> Path:
    return tools_dir().joinpath(*parts)


def models(*parts: str) -> Path:
    return model_dir().joinpath(*parts)


def app_path(*parts: str) -> Path:
    return root().joinpath(*parts)


def ffmpeg_bin() -> Path:
    return runtime("ffmpeg", "bin")


def ffmpeg_exe() -> Path:
    value = _first_env("LS5_FFMPEG", "LS5_FFMPEG_EXE")
    if value:
        return Path(value)
    return ffmpeg_bin() / "ffmpeg.exe"


def ffprobe_exe() -> Path:
    value = _first_env("LS5_FFPROBE", "LS5_FFPROBE_EXE")
    if value:
        return Path(value)
    return ffmpeg_bin() / "ffprobe.exe"


def python_exe() -> Path:
    value = _first_env("LS5_PYTHON")
    if value:
        return Path(value)
    return runtime("python", "python.exe")
