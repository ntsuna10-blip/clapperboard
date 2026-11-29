#!/usr/bin/env python3
"""Deterministic builder for the Clapperboard 2.1.0 local release package.

This is the current-tree adaptation of the rc.5 builder (base bb9fa06).  It keeps
the deterministic rules of the rc.5 builder and the same self-verifying package
shape, and it adds the self-contained distribution contract:

* the build source is the pinned integrated tree exported from the repository at
  a commit; the toolchain directory (``tools/release/``) and repository
  metadata are excluded from the release tree, which is not distributed;
* the package is an install-root layout: ``versions/<build-id>/app/`` payload,
  a bundled ``runtime/`` (CPython, the pinned wheels and the FFmpeg subset,
  assembled by ``build/vendor_runtime.py`` from local sources with a per-file
  SHA-256 manifest), and the per-user installer entries
  (``Install.cmd`` / ``Start.cmd`` / ``Uninstall.cmd`` / ``update.cmd``);
* the ten UI catalogs are regenerated from the release-patched package sources
  and the package must then pass its own ``extract.py --check`` /
  ``check.py`` / ``check_docs.py`` gates;
* the exclusion scanner skips the bundled runtime per ``opaque_prefixes`` but
  still verifies it through MANIFEST.sha256, version.json and
  ``runtime/manifest.json``;
* all files written by this tool use ``newline='\n'``, the ZIP uses fixed
  timestamps, sorted members and a fixed compression level.

Everything the build consumes lives under the release toolchain
(``tools/release/``) except the pinned source tree, which the repository has
at a commit; pass it with ``--source-archive`` (deterministic export) or
``--source-tree`` (a directory).

Usage::

    # deterministic source export of the pinned commit (toolchain excluded)
    python tools/release/build/make_snapshot.py --repo <worktree> --commit <sha> \
        --out <tmp>/release-source.zip

    python tools/release/build/vendor_runtime.py --stage <tmp>/runtime-stage

    python tools/release/build/build_release.py \
        --source-archive <tmp>/release-source.zip \
        --runtime-stage <tmp>/runtime-stage \
        --out-dir <release-build-dir>/<build-id>

    # the first time (or after changing the toolchain inputs):
    python tools/release/build/build_release.py --source-archive <tmp>/release-source.zip \
        --out-dir <tmp>/lock-run --write-lock

The build is reproducible on the same platform: the same source archive, the same
toolchain inputs and the same SOURCE_DATE_EPOCH produce the same ZIP SHA-256.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

CANDIDATE = Path(__file__).resolve().parent.parent      # tools/release
REPO_ROOT = CANDIDATE.parent.parent                     # repository worktree
SOURCE = CANDIDATE / "source"
OVERLAY = SOURCE / "release-overlay"
INSTALLER = SOURCE / "installer"
SELECTION = OVERLAY / "selection.json"
LOCK = SOURCE / "inputs.lock.json"
RULES = CANDIDATE / "scan" / "rules.json"
SCANNER = CANDIDATE / "scan" / "scanner.py"
GPL_SOURCE = SOURCE / "gpl-3.0.txt"
BUILD_DIR = CANDIDATE / "build"

PRODUCT = "Clapperboard"
PRODUCT_VERSION = "2.1.0"
BUILD_ID = "2.1.0-release-20261201c"
PACKAGE_NAME = f"clapperboard-{BUILD_ID}"
BASE_COMMIT = "a88aa1b7f2e8c86312a93db8b95ce7dbddaf0fe1"
BASE_COMMIT_SHORT = "a88aa1b"
RELEASE_EPOCH = 1796054400  # fixed release epoch (SOURCE_DATE_EPOCH), 2026-12-01T00:00+08:00
BUILDER_VERSION = "4"
APP_REL = f"versions/{BUILD_ID}/app"
APP_ROOT = Path(APP_REL)
I18N = (f"{APP_REL}/tools/i18n/extract.py", f"{APP_REL}/tools/i18n/check.py",
        f"{APP_REL}/tools/i18n/check_client.mjs", f"{APP_REL}/tools/i18n/check_docs.py")
INSTALL_ENTRIES = ("Install.cmd", "Start.cmd", "Uninstall.cmd", "update.cmd")

RELEASE_DOC_FILES = ("README.md", "INSTALL.md", "USAGE.md", "GITHUB.md",
                     "ATTRIBUTION.md", "CONTRIBUTING.md", "CITATION.cff",
                     "CONTRIBUTORS.md", "LANGUAGES.md")
TRANSLATED_DOC_FILES = ("README.md", "INSTALL.md", "USAGE.md", "GITHUB.md")
POLICY_PENDING_DOC_FILES = ("ATTRIBUTION.md", "CONTRIBUTING.md", "CITATION.cff",
                            "CONTRIBUTORS.md")
LANGS = [
    ("zh-Hant-TW", "繁體中文（臺灣）", "Traditional Chinese (Taiwan)", "source", "complete"),
    ("en", "English", "English", "translated", "complete"),
    ("zh-Hans", "简体中文", "Simplified Chinese", "translated", "complete"),
    ("ja", "日本語", "Japanese", "translated", "complete"),
    ("ko", "한국어", "Korean", "translated", "complete"),
    ("id", "Bahasa Indonesia", "Indonesian", "translated", "complete"),
    ("pt-BR", "Português (Brasil)", "Portuguese (Brazil)", "translated", "complete"),
    ("de", "Deutsch", "German", "translated", "complete"),
    ("ru", "Русский", "Russian", "translated", "complete"),
    ("fr", "Français", "French", "translated", "complete"),
]
UI_LOCALES = tuple(code for code, *_rest in LANGS)
UI_SOURCE_LOCALE = "zh-Hant-TW"
# Public source release: shape-based leak detector. The private identifier
# list used by the internal build is not published.
FORBIDDEN_CATALOG = re.compile(
    r"(?i)[A-Za-z]:[\\\\/]|\\.local[\\\\/]|\\.dsh[\\\\/]|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY")
PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")
LINK = re.compile(r"\]\(([^)\s]+)\)")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_files(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def dump_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8", newline="\n")


def utc_from_epoch(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def run(command: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(cwd) if cwd else None, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def candidate_rel(path: Path) -> str:
    return path.resolve().relative_to(CANDIDATE.resolve()).as_posix()


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------
def input_files() -> list[Path]:
    def keep(path: Path) -> bool:
        return (path.is_file() and path.suffix != ".pyc"
                and "__pycache__" not in path.parts and ".git" not in path.parts)

    files: list[Path] = []
    files += sorted(path for path in INSTALLER.rglob("*") if keep(path))
    files += [GPL_SOURCE, SELECTION, RULES, SCANNER]
    files += sorted(path for path in BUILD_DIR.glob("*.py") if keep(path)
                    and path.name not in {"build_release.py", "make_snapshot.py"})
    files += sorted(path for path in OVERLAY.rglob("*") if keep(path))
    return files


def verify_inputs() -> None:
    if not LOCK.is_file():
        raise SystemExit(f"input lock missing: {LOCK} (run with --write-lock once)")
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    problems = []
    seen = set()
    for entry in lock["files"]:
        if entry["path"] in seen:
            problems.append(f"duplicate lock entry: {entry['path']}")
            continue
        seen.add(entry["path"])
        path = CANDIDATE / entry["path"]
        if not path.is_file():
            problems.append(f"missing input: {entry['path']}")
            continue
        actual = sha256_file(path)
        if actual != entry["sha256"]:
            problems.append(f"input drift: {entry['path']} {actual[:12]} != {entry['sha256'][:12]}")
    if problems:
        raise SystemExit("input lock verification failed:\n  " + "\n  ".join(problems))
    source = lock.get("source") or {}
    if source.get("base_commit") != BASE_COMMIT:
        raise SystemExit("input lock base commit does not match the builder contract")
    if source.get("epoch") != RELEASE_EPOCH:
        raise SystemExit("input lock release epoch does not match the builder contract")
    if not source.get("tree_digest_sha256"):
        raise SystemExit("input lock does not pin the release source tree digest")


def write_lock(source_tree: Path | None) -> None:
    entries: dict[str, str] = {}
    for path in input_files():
        relative = candidate_rel(path)
        entries.setdefault(relative, sha256_file(path))
    if source_tree is not None:
        with tempfile.TemporaryDirectory(prefix="source-tree-") as temp:
            fixed = Path(temp) / "tree"
            prepare_source_tree(source_tree, fixed, verify=False)
            pinned_digest = tree_digest(fixed)
    else:
        existing = json.loads(LOCK.read_text(encoding="utf-8")) if LOCK.is_file() else {}
        pinned_digest = (existing.get("source") or {}).get("tree_digest_sha256")
        if not pinned_digest:
            raise SystemExit("--write-lock needs --source-tree the first time (to pin the tree digest)")
    payload = {
        "schema": "clapperboard-release-inputs/4",
        "note": "every byte that can influence the package (one entry per file); the pinned "
                "release source tree is not distributed and is pinned by its post-fix digest, "
                "not shipped",
        "tool": {"path": "build/build_release.py", "sha256": sha256_file(Path(__file__))},
        "helpers": [{"path": relative, "sha256": sha256_file(CANDIDATE / relative)}
                    for relative in ("build/release_patches.py", "build/package_patches.py",
                                     "build/locale_regen.py", "build/vendor_runtime.py",
                                     "build/make_snapshot.py", "scan/scanner.py")],
        "source": {"base_commit": BASE_COMMIT, "base_commit_short": BASE_COMMIT_SHORT,
                   "epoch": RELEASE_EPOCH,
                   "tree_digest_sha256": pinned_digest,
                   "tree_distributed": False,
                   "tree_note": "pinned integrated tree (base " + BASE_COMMIT_SHORT + ") plus the "
                                "release source fixes; kept internal because it still contains the "
                                "excluded private production material. The toolchain directory "
                                "(tools/release/) is excluded from the tree digest."},
        "files": [{"path": path, "sha256": digest} for path, digest in sorted(entries.items())],
    }
    dump_json(LOCK, payload)
    print(f"input lock written: {LOCK} ({len(entries)} files, tree {pinned_digest[:12]})")


def apply_source_tree_fixes(tree_root: Path) -> None:
    """Apply the rc.5 release source fixes to a copy of the integration tree."""
    module = load_package_patches()
    for entry in module.SOURCE_TREE_REPLACEMENTS:
        path = tree_root / entry["path"]
        if not path.is_file():
            raise SystemExit(f"source tree fix target missing: {entry['path']}")
        text = path.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in text else "\n"
        old = entry["old"].replace("\n", newline)
        new = entry["new"].replace("\n", newline)
        expected = entry.get("count", 1)
        actual = text.count(old)
        if actual != expected:
            raise SystemExit(f"source tree patch drift: {entry['path']}: expected {expected}, found {actual}")
        path.write_bytes(text.replace(old, new).encode("utf-8"))
    shutil.copyfile(OVERLAY / "files" / "check_docs.py", tree_root / "tools" / "i18n" / "check_docs.py")
    shutil.copyfile(OVERLAY / "CONTRIBUTORS.md",
                    tree_root / "development" / "release-docs" / "CONTRIBUTORS.md")


def canonicalise_tree(root: Path) -> None:
    """One canonical line-ending form per file so the export's checkout settings do not matter."""
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            continue
        text = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        if path.suffix.lower() == ".cmd":
            text = text.replace(b"\n", b"\r\n")
        if text != data:
            path.write_bytes(text)


