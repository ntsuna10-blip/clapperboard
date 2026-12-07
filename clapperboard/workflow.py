"""Validate, edit and version the ComfyUI API prompt graph used by both targets.

The graph is the executable JSON. Validation reports target catalog compatibility;
ComfyUI still performs its own runtime and node-specific validation at submission.
"""
from __future__ import annotations

import json
import re
from collections import deque
from datetime import datetime, timezone

from clapperboard import director_receipts, external_budget, work
from clapperboard.produce import digest

VERSION_SCHEMA = "clapperboard-comfy-workflow-version/1"
HEAD_SCHEMA = "clapperboard-comfy-workflow-head/1"
RECIPE_SCHEMA = "clapperboard-comfy-workflow-recipe/1"
_NOT_SPECIFIED = object()
_DYNAMIC_COMBO = "COMFY_DYNAMICCOMBO_V3"
_AUTOGROW = "COMFY_AUTOGROW_V3"

OPERATIONS = {
    "add": ({"op", "id", "class_type"}, {"inputs"}),
    "delete": ({"op", "id"}, set()),
    "replace": ({"op", "id", "class_type"}, {"inputs"}),
    "set": ({"op", "id", "input", "value"}, set()),
    "unset": ({"op", "id", "input"}, set()),
    "connect": ({"op", "id", "input", "source", "output"}, set()),
}


def _json_copy(value):
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("Workflow requires finite JSON values") from exc


