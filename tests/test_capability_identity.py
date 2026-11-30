"""P1 capability identity: one catalog, alias mapping, retirement gate, resolver, P0 identity."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from production import (auto_producer, capability_catalog, plugin_dispatch,
                        plugin_recommend, plugin_registry)


def manifest(plugin_id: str, capability: str, *, version: str = "1.0.0") -> dict:
    return {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": version, "name": plugin_id,
        "author": "local", "license": "GPL-3.0-only", "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": "adapter.py", "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"}, "settings": {"schema": {}},
        "permissions": {"fs": False, "net": False, "exec": True},
        "capabilities": [capability], "resources": {"timeout_s": 30},
    }


def adapter_source(tmp_path: Path, plugin_id: str, capability: str) -> Path:
    source = tmp_path / "src" / plugin_id
    source.mkdir(parents=True, exist_ok=True)
    (source / "manifest.json").write_text(json.dumps(manifest(plugin_id, capability)),
                                          encoding="utf-8")
    (source / "adapter.py").write_text(
        "import json, sys\n"
        "request = json.loads(sys.stdin.read() or '{}')\n"
        "print(json.dumps({'ok': True, 'value': request.get('value')}))\n",
        encoding="utf-8")
    return source


def install(data: Path, tmp_path: Path, plugin_id: str, capability: str) -> None:
    plugin_registry.install(data, adapter_source(tmp_path, plugin_id, capability))


def legacy_install(data: Path, tmp_path: Path, raw: dict) -> Path:
    """Pre-P1 installed record: files and state exist, current policy is not consulted."""
    version = raw["version"]
    version_dir = data / "plugins" / raw["id"] / "versions" / version
    source = adapter_source(tmp_path, raw["id"], raw["capabilities"][0])
    version_dir.parent.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copytree(source, version_dir)
    plugin_registry._record_install(data, raw, None)
    return version_dir


def test_stage_tables_and_adaptive_maps_come_from_one_catalog():
    from tools import new_work_production as nw

    assert auto_producer.PLUGIN_STAGE_CAPABILITIES == capability_catalog.auto_stage_capabilities()
    assert nw.STAGE_PLUGINS == capability_catalog.plugin_stage_plugins()
    assert nw.REQUIRED_PLUGINS == capability_catalog.required_production_plugins()
    assert (nw.VOICE_CAPABILITY, nw.VOICE_PLUGIN) == capability_catalog.required_production_plugins()[0]
    assert capability_catalog.required_production_plugins()[0] == (
        "voice.voxcpm2_local", "voice.voxcpm2")
    from production import adaptive_deploy
    assert adaptive_deploy.LOCAL_STAGE_CAPABILITY == capability_catalog.adaptive_capability_map("local")
    assert adaptive_deploy.CLOUD_STAGE_CAPABILITY == capability_catalog.adaptive_capability_map("cloud")


def test_every_stage_and_bundle_capability_is_catalogued():
    known = ({row["id"] for row in capability_catalog.catalog()}
             | set(capability_catalog.CAPABILITY_ALIASES))
    for stage, definition in capability_catalog.STAGE_CAPABILITIES.items():
        for capability in definition["capabilities"]:
            assert capability_catalog.canonical_id(capability) in known, (stage, capability)
        assert capability_catalog.plugin_retirement_reason(definition["plugin"]) is None
    for mode, table in capability_catalog.ADAPTIVE_STAGE_CAPABILITIES.items():
        for stage, row in table.items():
            for capability in row["capabilities"]:
                assert capability_catalog.canonical_id(capability) in known, (mode, stage, capability)
            for replaced in row.get("replaces") or ():
                assert capability_catalog.is_retired(replaced), (mode, stage, replaced)
    bundles = plugin_recommend.load_bundles()["bundles"]
    for bundle in bundles:
        for capability in bundle["uses_capabilities"] + bundle["missing"]:
            assert capability_catalog.canonical_id(capability) in known, (bundle["id"], capability)
        for entry in bundle["plugins"]:
            assert capability_catalog.plugin_retirement_reason(entry["plugin"]) is None


def test_alias_mapping_normalises_historical_ids():
    identity = capability_catalog.identity("asr.faster_whisper")
    assert identity["id"] == "asr.faster_whisper_local"
    assert identity["known"] is True and identity["status"] == "formal"
    assert identity["aliases"] == ["asr.faster_whisper"]
    assert capability_catalog.get_capability("asr.faster_whisper")["id"] == "asr.faster_whisper_local"

    retired_alias = capability_catalog.identity("gen.comfy_h3_video")
    assert retired_alias["id"] == "gen.comfy_fasth3_video"
    assert retired_alias["retired"] is True and "已退役" in retired_alias["reason"]
    assert capability_catalog.status_of("engine.comfyui") == "retired"
    assert capability_catalog.status_of("plugin.only.capability") is None
    assert capability_catalog.retirement_reason("plugin.only.capability") is None


def test_plugin_capability_entries_carry_identity_metadata():
    expected = {
        "gen.npr_illustration": ("produce", "keyframe-image", "npr.illustration"),
        "gen.blender_animation": ("produce", "shot-video", "blender.npr-scene"),
        "content.style-profiles": ("consume", "style-profile", "content.ls5-core"),
        "agent.external_cli": ("control", "text", "agent.external-cli"),
    }
    for capability, (direction, output, plugin) in expected.items():
        entry = capability_catalog.get_capability(capability)
        assert entry["status"] in {"optional", "formal"}
        assert entry["direction"] == direction
        assert output in entry["outputs"]
        assert entry["plugin"] == plugin
        assert capability_catalog.retirement_reason(capability) is None
        identity = capability_catalog.identity(capability)
        assert identity["core_min"] == "2.0.0" and identity["known"] is True
    engine = capability_catalog.identity("engine.comfyui")
    assert engine["status"] == "retired" and engine["plugin"] == "engine.comfyui"


@pytest.mark.parametrize("capability", ["engine.comfyui", "cloud.voai_tts",
                                        "gen.comfy_flux3_image", "assistant.local_llm"])
def test_retired_capability_install_is_rejected(tmp_path, capability):
    data = tmp_path / "data"
    source = adapter_source(tmp_path, "demo.retired", capability)
    with pytest.raises(plugin_registry.PluginError, match="已退役"):
        plugin_registry.install(data, source)
    assert not (data / "plugins" / "demo.retired").exists()


@pytest.mark.parametrize("plugin_id", ["engine.comfyui", "assistant.llama-cpp"])
def test_retired_plugin_id_install_is_rejected(tmp_path, plugin_id):
    data = tmp_path / "data"
    source = adapter_source(tmp_path, plugin_id, "demo.cap")
    with pytest.raises(plugin_registry.PluginError, match="已退役"):
        plugin_registry.install(data, source)
    assert not (data / "plugins" / plugin_id).exists()


def test_legacy_installed_retired_plugin_is_readable_but_never_selected(tmp_path):
    data = tmp_path / "data"
    raw = manifest("engine.comfyui", "engine.comfyui", version="0.1.0")
    legacy_install(data, tmp_path, raw)
    rows = plugin_registry.list_plugins(data)
    assert rows[0]["id"] == "engine.comfyui" and rows[0]["enabled"] is True
    entries = plugin_registry.plugin_entries(data)
    assert entries[0]["status"] == "retired" and "已退役" in entries[0]["limits"]
    with pytest.raises(plugin_registry.PluginError, match="已退役"):
        plugin_registry.select_plugin(data, "engine.comfyui")
    resolution = capability_catalog.resolve_capability(data, "engine.comfyui")
    assert resolution["resolved"] is None
    assert resolution["retired"] and "已退役" in resolution["reasons"][0]


def test_resolver_reports_considered_skipped_and_priority(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "demo.alpha", "cap.demo")
    install(data, tmp_path, "demo.beta", "cap.demo")
    install(data, tmp_path, "demo.gamma", "cap.demo")
    plugin_registry.set_enabled(data, "demo.gamma", False)
    plugin_registry.control(data, "demo.alpha", priority=10)
    plugin_registry.control(data, "demo.beta", priority=900)

    resolution = capability_catalog.resolve_capability(data, "cap.demo")
    assert resolution["schema"] == capability_catalog.RESOLUTION_SCHEMA
    assert resolution["requested"] == "cap.demo" and resolution["capability"] == "cap.demo"
    assert resolution["resolved"]["plugin"] == "demo.beta"
    assert resolution["resolved"]["priority"] == 900
    assert [row["plugin"] for row in resolution["considered"]] == ["demo.beta", "demo.alpha",
                                                                   "demo.gamma"]
    gamma = next(row for row in resolution["considered"] if row["plugin"] == "demo.gamma")
    assert gamma["eligible"] is False
    assert any("disabled" in reason for reason in gamma["reasons"])
    assert any(row["plugin"] == "demo.gamma" for row in resolution["skipped"])

    plugin_registry.control(data, "demo.alpha", locked=True)
    locked = capability_catalog.resolve_capability(data, "cap.demo")
    assert locked["resolved"]["plugin"] == "demo.alpha" and locked["resolved"]["locked"] is True


def test_p0_stage_identity_resolves_the_same_plugins(tmp_path):
    data = tmp_path / "data"
    install(data, tmp_path, "npr.illustration", "gen.npr_illustration")
    install(data, tmp_path, "blender.npr-scene", "gen.blender_animation")
    install(data, tmp_path, "voice.voxcpm2", "voice.voxcpm2_local")
    expected = {
        "KEYFRAMES": ("gen.npr_illustration", "npr.illustration"),
        "CLIPS": ("gen.blender_animation", "blender.npr-scene"),
        "AUDIO_PREP": ("voice.voxcpm2_local", "voice.voxcpm2"),
    }
    for stage, (capability, plugin) in expected.items():
        resolution = capability_catalog.resolve_stage(data, stage, expected_plugin=plugin)
        assert resolution["resolved"]["plugin"] == plugin
        assert resolution["resolved"]["capability"] == capability
        assert resolution["matches_expected"] is True
        if stage in auto_producer.PLUGIN_STAGE_CAPABILITIES:
            assert auto_producer._plugin_stage_capability(data, stage) == capability
        else:
            assert auto_producer._plugin_stage_capability(data, stage) is None
    missing = capability_catalog.resolve_stage(data, "CLIPS", expected_plugin="npr.illustration")
    assert missing["matches_expected"] is False
    assert any("expected plugin" in reason for reason in missing["reasons"])


def test_retired_capability_is_refused_by_resolver_and_dispatch(tmp_path):
    data = tmp_path / "data"
    resolution = capability_catalog.resolve_capability(data, "gen.comfy_flux3_image")
    assert resolution["resolved"] is None and resolution["status"] == "retired"
    assert resolution["retired"] and "已退役" in resolution["reasons"][0]
    outcome = plugin_dispatch.dispatch(data, "cloud.voai_tts", {}, lambda: {"core": True})
    assert outcome["via"] == "core" and outcome["result"] == {"core": True}
    assert "已退役" in outcome["fallback_reason"]["error"]
