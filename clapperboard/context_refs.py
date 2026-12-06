"""Resolve content references against existing work and receipt contracts."""
from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import quote, unquote

from clapperboard import art_direction, scene_builder, scene_plan, shot_review, storyboard_renderer, style_research, visual, work
from clapperboard.produce import ProduceError, sha256


def reference(kind, *parts, version=None):
    target = "/".join(quote(str(part), safe="-_.") for part in parts)
    return f"{kind}:{target}" + (f"@{version}" if version else "")


def split(ref):
    kind, sep, target = ref.partition(":")
    target, marker, version = target.partition("@")
    from clapperboard import theater

    count = theater.KINDS.get(kind, {"shot": 2, "anchor": 2, "review": 3}.get(kind, 1))
    parts = tuple(unquote(part) for part in target.split("/"))
    if (not sep or kind not in {"work", "art", "plan", "shot", "anchor", "asset", "research", "lesson", "review",
                                "capability", "repair"} | theater.KINDS.keys()
            or len(parts) != count or not all(parts) or (marker and not re.fullmatch(r"[0-9a-f]{8,64}", version))):
        raise ValueError(f"Invalid context reference: {ref}")
    if kind in {"asset", "lesson"} and (marker or not re.fullmatch(r"[0-9a-f]{8,64}", parts[0])):
        raise ValueError(f"Expected a content hash: {ref}")
    if kind == "research" and not re.fullmatch(rf"R(?:0[1-9]|[1-5][0-9]|60)|{style_research.IDENTIFIER}", parts[0]):
        raise ValueError(f"Invalid research round: {ref}")
    return kind, parts, version


def source(work_id, spec):
    """Return the active scene plan or the work storyboard and its original shot rows."""
    folder = work.manifest_path(work_id).parent.resolve()
    production = spec["production"]
    if "scene_plan" in production:
        path = storyboard_renderer.source_file(folder, production["scene_plan"], ".json")
        data = visual.load(path)
        return path, data, data["shots"]
    path = work.external_path(folder, production.get("storyboard", "storyboard.json"))
    return path, None, visual.load(path)["shots"] if path.is_file() else []


def anchor_names(anchors):
    """Use a unique authored name, falling back to kind plus receipt hash for collisions."""
    labels = [row.get("name") or row["kind"] for row in anchors]
    names = [label if labels.count(label) == 1 else f"{label}~{row['sha256']}"
             for row, label in zip(anchors, labels)]
    # The rare identical-name/receipt entries can still differ by crop or category.
    return [name if names.count(name) == 1 else f"{name}~{index + 1}" for index, name in enumerate(names)]


def anchor_rows(direction):
    rows = (direction or {}).get("anchors", [])
    return list(zip(anchor_names(rows), rows))


def location(path, field, checksum, *, valid=True, **extra):
    return {"path": str(path), "field": field, "sha256": checksum, "valid": valid, **extra}


def indexed_rows(path):
    if path.is_file():
        for number, line in enumerate(path.read_bytes().splitlines(), 1):
            if line.strip():
                yield number, json.loads(line)


def record_checksum(row):
    return visual.prompt_pin_checksum(row["prompt"], row["negative"])


def receipt_files():
    root = work.ROOT / "runs"
    for path in sorted(root.rglob("receipt.json")):
        # Generated image batches and mesh runs use receipt.json. Other receipt types are ignored below.
        yield path


def asset_rows(prefix):
    manifests = [*work.ROOT.glob("works/*/work.json"), *work.ROOT.glob("runs/works/*/source/work.json")]
    for manifest in sorted(manifests):
        try:
            folder = manifest.parent.resolve()
            spec = visual.load(manifest)
            production = spec["production"]
            if "scene_plan" in production:
                plan = storyboard_renderer.source_file(folder, production["scene_plan"], ".json")
                build = plan.with_name(scene_builder.BUILD)
                for name, row in visual.load(build).get("assets", {}).items():
                    checksum = row["sha256"]
                    if checksum.startswith(prefix):
                        asset = next(item["asset"] for item in visual.load(plan)["objects"] if item["id"] == name)
                        target = scene_builder.asset_snapshot(plan.parent, name, asset)
                        yield location(build, f"/assets/{name}", checksum, file=str(target),
                                       valid=target.is_file() and sha256(target) == checksum)
            overrides = manifest.with_name("scene-assets.json")
            if overrides.is_file():
                for name, row in visual.load(overrides).items():
                    target = work.external_path(folder, row["path"])
                    if target.is_file() and (checksum := sha256(target)).startswith(prefix):
                        yield location(overrides, f"/{name}", checksum, file=str(target))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration, ProduceError):
            continue
    for path in receipt_files():
        try:
            receipt = visual.load(path)
            if receipt.get("schema") == "clapperboard-mesh-receipt/1":
                from clapperboard import mesh

                artifact = mesh.artifact(path.parent, receipt)
                rows = [("/sha256", artifact.name, receipt.get("sha256"))]
            elif receipt.get("engine") in {"comfyui", "import"} or receipt.get("purpose") == visual.FORMAL_VISUAL:
                outputs = receipt.get("outputs")
                if not isinstance(outputs, list):
                    continue
                rows = [(f"/outputs/{i}", row.get("path"), row.get("sha256")) for i, row in enumerate(outputs)]
            else:
                continue
            for field, name, checksum in rows:
                if isinstance(checksum, str) and checksum.startswith(prefix) and isinstance(name, str):
                    image = work.external_path(path.parent, name)
                    yield location(path, field, checksum, file=str(image),
                                   valid=image.is_file() and sha256(image) == checksum)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ProduceError):
            continue


