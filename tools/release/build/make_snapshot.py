#!/usr/bin/env python3
"""Create the deterministic release source archive that the builder consumes.

The release source tree is the pinned integrated tree plus the release source
fixes. It is exported from the repository at a commit, without the toolchain
itself (tools/release/) and without repository metadata, so the same commit
always produces the same archive bytes:

* every text file is rewritten to one canonical line-ending form (*.cmd keeps
  CRLF, every other text file uses LF), independent of the checkout settings;
* the toolchain directory and compiled bytecode are excluded;
* member order, timestamps and compression are fixed (1980-01-01, sorted, deflate
  level 6), so the archive SHA-256 is stable.

Usage::

    python build/make_snapshot.py --repo <git-worktree> --commit <sha> --out <zip>
    python build/make_snapshot.py --tree <exported-tree> --out <zip>

The builder also calls extract() when it is given --source-archive, so the
archived bytes and the tree the builder verifies are the same export.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

STAMP = (1980, 1, 1, 0, 0, 0)
EXCLUDED_PREFIXES = ("tools/release/",)
EXCLUDED_PARTS = (".git", "__pycache__")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_excluded(relative: str) -> bool:
    if any(relative == prefix.rstrip("/") or relative.startswith(prefix)
           for prefix in EXCLUDED_PREFIXES):
        return True
    parts = relative.split("/")
    return any(part in EXCLUDED_PARTS for part in parts) or relative.endswith(".pyc")


def canonical_bytes(relative: str, data: bytes) -> bytes:
    if b"\x00" in data[:4096]:
        raise SystemExit("make_snapshot: binary file in the source tree: " + relative)
    text = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    if relative.lower().endswith(".cmd"):
        return text.replace(b"\n", b"\r\n")
    return text


def git_archive(repo: Path, commit: str) -> zipfile.ZipFile:
    temporary = tempfile.NamedTemporaryFile(prefix="release-source-", suffix=".zip", delete=False)
    temporary.close()
    completed = subprocess.run(["git", "-C", str(repo), "archive", "--format=zip",
                                "-o", temporary.name, commit],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        raise SystemExit("git archive failed for " + commit + ": " + completed.stderr.strip())
    return zipfile.ZipFile(temporary.name)


def build(source, out: Path) -> dict:
    files = []
    if isinstance(source, zipfile.ZipFile):
        names = sorted(name for name in source.namelist() if not name.endswith("/"))
        for name in names:
            if is_excluded(name):
                continue
            files.append((name, source.read(name)))
    else:
        root = Path(source)
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if is_excluded(relative):
                continue
            files.append((relative, path.read_bytes()))
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for relative, data in files:
            info = zipfile.ZipInfo(relative, date_time=STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            info.create_system = 3
            archive.writestr(info, canonical_bytes(relative, data))
    return {"archive": str(out), "members": len(files), "bytes": out.stat().st_size,
            "sha256": sha256_file(out)}


def extract(archive_path: Path, destination: Path) -> list:
    """Extract a source archive into a directory (used by the builder)."""
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    with zipfile.ZipFile(archive_path) as archive:
        archive.extractall(destination)
    return sorted(p.relative_to(destination).as_posix() for p in destination.rglob("*")
                  if p.is_file())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Create the deterministic release source archive.")
    parser.add_argument("--repo", type=Path, help="git worktree to export from")
    parser.add_argument("--commit", help="commit (default HEAD)")
    parser.add_argument("--tree", type=Path, help="already exported tree directory")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.tree:
        source = args.tree.resolve()
        if not source.is_dir():
            raise SystemExit("make_snapshot: tree is not a directory: " + str(source))
        report = build(source, args.out.resolve())
    else:
        repo = (args.repo or Path.cwd()).resolve()
        if not (repo / ".git").exists() and not (repo / ".git").is_file():
            raise SystemExit("make_snapshot: not a git worktree: " + str(repo))
        commit = args.commit or "HEAD"
        archive = git_archive(repo, commit)
        try:
            report = build(archive, args.out.resolve())
        finally:
            archive_name = archive.filename
            archive.close()
            Path(archive_name).unlink(missing_ok=True)
        resolved = subprocess.run(["git", "-C", str(repo), "rev-parse", commit],
                                  capture_output=True, text=True, encoding="utf-8")
        report["commit"] = (args.commit or "HEAD")
        report["commit_sha"] = resolved.stdout.strip()
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                             encoding="utf-8", newline="\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