def prepare_source_tree(source_tree: Path, destination: Path, verify: bool = True) -> list[str]:
    """Copy the pinned integration tree, apply the source fixes and lock-check it."""
    if not (source_tree / "studio.py").is_file():
        raise SystemExit(f"--source-tree does not look like the integration tree: {source_tree}")
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source_tree, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # The toolchain (this very directory) is not part of the release source tree,
    # and repository metadata never ships: both are excluded before the digest.
    shutil.rmtree(destination / "tools" / "release", ignore_errors=True)
    for leftover in (".git", ".gitignore", ".gitattributes"):
        target = destination / leftover
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink()
    canonicalise_tree(destination)
    apply_source_tree_fixes(destination)
    if verify:
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        expected = (lock.get("source") or {}).get("tree_digest_sha256")
        actual = tree_digest(destination)
        if not expected or actual != expected:
            raise SystemExit(f"release source tree digest mismatch: {actual[:12]} != {str(expected)[:12]} "
                             f"(wrong --source-tree or drifted source fixes)")
    return tree_files(destination)


# ---------------------------------------------------------------------------
# release patches (runtime modules under app/)
# ---------------------------------------------------------------------------
def load_release_patches():
    sys.path.insert(0, str(CANDIDATE / "build"))
    import release_patches  # noqa: PLC0415
    return release_patches


def load_package_patches():
    sys.path.insert(0, str(CANDIDATE / "build"))
    import package_patches  # noqa: PLC0415
    return package_patches


