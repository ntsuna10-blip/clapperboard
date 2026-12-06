"""Evidence-backed capabilities and repairs in the existing BM25 record format."""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError

from clapperboard import headless, scene_plan, visual
from clapperboard.produce import ProduceError, _lock_guard, sha256


ROOT = visual.ROOT
INDEX = ROOT / "knowledge" / "research" / "operational" / "records.jsonl"
RUNTIME_INDEX = ROOT / "runs" / "operational" / "records.jsonl"
LEVELS = ("TOOL_VERIFIED", "OUTPUT_PRODUCED", "DIRECTOR_ADOPTED", "USER_ACCEPTED")
NAME = r"[a-z0-9][a-z0-9-]{0,63}"
IMPLEMENTATION_FINGERPRINT = "ast-structure-v1"
PROMPT_FINGERPRINT = "utf8-json-v1"
LOGGER = logging.getLogger(__name__)


@contextmanager
def records_guard(index):
    """Serialize operational writers with a lock released by the OS on process exit."""
    from clapperboard import work

    with index.with_name(".records.lock").open("a+b") as guard:
        deadline = time.monotonic() + 1
        while True:
            try:
                _lock_guard(guard)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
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


def _file_hash_matches(source, roots):
    """Fallback for installs without Git: the same path and SHA-256 is the evidence."""
    relative = Path(source["path"])
    if relative.is_absolute() or ".." in relative.parts:
        return False
    for root in roots:
        candidate = (root / relative).resolve()
        if candidate.is_relative_to(root) and candidate.is_file() and sha256(candidate) == source["sha256"]:
            return True
    return False


def commit_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{7,40}", value):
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
        # A packaged install carries no Git history; a recorded file digest still proves the copy.
        try:
            return commit_id(source["commit"]) == source["commit"]
        except (OSError, ValueError, subprocess.SubprocessError):
            return _file_hash_matches(source, roots) if "path" in source and "sha256" in source else False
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
        try:
            raw = git("show", f"{commit_id(source['commit'])}:{relative.as_posix()}")
        except (OSError, ValueError, subprocess.SubprocessError):
            return _file_hash_matches(source, roots)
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


def entries():
    """Read the shipped index and its local production updates as a single set."""
    known = {}
    for path in (INDEX, RUNTIME_INDEX):
        for line, row in enumerate(visual.read_records(path), 1):
            known[row["id"]] = path, line, row
    return known


def rows(kind):
    return [row for _, _, row in entries().values() if row["id"].startswith(f"{kind}:")]


def _save_rows(index, known):
    visual.write(index, "".join(visual.stable_json(known[key]) + "\n" for key in sorted(known)).encode("utf-8"))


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


def context_entries(task, query, *, work_id=None):
    for kind in ("capability", "repair"):
        applicable = [row for row in rows(kind) if task in row.get("tasks", [])]
        ranked = [row for row, _ in _rank(applicable, f"{task} {query}", len(applicable))]
        if kind == "repair":
            recent = sorted((row for row in applicable if row.get("component")
                             and (row.get("work") == work_id or row in ranked)),
                            key=lambda row: (row.get("work") == work_id, row["observed_at"]), reverse=True)
            ranked = recent + [row for row in ranked if row not in recent]
        remaining = 2
        for row in ranked:
            checked = verify(row)
            if checked["status"] == "OK":
                yield {"ref": f"{row['id']}@{scene_plan.checksum(row)}", "status": "OK", "conclusion": row["prompt"]}
                remaining -= 1
                if remaining == 0:
                    break


def add_repair(*, commit=None, symptom, cause, evidence=(), conditions="UNKNOWN", fix=None, result="UNKNOWN",
               name=None, component=None, work_id=None):
    if component:
        return _add_observation(component, symptom, fix, work_id)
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
        _save_rows(INDEX, known)
    return item


def _add_observation(component, symptom, advice, work_id):
    key = scene_plan.checksum([component, symptom.casefold()])[:16]
    index = RUNTIME_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    with records_guard(index):
        known = {row["id"]: row for row in visual.read_records(index)}
        if existing := known.get(f"repair:auto-{key}"):
            return existing
        observed = {"component": component, "symptom": symptom,
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                    "work": work_id if isinstance(work_id, str) and re.fullmatch(NAME, work_id) else None}
        event = index.with_name(f"failure-{key}.json")
        visual.save(event, observed)
        item = record("repair", f"auto-{key}", f"{component}: {symptom}. {advice}",
                      sources=[evidence_file(event)], commit=None, cause="UNKNOWN", cause_status="UNKNOWN",
                      conditions=component, result="OBSERVED", tasks=["direct", "revise", "review", "assemble"], **observed)
        known[item["id"]] = item
        _save_rows(index, known)
        return item


