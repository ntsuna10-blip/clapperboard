"""Review formal deliveries and archive local production assets without transcoding."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, gettempdir

from clapperboard import audio_check, integrity, tool_paths, visual, work
from clapperboard.produce import ProduceError, _lock_guard, _pid_alive, sha256, write_bytes, write_json

HASH = re.compile(r"[0-9a-f]{64}")
WORK = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TAKE = r"[a-zA-Z0-9_-]+"
SCHEMA = "clapperboard-user-delivery-review/1"
DECISIONS = {"ACCEPT": "ACCEPTED", "REJECT": "REJECTED"}

ARCHIVE_ROOT_ENV = "CLAPPERBOARD_ARCHIVE_ROOT"
ARCHIVE_SCHEMA = "clapperboard-asset-archive/1"
UNSORTED = "待分類"
WORK_TITLES = {
    "return-journey": "返航", "lantern": "紅燈籠", "cinema-lantern": "紅燈籠", "lantern-qwen4": "紅燈籠",
    "last-vending-machine": "最後的自動販賣機", "vending-machine": "最後的自動販賣機",
    "dimension-zero": "降維", "dimensionzero": "降維",
    "ep01": "EP01（LS5）", "ls4-ep01": "EP01（LS5）", "voai-ep01": "EP01（LS5）",
    "star-lantern": "星燈籠（LS5）", "ls4-lantern": "星燈籠（LS5）",
    "ls4-last-day": "最後營業日（LS5）", "last-day-standalone-comedy": "最後營業日（LS5）",
    "fortune-teller": "算命WiFi（LS5）", "egg-tarts-alarm": "蛋塔鬧鐘（LS5）",
    "ls4-yoko": "蛋塔鬧鐘（LS5）", "ls5-next-film-yoko": "蛋塔鬧鐘（LS5）",
    "jazz-cub": "爵士小熊（LS5）", "balcony-mint-tea": "陽台薄荷茶（LS5）",
    "ls4-xciwgz": "XCIWGZ（LS5）", "ls5-gua-bao": "刈包（LS5）",
    "scheduled-production": "每日排程製片（LS5）",
}
MEDIA = {
    "pictures": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".exr", ".bmp", ".avif", ".heic"},
    "videos": {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpeg", ".mpg"},
    "music": {".wav", ".flac", ".mp3", ".ogg", ".opus", ".m4a", ".aac", ".aif", ".aiff"},
    "documents": {".json", ".jsonl", ".txt", ".md", ".pdf", ".docx", ".csv", ".srt", ".vtt", ".edl", ".fountain", ".glb"},
}
EXCLUDED_DIRS = {
    "venv", "node_modules", "__pycache__", "cache", "temp", "tmp", "hf-cache", "uv-cache", "env",
    "upstream", "preview-tools", "input", "observed-models", "agent-state", "astra-review", "convergence",
    "public-withdrawal", "config", "site-packages", "inputs", "plates", "provider", "plugins",
    "webview", "webview2", "ebwebview", "yoko-native", "yoko-instance", "native-webview", "hyphen-data",
    "partitions", "_metadata", "independent-theater", "cli-replay", "gate-bd9f576", "character-consistency-test", "cache-recheck",
    "blender-fixture", "cli-errors", "headless-validation", "gpu-arbitration-validation", "install-validation",
    "studio-validation", "studio-design", "context-validation", "knowledge-validation", "local-model-validation",
    "native-ncnn-validation", "dependencies-validation", "diagnose-validation", "basalt-kv-relapse",
    "basalt-kv-validation", "cycles-probe-cache", "cloud-integration-verification", "comfyui-model-recovery-20261206",
    "hunyuanvideo-foley-xl-download", "astra-observed", "astra-storyboard", "theater-validation", "asset-archive",
}
EXCLUDED_ARCHIVE_FILES = {
    "metrics.json", "state.json", "local-state.json", "process.json", "readiness.json", "verified.json",
    "verified_contents.json", "request.json", "result.json", "settings.json", "frames.json", "frames.index.json",
    "pilot.resources.json", "candidate-source.json", "render_config.json", "scene.build.json", "readme.md",
    "package.json", "project.json", "run.json", "tools.json", "tools.local.json",
}
DOCUMENT_CATEGORIES = (
    ("驗收收據", r"receipt|acceptance|user-review|approval\.json$|technical_qc|audio-check|audio_qc|review-|收據"),
    ("劇本", r"script|screenplay|premise|work\.json$|\.(?:srt|vtt|fountain)$|劇本"),
    ("導演計畫", r"scene_plan|storyboard|art[-_]direction|brief|(?:^|[-_.])(?:director|plan)\.json$|導演計畫"),
    ("製片紀錄", r"(?:^|[-_.])(?:cut|timeline|workflow|binding|report)\.json$|production-spec|eval-report|\.edl$|製片紀錄"),
    ("素材索引", r"index|catalog|manifest|\.(?:jsonl|glb)$|素材索引"),
)
AUTHORITY_FILES = {
    "receipt.json", "binding.json", "workflow.json", "cut.json", "timeline.json", "work.json",
    "storyboard.json", "scene_plan.json", "detections.json", "curated.jsonl", "approval.json",
    "technical_qc.json", "audio-check.json", "audio_qc.json",
}
AUTHORITY_NAME = re.compile(r"(?:^|[_.-])(?:acceptance|approval|binding|cut|delivery|index|manifest|plan|receipt|review|storyboard|timeline|workflow)(?:$|[_.-])")
FORMAL_DIRS = {"delivery", "deliveries", "formal", "final-delivery"}


def archive_roots():
    base = os.environ.get(ARCHIVE_ROOT_ENV)
    roots = {name: (Path(base).expanduser() if base else Path.home()) / name.title() / "拍板" for name in MEDIA}
    if not base:
        overrides = tool_paths.settings(root=work.ROOT).get("archive_roots", {})
        if not isinstance(overrides, dict):
            raise ValueError("archive_roots must map library names to paths")
        for name, value in overrides.items():
            if name not in roots or not isinstance(value, str) or not value.strip():
                raise ValueError(f"Invalid archive_roots entry: {name}")
            roots[name] = work.ROOT / Path(value).expanduser()
    return {name: root.absolute() for name, root in roots.items()}


def _excluded_directory(name):
    return (name.startswith((".", "release-", "eval-", "ls5-retirement-", "motion-0360-", "transition-0360-", "basalt-", "python-"))
            or name in EXCLUDED_DIRS or name in {"basalt", "python", "comfy-python"})


def _library(path):
    return next((name for name, suffixes in MEDIA.items() if path.suffix.lower() in suffixes), None)


def _document_category(name):
    return next((label for label, pattern in DOCUMENT_CATEGORIES if re.search(pattern, name)), UNSORTED)


def should_exclude(path):
    path = Path(path)
    if path.is_relative_to(Path(gettempdir())):
        path = path.relative_to(Path(gettempdir()))
    name = path.name.casefold()
    parts = tuple(part.casefold() for part in path.parts[:-1])
    if (not _library(path) or name.startswith(".") or any(_excluded_directory(part) for part in parts)
            or name.startswith(("archive-manifest", "model-release-")) or name in EXCLUDED_ARCHIVE_FILES
            or name.endswith((".stdout.txt", ".stderr.txt", "-seconds.txt"))):
        return True
    if path.suffix.casefold() in {".json", ".txt", ".md", ".csv"} and _document_category(name) == UNSORTED:
        return True
    if path.suffix.casefold() == ".glb":
        generated = {"output", "outputs", "generated", "mesh", "meshes"}
        origin = next((i for i, part in enumerate(parts) if part in generated), len(parts))
        return (origin == len(parts) or "source" in parts
                or bool({"sources", "references", "assets"}.intersection(parts[origin + 1:])))
    if path.suffix.lower() in MEDIA["pictures"]:
        if re.match(r"cover\.|pilot|representative|anchor|klein-|control|contact|compar|preview\.|cutout|shot_|retake", name):
            return False
        return (any(a == "renderer-work" and b == "frames" for a, b in zip(parts, parts[1:]))
                or bool(re.fullmatch(r"(?:\d{4,6}|frame[_-]?\d+)\.png", name))
                or (re.fullmatch(r"image-\d+\.png", name) is not None and any(
                    part in {"frames", "long-v1"} or part.startswith(("segment-", "hd-long-", "realesrgan-")) for part in parts))
                or ("frames" in parts and bool(re.fullmatch(r"(?:frame[_.-]?)?\d+\.[^.]+", name))))
    return False


def _alias(value):
    key = re.sub(r"[\s_]+", "-", value.casefold().strip())
    return next((title for prefix, title in WORK_TITLES.items()
                 if key == prefix or key.startswith(prefix + "-")), None)


def _folder_name(value):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", value).strip(" .")[:80].rstrip(" .")
    if name and not re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", name):
        return name
    return UNSORTED


def _is_ls5_source(path):
    lowered = [part.casefold() for part in Path(path).parts[:-1]]
    return (any(part == "ls5" or part.startswith(("ls4-", "ls5-")) for part in lowered)
            or any(a == "other" and b == "ls5" for a, b in zip(lowered, lowered[1:])))


def _work_title(path, work_id, titles):
    ls5_source = _is_ls5_source(path)
    dirs = list(path.parts[1:-1])
    for anchor in ("works", "data"):
        for index, part in enumerate(dirs):
            if part.casefold() == anchor and index + 1 < len(dirs):
                ordered = dirs[index + 1:] + list(reversed(dirs[:index]))
                break
        else:
            continue
        break
    else:
        ordered = list(dirs)
    candidates = ([work_id] if work_id else []) + ordered + [path.stem]
    for part in candidates:
        if title := _alias(part):
            if ls5_source and title == "紅燈籠":
                return "星燈籠（LS5）"
            return title
    directories = list(path.parents)[:-1]
    if work_id and re.fullmatch(r"[\w-]+", work_id):
        directories += [work.ROOT / "works" / work_id]
    for folder in directories:
        if folder not in titles:
            titles[folder] = None
            for manifest in (folder / "work.json", folder / "source/work.json"):
                if not manifest.is_file() or not _unlinked(manifest):
                    continue
                try:
                    title = json.loads(manifest.read_bytes()).get("title")
                except (OSError, ValueError, AttributeError):
                    continue
                if isinstance(title, str) and title.strip():
                    resolved = _alias(title) or _folder_name(title)
                    titles[folder] = "星燈籠（LS5）" if ls5_source and resolved == "紅燈籠" else resolved
                    break
        if titles[folder]:
            return titles[folder]
    return UNSORTED


def _category(path, library, hint=""):
    name = path.name.casefold()
    context = " ".join(p.casefold() for p in path.parts[-4:-1])
    if library == "pictures":
        patterns = (("封面", r"cover|poster|封面"), ("角色", r"character|角色"), ("分鏡", r"storyboard|pilot|contact|anchor|分鏡"),
                    ("道具", r"props?\b|道具"), ("場景", r"scene|environment|場景"))
        default = "圖片"
    elif library == "videos":
        if any(p in FORMAL_DIRS or p.endswith("-delivery") for p in path.parts):
            return "正式成片"
        patterns = (("試拍", r"pilot|preview|試拍"), ("剪輯版本", r"assembly|cut[._-]|[._ -]edit|剪輯"),
                    ("正式成片", r"\bfinal\b|master|正式成片"), ("原始片段", r"shot|clip|segment|wan|原始片段"))
        default = "正式成片" if hint == "video" else UNSORTED
    elif library == "music":
        patterns = (("配音", r"dialog|voice|dub|speech|配音"), ("混音母帶", r"mix|master|混音"),
                    ("環境音", r"ambient|ambience|environment|環境音"), ("音效", r"sfx|foley|effect|音效"),
                    ("音樂", r"score|music|stable-audio|soundtrack|音樂"))
        default = UNSORTED
    else:
        return _document_category(name)
    for value in (f"{hint} {name}", context):
        for label, pattern in patterns:
            if re.search(pattern, value):
                return label
    return default


def _unlinked(path):
    """Reject alternate locations (including Windows junctions) before filesystem changes."""
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return ".." not in path.parts


def _files(roots, *, onerror=None, prune=()):
    for root in roots:
        if not _unlinked(root) or any(root.is_relative_to(path) for path in prune):
            continue
        if root.is_file():
            yield root
        else:
            for folder, dirs, files in os.walk(root, onerror=onerror):
                parent = Path(folder)
                dirs[:] = [name for name in dirs if not _excluded_directory(name.casefold())
                           and parent / name not in prune and _unlinked(parent / name)]
                yield from (parent / name for name in files)


def _standalone(path):
    parts = [p.casefold() for p in path.parts[:-1]]
    protected = (path.drive.casefold() == "d:" and (parts[1:2] in (["ls5"], ["dimensionzero"])
                 or parts[1:3] == ["other", "ls5"] or (parts[1:2] == ["clapperboard-wt"] and "runs" in parts)))
    return (not protected and path.suffix.casefold() != ".glb" and not FORMAL_DIRS.intersection(parts)
            and not any(part.endswith("-delivery") for part in parts)
            and not any(a == "runs" and b == "works" for a, b in zip(parts, parts[1:]))
            and (any("comfyui" in part and "output" in parts[i + 1:] for i, part in enumerate(parts))
                 or "retired-isolated-output" in parts))


def _release_project():
    root = work.ROOT
    return root.parent.parent / "CLAPPERBOARD" if root.parent.name.casefold() == "clapperboard-wt" else root


def _release_policy(path, row, active_titles=()):
    root = _release_project()
    if path == root or not path.is_absolute() or not path.is_relative_to(root):
        return "outside_project"
    parts = [part.casefold() for part in path.relative_to(root).parts[:-1]]
    library = _library(path)
    if (FORMAL_DIRS.intersection(parts) or any(part.endswith("-delivery") for part in parts)
            or row.get("category") in {"正式成片", "驗收收據"}
            or (library == "videos" and _category(path, library, "") == "正式成片")):
        return "delivery_or_acceptance"
    if row.get("work") in {"返航", *active_titles} or row.get("reason") == "active work":
        return "active_work"
    if row.get("reason") == "read-only source":
        return "read_only"
    if not _unlinked(path):
        return "linked_path"
    if (library not in {"pictures", "videos", "music"} or should_exclude(path)
            or {"models", "assets", "references", "input"}.intersection(parts)
            or any(re.match(r"(?:dimension[-_]zero|acceptance|approval)", part) for part in parts)):
        return "protected_asset"
    if not _standalone(path):
        return "activity_unknown"
    if row.get("op") == "dedup_skipped" and "source_policy" not in row:
        return "source_policy_unknown"
    return None


def _values(data):
    if isinstance(data, dict):
        for value in data.values():
            yield from _values(value)
    elif isinstance(data, list):
        for value in data:
            yield from _values(value)
    elif isinstance(data, str):
        yield data


def _read_only(path):
    info = path.stat()
    return (not info.st_mode & stat.S_IWUSR
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY))


def _archive_projects():
    projects = [work.ROOT]
    if work.ROOT.parent.name.casefold() == "clapperboard-wt":
        projects.append(_release_project())
        projects.extend(folder for folder in work.ROOT.parent.iterdir() if (folder / "runs").is_dir())
    return tuple(dict.fromkeys(projects))


def _references(sources, *, source_name=None):
    """Find authority references before enabling any source removal. Invalid authority fails closed."""
    projects = _archive_projects()
    roots = [source.parent if source.is_file() else source for source in sources]
    for project in projects:
        roots.extend(project / folder for folder in ("runs", "works", "knowledge", "docs")
                     if (project / folder).exists())
    paths, names, hashes = set(), set(), set()

    def unreadable(error):
        raise error

    seen = set()
    for path in _files(dict.fromkeys(roots), onerror=unreadable):
        name = path.name.casefold()
        plain_authority = source_name and name.endswith((".md", ".txt")) and AUTHORITY_NAME.search(name)
        if not (plain_authority or name in AUTHORITY_FILES or name.endswith(".job.json") or name == "records.jsonl"
                or (name.endswith((".json", ".jsonl")) and AUTHORITY_NAME.search(name))):
            continue
        if path in seen:
            continue
        seen.add(path)
        if not _unlinked(path):
            raise ValueError(f"Linked archive authority: {path}")
        if plain_authority:
            if source_name in path.read_text(encoding="utf-8-sig").casefold():
                names.add(source_name)
            continue
        with path.open(encoding="utf-8-sig") as stream:
            records = (json.loads(line) for line in stream if line.strip()) if name.endswith(".jsonl") else (json.load(stream),)
            for record in records:
                for value in _values(record):
                    if HASH.fullmatch(value.casefold()):
                        hashes.add(value.casefold())
                    if _library(Path(value)) and not any(char in value for char in "\r\n\x00"):
                        reference = Path(value.replace("\\", "/"))
                        if len(reference.parts) == 1:
                            names.add(reference.name.casefold())
                        else:
                            for root in (path.parent, *projects):
                                paths.add(os.path.normcase(os.path.abspath(root / reference)))
    return paths, names, hashes


def _ledger_path(roots):
    return roots["documents"] / "素材索引/archive-manifest.json"


def _reconstruct_from_journal(journal, roots, *, clean_staging=False):
    if not _unlinked(journal) or not journal.is_file():
        raise FileNotFoundError(journal)
    entries = {}
    for line in journal.read_bytes().splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break  # An interrupted append cannot authorize an unlink.
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not {"source", "destination", "sha256", "op"}.issubset(row):
            raise ValueError(f"Invalid archive journal entry: {journal}")
        entries[(row["source"], row["destination"], row["sha256"])] = row
    for key, row in list(entries.items()):
        if row["status"] != "copy_pending":
            continue
        target = Path(row["destination"])
        confined = roots and _archive_target(target, map(Path, roots.values()))
        copied = confined and _matches(target, row["sha256"]) and _file_identity(target) == row.get("copy_identity")
        if clean_staging and confined and row.get("copy_staging"):
            staging = Path(row["copy_staging"])
            if (staging.parent == target.parent and staging.name.endswith(".archive-part") and _unlinked(staging)
                    and staging.is_file() and _file_identity(staging) == row.get("copy_identity")
                    and (copied or _matches(Path(row["source"]), row["sha256"]))):
                staging.unlink()
        if not copied:
            del entries[key]
            continue
        row["status"] = "verified" if row["op"] == "move" else "archived"
    return {"schema": ARCHIVE_SCHEMA, "roots": roots or {}, "journal": str(journal), "entries": list(entries.values())}


def _load_archive(path, roots=None, *, allow_journal_fallback=False, clean_staging=False):
    if not _unlinked(path):
        raise ValueError(f"Linked archive manifest: {path}")
    if path.suffix.lower() == ".jsonl":
        return _reconstruct_from_journal(path, roots, clean_staging=clean_staging)
    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        if allow_journal_fallback:
            journal = path.with_suffix(".jsonl")
            if journal.is_file():
                return _reconstruct_from_journal(journal, roots, clean_staging=clean_staging)
        if roots is None:
            raise
        return {"schema": ARCHIVE_SCHEMA, "roots": roots, "entries": []}
    if (not isinstance(record, dict) or record.get("schema") != ARCHIVE_SCHEMA or not isinstance(record.get("entries"), list)
            or (roots is not None and record.get("roots") != roots)):
        raise ValueError(f"Invalid archive manifest or archive roots changed: {path}")
    journal = Path(record.get("journal", path.with_suffix(".jsonl")))
    if journal.is_file():
        by_key = {_row_key(row): row for row in record["entries"]}
        for row in _reconstruct_from_journal(journal, roots, clean_staging=clean_staging)["entries"]:
            saved = by_key.get(_row_key(row))
            if saved is None and row.get("copy_identity") and row["status"] in {"archived", "verified"}:
                record["entries"].append(row)
                continue
            if (saved is not None and saved["status"] != "restored" and row["status"] in {"release_pending", "moved"}
                    and row.get("release_started_at")):
                saved.update(status=row["status"], op="move", release_started_at=row["release_started_at"])
                if "moved_at" in row:
                    saved["moved_at"] = row["moved_at"]
    return record


def _row_key(row):
    return row["source"], row["destination"], row["sha256"]


def _file_identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _archive_target(path, roots):
    return (path.is_absolute() and _unlinked(path)
            and any(path != root and path.is_relative_to(root) for root in roots))


def _matches(path, checksum):
    try:
        return _unlinked(path) and path.is_file() and sha256(path) == checksum
    except OSError:
        return False


def _indexed_targets(record, checksums, roots):
    targets = {}
    for row in record["entries"]:
        checksum = row["sha256"]
        if checksum in checksums and checksum not in targets and row["status"] in {"archived", "verified", "deduped", "moved", "release_pending"}:
            target = Path(row["destination"])
            if _archive_target(target, roots) and _matches(target, checksum):
                targets[checksum] = target
    return targets


def _target(path, row, reserved):
    original = Path(row["target"])
    label = next((part for part in reversed(Path(row["source"]).parts[:-1])
                  if re.fullmatch(r"(?:take|segment)[-_][\w-]+", part, re.IGNORECASE)), path.parent.name)
    label = re.sub(r"[^\w-]+", "-", label).strip("-")[:24] or "source"

    def occupied(candidate):
        if candidate in reserved:
            return reserved[candidate] != row["sha256"]
        return (candidate.exists() or candidate.is_symlink()) and not _matches(candidate, row["sha256"])

    candidate = original
    number = 1
    while occupied(candidate):
        suffix = "" if number == 1 else f"-{number}"
        candidate = original.with_name(f"{original.stem[:150]}--{label}--{row['sha256'][:8]}{suffix}{original.suffix}")
        number += 1
    return candidate


def _summarize(entries):
    return {"copy": sum(row["op"] == "copy" and row["status"] in {"planned", "archived"} for row in entries),
            "move": sum(row["op"] == "move" and row["status"] in {"planned", "archived", "moved"} for row in entries),
            "deduped": sum(row["op"] == "dedup_skipped" and row["status"] != "failed" for row in entries),
            "failed": sum(row["status"] == "failed" for row in entries),
            "restored": sum(row["status"] == "restored" for row in entries)}


def _plan_files(files, sources, read_only_sources, active_works, ledger_path, *, hints=None, work_id=None):
    roots = archive_roots()
    root_strings = {name: str(path) for name, path in roots.items()}
    ledger = Path(ledger_path).expanduser().absolute() if ledger_path else _ledger_path(roots)
    active_titles = {_alias(owner) or owner for owner in active_works}
    read_only = tuple(Path(path).expanduser().absolute() for path in read_only_sources)
    entries, titles = [], {}
    for path in set(files):
        if (path in (ledger, ledger.with_suffix(".jsonl")) or should_exclude(path)
                or any(path.is_relative_to(root) for root in roots.values()) or not _unlinked(path)):
            continue
        library = _library(path)
        owner = _work_title(path, work_id, titles)
        category = _category(path, library, (hints or {}).get(path, ""))
        folder = roots[library] / owner
        target = folder / (category if owner != UNSORTED else "") / path.name
        row = {"source": str(path), "target": str(target), "destination": str(target), "sha256": None,
               "bytes": None, "mtime_ns": None, "work": owner, "category": category,
               "op": "copy", "reason": "production or unclassified source", "status": "planned"}
        entries.append(row)
        try:
            if not path.is_file():
                entries.pop()
                continue
            info = path.stat()
            row.update(bytes=info.st_size, mtime_ns=info.st_mtime_ns, sha256=sha256(path))
        except OSError as exc:
            row.update(status="failed", error=str(exc))
            continue
        if not _archive_target(target, roots.values()):
            row.update(status="failed", error="Unconfined archive destination")
        elif any(path.is_relative_to(root) for root in read_only):
            row["reason"] = "read-only source"
        elif owner in active_titles or any(part in active_works for part in path.parts):
            row["reason"] = "active work"
        elif _release_policy(path, row, active_titles) is None and not _read_only(path):
            row.update(op="move", reason="standalone output with no authority reference")

    _protect_references(entries, sources)
    entries.sort(key=lambda row: (row["category"] != "正式成片", row["op"] == "move",
                                 row["mtime_ns"] or 0, row["source"].casefold()))
    existing = _load_archive(ledger, root_strings)
    canonical = _indexed_targets(existing, {row["sha256"] for row in entries if row["sha256"]}, roots.values())
    reserved = {}
    for row in entries:
        if row["status"] == "failed":
            continue
        checksum = row["sha256"]
        target = canonical.get(checksum)
        if target is None:
            target = _target(Path(row["source"]), row, reserved)
        possible_op, possible_reason = row["op"], row["reason"]
        if checksum in canonical or _matches(target, checksum):
            row.update(op="dedup_skipped", reason="identical SHA-256", fallback_op=possible_op, fallback_reason=possible_reason)
        canonical[checksum] = target
        reserved[target] = checksum
        row["destination"] = str(target)
    return {"roots": root_strings, "ledger_path": str(ledger), "entries": entries,
            "sources": [str(path) for path in sources], "summary": _summarize(entries)}


def _protect_references(entries, sources):
    candidates = [row for row in entries if row["op"] == "move"]
    if not candidates:
        return
    try:
        paths, names, hashes = _references(sources)
    except (ValueError, OSError, RecursionError):
        for row in candidates:
            row.update(op="copy", reason="authority scan incomplete")
        return
    for row in candidates:
        path = Path(row["source"])
        if (os.path.normcase(str(path)) in paths or path.name.casefold() in names or row["sha256"] in hashes):
            row.update(op="copy", reason="referenced by a production authority")


def plan_archive(sources, *, read_only_sources=(), active_works=("return-journey",), ledger_path=None):
    sources = tuple(Path(path).expanduser().absolute() for path in sources)
    roots = tuple(archive_roots().values())
    return _plan_files(_files(sources, prune=roots), sources, read_only_sources, active_works, ledger_path)


def _mkdirs(path):
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    created = []
    for folder in reversed(missing):
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        created.append(str(folder))
    return created


def _empty_dirs(paths):
    for path in sorted({Path(folder) for folder in paths}, key=lambda folder: len(folder.parts), reverse=True):
        if _unlinked(path):
            try:
                path.rmdir()
            except OSError:
                pass


def _verified_copy(source, target, row, *, before_copy=None):
    if not _unlinked(source) or not _unlinked(target):
        raise ValueError("Source or destination contains a filesystem link")
    created = _mkdirs(target.parent)
    pending = None
    try:
        source_info = source.stat()
        with source.open("rb") as stream, NamedTemporaryFile(dir=target.parent, suffix=".archive-part", delete=False) as handle:
            pending = Path(handle.name)
            if before_copy is not None:
                before_copy(pending, created)
            shutil.copyfileobj(stream, handle)
            handle.flush()
            os.fsync(handle.fileno())
        if (sha256(pending) != row["sha256"] or pending.stat().st_size != row["bytes"]
                or not _matches(source, row["sha256"])):
            raise ValueError("SHA-256 verification failed")
        os.utime(pending, ns=(source_info.st_atime_ns, row["mtime_ns"]))
        # Publish atomically without replacing a concurrent or pre-existing file.
        os.link(pending, target)
        return created
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
        _empty_dirs(created)


def _append_journal(journal, row):
    with journal.open("a+b") as handle:
        size = handle.seek(0, os.SEEK_END)
        if size:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.seek(0)
                handle.truncate(handle.read().rfind(b"\n") + 1)
        handle.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def _save_archive(path, record, journal):
    payload = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    write_bytes(path, payload, sync=True)
    lines = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in record["entries"])
    write_bytes(journal, lines.encode("utf-8"), sync=True)


def _release_reason(row, roots, sources):
    source, target = Path(row["source"]), Path(row["destination"])
    reason = _release_policy(source, row)
    if reason:
        return reason
    checksum = row.get("sha256")
    if not isinstance(checksum, str) or not HASH.fullmatch(checksum) or not _archive_target(target, roots):
        return "unverified_archive"
    if source == target or not _matches(target, checksum):
        return "unverified_archive"
    if not source.exists():
        return None if row["status"] == "release_pending" else "missing_source"
    if not source.resolve(strict=True).is_relative_to(_release_project().resolve(strict=True)):
        return "outside_project"
    if _read_only(source):
        return "read_only"
    info = source.stat()
    if info.st_nlink != 1 or info.st_size != row["bytes"] or info.st_mtime_ns != row["mtime_ns"]:
        return "source_changed_or_shared"
    try:
        paths, names, hashes = _references(sources, source_name=source.name.casefold())
    except (OSError, ValueError, RecursionError):
        return "reference_status_unknown"
    if os.path.normcase(str(source)) in paths or source.name.casefold() in names or checksum in hashes:
        return "referenced"
    latest = source.lstat()
    if (latest.st_dev, latest.st_ino, latest.st_size, latest.st_mtime_ns, latest.st_nlink) != (
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink) or not _matches(source, checksum):
        return "source_changed_or_shared"
    if not _matches(target, checksum):
        return "unverified_archive"
    return None


@contextmanager
def _release_window(sources):
    from clapperboard import gpu

    def unreadable(error):
        raise error

    with ExitStack() as held:
        reason = None
        try:
            # The shared GPU owner does not identify a work. Any live owner makes removal unsafe.
            if not held.enter_context(gpu.idle_guard("archive-release")):
                reason = "gpu_lease_active"
            else:
                roots = [project / folder for project in _archive_projects() for folder in ("runs", "works")
                         if (project / folder).is_dir()]
                roots.extend(path.parent if path.is_file() else path for path in sources if path.exists())
                seen = set()
                for path in _files(dict.fromkeys(roots), onerror=unreadable):
                    name = path.name.casefold()
                    if name not in {".director-active.guard", ".director.guard", ".lock.guard", ".lock",
                                    ".batch.lock", "render.launch.json"} or path in seen:
                        continue
                    seen.add(path)
                    if not _unlinked(path):
                        raise ValueError(f"Linked production lease: {path}")
                    if name.endswith(".guard"):
                        guard = held.enter_context(path.open("r+b"))
                        _lock_guard(guard)
                    elif name == "render.launch.json":
                        if work.render_alive(path.parent):
                            reason = "production_lease_active"
                            break
                    elif name == ".batch.lock":
                        reason = "production_lease_active"
                        break
                    else:
                        pid = int(path.read_text(encoding="ascii"))
                        if not 0 < pid < 2**31:
                            raise ValueError(f"Invalid production lease PID: {path}")
                        if _pid_alive(pid):
                            reason = "production_lease_active"
                            break
        except OSError as exc:
            reason = ("production_lease_active" if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
                      else "lease_status_unknown")
        except (ProduceError, ValueError):
            reason = "lease_status_unknown"
        yield reason


def _release_rows(rows, roots, sources, journal, *, dry_run):
    entries = []
    for row in rows:
        source = Path(row["source"])
        reason = "already_moved" if row["status"] == "moved" else None
        try:
            if reason is None:
                reason = _release_reason(row, roots, sources)
            if reason:
                entries.append(row | {"release": "kept", "keep_reason": reason})
                continue
            recovered = row["status"] == "release_pending" and not source.exists()
            if dry_run:
                entries.append(row | {"release": "recoverable" if recovered else "eligible"})
                continue
            if not recovered:
                row.update(status="release_pending", op="move",
                           release_started_at=datetime.now(timezone.utc).isoformat())
                _append_journal(journal, row)
                with _release_window(sources) as lease_reason:
                    # Hold the existing guards through both the safety recheck and unlink.
                    if reason := lease_reason or _release_reason(row, roots, sources):
                        entries.append(row | {"release": "kept", "keep_reason": reason})
                        continue
                    if not source.resolve(strict=True).is_relative_to(_release_project().resolve(strict=True)):
                        entries.append(row | {"release": "kept", "keep_reason": "outside_project"})
                        continue
                    source.unlink()
            row.update(status="moved", op="move", moved_at=datetime.now(timezone.utc).isoformat())
            _append_journal(journal, row)
            entries.append(row | {"release": "recovered" if recovered else "deleted"})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            entries.append(row | {"release": "kept", "keep_reason": "verification_failed", "error": str(exc)})
    return entries


def release_originals(manifest_path=None, *, dry_run=False, preview=None):
    roots = archive_roots()
    ledger = Path(manifest_path or _ledger_path(roots)).expanduser().absolute()
    guard = ledger.with_suffix(".guard")
    if ledger.suffix.lower() != ".json" or not ledger.is_file() or not _unlinked(guard):
        raise ValueError(f"Expected an existing archive manifest and unlinked guard: {ledger}")

    def release():
        if preview is not None and (preview.get("dry_run") is not True or preview.get("manifest") != str(ledger)
                                    or preview.get("manifest_sha256") != sha256(ledger)):
            raise ValueError("Release preview does not match the current archive manifest")
        saved = {_row_key(row): row["status"] for row in json.loads(ledger.read_bytes())["entries"]}
        record = _load_archive(ledger, {name: str(root) for name, root in roots.items()})
        journal = Path(record.get("journal", ledger.with_suffix(".jsonl")))
        if not journal.is_absolute() or journal.suffix.lower() != ".jsonl" or not _unlinked(journal):
            raise ValueError(f"Invalid archive journal: {journal}")
        rows = [row for row in record["entries"] if row["status"] in {"archived", "verified", "deduped", "release_pending", "moved"}]
        sources = tuple(dict.fromkeys(Path(row["source"]).parent for row in rows
                                      if _release_policy(Path(row["source"]), row) is None))
        if preview is None:
            entries = _release_rows(rows, tuple(roots.values()), sources, journal, dry_run=dry_run)
        else:
            allowed = {_row_key(row) for row in preview["entries"] if row["release"] in {"eligible", "recoverable"}}
            entries = _release_rows(rows, tuple(roots.values()), sources, journal, dry_run=True)
            reviewed = _release_rows([row for row in rows if _row_key(row) in allowed], tuple(roots.values()),
                                     sources, journal, dry_run=dry_run)
            reviewed_by_key = {_row_key(row): row for row in reviewed}
            entries = [reviewed_by_key.get(_row_key(row), row) for row in entries]
            for row in entries:
                if _row_key(row) not in allowed and row["release"] != "kept":
                    row.update(release="kept", keep_reason="not_in_preview")
        for row in entries:
            if row["status"] == "moved" and saved.get(_row_key(row)) != "moved" and row["release"] == "kept":
                target = Path(row["destination"])
                if _archive_target(target, roots.values()) and _matches(target, row["sha256"]):
                    row.pop("keep_reason")
                    row["release"] = "recoverable" if dry_run else "recovered"
                else:
                    row["keep_reason"] = "unverified_archive"
        counts = Counter(row["release"] for row in entries)
        if not dry_run and (counts["deleted"] or counts["recovered"]):
            _save_archive(ledger, record, journal)
        return {"manifest": str(ledger), "dry_run": dry_run, "manifest_sha256": sha256(ledger), "entries": entries,
                "summary": {"eligible": counts["eligible"], "recoverable": counts["recoverable"],
                            "deleted": counts["deleted"], "recovered": counts["recovered"], "kept": counts["kept"],
                            "freed_bytes": sum(row["bytes"] for row in entries if row["release"] == "deleted"),
                            "kept_by_reason": dict(Counter(row["keep_reason"] for row in entries if row["release"] == "kept"))}}

    if dry_run:
        return release()
    with guard.open("a+b") as lock:
        _lock_guard(lock)
        return release()


def execute_archive(plan, *, dry_run=False, manifest_paths=()):
    entries = [row.copy() for row in plan["entries"]]
    ledger = Path(plan["ledger_path"])
    outputs = tuple(Path(path).expanduser().absolute() for path in manifest_paths)
    if outputs and outputs[0].suffix.lower() == ".json":
        ledger, outputs = outputs[0], outputs[1:]
    journal = outputs[0] if outputs else ledger.with_suffix(".jsonl")
    if len(outputs) > 1 or ledger.suffix.lower() != ".json" or journal.suffix.lower() != ".jsonl":
        raise ValueError("Supply an archive manifest (.json) and optionally its journal (.jsonl)")
    result = {"manifest": str(ledger), "journal": str(journal), "dry_run": dry_run, "entries": entries}
    if dry_run or (not entries and (not plan["sources"] or not (ledger.exists() or journal.exists()))):
        return result | {"summary": _summarize(entries)}
    roots = tuple(Path(path) for path in plan["roots"].values())
    guard = ledger.with_suffix(".guard")
    if not all(_unlinked(path) for path in (ledger, journal, guard)):
        raise ValueError("Archive manifest paths contain filesystem links")
    if any(Path(row["source"]) in {ledger, journal, guard} for row in entries):
        raise ValueError("Archive tracking files overlap an asset source")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with guard.open("a+b") as lock:
        _lock_guard(lock)
        record = (_reconstruct_from_journal(journal, plan["roots"], clean_staging=True)
                  if journal.exists() and not ledger.exists() else _load_archive(ledger, plan["roots"], clean_staging=True))
        if record.setdefault("journal", str(journal)) != str(journal):
            raise ValueError("Journal path differs from the recorded archive journal")
        canonical = _indexed_targets(record, {row["sha256"] for row in entries if row["sha256"]}, roots)
        recorded_keys = {
            (item["source"], item["destination"], item["sha256"])
            for item in record["entries"]
            if item.get("status") in {"archived", "verified", "deduped", "release_pending", "moved"}
        }
        journal.parent.mkdir(parents=True, exist_ok=True)
        for row in entries:
            if row["op"] == "dedup_skipped":
                row.update(op=row.pop("fallback_op"), reason=row.pop("fallback_reason"))
        for row in entries:
            if row["status"] == "failed":
                continue
            source = Path(row["source"])
            checksum = row["sha256"]
            target = canonical.get(checksum) or _target(source, row, {})
            row["destination"] = str(target)
            try:
                if not _archive_target(target, roots) or not _matches(source, checksum):
                    raise ValueError("Source SHA-256 changed or destination is unconfined")
                if _matches(target, checksum):
                    if row["op"] == "move" and _row_key(row) not in recorded_keys:
                        row.update(status="verified", source_policy="standalone")
                    else:
                        row.update(op="dedup_skipped", reason="identical SHA-256", status="deduped")
                else:
                    def before_copy(staging, dirs):
                        row.update(copy_identity=_file_identity(staging), created_dirs=dirs)
                        _append_journal(journal, row | {"status": "copy_pending", "copy_staging": str(staging)})

                    row["created_dirs"] = _verified_copy(source, target, row, before_copy=before_copy)
                    row["status"] = "verified" if row["op"] == "move" else "archived"
                    _append_journal(journal, row)
                canonical[checksum] = target
            except (OSError, ValueError) as exc:
                row.update(status="failed", error=str(exc))
        moves = [row for row in entries if row["status"] == "verified"]
        _protect_references(moves, tuple(map(Path, plan["sources"])))
        for row in moves:
            if row["op"] == "copy":
                row["status"] = "archived"
        moves = [row for row in moves if row["status"] == "verified"]
        new_entries = [
            row for row in entries
            if not (row["status"] == "deduped"
                    and (row["source"], row["destination"], row["sha256"]) in recorded_keys)
        ]
        if new_entries or not ledger.exists():
            record["entries"].extend(new_entries)
            _save_archive(ledger, record, journal)
        sources = tuple(map(Path, plan["sources"]))
        by_key = {_row_key(row): row for row in moves}
        for row in record["entries"]:
            source = Path(row["source"])
            if row["op"] == "move" and row["status"] in {"verified", "release_pending"} and any(
                    source == scope or source.is_relative_to(scope) for scope in sources):
                by_key.setdefault(_row_key(row), row)
        recovered = {}
        for result_row in _release_rows(by_key.values(), roots, sources, journal, dry_run=False):
            key = _row_key(result_row)
            if result_row["release"] == "kept":
                row = by_key[key]
                if row["status"] != "release_pending":
                    row.update(op="copy", status="archived", reason=result_row["keep_reason"])
            elif result_row["release"] in {"deleted", "recovered"}:
                recovered[key] = by_key[key]
        _save_archive(ledger, record, journal)
        entries[:] = [recovered.pop(_row_key(row), row) for row in entries]
        entries.extend(recovered.values())
    return result | {"summary": _summarize(entries)}


def restore_archive(manifest_path, *, dry_run=False):
    """Undo verified operations in reverse order and preserve unrelated files."""
    target_path = Path(manifest_path).expanduser().absolute()
    journal_only = target_path.suffix.lower() == ".jsonl"
    ledger = target_path.with_suffix(".json") if journal_only else target_path
    journal = target_path if journal_only else ledger.with_suffix(".jsonl")
    guard = ledger.with_suffix(".guard")
    roots = archive_roots()
    root_strings = {name: str(path) for name, path in roots.items()}

    def restore(record):
        results, emptied = [], []
        changed = False
        owned = {row["destination"] for row in record["entries"] if "created_dirs" in row}
        for row in reversed(record["entries"]):
            if (row.get("status") == "restored" or row["op"] not in {"copy", "move"}
                    or ("created_dirs" not in row and row.get("status") not in {"release_pending", "moved"})):
                continue
            source, target = Path(row["source"]), Path(row["destination"])
            checksum = row["sha256"]
            result = row | {"status": "restored"}
            results.append(result)
            try:
                if (not HASH.fullmatch(checksum) or source == target or not source.is_absolute()
                        or not _unlinked(source) or not _archive_target(target, roots.values())
                        or (row["op"] == "move" and not _standalone(source))):
                    raise ValueError("Unconfined restore path")
                original_ok = _matches(source, checksum)
                if not target.exists() and original_ok:
                    result["status"] = "already_restored"
                    row["status"] = "restored"
                    changed = True
                    continue
                if not _matches(target, checksum):
                    raise ValueError("Archive copy is missing or its SHA-256 changed")
                if not original_ok and (source.exists() or row["op"] == "copy"):
                    raise ValueError("Original file is missing or its SHA-256 changed")
                if dry_run:
                    continue
                _append_journal(journal, row | {"restore_started_at": datetime.now(timezone.utc).isoformat()})
                if not original_ok:
                    _verified_copy(target, source, row)
                if not _matches(source, checksum) or not _matches(target, checksum):
                    raise ValueError("SHA-256 changed during restore")
                # A deduplicated destination may be the only remaining copy for another moved source.
                needed = any(other is not row and other["destination"] == row["destination"]
                             and other["status"] != "restored"
                             and not _matches(Path(other["source"]), checksum) for other in record["entries"])
                if row["destination"] in owned and not needed:
                    target.unlink()
                    emptied.extend(folder for folder in row.get("created_dirs", ()) if Path(folder) in target.parents)
                row["status"] = "restored"
                _append_journal(journal, row)
                changed = True
            except (OSError, ValueError, TypeError) as exc:
                result.update(status="failed", error=str(exc))
                row.update(status="failed", error=str(exc))
                changed = True
        _empty_dirs(emptied)
        if not dry_run and changed:
            record.setdefault("journal", str(journal))
            _save_archive(ledger, record, journal)
        return {"manifest": str(ledger), "dry_run": dry_run, "entries": results, "summary": _summarize(results)}

    load_source = target_path if journal_only else ledger
    if dry_run:
        return restore(_load_archive(load_source, root_strings, allow_journal_fallback=True))
    if (not load_source.is_file() and not journal.is_file()) or not _unlinked(guard):
        raise ValueError(f"Missing manifest or linked archive guard: {target_path}")
    guard.parent.mkdir(parents=True, exist_ok=True)
    with guard.open("a+b") as lock:
        _lock_guard(lock)
        return restore(_load_archive(load_source, root_strings, allow_journal_fallback=True, clean_staging=True))


def _receipt_files(receipt, data):
    """Resolve only receipt assets; never expand a directory or a frame pattern."""
    files = {receipt: "receipt"}
    outputs = data.get("outputs") or {}
    for kind, item in outputs.items():
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        path = receipt.parent / item["path"]
        checksum = item.get("sha256")
        if (path.is_relative_to(receipt.parent) and isinstance(checksum, str) and HASH.fullmatch(checksum)
                and not should_exclude(path) and _matches(path, checksum)):
            files[path] = kind
    inputs = {key: value for key, value in (data.get("inputs") or {}).items() if key != "frames"}
    for value in _values(inputs):
        if any(char in value for char in "\r\n\x00"):
            continue
        path = receipt.parent / value
        if _library(path) and not should_exclude(path) and _unlinked(path) and path.is_file():
            files.setdefault(path, "")
    return files


def archive_receipt(receipt_path):
    """Copy artifacts pinned by a newly written producer receipt."""
    if os.environ.get("CLAPPERBOARD_AUTO_ARCHIVE") == "0":
        return None
    receipt = Path(receipt_path).absolute()
    if not os.environ.get(ARCHIVE_ROOT_ENV) and (
            not receipt.is_relative_to(tool_paths.ROOT / "runs") or not receipt.is_relative_to(work.ROOT / "runs")):
        return None
    if not _unlinked(receipt) or should_exclude(receipt):
        return None
    data = json.loads(receipt.read_bytes())
    if data.get("schema") != "clapperboard-receipt/1":
        return None
    files = _receipt_files(receipt, data)
    plan = _plan_files(files, (), [receipt.parent, *files], (), None, hints=files,
                       work_id=data.get("work") or data.get("job_id"))
    return execute_archive(plan)


def receipt_paths():
    runs = work.ROOT.resolve() / "runs"
    for path in runs.glob("works/*/*/delivery/receipt.json"):
        owner, take = path.parts[-4:-2]
        if re.fullmatch(WORK, owner) and re.fullmatch(TAKE, take):
            yield owner, path
    for path in runs.glob("works/*/assembly/*/cut.edit/*/receipt.json"):
        owner, _, cut, _, edit = path.parts[-6:-1]
        if re.fullmatch(WORK, owner) and HASH.fullmatch(cut) and HASH.fullmatch(edit):
            yield owner, path
    for path in runs.glob("*-delivery/receipt.json"):
        yield None, path


def artifact(folder, item, suffixes, check):
    path = Path(check["path"])
    if path.parent != folder or path.suffix.lower() not in suffixes or path.resolve() != path:
        raise ValueError("Invalid delivery media path")
    return {**item, "path": str(path), "available": check["state"] == "COMPLETED"}


def review_path(row):
    return Path(row["receipt"]).with_name(f'user-review-{row["id"]}.json')


def pins(row):
    return {f"{kind}_sha256": item["sha256"] for kind, item in row["outputs"].items()}


def history(row):
    path = review_path(row)
    if path.resolve() != path:
        raise ValueError("Invalid user review location")
    if not path.exists():
        return []
    record = json.loads(path.read_bytes())
    events = record["history"]
    if (record["schema"] != SCHEMA or record["receipt_sha256"] != row["id"]
            or record["work"] != row["work"] or record["outputs"] != pins(row)
            or not isinstance(events, list)
            or any(item["actor"] != "USER" or item["status"] not in DECISIONS.values() for item in events)):
        raise ValueError("User review does not match this delivery")
    return events


def acceptance(row, legacy):
    events = history(row)
    if events:
        return events[-1], events
    if (isinstance(legacy, dict) and legacy.get("status") in DECISIONS.values()
            and all(legacy.get(key) == checksum for key, checksum in pins(row).items())):
        return legacy, events
    return {"status": "PENDING"}, events


def summary(row):
    video = row["outputs"].get("video", {})
    path = Path(row["receipt"]).with_name("audio-check.json")
    if not video.get("available"):
        return "UNVERIFIED", None
    try:
        if path.resolve() != path:
            return "UNVERIFIED", None
        if not path.is_file():
            return "MISSING", None
        record = json.loads(path.read_bytes())
        if (record["schema"] != "clapperboard-audio-check/1" or record["basis"] != "decoded_delivery"
                or Path(record["source"]) != Path(video["path"])):
            return "UNVERIFIED", None
        source = record.get("source_sha256")
        if not isinstance(source, str) or not HASH.fullmatch(source.lower()):
            return "UNVERIFIED", None
        if source.lower() != video["sha256"].lower():
            return "STALE", None
        metrics = {key: record[key] for key in ("integrated_lufs", "true_peak_dbtp")}
        if any(value is not None and (type(value) not in (int, float) or not math.isfinite(value))
               for value in metrics.values()):
            return "UNVERIFIED", None
        warnings = record["warnings"]
        if isinstance(warnings, list) and all(isinstance(item, str) for item in warnings):
            return "VERIFIED", metrics | {"warnings": warnings}
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return "UNVERIFIED", None


def describe(owner, path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("Unconfined delivery receipt")
    raw = path.read_bytes()
    data = json.loads(raw)
    if owner is None:
        owner = data.get("work") or ""
        prefix = owner + "-"
        suffix = "-delivery"
        name = path.parent.name
        if (not re.fullmatch(WORK, owner) or not name.startswith(prefix)
                or not re.fullmatch(TAKE, name[len(prefix):-len(suffix)])):
            raise ValueError("Unexpected legacy delivery receipt")
    if (data["schema"] != "clapperboard-receipt/1" or data.get("work") not in (None, owner)
            or type(data["technical_qc"]["pass"]) is not bool):
        raise ValueError("Unexpected delivery receipt")
    outputs = data["outputs"]
    checks = dict(zip(outputs, integrity.check_entries(path.parent, outputs.values(), delivery=True)))
    status = integrity.delivery_status(path.parent, data, checks=checks.values())
    row = {**status, "id": hashlib.sha256(raw).hexdigest(), "receipt": str(path), "work": owner,
           "job_id": data["job_id"], "created_at": data["created_at"], "technical_qc": data["technical_qc"],
           "outputs": {kind: artifact(path.parent, outputs[kind], suffixes, checks[kind])
                       for kind, suffixes in (("video", {".mp4"}), ("cover", {".jpg", ".jpeg", ".png"}))
                       if kind in outputs}}
    try:
        row["acceptance"], row["history"] = acceptance(row, data.get("user_acceptance"))
    except (OSError, ValueError, KeyError, TypeError):
        row["acceptance"] = {"status": "UNVERIFIED"}
    try:
        row["latest_attempt"] = work.latest_delivery_failure(path.parent)
    except (OSError, ValueError, TypeError, ProduceError) as exc:
        row["latest_attempt"] = {"state": "UNVERIFIED", "last_stage": "technical_qc", "first_error": str(exc)}
    row["audio_check_status"], row["audio_check"] = summary(row)
    return row


def catalog(owner=None):
    rows = []
    for work_id, path in receipt_paths():
        if owner is not None and work_id not in (None, owner):
            continue
        try:
            row = describe(work_id, path)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if owner is None or row["work"] == owner:
            rows.append(row)
    return sorted(rows, key=lambda row: (row["created_at"], row["work"], row["id"]), reverse=True)


def find(checksum):
    if not HASH.fullmatch(checksum):
        raise ValueError("Expected the full delivery receipt SHA-256")
    # Locate the selected receipt before streaming any media bytes.
    matches = []
    for owner, path in receipt_paths():
        if path.resolve() == path and sha256(path) == checksum:
            row = describe(owner, path)
            if row["id"] == checksum:
                matches.append(row)
    if len(matches) != 1:
        raise ValueError("Delivery receipt is missing or ambiguous")
    return matches[0]


def checked_media(row, kind):
    item = row["outputs"].get(kind)
    if item is None:
        raise ValueError(f"Delivery does not contain {kind}")
    path = Path(item["path"])
    if path.resolve() != path:
        raise ValueError("Invalid delivery output location")
    check = integrity.verify_file(path, item["sha256"], size=item.get("size_bytes", item.get("size")))
    if check["reason"]:
        raise ValueError(check["reason"])
    return path


def measure(row):
    report = audio_check.measure(checked_media(row, "video"))
    if report["source_sha256"] != row["outputs"]["video"]["sha256"].lower():
        raise ValueError("Measured audio does not match the delivery's video SHA-256")
    return report


def with_audio(row, *, force=False):
    """Measure on the selected delivery only. Catalog and sidecars stay read-only."""
    if not force and (row["audio_check_status"] != "UNVERIFIED" or not row["outputs"].get("video", {}).get("available")):
        return row
    try:
        report = measure(row)
    except (OSError, ValueError, TypeError, KeyError, ProduceError, subprocess.SubprocessError) as exc:
        if force:
            raise
        return row | {"audio_check_error": str(exc)}
    return row | {"audio_check_status": "MEASURED", "audio_check": report}


def review(checksum, decision, reviewer, note):
    reviewer, note = reviewer.strip(), note.strip()
    if (decision not in DECISIONS or not reviewer or len(reviewer) > 100 or len(note) > 2000
            or not note):
        raise ValueError("Choose ACCEPT or REJECT and supply the user's name and a note")
    row = find(checksum)
    if row["state"] != "COMPLETED":
        raise ValueError(row["first_error"])
    path = review_path(row)
    with visual.exclusive(path.with_suffix(".lock")):
        decisions = history(row)
        for kind in row["outputs"]:
            checked_media(row, kind)
        if sha256(Path(row["receipt"])) != checksum:
            raise ValueError("Delivery receipt changed since opening it")
        result = {"status": DECISIONS[decision], "actor": "USER", "by": reviewer, "note": note,
                  "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        write_json(path, {"schema": SCHEMA, "work": row["work"], "receipt_sha256": checksum,
                          "outputs": pins(row), "history": decisions + [result]})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="clapperboard delivery")
    commands = parser.add_subparsers(required=True, dest="action")
    commands.add_parser("list").add_argument("--work")
    show = commands.add_parser("show")
    show.add_argument("receipt_sha256")
    show.add_argument("--measure", action="store_true", help="Measure the delivered MP4 without writing a report")
    commands.add_parser("review").add_argument("receipt_sha256")
    archive = commands.add_parser("archive", help="Inspect or archive assets with a SHA-256 manifest")
    archive.add_argument("--source", action="append", type=Path, help="Source file or root; repeat to add sources")
    archive.add_argument("--read-only-source", action="append", type=Path, default=[], help="Copy-only source file or root")
    archive.add_argument("--manifest", type=Path, help="Optional archive-manifest.json path")
    archive.add_argument("--execute", action="store_true", help="Apply the archive plan; default is read-only")
    restore = commands.add_parser("restore", help="Inspect or undo a recorded archive")
    restore.add_argument("manifest_path", type=Path)
    restore.add_argument("--execute", action="store_true", help="Apply the restore; default is read-only")
    release = commands.add_parser("release-originals", help="Inspect or release verified archived originals")
    release.add_argument("--manifest", type=Path, help="Existing archive manifest; defaults to the configured archive")
    release.add_argument("--preview", type=Path, help="Restrict execution to the reviewed dry-run JSON")
    release.add_argument("--execute", action="store_true", help="Release verified originals; default is read-only")
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            result = catalog(args.work)
        elif args.action == "archive":
            result = execute_archive(plan_archive(args.source or [work.ROOT / "runs"],
                                                   read_only_sources=args.read_only_source,
                                                   ledger_path=args.manifest), dry_run=not args.execute)
        elif args.action == "restore":
            result = restore_archive(args.manifest_path, dry_run=not args.execute)
        elif args.action == "release-originals":
            preview = json.loads(args.preview.read_text(encoding="utf-8-sig")) if args.preview else None
            result = release_originals(args.manifest, dry_run=not args.execute, preview=preview)
        else:
            result = find(args.receipt_sha256)
            if args.action == "review":
                if not sys.stdin.isatty() or not sys.stdout.isatty():
                    raise ValueError("User review requires an interactive terminal")
                print(f'{result["work"]} · {result["job_id"]} · {result["id"]}')
                print(result["outputs"]["video"]["path"])
                decision = input("User decision (ACCEPT/REJECT, blank cancels): ").strip()
                if not decision:
                    return 0
                result = review(result["id"], decision, input("Your name: "), input("Review note: "))
            else:
                result = with_audio(result, force=args.measure)
    except (OSError, ValueError, TypeError, KeyError, EOFError, ProduceError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"delivery: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(args.action in {"archive", "restore"} and result["summary"]["failed"] > 0)
