"""P2 deterministic capability discovery: ordering, skips, alternatives, fallback chain.

Every plugin here is a real installed registry entry run through the formal selection and
dispatch code; no formal data dir is read or written. The tests pin the three behaviours the
P2 slice must keep: deterministic ordering (lock > priority > plugin id), fail-closed when no
candidate is eligible, and a recorded candidate fallback when the selected plugin turns out to
be unavailable at dispatch -- while the P0 stage identity stays the same first candidate.
"""
from __future__ import annotations

import json
from pathlib import Path

from production import (auto_producer, capability_catalog, plugin_dispatch,
                        plugin_registry)


ECHO = (
    "import json, sys\n"
    "request = json.loads(sys.stdin.read() or '{}')\n"
    "print(json.dumps({'ok': True}))\n"
)

KEYFRAME_ADAPTER = '''\
import hashlib
import json
import sys
from pathlib import Path

request = json.loads(sys.stdin.read() or "{}")
out_dir = Path(str(request.get("out_dir") or ""))
shots = [int(item["shot"]) for item in request.get("shots") or []]
frames = []
for shot in shots:
    target = out_dir / ("shot-%02d-start.png" % shot)
    target.write_bytes(("%MARKER%-%d" % shot).encode("utf-8"))
    frames.append({"shot": shot, "png": str(target),
                   "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
print(json.dumps({"ok": True, "keyframes": frames}))
'''


def manifest(plugin_id: str, capabilities: list[str], *, version: str = "1.0.0",
             alternatives: list[str] | None = None) -> dict:
    raw = {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": version, "name": plugin_id,
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": list(capabilities), "resources": {"timeout_s": 30},
    }
    if alternatives is not None:
        raw["alternatives"] = list(alternatives)
    return raw


def install(data: Path, tmp_path: Path, plugin_id: str, capabilities: list[str], *,
            body: str = ECHO, version: str = "1.0.0",
            alternatives: list[str] | None = None) -> Path:
    source = tmp_path / "src" / plugin_id
    source.mkdir(parents=True, exist_ok=True)
    (source / "manifest.json").write_text(
        json.dumps(manifest(plugin_id, capabilities, version=version,
                            alternatives=alternatives)), encoding="utf-8")
    (source / "adapter.py").write_text(body, encoding="utf-8")
    plugin_registry.install(data, source)
    return data / "plugins" / plugin_id / "versions" / version


def legacy_install(data: Path, tmp_path: Path, raw: dict) -> None:
    """Pre-P1 installed record: files and state exist, current policy is not consulted."""
    import shutil
    version = raw["version"]
    version_dir = data / "plugins" / raw["id"] / "versions" / version
    source = tmp_path / "legacy-src" / raw["id"]
    source.mkdir(parents=True, exist_ok=True)
    (source / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    (source / "adapter.py").write_text(ECHO, encoding="utf-8")
    version_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, version_dir)
    plugin_registry._record_install(data, raw, None)