def note_failure(component, error, *, work_id=None, fallback=None):
    """Best-effort operational evidence using stable symptoms, without logging request contents."""
    if os.getenv("CLAPPERBOARD_AUTO_KNOWLEDGE") == "0":
        return
    message = str(error)
    if isinstance(error, subprocess.CalledProcessError) and isinstance(error.stderr, (str, bytes)):
        message += " " + (error.stderr.decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) else error.stderr)[-4096:]
    http = re.search(r"\bHTTP(?: Error| status)?[ :]+([45][0-9]{2})\b", message, re.I)
    if isinstance(error, HTTPError) or http:
        status = error.code if isinstance(error, HTTPError) else http[1]
        symptom, advice = f"HTTP {status}", "查端點狀態與原收據，再判斷能否續接。"
    elif getattr(error, "errno", None) == errno.ENOMEM or re.search(r"out of memory|\bOOM\b|MemoryError", message, re.I):
        symptom, advice = "Out of memory", "先核對可用 VRAM、RAM 與現有租約。"
    elif re.search(r"(?:sha[- ]?256|hash|digest).*(?:mismatch|differ|changed|does not match)", message, re.I):
        symptom, advice = "SHA-256 mismatch", "核對已鎖定的來源版本與實際檔案雜湊。"
    elif isinstance(error, subprocess.TimeoutExpired):
        symptom, advice = "Worker timeout", "確認子程序已退出並查原收據後，再從既有狀態續接。"
    elif tool := re.match(r"^(ffmpeg|ffprobe)(?:\.exe)? exit [1-9][0-9]*:", message, re.I):
        symptom, advice = f"{tool[1].lower()} execution failed", "查原命令的日誌與品檢收據。"
    elif fallback:
        symptom, advice = fallback, "查原命令的收據與缺件提示，再從既有狀態續接。"
    else:
        return
    try:
        add_repair(component=component, symptom=symptom, cause="UNKNOWN", fix=advice, work_id=work_id)
    except (OSError, ValueError, ProduceError, subprocess.SubprocessError) as exc:
        LOGGER.warning("Could not record operational failure for %s: %s", component, exc)


def _production_usage(data):
    resources = data.get("resource_resolution") or data.get("resources") or {}
    metrics = data.get("metrics") or resources
    measured = {key: metrics[key] for key in ("peak_vram_mib", "peak_ram_mib", "elapsed_seconds", "wait_s")
                if type(metrics.get(key)) in (int, float)}
    if tools := data.get("tools", {}).get("ffmpeg"):
        yield "ffmpeg-delivery", {"engine": "ffmpeg", "version": tools,
                                  "technical_qc": data.get("technical_qc", {}).get("checks", {})}
    if levels := (data.get("approval") or {}).get("status_by_level"):
        yield "delivery-review", {"reviews": {"approval": {"passed_levels": sum(v == "PASS" for v in levels.values())}}}
    renderer = data.get("plugins", {}).get("renderer", {})
    if name := renderer.get("name") or data.get("renderer"):
        yield name, {"engine": name, "version": renderer.get("dist_version"), "resources": measured}
    binding = data.get("binding") or {}
    identifier = resources.get("id") or binding.get("candidate")
    if identifier is None:
        identifier = "wan-segmented" if data.get("segments") else data.get("model")
    if identifier and resources.get("ready", True) and data.get("outputs"):
        yield identifier, {"engine": data.get("engine") or resources.get("engine"),
                           "route": resources.get("capability") or binding.get("capability"), "resources": measured,
                           "model_sha256": data.get("model_sha256", {})}
    for layer in ("T0", "T1", "T2"):
        if isinstance(review := data.get(layer), dict) and review:
            provider = review.get("provider")
            if isinstance(provider, dict):
                provider = provider.get("name")
            yield "tiered-review", {"reviews": {layer: {"provider": provider, "decision": review.get("decision")}}}
    if data.get("task") in {"candidate_review_t2", "fitted_review", "motion_review"}:
        provenance = data.get("report", {}).get("provenance", {})
        if isinstance(provenance, dict) and provenance.get("name"):
            outcome = data.get("result") or data.get("plan") or {}
            yield "tiered-review", {"reviews": {"vision": {"provider": provenance["name"],
                                                           "decision": outcome.get("decision")}}}
    if visibility := data.get("pilot_visibility"):
        yield "tiered-review", {"reviews": {"T0": {"observed_proof": scene_plan.checksum(visibility)}}}


def _receipt_evidence(path, expected):
    root = ROOT / "runs"
    path = path.resolve()
    if not path.is_relative_to(root.resolve()) or path.suffix != ".json" or not path.is_file():
        return
    raw = path.read_bytes()
    checksum = visual.digest(raw)
    if expected and checksum != expected:
        return
    value = json.loads(raw)
    if isinstance(value, dict):
        return value, {"kind": "file", "path": path.relative_to(ROOT.resolve()).as_posix(), "sha256": checksum}


