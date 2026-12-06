"""Compile task-scoped context from the production contracts and existing BM25 corpus."""
from __future__ import annotations

import argparse
import json
import math
import re

from clapperboard import art_direction, context_refs, scene_builder, scene_plan, shot_review, visual, work
from clapperboard.produce import ProduceError, sha256


TASKS = ("art", "direct", "revise", "review", "assemble")
DEFAULT_BUDGET = 1600
TASK_BUDGETS = {"revise": 1240, "review": 1004}  # Lantern v2 legacy wire measurements.
SHOT_SUMMARY = ("id", "description", "start", "end", "start_frame", "end_frame", "camera", "camera_name",
                "locked", "locks", "beats", "shot_size", "framing", "movement", "lens_mm", "sensor_width_mm",
                "subject_id", "dof", "transition_out", "audio_cues")


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def size(text):
    ascii_count = sum(char.isascii() for char in text)
    return {"characters": len(text), "estimated_tokens": math.ceil(ascii_count / 4) + len(text) - ascii_count}


def continuity(shots, index):
    def boundary(shot, end):
        fields = ("id", "description", "shot_size", "framing", "subject_id", "transition_out", "locked", "locks", "beats")
        result = {key: shot[key] for key in fields if key in shot}
        keys = shot.get("keyframes")
        if keys:
            key = keys[-1 if end else 0]
            result["lens_mm"] = key.get("lens_mm", shot.get("lens_mm"))
            result["camera_side_xy"] = [((a > b) - (a < b)) for a, b in zip(key["location"][:2], key["target"][:2])]
        return result

    return {"previous": boundary(shots[index - 1], True) if index else None,
            "following": boundary(shots[index + 1], False) if index + 1 < len(shots) else None}


def _brief_art(direction):
    if not direction:
        return None
    return {key: direction[key] for key in (*art_direction.FIELDS, *art_direction.QUALITY, "procedural_formal",
                                            "element_specs")
            if key in direction} | {
        "audience_brief": art_direction.audience_brief(direction)}


def _scene(plan, selected, art, task):
    if plan is None:
        return {}
    lighting_locked = any((container or {}).get("locks", {}).get("lighting_setup")
                          for container in (plan, art, *selected))
    fields = ("lighting_design", "color_script", "locks", "audio_cues", "motion_graphic")
    if lighting_locked:
        fields += ("world", "lights")
    result = {key: plan[key] for key in fields if plan.get(key) and (not art or plan[key] != art.get(key))}
    if lighting_locked:
        result.update({key: plan[key] for key in ("world", "lights") if key in plan})
    elif not art and "lighting_design" not in result and task != "assemble":
        result["light_cues"] = [{key: light[key] for key in ("id", "kind", "color_rgb", "power") if key in light}
                                for light in plan.get("lights", [])]
    ids = {item.get("subject_id") for item in selected}
    ids.update(target for shot in selected for target in shot.get("dof", {}).values() if isinstance(target, str))
    objects = [item for item in plan["objects"] if item["id"] in ids]
    if objects and task != "assemble":
        result["subjects"] = [{key: item[key] for key in ("id", "material_id", "motion") if key in item}
                              for item in objects]
    return result


