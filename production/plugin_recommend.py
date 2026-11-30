"""Deterministic declarative plugin recommendation (offline: no network, LLM or writes).

Bundles: production/plugin_recommendations.json. Evidence (installed rows, index entries,
capability catalog rows, provider state) is passed in by the caller. Hard policy removes
license/source/compatibility/hardware failures, installed plugins that cover a need are reused,
then a deterministic greedy set-cover picks the minimal new plugin set (tie-break by plugin id).
Missing compatibility, quality or license evidence marks an item 'unknown' with a warning.
"""
from __future__ import annotations

import json, math, re
from pathlib import Path
from typing import Any

from production import capability_catalog

SCHEMA = "ls5-plugin-recommendations/1"
DEFAULT_PATH = Path(__file__).resolve().parent / "plugin_recommendations.json"
MODES, QUALITIES = ("local", "cloud", "hybrid"), ("standard", "high")
BUNDLE_ID, PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$"), re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
CAPABILITY = re.compile(r"^[a-z][a-z0-9_-]*\.[a-z0-9][a-z0-9._-]*$")
LICENSE_ALLOWLIST = ("GPL-3.0-only", "GPL-3.0-or-later", "LGPL-3.0-only", "MIT", "Apache-2.0", "BSD-2-Clause",
                     "BSD-3-Clause", "MPL-2.0", "CC-BY-4.0", "CC0-1.0", "OFL-1.1")
TRUSTED_SOURCE_KINDS = ("built-in", "local-folder", "registry", "official")
QUALITY_FLOORS = {"standard": 0.7, "high": 0.9}  # same floors as production/model_profiles.py
REUSE, LICENSE, SOURCE = "already installed and reused", "license not allowlisted", "source not allowlisted"
NO_COMPAT, NO_QUALITY, NO_LICENSE = "no compatibility evidence", "no quality evidence", "no license evidence"
DOWNLOADS, CLOUD, PAID = "downloads additional model resources", "requires authorized cloud provider", "requires paid API"
RETIRED = "retired capability or plugin"


def _retired_reasons(plugin: str, provides: list[str], deps: Any = None) -> list[str]:
    """P1 gate: a retired plugin/capability (or dependency on one) is never recommended."""
    reasons = []
    plugin_reason = capability_catalog.plugin_retirement_reason(plugin)
    if plugin_reason:
        reasons.append(plugin_reason)
    for capability in provides:
        reason = capability_catalog.retirement_reason(capability)
        if reason:
            reasons.append(reason)
    for dep in deps or []:
        dep_id = dep.get("id") if isinstance(dep, dict) else dep
        if not isinstance(dep_id, str):
            continue
        reason = capability_catalog.plugin_retirement_reason(dep_id)
        if reason:
            reasons.append("depends on " + reason)
    return reasons
BUNDLE_KEYS = ("id", "label", "mode", "plugins", "uses_capabilities", "notes")

class RecommendError(ValueError):
    """Invalid bundle data, intent, policy or evidence input."""

def _check(condition: Any, message: str) -> None:
    if not condition: raise RecommendError(message)

def _num(value: Any) -> float | None:
    if value is None:
        return None
    _check(not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value)) and value >= 0,
           "evidence numbers must be finite and non-negative")
    return round(float(value), 6)

def _caps(value: Any, pattern: Any = CAPABILITY) -> list[str]:
    _check(value is None or isinstance(value, (list, tuple)) and all(isinstance(item, str) and item.strip() for item in value),
           "reference lists must hold non-empty strings")
    rows = sorted({item.strip() for item in value or []})
    _check(pattern is None or all(pattern.match(row) for row in rows), "reference ids are malformed")
    return rows

