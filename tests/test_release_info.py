"""Release identity contract for the Studio / About surface.

production/release.json is the single source of release metadata. These tests
pin the validation rules: GPL-3.0 only, a non-empty author, and public URLs that
may stay null until the formal release configuration provides them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from production import release_info

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "production" / "release.json"
MISSING = object()
BASE = {
    "name": "拍板",
    "version": "2.0.0",
    "author": "林宏達",
    "license": "GPL-3.0",
    "repository_url": None,
    "source_url": None,
    "issues_url": None,
    "download_url": None,
}


def write_manifest(tmp_path: Path, **overrides) -> Path:
    payload = dict(BASE)
    for field, value in overrides.items():
        if value is MISSING:
            payload.pop(field, None)
        else:
            payload[field] = value
    path = tmp_path / "release.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    return path


def test_shipped_manifest_matches_the_release_contract() -> None:
    info = release_info.get_release_info()
    assert info.name == "拍板"
    assert info.author == "林宏達"
    assert info.license == "GPL-3.0"
    assert info.version.count(".") == 2 and info.version.replace(".", "").isdigit()
    assert info.as_dict() == {**BASE, "version": info.version}


def test_shipped_manifest_is_version_controlled_and_has_no_fabricated_urls() -> None:
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert set(payload) == set(BASE), "release.json must keep exactly the release contract fields"
    assert all(payload[field] is None for field in release_info.URL_FIELDS), (
        "no public URL may be invented before the formal release configuration exists")


def test_null_urls_are_allowed_and_hidden_from_the_about_payload(tmp_path: Path) -> None:
    info = release_info.get_release_info(write_manifest(tmp_path))
    assert all(value is None for value in (info.repository_url, info.source_url,
                                           info.issues_url, info.download_url))
    assert info.links() == {}
    assert release_info.about_payload(info)["links"] == {}


def test_configured_urls_flow_into_the_about_payload(tmp_path: Path) -> None:
    urls = {
        "repository_url": "https://example.invalid/repo",
        "source_url": "https://example.invalid/repo/tree/main",
        "issues_url": "https://example.invalid/repo/issues",
        "download_url": "https://example.invalid/repo/releases",
    }
    payload = release_info.about_payload(release_info.get_release_info(write_manifest(tmp_path, **urls)))
    assert payload["links"] == urls


def test_about_payload_is_json_serializable_and_names_the_author() -> None:
    payload = release_info.about_payload()
    assert set(payload) == {"name", "version", "author", "license", "links"}
    assert payload["author"] == "林宏達" and payload["license"] == "GPL-3.0"
    assert payload["links"] == {}
    assert json.loads(json.dumps(payload, ensure_ascii=False)) == payload


@pytest.mark.parametrize("license_id", ["MIT", "GPL-3.0-only", "gpl-3.0", "GPL-2.0", "", None, 3, MISSING])
def test_gpl3_license_is_required(tmp_path: Path, license_id) -> None:
    with pytest.raises(release_info.ReleaseInfoError):
        release_info.get_release_info(write_manifest(tmp_path, license=license_id))


@pytest.mark.parametrize("author", ["", "   ", None, 3, MISSING])
def test_author_is_required(tmp_path: Path, author) -> None:
    with pytest.raises(release_info.ReleaseInfoError):
        release_info.get_release_info(write_manifest(tmp_path, author=author))


@pytest.mark.parametrize("field,value", [
    ("name", ""), ("name", None), ("name", MISSING),
    ("version", ""), ("version", None), ("version", MISSING),
])
def test_name_and_version_are_required(tmp_path: Path, field, value) -> None:
    with pytest.raises(release_info.ReleaseInfoError):
        release_info.get_release_info(write_manifest(tmp_path, **{field: value}))


@pytest.mark.parametrize("url", ["ftp://example.invalid/x", "example.invalid/x", "https://", "", 5])
def test_urls_must_be_absolute_http_or_https(tmp_path: Path, url) -> None:
    with pytest.raises(release_info.ReleaseInfoError):
        release_info.get_release_info(write_manifest(tmp_path, repository_url=url))


def test_missing_manifest_is_reported(tmp_path: Path) -> None:
    with pytest.raises(release_info.ReleaseInfoError):
        release_info.get_release_info(tmp_path / "absent.json")


@pytest.mark.parametrize("body", ["{not json", "[]", '"text"'])
def test_malformed_manifest_is_reported(tmp_path: Path, body: str) -> None:
    path = tmp_path / "release.json"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(release_info.ReleaseInfoError):
        release_info.get_release_info(path)
