"""Measure director request inputs and remove losslessly repeated wire content."""

from collections import Counter
import json
from hashlib import sha256
import math


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compact_evidence(rows):
    """Keep one copy of identical evidence within the same verification class."""
    seen = set()
    result = []
    for row in rows:
        fingerprint = (row.get("status"), row.get("conclusion"))
        if fingerprint[1] and fingerprint in seen:
            continue
        seen.add(fingerprint)
        ref = row["ref"]
        key, sep, version = ref.rpartition("@")
        result.append(row | {"ref": f"{key}@{version[:12]}" if sep else ref})
    return result


def compact_schema(schema):
    """Intern repeated native schema nodes. The caller validates against the original schema."""
    if not isinstance(schema, dict) or any(name in wire(schema) for name in ('"$ref"', '"$defs"', '"$id"')):
        return schema

    def visit(node, rewrite):
        if not isinstance(node, dict):
            return node
        result = dict(node)
        if "properties" in node:
            result["properties"] = {k: rewrite(v) for k, v in node["properties"].items()}
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                result[key] = rewrite(node[key])
        for key in ("anyOf", "oneOf", "allOf"):
            if key in node:
                result[key] = [rewrite(v) for v in node[key]]
        return result

    counts = Counter()

    def count(node):
        counts[wire(node)] += 1
        return visit(node, count)

    visit(schema, count)
    definitions = {}
    names = {}

    def rewrite(node):
        key = wire(node)
        if counts[key] < 2 or len(key) < 95:
            return visit(node, rewrite)
        if key not in names:
            name = f"s{len(names)}"
            names[key] = name
            definitions[name] = visit(node, rewrite)
        return {"$ref": "#/$defs/" + names[key]}

    result = visit(schema, rewrite)
    if definitions:
        result["$defs"] = definitions
    return result if len(wire(result)) < len(wire(schema)) else schema


def _size(text):
    ascii_count = sum(char.isascii() for char in text)
    return {"utf8_bytes": len(text.encode("utf-8")),
            "estimated_text_tokens": math.ceil(ascii_count / 4) + len(text) - ascii_count}


def request_parts(messages):
    """Split transmitted text by function without tokenizing image data URLs."""
    contents = {key: [] for key in ("system", "task", "evidence", "theater", "experience")}
    images = 0

    def user(text):
        try:
            source = json.loads(text)
        except json.JSONDecodeError:
            source = None
        if not isinstance(source, dict):
            contents["task"].append(text)
            return
        for name, value in source.items():
            if name == "context" and isinstance(value, dict):
                user(wire(value))
            elif name == "persistent_object_state":
                contents["theater"].append(wire({name: value}))
            elif "rubric" in name or name == "evidence":
                contents["experience"].append(wire({name: value}))
            elif name in {"images", "anchors", "assets", "shot_review", "previous_fit_review", "adjustments"}:
                contents["evidence"].append(wire({name: value}))
            else:
                contents["task"].append(wire({name: value}))

    for message in messages:
        content = message["content"]
        if message["role"] == "system":
            contents["system"].append(content)
        elif isinstance(content, list):
            for part in content:
                if part["type"] == "text":
                    user(part["text"])
                elif part["type"] == "image_url":
                    images += 1
        else:
            user(content)
    return {key: "\n".join(parts) for key, parts in contents.items()}, images


def request_profile(messages, schema, *, original_schema):
    """Report text estimates separately from the provider's measured usage."""
    contents, images = request_parts(messages)
    result = {key: _size(text) for key, text in contents.items()}
    result["evidence"]["image_count"] = images
    result["schema"] = {"utf8_bytes": len(wire(schema).encode("utf-8")) if schema is not None else 0,
                        "original_utf8_bytes": len(wire(original_schema).encode("utf-8")) if schema is not None else 0,
                        "prompt_tokens": 0, "mode": "native_grammar" if schema is not None else "none"}
    result["system"]["sha256"] = sha256("\n".join(contents["system"]).encode("utf-8")).hexdigest()
    return result