def _review_state(work_id, spec, shots, plan, direction):
    """Expose current evidence only; take selection remains an assemble decision."""
    root = work.ROOT / "runs" / "works" / work_id
    current = {row["id"]: scene_plan.checksum(row) for row in shots}
    states = {}
    folder = work.manifest_path(work_id).parent
    board = folder / spec["production"].get("storyboard", "storyboard.json")
    board_sha = sha256(board) if board.is_file() else None
    plan_sha = sha256(context_refs.source(work_id, spec)[0]) if plan is not None else None
    for path in sorted(root.glob("*/render/render_config.json")):
        run = path.parent
        take = run.parent.name
        try:
            config = shot_review.configuration(run)
            renderer = config["plugins"]["renderer"]
            if plan is not None and renderer.get("name") == "comfyui-image-first":
                source = path.parent.parent / "image-first" / "request.json"
                generation = run / "image-first.receipt.json"
                witnessed = (visual.load(source).get("plan_sha256") if source.is_file() else
                             visual.load(generation).get("scene_plan", {}).get("sha256"))
                if witnessed != plan_sha:
                    continue
                if renderer.get("art_direction_sha256") != art_direction.version_hash(direction):
                    continue
            elif plan is None and renderer.get("storyboard", {}).get("sha256") != board_sha:
                continue
            for row in renderer["shots"]:
                shot = row["id"]
                if shot not in current or (plan is not None and "image_first" not in config and row.get("plan_sha256") != current[shot]):
                    continue
                review = shot_review.record_path(run, shot)
                if not review.is_file():
                    continue
                accepted = shot_review.accepted(run, config, work_id, take, shot)
                events = [event for event in visual.load(review)["events"] if event["action"] in {"adopt", "note"}]
                if not events:
                    continue
                event = events[-1]
                if event["representative"] != shot_review.evidence(run, config, shot)[0]:
                    continue
                if shot not in states or event["at"] > states[shot]["at"]:
                    ref = context_refs.reference("review", work_id, take, shot, version=sha256(review))
                    states[shot] = {"at": event["at"], "status": "ADOPTED" if accepted else "PENDING",
                                    "ref": ref, **({"note": event["note"]} if "note" in event else {})}
        except (OSError, ValueError, KeyError, TypeError, ProduceError):
            continue
    return {shot: {key: value for key, value in entry.items() if key != "at"}
            for shot, entry in states.items()}


def conclusion(text):
    return re.split(r"(?<=[。！？])\s*|(?<=[.!?])\s+", text.strip(), maxsplit=1)[0]


def _research(query, required):
    rows = dict((row["prompt"].partition(" ")[0], row) for row in visual.read_records(visual.AUDIENCE_INDEX))
    rounds = list(dict.fromkeys(required + [match["fragment"].partition(" ")[0]
                                            for match in visual.audience_matches(query)[:3]]))
    for name in rounds:
        row = rows.get(name)
        if not row:
            continue
        ref = context_refs.reference("research", name, version=row["sha256"])
        resolved = context_refs.resolve(ref)
        application = next((line.partition("：")[2] for line in row["prompt"].splitlines()
                            if line.startswith("導演應用")), row["prompt"].splitlines()[0])
        yield {"ref": ref, "status": resolved["status"], "conclusion": conclusion(application)}, name in required


def _lessons(query, records, task):
    lessons = {}
    for row in records:
        if not row["id"].startswith("art-lessons:") or visual.prompt_pin_status(row) != "OK":
            continue
        if rubric := row.get("rubric"):
            if rubric["status"] == "VERIFIED" and task in rubric["tasks"]:
                ref = context_refs.reference("lesson", row["sha256"])
                if context_refs.resolve(ref)["status"] == "OK":
                    yield {"ref": ref, "status": "VERIFIED_RUBRIC", "conclusion": row["prompt"]}, True
        else:
            lessons[row["id"]] = row
    for match in visual.search(list(lessons.values()), query, None, None, 2):
        row = lessons[match["id"]]
        yield {"ref": context_refs.reference("lesson", row["sha256"]), "conclusion": conclusion(row["prompt"])}, False


def _summary(shot, task, framing_locked=False):
    if shot.get("locked") or shot.get("locks", {}).get("framing") or framing_locked:
        return shot
    fields = SHOT_SUMMARY if task != "review" else (
        "id", "description", "start", "end", "start_frame", "end_frame", "shot_size", "framing", "movement",
        "lens_mm", "dof", "subject_id", "transition_out", "locked", "locks", "beats", "audio_cues")
    result = {key: shot[key] for key in fields if key in shot}
    movement = result.get("movement")
    if movement and movement.get("motivation") == result.get("description"):
        result["movement"] = {key: value for key, value in movement.items() if key != "motivation"}
    return result


