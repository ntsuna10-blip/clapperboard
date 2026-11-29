"""Zero-touch dependency deployment, artifact caching, staged updates and failure isolation."""
from __future__ import annotations

import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import zipfile

import pytest

from production import plugin_registry

PAYLOAD = bytes(range(256)) * 800
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def _manifest(plugin_id: str = "demo.main", *, version: str = "1.0.0", deps=None,
              requires=None, requires_core=None) -> dict:
    document = {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": version, "name": plugin_id,
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "workflow-template", "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {"type": "object", "properties": {}}},
        "permissions": {}, "capabilities": [],
    }
    if deps is not None:
        document["deps"] = deps
    if requires is not None:
        document["requires"] = requires
    if requires_core is not None:
        document["requires_core"] = requires_core
    return document


def package(root: Path, plugin_id: str = "demo.main", *, version: str = "1.0.0", deps=None,
            requires=None, requires_core=None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(
        json.dumps(_manifest(plugin_id, version=version, deps=deps, requires=requires,
                             requires_core=requires_core)), encoding="utf-8")
    return root


def zip_package(source: Path, archive: Path) -> str:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w") as bundle:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                bundle.write(path, path.relative_to(source).as_posix())
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def write_index(root: Path, entries: list[dict]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "plugin-index.json"
    path.write_text(json.dumps({"schema": "ls5-plugin-index/1", "entries": entries}), encoding="utf-8")
    return path


def asset_dependency(url: str) -> dict:
    return {"kind": "asset", "id": "asset.demo", "sha256": PAYLOAD_SHA, "size_gib": 0.005,
            "source": {"type": "url", "ref": url}}


class _ArtifactServer:
    """Loopback HTTP server for one artifact; reports Range headers and byte counts."""

    def __init__(self, payload: bytes):
        self.payload = payload
        self.ranges: list[str | None] = []
        self.served: list[int] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                header = self.headers.get("Range")
                start = 0
                if header and header.startswith("bytes="):
                    start = int(header[6:].rsplit("-", 1)[0] or 0)
                body = outer.payload[start:]
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                if start:
                    self.send_header("Content-Range",
                                     f"bytes {start}-{len(outer.payload) - 1}/{len(outer.payload)}")
                self.end_headers()
                self.wfile.write(body)
                outer.ranges.append(header)
                outer.served.append(len(body))

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/artifact.bin"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@contextlib.contextmanager
def serving(payload: bytes = PAYLOAD):
    server = _ArtifactServer(payload)
    try:
        yield server
    finally:
        server.close()


def test_plugin_dependency_is_installed_from_the_local_index(tmp_path):
    data = tmp_path / "data"
    dependency = package(tmp_path / "dep-src", "demo.dep")
    digest = zip_package(dependency, tmp_path / "index" / "dep.zip")
    index = write_index(tmp_path / "index", [
        {"id": "demo.dep", "version": "1.0.0", "sha256": digest, "source": {"path": "dep.zip"}},
    ])
    root = package(tmp_path / "main", deps=[{"kind": "plugin", "id": "demo.dep", "version": "==1.0.0"}])
    result = plugin_registry.deploy_with_dependencies(data, source=root, index_path=index)
    assert result["plan"]["ok"] is True
    assert result["dependencies"]["installed"] == ["demo.dep"]
    assert result["plugin"] == "demo.main" and result["version"] == "1.0.0"
    rows = {row["id"]: row["version"] for row in plugin_registry.list_plugins(data)}
    assert rows == {"demo.dep": "1.0.0", "demo.main": "1.0.0"}


def test_remote_artifact_resumes_from_a_partial_cache_file(tmp_path):
    data = tmp_path / "data"
    cache = data / "plugins" / ".cache"
    cache.mkdir(parents=True)
    partial = cache / (PAYLOAD_SHA + ".part")
    partial.write_bytes(PAYLOAD[:8000])
    with serving() as server:
        root = package(tmp_path / "main", deps=[asset_dependency(server.url)])
        result = plugin_registry.deploy_with_dependencies(data, source=root)
        assert server.ranges == ["bytes=8000-"]
        assert server.served == [len(PAYLOAD) - 8000]
    assert (cache / PAYLOAD_SHA).read_bytes() == PAYLOAD
    assert not partial.exists()
    assert result["dependencies"]["artifacts"][0]["id"] == "asset.demo"
    assert [row["id"] for row in plugin_registry.list_plugins(data)] == ["demo.main"]


def test_digest_mismatch_is_rejected_before_the_root_is_installed(tmp_path):
    data = tmp_path / "data"
    with serving(b"corrupt" * 1000) as server:
        root = package(tmp_path / "main", deps=[asset_dependency(server.url)])
        with pytest.raises(plugin_registry.PluginError) as caught:
            plugin_registry.deploy_with_dependencies(data, source=root)
    assert "asset.demo" in str(caught.value) and "digest" in str(caught.value)
    assert "was not installed" in str(caught.value)
    assert plugin_registry.list_plugins(data) == []
    cache = data / "plugins" / ".cache"
    assert not (cache / PAYLOAD_SHA).exists() and not (cache / (PAYLOAD_SHA + ".part")).exists()


def test_update_switches_version_and_rolls_back_on_failure(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "v1", version="1.0.0"))
    plugin_registry.set_enabled(data, "demo.main", False)
    result = plugin_registry.update_plugin(data, source=package(tmp_path / "v2", version="2.0.0"))
    assert result == {"plugin": "demo.main", "previous": "1.0.0", "version": "2.0.0"}
    row = plugin_registry.list_plugins(data)[0]
    assert row["version"] == "2.0.0" and row["previous"] == "1.0.0" and row["enabled"] is False

    late_failure = package(tmp_path / "v3", version="3.0.0", requires={"vram_gib": 99999})
    with pytest.raises(plugin_registry.PluginError, match="restored 2.0.0"):
        plugin_registry.update_plugin(data, source=late_failure)
    row = plugin_registry.list_plugins(data)[0]
    assert row["version"] == "2.0.0" and row["enabled"] is False

    refused = package(tmp_path / "v4", version="4.0.0", requires_core=">=9")
    with pytest.raises(plugin_registry.PluginError, match="refused"):
        plugin_registry.update_plugin(data, source=refused)
    assert plugin_registry.list_plugins(data)[0]["version"] == "2.0.0"


def test_staged_install_leaves_no_partial_version_behind(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, package(tmp_path / "v1", version="1.0.0"))
    versions = data / "plugins" / "demo.main" / "versions"
    before = sorted(path.name for path in versions.iterdir())
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as bundle:
        bundle.writestr("../escape.txt", "x")
        bundle.writestr("manifest.json", json.dumps(_manifest()))
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.staged_install(data, evil)
    assert sorted(path.name for path in versions.iterdir()) == before
    assert not (data / "plugins" / ".stage").exists()
    assert plugin_registry.list_plugins(data)[0]["version"] == "1.0.0"


def test_second_deploy_reuses_the_cache_without_http(tmp_path):
    data = tmp_path / "data"
    with serving() as server:
        root = package(tmp_path / "main", deps=[asset_dependency(server.url)])
        plugin_registry.deploy_with_dependencies(data, source=root)
        assert len(server.ranges) == 1
        second = plugin_registry.deploy_with_dependencies(data, source=root)
        assert len(server.ranges) == 1
    assert second["dependencies"]["artifacts"][0]["source"] == "cache"
    assert [row["id"] for row in plugin_registry.list_plugins(data)] == ["demo.main"]


def test_missing_required_dependency_is_refused_by_name(tmp_path):
    data = tmp_path / "data"
    root = package(tmp_path / "main", deps=["demo.missing"])
    with pytest.raises(plugin_registry.PluginError) as caught:
        plugin_registry.deploy_with_dependencies(data, source=root)
    message = str(caught.value)
    assert "demo.missing" in message and "missing dependency" in message
    assert "root plugin demo.main was not installed" in message
    assert plugin_registry.list_plugins(data) == []