def insert_import(text: str, statement: str) -> str:
    """Insert ``statement`` after the first top-level import block."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    depth = 0
    started = False
    index = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if depth == 0 and (stripped.startswith("import ") or stripped.startswith("from ")):
            started = True
        if not started:
            continue
        depth += line.count("(") - line.count(")")
        if depth <= 0 and stripped and not stripped.startswith(("import ", "from ", "#", ")")) \
                and not stripped.endswith(","):
            break
    else:
        index = len(lines)
    insertion = index if index < len(lines) else len(lines)
    lines.insert(insertion, statement)
    return newline.join(lines)


def apply_release_patches(root: Path) -> list[dict]:
    module = load_release_patches()
    applied: list[dict] = []
    touched: set[str] = set()
    for patch in module.REPLACEMENTS:
        target = root / APP_ROOT / patch["path"]
        if not target.is_file():
            applied.append({"path": f"{APP_REL}/{patch['path']}", "kind": "skipped",
                            "note": "module is not part of the public payload; " + patch["note"]})
            continue
        text = target.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in text else "\n"
        old = patch["old"].replace("\n", newline)
        new = patch["new"].replace("\n", newline)
        expected = patch.get("count", 1)
        actual = text.count(old)
        if actual != expected:
            raise SystemExit(f"patch drift: {patch['path']}: expected {expected} match(es), found {actual}")
        target.write_bytes(text.replace(old, new).encode("utf-8"))
        touched.add(patch["path"])
        applied.append({"path": f"{APP_REL}/{patch['path']}", "kind": "replacement",
                        "occurrences": actual, "note": patch["note"]})
    for relative, spec in module.FILE_REPLACEMENTS.items():
        source = OVERLAY / "files" / spec["source"]
        target = root / APP_ROOT / relative
        target.write_bytes(source.read_bytes())
        touched.add(relative)
        applied.append({"path": f"{APP_REL}/{relative}", "kind": "whole-file", "note": spec["note"]})
    shutil.copyfile(OVERLAY / "release_env.py", root / APP_ROOT / "release_env.py")
    applied.append({"path": f"{APP_REL}/release_env.py", "kind": "new-file",
                    "note": "release overlay module resolving external locations at runtime"})
    for relative in sorted(touched):
        if not relative.endswith(".py"):
            continue
        target = root / APP_ROOT / relative
        text = target.read_bytes().decode("utf-8")
        if "release_env" in text and "import release_env" not in text:
            target.write_bytes(insert_import(text, "import release_env").encode("utf-8"))
    return applied


def apply_package_replacements(root: Path) -> list[dict]:
    module = load_package_patches()
    applied: list[dict] = []
    for patch in module.PACKAGE_REPLACEMENTS:
        target = root / patch["path"]
        if not target.is_file():
            raise SystemExit(f"package replacement target missing: {patch['path']}")
        text = target.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in text else "\n"
        old = patch["old"].replace("\n", newline)
        new = patch["new"].replace("\n", newline)
        expected = patch.get("count", 1)
        actual = text.count(old)
        if actual != expected:
            raise SystemExit(f"package patch drift: {patch['path']}: expected {expected}, found {actual}")
        target.write_bytes(text.replace(old, new).encode("utf-8"))
        applied.append({"path": patch["path"], "kind": "replacement",
                        "occurrences": actual, "note": patch["note"]})
    return applied


# ---------------------------------------------------------------------------
# staging
# ---------------------------------------------------------------------------
def stage_payload(package_root: Path, tree_root: Path) -> dict:
    selection = json.loads(SELECTION.read_text(encoding="utf-8"))
    included: list[str] = []
    for relative in selection["payload"]:
        source = OVERLAY / "release_env.py" if relative == "release_env.py" else tree_root / relative
        if not source.is_file():
            raise SystemExit(f"selection names a missing source file: {relative}")
        target = package_root / APP_ROOT / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        included.append(f"{APP_REL}/{relative}")
    detail, summary = build_excluded_list(selection, tree_root)
    return {"included": included, "excluded_detail": detail, "excluded_summary": summary}


def build_excluded_list(selection: dict, tree_root: Path) -> tuple[list[dict], list[dict]]:
    """Return (detailed list for the candidate record, category summary for BUILD.json)."""
    tracked = tree_files(tree_root)
    included = set(selection["payload"])
    reasons = {
        "development/": ("internal development records / non-runtime modules",
                         "internal records and tools"),
        "docs/": ("internal development documents", "internal documents"),
        ".agents/": ("agent configuration", "agent / developer configuration"),
        ".claude/": ("agent configuration", "agent / developer configuration"),
        ".githooks/": ("git hook samples", "git hook samples"),
        "tests/": ("test suite stays in the source repository", "test suite"),
        "scripts/": ("internal release-engineering scripts", "release-engineering scripts"),
        "integrations/": ("adapted third-party integration stays in the source repository",
                          "third-party integration (repository only)"),
        "archive/": ("archived material", "archived material"),
    }
    private = selection.get("private_excluded") or []
    private_modules = {name.replace(".", "/") + ".py" for name in private}
    detail: list[dict] = []
    summary: dict[str, dict] = {}
    for relative in tracked:
        if relative in included:
            continue
        category = reason = None
        for prefix, (text, label) in reasons.items():
            if relative.startswith(prefix):
                category, reason = label, text
                break
        if category is None and relative in private_modules:
            category = "private production pipeline (excluded by policy)"
            reason = category
        if category is None and relative.endswith(".md") and relative.startswith("production/"):
            category = "private story canon / internal production note"
            reason = category
        if category is None and relative.endswith(".md"):
            category = "internal or development document"
            reason = category
        if category is None:
            category = "not part of the distributable payload"
            reason = category
        detail.append({"path": relative, "reason": reason})
        entry = summary.setdefault(category, {"category": category, "files": 0, "reason": reason})
        entry["files"] += 1
    return detail, sorted(summary.values(), key=lambda item: item["category"])


def copy_installer(root: Path) -> list[str]:
    """Stage the per-user installer contract: entries, PowerShell installers, control tool."""
    copied = []
    for name in INSTALL_ENTRIES:
        shutil.copyfile(INSTALLER / "cmd" / name, root / name)
        copied.append(name)
    install_dir = root / "install"
    install_dir.mkdir(parents=True, exist_ok=True)
    for name in ("Install.ps1", "Uninstall.ps1"):
        shutil.copyfile(INSTALLER / name, install_dir / name)
        copied.append(f"install/{name}")
    target = root / "bin" / "clapperboard.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(INSTALLER / "clapperboard.py", target)
    copied.append("bin/clapperboard.py")
    shutil.copyfile(OVERLAY / "README-PORTABLE.md", root / "README-PORTABLE.md")
    copied.append("README-PORTABLE.md")
    return copied


def copy_release_material(root: Path, tree_root: Path) -> list[str]:
    docs_source = tree_root / "development" / "release-docs"
    copied = []
    for name in RELEASE_DOC_FILES:
        if name == "CONTRIBUTORS.md":
            continue  # generated into the package from the release overlay
        source = docs_source / name
        if not source.is_file():
            raise SystemExit(f"missing release document in the source tree: {name}")
        shutil.copyfile(source, root / name)
        copied.append(name)
    shutil.copyfile(OVERLAY / "CONTRIBUTORS.md", root / "CONTRIBUTORS.md")
    copied.append("CONTRIBUTORS.md")
    for relative in ("LICENSE", "COPYRIGHT", "NOTICE", "THIRD_PARTY_NOTICES.md",
                     "THIRD_PARTY_LICENSES.json", "CHANGELOG.md", "SOURCE-OFFER.md"):
        shutil.copyfile(OVERLAY / relative, root / relative)
        copied.append(relative)
    for source in sorted((OVERLAY / "LICENSES").glob("*")):
        target = root / "LICENSES" / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied.append(f"LICENSES/{source.name}")
    for source in sorted((OVERLAY / "docs").rglob("*")):
        if source.is_file():
            relative = source.relative_to(OVERLAY).as_posix()
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            copied.append(relative)
    for code, _native, _english, status, _ui in LANGS:
        if status != "translated":
            continue
        locale_dir = docs_source / code
        for name in TRANSLATED_DOC_FILES:
            source = locale_dir / name
            if not source.is_file():
                raise SystemExit(f"missing translated release document: {source}")
            relative = f"docs/{code}/{name}"
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            copied.append(relative)
    return copied


def render_dependencies(runtime_manifest: dict) -> str:
    lines = [
        "# Third-party Python dependencies (bundled in this package)",
        "",
        "This package bundles the CPython 3.14.10 embeddable runtime and the pinned",
        "Python wheels below, unpacked under runtime/python/Lib/site-packages. The table",
        "records the exact versions, the license metadata of the bundled wheel and the",
        "upstream project URL. Per-file SHA-256 values are in runtime/manifest.json;",
        "license texts are in LICENSES/wheels/ and LICENSES/PSF-2.0.txt.",
        "",
        "| Package | Version | License (wheel metadata) | Homepage |",
        "|---|---|---|---|",
    ]
    for item in runtime_manifest.get("wheels") or ():
        license_value = (item.get("license") or "see upstream")[:90]
        homepage = item.get("homepage") or "see PyPI project page"
        lines.append(f"| `{item['name']}` | `{item['version']}` | {license_value.replace('|', '/')} "
                     f"| {homepage} |")
    lines += [
        "",
        "The FFmpeg 9.0.2 subset is a GPLv3 build; see SOURCE-OFFER.md and",
        "THIRD_PARTY_NOTICES.md. ComfyUI, model weights and fonts are not distributed",
        "here and are installed separately by the user under their own licenses.",
        "",
    ]
    return "\n".join(lines)

def render_third_party_licenses(runtime_manifest: dict) -> str:
    """Merge the bundled-runtime inventory into the third-party license record."""
    payload = json.loads((OVERLAY / "THIRD_PARTY_LICENSES.json").read_text(encoding="utf-8"))
    payload["generated_for"] = f"Clapperboard {PRODUCT_VERSION} local release build ({BUILD_ID})"
    bundled = {item["name"] for item in runtime_manifest["wheels"]}
    for item in payload.get("declared_python_dependencies") or ():
        if item.get("name") in bundled:
            item["distributed"] = True
            item["note"] = ("bundled in runtime/python/Lib/site-packages; license text in "
                            "LICENSES/wheels/" + str(item.get("name")).lower().replace("-", "_"))
        else:
            item["distributed"] = False
            item["note"] = "declared for development or optional use; not bundled in this package"
    for entry in payload.get("external_not_distributed") or ():
        if str(entry.get("component", "")).startswith(("CPython", "FFmpeg")):
            entry["distributed"] = True
            entry["note"] = ("bundled in runtime/; the exact files, SHA-256, source and license "
                             "are recorded in runtime/manifest.json")
    payload["bundled_runtime"] = {
        "note": "the package is self-contained: the runtime below is redistributed here; every "
                "file is listed with SHA-256, source and license in runtime/manifest.json",
        "python": runtime_manifest["python"],
        "ffmpeg": runtime_manifest["ffmpeg"],
        "python_wheels": [{"name": item["name"], "version": item["version"],
                           "license": item["license"], "homepage": item["homepage"],
                           "wheel": item["wheel"], "sha256": item["sha256"],
                           "license_dir": item["license_dir"]}
                          for item in runtime_manifest["wheels"]],
    }
    payload["distribution_model"] = ("self-contained per-user package: bundled CPython runtime, "
                                     "pinned wheels and FFmpeg subset under runtime/; ComfyUI, "
                                     "llama.cpp, model weights, fonts and media are NOT distributed")
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def copy_source_language_copies(root: Path) -> list[str]:
    """``docs/zh-Hant-TW/`` mirrors the (already fixed) package root documents."""
    copied = []
    for name in TRANSLATED_DOC_FILES:
        relative = f"docs/{UI_SOURCE_LOCALE}/{name}"
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)
        copied.append(relative)
    return copied


def normalize_doc_links(root: Path) -> list[dict]:
    """Point every ``docs/<locale>/`` link at the package root / sibling copy."""
    changed: list[dict] = []
    docs = root / "docs"
    for locale in UI_LOCALES:
        locale_dir = docs / locale
        if not locale_dir.is_dir():
            continue
        for path in sorted(locale_dir.glob("*.md")):
            text = path.read_bytes().decode("utf-8")
            matches: list[str] = []

            def replace(match: re.Match) -> str:
                target = match.group(1)
                if re.match(r"^(?:https?:|mailto:|#|/)", target):
                    return match.group(0)
                name = Path(target).name
                if name in TRANSLATED_DOC_FILES:
                    fixed = name  # sibling document in the same locale folder
                elif target.startswith("../../"):
                    fixed = target
                elif target.startswith("../"):
                    fixed = "../../" + target[3:]
                else:
                    fixed = "../../" + target
                if fixed != target:
                    matches.append(f"{target} -> {fixed}")
                return f"]({fixed})"

            updated = LINK.sub(replace, text)
            if updated != text:
                path.write_bytes(updated.encode("utf-8"))
                changed.append({"path": path.relative_to(root).as_posix(), "links": matches})
    return changed


def verify_doc_link_targets(root: Path) -> dict:
    problems: list[str] = []
    checked = 0
    for locale in UI_LOCALES:
        for path in sorted((root / "docs" / locale).glob("*.md")):
            text = path.read_text(encoding="utf-8")
            for match in LINK.finditer(text):
                target = match.group(1)
                if re.match(r"^(?:https?:|mailto:|#|/)", target):
                    continue
                checked += 1
                if not (path.parent / target).resolve().is_file():
                    problems.append(f"{path.relative_to(root).as_posix()}: {target}")
    return {"checked": checked, "broken": problems, "ok": not problems}


# ---------------------------------------------------------------------------
# ten-language UI verification and regeneration
# ---------------------------------------------------------------------------
def regenerate_locales(package_root: Path, tree_root: Path, work_dir: Path) -> dict:
    sys.path.insert(0, str(CANDIDATE / "build"))
    import locale_regen  # noqa: PLC0415
    return locale_regen.regenerate(package_root, tree_root, work_dir, sys.executable, APP_REL)


def verify_ui_locales(root: Path) -> dict:
    locales_dir = root / APP_ROOT / "web" / "locales"
    payloads = {}
    for code in UI_LOCALES:
        path = locales_dir / f"{code}.json"
        if not path.is_file():
            raise SystemExit(f"UI catalog missing from payload: {path}")
        payloads[code] = json.loads(path.read_text(encoding="utf-8"))
    source_entries = payloads[UI_SOURCE_LOCALE]["entries"]
    problems: list[str] = []
    summary: dict[str, dict] = {}
    for code in UI_LOCALES:
        payload = payloads[code]
        entries = payload.get("entries") or {}
        status = payload.get("status")
        keys_field = payload.get("keys")
        if status != "complete":
            problems.append(f"{code}: status={status!r} (expected complete)")
        if keys_field != len(entries):
            problems.append(f"{code}: keys field {keys_field!r} != {len(entries)} entries")
        missing = sorted(set(source_entries) - set(entries))
        extra = sorted(set(entries) - set(source_entries))
        if missing:
            problems.append(f"{code}: {len(missing)} missing keys {missing[:5]}")
        if extra:
            problems.append(f"{code}: {len(extra)} unknown keys {extra[:5]}")
        placeholder_mismatch = [key for key in source_entries
                                if key in entries
                                and sorted(PLACEHOLDER.findall(source_entries[key]))
                                != sorted(PLACEHOLDER.findall(entries[key]))]
        if placeholder_mismatch:
            problems.append(f"{code}: placeholder mismatch {placeholder_mismatch[:5]}")
        leaked = [key for key, value in entries.items()
                  if isinstance(value, str) and FORBIDDEN_CATALOG.search(value)]
        if leaked:
            problems.append(f"{code}: private identifiers left in catalog {leaked[:5]}")
        summary[code] = {"keys": len(entries), "status": status,
                         "placeholders_ok": not placeholder_mismatch,
                         "private_identifiers": len(leaked)}
    if problems:
        raise SystemExit("UI catalog verification failed:\n  " + "\n  ".join(problems))
    return {"source": UI_SOURCE_LOCALE, "locales": summary,
            "all_complete": all(row["status"] == "complete" for row in summary.values()),
            "keys_per_locale": len(source_entries),
            "checks": ["status=complete", "keys field", "key set parity",
                       "placeholder parity", "private identifier removal"]}


# ---------------------------------------------------------------------------
# package gates (run with the package's own tools)
# ---------------------------------------------------------------------------
def sanitize_output(text: str, root: Path) -> str:
    """Keep absolute build-machine paths out of the shipped BUILD.json."""
    text = text.replace(str(root), "<package>").replace(str(CANDIDATE), "<candidate>")
    return re.sub(r"[A-Za-z]:\\\\[^\s\"']+", "<path>", text)


def run_package_gates(root: Path) -> dict:
    gates: dict[str, dict] = {}
    commands = {
        "extract_check": [sys.executable, "-B", "-X", "utf8", I18N[0], "--check"],
        "i18n_check": [sys.executable, "-B", "-X", "utf8", I18N[1]],
        "docs_check": [sys.executable, "-B", "-X", "utf8", I18N[3]],
    }
    node = shutil.which("node")
    if node:
        commands["client_check"] = [node, I18N[2]]
    for name, command in commands.items():
        completed = run(command, cwd=root)
        combined = sanitize_output(completed.stdout + completed.stderr, root).strip()
        tail = combined.splitlines()
        gates[name] = {"command": " ".join(command[1:]) if name != "client_check"
                       else "node " + I18N[2], "rc": completed.returncode,
                       "output": tail[-6:]}
        if completed.returncode != 0:
            raise SystemExit(f"package gate failed: {name} rc={completed.returncode}\n"
                             + "\n".join(tail[-20:]))
    return gates


# ---------------------------------------------------------------------------
# bundled runtime
# ---------------------------------------------------------------------------
def load_vendor_runtime():
    sys.path.insert(0, str(BUILD_DIR))
    import vendor_runtime  # noqa: PLC0415
    return vendor_runtime


def resolve_source_commit(explicit: str | None) -> str:
    """The repository commit the release source archive was exported from."""
    if explicit:
        return explicit.strip()
    completed = run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"])
    return completed.stdout.strip() if completed.returncode == 0 else "unknown"


def stage_runtime(package_root: Path, runtime_stage: Path | None) -> dict:
    """Copy a pre-vendored runtime stage, or assemble the runtime from local sources."""
    module = load_vendor_runtime()
    if runtime_stage is not None:
        source = runtime_stage.resolve()
        if not (source / "runtime").is_dir():
            raise SystemExit("runtime stage does not contain runtime/: " + str(source))
        if not module.verify(source / "runtime")["ok"]:
            raise SystemExit("runtime stage failed manifest verification: " + str(source))
        shutil.copytree(source / "runtime", package_root / "runtime")
        if (source / "LICENSES").is_dir():
            shutil.copytree(source / "LICENSES", package_root / "LICENSES", dirs_exist_ok=True)
        origin = "runtime stage (verified)"
    else:
        result = module.stage(package_root / "runtime",
                              {"psf_zip": module.DEFAULT_SOURCES["psf_zip"],
                               "wheelhouse": module.DEFAULT_SOURCES["wheelhouse"],
                               "ffmpeg_build": module.DEFAULT_SOURCES["ffmpeg_build"]},
                              package_root / "LICENSES")
        if not result["report"]["ok"]:
            raise SystemExit("vendored runtime failed manifest verification: "
                             + "; ".join(result["report"]["problems"][:10]))
        origin = "vendored from local sources (no network)"
    manifest = json.loads((package_root / "runtime" / "manifest.json").read_text(encoding="utf-8"))
    return {"origin": origin, "manifest": manifest,
            "verified": module.verify(package_root / "runtime")}


def run_runtime_gates(package_root: Path) -> dict:
    """Prove the bundled runtime can import the app's dependencies and run the tools."""
    runtime = package_root / "runtime"
    python = runtime / "python" / "python.exe"
    ffprobe = runtime / "ffmpeg" / "bin" / "ffprobe.exe"
    ffmpeg = runtime / "ffmpeg" / "bin" / "ffmpeg.exe"
    app = package_root / APP_ROOT
    gates: dict[str, dict] = {}
    checks = {
        "python_stdlib": ([str(python), "-Es", "-X", "utf8", "-B", "-c",
                           "import sqlite3, ssl, ctypes, json, http.server, zipfile; print('stdlib-ok')"], None),
        "python_dependencies": ([str(python), "-Es", "-X", "utf8", "-B", "-c",
                                 "import mcp, mcp_types, pydantic, pydantic_core, PIL, win32api, "
                                 "pywintypes, pythoncom, cryptography, uvicorn, jsonschema, jwt, "
                                 "truststore, starlette, anyio, httpx2, packaging; print('imports-ok')"],
                                None),
        "app_import": ([str(python), "-Es", "-X", "utf8", "-B", "-c",
                        "import release_env, production.release_info as release; "
                        "print(release.about_payload()['version'])"], app),
        "ffprobe": ([str(ffprobe), "-version"], None),
        "ffmpeg_version": ([str(ffmpeg), "-version"], None),
        "ffmpeg_encode": ([str(ffmpeg), "-hide_banner", "-nostdin", "-f", "lavfi",
                           "-i", "testsrc=duration=0.1:size=64x64:rate=10",
                           "-f", "null", "-"], None),
    }
    # ffmpeg reports wall-clock fps/speed/bitrate values that depend on machine load,
    # so the recorded evidence is the stable part only: a byte-identical rebuild must
    # produce a byte-identical BUILD.json.
    volatile = re.compile(r"\b(?:fps|speed|time|bitrate|elapsed|Lsize|dup|drop)=")
    for name, (command, cwd) in checks.items():
        completed = run(command, cwd=cwd)
        combined = sanitize_output(completed.stdout + completed.stderr, package_root).strip()
        tail = combined.splitlines()
        stable = [line for line in tail if not volatile.search(line)][-4:]
        if name == "ffmpeg_encode":
            stable = ["rc=0: lavfi testsrc -> null encode succeeded"]
        gates[name] = {"command": " ".join(Path(part).name if i == 0 else part
                                           for i, part in enumerate(command)),
                       "rc": completed.returncode, "output": stable}
        if completed.returncode != 0:
            raise SystemExit("runtime gate failed: " + name + " rc=" + str(completed.returncode)
                             + "\n" + "\n".join(tail[-20:]))
    return gates


