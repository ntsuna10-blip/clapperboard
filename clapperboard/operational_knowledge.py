"""Evidence-backed capabilities and repairs in the existing BM25 record format."""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import subprocess

from clapperboard import headless, scene_plan, visual
from clapperboard.produce import ProduceError, _lock_guard, sha256


ROOT = visual.ROOT
INDEX = ROOT / "knowledge" / "research" / "operational" / "records.jsonl"
LEVELS = ("TOOL_VERIFIED", "OUTPUT_PRODUCED", "DIRECTOR_ADOPTED", "USER_ACCEPTED")
NAME = r"[a-z0-9][a-z0-9-]{0,63}"
IMPLEMENTATION_FINGERPRINT = "ast-structure-v1"
PROMPT_FINGERPRINT = "utf8-json-v1"


@contextmanager
def records_guard(index):
    """Serialize operational writers with a lock released by the OS on process exit."""
    from clapperboard import work

    with index.with_name(".records.lock").open("a+b") as guard:
        _lock_guard(guard)
        # The kernel lock authorizes takeover. The recorded process identity is diagnostic.
        pid = os.getpid()
        owner = {"pid": pid, "started_epoch": work.process_started(pid)}
        guard.truncate(0)
        guard.write(visual.stable_json(owner).encode("utf-8") + b"\n")
        guard.flush()
        yield


def git(*args):
    result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, timeout=15, **headless.options())
    if result.returncode:
        raise ValueError(f"Git evidence unavailable: {' '.join(args)}")
    return result.stdout


@lru_cache(maxsize=1)
def evidence_roots():
    checkout = ROOT.resolve()
    try:
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").decode("utf-8").strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return (checkout,)
    primary = common.parent.resolve()
    # Only a canonical worktree Git directory may supply shared run evidence.
    if common.name != ".git" or not (primary / "AGENTS.md").is_file() or primary == checkout:
        return (checkout,)
    return checkout, primary


def commit_id(value):
    if not re.fullmatch(r"[0-9a-f]{7,40}", value):
        raise ValueError("Expected a Git commit SHA")
    return git("rev-parse", "--verify", "--end-of-options", value + "^{commit}").decode("ascii").strip()


def evidence_file(path):
    target = path.resolve(strict=True)
    roots = evidence_roots()
    for root in roots:
        if target.is_file() and target.is_relative_to(root):
            return {"kind": "file", "path": target.relative_to(root).as_posix(), "sha256": sha256(target)}
    raise ValueError("Evidence must be an existing file in this or the primary checkout")


def record(kind, name, conclusion, *, sources, **fields):
    if kind not in {"capability", "repair"} or not re.fullmatch(NAME, name) or not conclusion.strip() or not sources:
        raise ValueError("Expected a named capability or repair with a conclusion and evidence")
    if kind == "capability" and fields.get("level") not in LEVELS:
        raise ValueError("Invalid capability evidence level")
    conclusion = conclusion.strip()
    return {"id": f"{kind}:{name}", "sha256": _prompt_hash(conclusion, ""),
            "prompt_fingerprint": PROMPT_FINGERPRINT, "prompt": conclusion, "negative": "", "tags": [], "models": [], "facets": {},
            "sources": sources, **fields}


def _prompt_hash(prompt, negative):
    return visual.digest(visual.stable_json([PROMPT_FINGERPRINT, prompt, negative]).encode("utf-8"))


def _ast_structure(value):
    if isinstance(value, ast.AST):
        fields = {}
        for name, child in ast.iter_fields(value):
            # These fields were introduced in Python 3.12 and 3.15, respectively.
            # On older grammars, an absent field has the same meaning as its default.
            if name == "type_params" and child == []:
                continue
            if name == "is_lazy" and child in (None, 0):
                continue
            fields[name] = _ast_structure(child)
        return [type(value).__name__, fields]
    if isinstance(value, list):
        return [_ast_structure(item) for item in value]
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    if isinstance(value, float):
        return {"float": value.hex()}
    if isinstance(value, complex):
        return {"complex": [value.real.hex(), value.imag.hex()]}
    if value is Ellipsis:
        return {"ellipsis": True}
    return value


