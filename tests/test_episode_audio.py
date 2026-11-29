import base64
from contextlib import closing
from io import BytesIO
import json
import sqlite3
from struct import pack, unpack
from uuid import uuid4
import wave

import pytest

from episode_assets import AssetUpload, EpisodeAssets
from episode_audio import EpisodeAudio, TrackConflict, TrackRequest
from dispatch import DispatchWorker, Observation
from episode_dag import EpisodePlanning
from job_queue import EPISODE_SOURCE, JobQueue
from production_plan import read_first_episode
from receipts import Receipts
from workflows import Edge, Node, SaveWorkflow, Workflow, Workflows


def test_saved_complete_dialogue_is_frozen_in_the_voice_node_and_checked_downstream(tmp_path, monkeypatch):
    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    assets, tracks = jobs.episode_assets, jobs.episode_audio
    template = uuid4()
    nodes = {kind: Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "voice", "video", "compose")}
    edges = [("script", "board", "script"), ("script", "voice", "script"), ("board", "video", "shots"),
             ("video", "compose", "video"), ("voice", "compose", "voice")]
    workflow = Workflow(version=1, title="Fixture", nodes=list(nodes.values()), edges=[
        Edge(source=nodes[source].id, target=nodes[target].id, output=port, input=port) for source, target, port in edges
    ])
    Workflows(jobs.db_uri).save(SaveWorkflow(operation_id=template, workflow=workflow))
    episode = read_first_episode()
    wav = BytesIO()
    with wave.open(wav, "wb") as clip:
        clip.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        clip.writeframes(pack("<h", 250))
    for shot in (item for item in episode["plan"]["shots"] if item["dialogue"]):
        assets.save(AssetUpload(operation_id=uuid4(), source_sha256=episode["source_sha256"],
                                slot=f"audio-{shot['number']:02}", replaces=None, source="fixture", rights="local",
                                local_use_confirmed=True, content=base64.b64encode(wav.getvalue()).decode("ascii")))
    prepared = tracks.preview()
    track = tracks.build(TrackRequest(operation_id=uuid4(), selection_sha256=prepared["selection_sha256"], allow_gaps=False))
    operation = str(uuid4())
    selected = jobs.admit(operation, str(template), source=EPISODE_SOURCE, dialogue_track_id=track["operation_id"])
    pin = selected["snapshot"]["dialogue_track"]
    assert pin["sha256"] == track["audio"]["sha256"] and pin["selection_sha256"] == prepared["selection_sha256"]
    assert jobs.admit(operation, str(template), source=EPISODE_SOURCE)["status"] == "CONFLICT"
    assert jobs.episode_dialogue(operation) == tracks.media(track["operation_id"])
    planning = EpisodePlanning()
    worker = DispatchWorker(jobs, planning)
    local = [worker.claim(build_local=planning.build) for _ in range(3)]
    assert {attempt["node"]["kind"] for attempt in local} == {"script", "board", "voice"}
    receipt = next(attempt for attempt in local if attempt["node"]["kind"] == "voice")
    bound = json.loads(jobs.local_artifact(operation, receipt["provider_job_id"]))
    assert bound["dialogue_track"] == pin and bound["script_sha256"] == receipt["inputs"]["script"]
    with monkeypatch.context() as idle:
        idle.setattr(jobs, "pin_dialogue", lambda *_args: pytest.fail("Idle planner should not read the saved WAV"))
        assert worker.claim(build_local=planning.build) is None

    class VideoFixture:
        namespace = "isolated-video"
        capabilities = {"video", "compose"}

        def authorize(self, *_args):
            return {"fixture": True}

        def submit(self, intent):
            return Observation(intent["provider_job_id"], "SUCCEEDED", "a" * 64)

    viewer = DispatchWorker(jobs, VideoFixture())
    assert viewer.tick()["node"]["kind"] == "video"
    with closing(jobs.connect()) as db:
        next_step = viewer.next_intent(db, operation, selected["snapshot"])
        assert next_step["node"]["kind"] == "compose" and next_step["inputs"]["voice"] == pin["sha256"]
    later = str(uuid4())
    assert jobs.admit(later, str(template), source=EPISODE_SOURCE, dialogue_track_id=track["operation_id"])["status"] == "QUEUED"
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE episode_dialogue_tracks SET audio=? WHERE operation_id=?", (b"damaged", track["operation_id"]))
    assert viewer.tick() is None
    assert jobs.admit(str(uuid4()), str(template), source=EPISODE_SOURCE,
                      dialogue_track_id=track["operation_id"])["status"] == "DIALOGUE_UNAVAILABLE"
    attempts = [worker.claim(build_local=planning.build) for _ in range(3)]
    assert all(attempt["job_id"] == later for attempt in attempts)
    failed = next(attempt for attempt in jobs.get(later)["node_attempts"] if attempt["node_id"] == str(nodes["voice"].id))
    assert (failed["status"], failed["issue_code"]) == ("FAILED", "DIALOGUE_UNAVAILABLE")
    with monkeypatch.context() as idle:
        idle.setattr(jobs, "pin_dialogue", lambda *_args: pytest.fail("Failed voice should not be rechecked without retry"))
        assert worker.claim(build_local=planning.build) is None


