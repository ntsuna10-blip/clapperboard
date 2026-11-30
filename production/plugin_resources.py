"""Declared resource contracts and admission preflight for executable plugins (G13).

Final acceptance found that the voice.voxcpm2 manifest declared `requires.vram_gib=4`
while the measured incremental load was 5.88 GiB (+47%), npr/blender/asr declared no
resources at all, and no plugin invocation was ever checked against the host before the
isolated adapter was started. This module is the one read-only contract between the
plugin manifest and the host:

- `declared()` reads the existing `requires.vram_gib` / `resources.max_mem_mb`
  fields (validated by production/plugin_registry.validate_manifest);
- `MEASURED` is the measured hardware evidence table (development/HARDWARE-ADAPTIVE-
  EVIDENCE.md, 2026-11-30 probe on this machine); it is a floor, never a guess:
  `requirement()` takes `max(declared, measured)` so a stale or under-declared
  manifest cannot under-commit;
- `preflight()` decides proceed/refuse from a concrete reading (free VRAM, available
  host RAM) and fails closed with the numbers in the reason. An engine's
  `offload_to_cpu` flag is a loading strategy, never a waiver: ACE-Step logs skip its
  own VRAM pre-flight when offload_to_cpu=True, so the core keeps its check.
- `capacity_decision()` is the install-time "can this plugin ever fit this host"
  check used by plugin_registry.deploy/update.

No writes, no process spawns and no plugin code runs here. A missing declaration is
resolved from the measured table when the plugin is known; an unknown plugin without a
declaration is reported as `RESOURCE_DECLARATION_MISSING` (strict callers fail closed,
legacy run paths may keep it advisory and record the concrete reason).
"""
from __future__ import annotations

import math
from typing import Any

CONTRACT_SCHEMA = "ls5-plugin-resource-contract/1"
PREFLIGHT_SCHEMA = "ls5-plugin-resource-preflight/1"
#: Whole-card headroom kept free, in step with gpu_guard.RESERVE_MIB.
RESERVE_MIB = 1024
EVIDENCE = "development/HARDWARE-ADAPTIVE-EVIDENCE.md"

#: Measured ceilings for the installed local engines (RTX 5070 12 GiB / 63.2 GiB RAM,
#: 2026-11-30 probe). vram_gib is the measured incremental peak rounded up to whole
#: GiB; max_mem_mb is the measured peak process working set rounded up. Values are
#: ceilings with headroom over the probe, not the probe numbers restated as precision.
MEASURED: dict[str, dict[str, Any]] = {
    "voice.voxcpm2": {
        "vram_gib": 8.0,
        "max_mem_mb": 12288,
        "measured": {"vram_increment_mib": 5883, "vram_peak_card_mib": 6439,
                     "peak_working_set_mib": 10643},
        "evidence": EVIDENCE + " section 1 voice.voxcpm2 1.1.1: incremental VRAM +5,883 MiB, "
                               "peak whole-card 6,439 MiB, peak working set 10,643 MiB",
    },
    "npr.illustration": {
        "vram_gib": 0.0,
        "max_mem_mb": 512,
        "measured": {"vram_increment_mib": 0, "vram_peak_card_mib": 556,
                     "peak_working_set_mib": 50},
        "evidence": EVIDENCE + " section 1 npr.illustration 1.2.0: CPU-only, incremental VRAM zero, "
                               "peak working set 50 MiB",
    },
    "blender.npr-scene": {
        "vram_gib": 1.0,
        "max_mem_mb": 1024,
        "measured": {"vram_increment_mib": 238, "vram_peak_card_mib": 794,
                     "peak_working_set_mib": 590},
        "evidence": EVIDENCE + " section 1 blender.npr-scene 0.4.0: incremental VRAM +238 MiB, "
                               "peak whole-card 794 MiB, peak working set 590 MiB",
    },
    "asr.faster-whisper": {
        "vram_gib": 0.0,
        "max_mem_mb": 1024,
        "measured": {"vram_increment_mib": 0, "vram_peak_card_mib": 556,
                     "peak_working_set_mib": 529},
        "evidence": EVIDENCE + " section 1 asr.faster-whisper 1.0.0: CPU int8, incremental VRAM zero, "
                               "peak working set 529 MiB",
    },
}

