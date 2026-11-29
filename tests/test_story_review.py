from hashlib import sha256
import json
from uuid import uuid4

import pytest

from story_review import PHONE_NAME, bundle_dir, phone_review_dir, read_file, read_receipt, read_story_phone, story_video_file
from production.assemble_story_cut import assemble
from content_index import digest_json


def test_original_review_id_binds_known_artifact_and_rejects_tampering(tmp_path, monkeypatch):
    operation, cut, source = (str(uuid4()) for _ in range(3))
    bundle = bundle_dir(tmp_path, operation)
    bundle.mkdir(parents=True)
    files = {"story.mp4": b"test-video", "soundtrack.wav": b"test-audio", "sound-captions.srt": b"test-subtitles"}
    for name, body in files.items():
        (bundle / name).write_bytes(body)
    receipt = {"status": "ASSEMBLED_FOR_REVIEW", "review_operation_id": operation, "cut_operation_id": cut,
               "story_operation_id": source, "full_decode": "PASS", "human_review": "PENDING",
               "video": {"width": 1080, "height": 1920, "fps": 24, "frames": 1728},
               "files": {name: sha256(body).hexdigest() for name, body in files.items()}, "sound_source": {}}
    manifest = bundle / "receipt.json"
    manifest.write_text(json.dumps(receipt), encoding="utf-8")
    assert read_receipt(tmp_path, operation) == receipt
    assert read_file(tmp_path, operation, "story.mp4") == ("video/mp4", files["story.mp4"])
    with pytest.raises(ValueError, match="Unknown review artifact"):
        read_file(tmp_path, operation, "../receipt.json")
    (bundle / "story.mp4").write_bytes(b"changed")
    with pytest.raises(ValueError, match="bytes changed"):
        read_file(tmp_path, operation, "story.mp4")
    monkeypatch.setattr("production.assemble_story_cut.load_sound", lambda *_: (None, None, None, {}))
    with pytest.raises(ValueError, match="bytes changed"):
        assemble(tmp_path, None, tmp_path, bundle, saved_cut={"operation_id": cut}, review_id=operation)
    manifest.write_text(json.dumps({**receipt, "review_operation_id": str(uuid4())}), encoding="utf-8")
    with pytest.raises(ValueError, match="Review receipt"):
        read_receipt(tmp_path, operation)


def test_phone_copy_is_pinned_to_exact_bundle_and_bytes(tmp_path):
    receipt = {"files": {"story.mp4": "a" * 64, "sound-captions.srt": "b" * 64}}
    folder = phone_review_dir(tmp_path, receipt)
    folder.mkdir(parents=True)
    body = b"0000ftypfixture"
    (folder / PHONE_NAME).write_bytes(body)
    proof = {"bundle_sha256": digest_json(receipt), "source_mp4_sha256": "a" * 64, "source_srt_sha256": "b" * 64,
             "av_copy_verified": True, "caption_round_trip": "PASS", "full_decode": "PASS",
             "sha256": sha256(body).hexdigest(), "bytes": len(body)}
    (folder / "receipt.json").write_text(json.dumps(proof), encoding="utf-8")
    assert read_story_phone(tmp_path, receipt) == ("video/mp4", body)
    (folder / "receipt.json").write_text(json.dumps({**proof, "bytes": None}), encoding="utf-8")
    with pytest.raises(ValueError, match="bytes differ"):
        story_video_file(tmp_path, str(uuid4()), PHONE_NAME, receipt)
    (folder / "receipt.json").write_text(json.dumps(proof), encoding="utf-8")
    (folder / PHONE_NAME).write_bytes(b"0000ftypchanged")
    with pytest.raises(ValueError, match="Phone review bytes"):
        read_story_phone(tmp_path, receipt)
    with pytest.raises(FileNotFoundError):
        read_story_phone(tmp_path, {**receipt, "title": "different version"})


def test_phone_stream_timing_uses_rational_seconds_and_checks_starts(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from development.prepare_phone_review import av_timing

    streams = [
        {"codec_type": "video", "time_base": "1/24000", "start_pts": 0, "duration_ts": 120_000},
        {"codec_type": "audio", "time_base": "1/48000", "start_pts": 1024, "duration_ts": 240_000},
    ]
    monkeypatch.setattr("development.prepare_phone_review.subprocess.run", lambda *_a, **_k: SimpleNamespace(
        stdout=json.dumps({"streams": streams}).encode()))
    start = av_timing(tmp_path / "review.mp4")
    streams[0].update(time_base="1/12000", duration_ts=60_000)
    assert av_timing(tmp_path / "review.mp4") == start
    streams[1]["start_pts"] = 0
    assert av_timing(tmp_path / "review.mp4") != start


def test_verified_story_stream_reuses_digest_and_rejects_changed_bytes(tmp_path, monkeypatch):
    import os
    import story_review_stream

    artifact = tmp_path / "story.mp4"
    body = b"0000ftyp" + b"unchanged" * 1024
    artifact.write_bytes(body)
    expected = sha256(body).hexdigest()
    calls = []
    digest = story_review_stream.file_digest

    def observe(opened, algorithm):
        calls.append(os.fstat(opened.fileno()).st_size)
        return digest(opened, algorithm)

    monkeypatch.setattr(story_review_stream, "file_digest", observe)
    streams = story_review_stream.VerifiedStoryStreams(keep_seconds=60)
    try:
        with streams.open(artifact, expected, 10_000, mp4=True) as (first, size):
            assert size == len(body)
            assert first.read(8) == b"0000ftyp"
            with streams.open(artifact, expected, 10_000, mp4=True) as (second, _):
                second.seek(1024)
                assert second.read(128) == body[1024:1152]
                assert first.tell() == 8
        assert calls == [len(body)]
        with pytest.raises(OSError):
            artifact.write_bytes(b"0000ftyp" + b"modified!" * 1024)
        entry = streams.entries[(artifact, expected)]
        streams.expire((artifact, expected), entry[0])
        assert not streams.entries
        artifact.write_bytes(b"0000ftyp" + b"modified!" * 1024)
        with pytest.raises(ValueError, match="bytes changed"):
            with streams.open(artifact, expected, 10_000, mp4=True):
                pytest.fail("Changed media was served")
        assert calls == [len(body), len(body)]
    finally:
        streams.close()
