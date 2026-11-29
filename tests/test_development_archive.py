"""Lightweight checks for the GitHub-only development archive (docs/development-archive)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "docs" / "development-archive"
RUNTIME_GLOBS = ("web/**/*.js", "web/**/*.json", "web/**/*.html", "web/**/*.css",
                 "production/**/*.py", "*.py")
CATEGORIES = {"adopted", "tested", "retired", "research"}


def test_checker_passes():
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "tools/check_development_archive.py"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_index_defines_eight_to_twelve_unique_entries():
    payload = json.loads((ARCHIVE / "INDEX.json").read_text(encoding="utf-8"))
    assert payload["schema"] == "ls5-development-archive/1"
    assert payload["distribution"] == "github-only"
    entries = payload["entries"]
    assert 8 <= len(entries) <= 12
    ids = [entry["id"] for entry in entries]
    paths = [entry["path"] for entry in entries]
    assert len(set(ids)) == len(ids)
    assert len(set(paths)) == len(paths)
    assert {entry["category"] for entry in entries} == CATEGORIES
    for entry in entries:
        assert (ROOT / entry["path"]).is_file(), entry["path"]
        assert re.match(r"^\d{4}-\d{2}-\d{2}$", entry["verified"])
        assert entry["commits"] and entry["evidence"]


def test_archive_is_not_referenced_by_runtime_sources():
    hits = []
    for pattern in RUNTIME_GLOBS:
        for path in ROOT.glob(pattern):
            if ".git" in path.parts or "node_modules" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "development-archive" in text:
                hits.append(path.relative_to(ROOT).as_posix())
    assert hits == []


def test_root_readme_links_the_archive():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(docs/development-archive/README.md)" in readme
    assert (ARCHIVE / "README.md").is_file()
