"""G13 hardware admission: declared resource contracts, measured floor and preflight.

Final acceptance found voice.voxcpm2 declared 4 GiB while its measured incremental load was
5.88 GiB (+47%), npr/blender/asr declared no resources, and plugin invocations were never
admitted against the host. These tests pin the four properties that close the gap:

1. declaration validation: requires.vram_gib/resources.max_mem_mb are validated, and old
   manifests without a resource block still validate/install (backward compatibility);
2. the effective contract is max(declared, measured floor), so an under-declared or stale
   manifest cannot silently under-commit; a known engine with no declaration uses its
   measured ceiling, an unknown plugin with no declaration fails closed with a clear reason;
3. admission (plugin_registry.run) refuses a declared over-commit before the isolated host
   starts, and the registration path fails closed for a formal stage; an engine
   offload_to_cpu flag is never a waiver (ACE-Step skips its own preflight in that mode);
4. the catalog/arbitration hardware view uses the same contract instead of the old zero.
"""
from __future__ import annotations

import json
from pathlib import Path
import textwrap

import pytest

from gpu_guard import GPUReading
from production import capability_catalog, plugin_host, plugin_registry, plugin_resources

REPO = Path(__file__).resolve().parents[1]
VOICE_STAGING = REPO / "plugins-work" / "voice-voxcpm2-v1.1.1"
VOICE_LEGACY = REPO / "plugins-work" / "voice-voxcpm2-v1.1"
VOICE_VARIANT = REPO / "plugins-work" / "voice-voxcpm2-cpu-v1.1.1"
BLENDER_STAGING = REPO / "plugins-work" / "blender-npr-scene-v0.4"
NPR_STAGING = REPO / "plugins-work" / "npr-illustration-v1.2"
ASR_STAGING = REPO / "plugins-work" / "asr-faster-whisper-v1.0"

ECHO = """
import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": True, "echo": request.get("value")}))
"""

def manifest(plugin_id: str, capability: str, *, version: str = "1.0.0",
             requires: dict | None = None, resources: dict | None = None,
             entry: str = "adapter.py") -> dict:
    declared = {
        "schema": "ls5-plugin/1", "id": plugin_id, "version": version,
        "name": plugin_id, "author": "pytest", "license": "GPL-3.0-only",
        "source": {"kind": "local-folder"},
        "kind": "capability-adapter", "entry": entry, "protocol": "stdin-json/1",
        "compat": {"core_min": "2.0.0"},
        "settings": {"schema": {"type": "object", "properties": {}}},
        "permissions": {"fs": True, "net": False, "exec": True},
        "capabilities": [capability],
        "resources": resources if resources is not None else {"timeout_s": 30},
    }
    if requires is not None:
        declared["requires"] = requires
    return declared

def install_adapter(data: Path, tmp_path: Path, plugin_id: str, capability: str,
                    *, requires: dict | None = None) -> None:
    source = tmp_path / "src" / plugin_id
    source.mkdir(parents=True, exist_ok=True)
    (source / "manifest.json").write_text(
        json.dumps(manifest(plugin_id, capability, requires=requires), ensure_ascii=False),
        encoding="utf-8")
    (source / "adapter.py").write_text(textwrap.dedent(ECHO), encoding="utf-8")
    plugin_registry.install(data, source)

def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))

# ---------------------------------------------------------------------------
# 1. Declaration validation and old-manifest compatibility
# ---------------------------------------------------------------------------

def test_old_manifests_without_a_resource_block_still_validate_and_install(tmp_path):
    old_voice = load(VOICE_LEGACY / "manifest.json")
    assert "max_mem_mb" not in old_voice["resources"]
    clean = plugin_registry.validate_manifest(old_voice)
    assert "requires" in clean and clean["requires"]["vram_gib"] == 4

    legacy_npr = load(NPR_STAGING / "manifest.json")
    legacy_npr.pop("requires", None)
    legacy_npr["resources"].pop("max_mem_mb", None)
    plugin_registry.validate_manifest(legacy_npr)

    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_LEGACY)
    assert plugin_registry.installed_manifest(data, "voice.voxcpm2")["version"] == "1.1.0"

