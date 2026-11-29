"""Read-only image catalog for the first episode's designated local folder."""
import base64
from hashlib import sha256
import os
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG

from reference_image import MAX_BYTES, ReferenceImage

LIBRARY_PATH = "/api/production/first-episode/library"
LIBRARY_DIR = Path(__file__).resolve().parent / "data" / "episodes"
SUPPORTED_TYPES = {".jpg", ".jpeg", ".png"}


def plain_entry(path: Path, test):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not test(info.st_mode) or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info


def catalog(root: Path):
    if not plain_entry(root, S_ISDIR):
        return {}
    entries = {}
    for path in sorted(root.iterdir(), key=lambda entry: entry.name.casefold()):
        if len(entries) >= 128:
            break
        if path.suffix.casefold() not in SUPPORTED_TYPES:
            continue
        info = plain_entry(path, S_ISREG)
        if info is None or not 0 < info.st_size <= MAX_BYTES:
            continue
        identity = f"{path.name}\0{info.st_mtime_ns}\0{info.st_size}"
        key = sha256(identity.encode("utf-8")).hexdigest()
        entries[key] = (path, info)
    return entries


def read_image(root: Path, key: str):
    entry = catalog(root).get(key)
    if entry is None:
        return None
    path, expected = entry
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_mtime_ns, opened.st_size) != (
            expected.st_dev, expected.st_ino, expected.st_mtime_ns, expected.st_size,
        ):
            return None
        content = stream.read(MAX_BYTES + 1)
    actual = plain_entry(path, S_ISREG)
    if (actual is None or len(content) != expected.st_size or actual.st_size != expected.st_size
            or actual.st_mtime_ns != expected.st_mtime_ns or actual.st_ino != expected.st_ino):
        return None
    return ReferenceImage.read(base64.b64encode(content).decode("ascii"))