def load_bundles(path: str | Path | None = None) -> dict[str, Any]:
    """Read and validate the versioned bundle document; bundles come back sorted by id."""
    try:
        raw = json.loads((Path(path) if path is not None else DEFAULT_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RecommendError(f"bundle document unreadable: {type(exc).__name__}") from exc
    return _document(raw)

def _document(raw: Any) -> dict[str, Any]:
    version, rows = (raw.get("version"), raw.get("bundles")) if isinstance(raw, dict) else (None, None)
    _check(isinstance(raw, dict) and raw.get("schema") == SCHEMA and isinstance(version, str) and version.strip()
           and isinstance(rows, list) and rows, f"bundle document must declare schema {SCHEMA}, a version and bundles")
    seen: set[str] = set()
    return {"schema": SCHEMA, "version": version.strip(), "bundles": sorted((_bundle(row, seen) for row in rows), key=lambda row: row["id"])}

def _bundle(row: Any, seen: set[str]) -> dict[str, Any]:
    _check(isinstance(row, dict) and all(key in row for key in BUNDLE_KEYS), f"bundle needs keys {list(BUNDLE_KEYS)}")
    identifier, label, mode, notes = row["id"], row["label"], row["mode"], row["notes"]
    _check(isinstance(identifier, str) and BUNDLE_ID.match(identifier) and identifier not in seen, "bundle id is invalid or duplicated")
    seen.add(identifier)
    labels = {lang: label.get(lang) for lang in ("en", "zh-Hant")} if isinstance(label, dict) else {}
    _check(len(labels) == 2 and all(isinstance(value, str) and value.strip() for value in labels.values())
           and mode in MODES and isinstance(notes, str) and notes.strip(), "bundle label, mode or notes is invalid")
    uses, entries = _caps(row["uses_capabilities"]), row["plugins"]; _check(uses and isinstance(entries, list), "bundle needs uses_capabilities and plugins")
    plugins, missing = [], []
    for entry in entries:
        _check(isinstance(entry, dict), "bundle plugin entry must be an object")
        if entry.get("missing") is True:
            capability = entry.get("capability")
            _check(isinstance(capability, str) and CAPABILITY.match(capability) and capability in uses, "bundle missing capability is invalid or unused")
            missing.append(capability)
        else:
            plugin = entry.get("plugin")
            _check(isinstance(plugin, str) and PLUGIN_ID.match(plugin), "bundle plugin id is invalid")
            plugins.append({"plugin": plugin, "provides": _caps(entry.get("provides"))})
    missing += [capability for capability in row.get("missing") or [] if isinstance(capability, str) and CAPABILITY.match(capability)]
    _check(plugins or missing, "bundle needs a plugin or missing capability reference")
    return {"id": identifier, "label": {lang: labels[lang].strip() for lang in labels}, "mode": mode,
            "plugins": sorted(plugins, key=lambda item: item["plugin"]), "missing": sorted(set(missing)), "uses_capabilities": uses, "notes": notes.strip()}

def _intent(intent: Any) -> dict[str, Any]:
    _check(isinstance(intent, dict), "intent must be an object")
    mode, quality, assistant = intent.get("mode"), intent.get("quality", "standard"), intent.get("assistant", False)
    _check(mode in MODES and quality in QUALITIES and isinstance(assistant, bool), "intent mode, quality or assistant is invalid")
    needs, extra = _caps(intent.get("needs"), None), _caps(intent.get("extra"), None)
    _check(all(BUNDLE_ID.match(word) or CAPABILITY.match(word) for word in needs + extra), "intent reference is not a bundle or capability id")
    return {"mode": mode, "quality": quality, "assistant": assistant, "needs": sorted(set(needs)), "extra": sorted(set(extra))}

def _settings(policy: Any) -> dict[str, Any]:
    settings = {"license_allowlist": set(LICENSE_ALLOWLIST), "trusted_source_kinds": set(TRUSTED_SOURCE_KINDS),
                "quality_floors": dict(QUALITY_FLOORS), "paid_api_authorized": False}
    if policy is None:
        return settings
    _check(isinstance(policy, dict), "policy must be an object")
    settings.update({key: set(_caps(policy[key], None)) for key in ("license_allowlist", "trusted_source_kinds") if policy.get(key) is not None})
    floors = policy.get("quality_floors") or {}
    _check(isinstance(floors, dict) and all(key in QUALITIES for key in floors), "policy.quality_floors is invalid")
    settings["quality_floors"].update({key: _num(value) for key, value in floors.items()})
    return {**settings, "paid_api_authorized": policy.get("paid_api_authorized") is True}

def _vram(hardware: Any) -> float | None:
    _check(hardware is None or isinstance(hardware, dict), "hardware must be an object")
    return _num((hardware or {}).get("vram_gib"))

def _providers(raw: Any) -> dict[str, bool]:
    table = raw.get("providers", raw) if isinstance(raw, dict) else raw
    _check(table is None or isinstance(table, dict), "providers must be an object or a provider mapping")
    return {name.strip(): (value.get("authorized") is True or (value.get("enabled") is True and bool(value.get("key_configured") or value.get("has_key")))) if isinstance(value, dict) else value is True for name, value in (table or {}).items() if isinstance(name, str) and name.strip()}

def _hardware(value: Any) -> dict[str, float]:
    vram = _num(value.get("vram_gib")) if isinstance(value, dict) else None
    return {"vram_gib": vram} if vram else {}

def _installed(raw: Any) -> dict[str, dict[str, Any]]:
    pairs = (list(raw.items()) if isinstance(raw, dict) else [(None, row) for row in raw] if isinstance(raw, (list, tuple)) else [] if raw is None else None)
    _check(pairs is not None, "installed must be a list or a mapping")
    rows: dict[str, dict[str, Any]] = {}
    for key, row in pairs:
        row = {"version": row} if isinstance(row, str) else row
        _check(isinstance(row, dict) and row.get("enabled") is not False, "installed row must be a version or an enabled object")
        plugin = row.get("plugin") or row.get("id") or key
        _check(isinstance(plugin, str) and PLUGIN_ID.match(plugin) and plugin not in rows, f"installed plugin id is invalid or duplicated: {plugin!r}")
        rows[plugin] = {"version": row.get("version") if isinstance(row.get("version"), str) else None, "provides": _caps(row.get("provides") or row.get("capabilities")), "license": row.get("license") if isinstance(row.get("license"), str) else None, "requires": _hardware(row.get("requires"))}
    return rows

def _version_key(value: Any) -> tuple:
    return tuple((0, int(match.group(1)), "") if (match := re.match(r"(\d+)", chunk)) else (1, 0, chunk) for chunk in re.split(r"[.\-_+]", value if isinstance(value, str) else ""))

def _merge(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(rows, key=lambda row: _version_key(row["version"]), reverse=True)
    merged = dict(ordered[0])
    merged["provides"] = sorted({capability for row in ordered for capability in row["provides"]})
    merged["requires"] = _hardware({"vram_gib": max(row["requires"].get("vram_gib", 0.0) for row in ordered)})
    for field in ("compatible", "quality", "size_gib", "license", "version", "source_kind", "provider"):
        merged[field] = merged[field] if merged.get(field) is not None else next((row[field] for row in ordered if row.get(field) is not None), None)
    merged["reasons"] = next((row["reasons"] for row in ordered if row["reasons"]), [])
    merged["deps"] = sorted({dep for row in ordered for dep in row.get("deps") or []})
    merged["cloud"], merged["paid_api"], merged["deploy"] = (any(row[flag] for row in ordered) for flag in ("cloud", "paid_api", "deploy"))
    return merged

def _index(index_entries: Any) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in index_entries or []:
        _check(isinstance(entry, dict), "index entry must be an object")
        plugin = entry.get("plugin", entry.get("id"))
        _check(isinstance(plugin, str) and PLUGIN_ID.match(plugin), "index entry needs a valid plugin id")
        compat = entry.get("compat") if isinstance(entry.get("compat"), dict) else {}
        compatible = entry.get("compatible", compat.get("ok"))
        _check(compatible is None or isinstance(compatible, bool), "index compatible must be a boolean")
        source, quality = entry.get("source"), entry.get("quality")
        kind = source.get("kind") if isinstance(source, dict) else source if isinstance(source, str) else None
        grouped.setdefault(plugin, []).append({
            "version": entry.get("version") if isinstance(entry.get("version"), str) else None, "compatible": compatible,
            "provides": _caps(entry.get("provides") or entry.get("capabilities")), "license": entry.get("license") if isinstance(entry.get("license"), str) else None,
            "size_gib": _num(entry.get("size_gib")), "requires": _hardware(entry.get("requires")), "reasons": [str(reason) for reason in compat.get("reasons") or []],
            "quality": QUALITY_FLOORS[quality] if isinstance(quality, str) and quality in QUALITY_FLOORS else _num(quality),
            "cloud": bool(entry.get("cloud")), "paid_api": bool(entry.get("paid_api")), "source_kind": kind if isinstance(kind, str) else None,
            "provider": entry.get("provider") if isinstance(entry.get("provider"), str) else None,
            "deps": sorted(str(dep.get("id") if isinstance(dep, dict) else dep)
                           for dep in entry.get("deps") or []
                           if isinstance(dep.get("id") if isinstance(dep, dict) else dep, str)),
            "deploy": bool(entry.get("deploy")) or bool(entry.get("deps")) or entry.get("kind") == "model-pack"})
    return {plugin: _merge(rows) for plugin, rows in grouped.items()}

def _meta(row: Any) -> tuple[float, float | None]:
    hardware = row.get("hardware") if isinstance(row.get("hardware"), dict) else {}
    install = row.get("install") if isinstance(row.get("install"), dict) else {}
    return _num(hardware.get("vram_gib")) or 0.0, _num(install.get("size_gib"))

def _candidates(bundles: dict[str, dict[str, Any]], installed: dict[str, dict[str, Any]],
                index: dict[str, dict[str, Any]], catalog: dict[str, tuple[float, float | None]],
                needed: set[str]) -> dict[str, dict[str, Any]]:
    pool: dict[str, dict[str, Any]] = {}
    for plugin, row in installed.items():
        pool.setdefault(plugin, {"provides": set(), "bundles": set(), "installed": row})["provides"].update(row["provides"])
    for plugin, row in index.items():
        slot = pool.setdefault(plugin, {"provides": set(), "bundles": set()})
        slot.update(index=row); slot["provides"].update(row["provides"])
    for identifier in sorted(bundles):
        for entry in bundles[identifier]["plugins"]:
            slot = pool.setdefault(entry["plugin"], {"provides": set(), "bundles": set()})
            slot["provides"].update(entry["provides"]); slot["bundles"].add(identifier)
    candidates: dict[str, dict[str, Any]] = {}
    for plugin in sorted(pool):
        provides, covers = sorted(pool[plugin]["provides"]), pool[plugin]["provides"] & needed
        if not covers:
            continue
        installed_row, index_row = pool[plugin].get("installed"), pool[plugin].get("index") or {}
        reference = [catalog[capability] for capability in provides if capability in catalog]
        sizes = [size for size in [index_row.get("size_gib")] + [size for _, size in reference] if size is not None]
        requirement = max([index_row.get("requires", {}).get("vram_gib", 0.0)] + [vram for vram, _ in reference])
        candidates[plugin] = {
            "plugin": plugin, "installed": installed_row, "covers": covers, "provides": provides, "bundles": pool[plugin]["bundles"],
            "compatible": index_row.get("compatible"), "reasons": index_row.get("reasons") or [], "quality": index_row.get("quality"),
            "version": (installed_row or {}).get("version") or index_row.get("version"), "license": (installed_row or {}).get("license") or index_row.get("license"),
            "source_kind": index_row.get("source_kind"), "provider": index_row.get("provider"), "paid_api": bool(index_row.get("paid_api")),
            "deps": list(index_row.get("deps") or []),
            "cloud": bool(index_row.get("cloud")) or bool(index_row.get("provider")) or any(cap.startswith("cloud.") for cap in provides),
            "deploy": bool(index_row.get("deploy")), "requires": _hardware({"vram_gib": requirement}),
            "size_gib": index_row.get("size_gib") if index_row.get("size_gib") is not None else (max(sizes) if sizes else None)}
    return candidates

def _assess(row: dict[str, Any], request: dict[str, Any], vram: float | None,
            providers: dict[str, bool], settings: dict[str, Any]) -> dict[str, Any]:
    installed, reasons, warnings = row["installed"] is not None, [], []
    status = "installed" if installed else ("deploy" if row["deploy"] else "install")
    hardware_ok: bool | None = True
    requirement = row["requires"].get("vram_gib", 0.0)
    if requirement and vram is None:
        hardware_ok = None; warnings.append(f"hardware requirement not verified (needs {requirement:g} GiB VRAM)")
    elif requirement and vram + 1e-9 < requirement:
        hardware_ok = False
        reasons.append(f"hardware requirement not met (needs {requirement:g} GiB VRAM)")
    reasons.extend(_retired_reasons(row["plugin"], row["provides"], row.get("deps")))
    if request["mode"] == "local" and row["cloud"]:
        reasons.append(CLOUD)
    if not installed:
        if row["license"] is None:
            warnings.append(NO_LICENSE); status = "unknown"
        elif row["license"] not in settings["license_allowlist"]:
            reasons.append(LICENSE)
        if row["source_kind"] is not None and row["source_kind"] not in settings["trusted_source_kinds"]:
            reasons.append(SOURCE)
        if row["compatible"] is None:
            warnings.append(NO_COMPAT); status = "unknown"
        elif row["compatible"] is False:
            reasons.append("incompatible: " + ("; ".join(row["reasons"]) or "current core or platform"))
        if row["quality"] is None:
            warnings.append(NO_QUALITY); status = "unknown"
        elif row["quality"] + 1e-9 < settings["quality_floors"][request["quality"]]:
            reasons.append("quality below requested floor")
    authorized = providers.get(row["provider"]) if row["provider"] else any(providers.values())
    if row["cloud"] and not authorized:
        warnings.append(CLOUD)
    if row["paid_api"] and not settings["paid_api_authorized"]:
        warnings.append(PAID)
    return {"reasons": reasons, "warnings": sorted(set(warnings)), "status": status, "hardware_ok": hardware_ok,
            "download_gib": 0.0 if installed else float(row["size_gib"] or 0.0)}

def _cover(kept: dict[str, dict[str, Any]], needed: set[str]) -> set[str]:
    selected: set[str] = set()
    uncovered = set(needed)
    for tier in (True, False):
        while True:
            ranked = [(len(row["covers"] & uncovered), plugin) for plugin, row in kept.items() if plugin not in selected and (row["installed"] is not None) == tier and row["covers"] & uncovered]
            if not ranked: break
            chosen = min(ranked, key=lambda item: (-item[0], item[1]))[1]
            selected.add(chosen); uncovered -= kept[chosen]["covers"]
    return selected

def _item(plugin: str, row: dict[str, Any]) -> dict[str, Any]:
    assessment = row["assessment"]
    reasons = [REUSE] if row["installed"] is not None else []
    reasons += [f"provides required capability {capability}" for capability in sorted(row["covers"])]
    reasons += [f"required by selected bundle {bundle}" for bundle in sorted(row["bundles"])]
    reasons += [DOWNLOADS] if assessment["download_gib"] > 0 else []
    return {"plugin": plugin, "version": row["version"], "provides": row["provides"], "status": assessment["status"],
            "hardware_ok": assessment["hardware_ok"], "reuse": row["installed"] is not None,
            "download_gib": round(assessment["download_gib"], 6), "requires": row["requires"],
            "reasons": reasons, "warnings": assessment["warnings"]}

def estimate_download_gib(items: Any, index_entries: Any = None) -> float:
    """Sum only downloads a fresh install still needs; installed/reused items cost nothing."""
    sizes = {plugin: row["size_gib"] for plugin, row in _index(index_entries).items()}
    total = 0.0
    for item in items or []:
        if not isinstance(item, dict) or item.get("reuse") or item.get("status") == "installed": continue
        size = sizes.get(item.get("plugin"), item.get("download_gib"))
        total += float(size) if isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0 else 0.0
    return round(total, 6)

def recommend(intent: Any, *, hardware: Any = None, installed: Any = None, catalog: Any = None,
              index_entries: Any = None, providers: Any = None, bundles: Any = None,
              policy: Any = None) -> dict[str, Any]:
    """Return the minimal sufficient plugin set for one intent; never installs or writes."""
    raw = load_bundles() if bundles is None else bundles if isinstance(bundles, dict) and "schema" in bundles else {"schema": SCHEMA, "version": "inline", "bundles": bundles}
    request, by_id = _intent(intent), {row["id"]: row for row in _document(raw)["bundles"]}
    vram, provider_state, settings = _vram(hardware), _providers(providers), _settings(policy)
    installed_rows, index_rows = _installed(installed), _index(index_entries)
    catalog_rows = {row["id"]: _meta(row) for row in catalog or [] if isinstance(row, dict) and isinstance(row.get("id"), str)}
    chosen = {need: by_id[need] for need in request["needs"] if need in by_id}
    direct = set(request["extra"]) | {need for need in request["needs"] if need not in by_id}
    _check(all(CAPABILITY.match(need) for need in direct), "intent references an unknown bundle or capability")
    automatic = ("cloud-assistant" if request["mode"] == "cloud" else "local-assistant") if request["assistant"] else None
    if automatic in by_id:
        chosen[automatic] = by_id[automatic]
    elif automatic:
        direct.add("assistant.cloud_llm" if request["mode"] == "cloud" else "assistant.local_llm")
    _check(chosen or direct, "intent needs at least one bundle, capability or assistant")
    needed: dict[str, set[str]] = {}
    for identifier, bundle in chosen.items():
        for capability in [cap for entry in bundle["plugins"] for cap in entry["provides"]] + bundle["missing"]:
            needed.setdefault(capability, set()).add(identifier)
    for capability in direct:
        needed.setdefault(capability, set())
    candidates = _candidates(chosen, installed_rows, index_rows, catalog_rows, set(needed))
    kept, excluded = {}, []
    for plugin in sorted(candidates):
        assessment = _assess(candidates[plugin], request, vram, provider_state, settings)
        if assessment["reasons"]:
            excluded.append({"plugin": plugin, "reasons": assessment["reasons"]})
        else:
            kept[plugin] = {**candidates[plugin], "assessment": assessment}
    selected = _cover(kept, needed)
    covered = {capability for plugin in selected for capability in kept[plugin]["covers"]}; excluded_caps = {capability for row in excluded for capability in candidates[row["plugin"]]["covers"]}
    gaps = []
    for capability in sorted(needed):
        if capability not in covered:
            retired_reason = capability_catalog.retirement_reason(capability)
            reason = (retired_reason if retired_reason else
                      "all candidate plugins excluded" if capability in excluded_caps else
                      "catalog capability has no installable plugin" if capability in catalog_rows else
                      "no plugin provides the capability")
            gaps.append({"capability": capability, "reason": reason, "bundles": sorted(needed[capability])})
    items = [_item(plugin, kept[plugin]) for plugin in sorted(selected)]
    return {"bundles": sorted(chosen), "items": items, "gaps": gaps,
            "totals": {"download_gib": estimate_download_gib(items, index_entries), "items": len(items)},
            "excluded": sorted(excluded, key=lambda row: row["plugin"])}