@pytest.mark.parametrize("requires,message", [
    (["vram_gib"], "requires must be an object"),
    ({"vram_gib": 8, "gpu": "cuda"}, "unknown keys"),
    ({"vram_gib": "8"}, "non-negative finite"),
    ({"vram_gib": -1}, "non-negative finite"),
    ({"vram_gib": True}, "non-negative finite"),
    ({"vram_gib": float("nan")}, "non-negative finite"),
])
def test_invalid_resource_declarations_are_refused(requires, message):
    raw = load(VOICE_STAGING / "manifest.json")
    raw["requires"] = requires
    with pytest.raises(plugin_registry.PluginError, match=message):
        plugin_registry.validate_manifest(raw)

@pytest.mark.parametrize("max_mem", [0, -5, "12288"])
def test_invalid_declared_memory_ceiling_is_refused(max_mem):
    raw = load(VOICE_STAGING / "manifest.json")
    raw["resources"]["max_mem_mb"] = max_mem
    with pytest.raises(plugin_registry.PluginError, match="resources.max_mem_mb"):
        plugin_registry.validate_manifest(raw)

def test_refreshed_manifests_declare_the_measured_contract():
    expected = {
        VOICE_STAGING: ("voice.voxcpm2", 8.0, 12288),
        VOICE_VARIANT: ("voice.voxcpm2-cpu", 8.0, 12288),
        BLENDER_STAGING: ("blender.npr-scene", 1.0, 1024),
        NPR_STAGING: ("npr.illustration", 0.0, 512),
        ASR_STAGING: ("asr.faster-whisper", 0.0, 1024),
    }
    for path, (plugin_id, vram, memory) in expected.items():
        clean = plugin_registry.validate_manifest(load(path / "manifest.json"))
        assert clean["id"] == plugin_id
        assert clean["requires"]["vram_gib"] == vram
        assert clean["resources"]["max_mem_mb"] == memory
        assert clean["resources"]["timeout_s"] > 0
        contract = plugin_resources.requirement(plugin_id, clean)
        assert contract["source"] == "manifest"
        assert contract["under_declared"] is False

def test_model_config_variant_keeps_the_same_resource_contract():
    base = plugin_registry.validate_manifest(load(VOICE_STAGING / "manifest.json"))
    variant = plugin_registry.validate_manifest(load(VOICE_VARIANT / "manifest.json"))
    assert base["requires"] == variant["requires"]
    assert base["resources"] == variant["resources"]
    assert (plugin_resources.requirement("voice.voxcpm2", base)["vram_mib"]
            == plugin_resources.requirement("voice.voxcpm2-cpu", variant)["vram_mib"])
    # The variant is a model-configuration package: only identity, source, i18n and
    # settings differ; no executable code is introduced (see test_plugin_authoring_packs).
    assert {key for key in set(base) | set(variant) if base.get(key) != variant.get(key)} == {
        "id", "name", "source", "i18n", "settings"}

# ---------------------------------------------------------------------------
# 2. Effective contract: measured floor / measured default / missing declaration
# ---------------------------------------------------------------------------

def test_under_declared_voice_manifest_is_lifted_to_the_measured_floor():
    old = plugin_registry.validate_manifest(load(VOICE_LEGACY / "manifest.json"))
    assert old["requires"]["vram_gib"] == 4
    contract = plugin_resources.requirement("voice.voxcpm2", old)
    assert contract["vram_gib"] == 8.0 and contract["vram_mib"] == 8192
    assert contract["under_declared"] is True and contract["floor_applied"] is True
    assert contract["declared"]["vram_gib"] == 4.0
    assert any("below the measured floor" in line for line in contract["evidence"])
    assert contract["max_mem_mb"] == 12288

def test_measured_engine_without_declaration_uses_the_measured_default():
    for path, plugin_id, vram, memory in (
            (NPR_STAGING, "npr.illustration", 0.0, 512),
            (ASR_STAGING, "asr.faster-whisper", 0.0, 1024),
            (BLENDER_STAGING, "blender.npr-scene", 1.0, 1024)):
        raw = load(path / "manifest.json")
        raw.pop("requires", None)
        raw["resources"].pop("max_mem_mb", None)
        contract = plugin_resources.requirement(plugin_id, plugin_registry.validate_manifest(raw))
        assert contract["source"] == "measured-default"
        assert contract["vram_gib"] == vram and contract["max_mem_mb"] == memory
        assert contract["measured"] is not None

