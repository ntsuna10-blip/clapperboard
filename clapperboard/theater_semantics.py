"""Task-scoped semantic projections of the theater's existing authorities."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path

from clapperboard import (context_refs, object_continuity, scene_plan, shot_review, storyboard_renderer,
                         theater, visual, work)
from clapperboard.produce import ProduceError, sha256

EDITION = 1
STATE_FIELDS = ("visible", "location", "rotation_deg")
UNKNOWN = {"status": "UNKNOWN"}
PRODUCT_FIELDS = ("sku", "packaging_sha256")


def _pin(row):
    return {"ref": row["ref"], "sha256": row["sha256"]} | theater._pick(row, ("payloads",))


def _selected(shots, shot_id, frame):
    if shot_id:
        matches = [shot for shot in shots if shot["id"] == shot_id]
    elif frame is not None:
        matches = [shot for shot in shots if shot.get("start", shot.get("start_frame")) <= frame
                   < shot.get("end", shot.get("end_frame", -1) + 1)]
    else:
        matches = list(shots)
    if (shot_id or frame is not None) and not matches:
        raise ProduceError("The requested shot or frame has no authority in this theater")
    return matches


def _range(shot):
    return (shot.get("start", shot.get("start_frame")), shot.get("end", shot.get("end_frame", -1) + 1))


def _effective_events(events, start, end):
    prior = {}
    interior = []
    for event in events:
        if event["frame"] >= end:
            break
        if event["frame"] <= start:
            for key in STATE_FIELDS:
                if key in event:
                    prior[key] = event
        else:
            interior.append(event)
    unique = {event["frame"]: event for event in (*prior.values(), *interior)}
    return [unique[frame] for frame in sorted(unique)]


def state_window(plan, shot):
    if not shot:
        return {}
    start, end = _range(shot)
    contract = object_continuity.for_shot(plan, shot["id"])
    states = object_continuity.at_frame(contract, start)
    result = {name: {"initial": state,
                     "changes": [theater._pick(event, ("frame", *STATE_FIELDS, "event")) for event in item["changes"]
                                 if start < event["frame"] < end]}
              for name, item in contract.items() if (state := states.get(name)) is not None}
    renderer_shot = {"start_frame": start, "end_frame": end - 1, "object_continuity": contract}
    carried = storyboard_renderer.cross_shot_state_sha256(renderer_shot, object_continuity.for_shot(plan))
    if carried is not None:
        result["$cross_shot_state_sha256"] = carried
    for entry in plan.get("object_continuity", {}).get("objects", ()):
        if entry["id"] in result and "reference_views" in entry:
            result[entry["id"]]["reference_views"] = entry["reference_views"]
    return result


def _product_key(product):
    return tuple(product[field] for field in PRODUCT_FIELDS)


def _inventory(contract, frame, products):
    return [row for row in object_continuity.inventory_at_frame(contract, frame) if _product_key(row) in products]


def _event_id(identity, event):
    return event.get("event_id") or f"{identity}~{event['frame']}"


def dependencies(work_id, shot, rows, contract, full_contract):
    """Return the references actually read to explain this shot."""
    ref = context_refs.reference
    shot_id = shot["id"]
    start, end = _range(shot)
    identities = set(contract)
    # Units carrying the same packaging can affect the reported stock even
    # when the shot's visibility/protection contract omits those units.
    products = {_product_key(item["base"]["product"]) for item in contract.values() if "product" in item["base"]}
    identities.update(identity for identity, item in full_contract.items()
                      if (product := item["base"].get("product")) and _product_key(product) in products)
    if shot.get("subject_id"):
        identities.add(shot["subject_id"])
    for key in ("focus_target", "rack_to"):
        target = shot.get("dof", {}).get(key)
        if isinstance(target, str):
            identities.add(target)
    refs = {ref(kind, work_id) for kind in ("scene", "world")}
    refs.add(ref("shot", work_id, shot_id))
    refs.update(key for key, row in rows.items() if row["kind"] == "event"
                and ref("shot", work_id, shot_id) in row["relations"])
    for name in identities:
        object_ref = ref("object", work_id, name)
        refs.add(object_ref)
        refs.update(rel for rel in rows.get(object_ref, {}).get("relations", ())
                    if rel.startswith(("asset:", "material:", "object:")))
        for event in _effective_events(contract.get(name, {}).get("changes", ()), start, end):
            refs.add(ref("event", work_id, _event_id(name, event)))
    refs.update(key for key, row in rows.items() if row["kind"] == "event" and "event" in row["value"]
                and row["value"]["id"] in identities and row["value"]["frame"] < end)
    while True:
        parents = {rel for item in refs if item.startswith("object:")
                   for rel in rows.get(item, {}).get("relations", ())
                   if rel.startswith(("asset:", "material:", "object:"))}
        if parents <= refs:
            break
        refs.update(parents)
    return sorted(refs & rows.keys())


def _critical(row):
    """Extract identity and control records as structured facts."""
    value = row["value"]
    if not isinstance(value, dict):
        return {}
    keys = ("id", "quantity", "count", "locks", "locked", "license", "source", "role",
            "asset_sha256", "parent", "parent_id")
    result = theater._pick(value, keys)
    if isinstance(value.get("asset"), dict):
        result["asset"] = theater._pick(value["asset"], ("sha256", "license", "source", "collection", "object"))
    if row["kind"] == "world":
        result.pop("locked", None)
        result["locks"] = theater._pick(value.get("locked", {}), ("frames", "fps", "width", "height"))
        direction = value.get("art_direction") or {}
        if direction.get("locks"):
            result["art_locks"] = direction["locks"]
    return result


def working_set(work_id, shots, plan, rows, *, frame=None):
    """Project shared facts once and point each selected shot to the parts it uses."""
    facts, scope, states = {}, {}, {}
    full_contract = object_continuity.for_shot(plan or {})
    for shot in shots:
        shot_id = shot["id"]
        start, end = _range(shot)
        if start is None:
            continue
        at = start if frame is None else frame
        if not start <= at < end:
            raise ProduceError("Requested frame is outside the selected shot")
        contract = object_continuity.for_shot(plan or {}, shot_id)
        refs = dependencies(work_id, shot, rows, contract, full_contract)
        for ref in refs:
            facts.setdefault(ref, _pin(rows[ref]) | {"critical": _critical(rows[ref])})
        item = {"edit_range": [start, end], "at_frame": at, "dependencies": refs}
        if contract:
            expected = object_continuity.at_frame(contract, at)
            key = scene_plan.checksum(expected)
            states.setdefault(key, expected)
            item["expected_state_sha256"] = key
            products = {_product_key(state["product"]) for state in expected.values() if "product" in state}
            if products:
                item["inventory"] = _inventory(full_contract, at, products)
        scope[shot_id] = item
    result = {"edition": EDITION, "work": work_id, "shots": scope, "facts": facts, "states": states}
    return result | {"sha256": scene_plan.checksum(result)}


def persistent_authority(work_id, plan, rows, frame):
    states = object_continuity.at_frame(object_continuity.for_shot(plan or {}), frame)
    if not states:
        return {}
    objects = {}
    for identity, state in states.items():
        entry = rows[context_refs.reference("object", work_id, identity)]
        links = {rows[ref]["kind"]: _pin(rows[ref]) for ref in entry["relations"]
                 if ref in rows and rows[ref]["kind"] in ("asset", "material")}
        objects[identity] = {"object": _pin(entry), "state": state, **links,
                             **theater._pick(entry, ("reference_views",)),
                             **theater._pick(entry["value"], ("parent", "primitive", "rig", "physics"))}
    return {"edit_frame": frame, "objects": objects}


def reference_views(work_id, spec, plan):
    """Resolve view-specific authority using the existing adopted-anchor resolver."""
    from clapperboard import art_direction

    entries = [row for row in plan.get("object_continuity", {}).get("objects", ()) if row.get("reference_views")]
    if not entries:
        return {}
    anchors = dict(context_refs.anchor_rows(art_direction.active(spec)))
    objects = {}
    for entry in entries:
        views = {}
        for view in entry["reference_views"]:
            name = view["anchor"]
            ref = context_refs.reference("anchor", work_id, name)
            if (view["view"] in views or name not in anchors or anchors[name]["kind"] != "prop"
                    or anchors[name]["sha256"] != view["sha256"]):
                raise ProduceError(f"{entry['id']}: reference views need unique views and matching adopted prop anchors")
            if context_refs.resolve(ref)["status"] != "OK":
                raise ProduceError(f"{entry['id']}: prop anchor evidence changed: {name}")
            views[view["view"]] = {"ref": ref, "sha256": view["sha256"]}
        objects[entry["id"]] = views
    return objects


def prop_visibility(plan, expected, observed, *, at_frame=None):
    """Project only verified independent pass evidence at the requested frame."""
    contract = object_continuity.for_shot(plan or {})
    shots = {}
    for shot, scope in expected.items():
        geometry = next((row for row in observed if row.get("shot") == shot and row["modality"] == "geometry"
                         and (at_frame is None or row["edit_frame"] == at_frame)), None)
        frame = geometry["edit_frame"] if geometry else scope["at_frame"]
        states = object_continuity.at_frame(contract, frame)
        objects = {name: {"status": "UNMEASURED" if row["visible"] else "AUTHORED_HIDDEN"}
                   for name, row in states.items()}
        if geometry:
            from io import BytesIO
            from PIL import Image

            for matte in geometry["controls"]["masks"].values():
                members = matte.get("members", ())
                if len(members) != 1 or members[0] not in objects:
                    continue
                name = members[0]
                raw = Path(matte["path"]).read_bytes()
                if visual.digest(raw) != matte["sha256"]:
                    raise ProduceError("Object Cryptomatte changed during theater readback")
                with Image.open(BytesIO(raw)) as image:
                    pixels = sum(image.convert("L").histogram()[1:])
                projection = geometry["objects"].get(name, {})
                bounds = projection.get("bounds_xyxy")
                outside = bounds is not None and (min(bounds[2:]) <= 0 or max(bounds[:2]) >= 1)
                if not states[name]["visible"]:
                    status = "CONTRADICTS_HIDDEN" if pixels else "AUTHORED_HIDDEN"
                else:
                    status = "VISIBLE" if pixels else "OUT_OF_FRAME" if outside else "NO_VISIBLE_PIXELS"
                objects[name] = {"status": status, "pixels": pixels, "matte_sha256": matte["sha256"],
                                 "bounds_xyxy": bounds, "ray_visible_fraction": projection.get("ray_visible_fraction")}
        shots[shot] = {"edit_frame": frame, "objects": objects}
        if geometry:
            shots[shot]["source_rgb_sha256"] = geometry["source_rgb_sha256"]
    return shots


def transport_facts(summary):
    """Keep exact control facts missing from the existing shot prompt."""
    selected = {}
    for ref, fact in summary["facts"].items():
        if ref.startswith(("world:", "scene:", "shot:", "event:", "material:")):
            continue
        relevant = theater._pick(fact["critical"], ("quantity", "count", "license", "locks", "locked"))
        alert = {identity: proof for identity, proof in fact.get("payloads", {}).items() if proof != "VERIFIED"}
        if relevant or alert:
            selected[ref] = relevant | ({"asset_payload": alert} if alert else {})
    return selected


def _authority(work_id, shot_id=None, frame=None):
    spec = work.manifest(work_id)
    source = context_refs.source(work_id, spec)
    selected = _selected(source[2], shot_id, frame)
    rows = theater.view(work_id, spec=spec, source=source, frame=frame)
    return spec, source, selected, rows


def _causality(plan, selected, work_id, rows):
    """Expose ordered state transitions; proximity alone conveys no story causation."""
    if not plan or not selected:
        return {"edges": [], "transitions": []}
    scoped = {identity for shot in selected for identity in object_continuity.for_shot(plan, shot["id"])}
    end = max(_range(shot)[1] for shot in selected)
    contract = object_continuity.for_shot(plan)
    edges, transitions = [], []
    for identity in sorted(scoped):
        last = None
        for event in contract[identity]["changes"]:
            if event["frame"] >= end:
                break
            identifier = _event_id(identity, event)
            if last:
                edges.append({"from": last, "to": identifier, "relation": "ordered_state_transition"})
            transition = {"id": identifier, "object": identity, "edit_frame": event["frame"],
                          "set": theater._pick(event, STATE_FIELDS), "approval": event["approval"]}
            if event.get("event"):
                transition["inventory"] = inventory_transition(contract, identity, event)
                indexed = rows[context_refs.reference("event", work_id, identifier)]
                if beat := indexed["value"].get("story_beat"):
                    transition["story_beat"] = beat
                    edges.append({"from": beat["ref"], "to": identifier, "relation": "authorizes_story_event"})
            transitions.append(transition)
            last = identifier
    return {"edges": edges, "transitions": transitions}


def inventory_transition(contract, identity, change):
    at = change["frame"]
    before = object_continuity.at_frame(contract, at - 1)[identity]["product"]
    after = object_continuity.at_frame(contract, at)[identity]["product"]
    products = {_product_key(before)}
    return {"event": change["event"], "product_before": before, "product_after": after,
            "stock_before_frame": _inventory(contract, at - 1, products),
            "stock_at_frame": _inventory(contract, at, products)}


def _evidence(work_id, take, plan, selected, rows):
    if not take:
        return [], []
    run = work.run_dir(work_id, take)
    try:
        config = shot_review.configuration(run)
    except (OSError, ValueError, ProduceError, KeyError):
        return [{"take": take, "status": "UNAVAILABLE", "source": "render_config.json"}], []
    renderer = config["plugins"]["renderer"]
    current = {shot["id"]: shot for shot in renderer.get("shots", [])}
    observed, accepted = [], []
    for shot in selected:
        identity = shot["id"]
        if identity not in current:
            continue
        source = rows[context_refs.reference("shot", work_id, identity)]
        current_plan_matches = (
            source["sha256"] == current[identity].get("plan_sha256")
            and (not plan or renderer.get("shared_sha256") == scene_plan.shared_checksum(plan))
            and (not plan or current[identity].get("object_continuity", {}) == object_continuity.for_shot(plan, identity))
        )
        try:
            measurement, image = shot_review.evidence(run, config, identity)
            decision = shot_review.accepted(run, config, work_id, take, identity) if current_plan_matches else None
        except (OSError, ValueError, ProduceError, KeyError, TypeError):
            observed.append({"shot": identity, "status": "UNAVAILABLE" if current_plan_matches else "STALE",
                             "modality": "image", "source": _pin(source)})
            continue
        # The sidecar binds an authored expected state to a verified frame.
        # It is not an independent interpretation of the rendered pixels.
        observed.append({"shot": identity, "modality": "image", "path": str(image),
                         "artifact_sha256": measurement["sha256"], "edit_frame": measurement["frame"],
                         "status": "CURRENT" if current_plan_matches else "STALE",
                         "source": _pin(source), "rendered_shot_sha256": current[identity].get("plan_sha256"),
                         "pixel_semantics": UNKNOWN})
        if current_plan_matches:
            from clapperboard import pilot_observed

            passes = pilot_observed.read_geometry(run, config, identity, measurement)
            if passes:
                native = passes["native"]
                geometry = {kind: passes[kind] for kind in ("depth", "normal", "pose", "masks")}
                observed.append({"shot": identity, "modality": "geometry", "path": native["path"],
                                 "artifact_sha256": native["sha256"], "edit_frame": measurement["frame"],
                                 "status": "CURRENT", "source": _pin(source), "objects": passes["objects"],
                                 "source_rgb_sha256": measurement["sha256"], "controls": geometry,
                                 "measurement": "same-camera Blender geometry pass"})
        if decision:
            event = decision["decision"]
            accepted.append({"scope": "shot", "shot": identity, "artifact_sha256": measurement["sha256"],
                             "source_sha256": decision["review_sha256"], "by": event["by"], "at": event["at"]})
    receipt = work.external_path(run.parent, "delivery/receipt.json")
    if not receipt.is_file():
        return observed, accepted
    raw_receipt = receipt.read_bytes()
    saved = json.loads(raw_receipt)
    receipt_sha256 = visual.digest(raw_receipt)
    if (saved.get("schema") != "clapperboard-receipt/1" or saved.get("work") != work_id
            or saved.get("plugins", {}).get("renderer") != renderer):
        return observed, accepted
    plan_ref = rows.get(context_refs.reference("plan", work_id))
    if not plan_ref or renderer.get("plan_sha256") != plan_ref["sha256"]:
        return observed, accepted
    outputs = {}
    for kind, info in saved.get("outputs", {}).items():
        if kind not in ("video", "cover"):
            continue
        raw = Path(info.get("path", ""))
        path = raw.resolve() if raw.is_absolute() else (receipt.parent / raw).resolve()
        if path.is_relative_to(receipt.parent.resolve()) and path.is_file() and sha256(path) == info.get("sha256"):
            outputs[kind] = info["sha256"]
            observed.append({"modality": "video" if kind == "video" else "image", "slot": kind,
                             "artifact_sha256": info["sha256"], "path": str(path),
                             "source": _pin(plan_ref), "source_sha256": receipt_sha256})
    try:
        decision, authority, field = theater._user_acceptance(work_id, receipt, saved, receipt_sha256)
    except (OSError, ValueError, KeyError, TypeError):
        decision, authority, field = None, receipt, ""
    if (isinstance(decision, dict) and decision.get("status") == "ACCEPTED"
            and saved.get("technical_qc", {}).get("pass") is True
            and set(outputs) == {"video", "cover"}):
        evidence = {"scope": "delivery", "artifacts": outputs, "source_sha256": receipt_sha256}
        if authority != receipt:
            evidence["user_review"] = {"field": field, "sha256": scene_plan.checksum(decision)}
        accepted.append(evidence)
    # Use a recorded input only when its payload still exists at the pinned hash.
    audio = (saved.get("inputs") or {}).get("audio")
    if isinstance(audio, dict) and audio.get("path") and audio.get("sha256"):
        path = Path(audio["path"]).resolve()
        if path.is_relative_to(run.parent.resolve()) and path.is_file() and sha256(path) == audio["sha256"]:
            observed.append({"modality": "audio", "path": str(path), "artifact_sha256": audio["sha256"],
                             "source_sha256": receipt_sha256, "source": _pin(plan_ref)})
    return observed, accepted



def index_take(work_id, take, plan, selected, rows):
    """Add optional, verified take evidence and its review consumers to a snapshot."""
    observed, accepted = _evidence(work_id, take, plan, selected, rows)
    ref = context_refs.reference
    run = work.run_dir(work_id, take)
    for row in [*observed, *accepted]:
        if row.get("scope"):
            tag = "decision-" + row["scope"]
        else:
            tag = row.get("slot") or row.get("modality") or "configuration"
        identity = ref("evidence", work_id, take, row.get("shot", "whole"), tag)
        source = row.get("source")
        stable = {key: value for key, value in row.items() if key != "path"}
        parent = source.get("ref") if isinstance(source, dict) else None
        if not parent and row.get("shot"):
            parent = ref("shot", work_id, row["shot"])
        parents = [parent] if parent and parent in rows else []
        if row.get("modality") == "geometry":
            def artifact_pin(value):
                return {key: item for key, item in value.items() if key != "path"}

            controls = row["controls"]
            stable["controls"] = {kind: artifact_pin(controls[kind]) for kind in ("depth", "normal", "pose")}
            stable["controls"]["masks"] = {name: artifact_pin(mask) for name, mask in controls["masks"].items()}
            parents.extend(object_ref for name in sorted(row["objects"])
                           if (object_ref := ref("object", work_id, name)) in rows)
        evidence_path = row.get("path") or str(run / "render_config.json")
        rows[identity] = {"ref": identity, "kind": "evidence", "sha256": scene_plan.checksum(stable),
                          "path": evidence_path, "field": "", "value": row,
                          "relations": parents, "semantic_dependencies": parents}
        if row.get("shot"):
            scope = ref("review-scope", work_id, take, row["shot"])
            review = rows.setdefault(scope, {"ref": scope, "kind": "review-scope",
                                             "path": str(run / "render_config.json"), "field": "",
                                             "relations": [], "semantic_dependencies": list(parents)})
            review["semantic_dependencies"].append(identity)
            review["semantic_dependencies"].sort()
            review["value"] = {"shot": row["shot"], "dependencies": review["semantic_dependencies"]}
            review["sha256"] = scene_plan.checksum(review["value"])



def observed_receipt(work_id, relative, active_path, active_plan, selected):
    """Verify and read the producer's existing Observed receipt without editing it."""
    root = (work.ROOT / "runs" / "works" / work_id).resolve()
    def confined(raw):
        path = (work.ROOT / raw).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ProduceError(f"Observation evidence is missing or outside this work: {raw}")
        return path

    def checked(item):
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ProduceError("Observation pin needs path and sha256")
        path = confined(item["path"])
        if sha256(path) != item.get("sha256"):
            raise ProduceError(f"Observed evidence changed: {item['path']}")
        return path

    if Path(relative).is_absolute() or Path(relative).name != "receipt.json":
        raise ProduceError("Use a checkout-relative Observed receipt.json path")
    path = confined(relative)
    record = visual.load(path)
    if (record.get("schema"), record.get("layer"), record.get("work")) != (
            "clapperboard-observed-review/1", "Observed", work_id):
        raise ProduceError("Observed receipt does not match the work and supported schema")
    authority = record["authority"]
    rendered = {key: checked(authority[key]) for key in ("render_config", "scene", "scene_plan", "scene_build")}
    config = visual.load(rendered["render_config"])
    renderer = config["plugins"]["renderer"]
    historical_plan = visual.load(rendered["scene_plan"])
    if (renderer.get("shared_sha256") != authority.get("shared_sha256")
            or renderer.get("plan_sha256") != scene_plan.checksum(historical_plan)
            or any(renderer.get(key, {}).get("sha256") != authority[key]["sha256"]
                   for key in ("scene", "scene_plan", "scene_build"))):
        raise ProduceError("Observed receipt does not match its pinned render configuration")
    for key in ("contract_frames", "sample_frames"):
        if key in authority:
            checked(authority[key])
    for evidence in record["evidence"].values():
        checked(evidence)
    shots = {row["id"]: row for row in renderer["shots"]}
    for shot_id, pin in authority["shots"].items():
        fields = ("cache_key", "plan_sha256", "start_frame", "end_frame")
        if theater._pick(shots[shot_id], fields) != theater._pick(pin, fields):
            raise ProduceError(f"Observed shot provenance changed: {shot_id}")
    selected_ids = {row["id"] for row in selected}
    is_current = (
        active_plan is not None and active_path.resolve() == rendered["scene_plan"]
        and scene_plan.checksum(active_plan) == renderer["plan_sha256"]
    )
    findings = []
    for finding in record["observations"]:
        scope = finding.get("shots") or ([finding["shot"]] if finding.get("shot") else [])
        if scope and not selected_ids.intersection(scope):
            continue
        for measurement in finding.get("measured", []):
            checked(measurement["rgb"])
            shot = shots[finding["shot"]]
            if not shot["start_frame"] <= measurement["frame"] <= shot["end_frame"]:
                raise ProduceError("Observed frame falls outside its pinned shot")
        findings.append(finding)
    ids = {finding["id"] for finding in findings}
    repairs = []
    for target in record.get("repair_targets", []):
        shot_id = target["shot_id"]
        if shot_id not in selected_ids or target["reason_id"] not in ids:
            continue
        pinned = shots[shot_id]
        if (target.get("expected_cache_key") != pinned["cache_key"]
                or target.get("expected_plan_sha256") != pinned["plan_sha256"]
                or target.get("expected_shared_sha256") != renderer["shared_sha256"]
                or target.get("frames_inclusive") != [pinned["start_frame"], pinned["end_frame"]]):
            raise ProduceError(f"Observed repair no longer matches the pinned shot: {shot_id}")
        repairs.append(target)
    return {"status": "CURRENT" if is_current else "STALE", "kind": "defect_receipt",
            "path": relative, "source_sha256": sha256(path),
            "shared_sha256": renderer["shared_sha256"], "scene_plan_sha256": renderer["plan_sha256"],
            "findings": findings, "repair_targets": repairs if is_current else []}


