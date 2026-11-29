import json
from hashlib import sha256
from uuid import uuid4

import pytest

from development.compare_pika_h3_trial import check_pair
from development.prepare_pika_h3_trial import MODE_INPUTS


def write_pair(root):
    for mode, slots in MODE_INPUTS.items():
        work = root / mode
        work.mkdir()
        plan = {"mode": mode, "story_operation_id": str(uuid4()), "story_sha256": "a" * 64, "shot": 6,
                "width": 288, "height": 512, "native_frames": 124, "fps": 24, "seed": 20261119,
                "operation_id": str(uuid4()), "references": [
                    {"slot": slot, "asset_operation_id": str(uuid4()), "sha256": "b" * 64} for slot in slots
                ]}
        if mode == "ref2va":
            common = plan["story_operation_id"], plan["references"][-1]
        else:
            plan["story_operation_id"], plan["references"][0] = common
        (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")


def test_pending_pair_keeps_both_original_ids(tmp_path):
    write_pair(tmp_path)
    result = check_pair(tmp_path)
    assert result["status"] == "WAITING_FOR_TRIALS"
    assert [row["status"] for row in result["candidates"]] == ["NOT_SUBMITTED", "NOT_SUBMITTED"]
    assert len({row["operation_id"] for row in result["candidates"]}) == 2


def test_pair_rejects_mismatched_shared_frame(tmp_path):
    write_pair(tmp_path)
    path = tmp_path / "fl2va" / "plan.json"
    payload = json.loads(path.read_bytes())
    payload["references"][0]["sha256"] = "c" * 64
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="start frame"):
        check_pair(tmp_path)


def test_review_binds_both_originals_and_refuses_changed_or_pending_artifacts(tmp_path):
    from types import SimpleNamespace

    from development.record_pika_h3_trial_review import record_review
    from development.run_reference_batch import trial_review_gate

    write_pair(tmp_path)
    output = tmp_path / "review.json"
    with pytest.raises(ValueError, match="技術"):
        record_review(tmp_path, output, "fl2va", "測試確認")
    assert not output.exists()

    for mode in MODE_INPUTS:
        stage = tmp_path / mode
        plan = json.loads((stage / "plan.json").read_bytes())
        blob = mode.encode()
        (stage / "probe.mp4").write_bytes(blob)
        info = {"operation_id": plan["operation_id"], "status": "PASS_TECHNICAL", "full_decode": "PASS",
                "bytes": len(blob), "sha256": sha256(blob).hexdigest()}
        (stage / "result.json").write_text(json.dumps(info), encoding="utf-8")

    pair = check_pair(tmp_path)
    items = [(SimpleNamespace(story_operation_id=pair["story_operation_id"], source_sha256=pair["story_sha256"]), {})]
    assert trial_review_gate(items, tmp_path, output)["status"] == "WAITING_FOR_HUMAN_TRIAL_REVIEW"
    saved = record_review(tmp_path, output, "fl2va", "測試確認")
    assert trial_review_gate(items, tmp_path, output) == saved
    with pytest.raises(ValueError, match="故事版本"):
        trial_review_gate([(SimpleNamespace(story_operation_id=uuid4(), source_sha256="b" * 64), {})],
                          tmp_path, output)
    invalid = tmp_path / "wrong-review.json"
    invalid.write_text(json.dumps({**saved, "selected_operation_id": str(uuid4())}), encoding="utf-8")
    with pytest.raises(ValueError, match="原操作"):
        trial_review_gate(items, tmp_path, invalid)
    assert saved["selected_operation_id"] == check_pair(tmp_path)["candidates"][1]["operation_id"]
    assert len(saved["reviewed_trials"]) == 2
    assert json.loads(output.read_bytes()) == saved
    with pytest.raises(FileExistsError):
        record_review(tmp_path, output, "ref2va", "不同選擇")

    other = tmp_path / "changed.json"
    (tmp_path / "fl2va" / "probe.mp4").write_bytes(b"changed")
    with pytest.raises(ValueError, match="original has changed"):
        record_review(tmp_path, other, "fl2va", "測試確認")
    assert not other.exists()
