"""Resume one previously rejected cue without replacing its original receipts."""
from contextlib import closing
from hashlib import sha256
import json
import re
from stat import S_ISDIR
from uuid import UUID

from episode_library import plain_entry
from production.dialogue_window import capacity_ms
from production.story_queue import AUDIO_DIR, QueueRecipe, body_json, child_id, verify_snapshot
from production.yoko_story import read_file
from vision_batches import vision_worker_lock


def take_directory(index):
    return f"recoveries/{index:04d}"


def recovered_take(folder, operation, index, failed, window_ms=None):
    from production.queue_voice import MAX_TAKE, pcm

    root = f"{AUDIO_DIR}/{take_directory(index)}"
    if not (folder / root / "receipt.json").exists():
        return None
    record = json.loads(read_file(folder, f"{root}/receipt.json", 65536))
    if (record["work_operation_id"] != operation or record["failed_binding"] != failed
            or record["operation_id"] != child_id(operation, f"voice:recovery:{index}:{record['audio_sha256']}")):
        raise ValueError("Recovered dialogue no longer matches the failed cue")
    for attempt in range(2):
        original_id = child_id(operation, f"voice:{index}:{attempt}")
        read_file(folder, f"{AUDIO_DIR}/takes/{index:04d}-{attempt}/receipt.json", 65536,
                  record["evidence"]["original_receipt_sha256"][original_id])
    limit = window_ms if window_ms is not None else failed.get("window_ms", failed["limit_ms"])
    if record.get("window_ms", limit) != limit:
        raise ValueError("Recovered dialogue no longer matches the admissible window")
    samples = pcm(read_file(folder, f"{root}/candidate.wav", MAX_TAKE, record["audio_sha256"]), "recovered dialogue")
    if (not any(samples) or len(samples) % 960 or len(samples) != record["duration_ms"] * 96
            or record["duration_ms"] > limit):
        raise ValueError("Recovered dialogue is outside its admissible window")
    return record, samples


def resume(queue, operation, proof, audio):
    from production.queue_voice import MAX_TAKE, pcm, publish, take_binding

    operation = str(UUID(operation))
    folder = queue.folder(operation)
    if len(audio) > MAX_TAKE:
        raise ValueError("Recovery audio exceeds the queue take size limit")
    pins = ("dual_asr_sha256", "third_asr_sha256", "transform_sha256", "signal_sha256")
    if proof.get("scope") != "VERIFIED_DIALOGUE_RECOVERY" or any(
        not re.fullmatch(r"[a-f0-9]{64}", proof.get(name, "")) for name in pins
    ):
        raise ValueError("Missing verified dialogue recovery evidence")
    if plain_entry(folder, S_ISDIR) is None:
        raise ValueError("Queue snapshot directory is unavailable")
    with vision_worker_lock(folder) as owned, closing(queue.jobs.connect()) as db, db:
        if not owned:
            raise ValueError("The original work is active")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()
        if row is None or proof["work_operation_id"] != operation or row["batch_id"] != proof["batch_id"]:
            raise ValueError("Recovery does not match the released work")
        frozen = row["request"]
        if sha256(frozen.encode()).hexdigest() != proof["source_request_sha256"]:
            raise ValueError("The original request changed")
        request = json.loads(frozen)
        recipe = QueueRecipe.model_validate_json(body_json(request["recipe"]))
        failed_id = proof["failed_dialogue_operation_id"]
        index = next((i for i in range(len(recipe.dialogue)) if child_id(operation, f"voice:{i}:1") == failed_id), None)
        if index is None:
            raise ValueError("Recovery does not identify a failed second attempt")
        cue = recipe.dialogue[index]
        card = recipe.characters[cue.speaker]
        story = recipe.story(operation)
        shot = story.draft.shots[cue.shot - 1]
        admissible = capacity_ms(cue, shot, story.draft.fps, dialogue=recipe.dialogue)
        digest = sha256(audio).hexdigest()
        samples = pcm(audio, "recovered dialogue")
        duration = len(samples) // 96
        if (digest != proof["candidate_sha256"] or not any(samples) or len(samples) % 960
                or duration != proof["duration_ms"] or type(proof["cue_revision_required"]) is not bool
                or proof["candidate_cue_ms"] != [cue.start_ms, cue.start_ms + duration]
                or duration > admissible or proof["shot"] != cue.shot
                or proof["reference_audio_sha256"] != card.reference_audio.sha256):
            raise ValueError("Recovery must fit the shot-local cue window and match its voice and evidence")
        binding = take_binding(operation, index, 1, cue, card)
        recovery = child_id(operation, f"voice:recovery:{index}:{digest}")
        record = {"work_operation_id": operation, "operation_id": recovery, "failed_binding": binding,
                  "audio_sha256": digest, "duration_ms": duration, "window_ms": admissible, "evidence": proof}
        if existing := recovered_take(folder, operation, index, binding, admissible):
            if existing[0] != record:
                raise ValueError("This cue already has a different recovery")
            if row["status"] != "BLOCKED" or f"dialogue operation {failed_id}:" not in json.loads(row["detail"]).get("reason", ""):
                return {"status": "ALREADY_STAGED", "operation_id": operation, "recovery_id": recovery}
        if (row["status"] != "BLOCKED"
                or f"dialogue operation {failed_id}:" not in json.loads(row["detail"]).get("reason", "")
                or db.execute("SELECT 1 FROM story_runs_v1 WHERE operation_id=?", (operation,)).fetchone()):
            raise ValueError("Work is no longer blocked at the requested dialogue")
        verify_snapshot(folder, request)
        for attempt in range(2):
            expected = take_binding(operation, index, attempt, cue, card)
            path = f"{AUDIO_DIR}/takes/{index:04d}-{attempt}/receipt.json"
            rejected = json.loads(read_file(folder, path, 65536, proof["original_receipt_sha256"][expected["operation_id"]]))
            if rejected["binding"] != expected or rejected["status"] != "REJECTED":
                raise ValueError("Original rejected dialogue receipt changed")
        root = folder / AUDIO_DIR / take_directory(index)
        root.mkdir(parents=True, exist_ok=True)
        if plain_entry(root, S_ISDIR) is None or root.resolve() != root:
            raise ValueError("Invalid recovery folder")
        publish(root / "candidate.wav", audio)
        publish(root / "receipt.json", body_json(record))
        db.execute("UPDATE story_queue_works_v1 SET status='RELEASED',detail=? WHERE id=?",
                   (body_json({"dialogue_recovery_id": recovery, "dialogue_operation_id": failed_id}).decode(), operation))
    return {"status": "RELEASED", "operation_id": operation, "recovery_id": recovery}