def index_delivery(path, *, evidence=None):
    """Update the operational index from the successful output and its pinned evidence."""
    if os.getenv("CLAPPERBOARD_AUTO_KNOWLEDGE") == "0":
        return
    delivered = _receipt_evidence(path, None)
    if not delivered:
        return
    receipt, receipt_source = delivered
    if receipt.get("schema") != "clapperboard-receipt/1" or receipt.get("technical_qc", {}).get("pass") is not True:
        return
    pins = evidence or {}
    selected = {}
    for input_path in pins:
        if input_path.parent.name == "shots" and input_path.parent.parent.name == "review":
            selected.setdefault(input_path.parents[2], set()).add(input_path.stem)
    pending = [(input_path, sha) for input_path, sha in pins.items()
               if input_path.name in {"render.launch.json", "render_config.json", "image-first.receipt.json", "receipt.json"}]
    visited, observed = set(), {}
    data = [(receipt, receipt_source)]
    while pending:
        input_path, sha = pending.pop()
        if input_path in visited:
            continue
        visited.add(input_path)
        found = _receipt_evidence(input_path, sha)
        if not found:
            continue
        item, source = found
        data.append((item, source))
        if input_path.name == "render.launch.json" and isinstance(result := item.get("result"), str):
            target = (input_path.parent / result).resolve()
            if target.is_relative_to(input_path.parent.resolve()) and target.suffix == ".json":
                outcome = _receipt_evidence(target, None)
                if outcome and outcome[0].get("exit_code") == 0:
                    data.append((outcome[0] | {"renderer": item.get("renderer")}, outcome[1]))
        children = item.get("shots", {}) if input_path.name == "image-first.receipt.json" else {}
        if isinstance(children, dict):
            for shot, child in children.items():
                if (input_path.parent not in selected or shot in selected[input_path.parent]) and child.get("receipt") and child.get("sha256"):
                    pending.append((Path(child["receipt"]), child["sha256"]))
        for child in item.get("references", []):
            if child.get("receipt") and child.get("receipt_sha256"):
                pending.append((Path(child["receipt"]), child["receipt_sha256"]))
        for segment in item.get("segments", []):
            if segment.get("receipt") and segment.get("receipt_sha256"):
                pending.append((input_path.parent / segment["receipt"], segment["receipt_sha256"]))

    for item, source in data:
        for identifier, facts in _production_usage(item):
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", identifier):
                continue
            name = re.sub(r"[^a-z0-9-]+", "-", identifier.casefold()).strip("-")[:64]
            if not re.fullmatch(NAME, name):
                continue
            usage = observed.setdefault(name, {"id": identifier, "facts": {}, "sources": []})
            for key, value in facts.items():
                if isinstance(value, dict):
                    usage["facts"].setdefault(key, {}).update(value)
                elif value is not None:
                    usage["facts"][key] = value
            if source != receipt_source and source not in usage["sources"]:
                usage["sources"].append(source)
    if not observed:
        return
    index = RUNTIME_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    with records_guard(index):
        from clapperboard import dependencies

        known = {row["id"]: row for row in visual.read_records(index)}
        authored = {row["id"]: row for row in visual.read_records(INDEX)}
        aliases = {}
        for row in authored.values():
            if not row["id"].startswith("capability:"):
                continue
            candidates = dependencies.capability_index_candidates(row)
            if len(candidates) == 1:
                aliases.setdefault(candidates[0], []).append(row["id"])
        updated = dict(known)
        for name, usage in sorted(observed.items()):
            identifier = f"capability:{name}"
            matches = aliases.get(usage["id"], [])
            if identifier not in authored and len(matches) == 1:
                identifier = matches[0]
            previous = authored.get(identifier) or known.get(identifier)
            sources = [*usage["sources"], receipt_source]
            row = previous or record("capability", name, f"{usage['id']} 已用於交付品檢通過的成片。",
                                     sources=sources, level="OUTPUT_PRODUCED", conditions="正式交付收據",
                                     tasks=["direct", "revise", "review", "assemble"])
            pinned = [source for source in row["sources"] if source not in row.get("production_sources", [])]
            if usage["id"] != name:
                row = row | {"models": sorted({*row["models"], usage["id"]})}
            updated[identifier] = row | {
                "level": max(row["level"], "OUTPUT_PRODUCED", key=LEVELS.index),
                "sources": [*pinned, *(source for source in sources if source not in pinned)],
                "production_sources": sources, "production": usage["facts"]}
        if updated != known:
            _save_rows(index, updated)


def with_resolver(row, *, hw=None, _roots=None):
    from clapperboard import dependencies

    return {**row, "resolver": dependencies.resolve_record(row, hw=hw, _roots=_roots)}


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
            from clapperboard import dependencies

            hw = dependencies.hardware()
            found = [
                with_resolver(verify(row), hw=hw)
                for row in rows(noun)
                if args.action == "list" or row["id"] == f"capability:{args.name}"
            ]
            if args.action == "show" and not found:
                raise ValueError(f"Unknown capability: {args.name}")
            result = [{key: row[key] for key in ("id", "level", "status", "prompt", "conditions", "sources", "stale_sources", "resolver")}
                      for row in found] if args.action == "list" else found[0]
        else:
            options = vars(args).copy()
            result = (add_repair if options.pop("action") == "add" else find_repairs)(**options)
    except (OSError, ValueError, KeyError, ProduceError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{noun}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
