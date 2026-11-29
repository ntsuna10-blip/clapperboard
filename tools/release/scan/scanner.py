#!/usr/bin/env python3
"""Exclusion scanner and integrity gate for the LS5 / Clapperboard release package.

Self-owned tool (no third-party dependency). It is deliberately independent of the
builder: it re-reads the finished package tree, applies ``scan/rules.json`` and
fails (``verdict != "passed"``) on any hit or any integrity mismatch.

Checks
------
1. path rules      - excluded directories and names by regex on the package-relative path
2. suffix / name   - executables, databases, key material, media, model weights, archives
3. binary content  - the payload must be text only
4. content rules   - developer absolute paths, ``.local``/``.dsh`` references, private
                     IPs and tunnels, key/token patterns, AI conversation IDs, internal
                     work-order names, private story/IP material, channel/account IDs
5. integrity       - required members, ``MANIFEST.sha256`` vs the real tree,
                     ``version.json`` fields and its ``files`` map vs the manifest

Exit code 0 iff ``verdict == "passed"``.

Usage
-----
    python scan/scanner.py --root release-dist/clapperboard-<build> --out scan/scan-report.json
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCANNER_VERSION = "3"
HERE = Path(__file__).resolve().parent
DEFAULT_RULES = HERE / "rules.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_files(root: Path) -> list[str]:
    out: list[str] = []
    for path in root.rglob("*"):
        if path.is_file():
            out.append(path.relative_to(root).as_posix())
    return sorted(out)


def matches_any(name: str, patterns) -> str | None:
    for pattern in patterns or ():
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(Path(name).name, pattern):
            return pattern
    return None


def path_matches(path: Path, patterns) -> bool:
    return any(fnmatch.fnmatch(path.as_posix(), pattern) for pattern in patterns or ())


def load_rules(path: Path) -> dict:
    rules = json.loads(path.read_text(encoding="utf-8"))
    if rules.get("schema") != "ls5-release-scan/1":
        raise SystemExit(f"unsupported rules schema: {rules.get('schema')!r}")
    return rules


def allowlisted(rules: dict, rel: str, rule_id: str) -> dict | None:
    for entry in rules.get("allowlist") or ():
        if entry.get("rule") != rule_id:
            continue
        if entry.get("disabled_if_hit"):
            continue
        if fnmatch.fnmatch(rel, entry["path"]) or fnmatch.fnmatch(Path(rel).name, entry["path"]):
            return entry
    return None


def scan(root: Path, rules: dict, integrity: bool = True) -> dict:
    files = tree_files(root)
    hits: list[dict] = []
    allowlisted_hits: list[dict] = []
    scanned_text = 0
    scanned_bytes = 0

    allowed_dev = {f"app/development/{name}.py" for name in rules.get("allowed_app_development") or ()}
    opaque_prefixes = tuple(rules.get("opaque_prefixes") or ())
    opaque_files: list[dict] = []

    def add(entry: dict) -> None:
        allowed = allowlisted(rules, entry["path"], entry["rule"])
        if allowed is not None:
            allowlisted_hits.append({**entry, "allow": allowed.get("reason")})
        else:
            hits.append(entry)

    content_cache: dict[str, str] = {}
    for rel in files:
        path = root / rel
        size = path.stat().st_size
        scanned_bytes += size
        # 0. opaque prefixes: bundled runtime (interpreter, wheels, FFmpeg) is
        # binary by nature.  Path rules, suffix rules, the text-only gate and the
        # content rules are skipped for it, but the files are still covered by
        # MANIFEST.sha256, version.json and runtime/manifest.json (check_integrity).
        if opaque_prefixes and rel.startswith(opaque_prefixes):
            opaque_files.append({"path": rel, "bytes": size})
            continue
        # 1. path rules
        for rule in rules.get("path_rules") or ():
            if not re.search(rule["pattern"], rel):
                continue
            if rule["id"] == "excluded-development" and rel in allowed_dev:
                continue
            add({"kind": "path", "rule": rule["id"], "path": rel, "reason": rule["reason"]})
        # 2. suffix / name rules
        for rule in rules.get("suffix_rules") or ():
            if rel.lower().endswith(tuple(rule["suffixes"])):
                add({"kind": "suffix", "rule": rule["id"], "path": rel, "reason": rule["reason"]})
        for rule in rules.get("name_rules") or ():
            if path.name.lower() in {name.lower() for name in rule["names"]}:
                add({"kind": "name", "rule": rule["id"], "path": rel, "reason": rule["reason"]})
        # 3/4. text payload only, then content rules
        with path.open("rb") as handle:
            head = handle.read(4096)
        if b"\x00" in head:
            add({"kind": "binary", "rule": "binary-payload", "path": rel,
                 "reason": "the payload must be text only"})
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            add({"kind": "encoding", "rule": "undecodable-text", "path": rel,
                 "reason": "file is not valid UTF-8"})
            continue
        content_cache[rel] = text
        scanned_text += 1
        for rule in rules.get("content_rules") or ():
            if rule.get("paths") is not None and matches_any(rel, rule["paths"]) is None:
                continue
            pattern = re.compile(rule["pattern"])
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                add({"kind": "content", "rule": rule["id"], "path": rel, "line": line,
                     "value": match.group(0)[:120], "severity": rule.get("severity", "hard"),
                     "reason": rule["reason"]})

    integrity = check_integrity(root, files, content_cache, rules) if integrity else {
        "ok": True, "checks": [], "problems": [], "skipped": "content-only pass (pre-seal build gate)"}
    verdict = "passed" if not hits and integrity["ok"] else "failed"
    return {
        "schema": "ls5-release-scan-report/1",
        "scanner": {"tool": "clapperboard-release/scan/scanner.py", "version": SCANNER_VERSION},
        "rules": {"path": str(DEFAULT_RULES), "schema": rules.get("schema"),
                  "path_rules": len(rules.get("path_rules") or []),
                  "suffix_rules": len(rules.get("suffix_rules") or []),
                  "name_rules": len(rules.get("name_rules") or []),
                  "content_rules": len(rules.get("content_rules") or []),
                  "allowlist": len(rules.get("allowlist") or [])},
        "root": str(root),
        "scanned": {"files": len(files), "text_files": scanned_text, "bytes": scanned_bytes},
        "opaque": {"prefixes": list(opaque_prefixes), "files": len(opaque_files),
                   "bytes": sum(entry["bytes"] for entry in opaque_files),
                   "checked_by": "MANIFEST.sha256 + version.json + runtime/manifest.json"},
        "hits": hits,
        "hit_count": len(hits),
        "allowlisted": allowlisted_hits,
        "allowlisted_count": len(allowlisted_hits),
        "integrity": integrity,
        "verdict": verdict,
    }


def check_integrity(root: Path, files: list[str], texts: dict[str, str], rules: dict) -> dict:
    problems: list[dict] = []
    checks: list[dict] = []

    def check(name: str, ok: bool, detail=None) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})
        if not ok:
            problems.append({"check": name, "detail": detail})

    for required in rules.get("required_members") or ():
        if "*" in required or "?" in required:
            present = any(fnmatch.fnmatch(entry, required) for entry in files)
        else:
            present = required in files
        check(f"member:{required}", present, required)

    manifest_path = root / "MANIFEST.sha256"
    manifest: dict[str, str] = {}
    if manifest_path.is_file():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parts = line.split(None, 1)
            if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                problems.append({"check": "manifest:parse", "detail": line[:120]})
                continue
            manifest[parts[1].strip()] = parts[0]
    check("manifest:present", bool(manifest), len(manifest))
    if manifest:
        actual = {rel: sha256_file(root / rel) for rel in files if rel != "MANIFEST.sha256"}
        missing = sorted(set(manifest) - set(actual))
        extra = sorted(set(actual) - set(manifest))
        bad = sorted(rel for rel in manifest if rel in actual and manifest[rel] != actual[rel])
        check("manifest:covers-tree", not missing and not extra,
              {"missing": missing[:10], "extra": extra[:10]})
        check("manifest:digests", not bad, bad[:10])

    version_path = root / "version.json"
    version = {}
    if version_path.is_file():
        try:
            version = json.loads(version_path.read_text(encoding="utf-8"))
        except ValueError as error:
            problems.append({"check": "version:parse", "detail": str(error)})
        for field in ("product", "product_version", "build_id", "source", "data_contract", "files"):
            check(f"version:field:{field}", field in version)
        files_map = version.get("files") or {}
        expected = {rel: digest for rel, digest in manifest.items() if rel != "version.json"}
        check("version:files-map-matches-manifest", files_map == expected,
              {"version_files": len(files_map), "manifest_files": len(expected)})
        check("version:no-placeholder", "version" not in json.dumps(version.get("release_status", "")))

    build_path = root / "BUILD.json"
    if build_path.is_file():
        try:
            build = json.loads(build_path.read_text(encoding="utf-8"))
            check("build:source-commit", bool((build.get("source") or {}).get("commit")))
            check("build:epoch", isinstance(build.get("source_date_epoch"), int))
            tool = build.get("builder") or build.get("tool") or {}
            check("build:tool-sha", bool(tool.get("sha256")))
        except ValueError as error:
            problems.append({"check": "build:parse", "detail": str(error)})

    runtime_manifest = root / "runtime" / "manifest.json"
    if runtime_manifest.is_file():
        try:
            runtime = json.loads(runtime_manifest.read_text(encoding="utf-8"))
        except ValueError as error:
            problems.append({"check": "runtime:parse", "detail": str(error)})
            runtime = {}
        check("runtime:manifest-schema",
              runtime.get("schema") == "clapperboard-runtime-manifest/1",
              runtime.get("schema"))
        listed = {"runtime/" + str(item.get("path")) for item in runtime.get("files") or ()}
        actual = {rel for rel in files
                  if rel.startswith("runtime/") and rel != "runtime/manifest.json"}
        check("runtime:manifest-covers-tree", listed == actual,
              {"listed": len(listed), "actual": len(actual)})
        check("runtime:python-license", "runtime/python/LICENSE.txt" in files)
        check("runtime:ffmpeg-license", "runtime/ffmpeg/LICENSE.txt" in files)
        python = runtime.get("python") or {}
        check("runtime:python-version", bool(python.get("version")), python.get("version"))
        check("runtime:wheel-count", len(runtime.get("wheels") or ()) >= 31,
              len(runtime.get("wheels") or ()))
        check("runtime:ffmpeg-version", bool((runtime.get("ffmpeg") or {}).get("version")),
              (runtime.get("ffmpeg") or {}).get("version"))

    licence = texts.get("LICENSE", "")
    check("license:gpl3-full-text", "GNU GENERAL PUBLIC LICENSE" in licence and "Version 3, 29 June 2007" in licence
          and len(licence) > 30000, len(licence))
    docs_index = texts.get("docs/README.md", "")
    check("docs:language-index", bool(docs_index), len(docs_index))

    return {"ok": not problems, "checks": checks, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan an LS5 release package for excluded content.")
    parser.add_argument("--root", required=True, help="package root directory")
    parser.add_argument("--rules", default=str(DEFAULT_RULES))
    parser.add_argument("--out", help="write the JSON report here")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        raise SystemExit(f"package root is not a directory: {root}")
    rules = load_rules(Path(args.rules))
    report = scan(root, rules)
    report["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                       encoding="utf-8", newline="\n")
    summary = {
        "verdict": report["verdict"],
        "root": report["root"],
        "files": report["scanned"]["files"],
        "hits": report["hit_count"],
        "allowlisted": report["allowlisted_count"],
        "integrity_ok": report["integrity"]["ok"],
        "problems": len(report["integrity"]["problems"]),
        "out": args.out,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for hit in report["hits"][:40]:
        print(f"  HIT {hit['kind']:8s} {hit['rule']:24s} {hit['path']}"
              + (f":{hit.get('line')}" if hit.get("line") else "")
              + (f"  {hit.get('value', '')!r}" if hit.get("value") else ""), file=sys.stderr)
    for problem in report["integrity"]["problems"][:20]:
        print(f"  PROBLEM {problem['check']}: {problem['detail']}", file=sys.stderr)
    return 0 if report["verdict"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
