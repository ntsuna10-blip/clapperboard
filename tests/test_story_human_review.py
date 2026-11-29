import json
from uuid import uuid4

import pytest

from receipts import Receipts
from story_human_review import SaveStoryHumanReview, StoryHumanReviews


def test_desktop_and_phone_reviews_are_independent_and_replayable(tmp_path):
    store = StoryHumanReviews(Receipts.open(tmp_path))
    bundle = str(uuid4())
    digest = "a" * 64
    checks = dict.fromkeys(("playback", "continuity", "sound", "subtitles", "story"), "PASS")

    def request(identifier, platform, previous=None):
        return SaveStoryHumanReview.model_validate_json(json.dumps({
            "operation_id": identifier, "review_operation_id": bundle, "bundle_sha256": digest,
            "platform": platform, "previous_operation_id": previous,
            "device": "本機測試", "watched": True, "checks": checks, "notes": "",
        }))

    def verified(operation, bundle_sha):
        assert (operation, bundle_sha) == (bundle, digest)
        return {"frames": 1728, "fps": 24, "shots": []}

    desktop, phone = str(uuid4()), str(uuid4())
    assert store.save(request(desktop, "desktop"), verified)["status"] == "APPROVED"
    assert store.save(request(phone, "phone"), verified)["status"] == "APPROVED"
    assert store.save(request(desktop, "desktop"), None) == store.get(desktop)
    assert store.save(request(str(uuid4()), "phone"), verified)["status"] == "CONFLICT"
    assert {"desktop": desktop, "phone": phone} == {
        key: row["operation_id"] for key, row in store.current(bundle, digest).items()
    }


def test_issue_time_maps_to_frozen_source_shot(tmp_path):
    store = StoryHumanReviews(Receipts.open(tmp_path))
    shot_job, provider = str(uuid4()), str(uuid4())
    payload = {"operation_id": str(uuid4()), "review_operation_id": str(uuid4()), "bundle_sha256": "a" * 64,
               "platform": "phone", "previous_operation_id": None, "device": "實體測試手機", "watched": False,
               "checks": dict.fromkeys(("playback", "continuity", "sound", "subtitles", "story"), "ISSUE"),
               "notes": "剪接處窗星位置偏移", "issue_time_ms": 42_000}

    def verified(*_):
        return {"fps": 24, "frames": 1728, "shots": [{"shot": 7, "start_frame": 1008, "end_frame": 1224,
                                                     "operation_id": shot_job, "provider_job_id": provider}]}

    request = SaveStoryHumanReview.model_validate_json(json.dumps(payload))
    observed = store.save(request, verified)
    assert observed["status"] == "NEEDS_CHANGES"
    assert observed["issue_location"] == {"shot": 7, "frame": 1008, "operation_id": shot_job, "provider_job_id": provider}
    bad = SaveStoryHumanReview.model_validate_json(json.dumps({
        **payload, "operation_id": str(uuid4()), "previous_operation_id": payload["operation_id"], "issue_time_ms": 72_000,
    }))
    with pytest.raises(ValueError, match="outside"):
        store.save(bad, verified)