def understand(work_id, shot=None, take=None, frame=None, *, expect=None, observation=None):
    spec, (plan_path, plan, _), selected, rows = _authority(work_id, shot, frame)
    summary = working_set(work_id, selected, plan, rows, frame=frame)
    observed, accepted = _evidence(work_id, take, plan, selected, rows)
    if observation:
        observed.append(observed_receipt(work_id, observation, plan_path, plan, selected))
    def identity(kind, *sub):
        return context_refs.reference(kind, work_id, *sub)
    scope = {identity("shot", row["id"]): _range(row) for row in selected}
    world = rows[identity("world")]
    art = spec.get("art_direction") or {}
    if art.get("status") == "ADOPTED":
        from clapperboard import art_direction

        version = art_direction.version_hash(art)
        if version and art_direction.direction_hash(art) == version:
            accepted.insert(0, {"scope": "art_direction", "source_sha256": version,
                                "by": art["source"]["adopted_by"], "at": art["source"]["adopted_at"]})
    causal = _causality(plan, selected, work_id, rows)
    story_events = [{"id": row["inventory"]["event"]["id"], "beat": row["story_beat"],
                     "edit_frame": row["edit_frame"]} for row in causal["transitions"] if "story_beat" in row]
    story = {"status": "PARTIAL", "clock": UNKNOWN, "events": story_events} if story_events else UNKNOWN
    audience = {"status": "UNKNOWN", "scripted_disclosures": story_events} if story_events else UNKNOWN
    authority = persistent_authority(work_id, plan, rows, frame if frame is not None else
                                     min((_range(row)[0] for row in selected), default=0))
    data = {
        "edition": EDITION,
        "hierarchy": {"work": _pin(world), "narrative": identity("timeline"),
                      "scene": identity("scene"), "shots": list(scope)},
        "time": {"story": story, "edit": {"fps": spec["locked"]["fps"], "ranges": scope},
                 "production": {"take": take, "acceptance_timestamps": [a["at"] for a in accepted if a.get("at")]}},
        "epistemics": {"characters": UNKNOWN, "audience": audience},
        "causal_order": causal,
        **({"authority": authority, "visibility": prop_visibility(plan, summary["shots"], observed, at_frame=frame)}
           if authority else {}),
        "layers": {
            "Intended": {"source": _pin(world), "premise": spec.get("premise"),
                         "aesthetics": theater._pick(art, ("theme", "visual_language", "camera_style", "locks")),
                         "sound": (plan or {}).get("audio_cues", [])},
            "Expected": summary, "Observed": observed, "Accepted": accepted,
        },
    }
    digest = scene_plan.checksum(data)
    if expect is not None and expect != digest:
        raise ProduceError("The summary's source, evidence or working set changed; expand the current view")
    return data | {"sha256": digest}