def test_unknown_plugin_without_declaration_is_reported_as_missing():
    raw = manifest("demo.unmeasured", "demo.cap")
    contract = plugin_resources.requirement("demo.unmeasured", raw)
    assert contract["source"] == "missing" and contract["vram_gib"] is None

    refused = plugin_resources.preflight("demo.unmeasured", raw, free_vram_mib=11000)
    assert refused["ok"] is False and refused["reason_code"] == "RESOURCE_DECLARATION_MISSING"
    assert "declares no" in refused["reason"]

    advisory = plugin_resources.preflight("demo.unmeasured", raw, free_vram_mib=11000,
                                         allow_missing=True)
    assert advisory["ok"] is True and advisory["action"] == "proceed"
    assert advisory["advisory"] is True
    assert advisory["reason_code"] == "RESOURCE_DECLARATION_MISSING"

# ---------------------------------------------------------------------------
# 3. Admission under/over commitment (with the G13 +47% scenario)
# ---------------------------------------------------------------------------

def test_voice_preflight_passes_with_the_measured_real_reading():
    clean = plugin_registry.validate_manifest(load(VOICE_STAGING / "manifest.json"))
    decision = plugin_resources.preflight("voice.voxcpm2", clean, free_vram_mib=11379,
                                          total_vram_mib=12227)
    assert decision["ok"] is True and decision["action"] == "proceed"
    assert decision["needed_mib"] == 8192
    assert decision["reading"] == {"free_vram_mib": 11379, "total_vram_mib": 12227,
                                   "available_ram_mib": None}

def test_voice_preflight_refuses_over_commitment_with_concrete_numbers():
    clean = plugin_registry.validate_manifest(load(VOICE_STAGING / "manifest.json"))
    decision = plugin_resources.preflight("voice.voxcpm2", clean, free_vram_mib=6000,
                                          total_vram_mib=12227)
    assert decision["ok"] is False and decision["action"] == "refuse"
    assert decision["reason_code"] == "VRAM_INSUFFICIENT"
    assert decision["needed_mib"] == 8192 + 1024
    assert "8 GiB VRAM" in decision["reason"] and "1024 MiB reserve" in decision["reason"]
    assert "6000 MiB free of 12227 MiB" in decision["reason"]

def test_under_declared_manifest_cannot_pass_a_check_it_would_have_passed_at_4_gib():
    """G13: at 4 GiB the old declaration fits 6 GiB free; the measured floor does not."""
    old = plugin_registry.validate_manifest(load(VOICE_LEGACY / "manifest.json"))
    naive_need = int(old["requires"]["vram_gib"] * 1024) + plugin_resources.RESERVE_MIB
    assert naive_need < 6000  # the old declaration would have been admitted
    decision = plugin_resources.preflight("voice.voxcpm2", old, free_vram_mib=6000,
                                          total_vram_mib=12227)
    assert decision["ok"] is False and decision["reason_code"] == "VRAM_INSUFFICIENT"
    assert "measured floor" in decision["reason"]

def test_unreadable_vram_meter_fails_closed_unless_allowed():
    clean = plugin_registry.validate_manifest(load(VOICE_STAGING / "manifest.json"))
    refused = plugin_resources.preflight("voice.voxcpm2", clean)
    assert refused["ok"] is False and refused["reason_code"] == "VRAM_UNREADABLE"
    allowed = plugin_resources.preflight("voice.voxcpm2", clean, allow_unmeasured=True)
    assert allowed["ok"] is True and allowed["action"] == "proceed"