def _name(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _shape_errors(graph):
    if not isinstance(graph, dict):
        return ["Workflow must be a ComfyUI API JSON object keyed by node ID"]
    errors = []
    for node_id, node in graph.items():
        if not _name(node_id):
            errors.append("Workflow node IDs must be nonempty strings")
        elif (not isinstance(node, dict) or not _name(node.get("class_type"))
              or not isinstance(node.get("inputs"), dict)):
            errors.append(f"{node_id}: expected a class_type and inputs object")
        elif any(not _name(name) for name in node["inputs"]):
            errors.append(f"{node_id}: input names must be nonempty strings")
    return errors


def _link(value):
    return (isinstance(value, list) and len(value) == 2 and _name(value[0])
            and type(value[1]) is int and value[1] >= 0)


def _compatible(expected, output):
    if isinstance(expected, list):
        expected = "COMBO"
    if isinstance(output, list):
        output = "COMBO"
    if not isinstance(expected, str) or not isinstance(output, str):
        return False
    expected_types = {part.strip() for part in expected.split(",")}
    output_types = {part.strip() for part in output.split(",")}
    return bool(expected_types & output_types or "*" in expected_types | output_types)


def _dynamic_options(rules):
    options = rules.get("options")
    if not isinstance(options, list):
        raise ValueError("target object_info has invalid dynamic options")
    return {option["key"]: option["inputs"] for option in options
            if isinstance(option, dict) and isinstance(option.get("key"), str) and "inputs" in option}


def _autogrow_fields(rules, prefix):
    if not isinstance(rules, dict) or not isinstance(template := rules.get("template"), dict):
        raise ValueError("target object_info has an invalid Autogrow template")
    groups = template.get("input")
    minimum = template.get("min")
    if (not isinstance(groups, dict) or type(minimum) is not int
            or any(not isinstance(groups.get(key, {}), dict) for key in ("required", "optional"))):
        raise ValueError("target object_info has an invalid Autogrow template input")
    required = groups.get("required", {})
    definitions = required | groups.get("optional", {})
    if len(definitions) != 1:
        raise ValueError("Autogrow requires one target template input")
    names = template.get("names")
    if names is None:
        stem, maximum = template.get("prefix"), template.get("max")
        if not isinstance(stem, str) or type(maximum) is not int or not 1 <= maximum <= 100:
            raise ValueError("target object_info has an invalid Autogrow prefix")
        names = [f"{stem}{index}" for index in range(maximum)]
    if (not isinstance(names, list) or not 0 <= minimum <= len(names) <= 100
            or not all(_name(name) for name in names) or len(names) != len(set(names))):
        raise ValueError("target object_info has invalid Autogrow names or bounds")
    fields = {prefix + name: next(iter(definitions.values())) for name in names}
    return fields, set(list(fields)[:minimum]) if required else set()


def _schema_fields(groups, inputs, prefix="", depth=0):
    if not isinstance(groups, dict) or depth > 32:
        raise ValueError("target object_info has an invalid input schema")
    fields, required = {}, set()
    for group in ("optional", "required"):
        definitions = groups.get(group, {})
        if not isinstance(definitions, dict):
            raise ValueError("target object_info has invalid input groups")
        for name, field in definitions.items():
            full_name = prefix + name
            if isinstance(field, (list, tuple)) and len(field) >= 2 and field[0] == _AUTOGROW:
                children, nested = _autogrow_fields(field[1], full_name + ".")
                fields.update(children)
                required.update(nested)
                continue
            fields[full_name] = field
            if group == "required":
                required.add(full_name)
            value = inputs.get(full_name)
            if (isinstance(field, (list, tuple)) and len(field) >= 2 and field[0] == _DYNAMIC_COMBO
                    and isinstance(field[1], dict) and isinstance(value, str)):
                options = _dynamic_options(field[1])
                if value in options:
                    children, nested = _schema_fields(options[value], inputs, full_name + ".", depth + 1)
                    fields.update(children)
                    required.update(nested)
    return fields, required


def _staged_name(name):
    return (_name(name) and not any(character in name for character in "\\:\0")
            and all(part not in ("", ".", "..") for part in name.split("/")))


def _literal_error(value, kind, rules, uploads):
    # The API uses the value wrapper when a widget itself takes an array.
    if isinstance(value, dict) and set(value) == {"__value__"}:
        value = value["__value__"]
    options = kind if isinstance(kind, list) else rules.get("options") if kind == "COMBO" else None
    upload_field = any(rules.get(name) is True for name in ("image_upload", "video_upload", "audio_upload", "asset_upload"))
    if upload_field and isinstance(value, str) and value in uploads:
        return None
    if kind == _DYNAMIC_COMBO:
        options = list(_dynamic_options(rules))
    if options is not None:
        selected = value if isinstance(value, list) and rules.get("multiselect") else [value]
        if not isinstance(options, list) or any(
                not any(type(item) is type(option) and item == option for option in options) for item in selected):
            return "value is not available in target object_info"
        return None
    scalar_types = {"INT": (int,), "FLOAT": (int, float), "STRING": (str,), "BOOLEAN": (bool,)}
    if kind == "*":
        return None
    if kind == "BOUNDING_BOX" and not rules.get("forceInput"):
        fields = {"x": 0, "y": 0, "width": 1, "height": 1}
        if (not isinstance(value, dict) or value.keys() != fields.keys()
                or any(type(value[name]) is not int or value[name] < minimum for name, minimum in fields.items())):
            return "expected a pixel rectangle with nonnegative x/y and positive width/height"
        return None
    types = scalar_types.get(kind) if isinstance(kind, str) else None
    if types is None:
        return f"expected a connection of type {kind}"
    if type(value) not in types:
        return f"expected {kind}"
    if kind in ("INT", "FLOAT"):
        low, high = rules.get("min"), rules.get("max")
        if type(low) in (int, float) and value < low:
            return f"value is below target minimum {low}"
        if type(high) in (int, float) and value > high:
            return f"value is above target maximum {high}"
    return None


def _node_errors(graph, object_info, node_id, node, uploads):
    errors = []
    schema = object_info[node["class_type"]]
    inputs = node["inputs"]
    try:
        fields, required = _schema_fields(schema.get("input"), inputs)
    except (TypeError, ValueError) as exc:
        return [f"{node_id}: {exc}"]
    errors.extend(f"{node_id}.{name}: required input is missing" for name in sorted(required - inputs.keys()))
    for name, value in inputs.items():
        field = fields.get(name)
        label = f"{node_id}.{name}"
        if name not in fields:
            errors.append(f"{label}: input is not supported by target object_info")
            continue
        if not isinstance(field, (list, tuple)) or not field or (len(field) > 1 and not isinstance(field[1], dict)):
            errors.append(f"{label}: target object_info has an invalid input definition")
            continue
        kind, rules = field[0], field[1] if len(field) > 1 else {}
        if isinstance(value, list):
            if not _link(value):
                errors.append(f"{label}: expected a [source_node_id, output_index] connection")
                continue
            source, port = value
            if source not in graph:
                errors.append(f"{label}: source node {source} does not exist")
                continue
            source_schema = object_info.get(graph[source]["class_type"])
            if not isinstance(source_schema, dict):
                continue  # The source class is separately listed as unsupported.
            outputs = source_schema.get("output", [])
            if not isinstance(outputs, (list, tuple)) or port >= len(outputs):
                errors.append(f"{label}: source output {source}:{port} does not exist")
            elif not _compatible(kind, outputs[port]):
                errors.append(f"{label}: output type {outputs[port]} is incompatible with {kind}")
        else:
            try:
                error = _literal_error(value, kind, rules, uploads)
            except ValueError as exc:
                error = str(exc)
            if error:
                errors.append(f"{label}: {error}")
    return errors


def _has_cycle(graph):
    dependencies = {node_id: {value[0] for value in node["inputs"].values() if _link(value) and value[0] in graph}
                    for node_id, node in graph.items()}
    downstream = {node_id: [] for node_id in graph}
    for node_id, sources in dependencies.items():
        for source in sources:
            downstream[source].append(node_id)
    ready = deque(node_id for node_id, sources in dependencies.items() if not sources)
    visited = 0
    while ready:
        source = ready.popleft()
        visited += 1
        for node_id in downstream[source]:
            dependencies[node_id].remove(source)
            if not dependencies[node_id]:
                ready.append(node_id)
    return visited != len(graph)


def validate(graph, object_info, *, require_output=False, uploads=()):
    """Return graph and catalog compatibility errors without changing the input."""
    errors = _shape_errors(graph)
    if isinstance(uploads, str):
        errors.append("Staged filenames must be a collection of safe relative paths")
        uploads = ()
    try:
        uploads = tuple(uploads)
    except TypeError:
        errors.append("Staged filenames must be a collection of safe relative paths")
        uploads = ()
    if any(not _staged_name(name) for name in uploads):
        errors.append("Staged filenames must be safe relative paths")
    unsupported = []
    if not errors:
        try:
            _json_copy(graph)
        except ValueError as exc:
            errors.append(str(exc))
    if not isinstance(object_info, dict):
        errors.append("Target object_info must be an object")
    if not errors:
        unsupported = sorted({node["class_type"] for node in graph.values()
                              if not isinstance(object_info.get(node["class_type"]), dict)})
        for node_id, node in graph.items():
            if node["class_type"] not in unsupported:
                errors.extend(_node_errors(graph, object_info, node_id, node, uploads))
        if _has_cycle(graph):
            errors.append("Workflow contains a connection cycle")
        if require_output and not any(
                isinstance(schema := object_info.get(node["class_type"]), dict) and schema.get("output_node") is True
                for node in graph.values()):
            errors.append("Workflow has no target output node")
    return {"valid": not (errors or unsupported), "unsupported": unsupported, "errors": errors}


def _require_valid(graph, object_info):
    report = validate(graph, object_info)
    if not report["valid"]:
        raise ValueError("; ".join([f"unsupported: {name}" for name in report["unsupported"]] + report["errors"]))


def _checked_operations(operations):
    if not isinstance(operations, list):
        raise ValueError("Workflow operations must be a JSON array")
    operations = _json_copy(operations)
    for index, operation in enumerate(operations, 1):
        op = operation.get("op") if isinstance(operation, dict) else None
        if not isinstance(op, str) or op not in OPERATIONS:
            raise ValueError(f"Operation {index}: unknown workflow operation")
        required, optional = OPERATIONS[op]
        if not required <= operation.keys() <= required | optional:
            raise ValueError(f"Operation {index}: incorrect fields for {op}")
        if any(not _name(operation[field]) for field in ("id", "class_type", "input", "source") if field in operation):
            raise ValueError(f"Operation {index}: node and input names must be nonempty strings")
        if "inputs" in operation and not isinstance(operation["inputs"], dict):
            raise ValueError(f"Operation {index}: expected an inputs object")
        if "output" in operation and (type(operation["output"]) is not int or operation["output"] < 0):
            raise ValueError(f"Operation {index}: output index must be a nonnegative integer")
    return operations


def apply(graph, operations, object_info):
    """Apply a sequence to a copy and validate the result as a single transaction."""
    if errors := _shape_errors(graph):
        raise ValueError("; ".join(errors))
    graph = _json_copy(graph)
    for operation in _checked_operations(operations):
        op, node_id = operation["op"], operation["id"]
        if op == "add":
            if node_id in graph:
                raise ValueError(f"Node {node_id} already exists")
            graph[node_id] = {"class_type": operation["class_type"], "inputs": operation.get("inputs", {})}
            continue
        if node_id not in graph:
            raise ValueError(f"Node {node_id} does not exist")
        if op == "delete":
            del graph[node_id]
        elif op == "replace":
            graph[node_id]["class_type"] = operation["class_type"]
            graph[node_id]["inputs"] = operation.get("inputs", {})
        else:
            name = operation["input"]
            inputs = graph[node_id]["inputs"]
            if op == "unset":
                if name not in inputs:
                    raise ValueError(f"{node_id}.{name}: input is not set")
                del inputs[name]
            elif op == "connect":
                inputs[name] = [operation["source"], operation["output"]]
            else:
                inputs[name] = operation["value"]
    _require_valid(graph, object_info)
    return graph


def diff(before, after):
    """Describe node-level changes between two API graphs in deterministic order."""
    changes = []
    for node_id in sorted(before.keys() | after.keys()):
        if node_id not in before:
            changes.append({"op": "add", "id": node_id, "after": after[node_id]})
        elif node_id not in after:
            changes.append({"op": "delete", "id": node_id, "before": before[node_id]})
        elif digest(before[node_id]) != digest(after[node_id]):
            changes.append({"op": "change", "id": node_id, "before": before[node_id], "after": after[node_id]})
    return changes


def _root(work_id):
    if not work.manifest_path(work_id).is_file():
        raise ValueError(f"Work {work_id} does not exist")
    return work.external_path(work.ROOT.resolve(), f"runs/works/{work_id}/workflows")


def _version_path(root, version):
    if not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version):
        raise ValueError("Workflow version must be a full SHA-256")
    return work.external_path(root, version)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _head(root):
    return work.external_path(root, "HEAD.json")


