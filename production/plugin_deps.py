"""Deterministic dependency planner for zero-touch plugin deployment.

Offline and random-free: it reads the manifest, installed versions, the shared resource
index and the local plugin cache and returns an ordered JSON-safe plan; it never
downloads, installs, calls the network or a model. Deps kinds: plugin {id, version?},
python {name, version?}, engine {id, version?, platform?}, model {id, revision?,
sha256?, size_gib?, source?}, asset {id, format?, sha256?, size_gib?}, cloud {provider,
model?}; plain strings and {"id": ...} mean plugin deps, "requires" lists ordering ids
(cycles rejected) and "optional" skips a platform mismatch. Sources: installed copy or
resource index match = local reuse, then plugin-cache, then trusted remote (sha256 pinned).
"""

import platform as _py
from pathlib import Path
import re

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

SCHEMA = "ls5-plugin-deps/1"
KINDS = ("plugin", "python", "engine", "model", "asset", "cloud")
PRIORITY = {kind: index for index, kind in enumerate(KINDS)}
REQUIRED = {"plugin": "id", "python": "name", "engine": "id", "model": "id", "asset": "id", "cloud": "provider"}
HEX64 = re.compile(r"[0-9a-fA-F]{64}")
SOURCE_TYPES = ("local", "hf", "url")


class PlanError(ValueError):
    """Manifest, context or plan rejection."""


def _spec(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PlanError("version must be a specifier string")
    for candidate in (value, f"=={value}"):
        try:
            SpecifierSet(candidate)
            return candidate
        except InvalidSpecifier:
            continue
    raise PlanError(f"invalid version specifier: {value!r}")


def _satisfies(spec, value):
    try:
        return spec is None or SpecifierSet(spec).contains(str(value), prereleases=True)
    except InvalidVersion:
        return False


def _index_reuse(item, entries):
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_id, size, digest = entry.get("id") or entry.get("name"), entry.get("size"), entry.get("sha256")
        digest = digest.lower() if isinstance(digest, str) and HEX64.fullmatch(digest) else None
        if (entry_id is not None and str(entry_id) != item["id"]) or (item["sha256"] and digest and item["sha256"] != digest):
            continue
        need = item["size_gib"] * 2 ** 30 if item["size_gib"] is not None else None
        if need is not None and (not isinstance(size, (int, float)) or isinstance(size, bool) or abs(size - need) > max(2 ** 20, need * 0.02)):
            continue
        if entry_id is not None or (item["sha256"] and digest) or need is not None:
            return str(entry["path"]) if isinstance(entry.get("path"), str) else ""
    return None


def _parse(manifest):
    deps = manifest.get("deps") or []
    if not isinstance(deps, list):
        raise PlanError("manifest deps must be a list")
    items = []
    for raw in deps:
        raw = {"id": raw} if isinstance(raw, str) else raw
        if not isinstance(raw, dict):
            raise PlanError("dependency must be a string or an object")
        kind = raw.get("kind", "plugin")
        if kind not in KINDS:
            raise PlanError(f"unknown dependency kind: {kind!r}")
        item_id = raw.get(REQUIRED[kind])
        if not isinstance(item_id, str) or not item_id.strip():
            raise PlanError(f"{kind} dependency needs {REQUIRED[kind]}")
        item_id = canonicalize_name(item_id) if kind == "python" else item_id.strip()
        if kind == "cloud" and raw.get("model"):
            item_id = f"{item_id}/{raw['model']}"
        source = raw.get("source")
        if source is not None and (not isinstance(source, dict) or source.get("type") not in SOURCE_TYPES or not isinstance(source.get("ref"), str) or not source["ref"].strip()):
            raise PlanError(f"source must be one of {SOURCE_TYPES} with a ref string")
        requires = raw.get("requires") or []
        if not isinstance(requires, list) or not all(isinstance(entry, str) for entry in requires):
            raise PlanError("requires must be a list of ids")
        sha, size = raw.get("sha256"), raw.get("size_gib")
        if sha is not None and (not isinstance(sha, str) or not HEX64.fullmatch(sha)):
            raise PlanError("sha256 must be 64 hex characters")
        if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float)) or size < 0):
            raise PlanError("size_gib must be a non-negative number")
        items.append({"kind": kind, "id": item_id, "version": _spec(raw.get("version")), "sha256": sha.lower() if sha else None, "size_gib": float(size) if size is not None else None,
                      "revision": raw.get("revision"), "format": raw.get("format"), "source": source, "platform": raw.get("platform"),
                      "requires": list(dict.fromkeys(requires)), "optional": bool(raw.get("optional", False))})
    return items