def test_cpu_path_checks_host_ram_instead_of_vram():
    npr = plugin_registry.validate_manifest({
        **load(NPR_STAGING / "manifest.json"),
        "requires": {"vram_gib": 0}})
    refused = plugin_resources.preflight(
        "npr.illustration", npr, cpu_only=True, available_ram_mib=1024)
    assert refused["ok"] is False and refused["reason_code"] == "RAM_INSUFFICIENT"
    assert refused["needed_mib"] == 512 + 1024
    passed = plugin_resources.preflight(
        "npr.illustration", npr, cpu_only=True, available_ram_mib=4096)
    assert passed["ok"] is True and passed["needed_mib"] == 0
    unreadable = plugin_resources.preflight("npr.illustration", npr, cpu_only=True)
    assert unreadable["ok"] is False and unreadable["reason_code"] == "RAM_UNREADABLE"

def test_offload_to_cpu_never_waives_the_vram_preflight():
    """ACE-Step skips its own VRAM pre-flight when offload_to_cpu=True; the core must not."""
    clean = plugin_registry.validate_manifest(load(VOICE_STAGING / "manifest.json"))
    waived = plugin_resources.preflight("voice.voxcpm2", clean, free_vram_mib=6000,
                                        total_vram_mib=12227, offload_to_cpu=True)
    plain = plugin_resources.preflight("voice.voxcpm2", clean, free_vram_mib=6000,
                                       total_vram_mib=12227)
    assert waived["ok"] is False and plain["ok"] is False
    assert waived["reason_code"] == plain["reason_code"] == "VRAM_INSUFFICIENT"
    assert waived["offload_to_cpu"] is True and waived["offload_is_not_a_waiver"] is True

def test_capacity_decision_is_the_install_time_fit_check():
    contract = plugin_resources.requirement(
        "voice.voxcpm2", plugin_registry.validate_manifest(load(VOICE_STAGING / "manifest.json")))
    fits = plugin_resources.capacity_decision(contract, {"vram_gib": 11.9, "ram_gib": 63.2})
    assert fits["ok"] is True
    small = plugin_resources.capacity_decision(contract, {"vram_gib": 6.0, "ram_gib": 63.2})
    assert small["ok"] is False and small["reason_code"] == "VRAM_CAPACITY"
    unverified = plugin_resources.capacity_decision(contract, {"vram_gib": None, "ram_gib": None})
    assert unverified["ok"] is False and unverified["reason_code"] == "HARDWARE_UNVERIFIABLE"
    low_ram = plugin_resources.capacity_decision(contract, {"vram_gib": 11.9, "ram_gib": 8.0})
    assert low_ram["ok"] is False and low_ram["reason_code"] == "RAM_CAPACITY"

# ---------------------------------------------------------------------------
# 4. Run-time admission: refuse before the host starts, keep legacy plugins runnable
# ---------------------------------------------------------------------------

def test_run_refuses_a_declared_over_commit_before_the_host_starts(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_STAGING)
    calls: list = []
    monkeypatch.setattr(plugin_host, "call", lambda *args, **kwargs: calls.append(args) or {"ok": True})
    monkeypatch.setattr("gpu_guard.read_gpu", lambda: GPUReading(12227, 6000))
    with pytest.raises(plugin_registry.PluginError, match="resource preflight refused"):
        plugin_registry.run(data, "voice.voxcpm2", {"op": "health"})
    assert calls == [], "an over-committing plugin must not start the isolated host"

def test_run_allows_a_declared_plugin_within_the_reading(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_STAGING)
    calls: list = []
    reply = {"ok": True, "wav": "line.wav", "sample_rate": 48000, "rate": 48000,
             "channels": 1, "format": "wav", "samples": 48000, "sha256": "a" * 64}
    monkeypatch.setattr(plugin_host, "call",
                        lambda *args, **kwargs: calls.append(args) or dict(reply))
    monkeypatch.setattr("gpu_guard.read_gpu", lambda: GPUReading(12227, 11379))
    result = plugin_registry.run(data, "voice.voxcpm2", {"op": "health"})
    assert result["ok"] is True and len(calls) == 1

def test_run_keeps_a_legacy_undeclared_plugin_runnable(tmp_path, monkeypatch):
    data = tmp_path / "data"
    install_adapter(data, tmp_path, "demo.legacy", "demo.legacy_cap")
    calls: list = []
    monkeypatch.setattr(plugin_host, "call",
                        lambda *args, **kwargs: calls.append(args) or {"ok": True})
    # No measured default and no declaration: the generic run path stays compatible and
    # records the gap as advisory; the formal new-work gate is where it fails closed.
    reply = plugin_registry.run(data, "demo.legacy", {"op": "health"})
    assert reply["ok"] is True and len(calls) == 1

