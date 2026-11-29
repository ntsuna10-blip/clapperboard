"""Offline mock test suite for production.youtube_publisher (zero network, zero real uploads)."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

from production.auto_producer import _connect, create_job
from production.youtube_publisher import (
    YouTubeAuthExpiredError,
    YouTubePublisher,
    get_config,
    list_publish_jobs,
    save_config,
    set_enabled,
)
from receipts import Receipts
from studio import StudioServer


def _xor_protect(secret: str) -> bytes:
    return b"ENC:" + secret.encode("utf-8")[::-1]


def _xor_unprotect(blob: bytes) -> str:
    assert blob.startswith(b"ENC:")
    return blob[4:][::-1].decode("utf-8")


def _seed_completed_job(data_dir: Path, title: str, mp4_bytes: bytes = b"MP4DATA" * 1024) -> dict:
    job = create_job(data_dir, title, topic=f"Topic for {title}")
    ws = Path(job["workspace_dir"])
    mp4 = ws / "delivery" / f"{job['job_id']}.mp4"
    mp4.parent.mkdir(parents=True, exist_ok=True)
    mp4.write_bytes(mp4_bytes)
    digest = sha256(mp4_bytes).hexdigest()
    with _connect(data_dir) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET status='COMPLETED', stage='DONE', output_mp4=?, output_sha256=? WHERE job_id=?",
            (str(mp4), digest, job["job_id"]),
        )
        conn.commit()
    return job


def _make_publisher(data_dir: Path, transport) -> YouTubePublisher:
    pub = YouTubePublisher(data_dir, transport=transport, protect_fn=_xor_protect, unprotect_fn=_xor_unprotect)
    pub.store_oauth_client({"installed": {"client_id": "cid-1", "client_secret": "csec-1"}})
    pub.store_oauth_tokens(
        {"access_token": "tok-valid", "refresh_token": "ref-1", "expires_at": time.time() + 3600},
        channel_id="UC_TEST_1",
        channel_title="LS5 Test Channel",
    )
    save_config(data_dir, {
        "enabled": True,
        "daily_limit": 3,
        "publish_times": ["07:30", "12:30", "19:30"],
        "series_playlists": {"測試劇集": "PL_SERIES_A", "SeriesB": "PL_SERIES_B"},
        "default_made_for_kids": False,
        "default_synthetic_media": True,
    })
    return pub


def test_yt01_yt02_normal_publish_flow_and_duplicate_dedup(tmp_path: Path) -> None:
    _seed_completed_job(tmp_path, "測試劇集 EP01", b"EP01_BYTES" * 512)
    calls: list[tuple[str, str, dict]] = []

    def ok_transport(method, url, headers, body):
        calls.append((method, url, dict(headers)))
        if method == "POST" and "uploadType=resumable" in url:
            meta = json.loads(body.decode("utf-8"))
            assert meta["status"]["privacyStatus"] == "private"
            assert meta["status"]["containsSyntheticMedia"] is True
            assert meta["status"]["selfDeclaredMadeForKids"] is False
            return 200, {"location": "https://upload.example/sess-1"}, b""
        if method == "PUT" and url == "https://upload.example/sess-1":
            return 200, {}, json.dumps({"id": "yt-vid-01"}).encode("utf-8")
        if method == "GET" and "videos?part=status,processingDetails" in url:
            return 200, {}, json.dumps({"items": [{"id": "yt-vid-01", "processingDetails": {"processingStatus": "succeeded"}}]}).encode("utf-8")
        if method == "PUT" and "videos?part=status" in url:
            upd = json.loads(body.decode("utf-8"))
            assert upd["status"]["privacyStatus"] == "private"
            assert upd["status"]["publishAt"]
            return 200, {}, json.dumps({"id": "yt-vid-01"}).encode("utf-8")
        if method == "POST" and "playlistItems" in url:
            pl = json.loads(body.decode("utf-8"))
            assert pl["snippet"]["playlistId"] == "PL_SERIES_A"
            return 200, {}, json.dumps({"id": "pl-item-01"}).encode("utf-8")
        raise AssertionError(f"Unexpected call: {method} {url}")

    pub = _make_publisher(tmp_path, ok_transport)
    enq1 = pub.enqueue_completed_episodes()
    enq2 = pub.enqueue_completed_episodes()
    assert enq1["count"] == 1
    assert enq2["count"] == 0  # Deduped by mp4_sha256 & episode

    res = pub.run_publish_cycle()
    assert res["status"] == "OK"
    assert len(res["processed"]) == 1
    job = res["processed"][0]
    assert job["status"] == "DONE"
    assert job["youtube_video_id"] == "yt-vid-01"
    assert job["playlist_item_id"] == "pl-item-01"

    # Re-running cycle must NOT re-upload
    prev_calls = len(calls)
    res2 = pub.run_publish_cycle()
    assert res2["processed"] == []
    assert len(calls) == prev_calls


def test_yt03_yt05_network_drop_resumable_308_and_restart_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("production.youtube_publisher.CHUNK_BYTES", 1024)
    _seed_completed_job(tmp_path, "測試劇集 EP01", b"A" * 2048 + b"B" * 1024)
    attempt = {"put_calls": 0}

    def flaky_transport(method, url, headers, body):
        if method == "POST" and "uploadType=resumable" in url:
            return 200, {"location": "https://upload.example/sess-resume"}, b""
        if method == "PUT" and url == "https://upload.example/sess-resume":
            attempt["put_calls"] += 1
            cr = headers.get("Content-Range", "")
            if cr == "bytes 0-1023/3072":
                return 308, {"range": "bytes=0-1023"}, b""
            if cr == "bytes 1024-2047/3072" and attempt["put_calls"] == 2:
                raise ConnectionError("Simulated Wi-Fi drop")
            if cr == "bytes */3072":
                return 308, {"range": "bytes=0-1023"}, b""
            if cr == "bytes 1024-2047/3072":
                return 308, {"range": "bytes=0-2047"}, b""
            if cr == "bytes 2048-3071/3072":
                return 200, {}, json.dumps({"id": "yt-vid-resumed"}).encode("utf-8")
        if method == "GET" and "videos?part=status,processingDetails" in url:
            return 200, {}, json.dumps({"items": [{"id": "yt-vid-resumed", "processingDetails": {"processingStatus": "succeeded"}}]}).encode("utf-8")
        if method == "PUT" and "videos?part=status" in url:
            return 200, {}, json.dumps({"id": "yt-vid-resumed"}).encode("utf-8")
        if method == "POST" and "playlistItems" in url:
            return 200, {}, json.dumps({"id": "pl-resumed"}).encode("utf-8")
        raise AssertionError(f"Unexpected: {method} {url} {headers}")

    pub1 = _make_publisher(tmp_path, flaky_transport)
    pub1.enqueue_completed_episodes()
    r1 = pub1.run_publish_cycle()
    assert r1["processed"][0]["status"] == "UPLOADING"
    assert r1["processed"][0]["uploaded_bytes"] == 1024

    # Simulate fresh process restart with new YouTubePublisher instance
    pub2 = YouTubePublisher(tmp_path, transport=flaky_transport, protect_fn=_xor_protect, unprotect_fn=_xor_unprotect)
    r2 = pub2.run_publish_cycle()
    assert r2["processed"][0]["status"] == "DONE"
    assert r2["processed"][0]["youtube_video_id"] == "yt-vid-resumed"


def test_yt04_lost_final_response_enters_unknown_reconcile(tmp_path: Path) -> None:
    _seed_completed_job(tmp_path, "測試劇集 EP01", b"Z" * 512)
    init_count = 0

    def lost_final_transport(method, url, headers, body):
        nonlocal init_count
        if method == "POST" and "uploadType=resumable" in url:
            init_count += 1
            return 200, {"location": "https://upload.example/sess-lost"}, b""
        if method == "PUT" and url == "https://upload.example/sess-lost":
            if headers.get("Content-Range") == "bytes */512":
                return 503, {}, b"Service Unavailable"
            raise TimeoutError("Response lost after final chunk")
        raise AssertionError(f"Unexpected: {method} {url}")

    pub = _make_publisher(tmp_path, lost_final_transport)
    pub.enqueue_completed_episodes()
    r1 = pub.run_publish_cycle()
    assert r1["processed"][0]["status"] == "UNKNOWN_RECONCILE"
    # Subsequent cycle MUST NOT create a second upload session
    pub.run_publish_cycle()
    assert init_count == 1


def test_yt06_yt07_oauth_refresh_invalid_grant_and_quota_exceeded(tmp_path: Path) -> None:
    _seed_completed_job(tmp_path, "測試劇集 EP01", b"Q" * 512)

    def refresh_then_quota(method, url, headers, body):
        if url == "https://oauth2.googleapis.com/token":
            return 200, {}, json.dumps({"access_token": "tok-new", "expires_in": 3600}).encode("utf-8")
        if method == "POST" and "uploadType=resumable" in url:
            assert headers["Authorization"] == "Bearer tok-new"
            return 403, {}, json.dumps({"error": {"errors": [{"reason": "quotaExceeded"}]}}).encode("utf-8")
        raise AssertionError(f"Unexpected: {method} {url}")

    pub = _make_publisher(tmp_path, refresh_then_quota)
    pub.store_oauth_tokens({"access_token": "expired", "refresh_token": "ref-1", "expires_at": time.time() - 10})
    pub.enqueue_completed_episodes()
    res = pub.run_publish_cycle()
    assert res["quota_exceeded"] is True
    assert list_publish_jobs(tmp_path)[0]["status"] == "PENDING"

    # Now test invalid_grant -> REAUTH_REQUIRED + paused
    def invalid_grant_transport(method, url, headers, body):
        if url == "https://oauth2.googleapis.com/token":
            return 400, {}, json.dumps({"error": "invalid_grant"}).encode("utf-8")
        raise AssertionError(f"Unexpected: {method} {url}")

    pub2 = YouTubePublisher(tmp_path, transport=invalid_grant_transport, protect_fn=_xor_protect, unprotect_fn=_xor_unprotect)
    pub2.store_oauth_tokens({"access_token": "expired", "refresh_token": "bad-ref", "expires_at": time.time() - 10})
    with pytest.raises(YouTubeAuthExpiredError):
        pub2.run_publish_cycle()
    cfg = get_config(tmp_path)
    assert cfg["auth_status"] == "REAUTH_REQUIRED"
    assert cfg["enabled"] is False


def test_yt08_yt09_episode_order_series_isolation_pause_and_studio_routes(tmp_path: Path) -> None:
    _seed_completed_job(tmp_path, "測試劇集 EP01", b"A1" * 256)
    _seed_completed_job(tmp_path, "測試劇集 EP02", b"A2" * 256)
    _seed_completed_job(tmp_path, "SeriesB EP01", b"B1" * 256)

    def fail_ep1_pass_series_b(method, url, headers, body):
        if method == "POST" and "uploadType=resumable" in url:
            meta = json.loads(body.decode("utf-8"))
            if "EP01" in meta["snippet"]["title"] and "測試劇集" in meta["snippet"]["title"]:
                return 500, {}, b"err"
            return 200, {"location": "https://upload.example/sess-b1"}, b""
        if method == "PUT" and url == "https://upload.example/sess-b1":
            return 200, {}, json.dumps({"id": "yt-b1"}).encode("utf-8")
        if method == "GET":
            return 200, {}, json.dumps({"items": [{"id": "yt-b1", "processingDetails": {"processingStatus": "succeeded"}}]}).encode("utf-8")
        if method == "PUT" and "videos?part=status" in url:
            return 200, {}, json.dumps({"id": "yt-b1"}).encode("utf-8")
        if method == "POST" and "playlistItems" in url:
            return 200, {}, json.dumps({"id": "pl-b1"}).encode("utf-8")
        raise AssertionError(f"Unexpected: {method} {url}")

    pub = _make_publisher(tmp_path, fail_ep1_pass_series_b)
    pub.enqueue_completed_episodes()
    res = pub.run_publish_cycle()
    # 測試劇集 EP01 failed -> 測試劇集 EP02 MUST stay PENDING (not skipped ahead), while SeriesB EP01 succeeds
    jobs_by_title = {j["title"]: j for j in list_publish_jobs(tmp_path)}
    assert jobs_by_title["測試劇集 EP01"]["status"] == "FAILED_RETRYABLE"
    assert jobs_by_title["測試劇集 EP02"]["status"] == "PENDING"
    assert jobs_by_title["SeriesB EP01"]["status"] == "DONE"
    assert res["low_stock"] is False

    # Pause blocks run_publish_cycle
    set_enabled(tmp_path, False)
    paused = pub.run_publish_cycle()
    assert paused["status"] == "PAUSED"

    # Studio routes must never expose encrypted blobs and must support GET/PUT/pause/resume
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"{srv.origin}/api/youtube-publisher/config", timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                assert "protected_client_blob" not in json.dumps(body)
                assert "protected_token_blob" not in json.dumps(body)
                assert body["config"]["channel_id"] == "UC_TEST_1"

            req_put = urllib.request.Request(
                f"{srv.origin}/api/youtube-publisher/config",
                data=json.dumps({"daily_limit": 2, "enabled": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": srv.origin},
                method="PUT",
            )
            with urllib.request.urlopen(req_put, timeout=5) as resp:
                put_data = json.loads(resp.read().decode("utf-8"))
                assert put_data["config"]["daily_limit"] == 2
                assert put_data["config"]["enabled"] is True

            req_pause = urllib.request.Request(
                f"{srv.origin}/api/youtube-publisher/pause",
                data=b"{}",
                headers={"Content-Type": "application/json", "Origin": srv.origin},
                method="POST",
            )
            with urllib.request.urlopen(req_pause, timeout=5) as resp:
                assert json.loads(resp.read().decode("utf-8"))["config"]["enabled"] is False
        finally:
            srv.shutdown()
            t.join(timeout=2)
