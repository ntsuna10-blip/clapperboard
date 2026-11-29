from copy import deepcopy

import pytest

from content_index import digest_json
from production.story_repair import confirmed_shots, freeze_locations, replacement_selection
from story_review import VIDEO_NAME


def story():
    return {
        "fps": 24, "review_operation_id": "fixture", "files": {VIDEO_NAME: "picture"},
        "technical_checks": {"suspected_freeze_intervals_ms": [[1050, 1500]]},
        "shots": [
            {"shot": 1, "operation_id": "first", "provider_job_id": "one", "start_frame": 0, "end_frame": 24},
            {"shot": 2, "operation_id": "second", "provider_job_id": "two", "start_frame": 24, "end_frame": 48},
        ],
    }


def test_only_confirmed_shot_changes_and_original_ids_are_retained():
    film = story()
    assert [row["shot"] for row in freeze_locations(film)] == [2]
    source = {"kind": "story", "review_operation_id": "fixture", "bundle_sha256": digest_json(film)}
    vision = {"status": "REVIEW_READY", "review": {"disposition": "CONFIRMED_ISSUE",
              "items": [{"source": source, "frame": 30, "media_sha256": "picture",
                         "refinement": {"status": "CONFIRMED_ISSUE"}}]}}
    bad = confirmed_shots(film, vision)
    assert bad == {2}
    original = [{key: row[key] for key in ("shot", "operation_id", "provider_job_id")} for row in film["shots"]]
    candidates = {"shots": [{"shot": 2, "candidates": [
        {"status": "SPEC_MATCH", "operation_id": "second", "provider_job_id": "two"},
        {"status": "STALE_ASSET_SELECTION", "operation_id": "old", "provider_job_id": "old"},
        {"status": "SPEC_MATCH", "operation_id": "new", "provider_job_id": "fresh"},
    ]}]}
    selected, missing = replacement_selection(original, candidates, bad)
    assert not missing
    assert selected[0] == original[0]
    assert selected[1] == {"shot": 2, "operation_id": "new", "provider_job_id": "fresh"}
    assert original[1]["provider_job_id"] == "two"
    candidates["shots"][0]["candidates"].pop()
    assert replacement_selection(original, candidates, bad)[1] == [2]
    other = deepcopy(film)
    other["files"][VIDEO_NAME] = "changed"
    with pytest.raises(ValueError, match="exact review version"):
        confirmed_shots(other, vision)


def test_repair_keeps_original_request_binding(tmp_path):
    from uuid import uuid4

    from job_queue import JobQueue
    from production.story_repair import bind_repair
    from receipts import Receipts
    from story_cut import CutReceipts

    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    CutReceipts(jobs)
    repair_id = str(uuid4())
    chosen = [{"shot": 1, "operation_id": "old workflow", "provider_job_id": "same provider"}]
    assert bind_repair(jobs, repair_id, "first evidence") is None
    assert bind_repair(jobs, repair_id, "first evidence", chosen) == chosen
    assert bind_repair(jobs, repair_id, "first evidence", []) == chosen
    with pytest.raises(ValueError, match="different evidence"):
        bind_repair(jobs, repair_id, "changed evidence", chosen)
