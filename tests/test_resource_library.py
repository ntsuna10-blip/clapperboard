"""Shared resource index: bounded scan, search, digest safety."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from production import resource_library


def make_roots(tmp_path, monkeypatch):
    model = tmp_path / "models"
    vision = tmp_path / "vision"
    (model / "diffusion_models").mkdir(parents=True)
    (model / "diffusion_models" / "big.safetensors").write_bytes(b"x" * 2048)
    (model / "loras").mkdir()
    (model / "loras" / "style.safetensors").write_bytes(b"y" * 512)
    (vision / "gemma").mkdir(parents=True)
    (vision / "gemma" / "model.gguf").write_bytes(b"z" * 256)
    (model / ".cache").mkdir()
    (model / ".cache" / "ignored.bin").write_bytes(b"n" * 8)
    monkeypatch.setenv("LS5_MODEL_DIR", str(model))
    monkeypatch.setenv("LS5_VISION_DIR", str(vision))
    return model, vision


def test_index_scans_configured_roots_and_skips_cache(tmp_path, monkeypatch):
    make_roots(tmp_path, monkeypatch)
    document = resource_library.build_index()
    assert document["count"] == 3
    paths = sorted(row["path"] for row in document["entries"])
    assert paths == ["diffusion_models/big.safetensors", "gemma/model.gguf", "loras/style.safetensors"]
    assert all(row["size"] > 0 for row in document["entries"])
    assert not any(".cache" in row["path"] for row in document["entries"])


def test_search_filters_by_substring_and_limit(tmp_path, monkeypatch):
    make_roots(tmp_path, monkeypatch)
    document = resource_library.build_index()
    assert [row["path"] for row in resource_library.search(document, "lora")] == ["loras/style.safetensors"]
    assert len(resource_library.search(document, "", limit=2)) == 2


def test_digest_is_restricted_to_the_roots(tmp_path, monkeypatch):
    model, _ = make_roots(tmp_path, monkeypatch)
    target = model / "loras" / "style.safetensors"
    result = resource_library.digest(str(target))
    assert result["size"] == 512 and len(result["sha256"]) == 64
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"nope")
    with pytest.raises(ValueError):
        resource_library.digest(str(outside))
    with pytest.raises(ValueError):
        resource_library.digest(str(target), max_bytes=10)


def test_missing_root_returns_empty_scan(tmp_path):
    assert resource_library.scan(tmp_path / "absent") == []


def make_library_roots(tmp_path, monkeypatch):
    """Two configured roots with nested content; the library listing must stay shallow."""
    model = tmp_path / "models"
    vision = tmp_path / "vision"
    (model / "diffusion_models" / "nested").mkdir(parents=True)
    (model / "diffusion_models" / "nested" / "deep.safetensors").write_bytes(b"deep")
    (model / "diffusion_models" / "big.safetensors").write_bytes(b"big")
    (model / "single.gguf").write_bytes(b"gguf")
    (model / ".cache").mkdir()
    (model / ".cache" / "ignored.bin").write_bytes(b"ignored")
    (model / ".hidden-model").mkdir()
    (vision / "gemma").mkdir(parents=True)
    (vision / "gemma" / "model.gguf").write_bytes(b"vision")
    (vision / "assets").mkdir()
    monkeypatch.setenv("LS5_MODEL_DIR", str(model))
    monkeypatch.setenv("LS5_VISION_DIR", str(vision))
    return model, vision


def test_library_index_lists_only_immediate_entries_and_never_recurses(tmp_path, monkeypatch):
    make_library_roots(tmp_path, monkeypatch)
    document = resource_library.build_library_index()
    names = sorted(entry["name"] for entry in document["entries"])
    assert names == ["assets", "diffusion_models", "gemma", "single.gguf"]
    # No nested model file ever enters the dialog listing.
    assert all("/" not in entry["name"] and "\\" not in entry["name"] for entry in document["entries"])
    assert not any("safetensors" in entry["name"] for entry in document["entries"])
    # Hidden entries and the skip list stay out.
    assert not any(entry["name"].startswith(".") for entry in document["entries"])
    # Entries carry the configured root name, so the source is visible and filtered.
    assert {entry["root"] for entry in document["entries"]} == {"model_root", "vision_root"}
    assert document["scope"] == "library" and document["truncated"] is False
    directory = next(entry for entry in document["entries"] if entry["name"] == "diffusion_models")
    assert directory["kind"] == "directory" and directory["size"] is None
    single = next(entry for entry in document["entries"] if entry["name"] == "single.gguf")
    assert single["kind"] == "file" and single["size"] == 4


def test_library_index_is_bounded_by_max_entries(tmp_path, monkeypatch):
    model = tmp_path / "models"
    model.mkdir()
    for index in range(40):
        (model / f"library-{index:03d}").mkdir()
    monkeypatch.setenv("LS5_MODEL_DIR", str(model))
    monkeypatch.setenv("LS5_VISION_DIR", str(tmp_path / "absent-vision"))
    document = resource_library.build_library_index(max_entries=10)
    assert len(document["entries"]) == 10
    assert document["total"] == 10
    assert document["truncated"] is True
    assert resource_library.MAX_LIBRARY_ENTRIES <= 200


def test_library_page_clamps_limit_offset_and_filters_query(tmp_path, monkeypatch):
    model = tmp_path / "models"
    model.mkdir()
    for index in range(5):
        (model / f"alpha-{index}").mkdir()
    monkeypatch.setenv("LS5_MODEL_DIR", str(model))
    monkeypatch.setenv("LS5_VISION_DIR", str(tmp_path / "absent-vision"))
    document = resource_library.build_library_index()
    first = resource_library.library_page(document, limit=2)
    assert [entry["name"] for entry in first["entries"]] == ["alpha-0", "alpha-1"]
    assert (first["total"], first["limit"], first["offset"]) == (5, 2, 0)
    second = resource_library.library_page(document, offset=2, limit=2)
    assert [entry["name"] for entry in second["entries"]] == ["alpha-2", "alpha-3"]
    clamped = resource_library.library_page(document, limit=10_000, offset=-5)
    assert clamped["limit"] == resource_library.LIBRARY_LIMIT_MAX
    assert clamped["offset"] == 0
    assert len(clamped["entries"]) == 5
    filtered = resource_library.library_page(document, "alpha-4")
    assert [entry["name"] for entry in filtered["entries"]] == ["alpha-4"]
    assert resource_library.library_page(document, offset=99)["entries"] == []


def test_cached_library_rebuilds_when_the_root_set_changes(tmp_path, monkeypatch):
    model = tmp_path / "models-one"
    model.mkdir()
    (model / "new-library").mkdir()
    monkeypatch.setenv("LS5_MODEL_DIR", str(model))
    monkeypatch.setenv("LS5_VISION_DIR", str(tmp_path / "absent-vision"))
    first = resource_library.cached_library()
    assert [entry["name"] for entry in first["entries"]] == ["new-library"]
    other = tmp_path / "models-two"
    other.mkdir()
    (other / "other-library").mkdir()
    monkeypatch.setenv("LS5_MODEL_DIR", str(other))
    second = resource_library.cached_library()
    assert [entry["name"] for entry in second["entries"]] == ["other-library"]
