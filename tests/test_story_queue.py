from contextlib import closing
from threading import Event
from uuid import uuid4
import json
import sqlite3
import subprocess
import sys

import pytest
from job_queue import JobQueue
from production import queue_voice
from production.story_runs import StoryRuns
from production.story_queue import read_status
from receipts import Receipts
from test_yoko_story import locked_workspace, put


def make_work(root, *, reviewer="測試者"):
    episode = root / "episode"
    locked = locked_workspace(episode)
    quality = locked.pop("quality")
    for key in ("version", "audio"):
        locked.pop(key)
    cards = quality["characters"]
    adoption = {key: {"reviewer": reviewer, "image_operation_id": card["image_operation_id"],
                      "voice_operation_id": card["voice_operation_id"], "sound": card["reference_audio"]}
                for key, card in cards.items()}
    dialogue = [{key: item[key] for key in ("shot", "speaker", "start_ms", "end_ms", "text")}
                for item in quality["dialogue"]]
    manifest = root / "queue.json"
    put(manifest, {"recipe": locked, "characters": cards, "adoption": adoption,
                   "dialogue": dialogue, "pilot_shots": quality["pilot_shots"]})
    profile = root / "profile.json"
    launch = {"session": str(root), "port": 18717, "version": "0.45.0",
              "command": ["--offline", "--disable-all-custom-nodes"]}
    graph = {"1": {"class_type": "LTXVLatentUpsampler", "inputs": {}}}
    put(profile, {key: {"path": f"{key}.json", "sha256": put(root / f"{key}.json", value)}
                  for key, value in (("launch", launch), ("keyframe", graph), ("video", graph))})
    return episode, manifest, profile


def open_runs(data):
    receipts = Receipts.open(data)
    return StoryRuns(data, JobQueue(receipts.db_uri))


def cli(data, *args):
    completed = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "production.film_pipeline",
                                "--data-dir", str(data), "queue", *map(str, args)], capture_output=True,
                               text=True, encoding="utf-8", timeout=45)
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    return json.loads(completed.stdout)


def test_cli_release_snapshot_survives_reopen_and_allows_later_admission(tmp_path, monkeypatch):
    data = tmp_path / "data"
    first, second, third = [make_work(tmp_path / f"source-{i}") for i in range(3)]
    first_id = cli(data, "admit", *first)["operation_id"]
    second_id = cli(data, "admit", *second)["operation_id"]
    runs = open_runs(data)
    calls = []

    def offline_take(queue, folder, operation, index, attempt, cue, card, *, allow_new):
        calls.append((operation, attempt))
        if operation == second_id:
            raise queue_voice.VoiceWaiting("MISSING_LOCAL_AUDIO_DEPENDENCIES: ASR_WEIGHTS")
        return {"binding": {"operation_id": operation}, "status": "ACCEPTED",
                "quality": {}, "samples": b"\x01\x00" * 24000}, True

    monkeypatch.setattr(queue_voice, "take", offline_take)
    runs.queue.advance(runs, Event())
    assert not calls
    assert runs.get(first_id)["status"] == "WAITING_FOR_START"
    assert runs.queue.admit(*first)["operation_id"] == first_id
    batch_id = str(uuid4())
    batch = cli(data, "start", batch_id)
    assert batch["operation_ids"] == [first_id, second_id]
    third_id = runs.queue.admit(*third)["operation_id"]
    assert open_runs(data).queue.start(batch_id) == batch
    assert cli(data, "status", third_id)["status"] == "WAITING_FOR_START"
    # Changing the source project after admission must not affect the approved snapshot.
    (first[0] / "assets/anchor.wav").write_bytes(b"changed")
    restarted = open_runs(data)
    restarted.queue.advance(restarted, Event())
    assert restarted.get(first_id)["status"] == "QUEUED"
    assert restarted.get(first_id)["batch_id"] == batch_id
    assert restarted.get(second_id)["status"] == "WAITING_FOR_AUDIO"
    assert restarted.get(third_id)["status"] == "WAITING_FOR_START"
    assert calls == [(first_id, 0), (second_id, 0)]
    assert read_status(data, first_id) == restarted.get(first_id)
    with closing(restarted.jobs.connect("ro")) as db:
        assert db.execute("SELECT COUNT(*) FROM node_dispatch_v1").fetchone()[0] == 0


