"""Reuse verified normalized segments without changing selected source receipts."""

from hashlib import file_digest, sha256
import json
from pathlib import Path
from stat import S_ISDIR
from tempfile import TemporaryDirectory

from comfy_reconcile import json_sha256
from development.local_comfy_trial import write_new
from episode_animatic import bounded_read
from episode_library import plain_entry
from media_runtime import BIN, MAX_VIDEO_BYTES
import video_conform


CACHE_DIR = "story-normalized-segments-v1"
PART_NAME = "segment.mp4"


def digest_file(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


class SegmentCache:
    def __init__(self, data):
        self.folder = data.absolute() / CACHE_DIR
        if any(plain_entry(parent, S_ISDIR) is None for parent in self.folder.parents):
            raise ValueError("Segment cache parent is missing or unsafe")
        self.folder.mkdir(exist_ok=True)
        if plain_entry(self.folder, S_ISDIR) is None:
            raise ValueError("Segment cache folder is unsafe")
        sources = (Path(__file__).with_name("assemble_comfy.py"), Path(video_conform.__file__),
                   BIN / "ffmpeg.exe", *sorted(BIN.glob("*.dll")))
        self.encoder_sha256 = json_sha256({file.name: digest_file(file) for file in sources})

    def binding(self, source, segment, spec):
        return {"source_sha256": source, "segment": segment,
                "delivery": {key: spec[key] for key in ("width", "height", "fps")},
                "encoder_sha256": self.encoder_sha256}

    def reuse(self, binding, target):
        folder = self.folder / json_sha256(binding)
        if plain_entry(folder, S_ISDIR) is None:
            return False
        try:
            record = json.loads(bounded_read(folder / "receipt.json", 32 * 1024))
            if record["binding"] != binding:
                return False
            body = bounded_read(folder / PART_NAME, MAX_VIDEO_BYTES)
            if (len(body), sha256(body).hexdigest()) != (record["bytes"], record["sha256"]):
                return False
        except (OSError, TypeError, ValueError, KeyError):
            return False
        with target.open("xb") as stream:
            stream.write(body)
        return record["sha256"]

    def save(self, binding, part):
        target = self.folder / json_sha256(binding)
        body = bounded_read(part, MAX_VIDEO_BYTES)
        digest = sha256(body).hexdigest()
        if target.exists() or target.is_symlink():
            # Leave an invalid older cache entry available for diagnosis.
            return digest
        with TemporaryDirectory(prefix=".segment-", dir=self.folder) as work:
            bundle = Path(work) / "entry"
            bundle.mkdir()
            (bundle / PART_NAME).write_bytes(body)
            write_new(bundle / "receipt.json", {"binding": binding, "bytes": len(body), "sha256": digest})
            try:
                bundle.rename(target)
            except OSError:
                if not target.exists():
                    raise
        return digest
