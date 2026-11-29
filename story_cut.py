"""Verify that selected Comfy receipts cover an adopted story's full timeline."""
from contextlib import closing
import json

from pydantic import Field, UUID4

from comfy_reconcile import json_sha256
from content_index import digest_json
from job_queue import COMFY_NAMESPACE, JobQueue
from story_draft import Record
from story_production import read_source
from video_conform import conform_indices


class Segment(Record):
    shot: int = Field(ge=1, le=30)
    operation_id: UUID4
    provider_job_id: UUID4


class Cut(Record):
    story_operation_id: UUID4
    selected: list[Segment] = Field(max_length=30)


class SaveCut(Cut):
    operation_id: UUID4
    replaces: UUID4 | None


STORY_CUT_PATH = "/api/story-cuts"


class CutReceipts:
    def __init__(self, jobs):
        self.jobs = jobs
        with closing(jobs.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS story_cuts_v1 (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    story_operation_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    receipt TEXT NOT NULL,
                    UNIQUE(story_operation_id, revision)
                )
            """)

    @staticmethod
    def latest(db, source):
        return db.execute("""
            SELECT operation_id, revision FROM story_cuts_v1
            WHERE story_operation_id=? ORDER BY revision DESC LIMIT 1
        """, (source,)).fetchone()

    def head(self, source):
        with closing(self.jobs.connect("ro")) as db:
            row = self.latest(db, source)
            return row["operation_id"] if row else None

    def get(self, operation):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT receipt FROM story_cuts_v1 WHERE operation_id=?", (operation,)).fetchone()
        return json.loads(row[0]) if row else {"status": "UNKNOWN", "operation_id": operation}

    def save(self, request):
        payload = request.model_dump(mode="json")
        payload["selected"].sort(key=lambda item: item["shot"])
        fingerprint = digest_json(payload)
        operation, source, replaces = (payload[key] for key in ("operation_id", "story_operation_id", "replaces"))
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT request_sha256, receipt FROM story_cuts_v1 WHERE operation_id=?
            """, (operation,)).fetchone()
            if row:
                if row[0] == fingerprint:
                    return json.loads(row[1])
                return {"status": "CONFLICT", "operation_id": operation, "message": "原操作 ID 已保存其他選片。"}
            head = self.latest(db, source)
            current = head["operation_id"] if head else None
            if current != replaces:
                return {"status": "STALE_CUT", "operation_id": operation, "current_operation_id": current,
                        "message": "選片已有更新，請重新讀取目前版本。"}
            report = check_in_transaction(self.jobs, db, request)
            if report["status"] not in {"CUT_READY", "CUT_INCOMPLETE"}:
                return report
            rejected = [shot for shot in report["shots"] if shot["status"] not in {"READY", "NO_SELECTION"}]
            if rejected:
                return {"status": "INVALID_SELECTION", "operation_id": operation,
                        "message": "有影片不符合正片規格、素材已過期，或無法核對原片。", "shots": rejected}
            revision = head["revision"] + 1 if head else 1
            receipt = {**payload, "revision": revision, "status": "SAVED", "preflight": report}
            db.execute("INSERT INTO story_cuts_v1 VALUES (?,?,?,?,?)", (
                operation, source, revision, fingerprint, json.dumps(receipt, ensure_ascii=False),
            ))
            return receipt


def check_selected(job, source, draft, shot, provider, assets, *, require_available=True):
    op = job["operation_id"]
    snapshot = job.get("snapshot", {})
    trial = snapshot.get("story_trial", {})
    attempt = next((attempt for attempt in job.get("node_attempts", ()) if attempt["provider_job_id"] == provider), {})
    if (snapshot.get("story_operation_id"), trial.get("source_sha256"), trial.get("number")) != (
        source["story_operation_id"], source["story_sha256"], shot.number,
    ):
        return {"shot": shot.number, "status": "WRONG_STORY_OR_SHOT", "operation_id": op}
    if any(assets.get(slot, {}).get("operation_id") != pin["operation_id"]
           for slot, pin in trial.get("assets", {}).items()):
        return {"shot": shot.number, "status": "STALE_ASSET_SELECTION", "operation_id": op}
    clip = attempt.get("artifact", {})
    if (job["status"] not in {"COMPLETED", "ARCHIVED"} or attempt.get("status") != "SUCCEEDED"
            or attempt.get("adapter") != COMFY_NAMESPACE
            or (clip.get("provider_job_id"), clip.get("sha256"), clip.get("full_decode")) != (
                provider, attempt.get("evidence_sha256"), "PASS")
            or not clip.get("sha256")):
        return {"shot": shot.number, "status": "UNVERIFIED_CLIP", "operation_id": op}
    if require_available and not attempt.get("artifact_available"):
        return {"shot": shot.number, "status": "UNAVAILABLE_CLIP", "operation_id": op}
    video = clip["video"]
    required = shot.end_frame - shot.start_frame
    if video["frames"] < required:
        return {"shot": shot.number, "status": "CLIP_TOO_SHORT", "operation_id": op,
                "source_frames": video["frames"], "required_frames": required}
    width, height = map(int, draft.aspect_ratio.split(":"))
    if video["fps"] != draft.fps or video["width"] * height != video["height"] * width:
        return {"shot": shot.number, "status": "VIDEO_SPEC_MISMATCH", "operation_id": op}
    conform = {}
    if trial.get("video_route", {}).get("model") == "pika-h3-flex":
        route = trial["video_route"]
        if required < 2 or (video["frames"], video["width"], video["height"], video["fps"]) != (
            route["native_frames"], route["width"], route["height"], route["fps"],
        ):
            return {"shot": shot.number, "status": "VIDEO_SPEC_MISMATCH", "operation_id": op}
        conform = {"conform_index_sha256": json_sha256(conform_indices(video["frames"], required))}
    return {"shot": shot.number, "status": "READY", "operation_id": op, "provider_job_id": provider,
            "source_sha256": clip["sha256"], "source_spec": video, "plan_sha256": snapshot["plan_sha256"],
            "provider_evidence_sha256": attempt["evidence_sha256"],
            "assets": {slot: {"operation_id": pin["operation_id"], "sha256": pin["asset"]["sha256"],
                              "rights": pin["rights"], "generation": pin.get("generation")}
                       for slot, pin in trial["assets"].items()}, "start_frame": shot.start_frame,
            "end_frame": shot.end_frame, "used_frames": required, **conform}


