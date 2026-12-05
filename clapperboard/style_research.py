"""Read quality and style evidence from the existing research records."""
from collections import Counter
import json
import re

from clapperboard import operational_knowledge, scene_plan, visual


SOURCE = visual.ROOT / "CLAPPERBOARD_QUALITY_STYLE_DELTA_2026-12-05.json"
SOURCE_SHA = "8794d2e9ad26c8a011139d4bcb871acbcdb1a765101752c77d35f06c8711b12b"
IDENTIFIER = r"Q[CS]?[0-9]{2}"


def pointers():
    for row in visual.read_records(visual.AUDIENCE_INDEX):
        round_id = row["prompt"].partition(" ")[0]
        for supplement in row.get("style_supplements", []):
            yield supplement | {"merged_into": f"research:{round_id}"}
    yield from operational_knowledge.rows("research")


def source_data():
    raw = SOURCE.read_bytes()
    if visual.digest(raw) != SOURCE_SHA:
        raise ValueError("Quality/style research source checksum differs")
    return json.loads(raw)


def source_item(pointer, source):
    section, index = pointer["section"], pointer["index"]
    if type(index) is not int or not 0 <= index < len(source.get(section, [])):
        raise ValueError("Quality/style research locator is outside the source")
    item = source[section][index]
    if section == "knowledge_supplements":
        name, field, level = item["proposal_id"], "director_action", "RESEARCH"
        if item["merge_relation"].startswith("CANDIDATE") and "merged_into" not in pointer:
            level = "CANDIDATE"
    elif section == "style_composition_examples":
        name, field, level = f"QS{index + 1:02}", "visual", "CANDIDATE"
    elif section == "corrections_and_updates":
        name, field, level = f"QC{index + 1:02}", "action", pointer["level"]
    else:
        raise ValueError("Unsupported quality/style research section")
    if pointer["id"] != f"research:{name}" or scene_plan.checksum(item) != pointer["sha256"]:
        raise ValueError("Quality/style research pointer differs from source")
    if level not in {"RESEARCH", "CANDIDATE"}:
        raise ValueError("Research evidence cannot claim local verification")
    return {"item": item, "field": field, "level": level, "conclusion": item[field]}


def lookup(name):
    matches = [row for row in pointers() if row["id"] == f"research:{name}"]
    if len(matches) > 1:
        return {"status": "AMBIGUOUS", "matches": [row["sha256"] for row in matches]}
    if not matches:
        return None
    row = matches[0]
    item = source_item(row, source_data())
    return {"path": str(SOURCE), "field": f"/{row['section']}/{row['index']}/{item['field']}",
            "sha256": scene_plan.checksum(row), "valid": True, "level": item["level"],
            **{key: row[key] for key in ("merged_into", "related") if key in row}}


def context_entries(task, query, *, rounds=()):
    rows = list(pointers())
    counts = Counter(row["id"] for row in rows)
    audience = {f"research:{name}" for name in rounds}
    query_terms = set(visual.words(query))
    try:
        source = source_data()
    except (OSError, ValueError):
        return
    candidates = {}
    corpus = []
    for row in rows:
        if (task not in row["tasks"] or counts[row["id"]] != 1
                or (row.get("requires_terms") and not query_terms.intersection(row["terms"]))):
            continue
        try:
            entry = source_item(row, source)
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        item = entry["item"]
        text = entry["conclusion"].strip()
        sentence = re.split(r"(?<=[。！？])\s*|(?<=[.!?])\s+", text, maxsplit=1)[0]
        candidates[row["id"]] = (row, entry["level"], sentence)
        corpus.append({"id": row["id"], "sha256": row["sha256"], "models": [], "facets": {},
                       "tags": [row["id"].split(":")[1], *row["terms"], *item.get("tags", [])],
                       "prompt": " ".join((item.get("title", item.get("name", "")),
                                           text, item.get("when_to_use", "")))})
    pinned = " ".join(row["id"].split(":")[1] for row, _, _ in candidates.values()
                      if row.get("merged_into") in audience)
    query = f"{query} {pinned}" if pinned else query
    selected = set()
    for hit in visual.search(corpus, query, None, None, len(corpus)):
        row, level, sentence = candidates[hit["id"]]
        group = row.get("merged_into", row["id"])
        if group in selected:
            continue
        yield {"ref": f"{row['id']}@{scene_plan.checksum(row)}", "status": level, "conclusion": sentence}
        selected.add(group)
        if len(selected) == 2:
            break
