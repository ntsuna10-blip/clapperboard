from contextlib import closing, contextmanager
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
from uuid import uuid4

import pytest
from PIL import Image

import local_media_review as review
from content_index import digest_json
from story_review import FILES, VIDEO_NAME, bundle_dir


PLAN = b"""{
    "source": {"kind": "bundle", "bundle_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
    "checks": [
        {"frame": 20, "check": "Private review question A?"},
        {"frame": 10, "check": "Private review question B?"},
        {"frame": 20, "check": "Private review question C?"},
        {"frame": 20, "check": "Private review question A?", "expect": "no"}
    ]
}"""


def test_video_checks_extract_once_and_keep_images_and_questions_out_of_summary(tmp_path, monkeypatch):
    plan = review.ReviewPlan.model_validate_json(PLAN)
    monkeypatch.setattr(review, "verified_source", lambda *_: (b"PRIVATE VIDEO", "digest", 21))
    calls = []

    def extract(media, frames, folder):
        calls.append(("extract", frames))
        assert media == b"PRIVATE VIDEO" and folder.parent == tmp_path
        return {10: b"PRIVATE FRAME B", 20: b"PRIVATE FRAME AC"}

    @contextmanager
    def model(*_):
        calls.append("loaded")
        yield 15001, "private session key"

    values = iter(("yes", "no", "unclear"))
    monkeypatch.setattr(review, "extract_frames", extract)
    monkeypatch.setattr(review, "local_model", model)
    def prepare(frame, item):
        calls.append(("prepare", item.frame))
        return frame

    monkeypatch.setattr(review, "model_image", prepare)
    monkeypatch.setattr(review, "infer", lambda *_: next(values))
    result = review.check_media(tmp_path, plan, tmp_path / "run.log")
    assert calls == [("extract", [10, 20]), "loaded", ("prepare", 20), ("prepare", 10)]
    assert result["disposition"] == "REVIEW_REQUIRED"
    assert [row["frame"] for row in result["items"]] == [20, 10, 20, 20]
    assert [row["status"] for row in result["items"]] == [
        "NO_FLAG", "REVIEW_REQUIRED", "INCONCLUSIVE", "REVIEW_REQUIRED",
    ]
    assert "PRIVATE" not in repr(result)
    assert "Private review question" not in repr(result)
    assert "private session key" not in repr(result)


def test_video_checks_reject_out_of_range_before_decoding(tmp_path, monkeypatch):
    plan = review.ReviewPlan.model_validate_json(PLAN)
    monkeypatch.setattr(review, "verified_source", lambda *_: (b"VIDEO", "digest", 20))
    with pytest.raises(ValueError, match="outside the verified media"):
        review.check_media(tmp_path, plan, tmp_path / "run.log")


def test_model_input_crops_before_resizing():
    source = BytesIO()
    Image.new("RGB", (1080, 1920)).save(source, "PNG")
    item = review.Check(check="Prop visible?", crop_percent=(0, 0, 100, 50))
    with Image.open(BytesIO(review.model_image(source.getvalue(), item))) as sampled:
        assert sampled.size == (640, 569)


def test_persisted_summary_replays_and_rejects_extra_fields(tmp_path):
    path = tmp_path / "receipts.sqlite3"
    path.touch()
    operation = "a1cefc45-616b-4c74-a4fb-30ace1ffe47b"
    plan = review.ReviewPlan.model_validate_json(PLAN)
    summary = {
        "source": plan.source.model_dump(mode="json"), "media_sha256": "a" * 64,
        "model": review.MODEL, "runtime_sha256": None, "disposition": "NO_FLAG",
        "items": [{"check_index": 1, "frame": 10, "frame_sha256": "a" * 64, "status": "NO_FLAG"}],
    }
    assert review.stored_summary(tmp_path, operation)["status"] == "NOT_FOUND"
    receipt = review.save_summary(tmp_path, operation, "b" * 64, summary)
    assert receipt["status"] == "REVIEW_READY"
    assert review.stored_summary(tmp_path, operation) == receipt
    assert review.save_summary(tmp_path, operation, "c" * 64, summary)["status"] == "CONFLICT"

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE local_media_reviews_v1 SET summary=json_set(summary, '$.private_path', 'private')")
    with pytest.raises(ValueError):
        review.stored_summary(tmp_path, operation)


def test_story_bundle_checks_original_id_receipt_and_video_bytes(tmp_path):
    original = str(uuid4())
    folder = bundle_dir(tmp_path, original)
    folder.mkdir(parents=True)
    media = b"isolated video"
    (folder / VIDEO_NAME).write_bytes(media)
    receipt = {"review_operation_id": original, "story_operation_id": str(uuid4()),
               "cut_operation_id": str(uuid4()), "status": "ASSEMBLED_FOR_REVIEW", "full_decode": "PASS",
               "video": {"frames": 1728}, "files": dict.fromkeys(FILES, sha256(media).hexdigest())}
    (folder / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    source = review.StoryBundle.model_validate_json(json.dumps({
        "kind": "story", "review_operation_id": original, "bundle_sha256": digest_json(receipt),
    }))
    assert review.verified_source(tmp_path, source) == (media, sha256(media).hexdigest(), 1728)
    with pytest.raises(ValueError, match="bundle changed"):
        review.verified_source(tmp_path, source.model_copy(update={"bundle_sha256": "0" * 64}))
    (folder / VIDEO_NAME).write_bytes(b"altered video")
    with pytest.raises(ValueError, match="bytes changed"):
        review.verified_source(tmp_path, source)
