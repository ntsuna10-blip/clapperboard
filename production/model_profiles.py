"""Multi-tier model profiles: feature records, deterministic selection, redundancy and reuse.

Several tiers (size/quant) of one function may coexist: a profile records one tier's cost
and features and adequacy is decided from recorded features only. Nothing here loads or
downloads a model, deletes a tier, calls the network or asks an LLM; every function is
pure, stdlib-only, deterministic and returns new containers.

Schema of a feature record (unknown keys are ignored): required id, kind (llm|image|video|
audio|asr|3d|repair) and license; optional sha256 (64 lowercase hex), arch "", params_b/
moe_active_b/disk_gib/vram_gib/ram_gib/load_s/speed/success_rate/quality 0.0, quant "",
ctx/tokens_per_task 0, backends ["cpu"] (cpu|cuda|vulkan|cloud), locked False, supports []
(capability ids). quality/success_rate are measured, so an unmeasured tier is 0.0 and can
never clear a positive quality floor. See validate_profile, select_model, find_redundant
and plan_model_reuse for the four public contracts.
"""
from __future__ import annotations

import copy
import math

KINDS = ("llm", "image", "video", "audio", "asr", "3d", "repair")
BACKENDS = ("cpu", "cuda", "vulkan", "cloud")
COMPLEXITIES = ("simple", "standard", "hard")
QUALITY_FLOOR = {"simple": 0.5, "standard": 0.7, "hard": 0.9}
WEIGHTS = {"quality": 1.0, "success": 1.0, "cost": 0.5, "load": 0.2}
QUALITY_EPSILON = SUCCESS_EPSILON = ADVANTAGE_EPSILON = 0.03
FLOATS = ("params_b", "moe_active_b", "disk_gib", "vram_gib", "ram_gib", "load_s", "speed")
UNITS = ("success_rate", "quality")
_HEX = frozenset("0123456789abcdef")
class ProfileError(ValueError):
    """Invalid feature record; the message names the offending field."""
def _number(source, field, default=0.0, limit=None, error=ProfileError):
    value = source.get(field, default)
    number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else -1.0
    if not math.isfinite(number) or number < 0:
        raise error(f"{field} must be a finite non-negative number")
    if limit is not None and number > limit:
        raise error(f"{field} must be within 0..{limit:g}")
    return round(number, 6)
