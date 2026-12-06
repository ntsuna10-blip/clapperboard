"""Content checks behind Basalt preflight, backed by atomic local receipts."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import time

from clapperboard.produce import _lock_guard, write_json

BLOCK = 8 << 20
TAIL = 64 << 20
BASALT_HEADER = 64 << 10
SCHEMA = "clapperboard-basalt-weight-verification/1"
MISMATCH = "MODEL_SHA256_MISMATCH"
INSTABILITY = "HARDWARE_READ_INSTABILITY"


def _identity(path, info):
    return {"path": os.path.normcase(str(path)), "size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "file_id": info.st_ino, "volume": info.st_dev}


def identity_matches(identity):
    path = Path(identity["path"])
    try:
        return _identity(path.resolve(), path.stat()) == identity
    except OSError:
        return False


def _read(stream, offset, count):
    stream.seek(offset)
    data = stream.read(count)
    if len(data) != count:
        raise OSError(f"Short model read at {offset}")
    return data


def _header_size(path, size, prefix):
    if path.suffix.lower() == ".safetensors" and len(prefix) >= 8:
        declared = int.from_bytes(prefix[:8], "little")
        if 0 < declared <= min(size - 8, 100_000_000):
            return declared + 8
    return min(size, BASALT_HEADER)


class _ReadInstability(OSError):
    def __init__(self, offset, count, first, second):
        super().__init__(f"Model block varied at byte {offset}")
        self.block = {"offset": offset, "bytes": count, "first_sha256": first, "second_sha256": second}


def _checked_read(stream, offset, count):
    try:
        return _read(stream, offset, count)
    except OSError:
        data = _read(stream, offset, count)
        raise _ReadInstability(offset, count, None, hashlib.sha256(data).hexdigest()) from None


def _sample(stream, path, size):
    prefix = _checked_read(stream, 0, min(8, size))
    header = _header_size(path, size, prefix)
    values = {}
    for name, start, end in (("header", 0, header), ("tail", max(0, size - TAIL), size)):
        value = hashlib.sha256()
        for offset in range(start, end, BLOCK):
            value.update(_checked_read(stream, offset, min(BLOCK, end - offset)))
        values[name] = {"bytes": end - start, "sha256": value.hexdigest()}
    return values


def _full(stream, path, size, expected, baseline):
    # Derive sample pins from the exact stream used by the verified full hash.
    value, header, tail = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    header_size, tail_start = 0, max(0, size - TAIL)
    blocks = []
    for offset in range(0, size, BLOCK):
        count = min(BLOCK, size - offset)
        data = _checked_read(stream, offset, count)
        digest = hashlib.sha256(data).hexdigest()
        if offset // BLOCK < len(baseline) and digest != baseline[offset // BLOCK]:
            again = hashlib.sha256(_checked_read(stream, offset, count)).hexdigest()
            if again != digest:
                raise _ReadInstability(offset, count, digest, again)
        blocks.append(digest)
        value.update(data)
        if offset == 0:
            header_size = _header_size(path, size, data)
        if offset < header_size:
            header.update(data[:header_size - offset])
        if offset + count > tail_start:
            tail.update(data[max(0, tail_start - offset):])
    actual = value.hexdigest()
    if actual != expected and not baseline:
        # A full checksum alone cannot identify a changed byte. Replay each
        # block against the first read, stopping as soon as two reads differ.
        for index, digest in enumerate(blocks):
            offset = index * BLOCK
            count = min(BLOCK, size - offset)
            again = hashlib.sha256(_checked_read(stream, offset, count)).hexdigest()
            if again != digest:
                raise _ReadInstability(offset, count, digest, again)
    samples = {"header": {"bytes": header_size, "sha256": header.hexdigest()},
               "tail": {"bytes": size - tail_start, "sha256": tail.hexdigest()}}
    return actual, samples, blocks


@contextmanager
def _receipt(path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        guard = path.with_suffix(".lock").open("a+b")
    except OSError:
        yield None
        return
    with guard:
        deadline = time.monotonic() + 300
        while True:
            try:
                _lock_guard(guard)
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.2)
            else:
                break
        yield path


def _load(path, expected):
    if path is None:
        return {}
    try:
        row = json.loads(path.read_bytes())
        if (row.get("schema") == SCHEMA and row.get("sha256") == row.get("expected_sha256") == expected
                and not row.get("blocker") and row.get("block_bytes") == BLOCK
                and all(isinstance(row.get(name), dict) for name in ("identity", "samples"))
                and isinstance(row.get("blocks"), list)):
            return row
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def _verify(path, expected, receipt):
    result = {"mode": "full", "sha256": None, "blocker": None}
    blocks = []
    try:
        with path.open("rb", buffering=0) as stream:
            info = os.fstat(stream.fileno())
            before = result["identity"] = _identity(path, info)
            if not stat.S_ISREG(info.st_mode) or before != _identity(path, path.stat()):
                return result | {"blocker": "MODEL_CHANGED_DURING_VERIFICATION"}, blocks
            pinned = _load(receipt, expected) if info.st_ino else {}
            sampled = None
            if pinned.get("identity") == before:
                sampled = _sample(stream, path, info.st_size)
            if pinned and sampled == pinned["samples"]:
                result.update(mode="sampled-cache", sha256=expected, samples=sampled)
            else:
                baseline = pinned.get("blocks", [])
                if len(baseline) != (info.st_size + BLOCK - 1) // BLOCK:
                    baseline = []
                actual, samples, blocks = _full(stream, path, info.st_size, expected, baseline)
                result.update(sha256=actual, samples=samples)
                if actual != expected:
                    result["blocker"] = MISMATCH
                elif sampled is not None and sampled != samples:
                    name = next(key for key in samples if samples[key] != sampled[key])
                    offset = 0 if name == "header" else max(0, info.st_size - TAIL)
                    result.update(blocker=INSTABILITY, unstable_block={
                        "offset": offset, "bytes": samples[name]["bytes"],
                        "first_sha256": sampled[name]["sha256"], "second_sha256": samples[name]["sha256"]})
            if before != _identity(path, os.fstat(stream.fileno())) or not identity_matches(before):
                result["blocker"] = "MODEL_CHANGED_DURING_VERIFICATION"
    except _ReadInstability as exc:
        if identity_matches(result["identity"]):
            result.update(blocker=INSTABILITY, unstable_block=exc.block)
        else:
            result["blocker"] = "MODEL_CHANGED_DURING_VERIFICATION"
    except OSError as exc:
        result.update(blocker="MODEL_READ_FAILED", error=str(exc))
    return result, blocks


def verify(path: Path, expected: str, cache: Path):
    path = path.resolve()
    expected = expected.lower()
    key = hashlib.sha256(os.path.normcase(str(path)).encode() + bytes(1) + expected.encode()).hexdigest()
    try:
        with _receipt(cache / f"{key}.json") as receipt:
            result, blocks = _verify(path, expected, receipt)
            if receipt is not None and (result["blocker"] or (result["mode"] == "full" and result["identity"]["file_id"])):
                row = result | {"schema": SCHEMA, "expected_sha256": expected, "block_bytes": BLOCK,
                                "blocks": [] if result["blocker"] else blocks}
                try:
                    write_json(receipt, row, final_lf=True)
                except OSError as exc:
                    result["receipt_error"] = str(exc)
                    if result["blocker"]:
                        # Never silently leave a previously trusted receipt after a failed check.
                        receipt.unlink(missing_ok=True)
                else:
                    result["receipt"] = str(receipt)
            elif receipt is not None and result["mode"] == "sampled-cache":
                result["receipt"] = str(receipt)
    except OSError as exc:
        return {"mode": "full", "sha256": None, "blocker": "MODEL_READ_FAILED", "error": str(exc)}
    if result["blocker"] == INSTABILITY:
        result["repair"] = "repair:basalt-nvme-read-instability"
    return result
