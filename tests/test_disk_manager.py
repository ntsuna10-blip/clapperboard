from __future__ import annotations

from pathlib import Path

from production.disk_manager import (
    archive_directory,
    ensure_archive_layout,
    find_duplicate_files,
    restore_archived,
    scan_dir_stats,
)


def test_archive_sha256_verify_collision_and_restore(tmp_path):
    arch_root = tmp_path / "F_Archive"
    ensure_archive_layout(arch_root)

    src = tmp_path / "D_src" / "legacy-proj"
    (src / "sub").mkdir(parents=True)
    (src / "a.bin").write_bytes(b"hello-ls5-data" * 100)
    (src / "sub" / "b.bin").write_bytes(b"hello-ls5-data" * 100)

    # Duplicate detection
    dups = find_duplicate_files(src, min_mb=0)
    assert len(dups) == 1 and len(dups[0]["paths"]) == 2

    # Dry run does not move
    dry = archive_directory(src, "01_Legacy_Projects", archive_root=arch_root, dry_run=True)
    assert dry["dry_run"] is True and dry["files"] == 2
    assert src.exists()

    # Real archive copies, verifies SHA-256, writes ledger, removes source
    rec = archive_directory(src, "01_Legacy_Projects", archive_root=arch_root, dry_run=False)
    assert rec["status"] == "ARCHIVED_VERIFIED"
    assert rec["sha256_verified_count"] == 2
    assert not src.exists()
    assert Path(rec["destination"]).is_dir()

    # Restore round-trip
    res = restore_archived(rec["archive_id"], archive_root=arch_root, dry_run=False)
    assert res["restored"] is True
    assert (src / "a.bin").is_file() and (src / "sub" / "b.bin").is_file()
    b, f, _ = scan_dir_stats(src)
    assert f == 2 and b == rec["bytes"]
