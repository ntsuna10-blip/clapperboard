"""P0 minimal plugin combo: a whole job runs with the two generation stages plugin-served.

Contract drift fix (P1): the retired gen.comfy_flux3_image / gen.comfy_h3_video capabilities are
replaced by the current formal route (gen.npr_illustration -> npr.illustration,
gen.blender_animation -> blender.npr-scene). The fake adapters return the documented stage
artifacts so the test proves the *current* contract instead of asserting a retired mapping.
"""
from __future__ import annotations

import json
from pathlib import Path

from production import auto_producer, plugin_registry


ADAPTER = """import hashlib
import json
import sys
from pathlib import Path

request = json.loads(sys.stdin.read() or "{{}}")
out_dir = Path(request.get("out_dir") or "")
shots = [int(item["shot"]) for item in request.get("shots") or []]
entries = []
for shot in shots:
    name = "shot-%02d-start.png" % shot if {is_keyframe} else "shot-%02d.mp4" % shot
    target = out_dir / name
    target.write_bytes(("{marker}-%d" % shot).encode("utf-8"))
    entries.append({{"shot": shot, "{key}": str(target),
                    "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}})
print(json.dumps({{"ok": True, "{payload}": entries}}))
"""


def adapter(root: Path, plugin_id: str, capability: str, variant: str) -> Path:
    """Install-shaped package source: one stage capability and deterministic artifacts."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps({
        "schema": "ls5-plugin/1", "id": plugin_id, "version": "1.0.0", "name": plugin_id,
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": [capability], "resources": {"timeout_s": 30},
    }), encoding="utf-8")
    if variant == "keyframe":
        body = ADAPTER.format(is_keyframe=True, marker="fake-png", key="png",
                              payload="keyframes")
    else:
        body = ADAPTER.format(is_keyframe=False, marker="fake-mp4", key="mp4",
                              payload="clips")
    (root / "adapter.py").write_text(body, encoding="utf-8")
    return root


def test_job_completes_with_plugin_served_generation_stages(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(
        data, adapter(tmp_path / "npr", "combo.npr", "gen.npr_illustration", "keyframe"))
    plugin_registry.install(
        data, adapter(tmp_path / "blender", "combo.blender", "gen.blender_animation", "clip"))
    job = auto_producer.create_job(data, "Combo rehearsal")
    workspace = Path(job["workspace_dir"])
    (workspace / "inputs" / "timeline.json").write_text(json.dumps({
        "fps": 24, "shot_frames": {"1": 24, "2": 24}, "total_frames": 48, "cues": [],
    }), encoding="utf-8")
    stubs = {
        "AUDIO_PREP": lambda j, d: {"audio_manifest": "stub"},
        "SUBTITLES": lambda j, d: {"subtitles": "stub"},
        "ASSEMBLE": lambda j, d: {"output_mp4": "stub.mp4", "output_sha256": "0" * 64},
        "QC": lambda j, d: {"qc": "stub"},
    }
    result = auto_producer.run_job(data, job["job_id"], executors=stubs,
                                   formal_db_path=tmp_path / "none.sqlite3")
    artifacts = result.get("artifacts") or {}
    assert result.get("status") == "COMPLETED"
    assert artifacts.get("audio_manifest") == "stub" and artifacts.get("qc") == "stub"

    # KEYFRAMES ran through npr.illustration's documented capability and produced both shots.
    keyframes = artifacts.get("keyframes") or []
    assert [row["shot"] for row in keyframes] == [1, 2]
    for row in keyframes:
        path = workspace / "keyframes" / f"shot-{row['shot']:02d}-start.png"
        assert path.is_file() and path.stat().st_size > 0
        assert row["sha256"] == auto_producer._sha256_file(path)

    # CLIPS ran through blender.npr-scene's documented capability; the final stage_plugin row
    # carries the resolver evidence (considered/skipped/resolved) for later slices.
    clips = artifacts.get("clips") or []
    assert [row["shot"] for row in clips] == [1, 2]
    for row in clips:
        assert (workspace / "clips" / f"shot-{row['shot']:02d}.mp4").is_file()
    stage_plugin = artifacts.get("stage_plugin") or {}
    assert stage_plugin["capability"] == "gen.blender_animation"
    assert stage_plugin["plugin"] == "combo.blender"
    resolver = stage_plugin.get("resolver") or {}
    assert resolver["capability"] == "gen.blender_animation"
    assert resolver["expected_plugin"] == "blender.npr-scene"
    assert resolver["resolved"]["plugin"] == "combo.blender"
    assert resolver["considered"], "resolver must record the considered candidate"
    assert resolver["stage"] == "CLIPS"

    stored = auto_producer.get_job(data, job["job_id"])
    assert stored.get("stage") == "DONE"
    outcomes = {pid: record.get("last_outcome") for pid, record in
                plugin_registry._load_state(data)["plugins"].items()}
    assert outcomes["combo.npr"]["ok"] is True and outcomes["combo.blender"]["ok"] is True
