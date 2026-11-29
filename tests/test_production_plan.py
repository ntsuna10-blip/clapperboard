import hashlib

import pytest
from pydantic import ValidationError

from production_plan import PLAN_PATH, ProductionPlan, read_first_episode


def test_episode_matches_script_timing_and_rejects_a_single_frame_gap():
    receipt = read_first_episode()
    assert receipt["source_sha256"] == hashlib.sha256(PLAN_PATH.read_bytes()).hexdigest()
    plan = receipt["plan"]
    starts = [0, 4, 10, 16, 23, 29, 35, 40, 46, 57, 63, 68, 75, 80, 85]
    assert [shot["start_frame"] for shot in plan["shots"]] == [second * 24 for second in starts]
    assert plan["shots"][-1]["end_frame"] == 88 * 24
    assert plan["trial_shots"] == [8, 9, 11, 14]
    plan["shots"][8]["start_frame"] += 1
    with pytest.raises(ValidationError, match="Shots must be sequential and contiguous"):
        ProductionPlan.model_validate(plan)