def test_adopted_audio_hash_and_snapshot_fail_closed(tmp_path):
    data = tmp_path / "data"
    episode, manifest, profile = make_work(tmp_path / "source")
    runs = open_runs(data)
    item = runs.queue.admit(episode, manifest, profile)
    operation = item["operation_id"]
    manifest_json = json.loads(manifest.read_bytes())
    manifest_json["adoption"]["C01"]["sound"]["sha256"] = "a" * 64
    put(manifest, manifest_json)
    with pytest.raises(ValueError, match="Adoption receipt"):
        runs.queue.admit(episode, manifest, profile)
    (runs.queue.folder(operation) / "assets/anchor.wav").write_bytes(b"tampered")
    runs.queue.start(str(uuid4()))
    runs.queue.advance(runs, Event())
    assert runs.get(operation)["status"] == "BLOCKED"
    assert not runs.saved_receipt(operation)


def test_status_does_not_initialize_a_data_root(tmp_path):
    absent = tmp_path / "absent"
    assert read_status(absent, None) == {"status": "OK", "works": []}
    assert not absent.exists()



def test_waiting_queue_receipt_matches_cli_http_and_mcp(tmp_path):
    import asyncio
    from threading import Thread
    from urllib.request import urlopen
    from mcp import Client, StdioServerParameters
    from studio import StudioServer

    data = tmp_path / "data"
    stored = open_runs(data).queue.admit(*make_work(tmp_path / "source"))
    operation = stored["operation_id"]
    with StudioServer(0, Receipts.open(data), api_only=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"{server.origin}/api/story-runs/{operation}", timeout=10) as reply:
                assert json.load(reply) == stored
        finally:
            server.shutdown()
            thread.join(timeout=10)

    async def read_mcp():
        params = StdioServerParameters(command=sys.executable, args=[
            "-X", "utf8", "-B", "-m", "server", "--data-dir", str(data),
        ])
        async with asyncio.timeout(25), Client(params, mode="legacy") as client:
            return await client.call_tool("get_story_run", {"operation_id": operation})

    response = asyncio.run(read_mcp())
    assert not response.is_error
    assert response.structured_content == stored == read_status(data, operation)


def test_later_quality_batch_can_block_automatic_delivery(monkeypatch, tmp_path):
    from production import story_finish

    queries = []

    class Vision:
        def submit(self, spec):
            queries.append(str(spec.operation_id))
            disposition = "NO_FLAG" if len(queries) == 1 else "CONFIRMED_ISSUE"
            return {"status": "REVIEW_READY", "review": {"disposition": disposition}}

    instance = object.__new__(story_finish.StoryFinishes)
    instance.data = tmp_path
    instance.vision = Vision()
    instance.refinement_cpu = False
    instance.require_vision_request = lambda spec: None
    monkeypatch.setattr(story_finish, "read_batch", lambda *_: {"status": "UNKNOWN"})
    checks = [{"frame": num, "check": "Is the character visible?"} for num in range(13)]
    request = {"checks": checks}
    result = {"vision_operation_id": str(uuid4()), "review_operation_id": str(uuid4()),
              "bundle_sha256": "a" * 64}
    decision, operation, inspected = instance.inspect_picture(request, result, None)
    assert decision["review"]["disposition"] == "CONFIRMED_ISSUE"
    assert len(set(queries)) == 2 and operation == queries[1]
    assert inspected == checks[12:]



