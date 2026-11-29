from contextlib import closing
from hashlib import sha256
import json
from uuid import uuid4

import pytest

from composition_binding import checked_bundle
from comfy_submit import LocalApproval
from content_index import digest_json
from dispatch import COMFY_NAMESPACE
from episode_assembly import CutSegment, preflight
from job_queue import EPISODE_SOURCE, JobQueue
from media_runtime import VIDEO_DIR
from production_plan import read_first_episode
from receipts import Receipts


def test_native_composition_cannot_claim_a_different_frozen_dialogue(tmp_path, monkeypatch):
    operation = str(uuid4())
    snapshot = {"dialogue_track": {"sha256": "a" * 64}}
    monkeypatch.setattr("composition_binding.ComfyEpisodeReview.package_manifest", lambda self: {
        "assembly_request": {"operation_id": operation, "snapshot_sha256": digest_json(snapshot)},
        "files": {"ep01-dialogue.wav": "b" * 64},
    })
    with pytest.raises(ValueError, match="independent dialogue"):
        checked_bundle(tmp_path, {"operation_id": operation, "snapshot_json": json.dumps(snapshot)})


@pytest.mark.parametrize(("parent", "composition_state", "node_state", "parent_state"), [
    ("QUEUED", "QUEUED", "DISPATCHING", "QUEUED"),
    ("PAUSED", "QUEUED", "DISPATCHING", "PAUSED"),
    ("CANCELLING", "CANCELLED", "CANCELLED", "CANCELLED"),
])
def test_linked_composition_waits_for_resources_without_changing_its_operation(
    tmp_path, parent, composition_state, node_state, parent_state,
):
    from episode_composes import EpisodeComposes
    from job_queue import LOCAL_PLAN_NAMESPACE

    receipts = Receipts.open(tmp_path)
    jobs = JobQueue(receipts.db_uri)
    service = EpisodeComposes(receipts)
    operation, job, template, node = (str(uuid4()) for _ in range(4))
    with closing(jobs.connect()) as db, db:
        db.execute("INSERT INTO production_queue_v1 VALUES (?,?,?,?,0,'2026-11-19T00:00:00Z')",
                   (job, template, "{}", parent))
        db.execute("""INSERT INTO node_dispatch_v1 (job_id, node_id, provider_job_id, namespace,
                       status, intent, attempt) VALUES (?, ?, ?, ?, 'RUNNING', ?, 1)""",
                   (job, node, operation, LOCAL_PLAN_NAMESPACE, '{"native_composition":true}'))
        db.execute("INSERT INTO episode_compositions_v1 VALUES (?, '{}', '{}', 'RUNNING', NULL, NULL)", (operation,))
    service.finish(operation, "QUEUED", reason="DISK_SPACE_LIMIT")
    receipt = service.get(operation)
    reason = "PARENT_CANCELLED" if parent == "CANCELLING" else "DISK_SPACE_LIMIT"
    assert receipt == {"operation_id": operation, "status": composition_state, "reason": reason, "bundle_sha256": None}
    with closing(jobs.connect()) as db:
        assert db.execute("SELECT status FROM production_queue_v1 WHERE operation_id=?", (job,)).fetchone()[0] == parent_state
        attempt = db.execute("SELECT status,attempt,issue_code FROM node_dispatch_v1 WHERE provider_job_id=?",
                             (operation,)).fetchone()
        assert tuple(attempt) == (node_state, 1, reason)


