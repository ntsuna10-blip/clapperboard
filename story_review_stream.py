"""Serve already-published story videos from short-lived verified Windows read handles."""

from collections import OrderedDict
from contextlib import contextmanager
from hashlib import file_digest
import msvcrt
import os
from stat import S_ISDIR, S_ISREG
from threading import Lock, Timer

import pywintypes
import win32con
import win32file

from episode_library import plain_entry


def locked_read(path, limit, expected_size, *, mp4):
    if any(plain_entry(parent, S_ISDIR) is None for parent in path.parents):
        raise FileNotFoundError("Review folder is missing or unsafe")
    before = plain_entry(path, S_ISREG)
    if before is None or before.st_nlink != 1 or not 0 < before.st_size <= limit:
        raise FileNotFoundError("Review file is missing or unsafe")
    try:
        handle = win32file.CreateFile(str(path), win32con.GENERIC_READ, win32con.FILE_SHARE_READ,
                                     None, win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, None)
    except pywintypes.error as error:
        raise OSError("Could not lock review file to its verified version") from error
    descriptor = None
    try:
        final_path = win32file.GetFinalPathNameByHandle(handle, 0)
        if os.path.normcase(final_path.removeprefix("\\\\?\\")) != os.path.normcase(str(path)):
            raise FileNotFoundError("Review file resolved outside the expected path")
        descriptor = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
    except pywintypes.error as error:
        raise OSError("Could not verify review file location") from error
    finally:
        if descriptor is None:
            handle.Close()
        else:
            handle.Detach()
    try:
        file = os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
    try:
        opened = os.fstat(file.fileno())
        if (not os.path.samestat(before, opened) or opened.st_mtime_ns != before.st_mtime_ns
                or opened.st_size != before.st_size or opened.st_nlink != 1):
            raise FileNotFoundError("Review file changed")
        if expected_size is not None and opened.st_size != expected_size:
            raise ValueError("Review file size differs from its receipt")
        if mp4:
            if file.read(8)[4:] != b"ftyp":
                raise ValueError("Expected a local MP4 container")
            file.seek(0)
        return file, opened
    except BaseException:
        file.close()
        raise


class VerifiedStoryStreams:
    """Keep a small number of verified artifacts pinned briefly between player requests."""

    def __init__(self, *, capacity=4, keep_seconds=15):
        self.capacity = capacity
        self.keep_seconds = keep_seconds
        self.entries = OrderedDict()
        self.lock = Lock()
        self.closed = False

    @contextmanager
    def open(self, path, digest, limit, *, expected_size=None, mp4=False):
        path = path.absolute()
        file, info = locked_read(path, limit, expected_size, mp4=mp4)
        with file:
            cache_key = (path, digest)
            with self.lock:
                if self.closed:
                    raise OSError("Review streaming has closed")
                entry = self.entries.get(cache_key)
                if entry is not None and os.path.samestat(info, os.fstat(entry[0].fileno())):
                    self.entries.move_to_end(cache_key)
                else:
                    if entry is not None:
                        del self.entries[cache_key]
                        entry[1].cancel()
                        entry[0].close()
                    if file_digest(file, "sha256").hexdigest() != digest:
                        raise ValueError("Review file bytes changed")
                    # Separate handles give each HTTP response its own seek position. Each denies writes and deletion.
                    pinned, pinned_info = locked_read(path, limit, expected_size, mp4=mp4)
                    if not os.path.samestat(info, pinned_info):
                        pinned.close()
                        raise FileNotFoundError("Review file changed after verification")
                    timer = Timer(self.keep_seconds, self.expire, args=(cache_key, pinned))
                    timer.daemon = True
                    self.entries[cache_key] = (pinned, timer)
                    timer.start()
                    if len(self.entries) > self.capacity:
                        _, (discarded, discarded_timer) = self.entries.popitem(last=False)
                        discarded_timer.cancel()
                        discarded.close()
            file.seek(0)
            yield file, info.st_size

    def expire(self, key, file):
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None and entry[0] is file:
                del self.entries[key]
                file.close()

    def close(self):
        with self.lock:
            self.closed = True
            for file, timer in self.entries.values():
                timer.cancel()
                file.close()
            self.entries.clear()