def test_discovery_orders_by_lock_priority_and_plugin_id(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    install(data, tmp_path, "demo.beta", ["cap.demo"])
    install(data, tmp_path, "demo.gamma", ["cap.demo"])
    plugin_registry.control(data, "demo.alpha", priority=10)
    plugin_registry.control(data, "demo.beta", priority=900)
    plugin_registry.control(data, "demo.gamma", priority=900)

    discovery = capability_catalog.discover(data, capability_ids=["cap.demo"])
    assert discovery["schema"] == capability_catalog.DISCOVERY_SCHEMA
    assert [row["plugin"] for row in discovery["fallback_chain"]] == [
        "demo.gamma", "demo.beta", "demo.alpha"]
    selected = discovery["selected"]
    assert selected["plugin"] == "demo.gamma" and selected["priority"] == 900
    assert "priority 900 tied" in selected["reason"] and "plugin id" in selected["reason"]
    assert discovery["capability"] == "cap.demo"
    assert discovery["considered"][0]["eligible"] is True
    assert discovery["skipped"] == []
    # One documented ordering contract: the registry helper picks the same first candidate.
    assert plugin_registry.select_plugin(data, "cap.demo")["id"] == selected["plugin"]
    assert plugin_registry.discover(data, capability_ids=["cap.demo"])["selected"] == selected

    # A user lock always wins over configured priority, and the chain reorders around it.
    plugin_registry.control(data, "demo.alpha", locked=True)
    locked = capability_catalog.discover(data, capability_ids=["cap.demo"])
    assert locked["selected"]["plugin"] == "demo.alpha"
    assert locked["selected"]["locked"] is True
    assert "lock" in locked["selected"]["reason"]
    assert [row["plugin"] for row in locked["fallback_chain"]] == [
        "demo.alpha", "demo.gamma", "demo.beta"]
    assert plugin_registry.select_plugin(data, "cap.demo")["id"] == "demo.alpha"


def test_discovery_skips_disabled_and_retired_plugins_with_reasons(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    install(data, tmp_path, "demo.beta", ["cap.demo"])
    plugin_registry.set_enabled(data, "demo.beta", False)
    legacy_install(data, tmp_path, manifest("engine.comfyui", ["cap.demo"], version="0.1.0"))

    discovery = capability_catalog.discover(data, capability_ids=["cap.demo"])
    assert discovery["selected"]["plugin"] == "demo.alpha"
    disabled = next(row for row in discovery["considered"] if row["plugin"] == "demo.beta")
    assert disabled["eligible"] is False
    assert any("disabled" in reason for reason in disabled["reasons"])
    skipped = next(row for row in discovery["skipped"] if row["plugin"] == "demo.beta")
    assert any("disabled" in reason for reason in skipped["reasons"])
    retired = next(row for row in discovery["considered"] if row["plugin"] == "engine.comfyui")
    assert retired["eligible"] is False
    assert any("已退役" in reason for reason in retired["reasons"])
    assert [row["plugin"] for row in discovery["fallback_chain"]] == ["demo.alpha"]


def test_discovery_fails_closed_when_no_candidate_is_eligible(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    plugin_registry.set_enabled(data, "demo.alpha", False)
    discovery = capability_catalog.discover(data, capability_ids=["cap.absent"])
    assert discovery["selected"] is None and discovery["fallback_chain"] == []
    assert discovery["reasons"] and "no eligible plugin" in discovery["reasons"][0]
    assert discovery["considered"] == []

    disabled = capability_catalog.discover(data, capability_ids=["cap.demo"])
    assert disabled["selected"] is None
    assert any("disabled" in reason for reason in disabled["skipped"][0]["reasons"])

    unmapped = capability_catalog.discover(data, stage="NOT_A_STAGE")
    assert unmapped["selected"] is None and unmapped["reasons"]


def test_discovery_uses_manifest_alternatives_as_recorded_fallback(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.primary", ["cap.demo.primary"],
            alternatives=["cap.demo.secondary"])
    install(data, tmp_path, "demo.secondary", ["cap.demo.secondary"])
    discovery = capability_catalog.discover(data, capability_ids=["cap.demo.primary"])
    assert discovery["selected"]["plugin"] == "demo.primary"
    assert discovery["alternatives"]["declared"] == [{
        "declared_by": "demo.primary", "declared_version": "1.0.0",
        "capability": "cap.demo.secondary"}]
    assert [row["plugin"] for row in discovery["fallback_chain"]] == [
        "demo.primary", "demo.secondary"]
    alternative = discovery["fallback_chain"][1]
    assert alternative["source"] == "manifest-alternatives"
    assert alternative["declared_by"] == "demo.primary"
    assert discovery["alternatives"]["used"][0]["candidates"] == [
        {"plugin": "demo.secondary", "version": "1.0.0"}]

    # A retired alternative can never enter the chain; it is skipped with the catalog reason.
    install(data, tmp_path, "demo.bad", ["cap.demo.bad"], alternatives=["engine.comfyui"])
    bad = capability_catalog.discover(data, capability_ids=["cap.demo.bad"])
    assert [row["plugin"] for row in bad["fallback_chain"]] == ["demo.bad"]
    refusals = " ".join(reason for row in bad["skipped"] for reason in row["reasons"])
    assert "已退役" in refusals


def test_discovery_derives_capabilities_from_a_catalog_role(tmp_path):
    data = tmp_path / "data"
    # The installed ASR adapter declares the historical short id; the catalog identity layer
    # aliases it to asr.faster_whisper_local, so role discovery must still find it.
    install(data, tmp_path, "asr.demo", ["asr.faster_whisper"])
    discovery = capability_catalog.discover(data, role="asr")
    assert discovery["role"] == "asr" and discovery["stage"] is None
    assert discovery["requested"] == ["asr.faster_whisper_local"]
    assert discovery["selected"]["plugin"] == "asr.demo"
    assert discovery["selected"]["capability"] == "asr.faster_whisper_local"
    assert discovery["expected_plugin"] is None and discovery["matches_expected"] is None


def test_p0_stage_discovery_keeps_the_required_plugin_identity(tmp_path):
    data = tmp_path / "data"
    expected = {
        "AUDIO_PREP": ("voice.voxcpm2_local", "voice.voxcpm2"),
        "KEYFRAMES": ("gen.npr_illustration", "npr.illustration"),
        "CLIPS": ("gen.blender_animation", "blender.npr-scene"),
    }
    for capability, plugin in expected.values():
        install(data, tmp_path, plugin, [capability])
    for stage, (capability, plugin) in expected.items():
        discovery = capability_catalog.discover(data, stage=stage)
        assert discovery["selected"]["plugin"] == plugin
        assert discovery["selected"]["capability"] == capability
        assert discovery["fallback_chain"][0]["plugin"] == plugin
        assert discovery["expected_plugin"] == plugin
        assert discovery["matches_expected"] is True
        resolution = capability_catalog.resolve_stage(data, stage, expected_plugin=plugin)
        assert resolution["resolved"]["plugin"] == plugin
        if stage in auto_producer.PLUGIN_STAGE_CAPABILITIES:
            assert auto_producer._plugin_stage_capability(data, stage) == capability
        else:
            assert auto_producer._plugin_stage_capability(data, stage) is None
        record = capability_catalog.capability_resolution_record(discovery)
        assert record["schema"] == "ls5-capability-resolution-v1"
        assert record["selected"]["plugin"] == plugin
        assert record["fallback_used"] is None


def _stage_job(tmp_path: Path) -> dict:
    workspace = tmp_path / "ws"
    (workspace / "inputs").mkdir(parents=True, exist_ok=True)
    (workspace / "inputs" / "timeline.json").write_text(json.dumps({
        "fps": 24, "shot_frames": {"1": 24, "2": 24}, "total_frames": 48, "cues": [],
    }), encoding="utf-8")
    return {"job_id": "discovery-job", "stage": "KEYFRAMES",
            "workspace_dir": str(workspace)}


class _CoreStub:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, job: dict, data_dir: Path) -> dict:
        self.calls += 1
        return {"core": True}


def _keyframe_body(marker: str) -> str:
    return KEYFRAME_ADAPTER.replace("%MARKER%", marker)


def test_dispatch_tries_the_next_candidate_when_the_selected_plugin_is_unavailable(
        tmp_path, monkeypatch):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    install(data, tmp_path, "demo.beta", ["cap.demo"])
    plugin_registry.control(data, "demo.alpha", priority=900)
    original = plugin_registry.run
    calls: list[str] = []

    def run(data_dir, plugin_id, request, **kwargs):
        calls.append(plugin_id)
        if plugin_id == "demo.alpha":
            raise plugin_registry.PluginError("plugin files are missing: demo.alpha")
        return original(data_dir, plugin_id, request, **kwargs)

    monkeypatch.setattr(plugin_registry, "run", run)
    result = plugin_dispatch.dispatch(data, "cap.demo", {"value": 1},
                                      lambda: {"core": True})
    assert result["via"] == "plugin" and result["plugin"] == "demo.beta"
    assert result["capability"] == "cap.demo"
    assert result["candidates"] == ["demo.alpha", "demo.beta"]
    assert result["candidate_index"] == 1
    assert result["fallback_used"] == [{
        "from": "demo.alpha", "to": "demo.beta", "capability": "cap.demo",
        "failure": "plugin_error", "reason": "plugin files are missing: demo.alpha",
        "attempt": 1}]
    assert calls == ["demo.alpha", "demo.beta"]
    assert plugin_dispatch.outcomes(data)["demo.beta"]["ok"] is True


def test_capability_fallback_flag_restores_single_candidate_behaviour(tmp_path, monkeypatch):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    install(data, tmp_path, "demo.beta", ["cap.demo"])
    plugin_registry.control(data, "demo.alpha", priority=900)
    monkeypatch.setenv(plugin_dispatch.FALLBACK_ENV, "0")
    calls: list[str] = []

    def run(data_dir, plugin_id, request, **kwargs):
        calls.append(plugin_id)
        raise plugin_registry.PluginError(f"plugin files are missing: {plugin_id}")

    monkeypatch.setattr(plugin_registry, "run", run)
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: {"core": True})
    assert result["via"] == "core" and result["result"] == {"core": True}
    assert "fallback_used" not in result
    assert calls == ["demo.alpha"]
    assert result["fallback_reason"]["failure"] == "plugin_error"


def test_dispatch_never_tries_another_candidate_after_a_delivered_failure(tmp_path, monkeypatch):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    install(data, tmp_path, "demo.beta", ["cap.demo"])
    plugin_registry.control(data, "demo.alpha", priority=900)
    from production import plugin_host
    calls: list[str] = []

    def delivered(data_dir, plugin_id, request, **kwargs):
        calls.append(plugin_id)
        raise plugin_host.HostError("nonzero exit after side effect", "nonzero_exit")

    monkeypatch.setattr(plugin_registry, "run", delivered)
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: {"core": True})
    assert result["via"] == "core" and result["result"] == {"core": True}
    assert calls == ["demo.alpha"], "a possibly-delivered failure must not run a second adapter"
    assert result["fallback_reason"]["failure"] == "nonzero_exit"
    assert "fallback_used" not in result