def _work_location(kind, work_id, item):
    path = work.manifest_path(work_id)
    if not path.is_file():
        return None
    spec = work.manifest(work_id)
    if kind == "work":
        return location(path, "", sha256(path))
    if kind in {"art", "anchor"}:
        direction = spec.get("art_direction")
        if not direction or direction.get("status") != "ADOPTED":
            return None
        valid = art_direction.direction_hash(direction) == art_direction.version_hash(direction)
        if kind == "art":
            return location(path, "/art_direction", art_direction.version_hash(direction), valid=valid)
        for index, (name, row) in enumerate(anchor_rows(direction)):
            if name == item:
                receipt = (path.parent / row["receipt"]).resolve()
                try:
                    visual.adopted_reference(receipt, row["sha256"])
                except (OSError, ValueError, KeyError, ProduceError):
                    valid = False
                return location(path, f"/art_direction/anchors/{index}", row["sha256"], valid=valid, receipt=str(receipt))
        return None
    path, plan, shots = source(work_id, spec)
    if kind == "plan":
        return location(path, "", scene_plan.checksum(plan)) if plan is not None else None
    for index, shot in enumerate(shots):
        if shot["id"] == item:
            return location(path, f"/shots/{index}", scene_plan.checksum(shot))
    return None


def _lookup(kind, parts):
    from clapperboard import theater

    name = parts[0]
    if kind in theater.KINDS:
        row = theater.entry(kind, parts)
        return location(row["path"], row["field"], row["sha256"], relations=row["relations"]) if row else None
    if kind in {"capability", "repair"}:
        from clapperboard import operational_knowledge

        if entry := operational_knowledge.entries().get(f"{kind}:{name}"):
            path, line, row = entry
            checked = operational_knowledge.verify(row)
            return location(path, "/prompt", scene_plan.checksum(row), line=line,
                            valid=checked["status"] == "OK", stale_sources=checked["stale_sources"])
        return None
    if kind == "review":
        path = shot_review.record_path(work.run_dir(name, parts[1]), parts[2])
        if not path.is_file():
            return None
        row = visual.load(path)
        return location(path, "", sha256(path), valid=(row.get("work"), row.get("take"), row.get("shot")) == parts)
    if kind in {"work", "art", "plan", "shot", "anchor"}:
        return _work_location(kind, name, parts[1] if len(parts) > 1 else None)
    if kind == "asset":
        matches = list(asset_rows(name))
        if len({row["sha256"] for row in matches}) > 1:
            return {"status": "AMBIGUOUS", "matches": sorted({row["sha256"] for row in matches})}
        return next((row for row in matches if row["valid"]), matches[0] if matches else None)
    if kind == "research":
        if name.startswith("Q"):
            return style_research.lookup(name)
        for line, row in indexed_rows(visual.AUDIENCE_INDEX):
            if row["prompt"].partition(" ")[0] == name:
                verified = (visual.AUDIENCE_REPORT.is_file() and
                            any(source["sha256"] == sha256(visual.AUDIENCE_REPORT) for source in row["sources"]))
                return location(visual.AUDIENCE_INDEX, "/prompt", row["sha256"], line=line,
                                valid=record_checksum(row) == row["sha256"] and verified,
                                source=str(visual.AUDIENCE_REPORT))
    else:
        indexes = visual.art_lesson_indexes(visual.ROOT / "knowledge" / "sources")
        matches = {row["sha256"]: (path, line, row) for path in indexes for line, row in indexed_rows(path)
                   if row["sha256"].startswith(name)}
        if len(matches) > 1:
            return {"status": "AMBIGUOUS", "matches": list(matches)}
        if matches:
            path, line, row = next(iter(matches.values()))
            status = visual.prompt_pin_status(row)
            found = location(path, "/prompt", row["sha256"], line=line, valid=status == "OK")
            if status == "UNVERIFIABLE_UNICODE":
                found.pop("valid")
                found.update(status=status, unidata_version=row["unidata_version"],
                             runtime_unidata_version=unicodedata.unidata_version)
            return found
    return None


def resolve(ref):
    """Resolve an exact reference, distinguishing missing, changed and ambiguous authority."""
    kind, parts, expected = split(ref)
    try:
        row = _lookup(kind, parts)
    except FileNotFoundError:
        row = None
    except (OSError, ValueError, KeyError, TypeError, ProduceError) as exc:
        return {"ref": ref, "status": "STALE", "reason": str(exc)}
    if row is None:
        return {"ref": ref, "status": "MISSING"}
    if "status" in row:
        return {"ref": ref, **row}
    valid = row.pop("valid") and (not expected or row["sha256"].startswith(expected))
    return {"ref": ref, "status": "OK" if valid else "STALE", **row}