def rehearse(work_id, draft):
    """Run explicit predicates against existing state and simulate supported actions without publishing."""
    spec, (_, plan, shots), _, rows = _authority(work_id)
    if plan is None:
        raise ProduceError("An executable rehearsal needs a scene plan")
    base = theater._snapshot(work_id, rows, None)
    if not isinstance(draft, dict) or set(draft) != {"base", "actions"} or draft["base"] != base["sha256"]:
        raise ProduceError("Rehearsal needs the exact current snapshot and an actions list")
    actions = draft["actions"]
    if not isinstance(actions, list) or not 1 <= len(actions) <= 128:
        raise ProduceError("Rehearsal requires 1 to 128 actions")
    candidate = deepcopy(plan)
    changes = (candidate.get("object_continuity") or {}).get("changes")
    if changes is None:
        raise ProduceError("The scene has no object-continuity contract")
    results = []
    last = -1
    for action in actions:
        if not isinstance(action, dict) or set(action) != {"object", "frame", "requires", "set"}:
            raise ProduceError("Each action needs object, frame, requires and set")
        frame = action["frame"]
        if type(frame) is not int or not last <= frame < plan["total_frames"] or frame < 0:
            raise ProduceError("Action frames must be ordered and inside edit time")
        last = frame
        identity = action["object"]
        shot = _selected(shots, None, frame)[0]
        if not isinstance(identity, str):
            raise ProduceError("Action object ID must be a string")
        current = object_continuity.at_frame(object_continuity.for_shot(candidate, shot["id"]), frame).get(identity)
        guards, updates = action["requires"], action["set"]
        if current is None or not isinstance(guards, dict) or not isinstance(updates, dict) or not updates:
            raise ProduceError("Action needs a protected object and supported preconditions for its state changes")
        inventory = "event" in updates
        required = (updates.keys() - {"event"}) | ({"product"} if inventory else set())
        if (not updates.keys() <= {*STATE_FIELDS, "event"} or not required <= guards.keys()
                or not guards.keys() <= {*STATE_FIELDS, "product"}):
            raise ProduceError("Action needs a protected object and supported preconditions for its state changes")
        if any(current.get(key) != value for key, value in guards.items()):
            raise ProduceError(f"Precondition failed for {identity} at frame {frame}")
        if not inventory and all(current.get(key) == value for key, value in updates.items()):
            raise ProduceError(f"Action makes no state change for {identity} at frame {frame}")
        # Temporary placeholders only exercise the authoritative shape validator.
        # A rehearsal never emits a promotable plan or claims director approval.
        change = {"id": identity, "frame": frame, **updates, "approval": {"key": "0" * 64, "sha256": "0" * 64}}
        changes.append(change)
        scene_plan.validate(candidate)
        contract = object_continuity.for_shot(candidate)
        state = object_continuity.at_frame(contract, frame)[identity]
        results.append({"object": identity, "edit_frame": frame, "requires": guards, "transition": updates,
                        "result": theater._pick(state, required),
                        **({"inventory": inventory_transition(contract, identity, change)} if inventory else {})})
    theater._protect(work_id, spec, plan, candidate)
    altered = sorted({row["object"] for row in results})
    windows = [(shot["id"], state_window(plan, shot), state_window(candidate, shot)) for shot in shots]
    reading = [{"ref": context_refs.reference("object", work_id, identity),
                "first_frame": min(row["edit_frame"] for row in results if row["object"] == identity),
                "shots": [shot_id for shot_id, old, new in windows if old.get(identity) != new.get(identity)]}
               for identity in altered]
    before = {}
    edges = []
    for index, item in enumerate(results, start=1):
        item["id"] = f"action-{index}"
        if item["object"] in before:
            edges.append({"from": before[item["object"]], "to": item["id"], "relation": "reads_prior_state"})
        before[item["object"]] = item["id"]
    data = {"base": base["sha256"], "source_plan_sha256": base["plan_sha256"], "outcome": "EXPECTED",
            "transitions": results, "causal_order": edges, "affected": reading, "approved": False}
    return data | {"sha256": scene_plan.checksum(data)}