# ---------------------------------------------------------------------------
# meta files + package
# ---------------------------------------------------------------------------
def write_build_json(root: Path, context: dict) -> dict:
    meta = context["meta"]
    runtime = context["runtime"]
    manifest = runtime["manifest"]
    payload = {
        "schema": "clapperboard-release-build/3",
        "product": PRODUCT,
        "product_version": PRODUCT_VERSION,
        "build_id": BUILD_ID,
        "release_status": "candidate-not-published",
        "published": False,
        "source": {
            "commit": meta["source_commit"],
            "commit_short": meta["source_commit"][:7],
            "base_commit": BASE_COMMIT,
            "base_commit_short": BASE_COMMIT_SHORT,
            "kind": "integrated-tree export plus the recorded release source patches",
            "release_tree_files_sha256": meta["release_tree_digest"],
            "release_tree_distributed": False,
            "release_tree_note": "the pinned integrated tree is kept internal (it still contains the "
                                 "excluded private production material); it is pinned by the post-fix "
                                 "tree digest and rebuilt from the integrated commit with the "
                                 "delivered build inputs",
            "toolchain": {"path": "tools/release/", "note": "the release toolchain lives in the "
                                                          "repository and is excluded from the release "
                                                          "source tree, so it never ships"},
        },
        "source_date_epoch": RELEASE_EPOCH,
        "built_at": meta["built_at"],
        "builder": {"path": "build/build_release.py", "version": BUILDER_VERSION,
                    "sha256": sha256_file(Path(__file__))},
        "build_tools": meta["build_tools"],
        "inputs_lock": {"path": "source/inputs.lock.json", "sha256": sha256_file(LOCK),
                        "entries": meta["lock_entries"]},
        "rules": {"path": "scan/rules.json", "sha256": sha256_file(RULES)},
        "selection": {"path": "source/release-overlay/selection.json",
                      "sha256": sha256_file(SELECTION), "files": meta["selection_files"]},
        "release_patches": context["release_patches"],
        "package_patches": context["package_patches"],
        "source_tree_patches": {
            "count": context["source_tree_patch_count"],
            "note": "retired-work names and titles removed from the shipped translated documents; "
                    "the zh-Hant-TW source documents were already neutralised in the integrated "
                    "tree. The resulting release source tree stays internal (not distributed)",
        },
        "install_contract": {
            "layout": "per-user install root, no administrator rights",
            "default_root": "%LOCALAPPDATA%\\Clapperboard",
            "root_override": "Install.cmd <root> or LS5_INSTALL_ROOT / LS5_ROOT",
            "entries": list(INSTALL_ENTRIES) + ["install/Install.ps1", "install/Uninstall.ps1",
                                                "bin/clapperboard.py"],
            "registry_writes": 0,
            "services": 0,
            "scheduled_tasks": 0,
            "admin_prompt": False,
            "data_dir": "<root>/data (inside the install root; LS5_DATA_DIR overrides)",
            "runtime": "bundled under <root>/runtime; no system Python, no pip, no network at "
                       "install time",
            "installer": "copies the program files, verifies MANIFEST.sha256, checks the bundled "
                         "interpreter and FFmpeg, creates the data directory and writes install.json",
            "update": "versions/<build-id>/app is installed beside the old build and an atomic "
                      "pointer switches; data is never touched; --rollback switches back",
            "uninstall": "program files and install state removed; data is kept unless --purge",
        },
        "bundled_runtime": {
            "manifest": "runtime/manifest.json",
            "manifest_sha256": runtime["verified"]["manifest_sha256"],
            "files": manifest["totals"]["files"],
            "bytes": manifest["totals"]["bytes"],
            "origin": runtime["origin"],
            "network_used": False,
            "python": manifest["python"],
            "ffmpeg": manifest["ffmpeg"],
            "wheels": len(manifest["wheels"]),
            "note": "assembled by build/vendor_runtime.py from local sources; every file carries "
                    "sha256, source and license in runtime/manifest.json",
        },
        "excluded": context["excluded_summary"],
        "content_policy": {
            "locked_dialogue_distributed": False,
            "private_story_canon_files_distributed": False,
            "private_production_pipelines_distributed": False,
            "comfyui_and_llama_cpp_runtime_distributed": False,
            "model_weights_distributed": False,
            "review_subtitles": "ships as a generic subtitle retimer: the module API is unchanged "
                                "but the locked per-shot dialogue/timing table is not distributed "
                                "(empty SHOT_9 / ANIMATION_CUES; a deployment supplies its own)",
            "retired_work_names": "retired-work character names and titles were removed from the "
                                  "shipped documents; the rights statement and the CLI command "
                                  "text are unchanged",
            "reference_sheet_labels": "the private scene/prop labels are replaced with the generic "
                                      "scene/prop wording used by the patched UI sources",
            "internal_development_labels": "work-package numbers, branch names and integration-role "
                                           "wording removed from shipped text; build provenance "
                                           "stays in this file and in the build record",
            "allowed_content": "the public channel name and product identity that the maintainer's "
                               "release documents already publish",
        },
        "language_policy": {
            "document_source_language": UI_SOURCE_LOCALE,
            "document_translated_files": list(TRANSLATED_DOC_FILES),
            "document_policy_pending_files": list(POLICY_PENDING_DOC_FILES),
            "documents": [{"locale": code, "native": native, "status": status,
                           "files": list(TRANSLATED_DOC_FILES), "path": f"docs/{code}/"}
                          for code, native, _english, status, _ui in LANGS],
            "ui_locales": [{"locale": code, "native": native, "status": ui}
                           for code, native, _english, _docs, ui in LANGS],
            "ui_verification": context["ui"],
            "ui_catalog_regeneration": context["locale_report"],
            "document_links": "relative links in docs/<locale>/ are normalised to ../../ and the "
                              "package document checker verifies that every target resolves",
        },
        "reproducibility": {
            "mechanism": "deterministic source archive (canonical line endings, fixed zip) + "
                         "SHA-256 locked toolchain inputs + SOURCE_DATE_EPOCH + fixed ZIP "
                         "timestamps/order/compression + runtime manifest with per-file SHA-256",
            "platform_scope": "verified byte-identical rebuilds on the same platform "
                              "(Windows x64 + CPython 3.14.10); cross-platform byte reproducibility "
                              "is not claimed because the ZIP deflate output and text handling "
                              "depend on the toolchain",
            "line_endings": "files written by the build use newline='\\n'; *.cmd keeps CRLF; the "
                            "source archive canonicalises every text file",
            "rebuild_recipe": "export the pinned commit with build/make_snapshot.py, assemble the "
                              "runtime with build/vendor_runtime.py, set SOURCE_DATE_EPOCH="
                              + str(RELEASE_EPOCH) + " and run build/build_release.py "
                              "--source-archive <zip> --out-dir <dir> twice; compare the ZIP "
                              "SHA-256 and the package tree digest",
        },
        "build_gates": context["gates"],
    }
    dump_json(root / "BUILD.json", payload)
    return payload