def check(data, selection):
    jobs = JobQueue((data / "receipts.sqlite3").resolve(strict=True).as_uri())
    with closing(jobs.connect("ro")) as db:
        db.execute("BEGIN")
        return check_in_transaction(jobs, db, selection)


def check_in_transaction(jobs, db, selection):
    operation = str(selection.story_operation_id)
    source, draft = read_source(db, operation)
    if draft is None:
        return source
    assets = jobs.story_production.preflight(db, operation)["assets"]
    selected = {item.shot: item for item in selection.selected}
    if (len(selected) != len(selection.selected) or set(selected) - {shot.number for shot in draft.shots}
            or len({item.provider_job_id for item in selection.selected}) != len(selected)):
        raise ValueError("Select at most one distinct generation attempt for each storyboard shot")
    results = [check_selected(jobs.get(str(selected[shot.number].operation_id)), source, draft, shot,
                              str(selected[shot.number].provider_job_id), assets) if shot.number in selected
               else {"shot": shot.number, "status": "NO_SELECTION"} for shot in draft.shots]
    count = sum(row["status"] == "READY" for row in results)
    return {**source, "status": "CUT_READY" if count == len(results) else "CUT_INCOMPLETE",
            "frames": draft.total_frames, "fps": draft.fps, "aspect_ratio": draft.aspect_ratio,
            "shots_ready": count, "shots": results}


def inventory(jobs, operation, *, verify_shots=()):
    with closing(jobs.connect("ro")) as db:
        db.execute("BEGIN")
        source, draft = read_source(db, operation)
        if draft is None:
            return source
        assets = jobs.story_production.preflight(db, operation)["assets"]
        candidates = db.execute("""
            WITH candidates AS (
                SELECT operation_id, provider_job_id, json_extract(snapshot, '$.story_trial.number') AS shot,
                       row_number() OVER (
                           PARTITION BY json_extract(snapshot, '$.story_trial.number')
                           ORDER BY production_queue_v1.created_at DESC, node_dispatch_v1.sequence DESC
                       ) AS rank
                FROM production_queue_v1
                JOIN node_dispatch_v1 ON job_id=operation_id
                JOIN verified_artifacts_v1 USING (provider_job_id)
                WHERE production_queue_v1.status IN ('COMPLETED', 'ARCHIVED') AND node_dispatch_v1.status='SUCCEEDED'
                  AND namespace=? AND json_extract(snapshot, '$.story_operation_id')=?
            )
            SELECT operation_id, provider_job_id, shot FROM candidates
            WHERE rank <= 4 ORDER BY shot, rank
        """, (COMFY_NAMESPACE, operation)).fetchall()
    shots = {shot.number: shot for shot in draft.shots}
    grouped = {number: [] for number in shots}
    for job_id, provider, number in candidates:
        if number not in shots:
            continue
        verify = number in verify_shots
        job = jobs.get(job_id, verify_artifacts=verify)
        row = check_selected(job, source, draft, shots[number], provider, assets, require_available=verify)
        if row["status"] == "READY":
            row["status"] = "SPEC_MATCH"
        grouped[number].append({**{key: row[key] for key in ("status", "operation_id", "source_frames", "source_spec")
                                  if key in row}, "provider_job_id": provider})
    rows = [{"shot": number, "required_frames": shot.end_frame - shot.start_frame, "candidates": grouped[number]}
            for number, shot in shots.items()]
    return {**source, "status": "STORY_CUT_INVENTORY", "frames": draft.total_frames, "fps": draft.fps,
            "shots_total": len(shots), "candidate_limit_per_shot": 4, "shots_matching_spec": sum(
                any(candidate["status"] == "SPEC_MATCH" for candidate in row["candidates"]) for row in rows
            ), "shots": rows}
