"""Open a verified loopback review in the installed Windows VLC player."""

import os
from pathlib import Path
from stat import S_ISREG
import subprocess

from episode_library import plain_entry


VLC_REVIEW_PATH = "/api/review-vlc"


def find_vlc():
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if root := os.environ.get(key):
            path = Path(root) / "VideoLAN" / "VLC" / "vlc.exe"
            if path.is_absolute() and plain_entry(path, S_ISREG) is not None:
                return path
    raise FileNotFoundError("VLC is not installed in the normal Windows program folders")


def open_vlc(executable, url):
    subprocess.Popen([str(executable), "--no-one-instance", url], cwd=executable.parent,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
