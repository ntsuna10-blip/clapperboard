"""Immutable human review receipts for a specific verified first-episode export."""
from contextlib import closing
from datetime import UTC, datetime
import json
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator

from content_index import digest_json
from episode_review import COMFY_REVIEW, FOLEY_NAME, SOURCES_NAME, current_episode_review, phone_variant
from production_plan import read_first_episode


HUMAN_REVIEW_PATH = "/api/production/first-episode/human-review"
Result = Literal["PASS", "ISSUE"]


class PlaybackChecks(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    playback: Result
    continuity: Result
    voice: Result
    subtitles: Result
    story: Result


class HumanReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    operation_id: UUID4
    previous_operation_id: UUID4 | None
    bundle_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    tried_on_phone: bool
    watched_on_phone: bool
    device: str = Field(min_length=2, max_length=80)
    checks: PlaybackChecks
    notes: str = Field(max_length=800)
    issue_time_ms: int | None = Field(default=None, ge=0, lt=88_000, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_confirmation(self):
        if not self.tried_on_phone or (self.passed and not self.watched_on_phone):
            raise ValueError("Approval requires a completed physical phone review")
        if not self.passed and not self.notes:
            raise ValueError("An issue requires a review note")
        if self.passed and self.issue_time_ms is not None:
            raise ValueError("A review time belongs to a reported issue")
        return self

    @property
    def passed(self):
        return all(value == "PASS" for value in self.checks.model_dump().values())


def issue_location(data_dir, record, time_ms):
    if record["status"] != COMFY_REVIEW:
        raise ValueError("Shot references require the verified Comfy cut")
    review = current_episode_review(data_dir)
    try:
        sources = json.loads(review.read(SOURCES_NAME, record)[1])
        plan = read_first_episode()
        if sources["source_sha256"] != plan["source_sha256"]:
            raise ValueError("The recording does not use the locked episode")
        frame = time_ms * plan["plan"]["video"]["fps"] // 1000
        shot, = (item for item in plan["plan"]["shots"] if item["start_frame"] <= frame < item["end_frame"])
        selected, = (item for item in sources["segments"] if item["shot"] == shot["number"])
        if (selected["start_frame"], selected["end_frame"]) != (shot["start_frame"], shot["end_frame"]):
            raise ValueError("The shot cut differs from the locked timeline")
        return {"time_ms": time_ms, "frame": frame, "shot": shot["number"],
                "job_id": selected["job_id"], "provider_job_id": selected["provider_job_id"]}
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("The source shot receipt is unavailable") from error


class EpisodeHumanReviews:
    def __init__(self, receipts):
        self.db_uri = receipts.db_uri
        self.data_dir = receipts.data_dir
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS episode_human_reviews_v1 (
                    operation_id TEXT PRIMARY KEY, bundle_sha256 TEXT NOT NULL,
                    request_json TEXT NOT NULL, receipt_json TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS episode_human_review_by_bundle_v1 ON episode_human_reviews_v1(bundle_sha256)")

    def connect(self):
        db = sqlite3.connect(self.db_uri + "?mode=rw", uri=True)
        db.row_factory = sqlite3.Row
        return db

    def verified_record(self):
        try:
            record = current_episode_review(self.data_dir).verified_manifest()
            if ("content_qc" not in record["technical_checks"]
                    or not {FOLEY_NAME, SOURCES_NAME} <= record["files"].keys()):
                return None
            return record
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def latest(db, bundle):
        row = db.execute("""
            SELECT receipt_json FROM episode_human_reviews_v1 WHERE bundle_sha256=? ORDER BY rowid DESC LIMIT 1
        """, (bundle,)).fetchone()
        return None if row is None else json.loads(row["receipt_json"])

    def current(self):
        record = self.verified_record()
        if record is None:
            return {"available": False}
        bundle = digest_json(record)
        try:
            phone = phone_variant(self.data_dir, record)
        except (OSError, ValueError, KeyError, TypeError):
            phone = False
        with closing(self.connect()) as db:
            return {"available": True, "bundle_sha256": bundle, "latest": self.latest(db, bundle),
                    "phone_subtitles_available": phone, "issue_location_available": record.get("status") == COMFY_REVIEW}

    def get(self, operation):
        with closing(self.connect()) as db:
            row = db.execute("SELECT receipt_json FROM episode_human_reviews_v1 WHERE operation_id=?", (operation,)).fetchone()
        return {"operation_id": operation, "status": "NOT_FOUND"} if row is None else json.loads(row["receipt_json"])

    def save(self, request):
        operation = str(request.operation_id)
        body = request.model_dump(mode="json")

        def conflict(reason):
            return {"operation_id": operation, "status": "CONFLICT", "reason": reason}

        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            same = db.execute("SELECT request_json, receipt_json FROM episode_human_reviews_v1 WHERE operation_id=?",
                              (operation,)).fetchone()
            if same is not None:
                return json.loads(same["receipt_json"]) if json.loads(same["request_json"]) == body else conflict("OPERATION_CHANGED")
            record = self.verified_record()
            bundle = digest_json(record) if record else None
            if bundle != request.bundle_sha256:
                return conflict("BUNDLE_CHANGED")
            prior = self.latest(db, bundle)
            if (prior["operation_id"] if prior is not None else None) != body["previous_operation_id"]:
                return conflict("REVIEW_UPDATED")
            location = (issue_location(self.data_dir, record, request.issue_time_ms)
                        if request.issue_time_ms is not None else None)
            record = {**body, "status": "APPROVED" if request.passed else "NEEDS_CHANGES",
                      "recorded_at": datetime.now(UTC).isoformat()}
            if location is not None:
                record["issue_location"] = location
            db.execute("INSERT INTO episode_human_reviews_v1 VALUES (?, ?, ?, ?)", (
                operation, bundle, json.dumps(body, ensure_ascii=False), json.dumps(record, ensure_ascii=False),
            ))
            return record
