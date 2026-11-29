"""Read-only shared resource index (models, LoRA, vision assets).

The library is a cache plus a scanner: it never downloads, never hashes by
default (weights are gigabytes) and never leaves the configured roots.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

SCHEMA = "ls5-resource-index/1"
LIBRARY_SCHEMA = "ls5-resource-library/1"
MAX_ENTRIES = 5000
#: Hard ceiling for the shared-library listing the plugin centre serves.  The
#: listing is one level deep per configured root, so this bounds the dialog
#: without walking every model file on the machine.
MAX_LIBRARY_ENTRIES = 200
LIBRARY_LIMIT = 20
LIBRARY_LIMIT_MAX = 100
SKIP_DIRS = {".git", ".cache", "__pycache__"}


def roots() -> dict[str, Path]:
    from ls5_paths import MODEL_ROOT, VISION_ROOT
    return {
        "model_root": Path(os.environ.get("LS5_MODEL_DIR") or MODEL_ROOT),
        "vision_root": Path(os.environ.get("LS5_VISION_DIR") or VISION_ROOT),
    }


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def scan(root: Path, *, max_entries: int = MAX_ENTRIES) -> list[dict[str, Any]]:
    root = Path(root)
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(current) / name
            try:
                stat = path.stat()
            except OSError:
                continue
            entries.append({
                "path": path.relative_to(root).as_posix(),
                "root": root.name,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
            })
            if len(entries) >= max_entries:
                return entries
    return entries


def scan_library(root: Path, *, max_entries: int = MAX_LIBRARY_ENTRIES) -> list[dict[str, Any]]:
    """List the immediate entries of one shared library root; this never recurses."""
    root = Path(root)
    if not root.is_dir():
        return []
    try:
        with os.scandir(root) as handle:
            children = sorted(handle, key=lambda child: child.name.lower())
    except OSError:
        return []
    entries: list[dict[str, Any]] = []
    for child in children:
        if child.name.startswith(".") or child.name in SKIP_DIRS:
            continue
        try:
            is_dir = child.is_dir()
            stat = child.stat()
        except OSError:
            continue
        entries.append({
            "name": child.name,
            "path": child.name,
            "kind": "directory" if is_dir else "file",
            "size": None if is_dir else stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
        })
        if len(entries) >= max_entries:
            break
    return entries


def build_library_index(*, max_entries: int = MAX_LIBRARY_ENTRIES) -> dict[str, Any]:
    """Bounded, non-recursive index of the shared resource library roots."""
    resolved = roots()
    entries: list[dict[str, Any]] = []
    truncated = False
    for name, root in resolved.items():
        room = max_entries - len(entries)
        if room <= 0:
            truncated = True
            break
        rows = scan_library(root, max_entries=room)
        entries.extend({**row, "root": name} for row in rows)
        if len(entries) >= max_entries:
            truncated = True
            break
    return {
        "schema": LIBRARY_SCHEMA,
        "scope": "library",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "roots": {name: str(path) for name, path in resolved.items()},
        "total": len(entries),
        "entries": entries,
        "truncated": truncated,
    }


def build_index() -> dict[str, Any]:
    resolved = roots()
    entries: list[dict[str, Any]] = []
    for name, root in resolved.items():
        for entry in scan(root):
            entries.append({**entry, "root": name})
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "roots": {name: str(path) for name, path in resolved.items()},
        "count": len(entries),
        "entries": entries,
    }


_CACHE: dict[str, Any] = {"at": 0.0, "key": None, "document": None}
_LIBRARY_CACHE: dict[str, Any] = {"at": 0.0, "key": None, "document": None}


def _roots_key(resolved: dict[str, Path]) -> tuple[str, ...]:
    return tuple(str(path) for path in resolved.values())


def cached_index(ttl: float = 60.0) -> dict[str, Any]:
    import time
    resolved = roots()
    key = _roots_key(resolved)
    now = time.monotonic()
    if _CACHE["document"] is None or _CACHE["key"] != key or now - _CACHE["at"] > ttl:
        _CACHE["document"] = build_index()
        _CACHE["key"] = key
        _CACHE["at"] = now
    return _CACHE["document"]


def cached_library(ttl: float = 60.0) -> dict[str, Any]:
    """Cache the bounded library listing; a changed root set rebuilds immediately."""
    import time
    resolved = roots()
    key = _roots_key(resolved)
    now = time.monotonic()
    if (_LIBRARY_CACHE["document"] is None or _LIBRARY_CACHE["key"] != key
            or now - _LIBRARY_CACHE["at"] > ttl):
        _LIBRARY_CACHE["document"] = build_library_index()
        _LIBRARY_CACHE["key"] = key
        _LIBRARY_CACHE["at"] = now
    return _LIBRARY_CACHE["document"]


def library_page(document: dict[str, Any], query: str = "", *, limit: int = LIBRARY_LIMIT,
                 offset: int = 0) -> dict[str, Any]:
    """Return one bounded page of the shared library listing (limit/offset are clamped)."""
    needle = (query or "").strip().lower()
    rows = [row for row in document.get("entries") or []
            if not needle or needle in str(row.get("name") or "").lower()]
    size = max(1, min(int(limit), LIBRARY_LIMIT_MAX))
    start = max(0, int(offset))
    return {"entries": rows[start:start + size], "total": len(rows), "limit": size, "offset": start}


def search(document: dict[str, Any], query: str, *, limit: int = 200) -> list[dict[str, Any]]:
    needle = (query or "").strip().lower()
    rows = [row for row in document.get("entries") or []
            if not needle or needle in row["path"].lower()]
    return rows[: max(1, min(int(limit), 1000))]


def digest(path: str, *, max_bytes: int = 1_073_741_824) -> dict[str, Any]:
    """Hash one file inside a configured root; refuses larger files by default."""
    target = Path(path)
    resolved_roots = roots()
    if not any(_within(target, root) for root in resolved_roots.values()):
        raise ValueError("path is outside the configured roots")
    if not target.is_file():
        raise ValueError("path is not a file")
    size = target.stat().st_size
    if size > max_bytes:
        raise ValueError(f"file is larger than {max_bytes} bytes; raise the limit explicitly")
    import hashlib
    hasher = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return {"path": str(target), "size": size, "sha256": hasher.hexdigest()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="拍板 shared resource index (read-only)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("index")
    library_parser = sub.add_parser("library")
    library_parser.add_argument("--limit", type=int, default=LIBRARY_LIMIT)
    library_parser.add_argument("--offset", type=int, default=0)
    digest_parser = sub.add_parser("digest")
    digest_parser.add_argument("--path", required=True)
    digest_parser.add_argument("--max-bytes", type=int, default=1_073_741_824)
    args = parser.parse_args(argv)
    try:
        if args.command == "index":
            document = build_index()
            print(json.dumps({"count": document["count"], "roots": document["roots"]}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "library":
            document = build_library_index()
            page = library_page(document, limit=args.limit, offset=args.offset)
            print(json.dumps({**page, "roots": document["roots"]}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(digest(args.path, max_bytes=args.max_bytes), ensure_ascii=False, indent=2))
        return 0
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