def _count(source, field):
    value = source.get(field, 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProfileError(f"{field} must be a non-negative integer")
    return value
def _text(source, field):
    value = source.get(field, "")
    if not isinstance(value, str):
        raise ProfileError(f"{field} must be a string")
    return value.strip()
def validate_profile(profile):
    """Return the normalised record; unknown keys are ignored and bad values raise ProfileError."""
    if not isinstance(profile, dict):
        raise ProfileError("profile must be a dict")
    record = {"id": _text(profile, "id"), "license": _text(profile, "license")}
    if not record["id"] or not record["license"]:
        raise ProfileError("id and license are required")
    record["kind"] = _text(profile, "kind").lower()
    if record["kind"] not in KINDS:
        raise ProfileError(f"kind must be one of {list(KINDS)}")
    record["sha256"] = digest = profile.get("sha256")
    if digest is not None and not (isinstance(digest, str) and len(digest) == 64 and set(digest) <= _HEX):
        raise ProfileError("sha256 must be 64 lowercase hex characters")
    record["locked"] = locked = profile.get("locked", False)
    if not isinstance(locked, bool):
        raise ProfileError("locked must be a boolean")
    backends = profile.get("backends", ["cpu"])
    if isinstance(backends, str) or not isinstance(backends, (list, tuple)) or any(
            not isinstance(item, str) or item.strip().lower() not in BACKENDS for item in backends):
        raise ProfileError(f"backends must be a list within {list(BACKENDS)}")
    supported = profile.get("supports", [])
    if isinstance(supported, str) or not isinstance(supported, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip() for item in supported):
        raise ProfileError("supports must be a list of non-empty capability ids")
    record.update({"backends": sorted({item.strip().lower() for item in backends}),
                   "supports": sorted({item.strip() for item in supported}),
                   "arch": _text(profile, "arch"), "quant": _text(profile, "quant"),
                   "ctx": _count(profile, "ctx"), "tokens_per_task": _count(profile, "tokens_per_task")})
    for field in FLOATS:
        record[field] = _number(profile, field)
    for field in UNITS:
        record[field] = _number(profile, field, limit=1.0)
    return record
def _settings(policy):
    source = policy if isinstance(policy, dict) else {}
    floors = source.get("quality_floor") if isinstance(source.get("quality_floor"), dict) else {}
    weights = source.get("weights") if isinstance(source.get("weights"), dict) else {}
    allowed = source.get("allowed_licenses")
    if allowed is not None and (isinstance(allowed, str) or not isinstance(allowed, (list, tuple, set))):
        raise ValueError("allowed_licenses must be a list of license ids")
    return {"quality_floor": {tier: _number(floors, tier, QUALITY_FLOOR[tier], error=ValueError) for tier in COMPLEXITIES},
            "weights": {name: _number(weights, name, default, error=ValueError) for name, default in WEIGHTS.items()},
            "allowed_licenses": {str(item).strip() for item in allowed} if allowed is not None else None,
            "respect_locks": source.get("respect_locks") is True,
            "quality_epsilon": _number(source, "quality_epsilon", QUALITY_EPSILON, error=ValueError),
            "advantage_epsilon": _number(source, "advantage_epsilon", ADVANTAGE_EPSILON, error=ValueError)}
def _loaded(task):
    """Ids already resident: task.context.loaded or task.loaded."""
    context = task.get("context")
    values = task.get("loaded") if isinstance(task.get("loaded"), (list, tuple, set)) else (
        context.get("loaded") if isinstance(context, dict) else None)
    return {item.strip() for item in values if isinstance(item, str) and item.strip()} if isinstance(values, (list, tuple, set)) else set()
def _hardware(hardware):
    source = hardware if isinstance(hardware, dict) else {}
    raw = source.get("backends")
    if isinstance(raw, dict):
        backends = {str(name).strip().lower() for name, enabled in raw.items() if enabled}
    else:
        backends = {item.strip().lower() for item in raw if isinstance(item, str)} if isinstance(raw, (list, tuple, set)) else set()
    capacities = {field: float(source.get(field)) if isinstance(source.get(field), (int, float)) and not isinstance(source.get(field), bool) else None for field in ("vram_gib", "ram_gib", "disk_free_gib", "disk_gib")}
    disk = capacities["disk_free_gib"] if capacities["disk_free_gib"] is not None else capacities["disk_gib"]
    return {"backends": backends, "vram_gib": capacities["vram_gib"], "ram_gib": capacities["ram_gib"], "disk_gib": disk}
def _request(task):
    if not isinstance(task, dict):
        raise ValueError("task must be a dict")
    kind = str(task.get("kind") or "").strip().lower()
    complexity = str(task.get("complexity") or "standard").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"task.kind must be one of {list(KINDS)}")
    if complexity not in COMPLEXITIES:
        raise ValueError(f"task.complexity must be one of {list(COMPLEXITIES)}")
    quality_min = None if task.get("quality_min") is None else _number(task, "quality_min", error=ValueError)
    if quality_min is not None and quality_min > 1.0:
        raise ValueError("task.quality_min must be within 0..1")
    capability = task.get("capability")
    return {"kind": kind, "complexity": complexity, "quality_min": quality_min,
            "capability": str(capability).strip() if capability is not None else "",
            "locked_required": task.get("locked_required") is True}
def _floor(request, settings):
    return request["quality_min"] if request["quality_min"] is not None else settings["quality_floor"][request["complexity"]]