def compare(work_id, drafts):
    if not 2 <= len(drafts) <= 8:
        raise ProduceError("Compare takes 2 to 8 rehearsal drafts")
    results = []
    for index, draft in enumerate(drafts, start=1):
        try:
            row = rehearse(work_id, draft)
        except (ProduceError, ValueError, TypeError) as exc:
            row = {"outcome": "REJECTED", "reason": str(exc)}
        results.append(row | {"option": index})
    fresh = theater.snapshot(work_id)["sha256"]
    if any(row.get("base", fresh) != fresh for row in results):
        raise ProduceError("The theater changed during comparison")
    return {"base": fresh, "options": results}


def affected(work_id, before, after=None):
    old = theater._saved(work_id, before)
    new = theater._saved(work_id, after) if after else theater.snapshot(work_id, old["frame"], take=old.get("take"))
    delta = theater.difference(old, new)
    changed = set(delta["added"] + delta["removed"] + delta["changed"])
    consumers = defaultdict(set)
    for snapshot in (old, new):
        for ref, entry in snapshot["entries"].items():
            for parent in entry.get("semantic_dependencies", []):
                consumers[parent].add(ref)
    pending = list(changed)
    impacted = set()
    while pending:
        ref = pending.pop()
        for reader in consumers.get(ref, ()):
            if reader not in impacted:
                impacted.add(reader)
                pending.append(reader)
    return delta | {"dependent_refs": sorted(impacted - changed),
                    "shot_working_sets": sorted(ref for ref in impacted | changed if ref.startswith("shot:")),
                    "review_working_sets": sorted(ref for ref in impacted | changed if ref.startswith("review-scope:")),
                    "operator": "Use existing take/cache decisions to schedule any actual rebuild"}