def test_linked_composition_cannot_publish_a_changed_score(tmp_path, monkeypatch):
    from episode_composes import EpisodeComposes
    from job_queue import LOCAL_PLAN_NAMESPACE

    receipts = Receipts.open(tmp_path)
    jobs = JobQueue(receipts.db_uri)
    service = EpisodeComposes(receipts)
    operation, job, template, node = (str(uuid4()) for _ in range(4))
    score = {"cue": {"shot": 15, "start_frame": 2044, "end_frame": 2110}, "mixed_audio_sha256": "a" * 64}
    cut = "b" * 64
    snapshot = {"composition_binding": {"cut_sha256": cut, "music": score}}
    with closing(jobs.connect()) as db, db:
        db.execute("INSERT INTO production_queue_v1 VALUES (?,?,?,'QUEUED',0,'2026-11-19T00:00:00Z')",
                   (job, template, json.dumps(snapshot)))
        db.execute("""INSERT INTO node_dispatch_v1 (job_id,node_id,provider_job_id,namespace,status,intent,attempt)
                      VALUES (?,?,?,?,'RUNNING',?,1)""",
                   (job, node, operation, LOCAL_PLAN_NAMESPACE, '{"native_composition":true}'))
        db.execute("INSERT INTO episode_compositions_v1 VALUES (?, '{}', '{}', 'RUNNING', NULL, NULL)", (operation,))

    monkeypatch.setattr("episode_composes.read_score_binding",
                        lambda *_: {**score, "mixed_audio_sha256": "c" * 64})
    service.finish(operation, "SUCCEEDED", version="d" * 64, manifest={"assembly_request": {"snapshot_sha256": cut}})
    assert service.get(operation) == {"operation_id": operation, "status": "UNKNOWN",
                                      "reason": "COMPOSITION_UNVERIFIED", "bundle_sha256": None}
    assert jobs.local_artifact(job, operation) is None


@pytest.fixture
def assembly(tmp_path, monkeypatch):
    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    job_id, template, node, provider = (str(uuid4()) for _ in range(4))
    snapshot = {"source": EPISODE_SOURCE, "episode": read_first_episode(), "plan_sha256": "a" * 64}
    approval = LocalApproval.model_validate_json(json.dumps({
        "operation_id": job_id, "node_id": node, "shot_number": 11, "plan_sha256": "a" * 64,
        "graph_sha256": "b" * 64, "input_sha256s": {"shots": "c" * 64}, "prompt_node_id": "p", "output_node_id": "v",
        "video_spec": {"width": 288, "height": 512, "fps": 24, "frames": 17}, "port": 18714,
        "comfyui_version": "0.45.0", "requested_mib": 8192, "timeout_seconds": 90, "approval_ref": "fixture",
    }))
    intent = {"approval": approval.model_dump(mode="json"), "provider_job_id": provider,
              "adapter": COMFY_NAMESPACE, "node": {"kind": "video"}}
    payload = b"fixture bytes for testing digest binding, never submitted or decoded"
    digest = sha256(payload).hexdigest()
    receipt = {"provider_job_id": provider, "provider_result_sha256": "d" * 64, "sha256": digest,
               "full_decode": "PASS", "video": approval.video_spec.model_dump(), "bytes": len(payload), "media_type": "video/mp4"}
    with closing(jobs.connect()) as db, db:
        db.execute("""INSERT INTO production_queue_v1 (operation_id, template_id, snapshot, status, revision, created_at)
                      VALUES (?, ?, ?, 'QUEUED', 0, '2026-11-19T00:00:00Z')""", (job_id, template, json.dumps(snapshot)))
        db.execute("""INSERT INTO node_dispatch_v1 (job_id, node_id, provider_job_id, namespace, status, intent, evidence_sha256, attempt)
                      VALUES (?, ?, ?, ?, 'SUCCEEDED', ?, ?, 1)""",
                   (job_id, node, provider, COMFY_NAMESPACE, json.dumps(intent), digest))
        db.execute("INSERT INTO verified_artifacts_v1 VALUES (?, ?)", (provider, json.dumps(receipt)))
    folder = tmp_path / VIDEO_DIR
    folder.mkdir()
    file = folder / f"{digest}.mp4"
    file.write_bytes(payload)
    monkeypatch.setattr("episode_assembly.resolve_shot_list", lambda *_: (b"test shot list", None))
    return tmp_path, job_id, provider, file


def segment(provider, *, shot=11, frames=17):
    return CutSegment.model_validate_json(json.dumps({"provider_job_id": provider, "shot": shot, "in_frame": 0, "frames": frames}))