def test_dispatch_honors_the_user_lock_over_configured_priority(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", ["cap.demo"])
    install(data, tmp_path, "demo.beta", ["cap.demo"])
    plugin_registry.control(data, "demo.beta", priority=900)
    plugin_registry.control(data, "demo.alpha", priority=10, locked=True)
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: {"core": True})
    assert result["via"] == "plugin" and result["plugin"] == "demo.alpha"


def test_stage_runs_the_next_compatible_candidate_and_records_the_fallback(tmp_path, monkeypatch):
    data = tmp_path / "data"
    install(data, tmp_path, "npr.illustration", ["gen.npr_illustration"],
            body=_keyframe_body("primary"))
    install(data, tmp_path, "demo.npr-backup", ["gen.npr_illustration"],
            body=_keyframe_body("backup"))
    original = plugin_registry.run
    calls: list[str] = []

    def run(data_dir, plugin_id, request, **kwargs):
        calls.append(plugin_id)
        if plugin_id == "npr.illustration":
            raise plugin_registry.PluginError("plugin is disabled: npr.illustration")
        return original(data_dir, plugin_id, request, **kwargs)

    monkeypatch.setattr(plugin_registry, "run", run)
    core = _CoreStub()
    result = auto_producer._plugin_capable("KEYFRAMES", core)(_stage_job(tmp_path), data)
    assert core.calls == 0
    stage_plugin = result["stage_plugin"]
    assert stage_plugin["plugin"] == "demo.npr-backup"
    assert stage_plugin["capability"] == "gen.npr_illustration"
    assert stage_plugin["discovery"]["selected"]["plugin"] == "npr.illustration"
    assert stage_plugin["discovery"]["fallback_used"][0]["from"] == "npr.illustration"
    assert stage_plugin["discovery"]["fallback_used"][0]["to"] == "demo.npr-backup"
    assert stage_plugin["capability_resolution"]["selected"]["plugin"] == "npr.illustration"
    assert stage_plugin["capability_resolution"]["fallback_used"][0]["failure"] == "plugin_error"
    assert result["reused_keyframes"] is False
    assert [row["shot"] for row in result["keyframes"]] == [1, 2]
    assert calls == ["npr.illustration", "demo.npr-backup"]