def test_worker_reports_missing_local_audio_before_synthesis(tmp_path, monkeypatch):
    monkeypatch.setenv("LS5_QUEUE_VOICE_PYTHON", str(tmp_path / "missing-python.exe"))
    monkeypatch.setenv("LS5_QUEUE_ASR_MODEL", str(tmp_path / "missing-asr"))
    runs = open_runs(tmp_path / "data")
    admitted = runs.queue.admit(*make_work(tmp_path / "source"))
    assert admitted["audio_preflight"]["status"] == "DEPENDENCY_MISSING"
    assert "ASR_WEIGHTS" in admitted["audio_preflight"]["reason"]
    from time import monotonic, sleep
    from urllib.request import urlopen

    runs.queue.start(str(uuid4()))
    process = subprocess.Popen([sys.executable, "-X", "utf8", "-B", "-m", "studio",
                                "--data-dir", str(runs.data), "--port", "0", "--api-only"],
                               stdout=subprocess.PIPE, encoding="utf-8")
    try:
        origin = process.stdout.readline().strip()
        assert origin.startswith("http://127.0.0.1:")
        url = f"{origin}/api/story-runs/{admitted['operation_id']}"
        deadline = monotonic() + 10
        while True:
            with urlopen(url, timeout=5) as response:
                blocked = json.load(response)
            if blocked["status"] == "WAITING_FOR_AUDIO" or monotonic() >= deadline:
                break
            sleep(0.1)
    finally:
        process.terminate()
        process.communicate(timeout=15)
    assert blocked["status"] == "WAITING_FOR_AUDIO"
    assert "VOX_RUNTIME" in blocked["reason"] and "ASR_WEIGHTS" in blocked["reason"]
    assert not runs.saved_receipt(admitted["operation_id"])



SHOT_2_REASON = ("Shot 2, dialogue operation d8de299f-0000-4000-8000-000000000000: "
                 "speech recognition or duration did not validate after one retry")
PRIVATE_PATH = "C:" + chr(92) + "Users" + chr(92) + "secret-user" + chr(92) + "LS5" + chr(92) + "voice" + chr(92) + "ref-clip.wav"


