"""P3 human artifact control: revisions, lock/adopt/reject/select and the write fence.

The tests exercise the real engine (auto_jobs_v1 additive JSON only), the focused
autonomy suite and the Studio HTTP contract. No new table is introduced and legacy
jobs without revision fields behave as revision 0 unlocked.
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

from production.auto_producer import (
    ArtifactConflict,
    _ArtifactFence,
    _claim_job,
    _connect,
    _update_job,
    artifact_action,
    create_job,
    get_job,
    list_artifacts,
    run_job,
)
from receipts import Receipts
from studio import StudioServer


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _seed_keyframe(tmp_path: Path, job: dict, content: bytes = b"original-keyframe") -> tuple[Path, str]:
    """Create shot-01 keyframe bytes and record them in the job's artifacts JSON."""
    ws = Path(job["workspace_dir"])
    path = ws / "keyframes" / "shot-01-start.png"
    path.write_bytes(content)
    _update_job(tmp_path, job["job_id"], artifacts={"keyframes": [
        {"shot": 1, "png": str(path), "sha256": _digest(content)},
    ]})
    return path, _digest(content)


def _claim_and_fence(tmp_path: Path, job_id: str) -> tuple[str, _ArtifactFence]:
    token = _claim_job(tmp_path, job_id, allow_resume_running=False)
    assert token
    job = get_job(tmp_path, job_id)
    assert job is not None
    return token, _ArtifactFence(tmp_path, job_id, token, int(job["job_revision"]))


def _expire_lease(tmp_path: Path, job_id: str) -> None:
    with _connect(tmp_path) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET lease_until='2000-01-01T00:00:00+00:00' WHERE job_id=?",
            (job_id,),
        )
        conn.commit()


def _materialize_one(fence: _ArtifactFence, stage: str, artifact_id: str, path: Path,
                     content: bytes) -> None:
    source = path.with_name(path.name + ".incoming")
    source.write_bytes(content)
    fence.materialize(stage, [{
        "artifact_id": artifact_id,
        "slot": artifact_id.split(":", 1)[1],
        "kind": "keyframe",
        "source": source,
        "destination": path,
        "sha256": _digest(content),
    }])