def _blockers(profile, request, hardware, settings, floor):
    """Hard-filter violations for one profile; an empty list means it may be ranked."""
    reasons = []
    if profile["kind"] != request["kind"]:
        reasons.append(f"kind {profile['kind']} is not {request['kind']}")
    if request["capability"] and request["capability"] not in profile["supports"]:
        reasons.append(f"supports {profile['supports']} lacks {request['capability']}")
    if not set(profile["backends"]) & hardware["backends"]:
        reasons.append(f"backends {profile['backends']} unavailable (hardware {sorted(hardware['backends'])})")
    for field, label in (("vram_gib", "vram"), ("ram_gib", "ram"), ("disk_gib", "disk")):
        available = hardware[field]
        if profile[field] > 0 and available is None:
            reasons.append(f"needs {profile[field]:g} GiB {label} but hardware {label} is unknown")
        elif profile[field] > 0 and available + 1e-9 < profile[field]:
            reasons.append(f"needs {profile[field]:g} GiB {label} > available {available:g} GiB")
    if settings["allowed_licenses"] is not None and profile["license"] not in settings["allowed_licenses"]:
        reasons.append(f"license {profile['license']} not in allowed_licenses")
    if profile["quality"] + 1e-9 < floor:
        reasons.append(f"quality {profile['quality']:g} < floor {floor:g}")
    return reasons
def _score(profiles, weights, loaded):
    """id -> (rounded score, normalised cost, normalised load); formula in select_model."""
    max_cost = max((profile["tokens_per_task"] for profile in profiles), default=0)
    max_load = max((profile["load_s"] for profile in profiles), default=0.0)
    scored = {}
    for profile in profiles:
        cost = profile["tokens_per_task"] / max_cost if max_cost else 0.0
        load = 0.0 if profile["id"] in loaded else (profile["load_s"] / max_load if max_load else 0.0)
        score = (weights["quality"] * profile["quality"] + weights["success"] * profile["success_rate"]
                 - weights["cost"] * cost - weights["load"] * load)
        scored[profile["id"]] = (round(score, 6) + 0.0, round(cost, 6), round(load, 6))
    return scored
def select_model(task, candidates, hardware, policy=None):
    """Pick one id deterministically; never returns a tier that breaks a hard filter.

    Hard filters: kind; supports contains task.capability when given; a shared hardware
    backend; recorded vram/ram/disk fit (unknown probe values cannot prove fit);
    policy.allowed_licenses; the complexity quality floor (policy.quality_floor, defaults
    simple 0.5 / standard 0.7 / hard 0.9, overridden by task.quality_min). Locked tiers skip
    ranking only when task.locked_required or policy.respect_locks; an unsatisfiable
    required lock returns model None. A satisfying loaded tier (task.context.loaded or
    task.loaded) is preferred over unloaded ones; otherwise this deterministic
    multi-objective score decides:

        score = w_quality*quality + w_success*success_rate - w_cost*cost - w_load*load

    cost = tokens_per_task / max(tokens_per_task of scored tiers), 0 when all are 0; load =
    load_s / max(load_s of scored tiers), 0 when all are 0 and forced to 0 for a loaded tier
    (no reload cost); weights = policy.weights, defaults {"quality": 1.0, "success": 1.0,
    "cost": 0.5, "load": 0.2}; scores round to 6 decimals; the highest score wins, ties
    broken by id ascending. reasons explains the winner and each skipped tier, scores maps
    each eligible id to its score, skipped lists exclusions.
    """
    request, raw_policy = _request(task), policy if isinstance(policy, dict) else {}
    settings, probe, loaded = _settings(raw_policy), _hardware(hardware), _loaded(task)
    floor = _floor(request, settings)
    skipped, eligible = [], []
    for profile in (validate_profile(item) for item in candidates or []):
        reasons = _blockers(profile, request, probe, settings, floor)
        if reasons:
            skipped.append({"id": profile["id"], "reasons": reasons})
        else:
            eligible.append(profile)
    scored = _score(eligible, settings["weights"], loaded)
    locked = sorted((profile for profile in eligible if profile["locked"]), key=lambda profile: profile["id"])
    winner, reasons = None, []
    if request["locked_required"] and not locked:
        reasons.append("task.locked_required is set but no locked candidate clears the constraints")
    elif locked and (request["locked_required"] or settings["respect_locks"]):
        winner, mode = locked[0], "locked"
    else:
        resident = [profile for profile in eligible if profile["id"] in loaded]
        mode, pool = ("loaded", resident) if resident else ("ranked", eligible)
        winner = min(pool, key=lambda profile: (-scored[profile["id"]][0], profile["id"])) if pool else None
    if winner is None:
        reasons.append("no candidate clears the hard filters and quality floor")
    else:
        score, cost, load = scored[winner["id"]]
        weights = settings["weights"]
        reasons = [f"selected {winner['id']} (score {score:.6f}, mode {mode}): quality {winner['quality']:g}*{weights['quality']:g} + success {winner['success_rate']:g}*{weights['success']:g} - cost {cost:.3f}*{weights['cost']:g} - load {load:.3f}*{weights['load']:g} (tokens_per_task {winner['tokens_per_task']}, load_s {winner['load_s']:g})"]
    reasons += [f"skipped {entry['id']}: {'; '.join(entry['reasons'])}" for entry in skipped]
    scores = dict(sorted({profile["id"]: scored[profile["id"]][0] for profile in eligible}.items()))
    return {"model": winner["id"] if winner else None, "reasons": reasons, "scores": scores, "skipped": skipped}
