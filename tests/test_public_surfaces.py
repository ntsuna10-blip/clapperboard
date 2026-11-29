"""Public release surfaces: licence, attribution and private-identifier guard.

This is the public-repository variant of the check: it names no private work,
channel or character and uses generic leak patterns instead of a private-token
list. The scan list is explicit so a new public document is added on purpose.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from production import release_info

ROOT = Path(__file__).resolve().parents[1]
GPL_TEXT_SHA256 = "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"
GPL_TEXT_BYTES = 35149
GPL_MARKERS = (
    "GNU GENERAL PUBLIC LICENSE",
    "Version 3, 29 June 2007",
    "END OF TERMS AND CONDITIONS",
)
LICENSE_STATEMENT = "GPL-3.0"
AUTHOR = "林宏達"

# Generic patterns that must not appear on a public surface. They describe the
# shape of a private value (machine path, workspace, credential, internal agent
# record), not the private value itself.
LEAK_PATTERNS = (
    re.compile(r"[A-Za-z]:[\\/](?![\\/])"),
    re.compile(r"/home/[^/\s]+"),
    re.compile(r"/Users/[^/\s]+"),
    re.compile(r"(?<![\w.])\.local[\\/]"),
    re.compile(r"\.dsh[\\/]"),
    re.compile(r"\b(?:ctx|task|msg)_[0-9a-f]{6,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
LEAK_ALLOWED = (
    "D:\\wheelhouse",
    "ntsuna10@gmail.com",
    "https://github.com/ntsuna10-blip",
)

# (path, must state the GPL-3.0 license, must name the copyright holder)
PUBLIC_SURFACES = (
    ("README.md", True, True),
    ("COPYRIGHT", True, True),
    ("NOTICE", True, True),
    ("THIRD_PARTY_NOTICES.md", True, True),
    ("SOURCE-OFFER.md", False, False),
    ("SECURITY.md", False, False),
    ("CONTRIBUTING.md", True, False),
    ("ATTRIBUTION.md", False, True),
    ("CITATION.cff", False, False),
    ("docs/README.md", False, False),
    ("docs/development-archive/README.md", False, True),
)
SURFACE_IDS = [row[0] for row in PUBLIC_SURFACES]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_license_is_the_verified_gpl3_text() -> None:
    normalized = (ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
    assert len(normalized) == GPL_TEXT_BYTES
    assert hashlib.sha256(normalized).hexdigest() == GPL_TEXT_SHA256
    text = normalized.decode("utf-8")
    for marker in GPL_MARKERS:
        assert marker in text, marker


@pytest.mark.parametrize("relative,states_license,names_author", PUBLIC_SURFACES, ids=SURFACE_IDS)
def test_public_surface_carries_the_release_identity(relative, states_license, names_author):
    text = read(relative)
    if states_license:
        assert LICENSE_STATEMENT in text, f"{relative}: missing {LICENSE_STATEMENT!r}"
    if names_author:
        assert AUTHOR in text, f"{relative}: missing copyright holder {AUTHOR!r}"


@pytest.mark.parametrize("relative,states_license,names_author", PUBLIC_SURFACES, ids=SURFACE_IDS)
def test_public_surface_has_no_private_identifier_shape(relative, states_license, names_author):
    text = read(relative)
    for token in LEAK_ALLOWED:
        text = text.replace(token, "")
    hits = [pattern.pattern for pattern in LEAK_PATTERNS if pattern.search(text)]
    assert not hits, f"{relative}: private identifier shapes {hits}"


def test_root_readme_links_resolve_to_the_licence_material() -> None:
    readme = read("README.md")
    for target in ("LICENSE", "COPYRIGHT", "NOTICE", "THIRD_PARTY_NOTICES.md",
                   "THIRD_PARTY_LICENSES.json", "LICENSES/", "SOURCE-OFFER.md"):
        assert f"]({target})" in readme, f"README.md: missing link target {target!r}"
        assert (ROOT / target).exists(), f"README.md links to missing {target!r}"


def test_root_readme_links_the_development_archive() -> None:
    assert "(docs/development-archive/README.md)" in read("README.md")
    assert (ROOT / "docs/development-archive/README.md").is_file()


def test_licenses_directory_holds_the_referenced_third_party_texts() -> None:
    license_dir = ROOT / "LICENSES"
    expected = {
        "comfyui-auto-drama-MIT.txt": "Copyright (c) 2026 comfyui-project contributors",
        "LS5-through-v2.0.2-MIT.txt": "Copyright (c) 2026",
        "FFmpeg-GPL.txt": "GNU GENERAL PUBLIC LICENSE",
        "PSF-2.0.txt": "PYTHON SOFTWARE FOUNDATION LICENSE",
    }
    for name, holder in expected.items():
        text = (license_dir / name).read_text(encoding="utf-8")
        assert holder in text, name
    notices = read("THIRD_PARTY_NOTICES.md")
    assert "LICENSES/comfyui-auto-drama-MIT.txt" in notices
    copyright_text = read("COPYRIGHT")
    assert "LICENSES/LS5-through-v2.0.2-MIT.txt" in copyright_text


def test_third_party_inventory_is_current_with_the_release() -> None:
    payload = json.loads((ROOT / "THIRD_PARTY_LICENSES.json").read_text(encoding="utf-8"))
    info = release_info.get_release_info()
    assert payload["schema"]
    assert info.version in payload["generated_for"]
    assert "rc." not in payload["generated_for"]
    notices = read("THIRD_PARTY_NOTICES.md")
    assert info.version in notices
    assert "rc.3" not in (ROOT / "THIRD_PARTY_LICENSES.json").read_text(encoding="utf-8")


def test_third_party_inventory_paths_exist() -> None:
    payload = json.loads((ROOT / "THIRD_PARTY_LICENSES.json").read_text(encoding="utf-8"))
    for row in payload["distributed_adapted_source"]:
        assert (ROOT / row["license_file"]).is_file(), row["license_file"]
        assert row["used_in"]
        for used_in in row["used_in"]:
            candidate = used_in.removeprefix("app/")
            assert (ROOT / candidate).is_file(), used_in
    assert (ROOT / payload["historical_license"]["license_file"]).is_file()
    for row in payload["not_distributed_third_party_source"]:
        assert row["distributed"] is False


def test_declared_dependencies_match_the_lock_file() -> None:
    payload = json.loads((ROOT / "THIRD_PARTY_LICENSES.json").read_text(encoding="utf-8"))
    locked: dict[str, str] = {}
    for line in read("requirements-lock.txt").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, version = line.partition("==")
        locked[name.strip().lower()] = version.strip()
    declared = {row["name"].strip().lower(): row["version"] for row in payload["declared_python_dependencies"]}
    assert locked, "requirements-lock.txt is empty"
    assert declared == locked