REQUIRES_KEYS = ("vram_gib",)


def _number(value: Any) -> float | None:
    """Finite non-negative number, or None (bools are not numbers here)."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def measured(plugin_id: str | None) -> dict[str, Any] | None:
    """Measured ceiling for one known installed engine, else None."""
    row = MEASURED.get(str(plugin_id or ""))
    return dict(row) if isinstance(row, dict) else None


def declared(manifest: dict[str, Any] | None) -> dict[str, Any]:
    """Read the declared contract from a manifest (no defaults, no measurement)."""
    manifest = manifest if isinstance(manifest, dict) else {}
    requires = manifest.get("requires") if isinstance(manifest.get("requires"), dict) else {}
    resources = manifest.get("resources") if isinstance(manifest.get("resources"), dict) else {}
    vram = _number(requires.get("vram_gib"))
    max_mem = _number(resources.get("max_mem_mb"))
    timeout = _number(resources.get("timeout_s"))
    return {
        "vram_gib": vram,
        "max_mem_mb": max_mem,
        "timeout_s": timeout,
        "present": vram is not None or max_mem is not None,
    }


def requirement(plugin_id: str | None, manifest: dict[str, Any] | None) -> dict[str, Any]:
    """Effective resource contract: `max(declared, measured floor)` where both exist.

    `source` is "manifest" when the declared contract exists, "measured-default" when the
    plugin is known but declares nothing, and "missing" otherwise. `under_declared` marks
    a declaration below the measured floor; the floor still wins, so an old manifest that
    says 4 GiB for a 5.88 GiB engine cannot under-commit admission.
    """
    manifest = manifest if isinstance(manifest, dict) else {}
    plugin = str(plugin_id or manifest.get("id") or "")
    decl = declared(manifest)
    floor = measured(plugin)
    floor_vram = _number((floor or {}).get("vram_gib"))
    floor_mem = _number((floor or {}).get("max_mem_mb"))
    vram = decl["vram_gib"]
    if floor_vram is not None:
        vram = floor_vram if vram is None else max(vram, floor_vram)
    max_mem = decl["max_mem_mb"]
    if floor_mem is not None:
        max_mem = floor_mem if max_mem is None else max(max_mem, floor_mem)
    if decl["present"]:
        source = "manifest"
    elif floor is not None:
        source = "measured-default"
    else:
        source = "missing"
    under_declared = bool(decl["vram_gib"] is not None and floor_vram is not None
                          and decl["vram_gib"] < floor_vram)
    evidence: list[str] = []
    if floor is not None:
        evidence.append(str((floor or {}).get("evidence") or ""))
    if under_declared:
        evidence.append(
            f"declared vram_gib {decl['vram_gib']:g} is below the measured floor "
            f"{floor_vram:g} GiB; the measured floor is used")
    return {
        "schema": CONTRACT_SCHEMA,
        "plugin": plugin,
        "version": manifest.get("version"),
        "vram_gib": vram,
        "vram_mib": None if vram is None else int(math.ceil(vram * 1024)),
        "max_mem_mb": None if max_mem is None else int(math.ceil(max_mem)),
        "source": source,
        "declared": {"vram_gib": decl["vram_gib"], "max_mem_mb": decl["max_mem_mb"],
                     "timeout_s": decl["timeout_s"]},
        "measured": floor,
        "under_declared": under_declared,
        "floor_applied": under_declared,
        "evidence": [line for line in evidence if line],
    }


def _decision(contract: dict[str, Any], *, ok: bool, action: str, code: str,
              reason: str, reading: dict[str, Any] | None = None,
              **extra: Any) -> dict[str, Any]:
    decision = {
        "schema": PREFLIGHT_SCHEMA,
        "plugin": contract.get("plugin"),
        "version": contract.get("version"),
        "contract": contract,
        "reading": reading or {},
        "reserve_mib": RESERVE_MIB,
        "ok": bool(ok),
        "action": action,
        "reason_code": code,
        "reason": reason,
    }
    decision.update(extra)
    return decision


def capacity_decision(contract: dict[str, Any], hardware: dict[str, Any] | None) -> dict[str, Any]:
    """Install-time fit: can the declared/measured floor fit this host's capacity?

    `hardware` is a probe snapshot (top-level vram_gib/ram_gib totals, as returned by
    production.adaptive_deploy.probe_hardware). A contract that cannot be verified
    because the probe is unavailable fails closed with HARDWARE_UNVERIFIABLE.
    """
    hardware = hardware if isinstance(hardware, dict) else {}
    vram = _number(contract.get("vram_gib"))
    mem_mb = _number(contract.get("max_mem_mb"))
    have_vram = _number(hardware.get("vram_gib"))
    have_ram = _number(hardware.get("ram_gib"))
    capacity = {"vram_gib": have_vram, "ram_gib": have_ram}
    if vram and vram > 0:
        if have_vram is None:
            return _decision(contract, ok=False, action="refuse", code="HARDWARE_UNVERIFIABLE",
                             reason=f"cannot verify {vram:g} GiB VRAM requirement: "
                                    f"hardware probe unavailable", capacity=capacity)
        if have_vram + 1e-9 < vram:
            return _decision(contract, ok=False, action="refuse", code="VRAM_CAPACITY",
                             reason=f"needs {vram:g} GiB VRAM, host has {have_vram:g} GiB",
                             capacity=capacity)
    if mem_mb and mem_mb > 0:
        needed_gib = round(mem_mb / 1024.0, 1)
        if have_ram is None:
            return _decision(contract, ok=False, action="refuse", code="HARDWARE_UNVERIFIABLE",
                             reason=f"cannot verify {needed_gib:g} GiB host RAM requirement: "
                                    f"hardware probe unavailable", capacity=capacity)
        if have_ram + 1e-9 < needed_gib:
            return _decision(contract, ok=False, action="refuse", code="RAM_CAPACITY",
                             reason=f"needs {needed_gib:g} GiB host RAM, host has {have_ram:g} GiB",
                             capacity=capacity)
    return _decision(contract, ok=True, action="proceed", code="OK",
                     reason="declared/measured resource floor fits the host capacity",
                     capacity=capacity)


def preflight(plugin_id: str | None, manifest: dict[str, Any] | None, *,
              free_vram_mib: int | None = None, total_vram_mib: int | None = None,
              available_ram_mib: int | None = None, cpu_only: bool = False,
              offload_to_cpu: bool = False, reserve_mib: int = RESERVE_MIB,
              allow_missing: bool = False, allow_unmeasured: bool = False) -> dict[str, Any]:
    """Decide whether one plugin invocation may start, from a concrete reading.

    Rules, in order:
    1. no declaration and no measured default -> RESOURCE_DECLARATION_MISSING. Strict
       callers fail closed; `allow_missing=True` keeps it advisory for legacy callers.
    2. the plugin runs on the GPU (`cpu_only=False`) -> free VRAM must cover the
       effective requirement plus the whole-card reserve. An unreadable free-VRAM meter
       fails closed unless `allow_unmeasured=True`.
    3. host RAM: when `available_ram_mib` is supplied, available RAM must cover the
       effective memory ceiling plus the reserve. A CPU-only or offload path without a
       RAM reading fails closed unless `allow_unmeasured=True`.
    4. `offload_to_cpu` never waives the check: engines may skip their own preflight in
       offload mode (ACE-Step logs exactly that), so the core keeps checking the declared
       peak.
    """
    contract = requirement(plugin_id, manifest)
    reading = {"free_vram_mib": free_vram_mib, "total_vram_mib": total_vram_mib,
               "available_ram_mib": available_ram_mib}
    flags = {"cpu_only": bool(cpu_only), "offload_to_cpu": bool(offload_to_cpu),
             "offload_is_not_a_waiver": True, "allow_missing": bool(allow_missing),
             "allow_unmeasured": bool(allow_unmeasured)}
    if contract["source"] == "missing":
        reason = (f"plugin {contract['plugin'] or '<unknown>'} declares no "
                  f"requires.vram_gib/resources.max_mem_mb and has no measured default; "
                  f"refusing to start it without a resource contract")
        return _decision(contract, ok=bool(allow_missing),
                         action="proceed" if allow_missing else "refuse",
                         code="RESOURCE_DECLARATION_MISSING",
                         reason=reason if not allow_missing else reason + " (advisory)",
                         reading=reading, advisory=bool(allow_missing), **flags)
    vram_mib = 0 if cpu_only else (contract["vram_mib"] or 0)
    if vram_mib:
        needed = vram_mib + int(reserve_mib)
        if free_vram_mib is None:
            if not allow_unmeasured:
                return _decision(contract, ok=False, action="refuse", code="VRAM_UNREADABLE",
                                 reason=(f"cannot prove room for {contract['vram_gib']:g} GiB "
                                         f"VRAM: free-VRAM reading unavailable "
                                         f"({contract['source']})"),
                                 reading=reading, needed_mib=needed, **flags)
        elif int(free_vram_mib) < needed:
            available = (f"{int(free_vram_mib)} MiB free of {int(total_vram_mib)} MiB"
                         if total_vram_mib is not None else f"{int(free_vram_mib)} MiB free")
            floor = (f"; declared {contract['declared']['vram_gib']:g} GiB was below the "
                     f"measured floor" if contract["floor_applied"] else "")
            return _decision(contract, ok=False, action="refuse", code="VRAM_INSUFFICIENT",
                             reason=(f"plugin needs {contract['vram_gib']:g} GiB VRAM "
                                     f"({contract['source']}{floor}) plus "
                                     f"{int(reserve_mib)} MiB reserve, {available}"),
                             reading=reading, needed_mib=needed, **flags)
    mem_mb = contract["max_mem_mb"] or 0
    if mem_mb:
        needed = int(mem_mb) + int(reserve_mib)
        if available_ram_mib is None:
            strict = (cpu_only or offload_to_cpu) and not allow_unmeasured
            if strict:
                return _decision(contract, ok=False, action="refuse", code="RAM_UNREADABLE",
                                 reason=(f"CPU/offload path needs a {mem_mb} MiB host-RAM "
                                         f"reading and none was supplied"),
                                 reading=reading, needed_mib=needed, **flags)
        elif int(available_ram_mib) < needed:
            return _decision(contract, ok=False, action="refuse", code="RAM_INSUFFICIENT",
                             reason=(f"plugin needs {mem_mb} MiB host RAM "
                                     f"({contract['source']}) plus {int(reserve_mib)} MiB "
                                     f"reserve, {int(available_ram_mib)} MiB available"),
                             reading=reading, needed_mib=needed, **flags)
    return _decision(contract, ok=True, action="proceed", code="OK",
                     reason="resource preflight passed", reading=reading,
                     needed_mib=(0 if cpu_only else (contract["vram_mib"] or 0)), **flags)


def catalog_hardware(plugin_id: str | None, manifest: dict[str, Any] | None) -> dict[str, Any]:
    """Catalog-shaped hardware floor for one plugin (replaces the old zero placeholder).

    `hardware_source` is "manifest" when the installed plugin declares its contract,
    "measured-default" when only the measured table applies, and "minimal" when neither
    exists (0 GiB, CPU); the additive `resource_contract` carries the detailed verdict.
    """
    contract = requirement(plugin_id, manifest)
    vram = contract["vram_gib"]
    mem_mb = contract["max_mem_mb"]
    hardware = {
        "ram_gib": 0.0 if not mem_mb else round(int(mem_mb) / 1024.0, 1),
        "vram_gib": float(vram) if vram is not None else 0.0,
        "disk_gib": 0.0,
        "backends": ["cuda"] if vram and vram > 0 else ["cpu"],
    }
    return {
        "hardware": hardware,
        "hardware_source": contract["source"],
        "resource_contract": contract,
    }