def _advantage(profile, other, epsilon):
    wins = [f"speed {profile['speed']:g}>{other['speed']:g}"] if profile["speed"] > other["speed"] + epsilon else []
    for field, label in (("vram_gib", "vram"), ("ram_gib", "ram"), ("disk_gib", "disk")):
        if profile[field] < other[field] - epsilon:
            wins.append(f"{label} {profile[field]:g}<{other[field]:g}")
    return wins
def _redundancy_groups(family, quality_epsilon, epsilon):
    ordered = sorted(family, key=lambda profile: (-profile["speed"], profile["vram_gib"], profile["ram_gib"],
                                                  profile["disk_gib"], profile["params_b"], profile["id"]))
    dropped, groups = set(), []
    for keep in ordered:
        if keep["id"] in dropped:
            continue
        drops, reasons = [], []
        for other in ordered:
            if other is keep or other["id"] in dropped:
                continue
            if abs(keep["quality"] - other["quality"]) > quality_epsilon + 1e-9 or abs(keep["success_rate"] - other["success_rate"]) > SUCCESS_EPSILON + 1e-9:
                continue
            if _advantage(other, keep, epsilon):
                continue
            drops.append(other["id"])
            reasons.append(f"drop {other['id']} for {keep['id']}: same kind {keep['kind']} and supports {keep['supports']}, quality {keep['quality']:g} vs {other['quality']:g} and success {keep['success_rate']:g} vs {other['success_rate']:g} within epsilon {quality_epsilon:g}; {other['id']} has no speed/vram/ram/disk advantage over keep (keep advantage: {', '.join(_advantage(keep, other, epsilon)) or 'none'})")
        if drops:
            dropped.update(drops)
            groups.append({"keep": keep["id"], "drop": sorted(drops), "reasons": reasons})
    return groups
def find_redundant(profiles, policy=None):
    """Report removable duplicate tiers; nothing is deleted and locked models are never named.

    identical lists groups sharing one sha256. candidates lists groups sharing kind and
    supports set, quality within policy.quality_epsilon (default 0.03), success_rate within
    0.03, where the dropped tier has no advantage in speed/vram/ram/disk beyond
    policy.advantage_epsilon (default 0.03) over the keep (deterministic first by speed
    descending, then vram/ram/disk/params ascending, then id). Locked tiers are excluded;
    reasons state the measured deltas.
    """
    settings = _settings(policy)
    records = [record for record in (validate_profile(item) for item in profiles or []) if not record["locked"]]
    by_hash = {}
    for record in records:
        if record["sha256"]:
            by_hash.setdefault(record["sha256"], []).append(record["id"])
    identical = sorted(sorted(ids) for ids in by_hash.values() if len(ids) > 1)
    duplicates = {identifier for group in identical for identifier in group}
    families = {}
    for record in records:
        if record["id"] not in duplicates:
            families.setdefault((record["kind"], tuple(record["supports"])), []).append(record)
    candidates = [group for key in sorted(families)
                  for group in _redundancy_groups(families[key], settings["quality_epsilon"], settings["advantage_epsilon"])]
    return {"identical": identical, "candidates": candidates}
