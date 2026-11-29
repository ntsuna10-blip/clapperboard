"""A2 safe stage-boundary pause/cancel and A3 locked-artifact conflict continuation.

The control-plane tests drive the real engine (auto_jobs_v1 additive JSON only): a
live runner records a cooperative request, finishes the current stage, persists its
artifacts, releases the lease at the next stage boundary and reports PAUSED/CANCELLED.
No new table is introduced and a stale runner cannot overwrite a newer human decision.
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import threading
import urllib.error
import urllib.request

import pytest

from production.auto_producer import (
    STAGES,
    ArtifactConflict,
    AutoStageError,
    _ArtifactFence,
    _claim_job,
    _connect,
    _honor_control,
    _update_job,
    artifact_action,
    cancel_job,
    create_job,
    get_job,
    list_artifacts,
    pause_job,
    resume_job,
    retry_job,
    run_job,
)
from receipts import Receipts
from studio import StudioServer

WORK_STAGES = tuple(name for name in STAGES if name not in ("INIT", "DONE"))


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _expire_lease(tmp_path: Path, job_id: str) -> None:
    with _connect(tmp_path) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET lease_until='2000-01-01T00:00:00+00:00' WHERE job_id=?",
            (job_id,),
        )
        conn.commit()


def _blocked_executors(block_on: str):
    """Stage executors that record calls and block inside one stage until released."""
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def make(stage: str):
        def run(_job, _data):
            calls.append(stage)
            if stage == block_on:
                started.set()
                if not release.wait(10):
                    raise AssertionError("blocked stage was never released")
            return {}
        return run

    return {name: make(name) for name in WORK_STAGES}, started, release, calls


def _threaded_run(tmp_path: Path, job_id: str, executors):
    results: list[dict] = []
    errors: list[BaseException] = []

    def target() -> None:
        try:
            results.append(run_job(tmp_path, job_id, executors=executors))
        except BaseException as exc:  # surfaced by the assertions below
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, results, errors


def test_running_job_pause_request_pauses_after_current_stage(tmp_path):
    job = create_job(tmp_path, "PauseRunning", topic="t")
    executors, started, release, calls = _blocked_executors("KEYFRAMES")
    thread, results, errors = _threaded_run(tmp_path, job["job_id"], executors)
    assert started.wait(10)

    requested = pause_job(tmp_path, job["job_id"])
    assert errors == []
    # The normal request path records the request; it is never a 409/LEASE_HELD.
    assert requested["status"] == "RUNNING"
    assert requested["control"]["applied"] is False
    assert requested["control"]["pending"] is True
    assert requested["control"]["pause_requested"]["at"]
    assert get_job(tmp_path, job["job_id"])["control"]["pause_requested"] is not None

    release.set()
    thread.join(15)
    assert not thread.is_alive() and errors == []
    paused = results[0]
    assert paused["status"] == "PAUSED"
    assert paused["stage"] == "CLIPS"  # persisted next stage, resume continues from here
    assert calls == ["AUDIO_PREP", "SUBTITLES", "KEYFRAMES"]  # current stage finished, no more
    assert paused["runner_token"] is None and paused["lease_until"] is None
    assert paused["control"]["pause_requested"] is None
    assert paused["control"]["last_transition"]["to"] == "PAUSED"
    assert paused["control"]["last_transition"]["boundary"] == "stage_boundary"
    assert not (tmp_path / "auto_production_gpu.lock").exists()  # GPU/queue resources clean

    # Repeating the request is idempotent and does not disturb the paused row.
    repeated = pause_job(tmp_path, job["job_id"])
    assert repeated["status"] == "PAUSED"
    assert repeated["control"]["applied"] is True and repeated["control"]["idempotent"] is True

    # Resume continues from the persisted stage and never re-runs finished stages.
    resumed = resume_job(tmp_path, job["job_id"])
    assert resumed["status"] == "QUEUED" and resumed["stage"] == "CLIPS"
    later_calls: list[str] = []
    done = run_job(tmp_path, job["job_id"],
                   executors={name: (lambda _j, _d, name=name: later_calls.append(name) or {})
                              for name in WORK_STAGES})
    assert done["status"] == "COMPLETED" and done["stage"] == "DONE"
    assert later_calls == ["CLIPS", "ASSEMBLE", "QC"]


def test_only_the_addressed_job_stops_and_other_jobs_complete(tmp_path):
    paused_job = create_job(tmp_path, "PauseOne", topic="t")
    other_job = create_job(tmp_path, "KeepRunning", topic="t")
    executors, started, release, calls = _blocked_executors("AUDIO_PREP")
    thread, results, errors = _threaded_run(tmp_path, paused_job["job_id"], executors)
    assert started.wait(10)
    pause_job(tmp_path, paused_job["job_id"])

    other_calls: list[str] = []
    other = run_job(tmp_path, other_job["job_id"],
                    executors={name: (lambda _j, _d, name=name: other_calls.append(name) or {})
                               for name in WORK_STAGES})
    assert other["status"] == "COMPLETED" and other_calls == list(WORK_STAGES)

    release.set()
    thread.join(15)
    assert not thread.is_alive() and errors == []
    assert results[0]["status"] == "PAUSED"
    assert calls == ["AUDIO_PREP"]
    assert get_job(tmp_path, other_job["job_id"])["status"] == "COMPLETED"


def test_request_after_last_work_stage_lets_completion_win(tmp_path):
    job = create_job(tmp_path, "LatePause", topic="t")
    executors, started, release, calls = _blocked_executors("QC")
    thread, results, errors = _threaded_run(tmp_path, job["job_id"], executors)
    assert started.wait(10)

    requested = pause_job(tmp_path, job["job_id"])
    assert requested["control"]["pending"] is True

    release.set()
    thread.join(15)
    assert not thread.is_alive() and errors == []
    completed = results[0]
    # The last work stage already ran: completing is honest, the late request is acked.
    assert completed["status"] == "COMPLETED" and completed["stage"] == "DONE"
    assert calls == ["AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"]
    assert completed["control"]["pause_requested"] is None
    assert completed["control"]["last_transition"]["reason"] == "job_work_complete"
    assert get_job(tmp_path, job["job_id"])["control"]["pause_requested"] is None


def test_running_job_cancel_stops_remaining_stages_and_keeps_adopted_artifacts(tmp_path):
    job = create_job(tmp_path, "CancelRunning", topic="t")
    ws = Path(job["workspace_dir"])
    clip = ws / "clips" / "shot-01.mp4"
    clip.write_bytes(b"adopted-clip")
    digest = _digest(b"adopted-clip")
    _update_job(tmp_path, job["job_id"], artifacts={"clips": [
        {"shot": 1, "mp4": str(clip), "sha256": digest},
    ]})
    artifact_action(tmp_path, job["job_id"], action="adopt",
                    artifact_id="CLIPS:shot-01", expected_revision=0)
    adopted_sha = next(item for item in list_artifacts(tmp_path, job["job_id"])["artifacts"]
                       if item["artifact_id"] == "CLIPS:shot-01")["adopted_sha256"]

    executors, started, release, calls = _blocked_executors("CLIPS")
    thread, results, errors = _threaded_run(tmp_path, job["job_id"], executors)
    assert started.wait(10)

    requested = cancel_job(tmp_path, job["job_id"], reason="human stop")
    assert requested["status"] == "RUNNING" and requested["control"]["pending"] is True
    assert requested["control"]["cancel_requested"]["reason"] == "human stop"

    release.set()
    thread.join(15)
    assert not thread.is_alive() and errors == []
    cancelled = results[0]
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["stage"] == "ASSEMBLE"  # remaining stages never started
    assert calls == ["AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS"]
    assert cancelled["runner_token"] is None and cancelled["lease_until"] is None
    assert cancelled["control"]["cancel_requested"] is None
    assert cancelled["control"]["last_transition"]["to"] == "CANCELLED"

    # Adopted artifact and its revision/sha survive cancellation untouched.
    assert clip.read_bytes() == b"adopted-clip"
    item = next(item for item in list_artifacts(tmp_path, job["job_id"])["artifacts"]
                if item["artifact_id"] == "CLIPS:shot-01")
    assert item["adopted"] is True and item["sha256"] == digest
    assert item["adopted_sha256"] == adopted_sha
    assert not (ws / "candidates").exists()

    # A cancelled job is never executed again by run_job, and cancel repeats idempotently.
    assert run_job(tmp_path, job["job_id"], executors={})["status"] == "CANCELLED"
    repeated = cancel_job(tmp_path, job["job_id"])
    assert repeated["status"] == "CANCELLED"
    assert repeated["control"]["applied"] is True and repeated["control"]["idempotent"] is True
    assert clip.read_bytes() == b"adopted-clip"

    # An explicit retry re-queues and clears the cancel flag so the runner may continue.
    retried = retry_job(tmp_path, job["job_id"])
    assert retried["status"] == "QUEUED"
    assert retried["control"]["cancel_requested"] is None
    assert get_job(tmp_path, job["job_id"])["stage"] == "ASSEMBLE"


def test_queued_pause_resume_retry_keep_legacy_behaviour(tmp_path):
    job = create_job(tmp_path, "QueuedControl", topic="t")
    job_id = job["job_id"]

    paused = pause_job(tmp_path, job_id)
    assert paused["status"] == "PAUSED"
    assert paused["control"]["applied"] is True and paused["control"]["pending"] is False
    assert paused["control"]["last_transition"] == {
        "from": "QUEUED", "to": "PAUSED", "at": paused["control"]["last_transition"]["at"],
        "stage": "INIT", "by": "human", "reason": "pause_requested",
    }
    assert get_job(tmp_path, job_id)["control"]["pause_requested"] is None

    resumed = resume_job(tmp_path, job_id)
    assert resumed["status"] == "QUEUED"
    assert resumed["control"]["applied"] is True

    retried = retry_job(tmp_path, job_id)
    assert retried["status"] == "QUEUED" and retried["retries"] == 0

    cancelled = cancel_job(tmp_path, job_id)
    assert cancelled["status"] == "CANCELLED" and cancelled["control"]["applied"] is True
    assert run_job(tmp_path, job_id)["status"] == "CANCELLED"

    with pytest.raises(AutoStageError) as conflict:
        pause_job(tmp_path, job_id)
    assert conflict.value.reason_code == "STATE_CONFLICT"
    with pytest.raises(AutoStageError) as conflict:
        resume_job(tmp_path, job_id)
    assert conflict.value.reason_code == "STATE_CONFLICT"

    retried = retry_job(tmp_path, job_id)
    assert retried["status"] == "QUEUED"
    assert retried["control"]["cancel_requested"] is None
    with pytest.raises(KeyError):
        cancel_job(tmp_path, "00000000-0000-0000-0000-000000000000")


def test_cancel_dominates_pause_and_stale_runner_cannot_overwrite_decision(tmp_path):
    job = create_job(tmp_path, "StaleControl", topic="t")
    job_id = job["job_id"]
    token_a = _claim_job(tmp_path, job_id, allow_resume_running=False)
    assert token_a
    job_a = get_job(tmp_path, job_id)
    revision_a = int(job_a["job_revision"])
    fence_a = _ArtifactFence(tmp_path, job_id, token_a, revision_a)

    # Both requests can be recorded; cancel is the stronger decision.
    first = pause_job(tmp_path, job_id)
    assert first["control"]["pending"] is True
    stale_control = get_job(tmp_path, job_id)["control"]  # runner A's pre-decision snapshot
    control_revision_after_pause = stale_control["revision"]
    repeated = pause_job(tmp_path, job_id)
    assert repeated["control"]["idempotent"] is True
    assert get_job(tmp_path, job_id)["control"]["revision"] == control_revision_after_pause
    assert cancel_job(tmp_path, job_id)["control"]["pending"] is True
    with pytest.raises(AutoStageError) as conflict:
        resume_job(tmp_path, job_id)  # a pending cancel is irreversible
    assert conflict.value.reason_code == "STATE_CONFLICT"

    # Runner A loses the lease; runner B claims and honours the recorded decision.
    _expire_lease(tmp_path, job_id)
    token_b = _claim_job(tmp_path, job_id, allow_resume_running=True)
    assert token_b and token_b != token_a
    job_b = get_job(tmp_path, job_id)
    fence_b = _ArtifactFence(tmp_path, job_id, token_b, int(job_b["job_revision"]))
    decided = _honor_control(tmp_path, job_id, token_b, fence_b, "CLIPS", job_b["control"])
    assert decided is not None and decided["status"] == "CANCELLED"
    assert decided["stage"] == "CLIPS"
    assert decided["control"]["pause_requested"] is None
    assert decided["control"]["cancel_requested"] is None

    # The stale runner cannot re-open or overwrite the decision: both CAS predicates fail.
    with pytest.raises(ArtifactConflict):
        _update_job(tmp_path, job_id, token=token_a, expected_revision=revision_a, status="RUNNING")
    with pytest.raises(ArtifactConflict):
        _honor_control(tmp_path, job_id, token_a, fence_a, "CLIPS", stale_control)
    current = get_job(tmp_path, job_id)
    assert current["status"] == "CANCELLED" and current["runner_token"] is None


def _http_json(server: StudioServer, path: str, method: str,
               payload: dict | None = None) -> tuple[int, dict]:
    data = b"" if method != "GET" else None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if method != "GET":
        headers["Origin"] = server.origin
    request = urllib.request.Request(f"{server.origin}{path}", data=data,
                                     headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8") or "{}")


def test_studio_control_http_contract(tmp_path):
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, created = _http_json(server, "/api/auto-production/jobs", "POST",
                                         {"title": "HttpControl", "topic": "t"})
            assert status == 200
            job_id = created["job_id"]

            # A live runner accepts the cooperative request with 202 + pending (not 409).
            assert _claim_job(tmp_path, job_id, allow_resume_running=False)
            status, requested = _http_json(
                server, f"/api/auto-production/jobs/{job_id}/request-pause", "POST", {})
            assert status == 202
            assert requested["status"] == "RUNNING"
            assert requested["control"]["applied"] is False
            assert requested["control"]["pending"] is True
            status, repeated = _http_json(
                server, f"/api/auto-production/jobs/{job_id}/pause", "POST", {})
            assert status == 202 and repeated["control"]["idempotent"] is True
            status, cancel_requested = _http_json(
                server, f"/api/auto-production/jobs/{job_id}/cancel", "POST", {})
            assert status == 202 and cancel_requested["control"]["cancel_requested"]["at"]
            status, conflict = _http_json(
                server, f"/api/auto-production/jobs/{job_id}/resume", "POST", {})
            assert status == 409 and conflict["code"] == "STATE_CONFLICT"

            # Queued jobs keep the legacy immediate behaviour with 200.
            status, second = _http_json(server, "/api/auto-production/jobs", "POST",
                                        {"title": "HttpQueued", "topic": "t"})
            assert status == 200
            second_id = second["job_id"]
            status, paused = _http_json(
                server, f"/api/auto-production/jobs/{second_id}/pause", "POST", {})
            assert status == 200 and paused["status"] == "PAUSED"
            assert paused["control"]["applied"] is True
            status, resumed = _http_json(
                server, f"/api/auto-production/jobs/{second_id}/resume", "POST", {})
            assert status == 200 and resumed["status"] == "QUEUED"
            status, cancelled = _http_json(
                server, f"/api/auto-production/jobs/{second_id}/cancel", "POST", {})
            assert status == 200 and cancelled["status"] == "CANCELLED"
            status, again = _http_json(
                server, f"/api/auto-production/jobs/{second_id}/cancel", "POST", {})
            assert status == 200 and again["control"]["idempotent"] is True
            status, terminal = _http_json(
                server, f"/api/auto-production/jobs/{second_id}/pause", "POST", {})
            assert status == 409 and terminal["code"] == "STATE_CONFLICT"
            status, missing = _http_json(
                server, "/api/auto-production/jobs/"
                        "00000000-0000-0000-0000-000000000000/cancel", "POST", {})
            assert status == 404
        finally:
            server.shutdown()
            thread.join(timeout=2)
