from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4

import pytest

from content_index import digest_json
from pydantic import ValidationError

from episode_human_review import EpisodeHumanReviews, HumanReviewRequest
from receipts import Receipts


def payload(bundle, *, review_id=None, previous=None):
    return {"operation_id": str(review_id or uuid4()), "previous_operation_id": previous,
            "bundle_sha256": bundle, "device": "手機測試／相簿", "tried_on_phone": True, "watched_on_phone": True,
            "checks": dict.fromkeys(("playback", "continuity", "voice", "subtitles", "story"), "PASS"), "notes": ""}


def save(store, data):
    return store.save(HumanReviewRequest.model_validate_json(json.dumps(data)))


def test_version_bound_review_preserves_history_and_rejects_stale_tabs(tmp_path, monkeypatch):
    receipts = Receipts.open(tmp_path)
    store = EpisodeHumanReviews(receipts)
    assert store.current() == {"available": False}
    current = [{"version": 1}, {"version": 2}]
    monkeypatch.setattr(EpisodeHumanReviews, "verified_record", lambda _self: current[0])
    first_bundle = digest_json(current[0])
    candidates = [payload(first_bundle), payload(first_bundle)]
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda data: save(store, data), candidates))
    assert sorted(item["status"] for item in results) == ["APPROVED", "CONFLICT"]
    winner = next(i for i, item in enumerate(results) if item["status"] == "APPROVED")
    original = results[winner]
    assert save(EpisodeHumanReviews(receipts), candidates[winner]) == original
    assert save(store, {**candidates[winner], "notes": "changed"})["reason"] == "OPERATION_CHANGED"

    current.pop(0)
    assert store.current()["latest"] is None
    assert save(store, payload(first_bundle, previous=original["operation_id"]))["reason"] == "BUNDLE_CHANGED"
    assert store.get(original["operation_id"]) == original
    incomplete = {**payload(digest_json(current[0])), "watched_on_phone": False}
    with pytest.raises(ValidationError, match="completed physical phone review"):
        save(store, incomplete)
    incomplete["checks"]["playback"] = "ISSUE"
    with pytest.raises(ValidationError, match="review note"):
        save(store, incomplete)
    incomplete["notes"] = "手機播放器無法開啟"
    reviewed = save(store, incomplete)
    assert reviewed["status"] == "NEEDS_CHANGES" and reviewed["watched_on_phone"] is False


def test_phone_companion_rejects_wrong_source_and_changed_bytes(tmp_path):
    from hashlib import sha256

    from episode_review import MP4_NAME, PHONE_DIR, PHONE_NAME, SRT_NAME, phone_variant

    record = {"files": {MP4_NAME: "a" * 64, SRT_NAME: "b" * 64}}
    version = digest_json(record)
    folder = tmp_path / PHONE_DIR / version
    folder.mkdir(parents=True)
    body = b"headftyp-phone-video-test"
    path = folder / PHONE_NAME
    path.write_bytes(body)
    receipt = {"bundle_sha256": version, "source_mp4_sha256": record["files"][MP4_NAME],
               "source_srt_sha256": record["files"][SRT_NAME], "sha256": sha256(body).hexdigest(),
               "bytes": len(body), "av_copy_verified": True, "caption_round_trip": "PASS", "full_decode": "PASS"}
    evidence = folder / "receipt.json"
    evidence.write_text(json.dumps(receipt), encoding="utf-8")
    assert phone_variant(tmp_path, record, download=True) == ("video/mp4", body)
    path.write_bytes(body[:-1] + b"!")

    with pytest.raises(ValueError, match="differs from its receipt"):
        phone_variant(tmp_path, record)
    evidence.write_text(json.dumps({**receipt, "source_srt_sha256": "c" * 64}), encoding="utf-8")
    with pytest.raises(ValueError, match="differs from the source bundle"):
        phone_variant(tmp_path, record, download=True)


def test_issue_time_is_for_pending_issues_inside_the_episode():
    with pytest.raises(ValidationError, match="belongs to a reported issue"):
        HumanReviewRequest.model_validate_json(json.dumps({**payload("a" * 64), "issue_time_ms": 0}))
    data = {**payload("a" * 64), "issue_time_ms": 88_000}
    data["checks"]["continuity"] = "ISSUE"
    data["notes"] = "末鏡待複核"
    with pytest.raises(ValidationError):
        HumanReviewRequest.model_validate_json(json.dumps(data))
    data["issue_time_ms"] = 87_999
    validated = HumanReviewRequest.model_validate_json(json.dumps(data))
    assert validated.issue_time_ms == 87_999
    data.pop("issue_time_ms")
    old = HumanReviewRequest.model_validate_json(json.dumps(data))
    assert old.model_dump(mode="json") == data