def test_dialogue_track_freezes_sources_and_places_samples_at_exact_shot_frame(tmp_path):
    uri = Receipts.open(tmp_path).db_uri
    assets = EpisodeAssets(uri)
    tracks = EpisodeAudio(assets)
    empty = tracks.preview()
    request = TrackRequest(operation_id=uuid4(), selection_sha256=empty["selection_sha256"], allow_gaps=True)
    with pytest.raises(TrackConflict, match="至少"):
        tracks.build(request)
    clip = BytesIO()
    with wave.open(clip, "wb") as source:
        source.setparams((2, 2, 24000, 0, "NONE", "not compressed"))
        source.writeframes(pack("<4h", 1000, 3000, 3000, 5000))
    saved = assets.save(AssetUpload(
        operation_id=uuid4(), slot="audio-09", source_sha256=read_first_episode()["source_sha256"],
        replaces=None, source="測試錄音", rights="隔離驗收", local_use_confirmed=True,
        content=base64.b64encode(clip.getvalue()).decode("ascii"),
    ))
    with pytest.raises(TrackConflict, match="已變更"):
        tracks.build(request)
    selected = tracks.preview()
    request = request.model_copy(update={"selection_sha256": selected["selection_sha256"], "allow_gaps": False})
    with pytest.raises(TrackConflict, match="仍缺"):
        tracks.build(request)
    request = request.model_copy(update={"allow_gaps": True})
    receipt = tracks.build(request)
    assert receipt["status"] == "PARTIAL_AUDIO_PREVIEW"
    assert receipt["selection"]["cues"][8]["asset"] == saved
    assert 9 not in receipt["selection"]["missing_dialogue"]
    with wave.open(BytesIO(tracks.media(receipt["operation_id"])), "rb") as result:
        assert result.getparams()[:4] == (1, 2, 48000, 88 * 48000)
        samples = result.readframes(result.getnframes())
    onset = 46 * 48000 * 2
    assert samples[:onset] == bytes(onset)
    assert unpack("<4h", samples[onset:onset + 8]) == (2000, 3000, 4000, 4000)
    assert samples[onset + 8:] == bytes(len(samples) - onset - 8)
    assert EpisodeAudio(assets).build(request) == receipt
    stale_request = request.model_copy(update={"allow_gaps": False})
    with pytest.raises(TrackConflict, match="不同"):
        tracks.build(stale_request)

    with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True)) as db, db:
        db.execute("UPDATE first_episode_assets SET media=? WHERE operation_id=?", (b"bad", saved["operation_id"]))
    corrupted = request.model_copy(update={"operation_id": uuid4()})
    with pytest.raises(ValueError, match="hash mismatch"):
        tracks.build(corrupted)
    assert tracks.get(str(corrupted.operation_id))["status"] == "UNKNOWN"
    with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True)) as db, db:
        db.execute("UPDATE episode_dialogue_tracks SET audio=? WHERE operation_id=?", (b"bad", receipt["operation_id"]))
    with pytest.raises(ValueError, match="Saved audio track hash mismatch"):
        tracks.media(receipt["operation_id"])
