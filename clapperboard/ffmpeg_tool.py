"""Install FFmpeg into the runtime directory from the same command the installer and Studio use.

The download is the user's own action: Clapperboard fetches BtbN's GPL build at install time and
records where it came from, it does not redistribute the binaries.
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path

from clapperboard import dependencies
from clapperboard.tool_paths import ROOT

URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-8.1.zip"
DEFAULT_DIR = ROOT / "runtime" / "ffmpeg"


def installed(directory: Path | None = None) -> bool:
    target = Path(directory or DEFAULT_DIR) / "bin"
    return all((target / f"{name}.exe").is_file() for name in ("ffmpeg", "ffprobe"))


def install(directory: Path | None = None) -> dict:
    """Download, unpack and verify ffmpeg/ffprobe; raises with the reason when it fails."""
    dest = Path(directory or DEFAULT_DIR)
    if installed(dest):
        return {"path": str(dest), "installed": True, "reused": True}
    with tempfile.TemporaryDirectory(prefix="clapperboard-ffmpeg-") as tmp:
        work = Path(tmp)
        archive = dependencies._download(URL, work / "ffmpeg.zip")
        unpacked = work / "unpacked"
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(unpacked)
        (one,) = [path for path in unpacked.glob("*/bin") if path.is_dir() and (path / "ffmpeg.exe").is_file()]
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "bin").mkdir(parents=True, exist_ok=True)
        for name in ("ffmpeg", "ffprobe"):
            shutil.copyfile(one / f"{name}.exe", dest / "bin" / f"{name}.exe")
        license_file = one.parent / "LICENSE.txt"
        if license_file.is_file():
            shutil.copyfile(license_file, dest / "LICENSE.txt")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (dest / "SOURCE.txt").write_text(
        f"Downloaded by Clapperboard at install time from {URL} (FFmpeg, GPL).\n"
        f"Archive SHA-256: {digest}\nNot redistributed by Clapperboard.\n", encoding="utf-8")
    if not installed(dest):
        raise ValueError("FFmpeg 解壓後找不到 ffmpeg.exe 或 ffprobe.exe")
    return {"path": str(dest), "installed": True, "reused": False, "archive_sha256": digest}