def fingerprint(raw, symbols):
    if not symbols:
        return visual.digest(raw)
    nodes = {}
    for node in ast.parse(raw).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nodes[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    nodes[target.id] = node
    if any(name not in nodes for name in symbols):
        raise ValueError("Missing implementation symbol")
    return scene_plan.checksum([IMPLEMENTATION_FINGERPRINT, [_ast_structure(nodes[name]) for name in symbols]])


def _verify_source(source, roots):
    kind = source["kind"]
    if kind == "commit":
        return commit_id(source["commit"]) == source["commit"]
    relative = Path(source["path"])
    if relative.is_absolute() or ".." in relative.parts:
        return False
    if kind == "implementation":
        # The active checkout must supply the entry point, even when historical evidence lives elsewhere.
        path = (roots[0] / relative).resolve()
        symbols = source["symbols"]
        if symbols and source.get("fingerprint") != IMPLEMENTATION_FINGERPRINT:
            return False
        return path.is_relative_to(roots[0]) and fingerprint(path.read_bytes(), symbols) == source["sha256"]
    if kind == "git-file":
        raw = git("show", f"{commit_id(source['commit'])}:{relative.as_posix()}")
        return visual.digest(raw) == source["sha256"]
    if kind != "file":
        return False
    for root in roots:
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            return sha256(path) == source["sha256"]
    return False


def _has_replacement_text(value):
    if isinstance(value, str):
        # Windows ASCII writes can silently replace non-ASCII text with question marks.
        return bool(re.search(r"\?{3,}|\ufffd", value) or re.fullmatch(r"\?+", value.strip()))
    if isinstance(value, dict):
        return any(_has_replacement_text(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_replacement_text(item) for item in value)
    return False


def verify(row):
    failures = []
    if _has_replacement_text(row):
        failures.append({"kind": "record-encoding", "id": row["id"]})
    if (row.get("prompt_fingerprint") != PROMPT_FINGERPRINT
            or _prompt_hash(row["prompt"], row["negative"]) != row["sha256"]):
        failures.append({"kind": "record", "id": row["id"]})
    for source in row["sources"]:
        try:
            good = _verify_source(source, evidence_roots())
        except (OSError, ValueError, KeyError, SyntaxError, subprocess.SubprocessError):
            good = False
        if not good:
            failures.append({k: source[k] for k in ("kind", "path", "commit", "symbols") if k in source})
    return {**row, "status": "STALE" if failures else "OK", "stale_sources": failures}


def rows(kind):
    return [row for row in visual.read_records(INDEX) if row["id"].startswith(f"{kind}:")]


def find_repairs(query="", *, commit=None, cause=None, name=None, capability=None):
    revision = commit_id(commit) if commit else None
    matches = [row for row in rows("repair") if (not revision or row["commit"] == revision)
               and (not cause or row["cause_status"] == cause) and (not name or row["id"] == f"repair:{name}")
               and (not capability or capability in row.get("capabilities", []))]
    if not query:
        return [verify(row) for row in matches]
    return [verify(row) | {"score": score} for row, score in _rank(matches, query, 10)]


def _rank(records, query, limit):
    index = {row["id"]: row for row in records}
    corpus = [row | {"tags": [*row["tags"], row["id"].replace(":", " ").replace("-", " "),
                             row.get("symptom", ""), row.get("conditions", ""), row.get("cause", "")]} for row in records]
    return [(index[match["id"]], match["score"]) for match in visual.search(corpus, query, None, None, limit)]


def context_entries(task, query):
    for kind in ("capability", "repair"):
        applicable = [row for row in rows(kind) if task in row.get("tasks", [])]
        remaining = 2
        for row, _ in _rank(applicable, f"{task} {query}", len(applicable)):
            checked = verify(row)
            if checked["status"] == "OK":
                yield {"ref": f"{row['id']}@{scene_plan.checksum(row)}", "status": "OK", "conclusion": row["prompt"]}
                remaining -= 1
                if remaining == 0:
                    break


def add_repair(*, commit, symptom, cause, evidence=(), conditions="UNKNOWN", fix=None, result="UNKNOWN", name=None):
    revision = commit_id(commit)
    title = git("show", "-s", "--format=%s", revision).decode("utf-8").strip()
    if not symptom.strip() or not cause.strip():
        raise ValueError("Supply a symptom and a confirmed cause, or UNKNOWN")
    cause = "UNKNOWN" if cause.strip().upper() == "UNKNOWN" else cause.strip()
    repair = fix or title
    sources = [{"kind": "commit", "commit": revision}, *(evidence_file(path) for path in evidence)]
    item = record("repair", name or revision[:12], repair, sources=sources, commit=revision,
                  symptom=symptom, cause=cause, cause_status="UNKNOWN" if cause == "UNKNOWN" else "CONFIRMED",
                  conditions=conditions, result=result)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    with records_guard(INDEX):
        known = {row["id"]: row for row in visual.read_records(INDEX)}
        if item["id"] in known:
            existing = known[item["id"]]
            if {key: value for key, value in existing.items() if key != "legacy_prompt_pin"} != item:
                raise ValueError("Repair ID already records different evidence; choose --name for a distinct observation")
            return existing
        known[item["id"]] = item
        visual.write(INDEX, "".join(visual.stable_json(known[key]) + "\n" for key in sorted(known)).encode("utf-8"))
    return item


def main(noun, argv):
    parser = argparse.ArgumentParser(prog=f"clapperboard {noun}")
    commands = parser.add_subparsers(dest="action", required=True)
    if noun == "capability":
        commands.add_parser("list")
        commands.add_parser("show").add_argument("name")
    else:
        find = commands.add_parser("find")
        find.add_argument("query", nargs="?", default="")
        find.add_argument("--id", dest="name")
        find.add_argument("--commit")
        find.add_argument("--cause", choices=("CONFIRMED", "UNKNOWN"))
        find.add_argument("--capability")
        add = commands.add_parser("add")
        for option in ("commit", "symptom", "cause"):
            add.add_argument(f"--{option}", required=True)
        add.add_argument("--evidence", type=Path, action="append", default=[])
        add.add_argument("--conditions", default="UNKNOWN")
        add.add_argument("--fix")
        add.add_argument("--result", default="UNKNOWN")
        add.add_argument("--name")
    args = parser.parse_args(argv)
    try:
        if noun == "capability":
            found = [verify(row) for row in rows(noun) if args.action == "list" or row["id"] == f"capability:{args.name}"]
            if args.action == "show" and not found:
                raise ValueError(f"Unknown capability: {args.name}")
            result = [{key: row[key] for key in ("id", "level", "status", "prompt", "conditions", "sources", "stale_sources")}
                      for row in found] if args.action == "list" else found[0]
        else:
            options = vars(args).copy()
            result = (add_repair if options.pop("action") == "add" else find_repairs)(**options)
    except (OSError, ValueError, KeyError, ProduceError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{noun}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
