"""Plugin effect ledger: installed -> loaded -> invoked -> effective, with evidence.

P3 (2026-11-30) leaves one additive evidence shape, ls5-plugin-effectiveness-v1, that a
new-work run writes into its receipt (plugin_effects) and into
evidence/plugin-effects.json. There is no second A/B implementation and no new database,
table or manager:

- the controlled creative A/B classification is the single function creative_effect;
  tools/new_work_production.creative_card_ab and the ledger both call it, so the receipt
  verdict and the ledger verdict cannot drift;
- effective/ineffective is only claimed with evidence. The declared bases are creative-ab
  (same-timeline with/without creative card, measured output delta) and
  fallback-free-success (the declared production invocation completed with no recorded
  fallback; invocation evidence only, no output-delta and no quality-improvement claim);
- everything else is unknown with a concrete reason: not installed, not loaded, not
  invoked, invoked but failed, A/B could not run, or a measurement-only plugin (for example
  local ASR) with no output counterfactual;
- installed/loaded/invoked are lifecycle facts taken from the plugin registry evidence and
  the run's stage records; loaded means the isolated host actually started the adapter.

The ledger only links evidence to a stage/plugin. It deliberately does not claim that a
plugin improved quality (the A/B proves a measured output change, not a preference) and
does not aggregate statistics across runs. Studio reads the same ledger read-only; plugin
state is never written just to show an effect.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

SCHEMA = "ls5-plugin-effectiveness-v1"
CREATIVE_AB_SCHEMA = "ls5-creative-ab/1"
NEW_WORK_RECEIPT_SCHEMA = "ls5-new-work-production/1"
EVIDENCE_RELATIVE = "evidence/plugin-effects.json"
#: Same decision the controlled A/B has always made: different clip sha256, or a mean-RGB
#: delta above one 8-bit step (rounding artefacts below this are not a visible change).
RGB_DELTA_EFFECT_THRESHOLD = 1.0
LEDGER_RULES = {
    "effective_only_with_evidence": True,
    "bases": {
        "creative-ab": "controlled same-timeline A/B (with/without creative card) on the "
                       "stage request; changed clip sha256 and/or mean-RGB delta above "
                       f"{RGB_DELTA_EFFECT_THRESHOLD}",
        "fallback-free-success": "declared production invocation completed with no recorded "
                                  "fallback; invocation evidence only (no output-delta claim)",
    },
    "causality": "the ledger links recorded evidence to a plugin; effective means the "
                 "declared evidence exists, not that the plugin improved quality",
    "not_a_ranking": "no cross-run aggregation, no statistical model, no automatic promotion",
}
_PRE_DELIVERY_FAILURES = frozenset({"spawn_error", "plugin_error"})
_EFFECT_PRIORITY = {"creative-ab": 3, "fallback-free-success": 2, "none": 1}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def evidence_digest(value: Any) -> str:
    """Deterministic sha256 for an evidence payload (sorted keys, compact separators)."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha256_text(encoded)


def _stage_table() -> list[tuple[str, str, tuple[str, ...], bool]]:
    """(stage, expected plugin, capabilities, required) from the one P1 stage table."""
    from production import capability_catalog  # local import: read-only catalog reuse

    table = []
    for stage, row in capability_catalog.STAGE_CAPABILITIES.items():
        capabilities = tuple(str(item) for item in row.get("capabilities") or ())
        plugin = row.get("plugin")
        if capabilities and isinstance(plugin, str):
            table.append((str(stage), plugin, capabilities, bool(row.get("required"))))
    return table