def _merge(items):
    merged, conflicts = {}, []
    for item in items:
        key = (item["kind"], item["id"])
        first = merged.get(key)
        if first is None:
            merged[key] = item
            continue
        pins = [entry.version for spec in (first["version"], item["version"]) for entry in SpecifierSet(spec or "") if entry.operator == "==" and "*" not in entry.version]
        reason = next((f"{field} mismatch" for field in ("sha256", "revision") if first[field] and item[field] and first[field] != item[field]), None)
        if reason is None and not all(_satisfies(first["version"], pin) and _satisfies(item["version"], pin) for pin in pins):
            reason = "incompatible version specifiers"
        if reason:
            conflicts.append({"kind": item["kind"], "id": item["id"], "reason": reason})
            continue
        first["requires"] += [target for target in item["requires"] if target not in first["requires"]]
        first.update({field: first[field] or item[field] for field in ("version", "sha256", "revision", "source", "size_gib")})
    return list(merged.values()), conflicts


def _toposort(nodes):
    pending = {(node["kind"], node["id"]): node for node in nodes}
    got = []
    while pending:
        ready = sorted((key for key, node in pending.items() if not node["needs"] & pending.keys()), key=lambda key: (PRIORITY[key[0]], key[1]))
        if not ready:
            break
        got += [pending.pop(key) for key in ready]
    cyclic = [f"{kind}:{ident}" for kind, ident in sorted(pending, key=lambda key: (PRIORITY[key[0]], key[1]))]
    return got, cyclic


def _resolve(node, context):
    kind, item_id = node["kind"], node["id"]
    if kind == "cloud":
        return {"source": "cloud", "reuse": False, "path": None}, None, None
    installed, target = context["installed"], canonicalize_name(item_id) if kind == "python" else item_id
    current = next((str(version) for name, version in installed.items() if (canonicalize_name(str(name)) if kind == "python" else str(name)) == target), None)
    if current is not None and _satisfies(node["version"], current):
        return {"source": "local", "reuse": True, "path": None}, None, None
    if kind in ("engine", "model", "asset"):
        path = _index_reuse(node, context["resource_index"])
        if path is not None:
            return {"source": "local", "reuse": True, "path": path or None}, None, None
    safe = re.sub(r"[^A-Za-z0-9._@-]+", "_", item_id)
    names = [name for base in ([node["sha256"]] if node["sha256"] else []) + [safe] for name in (base, base + ".zip")]
    cached = next((str(context["cache_dir"] / name) for name in names if context["cache_dir"] is not None and (context["cache_dir"] / name).exists()), None)
    origin, source, ref, url = node["source"], "cache", None, None
    if not cached:
        if kind in ("python", "engine", "plugin"):
            source, ref = "registry", (f"pypi:{item_id}{node['version'] or ''}" if kind == "python" else f"{kind}:{item_id}@{node['version'] or '*'}")
        elif origin and origin["type"] in ("hf", "url"):
            source, ref = "remote", origin["ref"]
            url = f"https://huggingface.co/{ref}" if origin["type"] == "hf" else ref
        elif origin:
            source, ref = "local", origin["ref"]
        else:
            suffix = (f"@{node['revision']}" if node["revision"] else "") + (f".{node['format']}" if node["format"] else "")
            source, ref = "registry", f"{kind}:{item_id}{suffix}"
    entry = {"kind": kind, "id": item_id, "source": source, "ref": ref, "url": url, "sha256": node["sha256"], "size_gib": node["size_gib"], "cache": cached}
    note = {"kind": kind, "id": item_id, "reason": "remote download needs a pinned sha256"} if source == "remote" and not node["sha256"] else None
    return {"source": source, "reuse": False, "path": cached}, entry, note