def _geometry_evidence(work_id, take, shot):
    from clapperboard import theater

    ref = context_refs.reference("evidence", work_id, take, shot["id"], "geometry")
    record = theater.read(ref)
    proof = record.get("value", {})
    if record["status"] != "OK" or proof.get("status") != "CURRENT":
        raise ProduceError(f"{shot['id']}: no current geometry evidence for {take}; measure the current pilot")
    pin = ref + "@" + record["sha256"]
    subject_ids = {row["id"] for row in shot.get("visible_subjects", ())}
    subject_ids.update(value for value in (shot.get("subject_id"), shot.get("dof", {}).get("focus_target")) if value)
    objects = {}
    for identity, row in proof["objects"].items():
        if subject_ids and identity not in subject_ids:
            continue
        objects[identity] = {
            "bounds_xyxy": row["bounds_xyxy"],
            "in_frustum_vertices": row["in_frustum_vertices"],
            "ray_visible_fraction": row["ray_visible_fraction"],
            "has_cryptomatte": identity in proof["controls"]["masks"],
        }
    return {"ref": pin, "frame": proof["edit_frame"], "rgb_sha256": proof["source_rgb_sha256"],
            "limitations": "Ray visibility measures geometric first hits, not opacity or perceived recognizability.",
            "objects": objects}