def _blocked_data_root(tmp_path, reason=SHOT_2_REASON):
    """Synthetic 毛球集 receipt: shot 2 voice verification failed, no real data root involved."""
    data = tmp_path / "data"
    stored = open_runs(data).queue.admit(*make_work(tmp_path / "source"))
    operation = stored["operation_id"]
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db, db:
        detail = json.loads(db.execute("SELECT detail FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()[0])
        db.execute("UPDATE story_queue_works_v1 SET status='BLOCKED', detail=? WHERE id=?",
                   (json.dumps(detail | {"reason": reason}, ensure_ascii=False), operation))
    return data, operation, reason


def test_studio_queue_status_is_read_only_and_repeatable(tmp_path):
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    from studio import StudioServer

    data, operation, reason = _blocked_data_root(tmp_path)
    with StudioServer(0, Receipts.open(data), api_only=True) as server:
        server.story_queue_worker = None
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def get(query, root=None):
                headers = {"X-LS5-Data-Root": root} if root else {}
                try:
                    with urlopen(Request(f"{server.origin}/api/story-queue/status?{query}", headers=headers), timeout=10) as reply:
                        return reply.status, json.load(reply)
                except HTTPError as error:
                    return error.code, json.load(error)

            snapshot = (data / "receipts.sqlite3").read_bytes()
            first = get(f"operation={operation}", server.data_root_sha256)
            again = get(f"operation={operation}", server.data_root_sha256)
            assert first == again
            status, body = first
            assert status == 200 and body["operation_id"] == operation
            assert body["status"] == "BLOCKED" and body["reason_code"] == "DIALOGUE_VALIDATION_FAILED"
            assert body["shot"] == 2 and "reason" not in body and "reason" not in body["summary"]
            assert body["summary"] == {"episode_id": read_status(data, operation)["episode_id"]}
            assert "request" not in json.dumps(body) and ".wav" not in json.dumps(body)
            assert get(f"operation={uuid4()}")[1]["status"] == "UNKNOWN"
            assert get("operation=not-an-id")[0] == 422
            assert get(f"operation={operation}", "0" * 64)[1]["reason"] == "DATA_ROOT_MISMATCH"
            assert (data / "receipts.sqlite3").read_bytes() == snapshot
        finally:
            server.shutdown()
            thread.join(timeout=10)
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM story_queue_works_v1").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM node_dispatch_v1").fetchone()[0] == 0


def test_read_queue_status_leaves_missing_root_untouched(tmp_path):
    from production.story_queue import read_queue_status

    absent = tmp_path / "absent"
    assert read_queue_status(absent, str(uuid4()))["status"] == "UNKNOWN"
    assert not absent.exists()


def test_public_status_never_carries_raw_reason_text(tmp_path):
    from production.story_queue import GENERIC_REASON, public_reason, read_queue_status

    leaking = [f"[Errno 2] No such file or directory: '{PRIVATE_PATH}'",
               f"MISSING_LOCAL_AUDIO_DEPENDENCIES: {PRIVATE_PATH}", f"Shot 2: {PRIVATE_PATH} is outside its frozen window",
               "", None]
    for reason in leaking:
        body = json.dumps(public_reason(reason), ensure_ascii=False)
        assert "secret-user" not in body and "ref-clip" not in body
    assert public_reason("anything the whitelist does not know") == {
        "reason_code": GENERIC_REASON[0], "message": GENERIC_REASON[1]}
    assert public_reason(f"MISSING_LOCAL_AUDIO_DEPENDENCIES: {PRIVATE_PATH}")["reason_code"] == "MISSING_LOCAL_AUDIO_DEPENDENCIES"
    data, operation, _ = _blocked_data_root(tmp_path, f"[Errno 2] No such file or directory: '{PRIVATE_PATH}'")
    public = read_queue_status(data, operation)
    assert "secret-user" not in json.dumps(public, ensure_ascii=False)
    assert public["status"] == "BLOCKED" and public["reason_code"] == "UNRECOGNIZED"
    assert PRIVATE_PATH in read_status(data, operation)["reason"]  # the receipt and local diagnostics keep the original
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db, db:
        detail = json.loads(db.execute("SELECT detail FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()[0])
        db.execute("UPDATE story_queue_works_v1 SET batch_id=?, detail=? WHERE id=?",
                   (PRIVATE_PATH, json.dumps(detail | {"operation_ids": [PRIVATE_PATH, operation]}, ensure_ascii=False),
                    operation))
    sanitized = read_queue_status(data, operation)
    assert sanitized["summary"] == {"episode_id": read_status(data, operation)["episode_id"],
                                    "operation_ids": [operation]}
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db, db:
        req = json.loads(db.execute("SELECT request FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()[0])
        db.execute("UPDATE story_queue_works_v1 SET request=? WHERE id=?",
                   (json.dumps(req | {"episode_id": PRIVATE_PATH}, ensure_ascii=False), operation))
    assert "episode_id" not in read_queue_status(data, operation)["summary"]
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db, db:
        db.execute("UPDATE story_queue_works_v1 SET request=? WHERE id=?",
                   (json.dumps(req | {"episode_id": "EP001"}, ensure_ascii=False), operation))
    assert read_queue_status(data, operation)["summary"]["episode_id"] == "EP001"


def test_studio_status_http_and_screen_hide_private_path(tmp_path):
    from threading import Thread
    from urllib.request import urlopen
    from playwright.sync_api import expect, sync_playwright
    from studio import StudioServer

    data, operation, _ = _blocked_data_root(tmp_path, f"[Errno 2] No such file or directory: '{PRIVATE_PATH}'")
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db, db:
        req = json.loads(db.execute("SELECT request FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()[0])
        detail = json.loads(db.execute("SELECT detail FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()[0])
        db.execute("UPDATE story_queue_works_v1 SET batch_id=?, request=?, detail=? WHERE id=?",
                   (PRIVATE_PATH, json.dumps(req | {"episode_id": PRIVATE_PATH}, ensure_ascii=False),
                    json.dumps(detail | {"operation_ids": [PRIVATE_PATH]}, ensure_ascii=False), operation))
    with StudioServer(0, Receipts.open(data), api_only=False) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"{server.origin}/api/story-queue/status?operation={operation}", timeout=10) as reply:
                raw = reply.read().decode("utf-8")
            assert "secret-user" not in raw and "ref-clip" not in raw and "No such file" not in raw
            assert json.loads(raw)["summary"] == {}
            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page()
                page.goto(f"{server.origin}/?queue={operation}")
                expect(page.locator("#queue-status-state")).to_have_text("BLOCKED")
                expect(page.locator("#queue-status")).to_contain_text("原因未列入公開清單")
                assert "secret-user" not in page.locator("#queue-status").inner_text()
        finally:
            server.shutdown()
            thread.join(timeout=10)


def _preflight_server(tmp_path, monkeypatch, *, with_manifest=True):
    from production import preflight, queue_voice
    from studio import StudioServer

    data = tmp_path / "data"
    episode, manifest, profile = make_work(tmp_path / "source")
    if with_manifest:
        (episode / "ls5").mkdir(exist_ok=True)
        (episode / "ls5" / "queue.json").write_bytes(manifest.read_bytes())
    monkeypatch.setattr(queue_voice, "runtime", lambda: None)
    calls = []
    real = preflight.check_admission
    monkeypatch.setattr(preflight, "check_admission", lambda *args: calls.append(args) or real(*args))
    server = StudioServer(0, Receipts.open(data), api_only=True)
    server.preflight = preflight.Preflight([(episode, profile)])
    return server, data, episode, manifest, profile, calls


def _preflight_get(server, query, root=None):
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    headers = {"X-LS5-Data-Root": root} if root else {}
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(Request(f"{server.origin}/api/story-queue/preflight{query}", headers=headers), timeout=60) as reply:
            return reply.status, json.load(reply)
    except HTTPError as error:
        return error.code, json.load(error)
    finally:
        server.shutdown()
        thread.join(timeout=10)


def test_studio_preflight_reuses_check_admission_without_side_effects(tmp_path, monkeypatch):
    import socket
    import subprocess

    server, data, episode, manifest, profile, calls = _preflight_server(tmp_path, monkeypatch)
    with server:
        def refuse(*args, **kwargs):
            raise AssertionError("preflight must not start processes or call out")

        connect = socket.socket.connect

        def local_only(sock, address):
            if address[0] != "127.0.0.1":
                refuse()
            return connect(sock, address)

        monkeypatch.setattr(socket.socket, "connect", local_only)
        monkeypatch.setattr(subprocess, "Popen", refuse)
        key = server.preflight.listing()[0]["binding"]
        before = (data / "receipts.sqlite3").read_bytes()
        status, first = _preflight_get(server, f"?binding={key}", server.data_root_sha256)
        assert status == 200 and first["status"] == "READY_TO_ADMIT" and first["rechecked"] is True
        assert [item["status"] for item in first["stages"]] == ["PASS"] * len(first["stages"])
        assert calls and calls[0][1] == episode.absolute() and "workspace" not in first
        operation = first["operation_id"]
        status, again = _preflight_get(server, f"?operation={operation}")
        assert status == 200 and again["operation_id"] == operation and again["binding"] == key
        assert (data / "receipts.sqlite3").read_bytes() == before
    with closing(sqlite3.connect(data / "receipts.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM node_dispatch_v1").fetchone()[0] == 0
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        assert "story_queue_works_v1" not in tables or db.execute("SELECT COUNT(*) FROM story_queue_works_v1").fetchone()[0] == 0


def test_studio_preflight_shows_already_admitted_blocked_and_rejections(tmp_path, monkeypatch):
    server, data, episode, manifest, profile, calls = _preflight_server(tmp_path, monkeypatch)
    with server:
        key = server.preflight.listing()[0]["binding"]
        operation = open_runs(data).queue.admit(episode, episode / "ls5" / "queue.json", profile)["operation_id"]
        status, admitted = _preflight_get(server, f"?binding={key}")
        assert status == 200 and admitted["status"] == "ALREADY_ADMITTED" and admitted["operation_id"] == operation
        assert admitted["queue_status"] == "WAITING_FOR_START"
        assert _preflight_get(server, f"?binding={key}", "0" * 64)[1]["reason"] == "DATA_ROOT_MISMATCH"
        assert _preflight_get(server, f"?binding={'0' * 16}")[0] == 404
        assert _preflight_get(server, f"?operation={uuid4()}")[0] == 404
        assert _preflight_get(server, "?binding=../../etc")[0] == 422
        assert _preflight_get(server, f"?path={episode}")[0] == 422
        (episode / "ls5" / "queue.json").unlink()
        status, blocked = _preflight_get(server, f"?binding={key}")
        assert status == 200 and blocked["status"] == "BLOCKED" and "operation_id" not in blocked
        assert any(item["status"] == "BLOCKED" and item["reason"] for item in blocked["stages"])


def test_studio_preflight_http_hides_private_paths_and_deep_links(tmp_path, monkeypatch):
    from threading import Thread
    from urllib.request import urlopen
    from playwright.sync_api import expect, sync_playwright
    from production import preflight, queue_voice
    from studio import StudioServer

    secret_root = tmp_path / "secret-user" / "private-box"
    data = tmp_path / "data"
    episode, manifest, profile = make_work(secret_root)
    (episode / "ls5").mkdir(exist_ok=True)
    (episode / "ls5" / "queue.json").write_bytes(manifest.read_bytes())
    monkeypatch.setattr(queue_voice, "runtime", lambda: None)

    assert preflight.public_stage({"stage": "未知階段", "status": "BLOCKED", "reason": PRIVATE_PATH}) == {
        "stage": "未知階段", "status": "BLOCKED",
        "reason_code": preflight.GENERIC_STAGE_REASON[0], "reason": preflight.GENERIC_STAGE_REASON[1]}

    with StudioServer(0, Receipts.open(data), api_only=False) as server:
        server.preflight = preflight.Preflight([(episode, profile)])
        key = server.preflight.listing()[0]["binding"]
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"{server.origin}/api/story-queue/preflight?binding={key}", timeout=30) as reply:
                ready = json.loads(reply.read().decode("utf-8"))
            operation = ready["operation_id"]
            assert ready["rechecked"] is True and "workspace" not in ready

            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page()
                page.goto(f"{server.origin}/?preflight_operation={operation}")
                expect(page.locator("#preflight-state")).to_have_text("可採用")
                expect(page.locator("#preflight-summary")).to_contain_text(operation)
                expect(page.locator("#preflight-summary")).to_contain_text(episode.name)
                expect(page.locator("#preflight-summary")).to_contain_text("重新檢查（非歷史結果）")

            (episode / "ls5" / "queue.json").unlink()
            with urlopen(f"{server.origin}/api/story-queue/preflight?binding={key}", timeout=30) as reply:
                raw = reply.read().decode("utf-8")
            blocked = json.loads(raw)
            assert "secret-user" not in raw and "private-box" not in raw and "找不到採用清單" not in raw
            assert "workspace" not in blocked and "operation_id" not in blocked and blocked["status"] == "BLOCKED"
            manifest_stage = next(item for item in blocked["stages"] if item["stage"] == "採用清單與台詞")
            assert manifest_stage["status"] == "BLOCKED"
            assert manifest_stage["reason_code"] == "MISSING_OR_INVALID_MANIFEST"
            assert "ls5/queue.json" in manifest_stage["reason"]
        finally:
            server.shutdown()
            thread.join(timeout=10)
