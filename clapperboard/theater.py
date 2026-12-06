"""Versioned views of the production authorities, with no persistent index."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from clapperboard import context_refs, director_receipts, git_commit, scene_builder, scene_plan, visual, work
from clapperboard.produce import ProduceError, sha256

KINDS = {
    "world": 1, "scene": 1, "timeline": 1, "object": 2, "character": 2,
    "material": 2, "state": 2, "event": 2, "acceptance": 2, "evidence": 4, "review-scope": 3, "asset-version": 2,
}
SNAPSHOT = "theater_snapshot"


def _pick(row, names):
    return {key: row[key] for key in names if key in row}


def _user_acceptance(work_id, path, receipt, checksum):
    from clapperboard import delivery

    outputs = receipt.get("outputs", {})
    row = {"work": work_id, "receipt": str(path), "id": checksum,
           "outputs": {kind: outputs[kind] for kind in ("video", "cover") if kind in outputs}}
    decision, events = delivery.acceptance(row, receipt.get("user_acceptance"))
    if events:
        return decision, delivery.review_path(row), f"/history/{len(events) - 1}"
    return decision, path, "/user_acceptance"


def _locked_beat(work_id, event, rows):
    from clapperboard import story_events

    # The caller has already checked the pinned approval and its locked source.
    receipt = director_receipts.load(work_id, event["approval"]["key"])
    if not receipt or receipt["task"] != story_events.TASK:
        return None
    proof = receipt["report"]
    shot = context_refs.reference("shot", work_id, proof["shot"])
    return next((row for row in rows.values() if row["kind"] == "event"
                 and shot in row["relations"] and row["value"] == proof["beat"]), None)


def view(work_id, *, spec=None, source=None, frame=None):
    from clapperboard import object_continuity, theater_semantics

    spec = work.manifest(work_id) if spec is None else spec
    manifest = work.manifest_path(work_id)
    path, plan, shots = context_refs.source(work_id, spec) if source is None else source
    if frame is not None and (type(frame) is not int or not 0 <= frame < spec["locked"]["frames"]):
        raise ProduceError("Frame is outside the locked timeline")
    ref = context_refs.reference
    version = scene_plan.checksum
    data = plan or {}
    rows = {}

    def add(kind, keys, value, field, relations=(), authority=path):
        identity = ref(kind, work_id, *keys)
        rows[identity] = {"ref": identity, "kind": kind, "sha256": version(value),
                          "path": str(authority), "field": field,
                          "relations": list(dict.fromkeys(relations)), "value": value}

    add("world", (), _pick(spec, ("title", "premise", "locked", "art_direction")),
        "", (ref("scene", work_id), ref("timeline", work_id)), manifest)
    if plan is not None:
        add("plan", (), plan, "", [ref("world", work_id)])
    add("scene", (), _pick(data, ("world", "lights", "render_quality", "locks")), "",
        (ref("world", work_id),))
    timeline = {"fps": spec["locked"]["fps"], "frames": spec["locked"]["frames"]}
    timeline["shots"] = [_pick(row, ("id", "start", "end", "start_frame", "end_frame")) for row in shots]
    add("timeline", (), timeline, "/shots", (ref("shot", work_id, row["id"]) for row in shots))
    for index, shot in enumerate(shots):
        shot_ref = ref("shot", work_id, shot["id"])
        add("shot", (shot["id"],), shot, f"/shots/{index}",
            [ref("timeline", work_id)] + ([ref("object", work_id, shot["subject_id"])]
                                          if shot.get("subject_id") else []))
        counts = {}
        for beat_index, beat in enumerate(shot.get("beats", [])):
            at = beat["frame"]
            counts[at] = counts.get(at, 0) + 1
            add("event", (f"beat~{shot['id']}~{at}~{counts[at]}",), beat,
                f"/shots/{index}/beats/{beat_index}", [shot_ref, ref("timeline", work_id)])
    for index, material in enumerate(data.get("materials", [])):
        add("material", (material["id"],), material, f"/materials/{index}", [ref("scene", work_id)])
    build_path = path.with_name(scene_builder.BUILD)
    pinned_assets = visual.load(build_path).get("assets", {}) if plan and build_path.is_file() else {}
    for index, obj in enumerate(data.get("objects", [])):
        identity = obj["id"]
        relations = [ref("scene", work_id)]
        if obj.get("material_id"):
            relations.append(ref("material", work_id, obj["material_id"]))
        for parent in ("parent_id", "parent"):
            if isinstance(obj.get(parent), str):
                relations.append(ref("object", work_id, obj[parent]))
        asset = pinned_assets.get(identity) or obj.get("asset", {})
        if checksum := asset.get("sha256"):
            asset_ref = ref("asset", checksum)
            relations.append(asset_ref)
            existing = rows.get(asset_ref)
            reverse = ref("object", work_id, identity)
            if existing is None:
                rows[asset_ref] = {"ref": asset_ref, "kind": "asset", "sha256": checksum,
                                   "path": str(build_path if identity in pinned_assets else path),
                                   "field": f"/assets/{identity}" if identity in pinned_assets else f"/objects/{index}/asset",
                                   "relations": [reverse], "value": asset, "payloads": {}}
                existing = rows[asset_ref]
            else:
                existing["relations"].append(reverse)
            if identity in pinned_assets:
                on_disk = scene_builder.asset_snapshot(path.parent, identity, asset).resolve()
                actual = sha256(on_disk) if on_disk.is_relative_to(path.parent) and on_disk.is_file() else None
                existing["payloads"][identity] = "VERIFIED" if actual == checksum else actual or "MISSING"
        add("object", (identity,), obj, f"/objects/{index}", relations)
        if obj.get("role") == "character" or obj.get("kind") == "character":
            add("character", (identity,), obj, f"/objects/{index}", [ref("object", work_id, identity)])
    for index, (name, row) in enumerate(context_refs.anchor_rows(spec.get("art_direction"))):
        if row.get("kind") == "character" and spec["art_direction"].get("status") == "ADOPTED":
            identity = ref("character", work_id, name)
            if identity not in rows:
                add("character", (name,), row, f"/art_direction/anchors/{index}",
                    [ref("anchor", work_id, name)], manifest)

    if "object_continuity" in data:
        object_continuity.validate(data)
        object_continuity.verify_approvals(data, manifest.parent)
        for identity, views in theater_semantics.reference_views(work_id, spec, data).items():
            rows[ref("object", work_id, identity)]["reference_views"] = views
    contract = object_continuity.for_shot(data)
    if contract:
        for identity, state in object_continuity.at_frame(contract, frame if frame is not None else 0).items():
            add("state", (identity,), state, "/object_continuity",
                [ref("object", work_id, identity), ref("timeline", work_id)])
        for index, event in enumerate(data["object_continuity"]["changes"]):
            identity = theater_semantics._event_id(event["id"], event)
            relations = [ref("object", work_id, event["id"]), ref("timeline", work_id)]
            value = event
            if "event" in event:
                value = event | {"inventory": theater_semantics.inventory_transition(contract, event["id"], event)}
                if beat := _locked_beat(work_id, event, rows):
                    value["story_beat"] = theater_semantics._pin(beat)
                    relations.append(beat["ref"])
            add("event", (identity,), value, f"/object_continuity/changes/{index}", relations)
    run_root = work.ROOT / "runs" / "works" / work_id
    for receipt in sorted(run_root.glob("*/delivery/receipt.json")):
        if receipt.resolve() != run_root.resolve() / receipt.parent.parent.name / "delivery/receipt.json":
            continue
        raw = receipt.read_bytes()
        record = json.loads(raw)
        if record.get("work") == work_id and record.get("schema") == "clapperboard-receipt/1":
            try:
                acceptance, authority, field = _user_acceptance(work_id, receipt, record, hashlib.sha256(raw).hexdigest())
            except (OSError, ValueError, TypeError, KeyError):
                acceptance, authority, field = {"status": "UNVERIFIED"}, receipt, "/user_acceptance"
            add("acceptance", (receipt.parent.parent.name,), acceptance, field, [ref("world", work_id)], authority)
    for shot in shots:
        entry = rows[ref("shot", work_id, shot["id"])]
        scoped = object_continuity.for_shot(data, shot["id"])
        entry["semantic_dependencies"] = [
            target for target in theater_semantics.dependencies(work_id, shot, rows, scoped, contract)
            if target != entry["ref"]
        ]
    return rows


def _snapshot(work_id, rows, frame, take=None):
    # A fingerprint pins content and order, never the checkout path or provider selection.
    data = {"work": work_id, "frame": frame,
            "entries": {key: _pick(row, ("sha256", "relations", "semantic_dependencies", "payloads")) for key, row in sorted(rows.items())}}
    if take:
        data["take"] = take
    plan = rows.get(context_refs.reference("plan", work_id))
    if plan:
        data["plan_sha256"] = plan["sha256"]
    data["authority_sha256"] = scene_plan.checksum(
        {key: value for key, value in data["entries"].items()
         if not key.startswith(("acceptance:", "evidence:", "review-scope:"))}
    )
    data["source_fingerprint"] = source_fingerprint(data)
    return data | {"sha256": scene_plan.checksum(data)}


def snapshot(work_id, frame=None, *, save=False, take=None):
    if take:
        from clapperboard import theater_semantics

        _, (_, plan, _), selected, rows = theater_semantics._authority(work_id, frame=frame)
        theater_semantics.index_take(work_id, take, plan, selected, rows)
    else:
        rows = view(work_id, frame=frame)
    data = _snapshot(work_id, rows, frame, take)
    if save:
        key = director_receipts.key(work_id, SNAPSHOT, {"sha256": data["sha256"]})
        previous = director_receipts.load(work_id, key)
        report = previous["report"] if previous else {"source_git": git_commit(work.ROOT)}
        director_receipts.save(work_id, key, SNAPSHOT, data, report, create_only=True)
        return data | {"receipt": key}
    return data


def _saved(work_id, checksum):
    key = director_receipts.key(work_id, SNAPSHOT, {"sha256": checksum})
    receipt = director_receipts.load(work_id, key)
    if not receipt or receipt["task"] != SNAPSHOT or receipt["plan"]["sha256"] != checksum:
        raise ProduceError("Unknown or invalid theater snapshot; save it with context snapshot --save")
    data = receipt["plan"]
    if scene_plan.checksum({k: v for k, v in data.items() if k != "sha256"}) != checksum:
        raise ProduceError("Theater snapshot checksum changed")
    return data



def source_fingerprint(snapshot):
    """Stable identity of inputs, independent of projection/evidence formats."""
    stable = {ref: row["sha256"] for ref, row in snapshot["entries"].items()
              if ref.startswith(("world:", "timeline:", "shot:", "asset:"))}
    return scene_plan.checksum({
        "edition": 1, "work": snapshot["work"], "plan": snapshot.get("plan_sha256"), "inputs": stable,
    })


def migrate(work_id, source, *, save=False):
    """Map one verified historical snapshot to the stable identity."""
    data = _saved(work_id, source)
    identity = source_fingerprint(data)
    result = {"source_snapshot_sha256": source, "source_fingerprint": identity, "fingerprint_edition": 1}
    if save:
        task = "theater_source_fingerprint"
        key = director_receipts.key(work_id, task, {"snapshot": source, "edition": 1})
        director_receipts.save(work_id, key, task, result, {}, create_only=True)
        result["receipt"] = key
    return result


def difference(before, after):
    old, new = before["entries"], after["entries"]
    return {"from": before["sha256"], "to": after["sha256"],
            "added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
            "changed": sorted(key for key in old.keys() & new.keys() if old[key] != new[key])}


def diff(work_id, before, after=None):
    old = _saved(work_id, before)
    return difference(old, _saved(work_id, after) if after else snapshot(work_id, old["frame"], take=old.get("take")))


def prompt_state(work_id, spec, source, shots):
    rows = view(work_id, spec=spec, source=source)
    data = _snapshot(work_id, rows, None)
    plan = source[1] or {}
    state = {}
    if shots and "object_continuity" in plan:
        from clapperboard import object_continuity

        groups = {}
        for shot in shots:
            contract = object_continuity.for_shot(plan, shot["id"])
            if contract:
                groups.setdefault(tuple(sorted(contract)), []).append(shot["id"])
        if groups:
            state["protected"] = [{"objects": list(ids), "shots": members} for ids, members in groups.items()]
            relevant = {identity for ids in groups for identity in ids}
            start = min(shot["start"] for shot in shots)
            end = max(shot["end"] for shot in shots)
            by_object = object_continuity.for_shot(plan)
            baseline = object_continuity.at_frame(by_object, start)
            changes = []
            starting_changes = {}
            for identity in sorted(relevant):
                fields = {key for event in by_object[identity]["changes"] if event["frame"] <= start
                          for key in ("visible", "location", "rotation_deg") if key in event}
                if fields:
                    starting_changes[identity] = {key: baseline[identity][key] for key in sorted(fields)}
                changes.extend(_pick(event, ("id", "frame", "visible", "location", "rotation_deg"))
                               for event in by_object[identity]["changes"] if start < event["frame"] < end)
            if starting_changes:
                state["start_frame"] = start
                state["state_changes_at_start"] = starting_changes
            if changes:
                state["events"] = sorted(changes, key=lambda event: (event["frame"], event["id"]))
    previous = director_receipts.for_tasks(work_id, SNAPSHOT)
    prior = next((row["plan"] for row in previous if row["plan"].get("frame") is None and not row["plan"].get("take")), data)
    from clapperboard import theater_semantics

    summary = theater_semantics.working_set(work_id, shots, plan, rows)
    inventory = {name: entry["inventory"] for name, entry in summary["shots"].items() if "inventory" in entry}
    if inventory:
        state["inventory_at_shot_start"] = inventory
        events = {ref: rows[ref]["value"] for ref in summary["facts"] if "inventory" in rows[ref]["value"]}
        if events:
            state["inventory_events"] = [{"ref": ref, "edit_frame": event["frame"],
                                          **_pick(event, ("inventory", "story_beat"))}
                                         for ref, event in events.items()]
    facts = theater_semantics.transport_facts(summary)
    if facts:
        state["critical_facts"] = facts
    if references := {ref: rows[ref]["reference_views"] for ref in summary["facts"] if "reference_views" in rows[ref]}:
        state["prop_reference_views"] = references
    for shot in shots:
        if scope := theater_semantics.prop_scope(work_id, shot["id"], source_path=source[0]):
            state.setdefault("adopted_props", {})[shot["id"]] = scope
    return state, {"snapshot_sha256": data["sha256"], "working_set_sha256": summary["sha256"],
                   "diff": difference(prior, data)}


def search(work_id, query="", kind=None, limit=30):
    from clapperboard import mesh, operational_knowledge

    rows = list(view(work_id).values())
    if kind in {None, "asset-version"}:
        for candidate in mesh.assets(work_id):
            if "version" not in candidate:
                continue
            try:
                if row := mesh.version_row(work_id, candidate["id"], verify=False):
                    rows.append(row)
            except (OSError, ValueError, ProduceError, KeyError):
                continue
    if kind in (None, "capability", "repair"):
        for _, _, record in operational_knowledge.entries().values():
            ref = record["id"]
            rows.append({"ref": ref, "kind": ref.partition(":")[0], "value": record.get("prompt", ""),
                         "sha256": scene_plan.checksum(record)})
    if kind in (None, "lesson"):
        for path in visual.art_lesson_indexes(visual.ROOT / "knowledge" / "sources"):
            for _, record in context_refs.indexed_rows(path):
                rows.append({"ref": context_refs.reference("lesson", record["sha256"]), "kind": "lesson",
                             "value": record.get("prompt", ""), "sha256": record["sha256"]})
    matches = {row["ref"]: row for row in rows if (kind is None or row["kind"] == kind)
               and query.casefold() in (row["ref"] + " " + str(row["value"])).casefold()}
    return [_pick(matches[key], ("ref", "kind", "sha256", "relations")) for key in sorted(matches)[:limit]]


def entry(kind, parts, frame=None):
    if kind == "asset-version":
        from clapperboard import mesh

        try:
            return mesh.version_row(*parts)
        except (OSError, ValueError, ProduceError, KeyError):
            return None
    if kind in {"evidence", "review-scope"}:
        from clapperboard import theater_semantics

        work_id, take, shot = parts[:3]
        _, (_, plan, _), selected, rows = theater_semantics._authority(
            work_id, None if shot == "whole" else shot, frame
        )
        theater_semantics.index_take(work_id, take, plan, selected, rows)
    else:
        rows = view(parts[0], frame=frame)
    return rows.get(context_refs.reference(kind, *parts))


def read(ref, *, frame=None):
    kind, parts, expected = context_refs.split(ref)
    if kind in KINDS:
        row = entry(kind, parts, frame)
        if row is None:
            return {"ref": ref, "status": "MISSING"}
        if expected and not row["sha256"].startswith(expected):
            return {k: v for k, v in row.items() if k != "value"} | {"ref": ref, "status": "STALE"}
        return row | {"ref": ref, "status": "OK"}
    if frame is not None:
        raise ProduceError("A frame can only be supplied for a theater reference")
    row = context_refs.resolve(ref)
    if row["status"] != "OK" or kind == "asset":
        return row
    path = Path(row["path"])
    if "line" in row:
        value = next(value for line, value in context_refs.indexed_rows(path) if line == row["line"])
        if kind in ("capability", "repair"):
            checksum = scene_plan.checksum(value)
        else:
            checksum = value.get("sha256")
        if checksum != row["sha256"]:
            return row | {"status": "STALE"}
        return row | {"value": value}
    value = json.loads(path.read_bytes())
    for part in row["field"].split("/")[1:]:
        value = value[int(part)] if isinstance(value, list) else value[part]
    if row != context_refs.resolve(ref):
        return row | {"status": "STALE"}
    return row | {"value": value}


PROPOSAL = "theater_proposal"
PUBLICATION = "theater_publication"


def _publication_path(folder, bundle):
    candidate = work.external_path(folder, bundle)
    if candidate.parent != (folder / "scene-builds").resolve() or not candidate.is_dir():
        raise ProduceError("Expected an existing scene-builds bundle inside this work")
    return {key: (candidate / name).relative_to(folder).as_posix()
            for key, name in (("scene_plan", scene_builder.PLAN), ("storyboard", scene_builder.STORYBOARD),
                              ("scene", scene_builder.SCENE))}


def _bundle(work_id, spec, production):
    from clapperboard import art_direction, storyboard_renderer

    folder = work.manifest_path(work_id).parent.resolve()
    plan_path, plan, shots = context_refs.source(work_id, spec | {"production": production})
    scene = storyboard_renderer.source_file(folder, production["scene"], ".blend")
    story = storyboard_renderer.source_file(folder, production["storyboard"], ".json")
    build = visual.load(plan_path.with_name(scene_builder.BUILD))
    inputs = {"scene": {"sha256": sha256(scene)}, "blender": build["blender"]}
    shared = {"scene_sha256": inputs["scene"]["sha256"]}
    storyboard_renderer.built_scene_source(folder, production, scene, story, story.read_bytes(),
                                           storyboard_renderer.shot_ranges(visual.load(story),
                                                                          spec["locked"]["frames"]),
                                           spec["locked"], inputs, shared)
    if plan.get("art_direction_sha256") != art_direction.version_hash(art_direction.active(spec)):
        raise ProduceError("Bundle art direction differs from the adopted work direction")
    return plan_path, plan, shots


def _rights(before, candidate):
    previous = {row["id"]: row["asset"] for row in (before or {}).get("objects", []) if "asset" in row}
    for row in candidate["objects"]:
        asset = row.get("asset")
        if asset and asset != previous.get(row["id"]):
            license_id = asset.get("license", "").strip()
            credit = asset.get("source", "").strip()
            if not credit or not asset.get("sha256") or license_id not in {
                    "MIT", "Apache-2.0", "CC0-1.0", "CC-BY-4.0", "BSD-2-Clause", "BSD-3-Clause", "自有"}:
                raise ProduceError(f"Asset {row['id']} needs an exact hash and a documented grant for formal use")


def _protect(work_id, spec, before, candidate):
    from clapperboard import shot_review, theater_semantics

    if before is None:
        return
    kinds = {
        "palette": ("materials", "color_script"),
        "lighting_setup": ("lights", "world", "lighting_design"),
        "framing": ("camera_name", "keyframes", "lens_mm", "sensor_width_mm", "dof", "framing",
                    "shot_size", "movement", "subject_id"),
        "timing": ("start", "end", "beats", "transition_out"),
    }
    locks = {key for row in (before, spec.get("art_direction") or {})
             for key, locked in row.get("locks", {}).items() if locked}
    if any(before.get("locks", {}).get(key) and not candidate.get("locks", {}).get(key) for key in locks):
        raise ProduceError("Keep the current scene locks")
    for key in locks & {"palette", "lighting_setup"}:
        if _pick(before, kinds[key]) != _pick(candidate, kinds[key]):
            raise ProduceError(f"Scene is locked: {key}")
    shared_changed = scene_plan.shared_checksum(before) != scene_plan.shared_checksum(candidate)
    old = {row["id"]: row for row in before["shots"]}
    new = {row["id"]: row for row in candidate["shots"]}
    if "timing" in locks and list(old) != list(new):
        raise ProduceError("Shot order and timing are locked")
    for shot_id, shot in old.items():
        updated = new.get(shot_id)
        if (updated == shot and not shared_changed
                and theater_semantics.state_window(before, shot) == theater_semantics.state_window(candidate, updated)):
            continue
        shot_review.assert_unlocked(work_id, shot_id, scene_plan.checksum(shot))
        if shot.get("locked"):
            raise ProduceError(f"Shot is locked: {shot_id}")
        local = {key for key, locked in shot.get("locks", {}).items() if locked}
        if updated is None and (locks or local):
            raise ProduceError(f"Cannot remove locked shot: {shot_id}")
        if updated is not None and (
                any(not updated.get("locks", {}).get(key) for key in local)
                or any(_pick(shot, kinds[key]) != _pick(updated, kinds[key])
                       for key in (locks | local) & {"framing", "timing"})):
            raise ProduceError(f"Cannot modify locked shot fields: {shot_id}")
        for key in local & {"palette", "lighting_setup"}:
            if _pick(before, kinds[key]) != _pick(candidate, kinds[key]):
                raise ProduceError(f"Shot is locked: {shot_id} {key}")


def _accepted(work_id, take, spec, candidate, bundle):
    from clapperboard import object_continuity, shot_review

    run = work.run_dir(work_id, take)
    config = shot_review.configuration(run)
    renderer = config["plugins"]["renderer"]
    checksum = scene_plan.checksum(candidate)
    job_id = f"{work_id}-{take}-delivery"
    folder = work.output_dir(spec, run, {"job_id": job_id}, "delivery").resolve()
    path = work.external_path(folder, "receipt.json")
    raw = path.read_bytes()
    receipt = json.loads(raw)
    receipt_sha256 = hashlib.sha256(raw).hexdigest()
    approval = receipt.get("approval") or {}
    decision, authority, field = _user_acceptance(work_id, path, receipt, receipt_sha256)
    job = work.external_path(run, "delivery.job.json")
    job_data = visual.load(job)
    protected = {shot["id"]: objects for shot in candidate["shots"]
                 if (objects := object_continuity.for_shot(candidate, shot["id"]))}
    recorded = {row["id"]: row["object_continuity"] for row in renderer.get("shots", [])
                if row.get("object_continuity")}
    bindings = {"scene": scene_builder.SCENE, "storyboard": scene_builder.STORYBOARD,
                "scene_plan": scene_builder.PLAN, "scene_build": scene_builder.BUILD}
    if (renderer.get("plan_sha256") != checksum or receipt.get("job_id") != job_id or protected != recorded
            or any(renderer.get(key, {}).get("sha256") != sha256(bundle / filename)
                   for key, filename in bindings.items())
            or receipt.get("job_sha256") != sha256(job)
            or receipt.get("plugins") != config["plugins"] or job_data.get("plugins") != config["plugins"]
            or job_data.get("approval") != approval or receipt.get("work") != work_id
            or receipt.get("operation_id") != spec["operation_id"]
            or receipt.get("technical_qc", {}).get("pass") is not True
            or not isinstance(decision, dict) or decision.get("status") != "ACCEPTED"
            or not approval.get("reviewer", "").strip() or not approval.get("status_by_level")
            or any(status != "PASS" for status in approval["status_by_level"].values())):
        raise ProduceError("The exact candidate needs adopted and user-accepted delivery evidence")
    for kind in ("video", "cover"):
        item = receipt["outputs"][kind]
        output = Path(item["path"]).resolve()
        if not output.is_relative_to(folder) or not output.is_file() or sha256(output) != item["sha256"]:
            raise ProduceError(f"Candidate acceptance is stale: {kind}")
    proof = {"take": take, "receipt_sha256": receipt_sha256}
    if authority != path:
        proof["user_review"] = {"field": field, "sha256": scene_plan.checksum(decision)}
    return proof


def propose(work_id, bundle, base, take):
    spec = work.manifest(work_id)
    folder = work.manifest_path(work_id).parent.resolve()
    production = spec["production"] | _publication_path(folder, bundle)
    active = snapshot(work_id)
    if active["sha256"] != base:
        raise ProduceError("Snapshot changed; read and propose against the current version")
    source = _bundle(work_id, spec, production)
    candidate = _snapshot(work_id, view(work_id, spec=spec, source=source), None)
    data = {"base": base, "base_authority": active["authority_sha256"],
            "plan_sha256": scene_plan.checksum(source[1]), "bundle": bundle, "take": take,
            "candidate": candidate["sha256"]}
    report = {"diff": difference(active, candidate)}
    key = director_receipts.key(work_id, PROPOSAL, data)
    previous = director_receipts.load(work_id, key)
    if previous is None:
        report["source_git"] = git_commit(work.ROOT)
        director_receipts.save(work_id, key, PROPOSAL, data, report, create_only=True)
    else:
        report = previous["report"]
    return data | report | {"receipt": key}


def _publish(work_id, base, bundle, plan_sha256, *, take, base_authority=None, restore_ref=None):
    from clapperboard import director_providers
    from clapperboard.produce import _lock_guard, write_json

    path = work.manifest_path(work_id)
    folder = path.parent.resolve()
    with director_providers.active(work_id), path.with_name(".director.guard").open("a+b") as guard:
        _lock_guard(guard)
        spec = work.manifest(work_id)
        current_source = context_refs.source(work_id, spec)
        before = _snapshot(work_id, view(work_id, spec=spec, source=current_source), None)
        production = spec["production"] | _publication_path(folder, bundle)
        source = _bundle(work_id, spec, production)
        candidate = source[1]
        if scene_plan.checksum(candidate) != plan_sha256:
            raise ProduceError("The candidate bundle no longer matches the proposal")
        after = _snapshot(work_id, view(work_id, spec=spec, source=source), None)
        proof = _accepted(work_id, take, spec, candidate, source[0].parent)
        if restore_ref:
            proof["restored_snapshot"] = restore_ref
        change = difference(before, after)
        intent = {"expected": base, "target": after["authority_sha256"], "plan_sha256": plan_sha256,
                  "bundle": bundle, "take": take, "restore": restore_ref}
        receipt = director_receipts.key(work_id, PUBLICATION, intent)
        previous = director_receipts.load(work_id, receipt)
        if current_source[0] == source[0] and previous and previous["task"] == PUBLICATION:
            return previous["report"] | {"receipt": receipt, "status": "COMMITTED"}
        if (before["sha256"] != base and
                (base_authority is None or before["authority_sha256"] != base_authority)):
            raise ProduceError("Snapshot changed; read and propose against the current version")
        _protect(work_id, spec, current_source[1], candidate)
        _rights(current_source[1], candidate)
        if not restore_ref and current_source[1]:
            events = current_source[1].get("object_continuity", {}).get("changes", [])
            if candidate.get("object_continuity", {}).get("changes", [])[:len(events)] != events:
                raise ProduceError("Existing theater events are immutable; use context restore for history")
        pinned = work.external_path(source[0].parent, path.name)
        pinned_spec = visual.load(pinned)
        if _pick(pinned_spec, ("work_id", "operation_id", "locked")) != _pick(spec, ("work_id", "operation_id", "locked")):
            raise ProduceError("The bundle production spec differs from the locked work")
        report = {"diff": change, "snapshot_sha256": after["sha256"], "proof": proof,
                  "source_git": previous["report"]["source_git"] if previous else git_commit(work.ROOT)}
        # The intent exists before the atomic manifest switch. An interrupted retry
        # checks the active bundle before reporting that the publication succeeded.
        director_receipts.save(work_id, receipt, PUBLICATION, intent, report, create_only=True)
        sources = [row for row in spec.get("sources", []) if row["role"] != "production_spec"]
        sources.append({"role": "production_spec", "path": str(pinned), "sha256": sha256(pinned)})
        updated = spec | {"production": production, "sources": sources}
        updated.pop("director_provenance", None)
        pinned_provenance = pinned_spec.get("director_provenance") or {}
        if pinned_provenance.get("plan_sha256") == plan_sha256:
            updated["director_provenance"] = pinned_provenance
        write_json(path, updated)
        return report | {"receipt": receipt, "status": "COMMITTED"}


def commit(work_id, proposal):
    saved = director_receipts.load(work_id, proposal)
    if not saved or saved["task"] != PROPOSAL:
        raise ProduceError("Unknown or invalid theater proposal")
    data = saved["plan"]
    return _publish(work_id, data["base"], data["bundle"], data["plan_sha256"], take=data["take"],
                    base_authority=data["base_authority"])


def restore(work_id, target, base, take):
    from clapperboard import shot_review

    data = _saved(work_id, target)
    if data["frame"] is not None or not data.get("plan_sha256"):
        raise ProduceError("Restore requires a saved whole-theater snapshot with a built plan")
    renderer = shot_review.configuration(work.run_dir(work_id, take))["plugins"]["renderer"]
    if renderer.get("plan_sha256") != data["plan_sha256"]:
        raise ProduceError("Take does not match the saved snapshot's scene plan")
    folder = work.manifest_path(work_id).parent.resolve()
    pinned = Path(renderer.get("scene_plan", {}).get("path", ""))
    if (pinned.name != scene_builder.PLAN or pinned.resolve() != pinned
            or pinned.parent.parent != folder / "scene-builds"):
        raise ProduceError("Take does not pin a scene-builds bundle inside this work")
    if Path(renderer.get("scene", {}).get("path", "")) != pinned.with_name(scene_builder.SCENE):
        raise ProduceError("Take scene pin does not match its plan bundle")
    return _publish(work_id, base, pinned.parent.relative_to(folder).as_posix(), data["plan_sha256"],
                    take=take, restore_ref=target)

OPERATIONS = {
    "search": "Search the work and existing knowledge indexes",
    "read": "Read an exact reference from its authority",
    "snapshot": "Fingerprint the current theater or a frame",
    "diff": "Compare saved or current fingerprints",
    "propose": "Record a candidate scene bundle without activating it",
    "commit": "Activate an adopted and accepted candidate",
    "restore": "Activate an earlier saved scene bundle without rerendering",
    "understand": "Read intention, expected state, observations and acceptance",
    "rehearse": "Validate and calculate proposed event transitions without rendering",
    "compare": "Compare alternative rehearsal drafts on the same authority",
    "affected": "Find dependent working sets from a snapshot difference",
    "migrate": "Map one historical snapshot to the stable source fingerprint",
    "prop-adopt": "Record a persistent prop batch with its primary director T2 review",
    "prop-prepare": "Extract continuity props from the active film and review their assets and event timing",
    "prop-gate": "Verify production assets, timed controls and adopted prop authority before generation",
    "prop-scope": "Read and verify adopted prop constraints for a single shot",
}


def dispatch(argv):
    import argparse
    from clapperboard import theater_semantics

    operation = argv[0]
    parser = argparse.ArgumentParser(prog=f"clapperboard context {operation}", description=OPERATIONS[operation])
    if operation == "read":
        parser.add_argument("ref")
    else:
        parser.add_argument("work")
    if operation in {"read", "snapshot", "understand"}:
        parser.add_argument("--frame", type=int)
    if operation == "search":
        parser.add_argument("--query", default="")
        parser.add_argument("--kind")
        parser.add_argument("--limit", type=int, choices=range(1, 101), default=30, metavar="1–100")
    elif operation == "snapshot":
        parser.add_argument("--take", help="Index verified evidence from this take for review")
        parser.add_argument("--save", action="store_true", help="Keep this fingerprint in an existing work receipt")
    elif operation in {"diff", "affected"}:
        parser.add_argument("before")
        parser.add_argument("after", nargs="?")
    elif operation == "migrate":
        parser.add_argument("source", help="Saved snapshot SHA-256")
        parser.add_argument("--save", action="store_true")
    elif operation == "understand":
        parser.add_argument("--shot")
        parser.add_argument("--take")
        parser.add_argument("--expect", help="Expand only if the version and dependency hash still matches")
        parser.add_argument("--observation", help="Checkout-relative pinned Observed receipt.json")
    elif operation in {"rehearse", "compare"}:
        parser.add_argument("draft_files", nargs=1 if operation == "rehearse" else "+", type=Path)
    elif operation == "propose":
        parser.add_argument("bundle", help="Existing relative scene-builds directory")
        parser.add_argument("--base", required=True, help="Expected current snapshot SHA-256")
        parser.add_argument("--take", required=True, help="Take carrying adoption and user acceptance")
    elif operation == "commit":
        parser.add_argument("proposal")
    elif operation == "restore":
        parser.add_argument("target")
        parser.add_argument("--base", required=True, help="Expected current snapshot SHA-256")
        parser.add_argument("--take", required=True, help="Accepted take of the saved scene bundle")
    elif operation == "prop-adopt":
        parser.add_argument("draft_file", type=Path)
        parser.add_argument("review_key")
    elif operation == "prop-prepare":
        parser.add_argument("--timeout", type=int, default=180)
        parser.add_argument("--extract-only", action="store_true")
    elif operation == "prop-gate":
        parser.add_argument("--shot")
    elif operation == "prop-scope":
        parser.add_argument("shot")
        parser.set_defaults(verify=True)
    args = vars(parser.parse_args(argv[1:]))
    if "work" in args:
        args["work_id"] = args.pop("work")
    method = {"search": search, "read": read, "snapshot": snapshot, "diff": diff,
              "propose": propose, "commit": commit, "restore": restore,
              "understand": theater_semantics.understand, "rehearse": theater_semantics.rehearse,
              "compare": theater_semantics.compare, "affected": theater_semantics.affected,
              "migrate": migrate, "prop-adopt": theater_semantics.adopt_props,
              "prop-scope": theater_semantics.prop_scope, "prop-prepare": theater_semantics.prepare_props,
              "prop-gate": theater_semantics.generation_props}[operation]
    try:
        if "draft_files" in args:
            drafts = [visual.load(path) for path in args.pop("draft_files")]
            args.update({"draft": drafts[0]} if operation == "rehearse" else {"drafts": drafts})
        result = method(**args)
    except (OSError, ValueError, ProduceError, KeyError, TypeError) as exc:
        parser.exit(1, f"context {operation}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
