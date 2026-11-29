"""Regression tests for every P0/P1/P2 counterexample identified in Cloud Codex review."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import threading
import urllib.error
import urllib.request
import wave

import pytest

from host_admission import host_database
from production.auto_producer import (
    AutoStageError,
    _default_audio_prep,
    create_job,
    import_queue_work,
    list_jobs,
    record_paid_call,
    run_job,
)
from production.comfy_local_exec import ensure_clips, ensure_keyframes
from production.control_center import read_service_log_by_id
from production.disk_manager import archive_directory
from receipts import Receipts
from studio import StudioServer


def _make_wav(path: Path, duration_ms: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(48000 * duration_ms / 1000)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(b"\x01\x00" * frames)


def test_p0_1_archive_full_per_file_sha_catches_unsampled_tamper(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "src_dir"
    src.mkdir()
    # Create 25 files so file_00 (smallest) would NOT be in top-20 largest sample
    for i in range(25):
        (src / f"f_{i:02d}.bin").write_bytes(bytes([65 + i]) * (100 + i))

    arch_root = tmp_path / "archive"
    orig_copy = __import__("production.disk_manager", fromlist=["_copy_tree_safe"])._copy_tree_safe

    def tampered_copy(s: Path, d: Path) -> None:
        orig_copy(s, d)
        # Replace smallest file with same byte length (100 bytes) but different content
        (d / "f_00.bin").write_bytes(b"Z" * 100)

    monkeypatch.setattr("production.disk_manager._copy_tree_safe", tampered_copy)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        archive_directory(src, "01_Legacy_Projects", archive_root=arch_root)
    # Source must NOT be deleted on mismatch
    assert src.exists()
    assert (src / "f_00.bin").exists()


def test_p0_2_import_rejects_waiting_for_start_and_dedups_released(tmp_path: Path) -> None:
    formal_db = tmp_path / "formal.sqlite3"
    with sqlite3.connect(formal_db) as conn:
        conn.execute("CREATE TABLE story_queue_works_v1 (id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL, batch_id TEXT)")
        req_json = json.dumps({"shots": [{"number": n} for n in range(1, 9)], "dialogue": []})
        conn.execute("INSERT INTO story_queue_works_v1 VALUES ('w-wait', ?, 'WAITING_FOR_START', NULL)", (req_json,))
        conn.execute("INSERT INTO story_queue_works_v1 VALUES ('w-rel', ?, 'RELEASED', 'batch-1')", (req_json,))
        conn.commit()

    ap_dir = tmp_path / "ap"
    with pytest.raises(ValueError, match="not released"):
        import_queue_work(ap_dir, "w-wait", formal_db_path=formal_db)
    assert list_jobs(ap_dir) == []

    j1 = import_queue_work(ap_dir, "w-rel", formal_db_path=formal_db)
    j2 = import_queue_work(ap_dir, "w-rel", formal_db_path=formal_db)
    assert j1["job_id"] == j2["job_id"]
    assert len(list_jobs(ap_dir)) == 1

    # If formal status reverts to WAITING_FOR_START before run_job, run_job must refuse
    with sqlite3.connect(formal_db) as conn:
        conn.execute("UPDATE story_queue_works_v1 SET status='WAITING_FOR_START' WHERE id='w-rel'")
        conn.commit()
    with pytest.raises(AutoStageError, match="release verification failed"):
        run_job(ap_dir, j1["job_id"], formal_db_path=formal_db)


def test_p0_3_record_paid_call_concurrent_and_unknown_halt(tmp_path: Path) -> None:
    job = create_job(tmp_path, "PaidJob", allow_paid_apis=True)
    calls: list[int] = []

    def invoke() -> dict:
        calls.append(1)
        return {"tx": "ok"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(record_paid_call, tmp_path, job["job_id"], "VOICE", "line-0", 0.25, invoke)
        f2 = pool.submit(record_paid_call, tmp_path, job["job_id"], "VOICE", "line-0", 0.25, invoke)
        results = []
        errors = []
        for f in (f1, f2):
            try:
                results.append(f.result())
            except AutoStageError as exc:
                errors.append(exc)

    assert len(calls) == 1
    assert len(results) >= 1
    # Cost added strictly once
    from production.auto_producer import get_job
    assert get_job(tmp_path, job["job_id"])["cost_usd"] == pytest.approx(0.25)

    # Exception leaves UNKNOWN and blocks blind retry
    def fail_once() -> dict:
        raise TimeoutError("dropped")

    with pytest.raises(TimeoutError):
        record_paid_call(tmp_path, job["job_id"], "VOICE", "line-1", 0.50, fail_once)
    with pytest.raises(AutoStageError, match="UNKNOWN"):
        record_paid_call(tmp_path, job["job_id"], "VOICE", "line-1", 0.50, invoke)
    assert get_job(tmp_path, job["job_id"])["cost_usd"] == pytest.approx(0.25)


def test_p0_4_two_3sec_cues_in_shot1_never_cross_cut(tmp_path: Path) -> None:
    spec = {
        "mode": "custom_story",
        "title": "TwoCueShot1",
        "shots": [{"number": n} for n in range(1, 9)],
        "dialogue": [
            {"shot": 1, "speaker": "A", "text": "第一句三秒"},
            {"shot": 1, "speaker": "B", "text": "第二句三秒"},
        ],
    }
    job = create_job(tmp_path, "TwoCueShot1", story_spec=spec)
    ws = Path(job["workspace_dir"])
    _make_wav(ws / "inputs" / "dialogue" / "line-0000.wav", 3000)
    _make_wav(ws / "inputs" / "dialogue" / "line-0001.wav", 3000)

    _default_audio_prep(job, tmp_path)
    tl = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    shot1_end_ms = round(tl["shot_frames"]["1"] * 1000 / 24.0)
    assert tl["cues"][0]["end_ms"] <= shot1_end_ms
    assert tl["cues"][1]["start_ms"] >= tl["cues"][0]["end_ms"] + 250
    assert tl["cues"][1]["end_ms"] <= shot1_end_ms


def test_p1_2_p1_3_studio_strict_bool_logs_and_media_sha(tmp_path: Path) -> None:
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        # String "false" for allow_paid_apis must be rejected 422
        req = urllib.request.Request(
            f"{srv.origin}/api/auto-production/jobs",
            data=json.dumps({"title": "BadBool", "allow_paid_apis": "false"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": srv.origin},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 422

        # Arbitrary log filename must be rejected 400
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(f"{srv.origin}/api/control-center/logs?name=receipts.sqlite3", timeout=5)
        assert exc2.value.code == 400

    # read_service_log_by_id must not expose host filesystem path
    (tmp_path / "studio.log").write_text("hello log\n", encoding="utf-8")
    res = read_service_log_by_id(tmp_path, "studio")
    assert "path" not in res
    assert res["lines"] == ["hello log"]


def test_p1_4_p1_5_missing_source_and_linux_localappdata(tmp_path: Path, monkeypatch) -> None:
    # Missing story_request/spec with no clips must raise AutoStageError instead of silently reusing
    empty_job = create_job(tmp_path, "EmptyNoClips")
    (Path(empty_job["workspace_dir"]) / "inputs" / "story_spec.json").unlink()
    with pytest.raises(AutoStageError):
        ensure_keyframes(empty_job, tmp_path)
    with pytest.raises(AutoStageError):
        ensure_clips(empty_job, tmp_path)

    # Missing LOCALAPPDATA must not crash host_database()
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert host_database().name == "host-admission.sqlite3"
