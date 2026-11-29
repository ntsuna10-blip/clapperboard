"""Record a human selection after reviewing both original local H3 trials."""

import argparse
from datetime import datetime
import json
from pathlib import Path

from development.compare_pika_h3_trial import check_pair
from development.prepare_pika_h3_trial import MODE_INPUTS
from development.run_pika_h3_trial import publish_receipt


def record_review(folder, output, mode, notes):
    notes = notes.strip()
    if mode not in MODE_INPUTS or not 0 < len(notes) <= 1000:
        raise ValueError("請提供選用路線與人工看片結果。")
    pair = check_pair(folder)
    if pair["status"] != "READY_TO_COMPARE":
        raise ValueError("兩條原試鏡須先通過技術驗收。")
    selected = next(candidate for candidate in pair["candidates"] if candidate["mode"] == mode)
    review = {
        "status": "HUMAN_APPROVED_TRIAL_ROUTE",
        "recorded_at": datetime.now().astimezone().isoformat(),
        "story_operation_id": pair["story_operation_id"],
        "story_sha256": pair["story_sha256"],
        "shot": pair["shot"],
        "reviewed_trials": pair["candidates"],
        "selected_mode": mode,
        "selected_operation_id": selected["operation_id"],
        "notes": notes,
    }
    publish_receipt(output.absolute(), review)
    return review


def verify_review(folder, path):
    pair = check_pair(folder)
    if pair["status"] != "READY_TO_COMPARE":
        raise ValueError("兩條原試鏡須先通過技術驗收。")
    from episode_animatic import bounded_read

    try:
        review = json.loads(bounded_read(path.absolute(), 16_000))
    except FileNotFoundError:
        return {"status": "WAITING_FOR_HUMAN_TRIAL_REVIEW",
                "story_operation_id": pair["story_operation_id"], "story_sha256": pair["story_sha256"]}
    if not isinstance(review, dict):
        raise ValueError("人工選片收據格式不正確。")
    selected = next((candidate for candidate in pair["candidates"] if candidate["mode"] == review.get("selected_mode")), None)
    if (review.get("status") != "HUMAN_APPROVED_TRIAL_ROUTE" or selected is None
            or review.get("selected_operation_id") != selected["operation_id"]
            or review.get("reviewed_trials") != pair["candidates"]
            or not isinstance(review.get("notes"), str) or not 0 < len(review["notes"].strip()) <= 1000
            or any(review.get(field) != pair[field] for field in ("story_operation_id", "story_sha256", "shot"))):
        raise ValueError("人工選片收據與目前的原操作、素材或故事版本不一致。")
    return review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--approved-mode", choices=MODE_INPUTS, required=True)
    parser.add_argument("--notes", required=True, help="Record the human review findings")
    args = parser.parse_args()
    try:
        result = record_review(args.folder, args.output, args.approved_mode, args.notes)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps({key: result[key] for key in ("status", "selected_mode", "selected_operation_id")}))


if __name__ == "__main__":
    main()
