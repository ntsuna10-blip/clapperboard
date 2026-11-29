"""Version-specific human playback checks for an adopted-story review."""
from contextlib import closing
from datetime import UTC, datetime
import json
import sqlite3
from typing import Literal

from pydantic import Field, UUID4, model_validator

from story_draft import Record


STORY_HUMAN_REVIEW_PATH = "/api/story-human-reviews"
Result = Literal["PASS", "ISSUE"]


class StoryChecks(Record):
    playback: Result
    continuity: Result
    sound: Result
    subtitles: Result
    story: Result


class SaveStoryHumanReview(Record):
    operation_id: UUID4
    review_operation_id: UUID4
    bundle_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    previous_operation_id: UUID4 | None
    platform: Literal["desktop", "phone"]
    device: str = Field(min_length=2, max_length=80)
    watched: bool
    checks: StoryChecks
    notes: str = Field(max_length=800)
    issue_time_ms: int | None = Field(default=None, ge=0)

    @property
    def passed(self):
        return all(value == "PASS" for value in self.checks.model_dump().values())

    @model_validator(mode="after")
    def check_confirmation(self):
        if self.passed and (not self.watched or self.issue_time_ms is not None):
            raise ValueError("Approval requires complete playback and no issue time")
        if not self.passed and not self.notes:
            raise ValueError("A reported issue needs a note")
        return self


class StoryHumanReviews:
    def __init__(self, receipts):
        self.db_uri = receipts.db_uri
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS story_human_reviews_v1 (
                    operation_id TEXT PRIMARY KEY NOT NULL, review_operation_id TEXT NOT NULL,
                    bundle_sha256 TEXT NOT NULL, platform TEXT NOT NULL,
                    request_json TEXT NOT NULL, receipt_json TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS story_human_reviews_bundle_v1
                ON story_human_reviews_v1(review_operation_id, bundle_sha256, platform)
            """)

    def connect(self, mode="rw"):
        return sqlite3.connect(self.db_uri + "?mode=" + mode, uri=True)

    @staticmethod
    def latest(db, review, digest, platform):
        row = db.execute("""
            SELECT receipt_json FROM story_human_reviews_v1
            WHERE review_operation_id=? AND bundle_sha256=? AND platform=? ORDER BY rowid DESC LIMIT 1
        """, (review, digest, platform)).fetchone()
        return json.loads(row[0]) if row else None

    def current(self, review, digest):
        with closing(self.connect("ro")) as db:
            db.execute("BEGIN")
            return {platform: self.latest(db, review, digest, platform) for platform in ("desktop", "phone")}

    def get(self, operation):
        with closing(self.connect("ro")) as db:
            row = db.execute("SELECT receipt_json FROM story_human_reviews_v1 WHERE operation_id=?", (operation,)).fetchone()
        return json.loads(row[0]) if row else {"status": "UNKNOWN", "operation_id": operation}

    def save(self, request, verify_bundle):
        body = request.model_dump(mode="json")
        operation = body["operation_id"]
        review, digest, platform = (body[key] for key in ("review_operation_id", "bundle_sha256", "platform"))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            same = db.execute("""
                SELECT request_json, receipt_json FROM story_human_reviews_v1 WHERE operation_id=?
            """, (operation,)).fetchone()
            if same is not None:
                if json.loads(same[0]) == body:
                    return json.loads(same[1])
                return {"status": "CONFLICT", "operation_id": operation, "message": "原操作 ID 已保存其他驗收。"}
            previous = self.latest(db, review, digest, platform)
            if body["previous_operation_id"] != (previous["operation_id"] if previous else None):
                return {"status": "CONFLICT", "operation_id": operation, "message": "此裝置已有新版驗收，請重新查詢。"}
            review_bundle = verify_bundle(review, digest)
            location = None
            if request.issue_time_ms is not None:
                frame = request.issue_time_ms * review_bundle["fps"] // 1000
                match = next((shot for shot in review_bundle["shots"]
                              if shot["start_frame"] <= frame < shot["end_frame"]), None)
                if match is None:
                    raise ValueError("Issue time is outside the verified storyboard")
                location = {key: match[key] for key in ("shot", "operation_id", "provider_job_id")}
                location["frame"] = frame
            result = {**body, "status": "APPROVED" if request.passed else "NEEDS_CHANGES",
                      "recorded_at": datetime.now(UTC).isoformat(), "issue_location": location}
            db.execute("INSERT INTO story_human_reviews_v1 VALUES (?,?,?,?,?,?)", (
                operation, review, digest, platform, json.dumps(body, ensure_ascii=False),
                json.dumps(result, ensure_ascii=False),
            ))
            return result