def _job_tables(tmp_path: Path) -> list[str]:
    with sqlite3.connect(tmp_path / "auto_production.sqlite3") as conn:
        return sorted(row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"))


def test_artifacts_default_revision_zero_unlocked_and_no_new_tables(tmp_path):
    job = create_job(tmp_path, "DefaultControl", topic="t")
    payload = list_artifacts(tmp_path, job["job_id"])

    assert payload["schema"] == "ls5-auto-artifacts/1"
    assert payload["job_revision"] == 0 and payload["stale_stages"] == []
    ids = [item["artifact_id"] for item in payload["artifacts"]]
    assert ids[0] == "AUDIO_PREP:timeline" and ids[1] == "SUBTITLES:subtitles"
    assert "KEYFRAMES:shot-01" in ids and "CLIPS:shot-01" in ids and "ASSEMBLE:delivery" in ids
    for item in payload["artifacts"]:
        assert item["revision"] == 0
        assert item["locked"] is item["adopted"] is item["rejected"] is item["selected"] is False

    # Additive columns only: no artifact/version table appears in sqlite_master.
    assert _job_tables(tmp_path) == ["auto_jobs_v1", "paid_receipts_v1"]

    with _connect(tmp_path) as conn:
        raw = conn.execute(
            "SELECT job_revision, artifact_control_json FROM auto_jobs_v1 WHERE job_id=?",
            (job["job_id"],),
        ).fetchone()
    assert int(raw["job_revision"]) == 0 and raw["artifact_control_json"] == "{}"

    with pytest.raises(KeyError):
        list_artifacts(tmp_path, "00000000-0000-0000-0000-000000000000")


def test_lock_prevents_overwrite_and_keeps_original(tmp_path):
    job = create_job(tmp_path, "LockGuard", topic="t")
    path, digest = _seed_keyframe(tmp_path, job)

    locked = artifact_action(tmp_path, job["job_id"], action="lock",
                             artifact_id="KEYFRAMES:shot-01", expected_revision=0)
    assert locked["artifact"]["revision"] == 1
    assert locked["artifact"]["locked"] is True
    assert locked["artifact"]["locked_sha256"] == digest

    _, fence = _claim_and_fence(tmp_path, job["job_id"])
    with pytest.raises(ArtifactConflict) as exc:
        _materialize_one(fence, "KEYFRAMES", "KEYFRAMES:shot-01", path, b"stale-runner-content")
    assert exc.value.reason_code == "ARTIFACT_LOCKED"
    assert path.read_bytes() == b"original-keyframe"
    current = {item["artifact_id"]: item
               for item in list_artifacts(tmp_path, job["job_id"])["artifacts"]}
    assert current["KEYFRAMES:shot-01"]["sha256"] == digest


def test_adopt_reject_select_update_revision_and_record_sha(tmp_path):
    job = create_job(tmp_path, "HumanVerbs", topic="t")
    ws = Path(job["workspace_dir"])
    clip = ws / "clips" / "shot-01.mp4"
    clip.write_bytes(b"human-reviewed-clip")
    digest = _digest(b"human-reviewed-clip")
    _update_job(tmp_path, job["job_id"], artifacts={"clips": [
        {"shot": 1, "mp4": str(clip), "sha256": digest},
    ]})

    adopted = artifact_action(tmp_path, job["job_id"], action="adopt",
                              artifact_id="CLIPS:shot-01", expected_revision=0)["artifact"]
    assert adopted["revision"] == 1 and adopted["adopted"] is True and adopted["locked"] is True
    assert adopted["adopted_sha256"] == digest

    unlocked = artifact_action(tmp_path, job["job_id"], action="unlock",
                               artifact_id="CLIPS:shot-01", expected_revision=1)["artifact"]
    assert unlocked["revision"] == 2 and unlocked["locked"] is False and unlocked["adopted"] is False

    selected = artifact_action(tmp_path, job["job_id"], action="select",
                               artifact_id="CLIPS:shot-01", expected_revision=2)["artifact"]
    assert selected["revision"] == 3 and selected["selected"] is True and selected["locked"] is True
    assert selected["selected_sha256"] == digest

    rejected = artifact_action(tmp_path, job["job_id"], action="reject",
                               artifact_id="CLIPS:shot-01", expected_revision=3)
    assert rejected["artifact"]["revision"] == 4
    assert rejected["artifact"]["rejected"] is True
    assert rejected["artifact"]["rejected_sha256"] == digest
    assert rejected["artifact"]["locked"] is False and rejected["artifact"]["selected"] is False
    # Only the rejected stage and the stages after it are invalidated.
    assert rejected["stale_stages"] == ["CLIPS", "ASSEMBLE", "QC"]
    assert rejected["stage"] == "CLIPS" and rejected["status"] == "QUEUED"
    assert clip.is_file()  # rejection never destroys the original evidence


def test_stale_revision_post_returns_409_with_current_revision(tmp_path):
    with StudioServer(0, Receipts.open(tmp_path), api_only=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            created = _http_json(server, "/api/auto-production/jobs", "POST",
                                 {"title": "HttpControl", "topic": "t"})
            job_id = created["job_id"]
            ws = Path(created["workspace_dir"])
            path = ws / "clips" / "shot-01.mp4"
            path.write_bytes(b"http-clip")
            digest = _digest(b"http-clip")
            _update_job(tmp_path, job_id, artifacts={"clips": [
                {"shot": 1, "mp4": str(path), "sha256": digest},
            ]})

            listing = _http_json(server, f"/api/auto-production/jobs/{job_id}/artifacts", "GET")
            item = next(a for a in listing["artifacts"] if a["artifact_id"] == "CLIPS:shot-01")
            assert item["revision"] == 0 and item["sha256"] == digest

            ok = _http_json(server, f"/api/auto-production/jobs/{job_id}/artifacts", "POST",
                            {"action": "lock", "artifact_id": "CLIPS:shot-01", "expected_revision": 0})
            assert ok["artifact"]["revision"] == 1 and ok["artifact"]["locked"] is True

            with pytest.raises(urllib.error.HTTPError) as conflict:
                _http_json(server, f"/api/auto-production/jobs/{job_id}/artifacts", "POST",
                           {"action": "adopt", "artifact_id": "CLIPS:shot-01", "expected_revision": 0})
            assert conflict.value.code == 409
            body = json.loads(conflict.value.read().decode("utf-8"))
            assert body["status"] == "CONFLICT" and body["code"] == "ARTIFACT_REVISION_STALE"
            assert body["current_revision"] == 1 and body["expected_revision"] == 0

            with pytest.raises(urllib.error.HTTPError) as bad_action:
                _http_json(server, f"/api/auto-production/jobs/{job_id}/artifacts", "POST",
                           {"action": "delete", "artifact_id": "CLIPS:shot-01", "expected_revision": 1})
            assert bad_action.value.code == 422

            with pytest.raises(urllib.error.HTTPError) as missing:
                _http_json(server, f"/api/auto-production/jobs/{job_id}/artifacts", "POST",
                           {"action": "lock", "artifact_id": "CLIPS:shot-01"})
            assert missing.value.code == 422

            with pytest.raises(urllib.error.HTTPError) as unknown:
                _http_json(server, "/api/auto-production/jobs/"
                                    "00000000-0000-0000-0000-000000000000/artifacts", "GET")
            assert unknown.value.code == 404
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_replacing_unlocked_artifact_invalidates_only_downstream_stages(tmp_path):
    job = create_job(tmp_path, "DownstreamOnly", topic="t")
    ws = Path(job["workspace_dir"])
    path = ws / "keyframes" / "shot-01-start.png"
    _, fence = _claim_and_fence(tmp_path, job["job_id"])

    _materialize_one(fence, "KEYFRAMES", "KEYFRAMES:shot-01", path, b"first")
    assert list_artifacts(tmp_path, job["job_id"])["stale_stages"] == []

    _materialize_one(fence, "KEYFRAMES", "KEYFRAMES:shot-01", path, b"replacement")
    payload = list_artifacts(tmp_path, job["job_id"])
    assert payload["stale_stages"] == ["CLIPS", "ASSEMBLE", "QC"]
    by_id = {item["artifact_id"]: item for item in payload["artifacts"]}
    assert by_id["KEYFRAMES:shot-01"]["stale"] is False
    assert by_id["AUDIO_PREP:timeline"]["stale"] is False
    assert by_id["SUBTITLES:subtitles"]["stale"] is False
    assert by_id["CLIPS:shot-01"]["stale"] is True
    assert by_id["ASSEMBLE:delivery"]["stale"] is True
    assert by_id["KEYFRAMES:shot-01"]["revision"] == 1
    assert by_id["KEYFRAMES:shot-01"]["sha256"] == _digest(b"replacement")


def test_expected_previous_sha_mismatch_refuses_and_keeps_current_file(tmp_path):
    job = create_job(tmp_path, "ShaGuard", topic="t")
    path, _ = _seed_keyframe(tmp_path, job)
    _, fence = _claim_and_fence(tmp_path, job["job_id"])
    path.write_bytes(b"tampered-outside-fence")

    with pytest.raises(ArtifactConflict) as exc:
        _materialize_one(fence, "KEYFRAMES", "KEYFRAMES:shot-01", path, b"replacement")
    assert exc.value.reason_code == "ARTIFACT_CONFLICT"
    assert path.read_bytes() == b"tampered-outside-fence"


def test_stale_runner_cas_conflict_after_human_action(tmp_path):
    job = create_job(tmp_path, "StaleRunner", topic="t")
    path, _ = _seed_keyframe(tmp_path, job)
    token, fence = _claim_and_fence(tmp_path, job["job_id"])
    stale_revision = fence.revision
    _expire_lease(tmp_path, job["job_id"])

    artifact_action(tmp_path, job["job_id"], action="select",
                    artifact_id="KEYFRAMES:shot-01", expected_revision=0)

    with pytest.raises(ArtifactConflict) as exc:
        _update_job(tmp_path, job["job_id"], token=token,
                    expected_revision=stale_revision, status="RUNNING")
    assert exc.value.reason_code == "ARTIFACT_CONFLICT"

    stale_fence = _ArtifactFence(tmp_path, job["job_id"], token, stale_revision)
    with pytest.raises(ArtifactConflict):
        _materialize_one(stale_fence, "KEYFRAMES", "KEYFRAMES:shot-01", path, b"stale-write")
    assert path.read_bytes() == b"original-keyframe"


def test_locked_artifact_conflict_keeps_locked_file_and_stores_candidate(tmp_path):
    """A3: an upstream overwrite of a locked artifact is a conflict, not a job failure."""
    job = create_job(tmp_path, "StageGuard", topic="t")
    path, locked_digest = _seed_keyframe(tmp_path, job)
    artifact_action(tmp_path, job["job_id"], action="lock",
                    artifact_id="KEYFRAMES:shot-01", expected_revision=0)

    calls = []
    proposed = b"core-stage-regenerated"
    executors = {}
    for stage in ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"):
        def run(_job, _data, stage=stage):
            calls.append(stage)
            if stage == "KEYFRAMES":
                path.write_bytes(proposed)
            return {}
        executors[stage] = run

    result = run_job(tmp_path, job["job_id"], executors=executors)
    assert result["status"] == "COMPLETED"  # not FAILED: the job keeps producing (A3)
    assert result["stage"] == "DONE"
    # Unaffected downstream stages still ran to completion.
    assert calls == ["AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"]
    assert path.read_bytes() == b"original-keyframe"  # locked bytes are kept byte-for-byte

    conflicts = result["artifacts"]["artifact_conflicts"]
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict["artifact_id"] == "KEYFRAMES:shot-01"
    assert conflict["stage"] == "KEYFRAMES"
    assert conflict["locked_sha256"] == locked_digest
    assert conflict["proposed_sha256"] == _digest(proposed)
    candidate = Path(conflict["candidate_path"])
    assert candidate.read_bytes() == proposed and candidate.parent.name == "KEYFRAMES-shot-01"
    assert candidate.parent.parent.name == "candidates"
    record = json.loads(Path(conflict["record_path"]).read_text(encoding="utf-8"))
    assert record["candidate_kind"] == "UNADOPTED"
    assert record["locked_sha256"] == locked_digest and record["stage"] == "KEYFRAMES"

    payload = list_artifacts(tmp_path, job["job_id"])
    assert payload["conflict_count"] == 1
    item = next(a for a in payload["artifacts"] if a["artifact_id"] == "KEYFRAMES:shot-01")
    assert item["locked"] is True and item["sha256"] == locked_digest
    assert item["conflict"]["proposed_sha256"] == _digest(proposed)

    # Restart (fresh connections/reads) preserves the locked artifact and the candidate.
    restarted = get_job(tmp_path, job["job_id"])
    assert restarted["artifact_conflicts"][0]["proposed_sha256"] == _digest(proposed)
    assert candidate.is_file() and path.read_bytes() == b"original-keyframe"


def test_lock_refusal_from_adapter_path_is_recorded_not_fatal(tmp_path):
    """A3: an adapter/fence path that refuses before writing still surfaces the conflict."""
    job = create_job(tmp_path, "AdapterLockRefusal", topic="t")
    ws = Path(job["workspace_dir"])
    clip = ws / "clips" / "shot-01.mp4"
    clip.write_bytes(b"adopted-clip")
    digest = _digest(b"adopted-clip")
    _update_job(tmp_path, job["job_id"], artifacts={"clips": [
        {"shot": 1, "mp4": str(clip), "sha256": digest},
    ]})
    artifact_action(tmp_path, job["job_id"], action="adopt",
                    artifact_id="CLIPS:shot-01", expected_revision=0)

    calls = []
    executors = {}
    for stage in ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"):
        def run(_job, _data, stage=stage):
            calls.append(stage)
            if stage == "CLIPS":
                raise ArtifactConflict("ARTIFACT_LOCKED", "locked clip refuses the adapter write",
                                       artifact_id="CLIPS:shot-01")
            return {}
        executors[stage] = run

    result = run_job(tmp_path, job["job_id"], executors=executors)
    assert result["status"] == "COMPLETED"
    assert calls == ["AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"]
    assert clip.read_bytes() == b"adopted-clip"
    conflict = result["artifacts"]["artifact_conflicts"][0]
    assert conflict["artifact_id"] == "CLIPS:shot-01"
    assert conflict["locked_sha256"] == digest
    assert conflict["proposed_sha256"] is None
    payload = list_artifacts(tmp_path, job["job_id"])
    assert payload["conflicts"][0]["artifact_id"] == "CLIPS:shot-01"
    assert payload["conflicts"][0]["candidate_kind"] == "UNADOPTED"


def test_deleted_locked_artifact_is_restored_and_conflict_recorded(tmp_path):
    """A3: even deleting the locked file is restored; the conflict has no candidate sha."""
    job = create_job(tmp_path, "DeletedLocked", topic="t")
    path, locked_digest = _seed_keyframe(tmp_path, job)
    artifact_action(tmp_path, job["job_id"], action="lock",
                    artifact_id="KEYFRAMES:shot-01", expected_revision=0)

    executors = {}
    for stage in ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"):
        def run(_job, _data, stage=stage):
            if stage == "KEYFRAMES":
                path.unlink()
            return {}
        executors[stage] = run

    result = run_job(tmp_path, job["job_id"], executors=executors)
    assert result["status"] == "COMPLETED"
    assert path.read_bytes() == b"original-keyframe"
    conflict = result["artifacts"]["artifact_conflicts"][0]
    assert conflict["locked_sha256"] == locked_digest
    assert conflict["proposed_sha256"] is None
    assert conflict["candidate_path"] is None


def test_unlocked_artifact_overwrite_has_no_conflict(tmp_path):
    """A3: the unlocked path is unchanged: the new bytes win and no candidate is kept."""
    job = create_job(tmp_path, "UnlockedPath", topic="t")
    path, _ = _seed_keyframe(tmp_path, job)
    candidates = Path(job["workspace_dir"]) / "candidates"

    calls = []
    executors = {}
    for stage in ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"):
        def run(_job, _data, stage=stage):
            calls.append(stage)
            if stage == "KEYFRAMES":
                path.write_bytes(b"unlocked-replacement")
            return {}
        executors[stage] = run

    result = run_job(tmp_path, job["job_id"], executors=executors)
    assert result["status"] == "COMPLETED"
    assert calls[-1] == "QC"
    assert path.read_bytes() == b"unlocked-replacement"
    assert not candidates.exists()
    assert list_artifacts(tmp_path, job["job_id"])["conflict_count"] == 0
    assert "artifact_conflicts" not in (result["artifacts"] or {})


def test_rejected_artifact_is_quarantined_before_recompute(tmp_path):
    job = create_job(tmp_path, "RejectRecompute", topic="t")
    ws = Path(job["workspace_dir"])
    clip = ws / "clips" / "shot-01.mp4"
    clip.write_bytes(b"rejected-clip")
    digest = _digest(b"rejected-clip")
    _update_job(tmp_path, job["job_id"], artifacts={"clips": [
        {"shot": 1, "mp4": str(clip), "sha256": digest},
    ]})
    artifact_action(tmp_path, job["job_id"], action="reject",
                    artifact_id="CLIPS:shot-01", expected_revision=0)

    seen = {"clips": []}
    executors = {}
    for stage in ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC"):
        def run(_job, _data, stage=stage):
            if stage == "CLIPS":
                seen["clips"].append(clip.exists())
            return {}
        executors[stage] = run

    result = run_job(tmp_path, job["job_id"], executors=executors)
    assert result["status"] == "COMPLETED"
    assert seen["clips"] == [False]  # the rejected take is not regenerated over in place
    quarantine = sorted(p.name for p in (ws / "rejected-artifacts").iterdir())
    assert len(quarantine) == 1 and quarantine[0].startswith("CLIPS-shot-01-")
    payload = list_artifacts(tmp_path, job["job_id"])
    item = next(a for a in payload["artifacts"] if a["artifact_id"] == "CLIPS:shot-01")
    assert item["rejected"] is True and item["exists"] is False
    assert item["stale"] is False  # the stage reran, so its stale marker was cleared


def test_restart_reload_preserves_lock_and_revision(tmp_path):
    job = create_job(tmp_path, "RestartPersist", topic="t")
    path, digest = _seed_keyframe(tmp_path, job)
    artifact_action(tmp_path, job["job_id"], action="adopt",
                    artifact_id="KEYFRAMES:shot-01", expected_revision=0)

    # A fresh connection/read (the HTTP server and CLI restart path) sees the same state.
    reloaded = get_job(tmp_path, job["job_id"])
    assert reloaded is not None
    assert reloaded["job_revision"] > 0
    entry = reloaded["artifact_control"]["artifacts"]["KEYFRAMES:shot-01"]
    assert entry["revision"] == 1 and entry["locked"] is True and entry["adopted"] is True
    assert entry["adopted_sha256"] == digest

    payload = list_artifacts(tmp_path, job["job_id"])
    item = next(a for a in payload["artifacts"] if a["artifact_id"] == "KEYFRAMES:shot-01")
    assert item["revision"] == 1 and item["locked"] is True and item["adopted"] is True

    _, fence = _claim_and_fence(tmp_path, job["job_id"])
    with pytest.raises(ArtifactConflict) as exc:
        _materialize_one(fence, "KEYFRAMES", "KEYFRAMES:shot-01", path, b"after-restart")
    assert exc.value.reason_code == "ARTIFACT_LOCKED"
    assert path.read_bytes() == b"original-keyframe"


def test_legacy_job_row_without_control_reads_revision_zero_unlocked(tmp_path):
    job = create_job(tmp_path, "LegacyRow", topic="t")
    with _connect(tmp_path) as conn:
        conn.execute(
            "UPDATE auto_jobs_v1 SET job_revision=0, artifact_control_json='{}' WHERE job_id=?",
            (job["job_id"],),
        )
        conn.commit()
    payload = list_artifacts(tmp_path, job["job_id"])
    assert payload["job_revision"] == 0
    assert all(item["revision"] == 0 and not item["locked"] for item in payload["artifacts"])
    _update_job(tmp_path, job["job_id"], status="QUEUED")
    assert int(get_job(tmp_path, job["job_id"])["job_revision"]) == 1


# ---------------------------------------------------------------------------
# Studio HTTP helpers
# ---------------------------------------------------------------------------


def _http_json(server: StudioServer, path: str, method: str,
               payload: dict | None = None, origin: str | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if method != "GET":
        headers["Origin"] = origin or server.origin
    request = urllib.request.Request(f"{server.origin}{path}", data=data, headers=headers,
                                     method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status in (200, 202)
        return json.loads(response.read().decode("utf-8"))