def unknown(reason: str, *, basis: str = "none",
            evidence: Iterable[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """An explicit no-claim effect record; the reason is always part of the evidence."""
    return {"state": "unknown", "basis": basis, "reason": str(reason),
            "causality": "none",
            "evidence": [dict(row) for row in (evidence or [])]}


def creative_effect(*, sha256_differ: bool, rgb_max_delta: Sequence[Any] | None) -> dict[str, Any]:
    """The single controlled-A/B decision shared by the receipt verdict and the ledger.

    The A/B runs the same installed plugin twice on the same timeline, with and without the
    stored creative card. It proves a changed output, not a better one; callers must keep
    that distinction in their own wording.
    """
    deltas: list[float] = []
    for value in rgb_max_delta or ():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            deltas.append(round(float(value), 3))
    effective = bool(sha256_differ) or any(delta > RGB_DELTA_EFFECT_THRESHOLD
                                           for delta in deltas)
    if effective:
        reason = ("controlled A/B changed the stage output: sha256_differ=%s, "
                  "max mean-RGB delta=%s" % (bool(sha256_differ),
                                             max(deltas) if deltas else None))
    else:
        reason = ("controlled A/B found no detectable output change (clip sha256 equal and "
                  f"mean-RGB delta <= {RGB_DELTA_EFFECT_THRESHOLD})")
    return {"effective": effective,
            "verdict": "effective" if effective else "ineffective",
            "reason": reason,
            "rgb_max_delta": deltas,
            "sha256_differ": bool(sha256_differ)}


def _clip_shas(arm: Any) -> list[str]:
    if not isinstance(arm, Mapping):
        return []
    clips = arm.get("clips")
    if not isinstance(clips, list):
        return []
    return [str(row["sha256"]) for row in clips
            if isinstance(row, Mapping) and isinstance(row.get("sha256"), str)]


def creative_ab_effect(row: Any) -> dict[str, Any]:
    """Ledger effect for one ls5-creative-ab/1 record; no second A/B is implemented."""
    if not isinstance(row, Mapping) or row.get("schema") != CREATIVE_AB_SCHEMA:
        return unknown("no controlled creative A/B record exists for this stage")
    stage = str(row.get("stage") or "")
    if row.get("ok") is not True:
        return unknown("controlled creative A/B did not run: "
                       + str(row.get("error") or row.get("failure") or "unspecified"))
    decision = creative_effect(sha256_differ=row.get("sha256_differ"),
                               rgb_max_delta=row.get("rgb_max_delta"))
    payload = {
        "stage": stage,
        "sha256_differ": decision["sha256_differ"],
        "rgb_max_delta": decision["rgb_max_delta"],
        "with_creative_sha256": _clip_shas(row.get("with_creative")),
        "without_creative_sha256": _clip_shas(row.get("without_creative")),
    }
    return {
        "state": decision["verdict"],
        "basis": "creative-ab",
        "reason": decision["reason"],
        "causality": "measured-output-delta",
        "evidence": [{
            "kind": "creative-ab",
            "ref": f"quality.creative_ab.{stage}",
            "sha256": evidence_digest(payload),
            "detail": {"stage": stage,
                       "sha256_differ": decision["sha256_differ"],
                       "rgb_max_delta": decision["rgb_max_delta"]},
        }],
    }


def _artifact_shas(record: Mapping[str, Any]) -> list[str]:
    artifacts = record.get("artifacts")
    if not isinstance(artifacts, Mapping):
        return []
    shas: list[str] = []
    for key in ("clips", "keyframes"):
        rows = artifacts.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, Mapping) and isinstance(row.get("sha256"), str):
                shas.append(row["sha256"])
    return shas


def _stage_plugin(record: Mapping[str, Any] | None) -> tuple[str | None, str | None]:
    if not isinstance(record, Mapping):
        return None, None
    if record.get("stage") == "AUDIO_PREP":
        plugin, version = record.get("voice_plugin"), record.get("voice_plugin_version")
    else:
        plugin, version = record.get("plugin"), record.get("plugin_version")
    return (str(plugin) if isinstance(plugin, str) and plugin else None,
            str(version) if isinstance(version, str) and version else None)


def _invocation_count(record: Mapping[str, Any] | None) -> int:
    """Successful production invocations of the plugin for this stage."""
    if not isinstance(record, Mapping):
        return 0
    declared = record.get("invocations")
    if isinstance(declared, int) and not isinstance(declared, bool) and declared >= 0:
        return declared
    if record.get("stage") == "AUDIO_PREP":
        lines = record.get("lines")
        return int(lines) if isinstance(lines, int) and not isinstance(lines, bool) else 0
    return 1


def _sanity_evidence(record: Mapping[str, Any], measurements: Mapping[str, Any],
                     ref: str) -> dict[str, Any] | None:
    sanity = record.get("voice_sanity")
    sanity_ref = f"{ref}.voice_sanity"
    if not isinstance(sanity, Mapping):
        sanity = measurements.get("voice_sanity")
        sanity_ref = "quality.measurements.voice_sanity"
    if not isinstance(sanity, Mapping):
        return None
    recognition = sanity.get("recognition")
    recognition = recognition if isinstance(recognition, Mapping) else {}
    payload = {
        "ok": sanity.get("ok"),
        "status": sanity.get("status"),
        "hard_failures": list(sanity.get("hard_failures") or []),
        "advisories": list(sanity.get("advisories") or []),
        "recognition": {"status": recognition.get("status"),
                        "mean": recognition.get("mean"),
                        "max": recognition.get("max")},
    }
    return {"kind": "quality-measurement", "ref": sanity_ref,
            "sha256": evidence_digest(payload),
            "detail": {"ok": payload["ok"], "status": payload["status"],
                       "recognition": payload["recognition"]}}


def _invocation_effect(stage: str, record: Mapping[str, Any], *, ref: str,
                       measurements: Mapping[str, Any],
                       invocation_count: int) -> dict[str, Any]:
    """Declared fallback-free invocation basis; never an output-delta or quality claim."""
    plugin, version = _stage_plugin(record)
    fallbacks = record.get("fallback_used")
    transitions = fallbacks if isinstance(fallbacks, list) else []
    dispatch = record.get("dispatch_evidence")
    dispatch = dispatch if isinstance(dispatch, Mapping) else {}
    payload = {
        "stage": stage,
        "plugin": plugin,
        "version": version,
        "invocations": invocation_count,
        "lines": record.get("lines"),
        "fallback_used": transitions,
        "seed_supported": record.get("voice_seed_supported"),
        "seeds_applied": record.get("voice_seeds_applied"),
        "settings_sha256": dispatch.get("settings_sha256"),
        "artifact_sha256": _artifact_shas(record),
    }
    evidence: list[dict[str, Any]] = [{
        "kind": "stage-invocation",
        "ref": ref,
        "sha256": evidence_digest(payload),
        "detail": {"plugin": plugin, "version": version,
                   "invocations": invocation_count,
                   "fallback_used": bool(transitions)},
    }]
    sanity = _sanity_evidence(record, measurements, ref)
    if sanity is not None:
        evidence.append(sanity)
    reason = (f"{plugin} completed {invocation_count} declared invocation(s) of this stage "
              "with no recorded fallback; no controlled A/B exists for this stage, so this "
              "is invocation evidence only, not a measured output improvement")
    if transitions:
        reason += (" (the stage's first-choice plugin deviated and another candidate "
                   "completed the stage; this record is for the plugin that ran)")
    return {"state": "effective", "basis": "fallback-free-success", "reason": reason,
            "causality": "invocation-only", "evidence": evidence}


def _stage_effect(stage: str, record: Mapping[str, Any] | None,
                  ab: Any, measurements: Mapping[str, Any], *,
                  ref: str, invocation_count: int) -> dict[str, Any]:
    if ab is not None:
        return creative_ab_effect(ab)
    plugin, _version = _stage_plugin(record)
    if not isinstance(record, Mapping) or plugin is None:
        return unknown(f"stage {stage} has no completed plugin invocation in this receipt")
    if invocation_count <= 0:
        return unknown(f"stage {stage} recorded no plugin invocation count")
    return _invocation_effect(stage, record, ref=ref, measurements=measurements,
                              invocation_count=invocation_count)


def _resolve_transition(transition: Any) -> dict[str, Any]:
    if not isinstance(transition, Mapping):
        return {}
    return {"from": transition.get("from"), "to": transition.get("to"),
            "capability": transition.get("capability"),
            "failure": transition.get("failure"),
            "reason": transition.get("reason"),
            "attempt": transition.get("attempt")}


def _stage_row(stage: str, *, expected_plugin: str, capabilities: Sequence[str],
               resolution: Mapping[str, Any], record: Mapping[str, Any] | None,
               ab: Any, measurements: Mapping[str, Any], ref: str) -> dict[str, Any]:
    resolved = resolution.get("selected")
    resolved = resolved if isinstance(resolved, Mapping) else {}
    plugin, version = _stage_plugin(record)
    selected = str(resolved.get("plugin") or expected_plugin)
    selected_version = resolved.get("version")
    if not isinstance(selected_version, str) and selected == plugin:
        selected_version = version
    capability = (str(resolved.get("capability") or resolution.get("capability")
                      or (capabilities[0] if capabilities else "")) or None)
    fallbacks = record.get("fallback_used") if isinstance(record, Mapping) else None
    if not isinstance(fallbacks, list):
        fallbacks = resolution.get("fallback_used")
    fallbacks = [_resolve_transition(row) for row in (fallbacks or [])
                 if isinstance(row, Mapping)]
    invocation_count = _invocation_count(record) if plugin is not None else 0
    invoked = bool(record is not None and plugin is not None)
    if invoked and plugin != selected and not fallbacks:
        fallbacks = [{"from": selected, "to": plugin, "capability": capability,
                      "failure": "selection_changed",
                      "reason": "dispatch ran a plugin other than the resolved first choice",
                      "attempt": None}]
    outcome = "ok" if invoked else "not_run"
    effect = _stage_effect(stage, record, ab, measurements, ref=ref,
                           invocation_count=invocation_count)
    row: dict[str, Any] = {
        "stage": stage,
        "capability": capability,
        "expected_plugin": expected_plugin,
        "selected": {"plugin": selected,
                     "version": selected_version if isinstance(selected_version, str)
                     else None},
        "plugin": plugin,
        "plugin_version": version or (selected_version if isinstance(selected_version, str)
                                      else None),
        "matches_expected": (plugin == expected_plugin) if invoked else None,
        "considered": list(resolution.get("considered") or []),
        "skipped": list(resolution.get("skipped") or []),
        "resolution_schema": resolution.get("schema"),
        "invoked": invoked,
        "invocation_count": invocation_count,
        "outcome": outcome,
        "fallback_used": fallbacks or None,
        "effect": effect,
    }
    if not resolution:
        row["resolution_note"] = ("this receipt did not record per-stage capability "
                                  "resolution (pre-P2 or non-new-work evidence)")
    return row


def _plugin_row(plugin_id: str, *, installed_versions: Mapping[str, Any],
                required: Mapping[str, Any]) -> dict[str, Any]:
    info = required.get(plugin_id)
    info = info if isinstance(info, Mapping) else {}
    version = installed_versions.get(plugin_id)
    if not isinstance(version, str) or not version:
        candidate = info.get("version")
        version = candidate if isinstance(candidate, str) and candidate else None
    required_capability = info.get("capability")
    reason = "installed plugin was not invoked in this receipt; no effect evidence exists"
    if required_capability:
        reason = (f"required capability {required_capability} was not invoked in this "
                  "receipt; no effect evidence exists")
    return {
        "plugin": plugin_id,
        "version": version,
        "installed": plugin_id in installed_versions,
        "loaded": False,
        "invoked": False,
        "invocation_count": 0,
        "evidence_invocation_count": 0,
        "stages": [],
        "effects_by_stage": {},
        "outcome": "not_invoked",
        "fallback_used": None,
        "effect": unknown(reason),
    }


def _merge_effect(row: dict[str, Any], effect: Mapping[str, Any]) -> None:
    """Keep the measured A/B effect as the plugin row's own effect when both exist."""
    current = row.get("effect") if isinstance(row.get("effect"), Mapping) else {}
    incoming_priority = _EFFECT_PRIORITY.get(str(effect.get("basis")), 0)
    current_priority = _EFFECT_PRIORITY.get(str(current.get("basis")), 0)
    if current.get("state") == "unknown" or incoming_priority > current_priority:
        row["effect"] = dict(effect)


def _add_stage(row: dict[str, Any], stage: str) -> None:
    stages = row.get("stages")
    if isinstance(stages, list) and stage not in stages:
        stages.append(stage)


def _add_failure(row: dict[str, Any], *, stage: str, transition: Mapping[str, Any]) -> None:
    """Record a dispatch failure per failed candidate (loaded depends on the failure class)."""
    failure = transition.get("failure")
    row["invoked"] = True
    row["loaded"] = bool(row["loaded"]) or failure not in _PRE_DELIVERY_FAILURES
    if row["outcome"] != "ok":
        row["outcome"] = "failed"
    _add_stage(row, stage)
    fallbacks = row.get("fallback_used")
    if not isinstance(fallbacks, list):
        fallbacks = []
        row["fallback_used"] = fallbacks
    entry = {**_resolve_transition(transition), "stage": stage}
    if entry not in fallbacks:
        fallbacks.append(entry)
    if row["effect"].get("state") == "unknown":
        row["effect"] = unknown(
            f"dispatch for {stage} failed before the stage completed: "
            + (": ".join(str(part) for part in (failure, transition.get("reason")) if part)),
            evidence=[{"kind": "dispatch-failure",
                       "ref": f"stages.{stage}.fallback_used",
                       "sha256": evidence_digest(entry),
                       "detail": {"failure": failure,
                                  "from": transition.get("from"),
                                  "to": transition.get("to")}}])


def build_ledger(*, plugin_info: Mapping[str, Any] | None,
                 stages: Sequence[Mapping[str, Any]] | None,
                 capability_resolution: Mapping[str, Any] | None = None,
                 creative_ab: Mapping[str, Any] | None = None,
                 quality: Mapping[str, Any] | None = None,
                 run: Mapping[str, Any] | None = None,
                 generated_at: str | None = None) -> dict[str, Any]:
    """Build ls5-plugin-effectiveness-v1 from existing receipt evidence (pure, no writes)."""
    plugin_info = plugin_info if isinstance(plugin_info, Mapping) else {}
    installed_versions = plugin_info.get("installed_versions")
    installed_versions = (installed_versions if isinstance(installed_versions, Mapping)
                          else {})
    required = plugin_info.get("required")
    required = required if isinstance(required, Mapping) else {}
    resolutions = ((capability_resolution or {}).get("stages")
                   if isinstance(capability_resolution, Mapping) else None)
    resolutions = resolutions if isinstance(resolutions, Mapping) else {}
    ab_by_stage = creative_ab if isinstance(creative_ab, Mapping) else {}
    measurements = ((quality or {}).get("measurements")
                    if isinstance(quality, Mapping) else None)
    measurements = measurements if isinstance(measurements, Mapping) else {}
    records = [row for row in (stages or []) if isinstance(row, Mapping)]
    by_stage = {str(row.get("stage")): row for row in records}

    table = _stage_table()
    stage_names: list[str] = [stage for stage, _plugin, _caps, _required in table]
    for stage in list(resolutions) + list(by_stage):
        record = by_stage.get(str(stage))
        if (str(stage) not in stage_names and record
                and _stage_plugin(record)[0] is not None):
            stage_names.append(str(stage))

    stage_rows: dict[str, Any] = {}
    for stage in stage_names:
        definition = next((row for row in table if row[0] == stage), None)
        if definition is not None:
            expected_plugin, capabilities = definition[1], definition[2]
        else:
            expected_plugin, capabilities = "", ()
            extra = resolutions.get(stage)
            selected = extra.get("selected") if isinstance(extra, Mapping) else None
            if isinstance(selected, Mapping) and selected.get("plugin"):
                expected_plugin = str(selected["plugin"])
        resolution = resolutions.get(stage)
        resolution = resolution if isinstance(resolution, Mapping) else {}
        record = by_stage.get(stage)
        ab = ab_by_stage.get(stage)
        ref = f"stages.stages[{records.index(record)}]" if record is not None else "stages"
        stage_rows[stage] = _stage_row(
            stage, expected_plugin=expected_plugin, capabilities=capabilities,
            resolution=resolution, record=record, ab=ab, measurements=measurements, ref=ref)

    plugins: dict[str, dict[str, Any]] = {}
    for expected in required:
        plugins[str(expected)] = _plugin_row(str(expected),
                                             installed_versions=installed_versions,
                                             required=required)

    def ensure(plugin_id: str) -> dict[str, Any]:
        row = _plugin_row(plugin_id, installed_versions=installed_versions,
                          required=required)
        plugins.setdefault(plugin_id, row)
        return plugins[plugin_id]

    for stage, row in stage_rows.items():
        actual = row.get("plugin")
        selected = (row.get("selected") or {}).get("plugin")
        if isinstance(actual, str) and actual:
            plugin = ensure(actual)
            plugin["installed"] = plugin["installed"] or actual in installed_versions
            plugin["invoked"] = True
            plugin["loaded"] = True
            plugin["outcome"] = "ok"
            plugin["invocation_count"] += int(row.get("invocation_count") or 0)
            if row.get("plugin_version"):
                plugin["version"] = row["plugin_version"]
            _add_stage(plugin, stage)
            plugin["effects_by_stage"][stage] = row["effect"]
            _merge_effect(plugin, row["effect"])
        if isinstance(selected, str) and selected and selected != actual:
            plugin = ensure(selected)
            _add_stage(plugin, stage)
            if any(isinstance(transition, Mapping)
                   and transition.get("from") == selected
                   for transition in (row.get("fallback_used") or [])):
                plugin["invoked"] = True
                if plugin["outcome"] != "ok":
                    plugin["outcome"] = "failed"
                if plugin["effect"].get("state") == "unknown":
                    plugin["effect"] = unknown(
                        f"resolved first choice for {stage} did not complete the stage; "
                        "no output effect is claimed for it")
        for transition in row.get("fallback_used") or []:
            if not isinstance(transition, Mapping):
                continue
            failed = transition.get("from")
            if isinstance(failed, str) and failed and failed != actual:
                _add_failure(ensure(failed), stage=stage, transition=transition)

    for stage, row in stage_rows.items():
        for skipped in row.get("skipped") or []:
            if not isinstance(skipped, Mapping):
                continue
            plugin_id = skipped.get("plugin")
            if not isinstance(plugin_id, str) or not plugin_id:
                continue
            plugin = ensure(plugin_id)
            _add_stage(plugin, stage)
            if plugin["outcome"] != "not_invoked" or plugin["effect"].get(
                    "state") != "unknown":
                continue
            reasons = [str(reason) for reason in skipped.get("reasons") or [] if reason]
            payload = {"stage": stage, "plugin": plugin_id,
                       "version": skipped.get("version"), "reasons": reasons}
            plugin["effect"] = unknown(
                f"candidate was skipped for {stage}: " + ("; ".join(reasons) or "no reason"),
                evidence=[{"kind": "resolution-skip",
                           "ref": f"stages.{stage}.skipped",
                           "sha256": evidence_digest(payload),
                           "detail": {"plugin": plugin_id,
                                      "reasons": reasons}}])

    for stage, row in stage_rows.items():
        ab = ab_by_stage.get(stage)
        if not isinstance(ab, Mapping) or ab.get("ok") is not True:
            continue
        plugin_id = ab.get("plugin")
        if not isinstance(plugin_id, str) or not plugin_id:
            continue
        plugin = ensure(plugin_id)
        plugin["loaded"] = True
        plugin["evidence_invocation_count"] += 2
        _add_stage(plugin, stage)
        ab_effect = creative_ab_effect(ab)
        plugin["effects_by_stage"].setdefault(stage, ab_effect)
        _merge_effect(plugin, ab_effect)

    optional: list[dict[str, Any]] = []
    for stage, record in by_stage.items():
        declared = record.get("optional_plugins") if isinstance(record, Mapping) else None
        for item in declared or []:
            if not isinstance(item, Mapping):
                continue
            plugin_id = item.get("plugin")
            if not isinstance(plugin_id, str) or not plugin_id:
                continue
            plugin = ensure(plugin_id)
            invocations = item.get("invocations")
            invocations = invocations if isinstance(invocations, int) else 0
            plugin["installed"] = plugin["installed"] or plugin_id in installed_versions
            plugin["invoked"] = True
            plugin["loaded"] = True
            plugin["invocation_count"] += invocations
            plugin["outcome"] = "ok"
            if isinstance(item.get("version"), str) and item["version"]:
                plugin["version"] = item["version"]
            _add_stage(plugin, stage)
            role = str(item.get("role") or "optional plugin")
            evidence: list[dict[str, Any]] = []
            sanity = record.get("voice_sanity")
            recognition = (sanity.get("recognition")
                           if isinstance(sanity, Mapping) else None)
            if isinstance(recognition, Mapping):
                payload = {"status": recognition.get("status"),
                           "mean": recognition.get("mean"),
                           "max": recognition.get("max"),
                           "low_lines": list(recognition.get("low_lines") or [])}
                evidence.append({
                    "kind": "quality-measurement",
                    "ref": f"stages.stages[{records.index(record)}]"
                           ".voice_sanity.recognition",
                    "sha256": evidence_digest(payload),
                    "detail": payload,
                })
            row = {"plugin": plugin_id, "version": item.get("version"),
                   "capability": item.get("capability"), "role": role,
                   "stage": stage, "invocations": invocations,
                   "loaded": True, "invoked": True,
                   "effect": unknown(
                       f"optional plugin ran {invocations} time(s) for {role}; its output "
                       "is recorded evidence (for example ASR recognition), but the receipt "
                       "has no output counterfactual, so no causal effect is claimed",
                       evidence=evidence)}
            optional.append(row)
            plugin["effect"] = row["effect"]
            plugin["effects_by_stage"].setdefault(stage, row["effect"])

    for plugin in plugins.values():
        effects = list(plugin["effects_by_stage"].values())
        if plugin["outcome"] == "ok" and effects:
            measured = next((row for row in effects
                             if isinstance(row, Mapping)
                             and row.get("basis") == "creative-ab"), None)
            if measured is not None:
                plugin["effect"] = dict(measured)
    summary_effective = sorted(pid for pid, row in plugins.items()
                               if (row.get("effect") or {}).get("state") == "effective")
    summary_ineffective = sorted(pid for pid, row in plugins.items()
                                 if (row.get("effect") or {}).get("state") == "ineffective")
    summary_unknown = sorted(pid for pid, row in plugins.items()
                             if (row.get("effect") or {}).get("state") == "unknown")
    return {
        "schema": SCHEMA,
        "generated_at": generated_at or _now(),
        "run": dict(run) if isinstance(run, Mapping) else None,
        "rules": dict(LEDGER_RULES),
        "summary": {
            "stages": len(stage_rows),
            "plugins": len(plugins),
            "effective": summary_effective,
            "ineffective": summary_ineffective,
            "unknown": summary_unknown,
            "fallback_stages": sorted(stage for stage, row in stage_rows.items()
                                      if row.get("fallback_used")),
            "optional_invoked": sorted({row["plugin"] for row in optional}),
        },
        "stages": stage_rows,
        "plugins": {pid: plugins[pid] for pid in sorted(plugins)},
        "optional": optional,
    }


def ledger_from_receipt(receipt: Any) -> dict[str, Any] | None:
    """Derive the ledger from an existing new-work receipt (backward compatible read).

    Older receipts (for example the take2 acceptance run) have no dispatch evidence and no
    capability-resolution block; the ledger still derives installed/loaded/invoked from the
    plugin evidence and stage records they do carry, and marks missing evidence unknown.
    """
    if not isinstance(receipt, Mapping):
        return None
    if receipt.get("schema") != NEW_WORK_RECEIPT_SCHEMA:
        return None
    job = receipt.get("job") if isinstance(receipt.get("job"), Mapping) else {}
    blocked = receipt.get("blocked")
    run = {"job_status": job.get("status"),
           "completed": receipt.get("ok") is True,
           "blocked_stage": (blocked.get("stage")
                             if isinstance(blocked, Mapping) else None)}
    stages_block = receipt.get("stages")
    stages = (stages_block.get("stages")
              if isinstance(stages_block, Mapping) else None)
    quality = receipt.get("quality") if isinstance(receipt.get("quality"), Mapping) else {}
    return build_ledger(
        plugin_info=(receipt.get("plugins")
                     if isinstance(receipt.get("plugins"), Mapping) else {}),
        stages=stages if isinstance(stages, list) else [],
        capability_resolution=(receipt.get("capability_resolution")
                               if isinstance(receipt.get("capability_resolution"), Mapping)
                               else None),
        creative_ab=quality.get("creative_ab") if isinstance(quality, Mapping) else None,
        quality=quality, run=run,
        generated_at=(receipt.get("generated_at")
                      if isinstance(receipt.get("generated_at"), str) else None),
    )


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_run_ledger(run_dir: Path | str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Read the ledger from an existing run directory (read-only; derives old receipts).

    Returns (ledger, source). source always carries the concrete reason when no evidence was
    found, so an API caller can return unknown instead of inventing a state.
    """
    source: dict[str, Any] = {"run_dir": str(run_dir), "evidence": None, "sha256": None,
                              "generated_at": None, "reason": None}
    root = Path(run_dir)
    if not root.is_dir():
        source["reason"] = f"run evidence directory not found: {root}"
        return None, source
    evidence_file = root / EVIDENCE_RELATIVE
    if evidence_file.is_file():
        try:
            document = json.loads(evidence_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            source["reason"] = f"{EVIDENCE_RELATIVE} unreadable: {type(exc).__name__}"
            return None, source
        if isinstance(document, Mapping) and document.get("schema") == SCHEMA:
            source.update({"evidence": EVIDENCE_RELATIVE,
                           "sha256": _sha256_file(evidence_file),
                           "generated_at": document.get("generated_at")})
            return dict(document), source
        source["reason"] = f"{EVIDENCE_RELATIVE} is not {SCHEMA}"
    receipt_file = root / "receipt.json"
    if receipt_file.is_file():
        try:
            receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            source["reason"] = f"receipt.json unreadable: {type(exc).__name__}"
            return None, source
        ledger = ledger_from_receipt(receipt)
        if ledger is not None:
            source.update({"evidence": "receipt.json",
                           "sha256": _sha256_file(receipt_file),
                           "generated_at": ledger.get("generated_at")})
            return ledger, source
        source["reason"] = ("receipt.json is not a new-work production receipt "
                            f"({NEW_WORK_RECEIPT_SCHEMA})")
    if source["reason"] is None:
        source["reason"] = f"no {EVIDENCE_RELATIVE} or new-work receipt.json in {root}"
    return None, source


def attach_plugin_effects(rows: Sequence[Mapping[str, Any]],
                          ledger: Mapping[str, Any] | None, *,
                          source: Mapping[str, Any] | None = None
                          ) -> dict[str, Any]:
    """Add the additive effect field to plugin-centre rows and a payload summary.

    A plugin absent from the supplied evidence gets an explicit unknown: the API never
    guesses an effect from the plugin's installation state and never writes plugin state to
    cache UI data.
    """
    ledger_plugins = ledger.get("plugins") if isinstance(ledger, Mapping) else None
    ledger_plugins = ledger_plugins if isinstance(ledger_plugins, Mapping) else {}
    enriched: list[dict[str, Any]] = []
    known = 0
    for row in rows:
        item = dict(row)
        plugin_id = str(item.get("id") or "")
        record = ledger_plugins.get(plugin_id)
        effect = record.get("effect") if isinstance(record, Mapping) else None
        if not isinstance(effect, Mapping):
            effect = unknown(
                f"plugin {plugin_id} did not appear in the supplied run evidence; "
                "no effect claim")
        else:
            effect = dict(effect)
        item["effect"] = effect
        item.setdefault("last_outcome", None)
        if effect.get("state") != "unknown":
            known += 1
        enriched.append(item)
    summary = {
        "schema": (ledger or {}).get("schema") if isinstance(ledger, Mapping) else None,
        "source": (dict(source) if isinstance(source, Mapping)
                   else {"run_dir": None, "evidence": None,
                         "reason": "no run evidence supplied to /api/plugins"}),
        "known": known,
        "unknown": len(enriched) - known,
        "rules": (ledger or {}).get("rules") if isinstance(ledger, Mapping) else None,
        "stages": (ledger or {}).get("stages") if isinstance(ledger, Mapping) else None,
    }
    return {"plugins": enriched, "effects": summary}
