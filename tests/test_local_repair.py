"""Local repair (R3/G5): one invalid shot artifact is repaired without redoing accepted work.

The real acceptance run (RESULT-local-repair.md) exercises the installed NPR/Blender
plugins; these tests pin the orchestration contract with injected executors: only the
rejected shot and its downstream stages run, upstream artifacts stay byte-identical,
locks/CAS/leases are never bypassed, and an interrupted repair resumes without a second
rejection.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import pytest

from production import auto_producer
from production.auto_producer import (
    _update_job,
    artifact_action,
    create_job,
    get_job,
    list_artifacts,
)
from tools import new_work_production as nw


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _completed_job(tmp_path: Path, *, clips: dict[int, bytes] | None = None) -> tuple[dict, dict]:
    """A COMPLETED two-shot job whose accepted clips/master are recorded like a real run."""
    job = create_job(tmp_path, "LocalRepair", topic="t")
    ws = Path(job["workspace_dir"])
    (ws / "inputs" / "timeline.json").write_text(json.dumps({
        "shot_frames": {"1": 24, "2": 30}, "total_frames": 54, "cues": [],
    }), encoding="utf-8")
    payloads = clips or {1: b"clip-01-accepted", 2: b"clip-02-accepted"}
    records = []
    for shot, payload in sorted(payloads.items()):
        path = ws / "clips" / f"shot-{shot:02d}.mp4"
        path.write_bytes(payload)
        records.append({"shot": shot, "mp4": str(path), "sha256": _digest(payload)})
    master = ws / "delivery" / f"{job['job_id']}.mp4"
    master.parent.mkdir(parents=True, exist_ok=True)
    master.write_bytes(b"master-accepted")
    artifacts = {"clips": records, "output_mp4": str(master),
                 "output_sha256": _digest(b"master-accepted")}
    _update_job(tmp_path, job["job_id"], status="COMPLETED", stage="DONE",
                artifacts=artifacts, output_mp4=str(master),
                output_sha256=_digest(b"master-accepted"))
    done = get_job(tmp_path, job["job_id"])
    assert done is not None
    return done, {"ws": ws, "master": master, "artifacts": artifacts}


def _fake_executors(calls: list[str], *, corrupt_upstream: bool = False,
                    repair_bytes: bytes = b"clip-02-repaired"):
    """Stage executors that record their order and repair the quarantined clip."""

    def run_for(stage: str):
        def run(job, data_dir):
            calls.append(stage)
            ws = Path(job["workspace_dir"])
            fence = job.get("_artifact_fence")
            if stage == "CLIPS":
                if corrupt_upstream:
                    timeline = ws / "inputs" / "timeline.json"
                    timeline.write_text(json.dumps({"shot_frames": {"1": 24, "2": 30},
                                                    "total_frames": 54, "cues": [],
                                                    "tampered": True}), encoding="utf-8")
                clip = ws / "clips" / "shot-02.mp4"
                clip.write_bytes(repair_bytes)
                if fence is not None:
                    fence.record_file("CLIPS:shot-02", "CLIPS", clip, kind="clip",
                                      slot="shot-02")
                existing = [record for record in
                            (job.get("artifacts") or {}).get("clips") or []
                            if record.get("shot") != 2]
                return {"clips": [*existing, {"shot": 2, "mp4": str(clip),
                                              "sha256": _digest(repair_bytes)}]}
            if stage == "ASSEMBLE":
                master = ws / "delivery" / f"{job['job_id']}.mp4"
                master.parent.mkdir(parents=True, exist_ok=True)
                master.write_bytes(b"master-repaired")
                if fence is not None:
                    fence.record_file("ASSEMBLE:delivery", "ASSEMBLE", master,
                                      kind="delivery", slot="delivery")
                return {"output_mp4": str(master),
                        "output_sha256": _digest(b"master-repaired")}
            return {}
        return run

    return {stage: run_for(stage) for stage in
            ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC")}


def _skip_delivery_verification(monkeypatch) -> None:
    """The injected executors do not encode a real master; the live run covers that gate."""
    monkeypatch.setattr(nw.auto_producer, "verify_completed_delivery",
                        lambda data_dir, job_id: {"ok": True})


def _corrupt_clip(ws: Path, shot: int = 2) -> tuple[Path, bytes, str]:
    path = ws / "clips" / f"shot-{shot:02d}.mp4"
    payload = path.read_bytes()[:11]
    path.write_bytes(payload)
    return path, payload, _digest(payload)


def test_repair_of_a_valid_artifact_is_refused(tmp_path):
    job, seeded = _completed_job(tmp_path)
    before = get_job(tmp_path, job["job_id"])
    with pytest.raises(nw.NewWorkError) as exc:
        nw.repair_run(tmp_path, "CLIPS:shot-02")
    assert exc.value.code == "REPAIR_NOT_NEEDED"
    after = get_job(tmp_path, job["job_id"])
    assert after["job_revision"] == before["job_revision"]
    assert (seeded["ws"] / "clips" / "shot-02.mp4").read_bytes() == b"clip-02-accepted"


def test_repair_recomputes_only_the_corrupt_shot_and_downstream(tmp_path, monkeypatch):
    job, seeded = _completed_job(tmp_path)
    ws = seeded["ws"]
    _skip_delivery_verification(monkeypatch)
    accepted_shot01 = (ws / "clips" / "shot-01.mp4").read_bytes()
    timeline_before = (ws / "inputs" / "timeline.json").read_bytes()
    subtitles = ws / "inputs" / "subtitles.json"
    subtitles.write_text('{"cues": []}', encoding="utf-8")
    subtitles_before = subtitles.read_bytes()
    clip, corrupt, corrupt_sha = _corrupt_clip(ws)
    calls: list[str] = []
    result = nw.repair_run(tmp_path, "CLIPS:shot-02",
                           executors=_fake_executors(calls))

    assert result["ok"] is True
    evidence = result["evidence"]
    assert evidence["schema"] == nw.REPAIR_SCHEMA
    assert evidence["start"]["mode"] == "reject_recompute"
    assert evidence["start"]["stale_stages"] == ["CLIPS", "ASSEMBLE", "QC"]
    assert calls == ["CLIPS", "ASSEMBLE", "QC"]  # AUDIO_PREP/SUBTITLES/KEYFRAMES untouched
    assert evidence["repair"]["stages_executed"] == calls
    assert evidence["repair"]["stages_not_executed"] == [
        "AUDIO_PREP", "SUBTITLES", "KEYFRAMES"]
    assert (ws / "clips" / "shot-01.mp4").read_bytes() == accepted_shot01
    assert (ws / "inputs" / "timeline.json").read_bytes() == timeline_before
    assert subtitles.read_bytes() == subtitles_before
    assert clip.read_bytes() == b"clip-02-repaired"
    assert evidence["repair"]["repaired_sha256"] == _digest(b"clip-02-repaired")
    assert [row["sha256"] for row in evidence["repair"]["quarantine"]] == [corrupt_sha]
    quarantine = list((ws / "rejected-artifacts").glob("CLIPS-shot-02-*"))
    assert len(quarantine) == 1 and quarantine[0].read_bytes() == corrupt
    relative = Path(job["workspace_dir"]).resolve().relative_to(tmp_path.resolve()).as_posix()
    assert sorted(evidence["diff"]["content_changed"]) == sorted([
        relative + "/clips/shot-02.mp4", relative + "/delivery/" + job["job_id"] + ".mp4"])
    payload = list_artifacts(tmp_path, job["job_id"])
    item = next(entry for entry in payload["artifacts"]
                if entry["artifact_id"] == "CLIPS:shot-02")
    assert item["rejected"] is False and item["exists"] is True
    assert item["sha256"] == _digest(b"clip-02-repaired")
    final = get_job(tmp_path, job["job_id"])
    assert final["status"] == "COMPLETED" and final["stage"] == "DONE"
    assert evidence["credits"]["provider_calls"] == 0
    assert evidence["credits"]["paid_calls"] == 0
    assert evidence["credits"]["comfy_used"] is False
    assert Path(result["evidence_path"]).is_file()


def test_repair_refuses_a_human_locked_artifact(tmp_path):
    job, seeded = _completed_job(tmp_path)
    ws = seeded["ws"]
    artifact_action(tmp_path, job["job_id"], action="lock",
                    artifact_id="CLIPS:shot-02", expected_revision=0)
    clip, corrupt, corrupt_sha = _corrupt_clip(ws)
    with pytest.raises(nw.NewWorkError) as exc:
        nw.repair_run(tmp_path, "CLIPS:shot-02")
    assert exc.value.code == "REPAIR_ARTIFACT_PROTECTED"
    assert clip.read_bytes() == corrupt
    payload = list_artifacts(tmp_path, job["job_id"])
    item = next(entry for entry in payload["artifacts"]
                if entry["artifact_id"] == "CLIPS:shot-02")
    assert item["locked"] is True and item["sha256"] == _digest(b"clip-02-accepted")


def test_repair_refuses_a_live_runner_lease(tmp_path):
    job, seeded = _completed_job(tmp_path)
    lease = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat()
    with auto_producer._connect(tmp_path) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET status='RUNNING', runner_token='live', lease_until=? "
            "WHERE job_id=?", (lease, job["job_id"]))
        conn.commit()
    _corrupt_clip(seeded["ws"])
    with pytest.raises(nw.NewWorkError) as exc:
        nw.repair_run(tmp_path, "CLIPS:shot-02")
    assert exc.value.code == "REPAIR_LEASE_HELD"


def test_interrupted_repair_resumes_without_a_second_rejection(tmp_path, monkeypatch):
    job, seeded = _completed_job(tmp_path)
    ws = seeded["ws"]
    _skip_delivery_verification(monkeypatch)
    _clip, _corrupt, corrupt_sha = _corrupt_clip(ws)
    rejected = artifact_action(tmp_path, job["job_id"], action="reject",
                               artifact_id="CLIPS:shot-02", expected_revision=0)
    assert rejected["status"] == "QUEUED" and rejected["stage"] == "CLIPS"
    revision_after_reject = rejected["artifact"]["revision"]
    # A crash after the stage-boundary quarantine leaves the file missing and the
    # invalid bytes preserved in rejected-artifacts (the resume path must tolerate
    # --expect-sha256 having nothing left to compare against).
    quarantine = ws / "rejected-artifacts"
    quarantine.mkdir(parents=True, exist_ok=True)
    (quarantine / ("CLIPS-shot-02-" + corrupt_sha[:12] + ".mp4")).write_bytes(_corrupt)
    _clip.unlink()
    calls: list[str] = []
    result = nw.repair_run(tmp_path, "CLIPS:shot-02", expect_sha256=corrupt_sha,
                           executors=_fake_executors(calls))
    evidence = result["evidence"]
    assert evidence["start"]["mode"] == "resume"
    assert evidence["start"]["prior_status"] == "QUEUED"
    assert calls == ["CLIPS", "ASSEMBLE", "QC"]
    final = list_artifacts(tmp_path, job["job_id"])
    item = next(entry for entry in final["artifacts"]
                if entry["artifact_id"] == "CLIPS:shot-02")
    assert item["sha256"] == _digest(b"clip-02-repaired")
    assert item["revision"] == revision_after_reject + 1  # content replacement only
    assert [row["sha256"] for row in evidence["repair"]["quarantine"]] == [corrupt_sha]


def test_repair_fails_closed_when_an_upstream_artifact_changes(tmp_path, monkeypatch):
    job, seeded = _completed_job(tmp_path)
    _skip_delivery_verification(monkeypatch)
    _corrupt_clip(seeded["ws"])
    calls: list[str] = []
    with pytest.raises(nw.NewWorkError) as exc:
        nw.repair_run(tmp_path, "CLIPS:shot-02",
                      executors=_fake_executors(calls, corrupt_upstream=True))
    assert exc.value.code == "REPAIR_SCOPE_VIOLATION"
    assert "inputs/timeline.json" in str(exc.value)


def test_plugin_stage_request_narrows_to_the_repaired_shot(tmp_path):
    job = create_job(tmp_path, "Narrow", topic="t")
    ws = Path(job["workspace_dir"])
    (ws / "inputs" / "timeline.json").write_text(json.dumps({
        "shot_frames": {"1": 24, "2": 30, "3": 18}, "total_frames": 72, "cues": [],
    }), encoding="utf-8")
    request = auto_producer._plugin_stage_request(job, tmp_path, "CLIPS", only_shots=[2])
    assert [shot["shot"] for shot in request["shots"]] == [2]
    assert request["shots"][0]["start_frame"] == 24
    assert request["shots"][0]["end_frame"] == 54
    assert request["params"]["num_shots"] == 1
    assert request["params"]["total_frames"] == 54
    full = auto_producer._plugin_stage_request(job, tmp_path, "CLIPS")
    assert [shot["shot"] for shot in full["shots"]] == [1, 2, 3]
    assert full["params"]["total_frames"] == 72
    with pytest.raises(ValueError):
        auto_producer._plugin_stage_request(job, tmp_path, "CLIPS", only_shots=[9])