def test_assembly_does_not_extend_short_comfy_video(assembly):
    root, job, provider, _file = assembly
    result = preflight(root, job, [segment(provider)])
    assert result["status"] == "BLOCKED"
    assert result["missing_frames_by_shot"][11] == 103 and result["missing_frames_by_shot"][9] == 264
    assert result["segments"][0]["start_frame"] == 1512
    assert result["segments"][0]["end_frame"] == 1529
    assert set(result["blockers"]) == {"DIALOGUE_UNAVAILABLE", *("REFERENCE_UNAVAILABLE:" + slot for slot in ("C01", "C02", "L01", "P01", "S01"))}
    with pytest.raises(ValueError, match="exceeds the verified"):
        preflight(root, job, [segment(provider, frames=18)])
    with pytest.raises(ValueError, match="only once"):
        preflight(root, job, [segment(provider), segment(provider)])


def test_assembly_rejects_wrong_shot_and_changed_bytes(assembly):
    root, job, provider, file = assembly
    with pytest.raises(ValueError, match="original shot binding"):
        preflight(root, job, [segment(provider, shot=9)])
    file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="bytes changed"):
        preflight(root, job, [segment(provider)])



def test_local_assembly_joins_clips_on_exact_frame_boundaries(tmp_path):
    import subprocess
    import wave

    from media_runtime import BIN
    from production.assemble_comfy import mux, run_encoder, trim_and_normalize

    normalized = []
    for index, (color, frames) in enumerate((("red", 7), ("blue", 12)), 1):
        source = tmp_path / f"source-{index}.mp4"
        run_encoder(["-f", "lavfi", "-i", f"color={color}:size=18x32:rate=24",
                     "-frames:v", str(frames + 1), "-c:v", "libx264", "-threads:v", "1", str(source)],
                    folder=tmp_path, timeout=10)
        target = tmp_path / f"cut-{index:04}.mp4"
        trim_and_normalize(source, target, {"in_frame": 1, "frames": frames},
                           {"width": 36, "height": 64}, timeout=10)
        normalized.append(target)
    mix = tmp_path / "mix.wav"
    with wave.open(str(mix), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 38000)
    output = tmp_path / "joined.mp4"
    mux(normalized, mix, output, timeout=10)
    probe = subprocess.check_output([str(BIN / "ffprobe.exe"), "-v", "error", "-show_streams", "-show_packets",
                                     "-select_streams", "v:0", "-of", "json", str(output)], timeout=10)
    result = json.loads(probe)
    picture = result["streams"][0]
    assert (picture["width"], picture["height"], picture["avg_frame_rate"], picture["nb_frames"]) == (36, 64, "24/1", "19")
    assert [packet["pts"] for packet in result["packets"]] == list(range(0, 19000, 1000))
    decoded = run_encoder(["-i", str(output), "-map", "0:v:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                          folder=tmp_path, timeout=10).stdout
    stride = 36 * 64 * 3
    assert len(decoded) == 19 * stride
    assert all(decoded[i * stride] > 200 for i in range(7))
    assert all(decoded[i * stride + 2] > 200 for i in range(7, 19))



def test_comfy_review_publication_http_routes_are_bound_to_receipt(tmp_path):
    from array import array
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    from development.verify_review_zip import verify_archive
    from content_index import digest_json
    from episode_human_review import HUMAN_REVIEW_PATH
    from episode_review import (
        ARCHIVE_NAME, COMFY_BUNDLE, COMFY_HISTORY, COMFY_REVIEW, FOLEY_NAME, MANIFEST, MP4_NAME,
        REVIEW_MEDIA, REVIEW_STATUS, SOURCES_NAME, SRT_NAME, WAV_NAME, activate_comfy_review, publish_comfy_review,
    )
    from shutil import copytree
    from production.episode_foley import encode_pcm, FRAMES, FPS, RATE
    from production.review_video_qc import VERSION
    from studio import StudioServer

    receipts = Receipts.open(tmp_path)
    staging = tmp_path / "stage"
    staging.mkdir()
    job = str(uuid4())
    plan = read_first_episode()["source_sha256"]
    video = b"\x00\x00\x00\x18ftypmedia fixture payload"
    wav = encode_pcm(array("h", [0]) * (FRAMES * RATE // FPS))
    srt = b"1\n00:00:04,000 --> 00:00:05,000\ntransport fixture\n"
    digests = {WAV_NAME: sha256(wav).hexdigest(), SRT_NAME: sha256(srt).hexdigest(),
               FOLEY_NAME: sha256(wav).hexdigest(), MP4_NAME: sha256(video).hexdigest()}
    sources = json.dumps({"source": "VERIFIED_COMFY_ASSEMBLY", "operation_id": job,
                          "story": {"plan_sha256": plan}, "dialogue": {"dry_wav_sha256": digests[WAV_NAME]},
                          "subtitles": {"srt_sha256": digests[SRT_NAME]}}).encode()
    digests[SOURCES_NAME] = sha256(sources).hexdigest()
    for name, data in {WAV_NAME: wav, SRT_NAME: srt, FOLEY_NAME: wav, MP4_NAME: video, SOURCES_NAME: sources}.items():
        (staging / name).write_bytes(data)
    timecodes = {"start_pts": 0, "start_time": "0", "duration": "88"}
    record = {"status": COMFY_REVIEW, "operation_id": job, "files": digests,
              "source": {"plan_sha256": plan, "audio_review_sha256": digests[WAV_NAME], "sound_design": {"version": "fixture"},
                         "files": {"dialogue.srt": digests[SRT_NAME], "effects.wav": digests[FOLEY_NAME], "sources.json": digests[SOURCES_NAME]}},
              "technical_checks": {"full_decode": "PASS", "content_qc": {"version": VERSION, "black_intervals_ms": [],
                                     "quiet_intervals_ms": [], "audio_offset_frames": 0, "envelope_error": 0}},
              "probe": {"format": {"duration": "88", "start_time": "0"}, "streams": [
                  {**timecodes, "codec_name": "h264", "width": 1080, "height": 1920, "avg_frame_rate": "24/1",
                   "pix_fmt": "yuv420p", "nb_frames": "2112"},
                  {**timecodes, "codec_name": "aac", "sample_rate": "48000", "channels": 1}]}}
    (staging / MANIFEST).write_text(json.dumps(record), encoding="utf-8")
    with StudioServer(0, receipts) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def get(path):
                with urlopen(server.origin + path, timeout=6) as response:
                    return json.load(response)

            assert get(REVIEW_STATUS) == {"available": False}
            publish_comfy_review(tmp_path, staging, record)
            status = get(REVIEW_STATUS)
            assert status["available"] and status["portable"] and status["status"] == COMFY_REVIEW
            version = status["bundle_sha256"]
            assert get(HUMAN_REVIEW_PATH)["bundle_sha256"] == version
            with urlopen(Request(server.origin + REVIEW_MEDIA + MP4_NAME + "?bundle=" + version,
                                 headers={"Range": "bytes=4-7"}), timeout=6) as response:
                assert response.status == 206 and response.read() == b"ftyp"
            query = urlencode({"download": "1", "bundle": version})
            with urlopen(server.origin + REVIEW_MEDIA + ARCHIVE_NAME + "?" + query, timeout=6) as response:
                archive = tmp_path / "download.zip"
                archive.write_bytes(response.read())
            assert verify_archive(archive, bundle_sha256=version)["status"] == "INTEGRITY_VERIFIED"
            updated = {**record, "probe": {**record["probe"], "format": {**record["probe"]["format"], "duration": "88.001"}}}
            successor = tmp_path / "successor"
            copytree(tmp_path / COMFY_BUNDLE, successor)
            (successor / MANIFEST).write_text(json.dumps(updated), encoding="utf-8")
            next_version = digest_json(updated)
            with pytest.raises(ValueError, match="active review version changed"):
                activate_comfy_review(tmp_path, successor, expected_version="0" * 64, version=next_version)
            assert get(REVIEW_STATUS)["bundle_sha256"] == version
            activate_comfy_review(tmp_path, successor, expected_version=version, version=next_version)
            assert get(HUMAN_REVIEW_PATH)["bundle_sha256"] == next_version
            assert (tmp_path / COMFY_BUNDLE / MANIFEST).is_file()
            (tmp_path / COMFY_BUNDLE / MANIFEST).write_text(json.dumps({**record, "operation_id": str(uuid4())}), encoding="utf-8")
            assert get(REVIEW_STATUS)["bundle_sha256"] == next_version
            (tmp_path / COMFY_HISTORY / next_version / MANIFEST).write_text(json.dumps(record), encoding="utf-8")
            assert get(REVIEW_STATUS) == {"available": False}
            with pytest.raises(HTTPError) as rejected:
                urlopen(server.origin + REVIEW_MEDIA + MP4_NAME, timeout=6)
            with rejected.value as response:
                assert response.code == 404
        finally:
            server.shutdown()
            thread.join(5)



def test_comfy_comparison_sheet_uses_matched_frame_positions(tmp_path, monkeypatch):
    from PIL import Image

    from development import compare_comfy_shot
    from production.assemble_comfy import run_encoder

    folder = tmp_path / VIDEO_DIR
    folder.mkdir()
    providers = [str(uuid4()), str(uuid4())]
    candidates = []
    for provider, (color, size) in zip(providers, (("red", (18, 32)), ("blue", (36, 64))), strict=True):
        source = tmp_path / f"source-{color}.mp4"
        run_encoder(["-f", "lavfi", "-i", f"color={color}:size={size[0]}x{size[1]}:rate=24",
                     "-frames:v", "17", "-c:v", "libx264", "-threads:v", "1", str(source)], folder=tmp_path, timeout=10)
        clip = source.read_bytes()
        digest = sha256(clip).hexdigest()
        (folder / f"{digest}.mp4").write_bytes(clip)
        candidates.append({"provider_job_id": provider, "sha256": digest, "sampling_stages": len(candidates) + 1,
                           "video": {"width": size[0], "height": size[1], "fps": 24, "frames": 17}})

    def candidates_for(root, job, shot, identifiers, frames):
        assert root == tmp_path and shot == 11 and identifiers == providers and frames == 17
        return candidates

    monkeypatch.setattr(compare_comfy_shot, "comparison_candidates", candidates_for)
    output = tmp_path / "comparison"
    result = compare_comfy_shot.build(tmp_path, str(uuid4()), 11, providers, 17, output)
    assert result["frames_examined"] == [0, 4, 8, 12, 16]
    assert result["source_sizes_differ"] and result["winner"] is None
    assert result["animation_review"]["status"] == "PENDING_HUMAN_REVIEW"
    assert any("接觸點" in check for check in result["animation_review"]["checks"])
    with Image.open(output / "comparison.png") as image:
        image.load()
        assert image.size == (720, 574)
        assert image.getpixel((640, 100))[0] > 200
        assert image.getpixel((640, 400))[2] > 200



def test_episode_batch_inventory_excludes_content_changed_at_same_size(assembly):
    from episode_batch import known_videos

    root, job, provider, file = assembly
    episode = read_first_episode()
    slots = episode["plan"]["shots"][10]["references"]
    bindings = {slot: {"operation_id": str(uuid4())} for slot in slots}
    jobs = JobQueue(Receipts.open(root).db_uri)
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE production_queue_v1 SET snapshot=json_set(snapshot,'$.reference_bindings',json(?)) WHERE operation_id=?",
                   (json.dumps(bindings), job))
        assert known_videos(db, root, episode, bindings)[11]["short"]["provider_job_id"] == provider
        raw = file.read_bytes()
        file.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        assert known_videos(db, root, episode, bindings)[11]["short"] is None


def test_first_episode_batch_inventory_has_all_shots_without_dispatch(tmp_path):
    from threading import Thread
    from urllib.request import urlopen

    from episode_batch import BATCH_PATH
    from studio import StudioServer

    with StudioServer(0, Receipts.open(tmp_path)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with urlopen(server.origin + BATCH_PATH, timeout=5) as response:
                result = json.load(response)
            assert result["episode_frames"] == 2112 and result["will_submit"] is False
            assert [shot["shot"] for shot in result["shots"]] == list(range(1, 16))
            assert result["priority_shots"] == [8, 9, 11, 14]
            assert all(row["status"] == "BLOCKED_ON_REFERENCES" for row in result["shots"])
            assert result["queue"] == {"active_groups": 0, "capacity": 12, "max_heavy_gpu": 1}
            assert result["batches"][0]["slots"] == ["C01", "C02", "L01", "P01"]
            assert result["batches"][1]["depends_on"] == ["L01"]
            with closing(server.jobs.connect()) as db:
                assert db.execute("select count(*) from node_dispatch_v1").fetchone()[0] == 0
        finally:
            server.shutdown()
            worker.join(5)