def _current(root):
    path = _head(root)
    if not path.is_file():
        return None
    state = json.loads(path.read_bytes())
    if not isinstance(state, dict) or state.get("schema") != HEAD_SCHEMA:
        raise ValueError("Invalid workflow HEAD")
    version = state.get("sha256")
    _version_path(root, version)
    return version


def current(work_id):
    return _current(_root(work_id))


def _receipt(folder):
    path = work.external_path(folder, "receipt.json")
    receipt = json.loads(path.read_bytes())
    if (not isinstance(receipt, dict) or receipt.get("schema") != VERSION_SCHEMA
            or receipt.get("sha256") != folder.name
            or digest({key: value for key, value in receipt.items() if key != "receipt_sha256"})
            != receipt.get("receipt_sha256")):
        raise ValueError("Workflow version receipt integrity check failed")
    return receipt


def _load(folder):
    _receipt(folder)
    graph = json.loads(work.external_path(folder, "workflow.json").read_bytes())
    if digest(graph) != folder.name:
        raise ValueError("Workflow contents do not match their stored SHA-256")
    return graph


def load(work_id, version):
    return _load(_version_path(_root(work_id), version))


def history(work_id):
    """List stored version receipts, with the graph available through load()."""
    root = _root(work_id)
    receipts = []
    for path in root.glob("*/receipt.json"):
        if re.fullmatch(r"[0-9a-f]{64}", path.parent.name):
            receipts.append(_receipt(_version_path(root, path.parent.name)))
    return sorted(receipts, key=lambda row: (row["at"], row["sha256"]), reverse=True)