def test_missing_default_gpu_meter_refuses_a_declared_plugin(tmp_path, monkeypatch):
    data = tmp_path / "data"
    plugin_registry.install(data, BLENDER_STAGING)
    monkeypatch.setattr("gpu_guard.read_gpu", lambda: None)
    monkeypatch.setattr(plugin_host, "call", lambda *args, **kwargs: {"ok": True})
    with pytest.raises(plugin_registry.PluginError, match="VRAM reading unavailable"):
        plugin_registry.run(data, "blender.npr-scene", {"op": "health"})

# ---------------------------------------------------------------------------
# 5. Registry refresh/rollback through the existing install path (isolated data dir)
# ---------------------------------------------------------------------------

def test_same_version_refresh_keeps_previous_version_and_rollback(tmp_path, monkeypatch):
    from production import adaptive_deploy
    monkeypatch.setattr(adaptive_deploy, "probe_hardware",
                        lambda **kwargs: {"vram_gib": 11.9, "ram_gib": 63.2})
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_LEGACY)
    assert plugin_registry.installed_manifest(data, "voice.voxcpm2")["version"] == "1.1.0"

    refreshed = plugin_registry.update_plugin(data, source=VOICE_STAGING)
    assert refreshed == {"plugin": "voice.voxcpm2", "previous": "1.1.0", "version": "1.1.1"}
    installed = plugin_registry.installed_manifest(data, "voice.voxcpm2")
    assert installed["requires"]["vram_gib"] == 8
    assert installed["resources"]["max_mem_mb"] == 12288
    assert installed["output"]["properties"]["sample_rate"]["enum"] == [48000]
    row = next(row for row in plugin_registry.list_plugins(data)
               if row["id"] == "voice.voxcpm2")
    assert row["requires"] == {"vram_gib": 8.0}
    assert row["resource_contract"]["source"] == "manifest"
    assert row["previous"] == "1.1.0"

    # Same-version refresh replaces the current version and keeps the earlier distinct
    # version as the rollback target (update_plugin reports the version it replaced).
    again = plugin_registry.update_plugin(data, source=VOICE_STAGING)
    assert again["previous"] == "1.1.1" and again["version"] == "1.1.1"
    assert plugin_registry.list_plugins(data)[0]["previous"] == "1.1.0"
    rolled = plugin_registry.rollback(data, "voice.voxcpm2")
    assert rolled == {"plugin": "voice.voxcpm2", "version": "1.1.0", "previous": "1.1.1"}
    legacy = plugin_registry.installed_manifest(data, "voice.voxcpm2")
    assert legacy["requires"]["vram_gib"] == 4  # historical manifest restored byte-exactly
    legacy_contract = plugin_resources.requirement("voice.voxcpm2", legacy)
    assert legacy_contract["vram_gib"] == 8.0 and legacy_contract["under_declared"] is True

    restored = plugin_registry.update_plugin(data, source=VOICE_STAGING)
    assert restored["version"] == "1.1.1" and restored["previous"] == "1.1.0"

def test_catalog_hardware_uses_the_measured_contract_not_zero(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_STAGING)
    entries = {row["id"]: row for row in plugin_registry.plugin_entries(data)}
    entry = entries["plugin.voice.voxcpm2"]
    assert entry["hardware"]["vram_gib"] == 8.0
    assert entry["hardware"]["ram_gib"] == 12.0
    assert entry["hardware"]["backends"] == ["cuda"]
    assert entry["hardware_source"] == "manifest"
    assert entry["resource_contract"]["source"] == "manifest"

    legacy_data = tmp_path / "legacy-data"
    plugin_registry.install(legacy_data, VOICE_LEGACY)
    legacy_entries = {row["id"]: row for row in plugin_registry.plugin_entries(legacy_data)}
    legacy = legacy_entries["plugin.voice.voxcpm2"]
    assert legacy["hardware"]["vram_gib"] == 8.0  # measured floor, not the declared 4
    assert legacy["resource_contract"]["under_declared"] is True
    assert legacy["hardware_source"] == "manifest"

