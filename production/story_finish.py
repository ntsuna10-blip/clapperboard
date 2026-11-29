"""Resume the final stages of an approved story cut through one local operation."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
from typing import Annotated
from uuid import uuid4
from wave import Error as WaveError

from pydantic import Field, UUID4

from content_index import digest_json
from episode_animatic import bounded_read
from local_media_review import Check
from production.assemble_story_cut import guarded_assembly, require_usable_review
from production.story_repair import repair, require_original_sound
from story_cut import Cut, check
from story_draft import Record
from story_review import bundle_dir, read_file, read_receipt
from vision_batches import VisionBatch, read_batch, vision_worker_lock
from production.execution_phase import production_hold


FINISH_PATH = "/api/story-finishes"
ACTIVE = ("QUEUED", "WAITING_FOR_HOST", "WAITING_FOR_DAYLIGHT", "DISK_SPACE_LIMIT", "WAITING_FOR_VISION",
          "WAITING_FOR_APPROVED_RETAKE", "WAITING_FOR_LOCAL_INPUT")
VISION_PENDING = {"BUSY", "QUEUED", "RUNNING", "WAITING_INITIAL", "WAITING_REFINEMENT",
                  "REFINING", "PENDING_RECONCILIATION"}


class FinishRequest(Record):
    operation_id: UUID4
    cut_operation_id: UUID4
    audio_dir: Annotated[str, Field(min_length=1, max_length=320)]
    audio_receipt_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    checks: Annotated[list[Check], Field(min_length=1, max_length=500)]
    requires_human: bool = Field(default=False, exclude_if=lambda value: not value)
    automatic_review: bool = Field(default=False, exclude_if=lambda value: not value)


class StoryFinishes:
    def __init__(self, data_dir, jobs, cuts, vision, *, refinement_cpu=False):
        self.data = Path(data_dir).resolve(strict=True)
        self.jobs = jobs
        self.cuts = cuts
        self.vision = vision
        self.refinement_cpu = refinement_cpu
        with closing(self.jobs.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS story_finishes_v1 (
                operation_id TEXT PRIMARY KEY, request_digest TEXT NOT NULL UNIQUE,
                request TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL)""")

    def sound(self, request):
        relative = Path(request["audio_dir"])
        if relative.anchor or not relative.parts or any(part == ".." for part in relative.parts):
            raise ValueError("Expected an audio folder inside the selected local data root")
        folder = self.data / relative
        resolved = folder.resolve(strict=True)
        if not resolved.is_relative_to(self.data) or resolved != folder:
            raise ValueError("The audio folder must not leave the selected local data root")
        receipt = json.loads(bounded_read(folder / "audio-receipt.json", 128 * 1024))
        if digest_json(receipt) != request["audio_receipt_sha256"]:
            raise ValueError("The original audio receipt changed")
        return folder

    def submit(self, request):
        if not request.automatic_review and len(request.checks) > 12:
            raise ValueError("Manual delivery accepts at most 12 quality checks")
        payload = request.model_dump(mode="json")
        operation = payload.pop("operation_id")
        fingerprint = digest_json(payload)
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT request_digest,status,result FROM story_finishes_v1 WHERE operation_id=?",
                             (operation,)).fetchone()
            if row:
                return (json.loads(row[2]) | {"status": row[1]}) if row[0] == fingerprint else {
                    "operation_id": operation, "status": "CONFLICT"}
            row = db.execute("SELECT status,result FROM story_finishes_v1 WHERE request_digest=?",
                             (fingerprint,)).fetchone()
            if row:
                return json.loads(row[1]) | {"status": row[0]}
            if hold := production_hold(self.data, work_id=operation):
                return {**hold, "operation_id": operation}
            # The immutable request and child operation IDs precede any work.
            result = {"operation_id": operation, "cut_operation_id": payload["cut_operation_id"],
                      "review_operation_id": str(uuid4()), "vision_operation_id": str(uuid4()),
                      "repair_ids": {"cut_operation_id": str(uuid4()), "review_operation_id": str(uuid4()),
                                     "vision_operation_id": str(uuid4())}}
            db.execute("INSERT INTO story_finishes_v1 VALUES (?,?,?,'QUEUED',?)",
                       (operation, fingerprint, json.dumps(payload, ensure_ascii=False), json.dumps(result)))
        return result | {"status": "QUEUED"}

    def get(self, operation):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT status,result FROM story_finishes_v1 WHERE operation_id=?",
                             (operation,)).fetchone()
        return (json.loads(row[1]) | {"status": row[0]}) if row else {"operation_id": operation, "status": "UNKNOWN"}

    def save_state(self, result, status):
        with closing(self.jobs.connect()) as db, db:
            db.execute("UPDATE story_finishes_v1 SET status=?,result=? WHERE operation_id=?",
                       (status, json.dumps(result, ensure_ascii=False), result["operation_id"]))

    def approve_human(self, operation, bundle_sha256, review_sha256):
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,result FROM story_finishes_v1 WHERE operation_id=?",
                             (operation,)).fetchone()
            if row is None:
                raise ValueError("找不到原交付操作")
            result = json.loads(row[1])
            if (result.get("bundle_sha256") != bundle_sha256 or not result.get("requires_human")
                    or row[0] not in {"WAITING_FOR_HUMAN_REVIEW", "READY_FOR_DELIVERY"}):
                raise ValueError("原交付版本尚未通過技術驗片")
            review = read_receipt(self.data, result["review_operation_id"])
            require_usable_review(review)
            if digest_json(review) != bundle_sha256:
                raise ValueError("原交付包已變更")
            for name in review["files"]:
                read_file(self.data, result["review_operation_id"], name, receipt=review)
            if result.get("human_review_sha256", review_sha256) != review_sha256:
                raise ValueError("已核准交付的人工驗片收據已變更")
            result["human_review_sha256"] = review_sha256
            db.execute("UPDATE story_finishes_v1 SET status='READY_FOR_DELIVERY', result=? WHERE operation_id=?",
                       (json.dumps(result, ensure_ascii=False), operation))
        return result | {"status": "READY_FOR_DELIVERY"}

    def require_vision_request(self, expected):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT request FROM vision_batches_v1 WHERE operation_id=?",
                             (str(expected.operation_id),)).fetchone()
        # The original batch may already have been admitted on a different device before restart.
        if row is None or VisionBatch.model_validate_json(row[0]).model_copy(update={"cpu": expected.cpu}) != expected:
            raise ValueError("The original vision operation is bound to a different request")

    def advance(self, operation):
        if production_hold(self.data, work_id=operation):
            return
        # The lock is scoped to this delivery and is released by Windows on process exit.
        folder = self.data / "story-finish-locks" / operation
        folder.mkdir(parents=True, exist_ok=True)
        with vision_worker_lock(folder) as acquired:
            if not acquired:
                return
            with closing(self.jobs.connect("ro")) as db:
                row = db.execute("SELECT request,status,result FROM story_finishes_v1 WHERE operation_id=?",
                                 (operation,)).fetchone()
            if row is None or row[1] not in ACTIVE:
                return
            request, result = json.loads(row[0]), json.loads(row[2])
            previous = result.copy()
            result.pop("reason", None)
            try:
                status = self.finish(request, result)
            except (TimeoutError, subprocess.TimeoutExpired, PermissionError, FileNotFoundError) as error:
                result["reason"] = str(error)[:360]
                status = "WAITING_FOR_LOCAL_INPUT"
            except (OSError, ValueError, KeyError, EOFError, WaveError, subprocess.SubprocessError) as error:
                result["reason"] = str(error)[:360]
                status = "BLOCKED"
            if status != row[1] or result != previous:
                self.save_state(result, status)

    def inspect_picture(self, request, result, vision):
        from production.story_queue import child_id

        root_id = result["vision_operation_id"]
        checks = request["checks"]
        source = {"kind": "story", "review_operation_id": result["review_operation_id"],
                  "bundle_sha256": result["bundle_sha256"]}
        for offset in range(0, len(checks), 12):
            operation = child_id(root_id, f"final:{offset}") if offset else root_id
            plan = {"source": source, "checks": checks[offset:offset + 12]}
            spec = VisionBatch.model_validate_json(json.dumps({
                "operation_id": operation, "policy": "two_stage", "media": plan, "cpu": self.refinement_cpu,
            }))
            current = vision if offset == 0 and vision is not None else read_batch(self.data, operation)
            if current["status"] == "UNKNOWN":
                current = self.vision.submit(spec)
            if current["status"] != "REVIEW_READY":
                return current, operation, plan["checks"]
            disposition = current.get("review", {}).get("disposition")
            if disposition in {"CONFIRMED_ISSUE", "NO_FLAG"}:
                self.require_vision_request(spec)
            if disposition != "NO_FLAG":
                return current, operation, plan["checks"]
        return current, operation, plan["checks"]

    def finish(self, request, result):
        review_id, vision_id = result["review_operation_id"], result["vision_operation_id"]
        assembled = "bundle_sha256" in result
        vision = read_batch(self.data, vision_id) if assembled else None
        if vision is not None and vision["status"] in VISION_PENDING:
            result["vision_status"] = vision["status"]
            return "WAITING_FOR_VISION"
        cut = self.cuts.get(result["cut_operation_id"])
        if cut["status"] != "SAVED" or cut.get("preflight", {}).get("status") != "CUT_READY":
            result["reason"] = "The original cut must contain all approved, verified shots"
            return "BLOCKED"
        folder = self.sound(request)
        selection = Cut.model_validate_json(json.dumps({key: cut[key] for key in ("story_operation_id", "selected")}))
        if not assembled:
            output = bundle_dir(self.data, review_id)
            review = guarded_assembly(self.data, selection, folder, output, saved_cut=cut,
                              review_id=review_id, reuse_segments=True,
                              **({"styled": True} if request.get("requires_human") or request.get("automatic_review") else {}))
            stage = review["status"]
            if stage != "ASSEMBLED_FOR_REVIEW":
                result["assembly_status"] = stage
                if review.get("blockers"):
                    result["reason"] = review["blockers"][0]
                return stage if stage in ACTIVE else "BLOCKED"
            result["bundle_sha256"] = digest_json(review)
        else:
            review = read_receipt(self.data, review_id)
            if digest_json(review) != result["bundle_sha256"]:
                raise ValueError("The original review receipt changed after assembly")
        require_usable_review(review)
        if request.get("automatic_review") and any(
            not any(shot["start_frame"] <= item["frame"] < shot["end_frame"] for item in request["checks"])
            for shot in cut["preflight"]["shots"]
        ):
            raise ValueError("Automatic delivery requires quality checks for every selected shot")
        vision, vision_id, inspected = self.inspect_picture(request, result, vision)
        result["vision_status"] = vision["status"]
        if vision["status"] in VISION_PENDING:
            return "WAITING_FOR_VISION"
        decision = vision.get("review", {}).get("disposition")
        result["vision_disposition"] = decision
        if vision["status"] == "REVIEW_READY" and decision in {"CONFIRMED_ISSUE", "NO_FLAG"}:
            report = cut["preflight"]
            if (review["cut_operation_id"] != cut["operation_id"]
                    or any(review[key] != report[key] for key in ("story_operation_id", "story_sha256", "shots"))
                    or check(self.data, selection) != report):
                raise ValueError("The original cut no longer matches its verified sources")
            require_original_sound(self.data, review_id, folder)
        if request.get("automatic_review"):
            for name in review["files"]:
                read_file(self.data, review_id, name, receipt=review)
            result["preview_files"] = review["files"]
        if decision == "CONFIRMED_ISSUE" and vision["status"] == "REVIEW_READY" and "prior_cut" not in result:
            ids = result["repair_ids"]
            replacement = repair(self.data, review_id, vision_id, ids["cut_operation_id"])
            result["repair_status"] = replacement["status"]
            if replacement["status"] == "WAITING_FOR_APPROVED_RETAKE":
                if request.get("automatic_review"):
                    result.update(reason="Local quality found a defect in the verified preview",
                                  review_timecodes_ms=sorted({
                                      item["frame"] * 1000 // cut["preflight"]["fps"] for item in inspected
                                  }))
                result["missing_shots"] = replacement["missing_shots"]
                return "WAITING_FOR_APPROVED_RETAKE"
            result.pop("missing_shots", None)
            if replacement["status"] == "REPAIR_SELECTION_SAVED":
                keys = ("cut_operation_id", "review_operation_id", "vision_operation_id", "bundle_sha256")
                result["prior_cut"] = {key: result[key] for key in keys}
                result.pop("bundle_sha256")
                result.pop("preview_files", None)
                result.update(ids)
                return "QUEUED"
        if decision != "NO_FLAG" or vision["status"] != "REVIEW_READY":
            if request.get("automatic_review"):
                result["reason"] = "Local quality evidence did not clear the original preview"
                result["review_timecodes_ms"] = sorted({
                    item["frame"] * 1000 // cut["preflight"]["fps"]
                    for item in inspected
                })
            return "PREVIEW_NEEDS_REVIEW"
        freezes = review["technical_checks"].get("suspected_freeze_intervals_ms", [])
        if freezes:
            if request.get("automatic_review"):
                result.update(reason="Suspected freeze in the verified preview",
                              review_timecodes_ms=[start for start, _ in freezes])
            result["suspected_freeze_intervals_ms"] = freezes
            return "PREVIEW_NEEDS_REVIEW"
        for name in review["files"]:
            read_file(self.data, review_id, name, receipt=review)
        result["files"] = review["files"]
        if "segment_work" in review:
            result["segment_work"] = review["segment_work"]
        if request.get("requires_human"):
            result["requires_human"] = True
            return "WAITING_FOR_HUMAN_REVIEW"
        return "READY_FOR_DELIVERY"

    def run(self, stop, interval=2, *, queue=None):
        while not stop.is_set():
            try:
                with closing(self.jobs.connect("ro")) as db:
                    placeholders = ",".join("?" for _ in ACTIVE)
                    pending = db.execute("SELECT operation_id FROM story_finishes_v1 "
                                         f"WHERE status IN ({placeholders}) ORDER BY rowid", ACTIVE).fetchall()
                for row in pending:
                    if stop.is_set():
                        break
                    if queue is None or not queue.owns_finish(row[0]):
                        self.advance(row[0])
            except (OSError, sqlite3.Error):
                # The stored request is still available for reconciliation.
                pass
            stop.wait(interval)
