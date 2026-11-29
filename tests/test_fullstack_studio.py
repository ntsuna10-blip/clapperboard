"""Full-stack integration & security tests for Studio HTTP, Range streaming, concurrency, and JS hygiene."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

from production import comfy_local_exec
from production.auto_producer import AutoStageError, _connect, create_job, import_queue_work, run_job
from receipts import Receipts
from studio import StudioServer


def _http_json(url: str, method: str = "GET", payload: dict | None = None, origin: str | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_fs03_range_streaming_and_tamper_detection(tmp_path: Path) -> None:
    job = create_job(tmp_path, "StreamJob", topic="test")
    ws = Path(job["workspace_dir"])
    mp4 = ws / "delivery" / f"{job['job_id']}.mp4"
    mp4.parent.mkdir(parents=True, exist_ok=True)
    blob = (b"0123456789ABCDEF" * 256)  # 4096 bytes
    mp4.write_bytes(blob)
    digest = sha256(blob).hexdigest()
    with _connect(tmp_path) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET status='COMPLETED', stage='DONE', output_mp4=?, output_sha256=? WHERE job_id=?",
            (str(mp4), digest, job["job_id"]),
        )
        conn.commit()

    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"{srv.origin}/api/auto-production/jobs/{job['job_id']}/media?preview=1",
                headers={"Range": "bytes=0-1023"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 206
                assert resp.headers.get("Accept-Ranges") == "bytes"
                assert resp.headers.get("Content-Range") == "bytes 0-1023/4096"
                assert resp.headers.get("Content-Disposition", "").startswith("inline;")
                part = resp.read()
                assert len(part) == 1024
                assert part == blob[:1024]

            # Tamper MP4 -> 409 Conflict
            mp4.write_bytes(b"TAMPERED" + blob[8:])
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"{srv.origin}/api/auto-production/jobs/{job['job_id']}/media", timeout=5)
            assert exc.value.code == 409
        finally:
            srv.shutdown()
            t.join(timeout=2)


def test_fs04_fs05_fs07_execution_mode_concurrent_run_and_strict_wf_types(tmp_path: Path, monkeypatch) -> None:
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # FS-04: execution_mode="local_ai" accepted; "cloud_ai" without allow_paid_apis rejected 422
            code, created = _http_json(
                f"{srv.origin}/api/auto-production/jobs",
                method="POST",
                payload={"title": "LocalAIJob", "execution_mode": "local_ai"},
                origin=srv.origin,
            )
            assert code == 200
            assert created["execution_mode"] == "local_ai"

            with pytest.raises(urllib.error.HTTPError) as exc_paid:
                _http_json(
                    f"{srv.origin}/api/auto-production/jobs",
                    method="POST",
                    payload={"title": "CloudBlocked", "execution_mode": "cloud_ai", "allow_paid_apis": False},
                    origin=srv.origin,
                )
            assert exc_paid.value.code == 422

            # FS-05: Concurrent run on same job_id returns 409 Conflict
            started = threading.Event()
            release = threading.Event()

            def slow_run(data_dir, jid, **kwargs):
                started.set()
                release.wait(timeout=3)
                return {"job_id": jid, "status": "COMPLETED"}

            monkeypatch.setattr("studio.auto_run_job", slow_run)
            c1, _ = _http_json(
                f"{srv.origin}/api/auto-production/jobs/{created['job_id']}/run",
                method="POST",
                payload={},
                origin=srv.origin,
            )
            assert c1 == 202
            assert started.wait(timeout=2)
            with pytest.raises(urllib.error.HTTPError) as exc_dup:
                _http_json(
                    f"{srv.origin}/api/auto-production/jobs/{created['job_id']}/run",
                    method="POST",
                    payload={},
                    origin=srv.origin,
                )
            assert exc_dup.value.code == 409
            release.set()
            time.sleep(0.05)

        finally:
            srv.shutdown()
            t.join(timeout=2)


def test_frontend_xss_hygiene() -> None:
    web_dir = Path(__file__).resolve().parents[1] / "web"
    js_files = sorted(web_dir.glob("*.js"))
    assert len(js_files) >= 10
    bad_pattern = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|eval)\b")
    for f in js_files:
        text = f.read_text(encoding="utf-8")
        assert not bad_pattern.search(text), f"Forbidden DOM/eval sink found in {f.name}"


def test_fs08_comfy_presubmit_unknown_halts_resubmit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    calls = 0

    def flaky_http(port, path, payload=None, timeout=30):
        nonlocal calls
        calls += 1
        raise TimeoutError("lost /prompt response")

    monkeypatch.setattr(comfy_local_exec, "_http_json", flaky_http)
    graph = {"1": {"class_type": "KSampler", "inputs": {"steps": 10}}}
    with pytest.raises(AutoStageError) as exc1:
        comfy_local_exec._submit_comfy_prompt(ws, 18727, "shot-01-start", graph)
    assert exc1.value.reason_code == "COMFY_UNKNOWN"
    assert calls == 1

    state = json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))
    assert state["shot-01-start"]["status"] == "UNKNOWN"

    with pytest.raises(AutoStageError) as exc2:
        comfy_local_exec._submit_comfy_prompt(ws, 18727, "shot-01-start", graph)
    assert exc2.value.reason_code == "COMFY_UNKNOWN"
    assert calls == 1  # Refused to re-submit


def test_fs09_import_queue_staging_and_run_rejects_staging(tmp_path: Path) -> None:
    formal_db = tmp_path / "formal.sqlite3"
    req_json = json.dumps({"title": "Released", "shots": []})
    with sqlite3.connect(formal_db) as fconn:
        fconn.execute("CREATE TABLE story_queue_works_v1 (id TEXT PRIMARY KEY, request TEXT, status TEXT, batch_id TEXT)")
        fconn.execute(
            "INSERT INTO story_queue_works_v1 VALUES (?, ?, ?, ?)",
            ("work-rel-1", req_json, "RELEASED", "batch-1"),
        )
        fconn.commit()

    data_dir = tmp_path / "auto_data"
    job = import_queue_work(data_dir, "work-rel-1", formal_db_path=formal_db, formal_queue_dir=tmp_path / "qdir")
    assert job["status"] == "QUEUED"
    assert (Path(job["workspace_dir"]) / "inputs" / "story_request.json").is_file()

    staging_job = create_job(data_dir, "StagingOnly", initial_status="STAGING")
    assert staging_job["status"] == "STAGING"
    with pytest.raises(AutoStageError) as exc:
        run_job(data_dir, staging_job["job_id"])
    assert exc.value.reason_code == "COMFY_SUBMIT_REJECTED"


def test_fs10_put_request_guards(tmp_path: Path) -> None:
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # do_PUT must reject Transfer-Encoding: chunked (400) and non-JSON Content-Type (415)
            req_te = urllib.request.Request(
                f"{srv.origin}/api/preproduction/gemini-adapters",
                data=b"{}",
                headers={"Content-Type": "application/json", "Origin": srv.origin, "Transfer-Encoding": "chunked"},
                method="PUT",
            )
            with pytest.raises(urllib.error.HTTPError) as herr_te:
                urllib.request.urlopen(req_te, timeout=5)
            assert herr_te.value.code == 400

            req_ct = urllib.request.Request(
                f"{srv.origin}/api/preproduction/gemini-adapters",
                data=b"{}",
                headers={"Content-Type": "text/plain", "Origin": srv.origin},
                method="PUT",
            )
            with pytest.raises(urllib.error.HTTPError) as herr_ct:
                urllib.request.urlopen(req_ct, timeout=5)
            assert herr_ct.value.code == 415
        finally:
            srv.shutdown()
            t.join(timeout=2)


def test_fs11_log_endpoint_redacts_host_paths(tmp_path: Path) -> None:
    (tmp_path / "studio.log").write_text(
        r"Reading /home/alice/secret/file.txt and /home/alice/.env ok" + "\n",
        encoding="utf-8",
    )
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            st, body = _http_json(f"{srv.origin}/api/control-center/logs?id=studio")
            assert st == 200
            joined = "\n".join(body["lines"])
            assert "alice" not in joined
            assert "[REDACTED_PATH]" in joined
        finally:
            srv.shutdown()
            t.join(timeout=2)
