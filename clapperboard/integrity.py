"""Stable hashes shared by production and the read-only receipt verifier."""

import hashlib
import json
import re
import stat
from pathlib import Path


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def compare_sha256(path, expected, actual, *, size=None, actual_size=None):
    row = {"path": str(path), "expected_sha256": expected, "actual_sha256": actual}
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        return {**row, "state": "FAILED", "reason": f"Invalid SHA-256 for {path}"}
    if actual is None:
        return {**row, "state": "MISSING", "reason": f"MISSING {path}"}
    different_size = size is not None and actual_size != size
    if different_size or actual != expected.lower():
        detail = f"; size expected {size}, actual {actual_size}" if different_size else ""
        return {**row, "state": "CORRUPT", "reason": f"CORRUPT {path}: expected {expected}, actual {actual}{detail}"}
    return {**row, "state": "COMPLETED", "reason": None}


def verify_file(path: Path, expected, *, size=None) -> dict:
    """Check current bytes. Metadata alone cannot detect a same-size edit with restored mtime."""
    different_size = False
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise FileNotFoundError(str(path))
        # A length mismatch already establishes corruption. Still read the hash for the report.
        different_size = size is not None and info.st_size != size
        return compare_sha256(path, expected, sha256(path), size=size, actual_size=info.st_size)
    except FileNotFoundError:
        return compare_sha256(path, expected, None)
    except OSError as exc:
        state = "CORRUPT" if different_size else "FAILED"
        return {"state": state, "path": str(path), "expected_sha256": expected,
                "actual_sha256": None, "reason": f"{state} {path}: could not read hash: {exc}"}


def check_entries(run, entries, *, delivery=False):
    """Bind recorded paths to the selected run. Historical flat deliveries may be relocated."""
    root = run.resolve()
    seen = set()
    checks = []
    for entry in entries:
        try:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"]:
                raise ValueError("Output receipt lacks a path")
            path = Path(entry["path"])
            if delivery and path.is_absolute() and not path.is_relative_to(root):
                path = Path(path.name)
            path = root / path
            if not path.is_relative_to(root) or path.resolve() != path:
                raise ValueError(f"Output outside run: {path}")
            if path in seen:
                raise ValueError(f"Duplicate output: {path}")
            seen.add(path)
            check = verify_file(path, entry.get("sha256"), size=entry.get("size_bytes", entry.get("size")))
        except (ValueError, OSError) as exc:
            check = {"path": entry.get("path") if isinstance(entry, dict) else None, "state": "FAILED",
                     "expected_sha256": entry.get("sha256") if isinstance(entry, dict) else None,
                     "actual_sha256": None, "reason": str(exc)}
        checks.append(check)
    return checks


def output_status(checks, expected, error=None):
    issues = [row for row in checks if row["state"] != "COMPLETED"]
    states = {row["state"] for row in issues}
    state = next((s for s in ("CORRUPT", "MISSING", "FAILED") if s in states), "FAILED" if error else "COMPLETED")
    return {"state": state, "first_error": issues[0]["reason"] if issues else error,
            "integrity_errors": issues, "progress": {"outputs": [len(checks) - len(issues), expected]}}


def delivery_status(run, receipt, *, checks=None):
    outputs = receipt.get("outputs")
    outputs = outputs if isinstance(outputs, dict) else {}
    stages = receipt.get("stages", {})
    required = {"video"}
    if stages.get("cover") in ("done", "skipped"):
        required.add("cover")
    missing = sorted(required - outputs.keys())
    if checks is None:
        checks = check_entries(run, outputs.values(), delivery=True)
    error = f"Delivery receipt lacks required output: {', '.join(missing)}" if missing else None
    if receipt["technical_qc"].get("pass") is not True:
        error = error or "Technical QC failed"
    status = output_status(checks, len(outputs) + len(missing), error)
    status["progress"] = {**stages, **status["progress"]}
    return status