def compile_context(work_id, shot_id=None, task="direct", budget=None, *, spec=None,
                    fresh=False, query=None, records=None, evidence_take=None):
    budget = TASK_BUDGETS.get(task, DEFAULT_BUDGET) if budget is None else budget
    if task not in TASKS or budget < 0:
        raise ValueError("Invalid context task or budget")
    manifest = work.manifest_path(work_id)
    spec = spec if spec is not None else work.manifest(work_id)
    direction = art_direction.active(spec)
    path, plan, shots = context_refs.source(work_id, spec) if not fresh else (None, None, [])
    index = next((i for i, row in enumerate(shots) if row["id"] == shot_id), None)
    if shot_id is not None and index is None:
        raise ProduceError(f"Unknown shot: {shot_id}")
    selected = [shots[index]] if index is not None else shots
    if evidence_take is not None and (index is None or task != "revise"):
        raise ProduceError("Geometry take evidence requires a single-shot revision")
    art = _brief_art(direction)
    references = [context_refs.reference("work", work_id)]
    anchor_entries, asset_entries = [], []
    if direction:
        references.append(context_refs.reference("art", work_id, version=art_direction.version_hash(direction)))
        for name, row in context_refs.anchor_rows(direction):
            ref = context_refs.reference("anchor", work_id, name, version=row["sha256"])
            entry = {"ref": ref, "kind": row["kind"], "name": row.get("name", name)}
            if "crop" in row:
                entry["crop"] = row["crop"]
            try:
                receipt = visual.adopted_reference(manifest.parent / row["receipt"], row["sha256"])
                entry["assets"] = [context_refs.reference("asset", image["sha256"]) for image in receipt["outputs"]]
            except (OSError, ValueError, KeyError, ProduceError):
                entry["status"] = "STALE"
            anchor_entries.append(entry)
            references.extend([ref, *entry.get("assets", [])])
    if plan:
        references.append(context_refs.reference("plan", work_id, version=scene_plan.checksum(plan)))
        build_path = path.with_name(scene_builder.BUILD)
        if build_path.is_file():
            for name, row in sorted(visual.load(build_path).get("assets", {}).items()):
                ref = context_refs.reference("asset", row["sha256"])
                asset_entries.append({"object": name, "ref": ref})
                references.append(ref)
    override = manifest.with_name("scene-assets.json")
    if fresh and override.is_file():
        for name, asset in sorted(visual.load(override).items()):
            item = work.external_path(manifest.parent, asset["path"])
            ref = context_refs.reference("asset", sha256(item))
            asset_entries.append({"object": name, "ref": ref, **{key: value for key, value in asset.items() if key != "path"}})
            references.append(ref)
    scope = shots if index is None else shots[max(0, index - 1) : index + 2]
    references.extend(context_refs.reference("shot", work_id, row["id"], version=scene_plan.checksum(row)) for row in scope)
    content = {"work": work_id, "task": task, "intent": spec.get("premise", spec["title"]), "locked": spec["locked"],
               "adopted_art_direction": art, "anchors": anchor_entries, "assets": asset_entries,
               "open_questions": (direction or {}).get("questions", []), "scene": _scene(plan, selected, art, task),
               "evidence": []}
    if task in {"direct", "revise", "review"}:
        from clapperboard import operational_knowledge

        # Prior same-shot-type recipes and known failures become explicit plan evidence (D5).
        shot_types = [row.get("shot_size") for row in selected]
        basis = operational_knowledge.experience_for_shots(shot_types)
        if basis:
            content["director_experience"] = basis
            references.extend(row["ref"] for row in basis)
        recipes = operational_knowledge.experience_recipes(shot_types)
        if recipes:
            content["director_recipes"] = recipes
            references.extend(ref for recipe in recipes for ref in recipe["refs"])
    from clapperboard import theater

    theater_state, theater_provenance = theater.prompt_state(work_id, spec, (path or manifest, plan, shots), selected)
    if theater_state:
        content["persistent_object_state"] = theater_state
    if evidence_take is not None:
        measured = _geometry_evidence(work_id, evidence_take, selected[0])
        content["geometry_evidence"] = measured
        references.append(measured["ref"])
    locked = spec["locked"]
    if task in {"direct", "revise", "assemble"} and (locked["width"] >= 1280 or locked["height"] > 720):
        from clapperboard.image_first import resolution_profile

        try:
            content["image_first_delivery"] = resolution_profile(locked)
        except ValueError as exc:
            content["image_first_delivery"] = {"limit": str(exc)}
    if plan:
        content["plan_ref"] = next(ref for ref in references if ref.startswith("plan:"))
    if direction:
        content["art_ref"] = next(ref for ref in references if ref.startswith("art:"))
    framing_locked = any((source or {}).get("locks", {}).get("framing") for source in (plan, art))
    if index is not None:
        neighbors = continuity(shots, index)
        content.update(shot=selected[0], read_only_continuity=neighbors)
        locked_neighbors = {row["id"]: _summary(row, task, framing_locked) for row in shots if row["id"] != shot_id
                            and (framing_locked or row.get("locked") or any(row.get("locks", {}).values()))}
        if locked_neighbors:
            content["locked_shots"] = locked_neighbors
            for side, row in neighbors.items():
                if row and row["id"] in locked_neighbors:
                    neighbors[side] = {key: row[key] for key in ("id", "camera_side_xy") if key in row}
                    if "lens_mm" in row and row["lens_mm"] != locked_neighbors[row["id"]].get("lens_mm"):
                        neighbors[side]["lens_mm"] = row["lens_mm"]
            references.extend(context_refs.reference("shot", work_id, row["id"], version=scene_plan.checksum(row))
                              for row in shots if row["id"] in locked_neighbors)
    else:
        content["shots"] = [_summary(row, task, framing_locked) for row in selected]
    if task in {"review", "assemble"}:
        content["shot_review"] = _review_state(work_id, spec, selected, plan, direction)
        references.extend(row["ref"] for row in content["shot_review"].values())
    audience = (art or {}).get("audience_brief", {})
    evidence = audience.get("evidence", {})
    rounds = evidence.get("rounds", []) if isinstance(evidence, dict) else []
    automatic = " ".join([content["intent"], *((art or {}).get(key, "") for key in ("theme", "visual_language")),
                          *(row.get("description", "") for row in selected), *(value for value in audience.values() if isinstance(value, str))])
    from clapperboard import operational_knowledge, style_research

    explicit = re.findall(r"\bR(?:0[1-9]|[1-5][0-9]|60)\b", query or "", re.I)
    research = list(_research(query or automatic, rounds + [token.upper() for token in explicit]))
    records = visual.library(visual.ROOT / "knowledge" / "sources") if records is None else records
    knowledge = [(row, False) for row in operational_knowledge.context_entries(task, query or automatic, work_id=work_id)]
    style = [(row, False) for row in style_research.context_entries(
        task, " ".join(filter(None, (automatic, query))), rounds=rounds)]
    matches = style + research + knowledge + list(_lessons(query or automatic, records, task))
    required_refs = []
    for entry, required in sorted(matches, key=lambda row: not row[1]):
        trial = {**content, "evidence": [*content["evidence"], entry]}
        if required or size(wire(_prompt_context(trial)))["estimated_tokens"] <= budget:
            content = trial
            references.append(entry["ref"])
            if required:
                required_refs.append(entry["ref"])
    summary = [f"{work_id} · {task}" + (f" · {shot_id}" if shot_id else ""), content["intent"]]
    if art:
        summary.extend((art["theme"], art["camera_style"]))
    if selected:
        summary.append("鏡頭 " + "、".join(row["id"] for row in selected))
    summary.extend(f"{entry['ref']} {entry['conclusion']}" for entry in content["evidence"])
    serialized = wire(content)
    counts = size(wire(_prompt_context(content)))
    return {"schema": "clapperboard-context/1", "context": content, "text": "\n".join(summary),
            "sha256": visual.digest(serialized.encode("utf-8")), "references": list(dict.fromkeys(references)),
            "required_evidence": required_refs, "theater": theater_provenance,
            "budget": {"requested_tokens": budget, **counts, "mandatory_exceeds_budget": counts["estimated_tokens"] > budget}}


