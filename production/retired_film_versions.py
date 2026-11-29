"""Exact media, job, and source episode revocations from the formal LS5 register."""
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re


import release_env
REGISTER_PATH = release_env.data("retired-media.json")
_REASON = "RETIRED_NEVER_REUSE"


class RetiredFilmError(ValueError):
    pass


@dataclass(frozen=True)
class RetiredFilmVersions:
    jobs: frozenset[str]
    media: frozenset[str]
    sizes: frozenset[int] | None
    source_episodes: frozenset[tuple[str, str]] | None = frozenset()

    @property
    def has_media(self):
        return bool(self.media)

    def contains(self, job_id=None, sha256=None):
        return (isinstance(job_id, str) and job_id.casefold() in self.jobs
                or isinstance(sha256, str) and sha256.lower() in self.media)

    def require_usable(self, job_id=None, sha256=None):
        if self.contains(job_id, sha256):
            raise RetiredFilmError(_REASON)

    def require_project_usable(self, project_id, episode_id, *, job_id=None):
        self.require_usable(job_id=job_id)
        if self.source_episodes is None:
            raise ValueError("Formal retired source episode mapping unavailable")
        if (project_id.casefold(), episode_id.casefold()) in self.source_episodes:
            raise RetiredFilmError(_REASON)

    def check_file(self, stream, expected_sha256=None):
        """Check bytes on this handle, preserving its position (including resumable uploads)."""
        self.require_usable(sha256=expected_sha256)
        if expected_sha256 is None and not self.has_media:
            return
        offset = stream.tell()
        try:
            if expected_sha256 is None and self.sizes is not None:
                if stream.seek(0, os.SEEK_END) not in self.sizes:
                    return
            stream.seek(0)
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
            self.require_usable(sha256=actual)
            if expected_sha256 is not None and actual != expected_sha256.lower():
                raise ValueError("Video bytes do not match the recorded SHA-256")
        finally:
            stream.seek(offset)


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-fA-F0-9]{64}", value):
        raise ValueError("Invalid retired film SHA-256")
    return value.lower()


def _source_episodes(queue_batch):
    sources = queue_batch.get("source_episodes")
    if sources is None:
        return None
    work_ids = [work_id.casefold() for work_id in queue_batch["work_ids"]]
    if not isinstance(sources, dict) or set(sources) != set(work_ids):
        raise ValueError("Retired source episodes must cover the original work IDs")
    episodes = set()
    for source in sources.values():
        if not isinstance(source, dict) or set(source) != {"project_id", "episode_id"}:
            raise ValueError("Invalid retired source episode")
        project_id, episode_id = source["project_id"], source["episode_id"]
        if any(not isinstance(value, str) or not value.strip() for value in (project_id, episode_id)):
            raise ValueError("Invalid retired source episode identity")
        episodes.add((project_id.casefold(), episode_id.casefold()))
    if len(episodes) != len(work_ids):
        raise ValueError("Retired source episode identities must be distinct")
    return frozenset(episodes)


@lru_cache(maxsize=1)
def _read(path, identity):
    with path.open("rb") as stream:
        st = os.fstat(stream.fileno())
        if _identity(st) != identity:
            raise ValueError("Formal retirement register changed during read")
        doc = json.load(stream)
        if _identity(os.fstat(stream.fileno())) != identity:
            raise ValueError("Formal retirement register changed during read")
    versions = doc["multimodal_qa_policy"]["retired_film_versions"]
    if not isinstance(versions, list):
        raise ValueError("Invalid retired_film_versions")
    jobs, media, sizes = set(), set(), {}
    for item in versions:
        if (not isinstance(item, dict) or item.get("state") != _REASON
                or not isinstance(item.get("job_id"), str) or not item["job_id"].strip()
                or not isinstance(item.get("media_sha256"), list)):
            raise ValueError("Invalid retired film version")
        jobs.add(item["job_id"].casefold())
        digests = {_digest(item["sha256"]), *(_digest(value) for value in item["media_sha256"])}
        media.update(digests)
        for digest, size in item.get("bytes_by_sha256", {}).items():
            digest = _digest(digest)
            if (digest not in digests or type(size) is not int or size < 0
                    or sizes.setdefault(digest, size) != size):
                raise ValueError("Invalid retired film byte size")
    queue_batch = (
        doc.get("development_resume_policy", {})
        .get("master_completion", {})
        .get("latest_continuation", {})
        .get("retired_queue_batch")
    )
    source_episodes = frozenset()
    if queue_batch is not None:
        if (not isinstance(queue_batch, dict) or queue_batch.get("state") != _REASON
                or not isinstance(queue_batch.get("batch_id"), str) or not queue_batch["batch_id"].strip()
                or not isinstance(queue_batch.get("work_ids"), list) or not queue_batch["work_ids"]
                or any(not isinstance(work_id, str) or not work_id.strip() for work_id in queue_batch["work_ids"])):
            raise ValueError("Invalid retired_queue_batch")
        jobs.add(queue_batch["batch_id"].casefold())
        jobs.update(work_id.casefold() for work_id in queue_batch["work_ids"])
        source_episodes = _source_episodes(queue_batch)
    return RetiredFilmVersions(frozenset(jobs), frozenset(media),
                               frozenset(sizes.values()) if sizes.keys() == media else None,
                               source_episodes)


def _identity(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def load_retired_versions():
    """Read only the single formal register; a missing or invalid policy blocks use."""
    try:
        return _read(REGISTER_PATH, _identity(REGISTER_PATH.stat()))
    except (KeyError, AttributeError, TypeError, OSError, ValueError) as exc:
        raise ValueError("Formal film retirement policy unavailable or invalid") from exc


@contextmanager
def open_film_input(path):
    """Keep the verified video immutable for its full use on the Windows production host."""
    if os.name != "nt":
        with Path(path).open("rb") as stream:
            yield stream
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    # GENERIC_READ, FILE_SHARE_READ (deny writes and deletes), OPEN_EXISTING.
    handle = create(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as stream:
        yield stream