def write_meta(root: Path, context: dict) -> dict:
    meta = context["meta"]
    runtime = context["runtime"]
    manifest = runtime["manifest"]
    files = {relative: sha256_file(root / relative)
             for relative in tree_files(root) if relative not in ("version.json", "MANIFEST.sha256")}
    data_contract = {
        "mechanism": "pluggable",
        "declared_schema_level": 0,
        "reads_levels": [0],
        "migration": "none",
        "probes": [
            "sqlite.PRAGMA user_version",
            "provider_preferences_v1.schema_level (optional column)",
            "schema_state_v1.level (optional alternative table)",
        ],
        "adopted_by_home": False,
        "source": "release-builder declaration; the schema-level contract is not adopted by the "
                  "integration line yet",
    }
    documents = {code: {"native": native, "status": status, "files": list(TRANSLATED_DOC_FILES)}
                 for code, native, _english, status, _ui in LANGS}
    version = {
        "product": PRODUCT,
        "display_name": "拍板 Clapperboard",
        "product_version": PRODUCT_VERSION,
        "build_id": BUILD_ID,
        "release_status": "candidate-not-published",
        "license": "GPL-3.0-only",
        "copyright": "Copyright © 2026 林宏達",
        "source": {
            "commit": meta["source_commit"],
            "commit_short": meta["source_commit"][:7],
            "base_commit": BASE_COMMIT,
            "base_commit_short": BASE_COMMIT_SHORT,
            "kind": "pinned integrated tree plus the recorded release source patches",
            "release_tree_files_sha256": meta["release_tree_digest"],
            "note": "the release source tree is internal and not distributed; BUILD.json records "
                    "every patch and runtime/manifest.json records every bundled file",
        },
        "built_by": {"tool": "build/build_release.py", "version": BUILDER_VERSION,
                     "built_at": meta["built_at"]},
        "python": {"implementation": "CPython", "version": manifest["python"]["version"],
                   "bits": 64, "bundled": True,
                   "interpreter": "runtime/python/python.exe",
                   "note": "the package ships its own interpreter and wheels; no system Python, "
                           "pip, venv or network access is needed"},
        "runtime": {"manifest": "runtime/manifest.json",
                    "manifest_sha256": runtime["verified"]["manifest_sha256"],
                    "files": manifest["totals"]["files"],
                    "bytes": manifest["totals"]["bytes"],
                    "wheels": len(manifest["wheels"]),
                    "ffmpeg_version": manifest["ffmpeg"]["version"],
                    "ffmpeg_license": manifest["ffmpeg"]["license"]},
        "install": {"layout": "per-user",
                    "default_root": "%LOCALAPPDATA%\\Clapperboard",
                    "entries": list(INSTALL_ENTRIES),
                    "requires_admin": False,
                    "registry_writes": 0,
                    "services": 0,
                    "scheduled_tasks": 0,
                    "data_dir": "<root>/data",
                    "app_dir": APP_REL},
        "requirements_lock_sha256": files.get(f"{APP_REL}/requirements-lock.txt"),
        "data_contract": data_contract,
        "release": {
            "published": False,
            "documents_source_language": UI_SOURCE_LOCALE,
            "documents": documents,
            "documents_translated": [code for code, _n, _e, status, _u in LANGS
                                     if status == "translated"],
            "documents_pending": [code for code, _n, _e, status, _u in LANGS
                                  if status == "pending"],
            "documents_policy_pending_files": list(POLICY_PENDING_DOC_FILES),
            "ui_locales_complete": [code for code, _n, _e, _d, ui in LANGS if ui == "complete"],
            "ui_keys": context["ui"]["keys_per_locale"],
            "locked_dialogue_distributed": False,
            "private_story_canon_distributed": False,
            "bundled_runtime_distributed": True,
            "build_record": "BUILD.json",
        },
        "audit": context["audit"],
        "files": files,
    }
    version["package"] = {
        "file_count": len(files) + 2,
        "total_bytes": sum((root / relative).stat().st_size for relative in files),
        "manifest": "MANIFEST.sha256",
        "sha256_list_excludes": ["version.json", "MANIFEST.sha256"],
        "note": "file_count counts version.json and MANIFEST.sha256 too",
    }
    dump_json(root / "version.json", version)
    manifest_entries = {relative: sha256_file(root / relative)
                        for relative in tree_files(root) if relative != "MANIFEST.sha256"}
    (root / "MANIFEST.sha256").write_text(
        "".join(f"{manifest_entries[relative]}  {relative}\n" for relative in sorted(manifest_entries)),
        encoding="utf-8", newline="\n")
    return {"version": version, "manifest": manifest_entries}