def _select(root, version, previous, action):
    if version != previous:
        director_receipts._write(_head(root), {
            "schema": HEAD_SCHEMA, "sha256": version, "previous": previous, "action": action, "at": _now(),
        })


def save(work_id, graph, *, object_info, parent=None, operations=None, expected_head=_NOT_SPECIFIED):
    """Persist a verified immutable API graph and select it for this work."""
    _require_valid(graph, object_info)
    graph = _json_copy(graph)
    if operations is not None:
        operations = _checked_operations(operations)
    external_budget.no_credentials([graph, operations])
    root = _root(work_id)
    version = digest(graph)
    folder = _version_path(root, version)
    with director_receipts._locked(_head(root)):
        previous = _current(root)
        if expected_head is not _NOT_SPECIFIED and previous not in (expected_head, version):
            raise ValueError("Current workflow version changed before save")
        before = _load(_version_path(root, parent)) if parent is not None else {}
        if operations is not None and digest(apply(before, operations, object_info)) != version:
            raise ValueError("Recorded operations do not produce the proposed workflow")
        if work.external_path(folder, "receipt.json").is_file():
            receipt = _receipt(folder)
            _load(folder)
        else:
            folder.mkdir(exist_ok=True)
            used = {node["class_type"] for node in graph.values()}
            path = work.external_path(folder, "workflow.json")
            if path.is_file():
                if digest(json.loads(path.read_bytes())) != version:
                    raise ValueError("Incomplete workflow version has invalid SHA-256")
            else:
                director_receipts._write(path, graph)
            receipt = {"schema": VERSION_SCHEMA, "work": work_id, "sha256": version, "parent": parent,
                       "at": _now(), "diff": diff(before, graph), "operations": operations,
                       "catalog_sha256": digest({name: object_info[name] for name in used}),
                       "workflow_path": path.relative_to(work.ROOT.resolve()).as_posix()}
            receipt["receipt_sha256"] = digest(receipt)
            director_receipts._write(work.external_path(folder, "receipt.json"), receipt)
        _select(root, version, previous, "save")
    return receipt | {"workflow": graph}


