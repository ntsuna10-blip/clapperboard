"""LS5 persistent disk space optimizer, safe cross-drive archiver, and restore CLI."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from typing import Any
import uuid

import release_env
ARCHIVE_ROOT_DEFAULT = release_env.data("archive")
MODEL_ROOT = release_env.model_dir()
MODEL_BACKUP_LIMIT = 2_000_000_000
MODEL_FILE_SUFFIXES = frozenset({
    ".bin", ".ckpt", ".engine", ".ggml", ".gguf", ".h5", ".keras", ".mlmodel",
    ".onnx", ".ot", ".params", ".pb", ".pdparams", ".pt", ".pth", ".safetensors",
    ".tflite", ".weights",
})
ARCHIVE_SUBDIRS: tuple[str, ...] = (
    "00_Manifest",
    "01_Legacy_Projects",
    "02_Git_Worktrees",
    "03_Models_LoRA",
    "04_Production_Assets",
    "05_Finished_Videos",
    "06_Reports_Logs",
    "07_Test_Artifacts",
    "08_Backups",
    "09_Legacy_Environments",
)
SAFETY_MARGIN_BYTES = 5 * 1024**3  # Keep at least 5 GiB free on the archive volume.


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_archive_layout(archive_root: Path = ARCHIVE_ROOT_DEFAULT) -> dict[str, str]:
    archive_root.mkdir(parents=True, exist_ok=True)
    created: dict[str, str] = {}
    for sub in ARCHIVE_SUBDIRS:
        p = archive_root / sub
        p.mkdir(parents=True, exist_ok=True)
        created[sub] = str(p)
    return created


def volume_summary(drives: tuple[str, ...] = ("D", "F"), *, warn_free_gb: float = 100.0) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for drv in drives:
        root = Path(f"{drv}:/")
        if not root.exists():
            out.append({"drive": drv, "exists": False})
            continue
        usage = shutil.disk_usage(root)
        free_gb = round(usage.free / 1e9, 2)
        out.append({
            "drive": drv,
            "exists": True,
            "total_gb": round(usage.total / 1e9, 2),
            "used_gb": round(usage.used / 1e9, 2),
            "free_gb": free_gb,
            "low_space_warning": free_gb < warn_free_gb,
        })
    return out


def scan_dir_stats(root: Path, *, strict: bool = False) -> tuple[int, int, list[tuple[int, Path]]]:
    """Return (total_bytes, file_count, file_entries) skipping NTFS reparse points."""
    if strict:
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise NotADirectoryError(f"Expected a regular directory: {root}")
    total_bytes = 0
    file_count = 0
    files: list[tuple[int, Path]] = []
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if getattr(st, "st_file_attributes", 0) & 0x400:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += st.st_size
                            file_count += 1
                            files.append((st.st_size, Path(entry.path)))
                    except OSError:
                        if strict:
                            raise
        except OSError:
            if strict:
                raise
    return total_bytes, file_count, files


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def find_large_files(root: Path, *, min_mb: int = 100, limit: int = 50) -> list[dict[str, Any]]:
    threshold = min_mb * 1024 * 1024
    _, _, files = scan_dir_stats(root)
    big = [(sz, p) for sz, p in files if sz >= threshold]
    big.sort(reverse=True)
    return [{"path": str(p), "size_mb": round(sz / (1024 * 1024), 2)} for sz, p in big[:limit]]


def find_duplicate_files(root: Path, *, min_mb: int = 10) -> list[dict[str, Any]]:
    threshold = min_mb * 1024 * 1024
    _, _, files = scan_dir_stats(root)
    by_size: dict[int, list[Path]] = {}
    for sz, p in files:
        if sz >= threshold:
            by_size.setdefault(sz, []).append(p)
    dups: list[dict[str, Any]] = []
    for sz, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash: dict[str, list[str]] = {}
        for p in paths:
            by_hash.setdefault(_sha256_file(p), []).append(str(p))
        for digest, group in by_hash.items():
            if len(group) >= 2:
                dups.append({"sha256": digest, "size_mb": round(sz / (1024 * 1024), 2), "paths": group})
    dups.sort(key=lambda d: d["size_mb"], reverse=True)
    return dups


def _unique_dest(base_dir: Path, name: str) -> Path:
    candidate = base_dir / name
    if not candidate.exists():
        return candidate
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return base_dir / f"{name}-{stamp}"


def _copy_tree_safe(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    # Robocopy with /E /XJ only (NEVER /MIR or /PURGE; /XJ skips junctions so links are not followed)
    cmd = ["robocopy", str(src), str(dst), "/E", "/XJ", "/COPY:DAT", "/R:1", "/W:1", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS"]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if res.returncode > 7:
        raise RuntimeError(f"robocopy failed ({res.returncode}): {res.stdout} {res.stderr}")


def _reject_large_models(files: list[tuple[int, Path]], category: str | None) -> None:
    blocked = [
        str(path) for size, path in files
        if size >= MODEL_BACKUP_LIMIT and (
            category == "03_Models_LoRA"
            or path.suffix.casefold() in MODEL_FILE_SUFFIXES
            or path.absolute().is_relative_to(MODEL_ROOT)
        )
    ]
    if blocked:
        raise RuntimeError(
            f"Models of {MODEL_BACKUP_LIMIT:,} bytes or more require a single physical copy "
            f"under {MODEL_ROOT} and a reference in the backup. No copy was started:\n"
            + "\n".join(blocked)
        )


def _verify_inventory(
    actual_bytes: int, actual_files: int, expected_bytes: int, expected_files: int, context: str,
) -> None:
    if (actual_files, actual_bytes) != (expected_files, expected_bytes):
        raise RuntimeError(
            f"{context}: expected ({expected_files} files, {expected_bytes}B), "
            f"found ({actual_files} files, {actual_bytes}B)"
        )


def _verify_hash(path: Path, expected: str, context: str) -> None:
    actual = _sha256_file(path)
    if actual != expected:
        raise RuntimeError(f"SHA-256 mismatch {context}: {expected} != {actual}")


def _relative_path(value: str) -> Path:
    rel = Path(value)
    if not rel.parts or rel.anchor or ".." in rel.parts or any(":" in part for part in rel.parts):
        raise ValueError(f"Invalid ledger relative path: {value}")
    return rel


def _model_file_info(path: Path) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or path.resolve(strict=True) != path
    ):
        raise ValueError(f"Expected a regular model file at its stated path: {path}")
    return info


def _verify_consumer_aliases(
    path: Path, info: os.stat_result, values: Any, archive_paths: tuple[Path, ...],
) -> None:
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ValueError(f"Ledger consumer_aliases must be a list of absolute paths: {path}")
    aliases = {Path(value) for value in values}
    if len(aliases) != len(values) or path in aliases:
        raise ValueError(f"Duplicate model consumer path: {path}")
    if aliases:
        # Compare physical paths as well when an active archive path uses a junction.
        archive_paths += (ARCHIVE_ROOT_DEFAULT, *(archive.resolve() for archive in archive_paths))
    for alias in aliases:
        if (
            not alias.is_absolute()
            or ".." in alias.parts
            or any(":" in part for part in alias.parts[1:])
            or any(alias.is_relative_to(archive) for archive in archive_paths)
        ):
            raise ValueError(f"Invalid or archived model consumer path: {alias}")
        if not info.st_ino or not os.path.samestat(info, _model_file_info(alias)):
            raise ValueError(f"Model consumer does not share the canonical file ID: {alias} -> {path}")
    # Each distinct verified path accounts for one link, including the canonical name.
    if info.st_nlink != 1 + len(aliases):
        raise ValueError(f"Model file link count does not match its declared consumer paths: {path}")


def _load_model_refs(
    record: dict[str, Any], archive_paths: tuple[Path, ...],
) -> dict[Path, dict[str, Any]]:
    refs = record.get("model_refs", [])
    if not isinstance(refs, list):
        raise ValueError("Ledger model_refs must be a list")
    by_rel = {}
    for ref in refs:
        rel = _relative_path(ref["rel"])
        path = Path(ref["path"])
        if (
            rel in by_rel or not path.is_absolute() or not path.is_relative_to(MODEL_ROOT)
            or ".." in path.parts or any(":" in part for part in path.parts[1:])
        ):
            raise ValueError(f"Invalid or duplicate model reference: {rel} -> {path}")
        if (
            type(ref["bytes"]) is not int
            or ref["bytes"] < MODEL_BACKUP_LIMIT
            or not re.fullmatch(r"[0-9a-fA-F]{64}", ref["sha256"])
        ):
            raise ValueError(f"Invalid model reference size or SHA-256: {rel}")
        info = _model_file_info(path)
        if info.st_size != ref["bytes"]:
            raise RuntimeError(f"Model reference byte size mismatch: {rel} -> {path}")
        _verify_consumer_aliases(path, info, ref.get("consumer_aliases", []), archive_paths)
        by_rel[rel] = ref
    return by_rel


def _verify_returned_library(record: dict[str, Any], library: Path) -> None:
    files = record.get("files")
    total_bytes = record.get("bytes")
    verified_count = record.get("sha256_verified_count")
    samples = record.get("sha256_samples")
    if (
        type(files) is not int or files < 1
        or type(total_bytes) is not int or total_bytes < 0
        or type(verified_count) is not int or verified_count != files
        or not isinstance(samples, list) or len(samples) != files
    ):
        raise ValueError("Returned model library requires a complete historical SHA-256 inventory")

    members: dict[Path, tuple[int, str]] = {}
    for sample in samples:
        if not isinstance(sample, dict) or not isinstance(sample.get("rel"), str):
            raise ValueError("Invalid returned model library member")
        rel = _relative_path(sample["rel"])
        size = sample.get("bytes")
        digest = sample.get("sha256")
        if (
            rel in members
            or type(size) is not int or size < 0
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        ):
            raise ValueError(f"Invalid or duplicate returned model library member: {rel}")
        members[rel] = (size, digest.lower())
    _verify_inventory(
        sum(size for size, _ in members.values()), len(members), total_bytes, files,
        "Inconsistent returned model library inventory",
    )

    # Find missing or resized members before reading any large files.
    for rel, (size, _) in members.items():
        if _model_file_info(library / rel).st_size != size:
            raise RuntimeError(f"Returned model library member size mismatch: {rel}")
    # Fail on changed small supporting files before hashing the weights.
    for rel in sorted(members, key=lambda rel: members[rel][0]):
        _verify_hash(library / rel, members[rel][1], f"verifying returned model library member {rel}")


def archive_directory(
    source: Path,
    category: str,
    *,
    classification: str = "LEGACY",
    archive_root: Path = ARCHIVE_ROOT_DEFAULT,
    dry_run: bool = False,
    verify_all_under: int = 100,
) -> dict[str, Any]:
    """Safely copy, count/byte/SHA-256 verify, log to ledger, and only then remove source."""
    if category not in ARCHIVE_SUBDIRS:
        raise ValueError(f"Invalid archive category: {category}")
    if not source.exists() or not source.is_dir():
        raise FileNotFoundError(f"Source directory not found: {source}")

    src_bytes, src_files, file_list = scan_dir_stats(source, strict=True)
    _reject_large_models(file_list, category)
    ensure_archive_layout(archive_root)
    dest = _unique_dest(archive_root / category, source.name)

    free_dest = shutil.disk_usage(archive_root).free
    if free_dest < src_bytes + SAFETY_MARGIN_BYTES:
        raise RuntimeError(
            f"Insufficient space on {archive_root}: free={free_dest/1e9:.2f}GB, need={(src_bytes+SAFETY_MARGIN_BYTES)/1e9:.2f}GB"
        )

    if dry_run:
        return {
            "dry_run": True,
            "source": str(source),
            "destination": str(dest),
            "category": category,
            "classification": classification,
            "files": src_files,
            "bytes": src_bytes,
            "gb": round(src_bytes / 1e9, 3),
        }

    _copy_tree_safe(source, dest)
    dst_bytes, dst_files, dst_list = scan_dir_stats(dest, strict=True)
    _verify_inventory(dst_bytes, dst_files, src_bytes, src_files, f"Verification mismatch for {source} -> {dest}")
    dst_sizes = {path.relative_to(dest).as_posix(): size for size, path in dst_list}
    if {path.relative_to(source).as_posix() for _, path in file_list} != dst_sizes.keys():
        raise RuntimeError(f"Relative path mismatch for {source} -> {dest}")

    # Full 100% per-file size + SHA-256 verification before any source removal
    file_list.sort(reverse=True)
    sha_samples: list[dict[str, Any]] = []
    for idx, (sz, src_f) in enumerate(file_list):
        rel = src_f.relative_to(source).as_posix()
        dst_sz, dst_f = dst_sizes[rel], dest / rel
        if dst_sz != sz or not dst_f.is_file():
            raise RuntimeError(f"Destination size/file mismatch on {rel}: {sz} != {dst_sz}")
        digest = _sha256_file(src_f)
        _verify_hash(dst_f, digest, f"archiving {rel}")
        if idx < 20:
            sha_samples.append({"rel": rel, "bytes": sz, "sha256": digest})

    archive_id = str(uuid.uuid4())
    record = {
        "archive_id": archive_id,
        "timestamp": _now_iso(),
        "source": str(source),
        "destination": str(dest),
        "category": category,
        "classification": classification,
        "files": src_files,
        "bytes": src_bytes,
        "gb": round(src_bytes / 1e9, 3),
        "verification_mode": "FULL_PER_FILE_SHA256",
        "sha256_verified_count": src_files,
        "sha256_samples": sha_samples,
        "status": "ARCHIVED_VERIFIED",
    }
    ledger = archive_root / "00_Manifest" / "migration-ledger.jsonl"
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    # Remove source ONLY after copy + count/bytes + SHA-256 verification succeeded
    def _on_exc(func, path_str, exc):
        os.chmod(path_str, stat.S_IWRITE)
        func(path_str)

    shutil.rmtree(source, onexc=_on_exc)
    return record


def restore_archived(
    archive_id: str,
    *,
    archive_root: Path = ARCHIVE_ROOT_DEFAULT,
    dry_run: bool = False,
) -> dict[str, Any]:
    ledger = archive_root / "00_Manifest" / "migration-ledger.jsonl"
    if not ledger.is_file():
        raise FileNotFoundError(f"Ledger not found: {ledger}")
    target_rec = None
    for line in ledger.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("archive_id") == archive_id:
            target_rec = rec
            break
    if target_rec is None:
        raise KeyError(f"Archive ID not found: {archive_id}")

    src_arch = Path(target_rec["destination"])
    dst_orig = Path(target_rec["source"])
    status = target_rec.get("status")
    if status == "HISTORICAL_ARCHIVE_UNAVAILABLE":
        raise FileNotFoundError(
            f"Historical archive {archive_id} is unavailable at {src_arch}. "
            f"Verify the original source independently: {dst_orig}"
        )
    if status != "RESTORED_TO_MODEL_LIBRARY" and os.path.lexists(dst_orig):
        raise FileExistsError(f"Original path already exists; refusing to overwrite: {dst_orig}")
    archive_paths = (Path(os.path.abspath(archive_root)),)
    if status != "RESTORED_TO_MODEL_LIBRARY":
        archive_paths += (Path(os.path.abspath(src_arch)),)
    model_refs = _load_model_refs(target_rec, archive_paths)
    if status == "RESTORED_TO_MODEL_LIBRARY":
        library = MODEL_ROOT / "ibrary"
        if dst_orig != library or src_arch != library or not library.is_dir() or library.resolve(strict=True) != library:
            raise RuntimeError(f"Returned model library is unavailable at its canonical path: {library}")
        _verify_returned_library(target_rec, library)
        return {
            "dry_run": dry_run, "already_restored": True, "status": status,
            "archive_id": archive_id, "to": str(library), "model_refs": list(model_refs.values()),
            "verification_mode": "FULL_PER_FILE_SHA256",
            "sha256_verified_count": target_rec["files"], "bytes": target_rec["bytes"],
        }
    for rel in model_refs:
        if os.path.lexists(src_arch / rel):
            raise RuntimeError(f"Archived model reference also has a physical entry: {src_arch / rel}")
    archived_bytes, archived_files, archived_paths = scan_dir_stats(src_arch, strict=True)
    _reject_large_models(archived_paths, target_rec.get("category"))
    _verify_inventory(
        archived_bytes + sum(ref["bytes"] for ref in model_refs.values()),
        archived_files + len(model_refs),
        target_rec["bytes"], target_rec["files"], f"Archive inventory mismatch for {archive_id}",
    )
    archived_sizes = {path.relative_to(src_arch): size for size, path in archived_paths}
    samples = {}
    for sample in target_rec.get("sha256_samples", []):
        rel = _relative_path(sample["rel"])
        if rel in model_refs:
            ref = model_refs[rel]
            if sample.get("bytes", ref["bytes"]) != ref["bytes"] or sample["sha256"].lower() != ref["sha256"].lower():
                raise RuntimeError(f"Model reference disagrees with historical SHA-256 sample: {rel}")
        else:
            if rel not in archived_sizes or sample.get("bytes", archived_sizes[rel]) != archived_sizes[rel]:
                raise RuntimeError(f"Archived SHA-256 sample is missing or has changed size: {rel}")
            samples[rel] = sample["sha256"]
    if model_refs and not dry_run:
        mappings = "\n".join(f"{dst_orig / rel} -> {ref['path']}" for rel, ref in model_refs.items())
        raise RuntimeError(f"Update and verify these consumer model paths before restoring. No files were copied:\n{mappings}")
    if dry_run:
        plan = {"dry_run": True, "archive_id": archive_id, "from": str(src_arch), "to": str(dst_orig)}
        if model_refs:
            plan.update(
                status="PATH_UPDATE_REQUIRED", archived_files=archived_files, archived_bytes=archived_bytes,
                model_refs=list(model_refs.values()),
            )
        return plan

    _copy_tree_safe(src_arch, dst_orig)
    restored_bytes, restored_files, _ = scan_dir_stats(dst_orig, strict=True)
    _verify_inventory(restored_bytes, restored_files, archived_bytes, archived_files, "Restored file count or byte size mismatch")
    for rel, expected in samples.items():
        _verify_hash(dst_orig / rel, expected, f"restoring {rel}")
    return {"restored": True, "archive_id": archive_id, "to": str(dst_orig), "files": restored_files, "bytes": restored_bytes}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Disk Manager CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sum = sub.add_parser("summary")
    p_sum.add_argument("--warn-free-gb", type=float, default=100.0)

    p_big = sub.add_parser("large-files")
    p_big.add_argument("--root", type=Path, required=True)
    p_big.add_argument("--min-mb", type=int, default=100)
    p_big.add_argument("--limit", type=int, default=30)

    p_dup = sub.add_parser("duplicates")
    p_dup.add_argument("--root", type=Path, required=True)
    p_dup.add_argument("--min-mb", type=int, default=10)

    p_arch = sub.add_parser("archive")
    p_arch.add_argument("--source", type=Path, required=True)
    p_arch.add_argument("--category", required=True, choices=ARCHIVE_SUBDIRS)
    p_arch.add_argument("--classification", default="LEGACY")
    p_arch.add_argument("--archive-root", type=Path, default=ARCHIVE_ROOT_DEFAULT)
    p_arch.add_argument("--dry-run", action="store_true")

    p_res = sub.add_parser(
        "restore",
        description="Returned model library records read and SHA-256 verify every historical member, even in a dry run.",
    )
    p_res.add_argument("--archive-id", required=True)
    p_res.add_argument("--archive-root", type=Path, default=ARCHIVE_ROOT_DEFAULT)
    p_res.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "summary":
        out: Any = {"volumes": volume_summary(warn_free_gb=args.warn_free_gb)}
    elif args.cmd == "large-files":
        out = {"large_files": find_large_files(args.root, min_mb=args.min_mb, limit=args.limit)}
    elif args.cmd == "duplicates":
        out = {"duplicates": find_duplicate_files(args.root, min_mb=args.min_mb)}
    elif args.cmd == "archive":
        out = archive_directory(args.source, args.category, classification=args.classification, archive_root=args.archive_root, dry_run=args.dry_run)
    else:
        out = restore_archived(args.archive_id, archive_root=args.archive_root, dry_run=args.dry_run)

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
