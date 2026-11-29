"""P0 minimal plugin combo: a whole job runs with the two generation stages plugin-served."""
from __future__ import annotations

import json
from pathlib import Path

from production import auto_producer, plugin_registry


def adapter(root: Path, plugin_id: str, capability: str, marker: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps({
        "schema": "ls5-plugin/1", "id": plugin_id, "version": "1.0.0", "name": plugin_id,
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": [capability], "resources": {"timeout_s": 30},
    }), encoding="utf-8")
    (root / "adapter.py").write_text(
        "import json, sys\n"
        "req = json.loads(sys.stdin.read() or '{}')\n"
        f"print(json.dumps({{'ok': True, '{marker}': True, 'stage': req.get('stage')}}))\n",
        encoding="utf-8")
    return root


def test_job_completes_with_plugin_served_generation_stages(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, adapter(tmp_path / "flux", "combo.flux", "gen.comfy_flux3_image", "flux_plugin"))
    plugin_registry.install(data, adapter(tmp_path / "h3", "combo.h3", "gen.comfy_h3_video", "h3_plugin"))
    job = auto_producer.create_job(data, "Combo rehearsal")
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
    assert artifacts.get("flux_plugin") is True
    assert artifacts.get("h3_plugin") is True
    assert artifacts.get("audio_manifest") == "stub" and artifacts.get("qc") == "stub"
    stored = auto_producer.get_job(data, job["job_id"])
    assert stored.get("stage") == "DONE"
    outcomes = {pid: record.get("last_outcome") for pid, record in
                plugin_registry._load_state(data)["plugins"].items()}
    assert outcomes["combo.flux"]["ok"] is True and outcomes["combo.h3"]["ok"] is True