def plan_deployment(manifest, *, context=None):
    """Build the deterministic install plan for one plugin manifest (offline)."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("id"), str) or not manifest["id"].strip():
        raise PlanError("manifest must be an object with a string id")
    plugin_id, context = manifest["id"], dict(context or {})
    installed, entries = context.get("installed") or {}, context.get("resource_index") or []
    if not isinstance(installed, dict) or not isinstance(entries, list):
        raise PlanError("context.installed must be an object and resource_index a list")
    raw = context.get("platform") or {}
    platform = {"os": str(raw.get("os") or _py.system()).lower(), "arch": str(raw.get("arch") or _py.machine()).lower()}
    context.update(installed=installed, resource_index=entries, cache_dir=Path(context["cache_dir"]) if context.get("cache_dir") else None)
    items, conflicts = _merge(_parse(manifest))
    skipped, blockers, kept = [], [], []
    for item in items:
        required = item["platform"]
        if not required:
            matches = True
        elif not isinstance(required, dict):
            raise PlanError("platform must be an object with os/arch lists")
        else:
            matches = all(not required.get(field) or any(str(entry).lower() == platform[field] for entry in required[field]) for field in ("os", "arch"))
        if item["kind"] == "plugin" and item["id"] == plugin_id:
            blockers.append({"kind": "plugin", "id": plugin_id, "reason": "plugin cannot depend on itself"})
        elif matches:
            kept.append(item)
        else:
            (skipped if item["optional"] else blockers).append({"kind": item["kind"], "id": item["id"], "reason": f"platform mismatch: needs {required} on {platform}"})
    nodes = [{**item, "needs": set()} for item in kept]
    by_id = {node["id"]: node for node in nodes}
    for node in nodes:
        node["needs"] = {(by_id[target]["kind"], target) for target in node["requires"] if target in by_id}
        blockers += [{"kind": node["kind"], "id": node["id"], "reason": f"unknown requirement: {target}"} for target in node["requires"] if target not in by_id]
    ordered, cyclic = _toposort(nodes)
    blockers += [{"kind": "graph", "id": ",".join(cyclic), "reason": "dependency cycle"}] if cyclic else []
    plan = {"schema": SCHEMA, "manifest": {"id": plugin_id, "version": manifest.get("version")}, "platform": platform,
            "hardware": context.get("hardware") if isinstance(context.get("hardware"), dict) else {}, "steps": [], "downloads": [], "skipped": skipped, "blockers": blockers,
            "conflicts": conflicts, "ok": False, "totals": {"download_gib": 0.0, "total_gib": 0.0, "counts": dict.fromkeys(KINDS, 0), "reused": 0, "downloads": 0}}
    for node in ordered:
        resolved, download, note = _resolve(node, context)
        plan["steps"].append({"kind": node["kind"], "id": node["id"], "version": node["version"], "reuse": resolved["reuse"],
                              "source": resolved["source"], "size_gib": node["size_gib"], "requires": node["requires"], "path": resolved["path"]})
        if download:
            plan["downloads"].append(download)
        if note:
            blockers.append(note)
    plan["totals"] = {"download_gib": round(sum(float(download["size_gib"] or 0.0) for download in plan["downloads"]), 6),
                      "total_gib": round(sum(float(step["size_gib"] or 0.0) for step in plan["steps"]), 6),
                      "counts": {kind: sum(1 for step in plan["steps"] if step["kind"] == kind) for kind in KINDS},
                      "reused": sum(1 for step in plan["steps"] if step["reuse"]), "downloads": len(plan["downloads"])}
    plan["ok"] = not plan["blockers"] and not plan["conflicts"]
    return plan


def validate_plan(plan):
    """Reject plans that are not safe to install; return the plan when valid."""
    if not isinstance(plan, dict):
        raise PlanError("plan must be an object")
    steps, downloads = plan.get("steps"), plan.get("downloads")
    if not isinstance(steps, list) or not isinstance(downloads, list):
        raise PlanError("plan needs steps and downloads lists")
    problems, seen = [], {}
    for entry in downloads:
        if not isinstance(entry, dict):
            raise PlanError("download entry must be an object")
        key = (entry.get("kind"), entry.get("id"))
        if entry.get("source") == "remote" and (not isinstance(entry.get("sha256"), str) or not HEX64.fullmatch(entry["sha256"])):
            problems.append(f"remote item {key[0]}/{key[1]} needs a pinned sha256")
        elif entry.get("source") not in ("remote", "cache", "local", "registry"):
            problems.append(f"download {key[0]}/{key[1]} has no usable source")
        if key in seen and seen[key] != entry.get("sha256"):
            problems.append(f"conflicting duplicate ids: {key[0]}/{key[1]}")
        seen[key] = entry.get("sha256")
    valid = [step for step in steps if isinstance(step, dict)]
    if len({(step.get("kind"), step.get("id")) for step in valid}) != len(valid):
        problems.append("duplicate step ids")
    problems += [f"dependency conflict: {item.get('kind')}/{item.get('id')} ({item.get('reason')})" for item in plan.get("conflicts") or []]
    problems += [f"blocked {item.get('kind')}/{item.get('id')}: {item.get('reason')}" for item in plan.get("blockers") or []]
    nodes = {step["id"]: {"kind": step["kind"], "id": step["id"], "needs": set()} for step in valid
             if step.get("kind") in PRIORITY and isinstance(step.get("id"), str)}
    for step in valid:
        if step.get("id") in nodes:
            nodes[step["id"]]["needs"] = {(nodes[target]["kind"], target) for target in step.get("requires") or [] if target in nodes}
    cyclic = _toposort(list(nodes.values()))[1]
    if cyclic:
        problems.append("dependency cycle: " + " -> ".join(cyclic))
    free = (plan.get("hardware") or {}).get("disk_free_gib")
    need = sum(float(entry.get("size_gib") or 0.0) for entry in downloads if isinstance(entry, dict))
    if isinstance(free, (int, float)) and not isinstance(free, bool) and need > float(free):
        problems.append(f"download needs {need:.3f} GiB but only {float(free):.3f} GiB of disk is free")
    if problems:
        raise PlanError("; ".join(problems))
    return plan