def deterministic_zip(root: Path, out_zip: Path, top_name: str) -> dict:
    members = tree_files(root)
    stamp = (1980, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for relative in members:
            info = zipfile.ZipInfo(f"{top_name}/{relative}", date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            info.create_system = 3
            archive.writestr(info, (root / relative).read_bytes())
    return {"name": out_zip.name, "sha256": sha256_file(out_zip), "bytes": out_zip.stat().st_size,
            "members": len(members)}


def tree_digest(root: Path) -> str:
    lines = "".join(f"{sha256_file(root / relative)}  {relative}\n" for relative in tree_files(root))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def run_scanner(root: Path, integrity: bool = False) -> dict:
    sys.path.insert(0, str(SCANNER.parent))
    import scanner  # noqa: PLC0415
    rules = scanner.load_rules(RULES)
    return scanner.scan(root, rules, integrity=integrity)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def build(out_dir: Path, source_archive: Path | None, source_tree: Path | None,
          runtime_stage: Path | None, source_commit: str) -> dict:
    verify_inputs()
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH") or RELEASE_EPOCH)
    if epoch != RELEASE_EPOCH:
        raise SystemExit(f"SOURCE_DATE_EPOCH {epoch} does not match the recorded release epoch {RELEASE_EPOCH}")
    out_dir = Path(out_dir).resolve()
    package_root = out_dir / PACKAGE_NAME
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (package_root / APP_ROOT).mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="release-source-") as temp:
        temp_path = Path(temp)
        if source_archive is not None:
            sys.path.insert(0, str(BUILD_DIR))
            import make_snapshot  # noqa: PLC0415
            tree_input = temp_path / "export"
            make_snapshot.extract(Path(source_archive).resolve(), tree_input)
        else:
            tree_input = Path(source_tree).resolve()
        tree_root = temp_path / "release-tree"
        prepare_source_tree(tree_input, tree_root)
        release_tree_digest = tree_digest(tree_root)
        staged = stage_payload(package_root, tree_root)
        patches = apply_release_patches(package_root)
        wrapper = copy_installer(package_root)
        material = copy_release_material(package_root, tree_root)
        package_patches = apply_package_replacements(package_root)
        source_copies = copy_source_language_copies(package_root)
        link_changes = normalize_doc_links(package_root)
        link_check = verify_doc_link_targets(package_root)
        if not link_check["ok"]:
            raise SystemExit("document link targets do not resolve:\n  " + "\n  ".join(link_check["broken"][:20]))
        payload_release = json.loads((package_root / APP_ROOT / "production" / "release.json")
                                     .read_text(encoding="utf-8"))
        if payload_release.get("version") != PRODUCT_VERSION:
            raise SystemExit(f"payload release identity mismatch: {payload_release.get('version')!r} "
                             f"!= {PRODUCT_VERSION!r} (update release_patches.py)")
        with tempfile.TemporaryDirectory(prefix="locale-work-") as locale_temp:
            locale_report = regenerate_locales(package_root, tree_root, Path(locale_temp))
        ui = verify_ui_locales(package_root)
    runtime = stage_runtime(package_root, runtime_stage)
    dependencies = render_dependencies(runtime["manifest"])
    (package_root / "THIRD_PARTY_DEPENDENCIES.md").write_text(dependencies, encoding="utf-8",
                                                              newline="\n")
    material.append("THIRD_PARTY_DEPENDENCIES.md")
    licenses = render_third_party_licenses(runtime["manifest"])
    (package_root / "THIRD_PARTY_LICENSES.json").write_text(licenses, encoding="utf-8",
                                                            newline="\n")
    material.append("THIRD_PARTY_LICENSES.json (bundled runtime block)")
    gates = run_package_gates(package_root)
    gates["document_links"] = {
        "command": "internal: docs/<locale>/ relative link targets resolve",
        "rc": 0, "output": [f"{link_check['checked']} relative link(s) resolve"]}
    runtime_gates = run_runtime_gates(package_root)
    for name, gate in runtime_gates.items():
        gates[f"runtime:{name}"] = gate
    meta = {
        "built_at": utc_from_epoch(epoch),
        "source_commit": source_commit,
        "release_tree_digest": release_tree_digest,
        "lock_entries": len(json.loads(LOCK.read_text(encoding="utf-8"))["files"]),
        "selection_files": len(json.loads(SELECTION.read_text(encoding="utf-8"))["payload"]),
        "build_tools": [{"path": candidate_rel(path), "sha256": sha256_file(path)}
                        for path in sorted(BUILD_DIR.glob("*.py"))
                        if path.name not in {"build_release.py", "make_snapshot.py"}],
    }
    context = {
        "meta": meta,
        "release_patches": patches,
        "package_patches": package_patches,
        "source_tree_patch_count": len(load_package_patches().SOURCE_TREE_REPLACEMENTS),
        "excluded_summary": staged["excluded_summary"],
        "ui": ui,
        "locale_report": locale_report,
        "gates": gates,
        "runtime": runtime,
        "audit": {},
    }
    pre_scan = run_scanner(package_root, integrity=False)
    context["audit"] = {
        "verdict": pre_scan["verdict"], "hits": pre_scan["hit_count"],
        "allowlisted": pre_scan["allowlisted_count"],
        "scanned_files": pre_scan["scanned"]["files"],
        "opaque_runtime_files": pre_scan["opaque"]["files"],
        "scanner": "scan/scanner.py (path/suffix/content rules with opaque runtime prefixes; "
                   "MANIFEST/version.json/runtime manifest integrity checked after sealing)",
    }
    write_build_json(package_root, context)
    if pre_scan["verdict"] != "passed":
        out_dir.mkdir(parents=True, exist_ok=True)
        dump_json(out_dir / "scan-pre-seal.json", pre_scan)
        raise SystemExit(f"exclusion scan failed before sealing: {pre_scan['hit_count']} hit(s); "
                         f"see {out_dir / 'scan-pre-seal.json'}")
    meta_result = write_meta(package_root, context)
    final_scan = run_scanner(package_root, integrity=True)
    dump_json(out_dir / "scan-report.json", final_scan)
    dump_json(out_dir / "scan-pre-seal.json", pre_scan)
    if final_scan["verdict"] != "passed":
        raise SystemExit(f"sealed package scan failed: {final_scan['hit_count']} hit(s), "
                         f"integrity_ok={final_scan['integrity']['ok']}")
    final_gates = run_package_gates(package_root)
    for name, gate in runtime_gates.items():
        final_gates[f"runtime:{name}"] = gate
    final_gates["document_links"] = gates["document_links"]
    zip_report = deterministic_zip(package_root, out_dir / f"{PACKAGE_NAME}.zip", PACKAGE_NAME)
    (out_dir / f"{PACKAGE_NAME}.zip.sha256").write_text(
        f"{zip_report['sha256']}  {PACKAGE_NAME}.zip\n", encoding="utf-8", newline="\n")
    record = {
        "schema": "clapperboard-release-build-record/3",
        "build_id": BUILD_ID,
        "product_version": PRODUCT_VERSION,
        "source_date_epoch": epoch,
        "built_at": meta["built_at"],
        "source_commit": source_commit,
        "command": " ".join(sys.argv),
        "package_dir": str(package_root),
        "zip": str(out_dir / f"{PACKAGE_NAME}.zip"),
        "zip_sha256": zip_report["sha256"],
        "zip_bytes": zip_report["bytes"],
        "members": zip_report["members"],
        "tree_digest_sha256": tree_digest(package_root),
        "version_json_sha256": sha256_file(package_root / "version.json"),
        "manifest_sha256": sha256_file(package_root / "MANIFEST.sha256"),
        "file_count": len(meta_result["manifest"]) + 1,
        "total_bytes": sum((package_root / relative).stat().st_size
                           for relative in tree_files(package_root)),
        "payload_files": len(staged["included"]),
        "runtime": {"manifest_sha256": runtime["verified"]["manifest_sha256"],
                    "files": runtime["manifest"]["totals"]["files"],
                    "bytes": runtime["manifest"]["totals"]["bytes"],
                    "wheels": len(runtime["manifest"]["wheels"]),
                    "python": runtime["manifest"]["python"]["version"],
                    "ffmpeg": runtime["manifest"]["ffmpeg"]["version"],
                    "origin": runtime["origin"]},
        "scan": {"pre_seal_hits": pre_scan["hit_count"],
                 "final_verdict": final_scan["verdict"],
                 "final_hits": final_scan["hit_count"],
                 "opaque_files": final_scan["opaque"]["files"],
                 "allowlisted": final_scan["allowlisted_count"],
                 "integrity_ok": final_scan["integrity"]["ok"],
                 "integrity_checks": len(final_scan["integrity"]["checks"]),
                 "rules_sha256": sha256_file(RULES)},
        "gates": final_gates,
        "selection": {"included": len(staged["included"]),
                      "excluded": len(staged["excluded_detail"]),
                      "excluded_detail": staged["excluded_detail"]},
        "release_patches": patches,
        "package_patches": package_patches,
        "wrapper_files": wrapper,
        "release_material": material,
        "source_language_copies": source_copies,
        "document_link_normalisation": link_changes,
        "ui_verification": ui,
        "locale_regeneration": locale_report,
        "inputs_lock_sha256": sha256_file(LOCK),
        "release_tree_files_sha256": meta["release_tree_digest"],
        "builder_sha256": sha256_file(Path(__file__)),
    }
    dump_json(out_dir / f"{PACKAGE_NAME}-build.json", record)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the Clapperboard release package.")
    parser.add_argument("--out-dir", default=str(REPO_ROOT / "release-build" / BUILD_ID))
    parser.add_argument("--source-archive", type=Path,
                        help="deterministic release source archive from build/make_snapshot.py")
    parser.add_argument("--source-tree", type=Path,
                        help="exported release source tree directory (alternative to --source-archive)")
    parser.add_argument("--source-commit", help="repository commit of the release source tree "
                                                "(default: HEAD of this repository)")
    parser.add_argument("--runtime-stage", type=Path,
                        help="pre-vendored runtime stage directory (runtime/ + LICENSES/) to copy "
                             "after manifest verification; omit to assemble it from local sources")
    parser.add_argument("--write-lock", action="store_true",
                        help="rewrite source/inputs.lock.json from the current inputs and exit")
    args = parser.parse_args(argv)
    source_commit = resolve_source_commit(args.source_commit)
    if args.write_lock:
        source_tree = args.source_tree.resolve() if args.source_tree else None
        cleanup = None
        if args.source_archive is not None:
            sys.path.insert(0, str(BUILD_DIR))
            import make_snapshot  # noqa: PLC0415
            cleanup = tempfile.TemporaryDirectory(prefix="lock-source-")
            source_tree = Path(cleanup.name) / "export"
            make_snapshot.extract(args.source_archive.resolve(), source_tree)
        write_lock(source_tree)
        if cleanup is not None:
            cleanup.cleanup()
        return 0
    if args.source_archive is None and args.source_tree is None:
        raise SystemExit("pass --source-archive <zip> (from build/make_snapshot.py) or --source-tree <dir>")
    record = build(Path(args.out_dir).resolve(),
                   args.source_archive.resolve() if args.source_archive else None,
                   args.source_tree.resolve() if args.source_tree else None,
                   args.runtime_stage.resolve() if args.runtime_stage else None,
                   source_commit)
    print(json.dumps({key: record[key] for key in
                      ("build_id", "zip_sha256", "tree_digest_sha256", "file_count",
                       "total_bytes", "manifest_sha256")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