# ---------------------------------------------------------------------------
# 6. Formal new-work gate: missing declaration fails closed, measured engine passes
# ---------------------------------------------------------------------------

def required_stage_plugins(data: Path, tmp_path: Path) -> None:
    install_adapter(data, tmp_path, "voice.voxcpm2", "voice.voxcpm2_local")
    install_adapter(data, tmp_path, "npr.illustration", "gen.npr_illustration")
    install_adapter(data, tmp_path, "blender.npr-scene", "gen.blender_animation")

def test_formal_gate_accepts_measured_engines_with_old_manifests(tmp_path):
    from tools import new_work_production as nw
    data = tmp_path / "data"
    required_stage_plugins(data, tmp_path)
    evidence = nw.require_plugins(data)
    assert evidence["ok"] is True
    voice = evidence["required"]["voice.voxcpm2"]
    assert voice["resources"]["source"] == "measured-default"
    assert voice["resources"]["vram_gib"] == 8.0
    assert voice["resources"]["max_mem_mb"] == 12288

def test_formal_gate_fails_closed_for_an_undeclared_plugin(tmp_path):
    from tools import new_work_production as nw
    data = tmp_path / "data"
    install_adapter(data, tmp_path, "voice.alt", "voice.voxcpm2_local")
    install_adapter(data, tmp_path, "npr.illustration", "gen.npr_illustration")
    install_adapter(data, tmp_path, "blender.npr-scene", "gen.blender_animation")
    with pytest.raises(nw.NewWorkError) as caught:
        nw.require_plugins(data)
    assert caught.value.code == "PLUGIN_UNAVAILABLE"
    assert "RESOURCE_DECLARATION_MISSING" in str(caught.value)
    assert "voice.alt" in str(caught.value)

def test_formal_gate_accepts_a_declared_alternative_plugin(tmp_path):
    from tools import new_work_production as nw
    data = tmp_path / "data"
    install_adapter(data, tmp_path, "voice.alt", "voice.voxcpm2_local",
                    requires={"vram_gib": 0})
    install_adapter(data, tmp_path, "npr.illustration", "gen.npr_illustration")
    install_adapter(data, tmp_path, "blender.npr-scene", "gen.blender_animation")
    evidence = nw.require_plugins(data)
    voice = evidence["required"]["voice.voxcpm2"]
    assert voice["selected"] == "voice.alt"
    assert voice["matches_expected"] is False
    assert voice["resources"]["source"] == "manifest"
    assert evidence["identity"]["voice.voxcpm2"] is False

# ---------------------------------------------------------------------------
# 7. P0 identity: the model-config-only variant cannot displace the stage plugin on a tie
# ---------------------------------------------------------------------------

def test_variant_does_not_displace_formal_p0_identity_on_a_tie(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_STAGING)
    package = tmp_path / "cpu-kit"
    package.mkdir()
    for name in ("adapter.py", "worker.py"):
        (package / name).write_bytes((VOICE_STAGING / name).read_bytes())
    (package / "manifest.json").write_text(
        (VOICE_VARIANT / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    plugin_registry.install(data, package)

    discovery = capability_catalog.discover(data, stage="AUDIO_PREP")
    assert discovery["selected"]["plugin"] == "voice.voxcpm2"
    assert discovery["matches_expected"] is True
    assert "P0 identity plugin" in discovery["selected"]["reason"]
    assert [row["plugin"] for row in discovery["fallback_chain"]] == [
        "voice.voxcpm2", "voice.voxcpm2-cpu"]

    # An explicit user priority still wins over the identity tie-break: the variant is a
    # legitimate second provider, it just cannot inherit the formal identity by accident.
    plugin_registry.control(data, "voice.voxcpm2-cpu", priority=1)
    reordered = capability_catalog.discover(data, stage="AUDIO_PREP")
    assert reordered["selected"]["plugin"] == "voice.voxcpm2-cpu"
    assert reordered["matches_expected"] is False