def _pick(pool, request, hardware, settings, floor, key):
    """Cheapest adequate record; a locked one is kept first when respect_locks is on."""
    eligible = [profile for profile in pool if not _blockers(profile, request, hardware, settings, floor)]
    locked = [profile for profile in eligible if profile["locked"]]
    return min(locked, key=key) if settings["respect_locks"] and locked else (min(eligible, key=key) if eligible else None)
def _failures(pool, request, hardware, settings, floor):
    if not pool:
        return "no profiles declared"
    notes = [f"{profile['id']} ({'; '.join(reasons)})" for profile in pool for reasons in [_blockers(profile, request, hardware, settings, floor)] if reasons]
    return "; ".join(notes) if notes else "no profile present"
def _pools(installed, policy):
    """Split records into the installed inventory and the download catalog."""
    catalog = next((policy[name] for name in ("catalog", "available", "downloadable") if isinstance(policy.get(name), (list, tuple)) and policy[name]), [])
    if isinstance(installed, dict):
        catalog, installed = installed.get("catalog") or installed.get("available") or catalog, installed.get("installed") or []
    return {name: [validate_profile(row) for row in rows if isinstance(row, dict)]
            for name, rows in (("installed", installed or []), ("catalog", catalog or []))}
def plan_model_reuse(requirements, installed, hardware, policy=None):
    """Plan reuse/download/blocked per requirement; never downloads, mutates or drops a tier.

    requirements: [{"kind", "capability", "quality_min"?, "complexity"?}]. An installed
    tier is reused only when it clears every hard filter and quality floor, ordered by
    tokens_per_task, vram/ram/disk, params, id (smallest adequate tier). Otherwise the
    smallest adequate catalog tier (policy.catalog or installed dict "catalog") is the
    download recommendation. respect_locks keeps a locked adequate tier over cost; blocked
    entries carry concrete reasons for both pools.
    """
    raw_policy = policy if isinstance(policy, dict) else {}
    settings, probe, pools = _settings(raw_policy), _hardware(hardware), _pools(installed, raw_policy)
    reuse, download, blocked = [], [], []
    for requirement in requirements or []:
        request = _request(requirement)
        floor = _floor(request, settings)
        entry = {"requirement": copy.deepcopy(requirement)}
        chosen = _pick(pools["installed"], request, probe, settings, floor,
                       lambda profile: (profile["tokens_per_task"], profile["vram_gib"], profile["ram_gib"], profile["disk_gib"], profile["params_b"], profile["moe_active_b"], profile["id"]))
        if chosen:
            reuse.append({**entry, "model": chosen["id"], "reasons": [f"reuse installed {chosen['id']}: clears floor {floor:g} at lowest cost (tokens_per_task {chosen['tokens_per_task']}, vram/ram/disk {chosen['vram_gib']:g}/{chosen['ram_gib']:g}/{chosen['disk_gib']:g} GiB)"]})
            continue
        chosen = _pick(pools["catalog"], request, probe, settings, floor,
                       lambda profile: (profile["vram_gib"], profile["ram_gib"], profile["disk_gib"], profile["params_b"], profile["moe_active_b"], profile["id"]))
        if chosen:
            download.append({**entry, "model": chosen["id"], "reasons": [f"download {chosen['id']}: no adequate installed tier; smallest adequate catalog tier (vram/ram/disk {chosen['vram_gib']:g}/{chosen['ram_gib']:g}/{chosen['disk_gib']:g} GiB, {chosen['params_b']:g}B)"]})
            continue
        blocked.append({**entry, "reasons": ["installed: " + _failures(pools["installed"], request, probe, settings, floor),
                                             "catalog: " + _failures(pools["catalog"], request, probe, settings, floor)]})
    return {"reuse": reuse, "download": download, "blocked": blocked}