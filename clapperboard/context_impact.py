"""Trace existing source hashes, take dependencies and cut selections without writing state."""
from pathlib import Path
import json

from clapperboard import art_direction, context_refs, scene_builder, scene_plan, visual, work
from clapperboard.produce import ProduceError, sha256


DATA_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, ProduceError)


def _checked_pointer(pointer):
    path = Path(pointer["path"])
    raw = path.read_bytes()
    if visual.digest(raw) != pointer["sha256"]:
        return None
    return json.loads(raw)


def _receipt_inputs(receipt, seen):
    for ref in receipt.get("references", []):
        if ref.get("sha256"):
            yield ref["sha256"]
        if ref.get("receipt_sha256"):
            yield ref["receipt_sha256"]
        path = ref.get("receipt")
        if path and path not in seen:
            seen.add(path)
            try:
                child = _checked_pointer({"path": path, "sha256": ref["receipt_sha256"]})
                if child is not None:
                    yield from _receipt_inputs(child, seen)
            except DATA_ERRORS:
                continue


def _scene_input(run, renderer, receipt):
    pointer = renderer.get("scene_plan") or receipt.get("scene_plan")
    batch = run.parent / "image-first" / "request.json"
    if not pointer and batch.is_file():
        request = visual.load(batch)
        pointer = {"path": request["plan"], "sha256": request["plan_sha256"]}
    return _checked_pointer(pointer) if pointer else None


def _take_dependencies(root, predicate, kind, target_shot):
    takes = {}
    for path in sorted(root.glob("*/render/render_config.json")):
        run = path.parent
        try:
            config = visual.load(path)
            renderer = config["plugins"]["renderer"]
            shots = renderer["shots"]
            receipt_path = run / "image-first.receipt.json"
            motion = config.get("image_first")
            receipt = visual.load(receipt_path) if motion else {}
            plan = _scene_input(run, renderer, receipt) if kind in {"plan", "shot"} else None
            saved_board = _checked_pointer(renderer["storyboard"]) if kind == "shot" and plan is None else None
            source_rows = {row["id"]: row for row in (plan or saved_board or {}).get("shots", [])}
            matching = {}
            cursor = 0
            for row in shots:
                shot = row["id"]
                first, last = cursor, cursor + row["end_frame"] - row["start_frame"] + 1
                cursor = last
                if motion:
                    installed = motion.get("shots", {motion.get("shot"): motion}).get(shot)
                    if not installed or sha256(receipt_path) != installed["receipt_sha256"]:
                        continue
                affected = predicate(kind == "work")
                if kind == "shot" and shot == target_shot:
                    checksum = row.get("plan_sha256")
                    if not checksum and shot in source_rows:
                        checksum = scene_plan.checksum(source_rows[shot])
                    affected = predicate(checksum)
                elif kind == "art":
                    affected = predicate(renderer.get("art_direction_sha256"))
                elif kind == "plan":
                    affected = predicate(renderer.get("plan_sha256") or (scene_plan.checksum(plan) if plan else None))
                elif kind in {"asset", "anchor"}:
                    affected = kind == "asset" and any(predicate(asset.get("sha256")) for asset in renderer.get("assets", {}).values())
                    if not affected and motion:
                        authored = receipt
                        if "shots" in receipt:
                            info = receipt["shots"].get(shot, {})
                            authored = _checked_pointer({"path": info["receipt"], "sha256": info["sha256"]}) if info else {}
                        affected = authored is not None and any(predicate(digest) for digest in _receipt_inputs(authored, set()))
                    if not affected and kind == "asset" and motion:
                        affected = any(predicate(digest) for digest in installed["frames"])
                if affected:
                    matching[shot] = (first, last)
            if matching:
                takes[run] = matching
        except DATA_ERRORS:
            continue
    return takes


def _cuts(root, takes, kind, predicate, review_path=None, review_shot=None):
    for path in sorted(root.glob("assembly/*/cut.json")):
        try:
            cut = visual.load(path)
            linked_review = kind == "review" and predicate(cut.get("approval_evidence", {}).get(review_path))
            affected = []
            for index, clip in enumerate(cut["clips"]):
                source = clip["source"]
                take = takes.get(Path(source["take"]).resolve(), {}) if "take" in source else {}
                bounds = clip["range"]
                if linked_review and "take" in source and Path(review_path).is_relative_to(Path(source["take"])):
                    rows = visual.load(Path(source["take"]) / "render_config.json")["plugins"]["renderer"]["shots"]
                    cursor = 0
                    for row in rows:
                        end = cursor + row["end_frame"] - row["start_frame"] + 1
                        if row["id"] == review_shot:
                            take = {review_shot: (cursor, end)}
                            break
                        cursor = end
                if (any(start < bounds["out"] and bounds["in"] < end for start, end in take.values())
                        or (kind == "asset" and any(predicate(value) for value in source.get("sha256", {}).values()))):
                    affected.append(index)
            if affected:
                yield {"path": str(path), "clips": affected}
        except DATA_ERRORS:
            continue


