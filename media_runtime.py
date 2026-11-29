"""Pinned media tools and content-addressed provider video files."""
from hashlib import sha256
from pathlib import Path
import os
import re
from stat import S_ISDIR

from episode_animatic import bounded_read
from episode_library import plain_entry


import release_env
BIN = release_env.runtime("ffmpeg") / "bin"
VIDEO_DIR = "comfy-video"
MAX_VIDEO_BYTES = 64 * 1024 * 1024


class MissingMediaTool(FileNotFoundError):
    pass


def require_media_tool(path):
    if not path.is_file():
        raise MissingMediaTool(f"{path.name} missing at {path}. Restore the pinned BtbN ZIP "
                               "and its DLLs using development/TOOL_RESEARCH.md.")
    return path


def read_verified_video(data_dir, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid verified video digest")
    folder = data_dir / VIDEO_DIR
    if plain_entry(data_dir, S_ISDIR) is None or plain_entry(folder, S_ISDIR) is None:
        raise FileNotFoundError("Verified video folder missing or unsafe")
    body = bounded_read(folder / f"{digest}.mp4", MAX_VIDEO_BYTES)
    if sha256(body).hexdigest() != digest:
        raise ValueError("Verified video bytes changed")
    return body