def provenance(packet):
    result = {"sha256": packet["sha256"], "references": packet["references"], "budget": packet["budget"]}
    return result | ({"theater": packet["theater"]} if packet.get("theater") else {})


def _short_ref(ref):
    key, sep, version = ref.rpartition("@")
    return f"{key}@{version[:12]}" if sep else ref


def _prompt_context(content):
    """Compress transport metadata while keeping the verified, full pins in the receipt."""
    payload = {key: value for key, value in content.items() if value not in (None, {}, [], "")}
    for key in ("plan_ref", "art_ref"):
        if key in payload:
            payload[key] = _short_ref(payload[key])
    if "anchors" in payload:
        # The art reference pins the anchor list; the model needs its original names and usage, not repeated hashes.
        payload["anchors"] = [{key: value for key, value in row.items() if key not in {"ref", "assets"}}
                              for row in payload["anchors"]]
    for key in ("assets", "evidence"):
        if key in payload:
            payload[key] = [row | {"ref": _short_ref(row["ref"])} for row in payload[key]]
    if "persistent_object_state" in payload and "locked_shots" in payload:
        # A revision cannot edit neighboring shots. Keep their timeline and lock
        # metadata here; their camera boundary evidence is already in continuity.
        fields = ("start", "end", "start_frame", "end_frame", "locked", "locks")
        payload["locked_shots"] = {
            shot_id: {key: row[key] for key in fields if key in row}
            for shot_id, row in payload["locked_shots"].items()
        }
    if "shot_review" in payload:
        review = {}
        note_shots = {}
        for shot, row in sorted(payload["shot_review"].items()):
            entry = row | {"ref": _short_ref(row["ref"])}
            note = entry.get("note")
            if note:
                first_shot = note_shots.setdefault(note, shot)
                if first_shot != shot:
                    entry.pop("note")
                    entry["same_note_as"] = first_shot
            review[shot] = entry
        payload["shot_review"] = review
    return payload


