"""Regression tests for the P0 core-reliability fixes D01, D02, D03 and D04."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

import gpu_guard
import host_admission
from production import comfy_local_exec
from production.auto_producer import (
    AutoStageError,
    FFMPEG_DEFAULT,
    _connect,
    _update_job,
    create_job,
    get_job,
    import_queue_work,
    list_jobs,
    pause_job,
    resume_job,
    retry_job,
    run_all,
    run_job,
)
from production.issue_knowledge_base import attempt_l0_repair, run_production_preflight

STAGES = ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC")
PROMPT_ID = "prompt-1"
CLIP_HISTORY = {PROMPT_ID: {"status": {"status_str": "success"},
                            "outputs": {"9": {"images": [{"filename": "clip.mp4"}]}}}}
KF_HISTORY = {PROMPT_ID: {"status": {"status_str": "success"},
                          "outputs": {"9": {"images": [{"filename": "kf.png"}]}}}}


def _spec() -> dict:
    return {"mode": "custom_story", "title": "ReliabilityFixture",
            "shots": [{"number": 1, "ref_slots": [], "keyframe_prompt": "k", "video_prompt": "v"}]}


def _job(tmp_path: Path, title: str) -> tuple[dict, Path]:
    job = create_job(tmp_path, title, story_spec=_spec())
    return job, Path(job["workspace_dir"])


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (1440, 2560), (8, 16, 24)).save(buffer, "PNG")
    return buffer.getvalue()


def _mp4(tmp_path: Path) -> bytes:
    path = tmp_path / "fixture.mp4"
    subprocess.run([str(FFMPEG_DEFAULT), "-v", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=navy:s=576x1024:r=24:d=0.5", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)],
                   check=True, timeout=60)
    return path.read_bytes()


class _Process:
    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


def _fake_runtime(monkeypatch, history: dict, launched: list) -> None:
    def popen(cmd, **kwargs):
        launched.append(cmd)
        return _Process()

    monkeypatch.setattr(comfy_local_exec, "subprocess", SimpleNamespace(
        Popen=popen, run=subprocess.run, STDOUT=subprocess.STDOUT,
        TimeoutExpired=subprocess.TimeoutExpired, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(comfy_local_exec, "_wait_for_comfy", lambda *a, **k: None)
    monkeypatch.setattr(comfy_local_exec, "_submit_comfy_prompt", lambda *a, **k: PROMPT_ID)
    monkeypatch.setattr(comfy_local_exec, "_http_json", lambda *a, **k: history)


def _stub_executors(calls: list[str], gate: threading.Event | None = None) -> dict:
    def stage(job, data_dir):
        calls.append(job["stage"])
        if gate is not None:
            gate.wait(timeout=10)
        return {}

    return {name: stage for name in STAGES}


# --- D01: retired work/batch must never be imported again -------------------

RETIRED_WORK = "11111111-1111-4111-8111-111111111111"
RETIRED_BATCH = "22222222-2222-4222-8222-222222222222"
LIVE_WORK = "33333333-3333-4333-8333-333333333333"


def _retired_register(path: Path) -> None:
    path.write_text(json.dumps({
        "multimodal_qa_policy": {"retired_film_versions": [{
            "state": "RETIRED_NEVER_REUSE", "job_id": RETIRED_WORK,
            "sha256": "a" * 64, "media_sha256": []}]},
        "development_resume_policy": {"master_completion": {"latest_continuation": {
            "retired_queue_batch": {"state": "RETIRED_NEVER_REUSE", "batch_id": RETIRED_BATCH,
                                    "work_ids": ["44444444-4444-4444-8444-444444444444"]}}}},
    }), encoding="utf-8")


def _formal_queue(path: Path, rows: list[tuple[str, str, str, str | None]]) -> Path:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE story_queue_works_v1 (id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL, batch_id TEXT)")
        conn.executemany("INSERT INTO story_queue_works_v1 VALUES (?, ?, ?, ?)", rows)
        conn.commit()
    return path


def test_d01_retired_work_and_batch_are_refused_before_staging(tmp_path, monkeypatch):
    register = tmp_path / "register.json"
    _retired_register(register)
    monkeypatch.setattr("production.retired_film_versions.REGISTER_PATH", register)
    request = json.dumps({"title": "Retired", "shots": []})
    formal = _formal_queue(tmp_path / "formal.sqlite3", [
        (RETIRED_WORK, request, "PREPARING_AUDIO", "55555555-5555-4555-8555-555555555555"),
        ("66666666-6666-4666-8666-666666666666", request, "RELEASED", RETIRED_BATCH),
        (LIVE_WORK, request, "RELEASED", "77777777-7777-4777-8777-777777777777"),
    ])
    data_dir = tmp_path / "auto"
    for wid in (RETIRED_WORK, "66666666-6666-4666-8666-666666666666"):
        with pytest.raises(ValueError, match="retired"):
            import_queue_work(data_dir, wid, formal_db_path=formal)
        assert list_jobs(data_dir) == []
        assert not (data_dir / "jobs").exists()
    assert import_queue_work(data_dir, LIVE_WORK, formal_db_path=formal)["status"] == "QUEUED"


# --- D03: exclusive execution lease -----------------------------------------


def test_d03_claim_is_exclusive_and_live_lease_blocks_actions(tmp_path):
    job = create_job(tmp_path, "LeaseJob")
    calls: list[str] = []
    entered = threading.Event()
    release = threading.Event()

    def blocked(job_row, data_dir):
        calls.append(job_row["stage"])
        entered.set()
        release.wait(timeout=10)
        return {}

    runner = threading.Thread(
        target=lambda: run_job(tmp_path, job["job_id"], executors={name: blocked for name in STAGES}),
        daemon=True,
    )
    runner.start()
    try:
        assert entered.wait(timeout=10)
        claimed = get_job(tmp_path, job["job_id"])
        assert claimed["status"] == "RUNNING" and claimed["runner_token"] and claimed["lease_until"]
        # A2: pause is cooperative (recorded, not a lease error); resume/retry still
        # conflict with the live lease while the runner owns it.
        for action in (resume_job, retry_job):
            with pytest.raises(AutoStageError, match="lease"):
                action(tmp_path, job["job_id"])
        second = run_job(tmp_path, job["job_id"])
        assert second["status"] == "RUNNING"
        assert calls == ["AUDIO_PREP"]
        requested = pause_job(tmp_path, job["job_id"])
        assert requested["control"]["pending"] is True and requested["status"] == "RUNNING"
    finally:
        release.set()
        runner.join(timeout=10)
    paused = get_job(tmp_path, job["job_id"])
    assert paused["status"] == "PAUSED"
    assert paused["runner_token"] is None and paused["lease_until"] is None
    assert paused["stage"] == "SUBTITLES"  # current stage finished, next one never started


def test_d03_run_all_resumes_only_ownerless_or_expired_running(tmp_path):
    expired = create_job(tmp_path, "ExpiredJob")
    legacy = create_job(tmp_path, "LegacyJob")
    live = create_job(tmp_path, "LiveJob")
    past, future = "2000-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"
    with _connect(tmp_path) as conn:
        conn.execute("UPDATE auto_jobs_v1 SET status='RUNNING', runner_token='dead', lease_until=? WHERE job_id=?", (past, expired["job_id"]))
        conn.execute("UPDATE auto_jobs_v1 SET status='RUNNING', runner_token=NULL, lease_until=NULL WHERE job_id=?", (legacy["job_id"],))
        conn.execute("UPDATE auto_jobs_v1 SET status='RUNNING', runner_token='live', lease_until=? WHERE job_id=?", (future, live["job_id"]))
        conn.commit()
    calls: list[str] = []
    by_id = {row["job_id"]: row for row in run_all(tmp_path, executors=_stub_executors(calls))}
    assert by_id[expired["job_id"]]["status"] == "COMPLETED"
    assert by_id[legacy["job_id"]]["status"] == "COMPLETED"
    assert by_id[live["job_id"]]["status"] == "RUNNING"
    assert get_job(tmp_path, live["job_id"])["runner_token"] == "live"
    assert len(calls) == 2 * len(STAGES)


# --- D02: receipts are committed only after a validated artifact ------------

def test_d02_keyframes_record_completed_only_after_valid_png(tmp_path, monkeypatch):
    job, ws = _job(tmp_path, "KeyframesFixture")
    model_paths, prototype = tmp_path / "model-paths.yaml", tmp_path / "prototype.json"
    model_paths.write_text("", encoding="utf-8")
    prototype.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(comfy_local_exec, "EP2_FLUX_MODEL_PATHS", model_paths)
    monkeypatch.setattr(comfy_local_exec, "FLUX_PROTOTYPE", prototype)
    monkeypatch.setattr(comfy_local_exec, "keyframe_graph",
                        lambda *a, **k: {"9": {"class_type": "SaveImage", "inputs": {}}})
    downloaded = {"payload": b"not-a-png"}
    _fake_runtime(monkeypatch, KF_HISTORY, [])
    monkeypatch.setattr(comfy_local_exec, "_http_bytes", lambda *a, **k: downloaded["payload"])
    with pytest.raises(OSError):
        comfy_local_exec.ensure_keyframes(job, tmp_path)
    state = json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))
    assert state["shot-01-start"]["status"] == "UNKNOWN"
    assert not (ws / "keyframes" / "shot-01-start.png").exists()
    downloaded["payload"] = _png()
    assert comfy_local_exec.ensure_keyframes(job, tmp_path) == {"reused_keyframes": False}
    assert json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))["shot-01-start"]["status"] == "COMPLETED"
    assert comfy_local_exec._is_valid_png(ws / "keyframes" / "shot-01-start.png")


def test_d02_completed_without_artifact_blocks_and_l0_repairs(tmp_path, monkeypatch):
    job, ws = _job(tmp_path, "UnbackedJob")
    (ws / "comfy_prompts.json").write_text(
        json.dumps({"clip-01": {"prompt_id": "p1", "status": "COMPLETED"}}), encoding="utf-8")
    preflight = run_production_preflight(tmp_path, job["job_id"])
    assert preflight["ok"] is False
    assert any(b["code"] == "F-ASSET-QA" and "clip-01" in b["message"] for b in preflight["blockers"])
    with pytest.raises(AutoStageError) as exc:
        comfy_local_exec._submit_comfy_prompt(ws, 18728, "clip-01", {"1": {}})
    assert exc.value.reason_code == "COMFY_UNKNOWN"
    not_repaired = attempt_l0_repair(
        tmp_path, job["job_id"], {"repair_action": "RECONCILE_COMFY_UNKNOWN", "failure_code": "F-LOST"})
    assert not_repaired["repaired"] is False
    assert not_repaired["unbacked_completed_slots"] == ["clip-01"]
    repaired = attempt_l0_repair(
        tmp_path, job["job_id"], {"repair_action": "RECONCILE_COMPLETED_ARTIFACT", "failure_code": "F-LOST"})
    assert repaired["repaired"] is True and repaired["cleared_slots"] == ["clip-01"]
    assert run_production_preflight(tmp_path, job["job_id"])["ok"] is True
    monkeypatch.setattr(comfy_local_exec, "_http_json", lambda *a, **k: {"prompt_id": "p2"})
    assert comfy_local_exec._submit_comfy_prompt(ws, 18728, "clip-01", {"1": {}}) == "p2"


# --- D04: auto stages share the machine-wide GPU admission lease ------------

class _FakeGuard:
    instances: list["_FakeGuard"] = []
    claim = "CLAIMED"
    requested = None
    parent = None

    def __init__(self, db_uri, host=None):
        self.releases: list[str] = []
        type(self).instances.append(self)

    def connect(self):
        return sqlite3.connect(":memory:")

    def reserve(self, db, operation_id, provider_job_id, requested_mib, timeout_seconds, *, parent=None):
        type(self).requested, type(self).parent = requested_mib, parent
        return type(self).claim

    def resolve_terminal(self, operation_id, provider_job_id, outcome):
        self.releases.append(outcome)
        return True


def _enable_admission(monkeypatch, claim: str = "CLAIMED") -> None:
    monkeypatch.setenv("LS5_HOST_ADMISSION", "1")
    monkeypatch.setattr(host_admission, "configured_host",
                        lambda **kwargs: SimpleNamespace(wait_for_telemetry=lambda: None))
    monkeypatch.setattr(gpu_guard, "GPUResourceGuard", _FakeGuard)
    _FakeGuard.claim = claim
    _FakeGuard.instances.clear()


def _clips_fixture(tmp_path, monkeypatch) -> tuple[dict, Path, dict, list]:
    job, ws = _job(tmp_path, "ClipsFixture")
    monkeypatch.setattr(comfy_local_exec, "H3_SESSION", tmp_path / "h3")
    monkeypatch.setattr("comfy_h3.fasth3_ref2va_graph", lambda *a, **k: {})
    (ws / "keyframes" / "shot-01-start.png").write_bytes(b"kf")
    (ws / "inputs" / "timeline.json").write_text(json.dumps({"shot_frames": {"1": 90}}), encoding="utf-8")
    downloaded, launched = {"payload": b"not-a-video"}, []
    _fake_runtime(monkeypatch, CLIP_HISTORY, launched)
    monkeypatch.setattr(comfy_local_exec, "_http_bytes", lambda *a, **k: downloaded["payload"])
    return job, ws, downloaded, launched


def test_d02_d04_clips_completed_after_fixture_and_lease_released(tmp_path, monkeypatch):
    job, ws, downloaded, _ = _clips_fixture(tmp_path, monkeypatch)
    _enable_admission(monkeypatch)
    with pytest.raises(RuntimeError):
        comfy_local_exec.ensure_clips(job, tmp_path)
    failed_guard = _FakeGuard.instances[-1]
    assert failed_guard.releases == ["FAILED"]
    assert _FakeGuard.requested == comfy_local_exec.ADMISSION_CLIP_MIB
    assert _FakeGuard.parent == job["job_id"]
    assert json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))["clip-01"]["status"] == "UNKNOWN"
    downloaded["payload"] = _mp4(tmp_path)
    assert comfy_local_exec.ensure_clips(job, tmp_path) == {"reused_clips": False}
    assert failed_guard.releases == ["FAILED"] and _FakeGuard.instances[-1].releases == ["COMPLETED"]
    assert json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))["clip-01"]["status"] == "COMPLETED"
    assert comfy_local_exec._valid_video(ws / "clips" / "shot-01.mp4")


@pytest.mark.parametrize("claim", ["QUIET_HOURS", "GPU_BUSY", "HOST_BUSY"])
def test_d04_gpu_admission_refusal_blocks_comfy_launch(tmp_path, monkeypatch, claim):
    job, _, _, launched = _clips_fixture(tmp_path, monkeypatch)
    _enable_admission(monkeypatch, claim)
    with pytest.raises(AutoStageError, match=claim):
        comfy_local_exec.ensure_clips(job, tmp_path)
    assert launched == []
    assert _FakeGuard.instances and _FakeGuard.instances[-1].releases == []

# --- Follow-up: LEASE_HELD HTTP mapping and bounded P3 L0 consumer ----------


def _api_handler(tmp_path: Path):
    sent: list = []
    handler = SimpleNamespace(
        server=SimpleNamespace(receipts=SimpleNamespace(data_dir=tmp_path)),
        send_json=lambda status, payload: sent.append((status, payload)),
    )
    return handler, sent


def test_lease_held_actions_map_to_http_409(tmp_path, monkeypatch):
    import studio

    job = create_job(tmp_path, "LeaseHeldAction")
    with _connect(tmp_path) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET status='RUNNING', runner_token='runner', lease_until=? WHERE job_id=?",
            ("2999-01-01T00:00:00+00:00", job["job_id"]),
        )
        conn.commit()
    # A2: pause/request-pause on a live runner are cooperative (202 + pending), not 409.
    for action in ("pause", "request-pause"):
        handler, sent = _api_handler(tmp_path)
        studio.StudioHandler.auto_prod_action_request(handler, job["job_id"], action)
        assert sent and sent[0][0] == 202
        assert sent[0][1]["status"] == "RUNNING"
        assert sent[0][1]["control"]["pending"] is True
    # Resuming a live runner revokes the pending pause in place (200)...
    handler, sent = _api_handler(tmp_path)
    studio.StudioHandler.auto_prod_action_request(handler, job["job_id"], "resume")
    assert sent and sent[0][0] == 200 and sent[0][1]["control"]["revoked"] is True
    # ...but a plain resume or a retry still conflicts with the live lease (409).
    for action in ("resume", "retry"):
        handler, sent = _api_handler(tmp_path)
        studio.StudioHandler.auto_prod_action_request(handler, job["job_id"], action)
        assert sent and sent[0][0] == 409
        assert "lease" in sent[0][1]["message"].lower()
    # A cancel request is accepted (202) and makes resume an irreversible conflict.
    handler, sent = _api_handler(tmp_path)
    studio.StudioHandler.auto_prod_action_request(handler, job["job_id"], "cancel")
    assert sent and sent[0][0] == 202 and sent[0][1]["control"]["pending"] is True
    handler, sent = _api_handler(tmp_path)
    studio.StudioHandler.auto_prod_action_request(handler, job["job_id"], "resume")
    assert sent and sent[0][0] == 409 and sent[0][1]["code"] == "STATE_CONFLICT"

    def boom(*args, **kwargs):
        raise AutoStageError("COMFY_TIMEOUT", "boom")

    monkeypatch.setattr(studio, "auto_pause_job", boom)
    handler, sent = _api_handler(tmp_path)
    with pytest.raises(AutoStageError):
        studio.StudioHandler.auto_prod_action_request(handler, job["job_id"], "pause")
    assert sent == []


def test_p3_clears_unbacked_completed_slots_once(tmp_path, monkeypatch):
    import production.managed_scheduler as ms

    tz8 = timezone(timedelta(hours=8))
    day = datetime(2026, 11, 25, 10, 0, tzinfo=tz8)
    ms.save_schedule_config(tmp_path, {"autonomous_enabled": True, "gemini_auto_script_enabled": False})
    job = create_job(tmp_path, "UnbackedFailed")
    _update_job(tmp_path, job["job_id"], status="FAILED", stage="CLIPS", retries=0, failure_code="F-LOST")
    calls, incidents = [], []
    state = {"recheck": False}

    def fake_repair(data_dir, job_id, incident, *, comfy_output_dir=None):
        action = incident["repair_action"]
        calls.append(action)
        if action == "RECONCILE_COMFY_UNKNOWN":
            if state["recheck"]:
                return {"repaired": True, "detail": "No UNKNOWN prompt slots"}
            return {"repaired": False, "unbacked_completed_slots": ["clip-01"]}
        return {"repaired": True, "cleared_slots": ["clip-01"]}

    monkeypatch.setattr(ms, "attempt_l0_repair", fake_repair)
    monkeypatch.setattr(ms, "record_incident", lambda data_dir, **kw: incidents.append(kw))
    first = ms.decide_next_action(tmp_path, now_dt=day)
    assert calls == ["RECONCILE_COMFY_UNKNOWN", "RECONCILE_COMPLETED_ARTIFACT"]
    assert "P3_SELF_HEAL" not in first["decision"]
    assert len(incidents) == 1 and incidents[0]["repair_action"] == "RECONCILE_COMPLETED_ARTIFACT"
    assert incidents[0]["failure_code"] == "F-ASSET-QA"
    state["recheck"] = True
    second = ms.decide_next_action(tmp_path, now_dt=day)
    assert second["decision"] == "P3_SELF_HEAL_READY"
    assert calls == [
        "RECONCILE_COMFY_UNKNOWN",
        "RECONCILE_COMPLETED_ARTIFACT",
        "RECONCILE_COMFY_UNKNOWN",
    ]
    assert len(incidents) == 1  # one L0 attempt, no dual retry
    calls.clear()
    night = ms.decide_next_action(tmp_path, now_dt=datetime(2026, 11, 25, 23, 0, tzinfo=tz8))
    assert night["decision"] == "HOLD_FOR_HIBERNATE" and calls == []


def test_p3_skips_l0_when_completed_artifacts_valid(tmp_path, monkeypatch):
    import production.managed_scheduler as ms

    data_dir = tmp_path / "valid"
    ms.save_schedule_config(data_dir, {"autonomous_enabled": True, "gemini_auto_script_enabled": False})
    job = create_job(data_dir, "ValidArtifactFailed")
    _update_job(data_dir, job["job_id"], status="FAILED", stage="CLIPS", retries=0, failure_code="F-LOST")
    calls: list = []

    def repaired(data_dir_arg, job_id, incident, *, comfy_output_dir=None):
        calls.append(incident["repair_action"])
        return {"repaired": True, "detail": "No UNKNOWN prompt slots"}

    monkeypatch.setattr(ms, "attempt_l0_repair", repaired)
    monkeypatch.setattr(ms, "record_incident", lambda *a, **k: pytest.fail("no incident expected"))
    decision = ms.decide_next_action(data_dir, now_dt=datetime(2026, 11, 25, 10, 0, tzinfo=timezone(timedelta(hours=8))))
    assert decision["decision"] == "P3_SELF_HEAL_READY"
    assert calls == ["RECONCILE_COMFY_UNKNOWN"]

# --- Follow-up: schema migration, stalled-runner recovery, import crash window ---


def test_schema_migration_is_idempotent_and_thread_safe(tmp_path):
    """A DB that already has the additive columns, and concurrent first opens, must not
    raise duplicate column / database is locked (Studio opens the job DB from several
    threads at startup)."""
    from production import auto_producer as ap

    with _connect(tmp_path) as conn:
        paid = [row[1] for row in conn.execute("PRAGMA table_info(paid_receipts_v1)")]
        jobs = [row[1] for row in conn.execute("PRAGMA table_info(auto_jobs_v1)")]
    assert paid.count("status") == 1 and paid.count("request_sha256") == 1
    assert jobs.count("job_revision") == 1 and jobs.count("control_json") == 1
    # Re-opening a DB whose columns already exist stays a no-op.
    _connect(tmp_path).close()

    errors: list[str] = []
    race_dir = tmp_path / "race"
    barrier = threading.Barrier(8)

    def open_db() -> None:
        try:
            barrier.wait(timeout=10)
            ap._connect(race_dir).close()
        except BaseException as exc:  # noqa: BLE001 - the assertion reports it
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=open_db) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == []
    assert len(ap.list_jobs(race_dir)) == 0


def test_expired_lease_run_reclaims_and_live_lease_still_conflicts(tmp_path, monkeypatch):
    import studio

    def handler():
        sent: list = []
        obj = SimpleNamespace(
            server=SimpleNamespace(receipts=SimpleNamespace(data_dir=tmp_path),
                                  _auto_prod_lock=threading.Lock(), _auto_prod_active=set()),
            send_json=lambda status, payload: sent.append((status, payload)),
        )
        return obj, sent

    expired = create_job(tmp_path, "ExpiredRunner")
    live = create_job(tmp_path, "LiveRunner")
    with _connect(tmp_path) as conn:
        conn.execute("UPDATE auto_jobs_v1 SET status='RUNNING', runner_token='dead', lease_until=? WHERE job_id=?",
                     ("2000-01-01T00:00:00+00:00", expired["job_id"]))
        conn.execute("UPDATE auto_jobs_v1 SET status='RUNNING', runner_token='live', lease_until=? WHERE job_id=?",
                     ("2999-01-01T00:00:00+00:00", live["job_id"]))
        conn.commit()

    # An explicit run/reclaim resumes the crashed RUNNING job from its persisted stage.
    calls: list[str] = []
    result = run_job(tmp_path, expired["job_id"], executors=_stub_executors(calls), allow_resume_running=True)
    assert result["status"] == "COMPLETED"
    assert calls == list(STAGES)

    # A live lease is still a 409 and never starts a duplicate runner.
    obj, sent = handler()
    started: list = []
    monkeypatch.setattr(studio, "auto_run_job", lambda *args, **kwargs: started.append(kwargs))

    def run_target(**kwargs):
        target = kwargs.get("target")
        return SimpleNamespace(start=lambda: target() if target else None)

    monkeypatch.setattr(studio.threading, "Thread", run_target)
    studio.StudioHandler.auto_prod_action_request(obj, live["job_id"], "run")
    assert sent and sent[0][0] == 409 and sent[0][1]["code"] == "LEASE_HELD"
    assert started == []
    # The duplicate-runner guard also answers 409 before any thread starts.
    obj, sent = handler()
    obj.server._auto_prod_active.add(expired["job_id"])
    studio.StudioHandler.auto_prod_action_request(obj, expired["job_id"], "run")
    assert sent and sent[0][0] == 409

    # The expired-lease job (now completed) is dispatched with the reclaim flag.
    obj, sent = handler()
    studio.StudioHandler.auto_prod_action_request(obj, expired["job_id"], "run")
    assert sent and sent[0][0] == 202
    assert started and started[0]["allow_resume_running"] is True


def test_import_after_crash_window_yields_one_job(tmp_path, monkeypatch):
    """A crash between the STAGING insert and the old second transaction used to leave
    a row without its sha, so a retry created a second job. The dedup identity now
    travels in the same INSERT."""
    register = tmp_path / "register.json"
    _retired_register(register)
    monkeypatch.setattr("production.retired_film_versions.REGISTER_PATH", register)
    request = json.dumps({"title": "CrashWindow", "shots": []})
    formal = _formal_queue(tmp_path / "formal.sqlite3", [
        (LIVE_WORK, request, "RELEASED", "88888888-8888-4888-8888-888888888888"),
    ])
    data_dir = tmp_path / "auto"

    import production.auto_producer as ap

    real_create = ap.create_job
    first = {"pending": True}

    def crash_after_insert(*args, **kwargs):
        job = real_create(*args, **kwargs)
        if first["pending"]:
            first["pending"] = False
            raise RuntimeError("simulated crash between INSERT and sha write")
        return job

    monkeypatch.setattr(ap, "create_job", crash_after_insert)
    with pytest.raises(RuntimeError):
        ap.import_queue_work(data_dir, LIVE_WORK, formal_db_path=formal)
    rows = ap.list_jobs(data_dir)
    assert len(rows) == 1
    assert rows[0]["source_request_sha256"] == __import__("hashlib").sha256(request.encode("utf-8")).hexdigest()

    again = ap.import_queue_work(data_dir, LIVE_WORK, formal_db_path=formal)
    assert again["job_id"] == rows[0]["job_id"]
    assert len(ap.list_jobs(data_dir)) == 1


def test_lease_live_helper_matches_worker_semantics():
    from production.auto_producer import lease_live

    assert lease_live("2999-01-01T00:00:00+00:00") is True
    assert lease_live("2000-01-01T00:00:00+00:00") is False
    assert lease_live(None) is False
    assert lease_live("not-a-timestamp") is False