def restore(work_id, version, *, object_info, parent=None, expected_head=_NOT_SPECIFIED):
    """Select an existing version after rechecking it against the chosen target."""
    root = _root(work_id)
    folder = _version_path(root, version)
    with director_receipts._locked(_head(root)):
        previous = _current(root)
        expected = parent if parent is not None and expected_head is _NOT_SPECIFIED else expected_head
        if expected is not _NOT_SPECIFIED and previous != expected:
            raise ValueError("Current workflow version changed before restore")
        graph = _load(folder)
        _require_valid(graph, object_info)
        _select(root, version, previous, "restore")
        return _receipt(folder) | {"workflow": graph}


def _recipe_path(work_id, name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", name) or len(name) > 64:
        raise ValueError("Recipe name must use lowercase letters, digits, hyphens or underscores")
    return work.external_path(_root(work_id), f"recipes/{name}.json")


def save_recipe(work_id, name, operations):
    """Save a named reusable edit sequence in the work's workflow resources."""
    operations = _checked_operations(operations)
    external_budget.no_credentials(operations)
    path = _recipe_path(work_id, name)
    recipe = {"schema": RECIPE_SCHEMA, "name": name, "sha256": digest(operations), "operations": operations}
    with director_receipts._locked(path):
        if path.is_file():
            if json.loads(path.read_bytes()) != recipe:
                raise ValueError("Recipe already exists with different operations")
        else:
            director_receipts._write(path, recipe)
    return recipe


def load_recipe(work_id, name):
    recipe = json.loads(_recipe_path(work_id, name).read_bytes())
    if (not isinstance(recipe, dict) or recipe.get("schema") != RECIPE_SCHEMA
            or recipe.get("name") != name or digest(recipe.get("operations")) != recipe.get("sha256")):
        raise ValueError("Workflow recipe integrity check failed")
    return _checked_operations(recipe["operations"])


def recipes(work_id):
    """List saved recipes and verify every stored file instead of skipping broken ones."""
    folder = work.external_path(_root(work_id), "recipes")
    listed = []
    for path in sorted(folder.glob("*.json")):
        if not path.is_file():
            continue
        name = path.stem
        row = {"name": name, "sha256": None, "operations": None, "integrity": "FAILED"}
        try:
            stored = json.loads(path.read_bytes())
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict):
            if isinstance(stored.get("sha256"), str):
                row["sha256"] = stored["sha256"]
            if isinstance(stored.get("operations"), list):
                row["operations"] = len(stored["operations"])
        try:
            operations = load_recipe(work_id, name)
        except (OSError, ValueError):
            listed.append(row)
            continue
        row.update(sha256=digest(operations), operations=len(operations), integrity="OK")
        listed.append(row)
    return listed