def director_request(packet, system, task_fields, following=()):
    """Fit optional evidence against the actual request, including instructions and retries."""
    content = packet["context"]
    if content.keys() & task_fields.keys():
        raise ValueError("Task fields cannot replace compiled context")
    budget = packet["budget"]["requested_tokens"]
    required = set(packet["required_evidence"])
    evidence = content["evidence"]
    kept = [row for row in evidence if row["ref"] in required]

    def assemble(rows):
        body = _prompt_context(content | {"evidence": rows}) | task_fields
        return [{"role": "system", "content": system}, {"role": "user", "content": wire(body)}, *following]

    def measure(messages):
        return size("\n".join(item["content"] for item in messages))

    mandatory = measure(assemble(kept))
    for row in evidence:
        if row["ref"] not in required and measure(assemble([*kept, row]))["estimated_tokens"] <= budget:
            kept.append(row)
    messages = assemble(kept)
    omitted = {row["ref"] for row in evidence} - {row["ref"] for row in kept}
    sent = _prompt_context(content | {"evidence": kept})
    return {"messages": messages, "context_provenance": {
        **({"theater": packet["theater"]} if packet.get("theater") else {}),
        "sha256": visual.digest(wire(sent).encode("utf-8")),
        "references": [ref for ref in packet["references"] if ref not in omitted],
        "budget": {"requested_tokens": budget, **measure(messages),
                   "mandatory_estimated_tokens": mandatory["estimated_tokens"],
                   "mandatory_exceeds_budget": mandatory["estimated_tokens"] > budget}}}


def main(argv):
    from clapperboard import theater

    # Existing work names remain valid; operations have their own arguments.
    if len(argv) > 1 and argv[1] not in {"--task", "--query", "--shot", "--budget"} and argv[0] in theater.OPERATIONS:
        return theater.dispatch(argv)
    if argv and argv[0] == "impact":
        from clapperboard import context_impact

        parser = argparse.ArgumentParser(prog="clapperboard context impact",
                                         description="查詢依賴引用的鏡頭、take、組片與導演任務。")
        parser.add_argument("ref", metavar="REF")
        args = parser.parse_args(argv[1:])
        try:
            result = context_impact.impact(args.ref)
        except (OSError, ValueError, ProduceError) as exc:
            parser.exit(1, f"context: {exc}\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if argv and argv[0] == "resolve":
        parser = argparse.ArgumentParser(
            prog="clapperboard context resolve", description="定址內容引用並核對來源版本。",
            epilog=("引用形式為 KIND:ID，例如 shot:WORK/SHOT、research:R19、asset:SHA256。"
                    "版本引用可在 @ 後填完整 SHA-256 或至少八位小寫十六進位前綴，sha256 欄位回傳完整雜湊。"
                    "STALE 表示目前來源與引用版本或收據證據失配。"
                    "UNVERIFIABLE_UNICODE 表示提示詞 pin 的 Unicode 資料版本不同。"))
        parser.add_argument("ref", metavar="REF")
        args = parser.parse_args(argv[1:])
        try:
            result = context_refs.resolve(args.ref)
        except ValueError as exc:
            parser.exit(1, f"context: {exc}\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    parser = argparse.ArgumentParser(
        prog="clapperboard context", description="產生任務所需的 JSON 上下文與摘要。",
        epilog=("導演送出前按整組訊息的估計用量篩選選讀證據，必要內容照送。"
                "收據記錄估計用量及必要內容是否超出預算。"
                "用 context resolve REF 定址來源，或用 context impact REF 查詢依賴。"))
    parser.epilog += " Theater: " + ", ".join(theater.OPERATIONS) + "."
    parser.add_argument("work")
    parser.add_argument("--shot")
    parser.add_argument("--task", choices=TASKS, default="direct")
    parser.add_argument("--query", help="本次需要的藝術方法或研究 ID")
    parser.add_argument("--budget", type=int, metavar="N",
                        help=(f"估計 token 預算。revise 預設 {TASK_BUDGETS['revise']:,}，"
                              f"review 預設 {TASK_BUDGETS['review']:,}，其他任務預設 {DEFAULT_BUDGET:,}。"))
    args = parser.parse_args(argv)
    try:
        packet = compile_context(args.work, args.shot, args.task, args.budget, query=args.query)
    except (OSError, ValueError, KeyError, ProduceError) as exc:
        parser.exit(1, f"context: {exc}\n")
    print(json.dumps(packet, ensure_ascii=False, indent=2))
    return 0
