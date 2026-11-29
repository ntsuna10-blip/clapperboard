"""Offline tests for W13 searchable technical encyclopedia."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

import studio
from production import capability_catalog

ROOT = Path(__file__).resolve().parent.parent


def test_studio_static_and_index_mount_encyclopedia():
    assert studio.STATIC["/capabilities.json"][0] == "capabilities.json"
    assert studio.STATIC["/encyclopedia.js"][0] == "encyclopedia.js"

    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    for marker in (
        '<script type="module" src="/encyclopedia.js"></script>',
        'id="tech-encyclopedia-panel"',
        'id="wiki-search-input"',
        'id="wiki-status-filter"',
        'id="wiki-category-filter"',
        'id="wiki-results"',
    ):
        assert marker in html


def test_encyclopedia_uses_shared_catalog_and_six_statuses_without_llm():
    js_path = ROOT / "web" / "encyclopedia.js"
    js_src = js_path.read_text(encoding="utf-8")
    assert "/api/adaptive-deployment/catalog" in js_src
    assert "/capabilities.json" in js_src
    assert "innerHTML" not in js_src
    for status in capability_catalog.STATUSES:
        assert f"{status}:" in js_src or f'"{status}"' in js_src

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node not available")

    subprocess.run([node_bin, "--check", str(js_path)], check=True)

    cap_path = ROOT / "web" / "capabilities.json"
    js_url = js_path.as_uri()
    node_script = (
        f"import fs from 'node:fs';\n"
        f"import {{ filterCapabilities }} from {json.dumps(js_url)};\n"
        f"const doc = JSON.parse(fs.readFileSync({json.dumps(str(cap_path))}, 'utf8'));\n"
        f"const trellis = filterCapabilities(doc.capabilities, {{ query: 'TRELLIS' }});\n"
        f"if (!trellis.some(e => e.id === 'candidate.trellis2_gguf' && e.status === 'not_integrated') || trellis.some(e => e.status === 'formal')) {{\n"
        f"  throw new Error('TRELLIS filter mismatch: ' + JSON.stringify(trellis));\n"
        f"}}\n"
        f"const vox = filterCapabilities(doc.capabilities, {{ query: 'VoxCPM2' }});\n"
        f"if (!vox.some(e => e.id === 'voice.voxcpm2_local' && e.status === 'formal')) {{\n"
        f"  throw new Error('VoxCPM2 filter mismatch');\n"
        f"}}\n"
        f"const nonFormal = filterCapabilities(doc.capabilities, {{ status: 'not_integrated' }});\n"
        f"if (!nonFormal.length || nonFormal.some(e => e.status !== 'not_integrated')) {{\n"
        f"  throw new Error('status filter mismatch');\n"
        f"}}\n"
        f"console.log('OK', doc.capabilities.length, nonFormal.length);\n"
    )
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", node_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert proc.stdout.strip().startswith("OK ")
