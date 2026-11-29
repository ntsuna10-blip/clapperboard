"""Single release identity loaded from the checked-in production/release.json.

The About / Studio surface reads release identity from here instead of
hardcoding product name, version or URLs in code. get_release_info() is the
only reader: it enforces the release contract (GPL-3.0 only and a non-empty
author) and leaves the public URLs None until the formal release configuration
provides them, so the source tree never points at a URL that does not exist
yet. about_payload() returns the JSON-safe subset for the UI.

This module performs no I/O beyond reading its own manifest and never contacts
the network.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

RELEASE_FILE = Path(__file__).with_name("release.json")
LICENSE_ID = "GPL-3.0"
TEXT_FIELDS = ("name", "version", "author", "license")
URL_FIELDS = ("repository_url", "source_url", "issues_url", "download_url")


class ReleaseInfoError(ValueError):
    """The release manifest is missing, unreadable or outside the release contract."""


@dataclass(frozen=True)
class ReleaseInfo:
    """Validated release metadata; URL fields stay None until a release exists."""

    name: str
    version: str
    author: str
    license: str
    repository_url: str | None = None
    source_url: str | None = None
    issues_url: str | None = None
    download_url: str | None = None

    def links(self) -> dict[str, str]:
        """Return the public URLs that are configured, in a stable order."""
        return {field: value for field in URL_FIELDS if (value := getattr(self, field))}

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {field: getattr(self, field) for field in TEXT_FIELDS}
        for field in URL_FIELDS:
            payload[field] = getattr(self, field)
        return payload


def _required_text(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ReleaseInfoError(f"release.json field {field!r} must be a non-empty string")
    return value.strip()


def _optional_url(payload: dict[str, Any], field: str) -> str | None:
    value = payload.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ReleaseInfoError(f"release.json field {field!r} must be null or an absolute URL")
    url = value.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ReleaseInfoError(f"release.json field {field!r} is not an absolute http(s) URL: {url!r}")
    return url


def get_release_info(path: Path | str | None = None) -> ReleaseInfo:
    """Load and validate the release manifest.

    path is only overridden by tests; production always reads
    production/release.json next to this module.
    """
    target = Path(path) if path is not None else RELEASE_FILE
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as error:
        raise ReleaseInfoError(f"release manifest is not readable: {target}") from error
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ReleaseInfoError(f"release manifest is not valid JSON: {target}") from error
    if not isinstance(payload, dict):
        raise ReleaseInfoError(f"release manifest must be a JSON object: {target}")
    info = ReleaseInfo(
        **{field: _required_text(payload, field) for field in TEXT_FIELDS},
        **{field: _optional_url(payload, field) for field in URL_FIELDS},
    )
    if info.license != LICENSE_ID:
        raise ReleaseInfoError(
            f"release.json license must be {LICENSE_ID!r}, got {info.license!r}")
    return info


def about_payload(info: ReleaseInfo | None = None) -> dict[str, Any]:
    """Return the About / Studio release payload for the configured release."""
    resolved = info if info is not None else get_release_info()
    return {
        "name": resolved.name,
        "version": resolved.version,
        "author": resolved.author,
        "license": resolved.license,
        "links": resolved.links(),
    }