def _receipt_consumers(root, kind, parts, version):
    for path in sorted(root.glob("director/*/receipt.json")):
        try:
            row = visual.load(path)
            context = row.get("context") or row.get("report", {}).get("context") or {}
            for ref in context.get("references", []):
                actual_kind, actual_parts, actual_version = context_refs.split(ref)
                if actual_kind != kind:
                    continue
                same = actual_parts == parts and (not version or actual_version.startswith(version))
                if kind in {"asset", "lesson"}:
                    same = actual_parts[0].startswith(parts[0])
                if same:
                    yield {"task": row["task"], "status": row["status"], "path": str(path)}
                    break
        except DATA_ERRORS:
            continue


def _generation_consumers(root, kind, predicate, shot_id):
    if kind not in {"work", "shot", "plan", "art", "anchor", "asset"}:
        return
    files = {*root.glob("*/image-first/*/*/receipt.json"), *root.glob("motion-*/*/*/receipt.json")}
    for path in sorted(files):
        try:
            row = visual.load(path)
            if row.get("work") != root.name or not row.get("shot"):
                continue
            if kind == "work":
                affected = True
            elif kind == "art":
                affected = predicate(row.get("art_direction_sha256"))
            elif kind in {"anchor", "asset"}:
                affected = any(predicate(digest) for digest in _receipt_inputs(row, set()))
            else:
                pointer = row.get("scene_plan")
                request = path.parents[2] / "request.json"
                if not pointer and request.is_file():
                    pinned = visual.load(request)
                    pointer = {"path": pinned["plan"], "sha256": pinned["plan_sha256"]}
                plan = _checked_pointer(pointer) if pointer else None
                affected = (predicate(scene_plan.checksum(plan)) if kind == "plan" and plan else
                            bool(kind == "shot" and plan and row["shot"] == shot_id and any(
                                shot["id"] == shot_id and predicate(scene_plan.checksum(shot)) for shot in plan["shots"])))
            if affected:
                yield {"shot": row["shot"], "receipt": str(path), "model": row.get("model")}
        except DATA_ERRORS:
            continue


def impact(ref):
    kind, parts, version = context_refs.split(ref)
    resolved = context_refs.resolve(ref)
    if resolved["status"] == "AMBIGUOUS":
        return {"reference": resolved, "works": []}
    scoped = kind in {"work", "art", "plan", "shot", "anchor", "review"}
    scope = [parts[0]] if scoped else sorted({path.name for path in (work.ROOT / "runs" / "works").glob("*")}
                                              | {path.parent.name.replace("_", "-") for path in work.ROOT.glob("works/*/work.json")})
    prefix = (parts[0] if kind == "asset" else version or resolved.get("sha256"))

    def matches(value):
        return value is True or (isinstance(value, str) and (not prefix or value.startswith(prefix)))

    result = []
    for work_id in scope:
        try:
            spec = work.manifest(work_id)
            source, plan, shots = context_refs.source(work_id, spec)
            direction = art_direction.active(spec)
        except DATA_ERRORS:
            continue
        root = work.ROOT / "runs" / "works" / work_id
        target = parts[-1] if kind in {"shot", "review"} else None
        takes = _take_dependencies(root, matches, kind, target)
        affected = {shot for rows in takes.values() for shot in rows}
        if resolved["status"] == "OK" and scoped:
            affected.update(row["id"] for row in shots if target is None or row["id"] == target)
        if kind == "research" and direction:
            evidence = art_direction.audience_brief(direction)["evidence"]
            if isinstance(evidence, dict) and parts[0] in evidence.get("rounds", []):
                affected.update(row["id"] for row in shots)
        if kind == "asset" and resolved["status"] == "OK":
            build = source.with_name(scene_builder.BUILD)
            assets = visual.load(build).get("assets", {}) if plan is not None and build.is_file() else {}
            if any(matches(row.get("sha256")) for row in assets.values()):
                affected.update(row["id"] for row in shots)
        generations = list(_generation_consumers(root, kind, matches, target))
        affected.update(row["shot"] for row in generations)
        cuts = list(_cuts(root, takes, kind, matches, resolved.get("path"), target))
        tasks = list(_receipt_consumers(root, kind, parts, version))
        if affected or cuts or tasks:
            result.append({"work": work_id, "shots": sorted(affected), "takes": {
                run.parent.name: sorted(rows) for run, rows in takes.items()}, "cuts": cuts,
                "generations": generations, "director_tasks": tasks})
    return {"reference": resolved, "works": result}
