"""Durable admission and explicit release of approved local productions."""
from production.execution_phase import production_hold
from contextlib import closing
import json
import re
import sqlite3
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field
from content_index import digest_json
from episode_animatic import bounded_read
from episode_library import plain_entry
from stat import S_ISDIR
from production.retired_film_versions import load_retired_versions
from production.story_quality import CharacterCard, DialogueBeat, StoryQuality, pcm
from production.yoko_story import (
    ARTIFACT_FILE, MAX_METADATA, PLAN_FILE, PROJECT_FILE, RECIPE_FILE,
    LocalFile, YokoStory, local_path, read_confirmed_story, read_file,
)
from reference_image import MAX_BYTES
from local_media_review import Check
from story_draft import AssetId, Record

NAMESPACE = UUID("fe14fe9c-aa3a-48c0-9804-e6c6b494bc7d")
AUDIO_DIR = "ls5/queue-audio"
PARKED_RUNS = frozenset({
    "WAITING_FOR_KEYFRAME_REVIEW", "WAITING_FOR_PILOT_REVIEW", "WAITING_FOR_HUMAN_REVIEW",
    "WAITING_FOR_LOCAL_INPUT", "WAITING_FOR_APPROVED_RETAKE",
})


class Adoption(Record):
    reviewer: str = Field(min_length=1, max_length=200)
    image_operation_id: Annotated[str, Field(min_length=36, max_length=36)]
    voice_operation_id: Annotated[str, Field(min_length=36, max_length=36)]
    sound: LocalFile


class Cue(Record):
    shot: int = Field(ge=1)
    speaker: AssetId
    start_ms: int = Field(ge=0, multiple_of=10)
    end_ms: int = Field(gt=0, multiple_of=10)
    text: str


class QueueRecipe(Record):
    recipe: dict
    characters: dict[AssetId, CharacterCard]
    adoption: dict[AssetId, Adoption]
    dialogue: list[Cue] = Field(max_length=500)
    pilot_shots: list[int] = Field(min_length=1, max_length=8)
    video_model: Literal["ltx-2.5", "h3-ref2va"] = "ltx-2.5"
    mix_bed: LocalFile | None = None
    quality_checks: list[Check] | None = Field(default=None, min_length=1, max_length=500)

    def checked_quality(self, story):
        checks = self.quality_checks or story.checks
        if any(item.frame >= story.draft.total_frames for item in checks):
            raise ValueError("Queue quality check falls outside the locked timeline")
        for shot in story.draft.shots:
            count = sum(shot.start_frame <= item.frame < shot.end_frame for item in checks)
            if not 1 <= count <= 12:
                raise ValueError(f"Shot {shot.number} requires 1 to 12 local quality checks")
        return [item.model_dump(mode="json") for item in checks]

    def story(self, operation, *, sound=None, dialogue=None):
        placeholder = {"path": "pending", "sha256": "0" * 64}
        if not {"screenplay_sha256", "native_plan_sha256"} <= self.recipe.keys():
            raise ValueError("Queue recipe must identify the confirmed screenplay and native shot plan")
        if {"audio", "quality", "version"} & self.recipe.keys():
            raise ValueError("Queue recipe must supply planned dialogue separately from generated audio")
        if self.adoption.keys() != self.characters.keys():
            raise ValueError("Each character requires explicit human adoption")
        for key, card in self.characters.items():
            pin = self.adoption[key]
            if (pin.image_operation_id, pin.voice_operation_id, pin.sound) != (
                str(card.image_operation_id), str(card.voice_operation_id), card.reference_audio
            ):
                raise ValueError(f"Adoption receipt does not match {key}")
        if dialogue is None:
            dialogue = [self.beat(operation, index, cue, placeholder, cue.end_ms)
                        for index, cue in enumerate(self.dialogue)]
        audio, track = sound if sound else (
            {"soundtrack": placeholder, "subtitles": placeholder}, placeholder,
        )
        quality = StoryQuality.model_validate_json(json.dumps({
            "characters": {k: v.model_dump(mode="json") for k, v in self.characters.items()},
            "dialogue": [beat.model_dump(mode="json") for beat in dialogue],
            "dialogue_track": track, "pilot_shots": self.pilot_shots, "video_model": self.video_model,
            "mix_bed": self.mix_bed.model_dump(mode="json") if self.mix_bed else None,
        }))
        return YokoStory.model_validate_json(json.dumps({
            **self.recipe, "version": 2, "quality": quality.model_dump(mode="json"), "audio": audio,
        }))

    def beat(self, operation, index, cue, recording, end_ms, start_ms=None):
        placement = {"end_ms": end_ms} if start_ms is None else {"start_ms": start_ms, "end_ms": end_ms}
        return DialogueBeat.model_validate_json(json.dumps({
            **cue.model_dump(mode="json"), **placement, "recording": recording,
            "operation_id": child_id(operation, f"line:{index}"),
            "voice_operation_id": str(self.characters[cue.speaker].voice_operation_id),
        }))


def child_id(operation, label):
    value = uuid5(NAMESPACE, f"{operation}:{label}")
    # Existing LS5 receipt schemas require RFC 4122 version 4 UUIDs.
    return str(UUID(bytes=value.bytes, version=4))


def body_json(body):
    return json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")


def snapshot_inputs(workspace, projected, receipt):
    pins = {
        receipt["script"]["path"]: (MAX_METADATA, receipt["script"]["sha256"]),
        receipt["native_plan"]["path"]: (MAX_METADATA, receipt["native_plan"]["sha256"]),
    }

    def add(path, maximum, digest=None):
        known = pins.get(path)
        if known is not None and digest is not None and known[1] not in (None, digest):
            raise ValueError("Conflicting snapshot source digests")
        pins[path] = (maximum, digest or (known[1] if known else None))

    for path in (PROJECT_FILE, PLAN_FILE, ARTIFACT_FILE):
        add(path, MAX_METADATA)
    if (workspace / ".yokoEpisode.json").exists():
        add(".yokoEpisode.json", MAX_METADATA)
    for pin in receipt["references"].values():
        add(pin["path"], MAX_BYTES, pin["sha256"])
    for card in projected.quality.characters.values():
        for pin in (card.frontal, card.three_quarter, card.full_body):
            add(pin.path, MAX_BYTES, pin.sha256)
        add(card.reference_audio.path, MAX_METADATA, card.reference_audio.sha256)
    bed = projected.quality.mix_bed
    if bed is not None:
        add(bed.path, projected.draft.total_frames * 4000 + 4096, bed.sha256)
    result = {}
    for path, (limit, digest) in pins.items():
        reserved = Path(path).as_posix().casefold()
        if reserved == RECIPE_FILE or reserved == AUDIO_DIR or reserved.startswith(AUDIO_DIR + "/"):
            raise ValueError("Queue snapshot references a reserved output path")
        result[path] = read_file(workspace, path, limit, digest)
    return result


class StoryQueue:
    def __init__(self, data, jobs):
        self.data = Path(data).resolve(strict=True)
        self.jobs = jobs
        with closing(jobs.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS story_queue_batches_v1 (
                id TEXT PRIMARY KEY, members TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS story_queue_works_v1 (
                id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL,
                batch_id TEXT, detail TEXT NOT NULL DEFAULT '{}')""")
            db.execute("""CREATE TABLE IF NOT EXISTS story_runs_v1 (
                operation_id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS story_queue_held_revisions_v1 (
                id TEXT PRIMARY KEY, source_operation_id TEXT NOT NULL,
                request TEXT NOT NULL, status TEXT NOT NULL CHECK(status = 'HELD_UNRELEASED'),
                detail TEXT NOT NULL DEFAULT '{}')""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS guard_held_no_queue_work_v1
                BEFORE INSERT ON story_queue_works_v1
                WHEN EXISTS (SELECT 1 FROM story_queue_held_revisions_v1 WHERE id = NEW.id)
                BEGIN
                    SELECT RAISE(ABORT, 'HELD_REVISION_QUARANTINED');
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS guard_held_no_story_run_v1
                BEFORE INSERT ON story_runs_v1
                WHEN EXISTS (SELECT 1 FROM story_queue_held_revisions_v1 WHERE id = NEW.operation_id)
                BEGIN
                    SELECT RAISE(ABORT, 'HELD_REVISION_QUARANTINED');
                END""")

    def folder(self, operation):
        return self.data / "story-queue" / operation

    def held_folder(self, operation):
        return self.data / "story-queue-held" / operation

    @staticmethod
    def held_receipt(row):
        return {"operation_id": row["id"], "source_operation_id": row["source_operation_id"],
                "status": row["status"], **json.loads(row["detail"])}

    def get_held(self, operation):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT * FROM story_queue_held_revisions_v1 WHERE id=?", (operation,)).fetchone()
        return self.held_receipt(row) if row is not None else None

    def stage_held_revision(self, source_operation_id, source_request_sha256, revision_request, takes):
        """Stage an unreleased local-audio revision in cross-version quarantine; never enters story_queue_works_v1."""
        source_op = str(UUID(source_operation_id))
        if not isinstance(source_request_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_request_sha256):
            raise ValueError("Invalid source_request_sha256")
        dialogue = revision_request.get("dialogue") or []
        if not takes or len(takes) != len(dialogue):
            raise ValueError("Held revision takes must match the complete dialogue list")
        staged_takes = []
        take_blobs = []
        for index, (cue, take) in enumerate(zip(dialogue, takes, strict=True)):
            src = Path(take["path"]).resolve(strict=True)
            if plain_entry(src, S_ISDIR) is not None or not src.is_file():
                raise ValueError(f"Take {index} must be a regular local WAV file")
            raw = src.read_bytes()
            actual_sha = sha256(raw).hexdigest()
            if actual_sha != take.get("sha256"):
                raise ValueError(f"Take {index} SHA-256 mismatch")
            samples = pcm(raw, f"held take {index}")
            if not any(samples):
                raise ValueError(f"Take {index} contains only silence")
            duration_ms = len(samples) // 96
            start_ms, end_ms = cue["start_ms"], cue["end_ms"]
            if start_ms >= end_ms or start_ms + duration_ms > end_ms:
                raise ValueError(f"Shot {cue['shot']} take {index} ({duration_ms} ms) exceeds revised window [{start_ms}, {end_ms}]")
            if (take.get("shot") != cue["shot"] or take.get("speaker") != cue["speaker"]
                    or take.get("voice_operation_id") != take.get("expected_voice_operation_id", take.get("voice_operation_id"))
                    or take.get("text") != cue["text"]):
                raise ValueError(f"Take {index} binding does not match cue")
            adoption = (revision_request.get("adoption") or {}).get(cue["speaker"], {})
            if adoption.get("voice_operation_id") and take.get("voice_operation_id") != adoption["voice_operation_id"]:
                raise ValueError(f"Take {index} voice_operation_id does not match character adoption")
            staged_takes.append({
                "index": index, "shot": cue["shot"], "speaker": cue["speaker"],
                "voice_operation_id": take["voice_operation_id"],
                "start_ms": start_ms, "end_ms": end_ms, "duration_ms": duration_ms,
                "sha256": actual_sha, "filename": f"line-{index:04d}.wav",
            })
            take_blobs.append((f"line-{index:04d}.wav", raw, actual_sha))

        payload = {
            "source_operation_id": source_op,
            "source_request_sha256": source_request_sha256,
            "revision_request": revision_request,
            "takes": staged_takes,
        }
        operation = child_id("held-revision", digest_json(payload))
        if operation == source_op:
            raise ValueError("Held revision ID must not equal source_operation_id")
        encoded_req = body_json(payload).decode()
        detail = {"takes": staged_takes, "quarantined": True}
        encoded_detail = body_json(detail).decode()
        folder = self.held_folder(operation)
        folder.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            src_row = db.execute("SELECT request FROM story_queue_works_v1 WHERE id=?", (source_op,)).fetchone()
            if src_row is not None and sha256(src_row["request"].encode()).hexdigest() != source_request_sha256:
                raise ValueError("Source work request SHA-256 mismatch")
            if (db.execute("SELECT 1 FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()
                    or db.execute("SELECT 1 FROM story_queue_batches_v1 WHERE id=?", (operation,)).fetchone()
                    or db.execute("SELECT 1 FROM story_runs_v1 WHERE operation_id=?", (operation,)).fetchone()):
                raise ValueError("Held revision ID collides with an existing queue/run entry")
            existing = db.execute("SELECT * FROM story_queue_held_revisions_v1 WHERE id=?", (operation,)).fetchone()
            if existing is not None:
                if existing["request"] != encoded_req:
                    raise ValueError("Held revision conflict")
                for filename, _, expected_sha in take_blobs:
                    if sha256((folder / filename).read_bytes()).hexdigest() != expected_sha:
                        raise ValueError("Held revision staged audio changed")
                return self.held_receipt(existing)
            with TemporaryDirectory(dir=folder.parent, prefix=".held-") as scratch:
                staged_dir = Path(scratch) / "takes"
                staged_dir.mkdir()
                for filename, raw, expected_sha in take_blobs:
                    out = staged_dir / filename
                    out.write_bytes(raw)
                    if sha256(out.read_bytes()).hexdigest() != expected_sha:
                        raise ValueError("Staged held WAV hash mismatch")
                if not folder.exists():
                    staged_dir.rename(folder)
            db.execute(
                "INSERT INTO story_queue_held_revisions_v1(id,source_operation_id,request,status,detail) "
                "VALUES (?,?,?,'HELD_UNRELEASED',?)",
                (operation, source_op, encoded_req, encoded_detail),
            )
        return self.get_held(operation)

    @staticmethod
    def receipt(row):
        request = json.loads(row["request"])
        return {"operation_id": row["id"], "episode_id": request["episode_id"],
                "status": row["status"], "batch_id": row["batch_id"], **json.loads(row["detail"])}

    def get(self, operation):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT * FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()
        return self.receipt(row) if row is not None else None

    @staticmethod
    def read_batch(db, batch):
        row = db.execute("SELECT members FROM story_queue_batches_v1 WHERE id=?", (batch,)).fetchone()
        if row is not None:
            return {"status": "RELEASED", "batch_id": batch, "operation_ids": json.loads(row[0])}
        return None

    def start(self, batch):
        if hold := production_hold(self.data, batch_id=batch):
            return hold
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if prior := self.read_batch(db, batch):
                return prior
            if db.execute("SELECT 1 FROM story_queue_works_v1 WHERE id=?", (batch,)).fetchone():
                raise ValueError("Batch UUID is already a work operation ID")
            members = [r[0] for r in db.execute(
                "SELECT id FROM story_queue_works_v1 WHERE status='WAITING_FOR_START' ORDER BY rowid"
            )]
            db.execute("INSERT INTO story_queue_batches_v1 VALUES (?,?)", (batch, json.dumps(members)))
            db.execute("UPDATE story_queue_works_v1 SET status='RELEASED', batch_id=? "
                       "WHERE status='WAITING_FOR_START'", (batch,))
            return self.read_batch(db, batch)

    def admit(self, workspace, manifest_path, profile):
        prepared = prepare_admission(workspace, manifest_path, profile)
        recipe, projected, view, original, inputs, request, operation = (prepared[key] for key in (
            "recipe", "projected", "view", "original", "inputs", "request", "operation_id"))
        workspace = Path(workspace).absolute()
        profile = Path(profile).absolute()
        audio_preflight = {"status": "NOT_NEEDED"}
        if recipe.dialogue:
            from production.queue_voice import runtime, VoiceWaiting

            try:
                runtime()
                audio_preflight = {"status": "FILES_PRESENT"}
            except VoiceWaiting as error:
                audio_preflight = {"status": "DEPENDENCY_MISSING", "reason": str(error)}
        folder = self.folder(operation)
        folder.parent.mkdir(parents=True, exist_ok=True)
        if local_path(self.data, f"story-queue/{operation}") != folder:
            raise ValueError("Invalid queue snapshot folder")
        with TemporaryDirectory(dir=folder.parent, prefix=".admit-") as scratch:
            staged = Path(scratch) / "snapshot"
            staged.mkdir()
            for name, body in inputs.items():
                path = staged.joinpath(*PureWindowsPath(name).parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                local_path(staged, name).write_bytes(body)
            if read_confirmed_story(staged, verify_media=False, recipe=view) != original:
                raise ValueError("Yoko input changed during admission")
            projected.quality.verify_characters(projected, lambda pin, limit: read_file(
                staged, pin.path, limit, pin.sha256), MAX_BYTES)
            if recipe.mix_bed is not None:
                sound = inputs[recipe.mix_bed.path]
                expected = projected.draft.total_frames * 96000 // projected.draft.fps
                if len(pcm(sound, "mix bed")) != expected:
                    raise ValueError("Mix bed does not match the frozen timeline")
            with closing(self.jobs.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchone()
                if row is not None:
                    if json.loads(row["request"]) != request:
                        raise ValueError("Queue operation conflict")
                    verify_snapshot(folder, request)
                    return self.receipt(row)
                if self.read_batch(db, operation):
                    raise ValueError("Work operation ID is already a batch UUID")
                if folder.exists():
                    verify_snapshot(folder, request)
                else:
                    staged.rename(folder)
                db.execute("INSERT INTO story_queue_works_v1(id,request,status,detail) "
                           "VALUES (?,?,'WAITING_FOR_START',?)",
                           (operation, body_json(request).decode(),
                            body_json({"audio_preflight": audio_preflight}).decode()))
        return self.get(operation)

    def update(self, operation, status, **detail):
        with closing(self.jobs.connect()) as db, db:
            encoded = body_json(detail).decode()
            db.execute("UPDATE story_queue_works_v1 SET status=?,detail=? WHERE id=? "
                       "AND (status<>? OR detail<>?)", (status, encoded, operation, status, encoded))

    def run(self, runs, stop):
        while not stop.is_set():
            try:
                self.advance(runs, stop)
            except sqlite3.Error:
                pass
            stop.wait(2)

    def owns_finish(self, operation):
        with closing(self.jobs.connect("ro")) as db:
            return db.execute("""
                SELECT 1 FROM story_runs_v1 AS run
                JOIN story_queue_works_v1 AS work ON work.id=run.operation_id
                WHERE json_extract(run.receipt, '$.finish_operation_id')=? LIMIT 1
            """, (operation,)).fetchone() is not None

    def released_works(self):
        with closing(self.jobs.connect("ro")) as db:
            return db.execute("""
                SELECT work.id, work.request, work.status, work.batch_id, run.status AS run_status,
                       json_extract(run.receipt, '$.finish_operation_id') AS finish_id
                FROM story_queue_works_v1 AS work
                LEFT JOIN story_runs_v1 AS run ON run.operation_id=work.id
                WHERE work.batch_id IS NOT NULL ORDER BY work.rowid
            """).fetchall()

    def gpu_owner(self):
        # An outstanding voice or Comfy reservation can outlive its worker process.
        with closing(self.jobs.connect("ro")) as db:
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='gpu_operations_v1'").fetchone():
                return None
            row = db.execute("""
                SELECT work.id, gpu.operation_id FROM gpu_operations_v1 AS gpu
                LEFT JOIN gpu_reservation_parents_v1 AS parent USING (operation_id)
                JOIN story_queue_works_v1 AS work ON work.batch_id IS NOT NULL
                LEFT JOIN story_runs_v1 AS run ON run.operation_id=work.id
                WHERE gpu.is_active=1 AND (
                    work.id=parent.parent_operation_id OR work.id=gpu.operation_id OR EXISTS (
                        SELECT 1 FROM json_tree(run.receipt)
                        WHERE atom IN (parent.parent_operation_id, gpu.operation_id, gpu.provider_job_id)
                    )
                )
                ORDER BY work.rowid LIMIT 1
            """).fetchone()
            local_review = row and db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='local_review_leases_v1'"
            ).fetchone() and db.execute(
                "SELECT 1 FROM local_review_leases_v1 WHERE operation_id=?", (row[1],)
            ).fetchone()
        if local_review:
            from gpu_guard import GPUResourceGuard
            from windows_process_job import decoder_job_gone

            # Windows can confirm that a timed-out local worker and its descendants are gone.
            if decoder_job_gone(row[1]):
                with closing(self.jobs.connect()) as db, db:
                    GPUResourceGuard.release(db, row[1], row[1], "FAILED")
                return self.gpu_owner()
        return row[0] if row else None

    @staticmethod
    def producing(row, active_runs):
        if row["run_status"] is not None:
            return row["run_status"] in active_runs and row["run_status"] not in PARKED_RUNS
        # SUBMITTED without a run is an inconsistent receipt. Keep its place for reconciliation.
        return row["status"] in {"PREPARING_AUDIO", "SUBMITTED"}

    def advance(self, runs, stop):
        if hold := production_hold(self.data):
            return hold
        from vision_batches import vision_worker_lock

        if stop.is_set():
            return
        directory = self.data / "story-queue"
        directory.mkdir(exist_ok=True)
        with vision_worker_lock(directory) as owned:
            if not owned or stop.is_set():
                return
            return self._advance_owned(runs, stop)

    def _advance_owned(self, runs, stop):
        from production.story_runs import ACTIVE

        rows = self.released_works()
        if owner := self.gpu_owner():
            current = next((row for row in rows if row["id"] == owner), None)
            if current is not None and self.producing(current, ACTIVE):
                return self.advance_work(runs, current)
            return
        current = next((row for row in rows if self.producing(row, ACTIVE)), None)
        if current is None:
            current = next((row for row in rows if row["run_status"] is None
                            and row["status"] == "RELEASED"), None)
        if current is not None:
            return self.advance_work(runs, current)

        # Probe parked works only once per pass, with fresh work taking precedence.
        for row in rows:
            if stop.is_set():
                return
            if row["run_status"] in PARKED_RUNS or row["run_status"] == "PREVIEW_NEEDS_REVIEW" or (
                row["run_status"] is None and row["status"] == "WAITING_FOR_AUDIO"
            ):
                if hold := self.advance_work(runs, row): return hold
                previous = row["run_status"] or row["status"]
                if runs.get(row["id"])["status"] != previous or self.gpu_owner():
                    return

    def advance_work(self, runs, row):
        if hold := production_hold(self.data, work_id=row["id"], batch_id=row["batch_id"]):
            return hold
        operation = row["id"]
        if row["run_status"] is not None:
            from production.story_finish import ACTIVE as FINISH_ACTIVE

            if row["status"] != "SUBMITTED":
                self.update(operation, "SUBMITTED")
            if runs.finishes is not None and row["finish_id"]:
                finish = runs.finishes.get(row["finish_id"])
                if finish["status"] in FINISH_ACTIVE:
                    runs.finishes.advance(row["finish_id"])
            runs.advance(operation)
        elif row["status"] != "SUBMITTED":
            self.advance_audio(runs, row)

    def advance_audio(self, runs, row):
        if hold := production_hold(self.data, work_id=row["id"]):
            return hold
        from production.queue_voice import prepare_audio, VoiceWaiting
        from vision_batches import vision_worker_lock

        operation = row["id"]
        folder = self.folder(operation)
        try:
            if plain_entry(folder, S_ISDIR) is None:
                raise ValueError("Queue snapshot directory is unavailable")
            with vision_worker_lock(folder) as owned:
                if not owned:
                    return
                request = json.loads(row["request"])
                verify_snapshot(folder, request)
                profile = Path(request["profile_path"])
                runs.load_profile(profile, request["profile_sha256"])
                recipe = QueueRecipe.model_validate_json(body_json(request["recipe"]))
                if not prepare_audio(self, folder, operation, recipe):
                    return
                plan = read_confirmed_story(folder)
                submitted = runs.submit({**plan, "operation_id": operation, "workspace": str(folder),
                                         "profile_sha256": request["profile_sha256"],
                                         "automatic_review": True, "quality_checks": recipe.checked_quality(
                                             recipe.story(operation))}, profile)
                if submitted["status"] == "CONFLICT":
                    raise ValueError("Story operation already has another frozen request")
                self.update(operation, "SUBMITTED")
        except VoiceWaiting as error:
            self.update(operation, "WAITING_FOR_AUDIO", reason=str(error))
        except (ValueError, OSError, KeyError, TypeError) as error:
            self.update(operation, "BLOCKED", reason=str(error).splitlines()[0][:240] if str(error) else type(error).__name__)


def verify_snapshot(folder, request):
    for name, digest in request["inputs"].items():
        read_file(folder, name, 128 * 1024 * 1024, digest)


def register_cli(actions, canonical_id):
    queue = actions.add_parser("queue", help="Stage and release approved local productions")
    commands = queue.add_subparsers(dest="command", required=True)
    admit = commands.add_parser("admit")
    for name in ("workspace", "manifest", "profile"):
        admit.add_argument(name, type=Path)
    commands.add_parser("start").add_argument("batch_id", type=canonical_id)
    commands.add_parser("status").add_argument("operation", nargs="?", type=canonical_id)


def run_cli(args, data):
    if args.command == "start" and (hold := production_hold(data, batch_id=args.batch_id)):
        return hold
    from job_queue import JobQueue
    from receipts import Receipts
    from production.story_runs import StoryRuns

    if args.command == "status":
        return read_status(data, args.operation)
    receipt = Receipts.open(data)
    runs = StoryRuns(receipt.data_dir, JobQueue(receipt.db_uri))
    queue = runs.queue
    if args.command == "admit":
        return queue.admit(args.workspace, args.manifest, args.profile)
    return queue.start(args.batch_id)


def read_status(data, operation):
    path = (Path(data).absolute() / "receipts.sqlite3")
    absent = {"status": "OK", "works": []} if operation is None else {"status": "UNKNOWN", "operation_id": operation}
    if not path.is_file():
        return absent
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "story_queue_works_v1" not in tables:
            return absent
        if operation is None:
            rows = db.execute("SELECT * FROM story_queue_works_v1 ORDER BY rowid").fetchall()
        else:
            if batch := StoryQueue.read_batch(db, operation):
                return batch
            rows = db.execute("SELECT * FROM story_queue_works_v1 WHERE id=?", (operation,)).fetchall()
        works = []
        for row in rows:
            work = StoryQueue.receipt(row)
            if "story_runs_v1" in tables:
                run = db.execute("SELECT receipt FROM story_runs_v1 WHERE operation_id=?", (row["id"],)).fetchone()
                if run:
                    work = json.loads(run[0]) | {"batch_id": row["batch_id"]}
            if work.get("reason_code"):
                from production.failure_codes import classify_failure

                if fc := classify_failure(work["reason_code"]):
                    work = {**work, "failure_code": fc}
            works.append(work)
    if operation is None:
        return {"status": "OK", "works": works}
    return works[0] if works else absent


MANIFEST = "ls5/queue.json"


def prepare_admission(workspace, manifest_path, profile):
    """The read-only part of admission: everything that is frozen, and the work's original ID."""
    from production.story_runs import StoryRuns

    workspace = Path(workspace).absolute()
    if any(plain_entry(folder, S_ISDIR) is None for folder in (workspace, *workspace.parents)):
        raise ValueError("Queue admission requires a plain local Yoko workspace")
    profile = Path(profile).absolute()
    recipe = QueueRecipe.model_validate_json(bounded_read(manifest_path, MAX_METADATA))
    projected = recipe.story(str(NAMESPACE))
    recipe.checked_quality(projected)
    view = projected.model_dump_json().encode()
    original = read_confirmed_story(workspace, verify_media=False, recipe=view)
    load_retired_versions().require_project_usable(original["project_id"], original["episode_id"])
    inputs = snapshot_inputs(workspace, projected, original)
    recipe_json = recipe.model_dump(mode="json")
    profile_digest, _, _, h3, _, _ = StoryRuns.load_profile(profile)
    if projected.video_routes and h3 is None:
        raise ValueError("The approved profile has no H3 workspace")
    request = {"recipe": recipe_json, "episode_id": original["episode_id"], "project_id": original["project_id"],
               "profile_path": str(profile), "profile_sha256": profile_digest,
               "inputs": {key: sha256(body).hexdigest() for key, body in inputs.items()}}
    return {"recipe": recipe, "projected": projected, "view": view, "original": original, "inputs": inputs,
            "request": request, "operation_id": child_id("admit", digest_json(request))}


def _reason(error):
    if hasattr(error, "errors") and callable(error.errors):
        problems = error.errors()
        fields = []
        for item in problems:
            name = ".".join(str(part) for part in item.get("loc", ())) or "(根)"
            fields.append(f"{name}（{'缺少' if item.get('type') == 'missing' else '格式不符'}）")
        shown = "、".join(fields[:8])
        return (f"欄位問題 {len(problems)} 項：{shown}" + ("…" if len(fields) > 8 else ""))[:300]
    text = str(error).splitlines()[0] if str(error) else type(error).__name__
    return text[:300]


def check_admission(data, workspace, manifest_path, profile):
    """Read-only readiness before 「採用這版定裝和基準音」: every stage reports, so all blockers show at once."""
    from production.story_runs import StoryRuns
    from production.yoko_story import confirmed_plan, confirmed_script, read_json, PROJECT_FILE, PLAN_FILE

    workspace, profile, manifest_path = Path(workspace).absolute(), Path(profile).absolute(), Path(manifest_path)
    stages = []

    def stage(name, check, *, after=()):
        if any(item["status"] != "PASS" for item in stages if item["stage"] in after):
            stages.append({"stage": name, "status": "SKIPPED", "reason": "前一步未通過"})
            return None
        try:
            value = check()
        except FileNotFoundError as error:
            stages.append({"stage": name, "status": "BLOCKED", "reason": f"找不到檔案：{Path(error.filename or '').name or error}"})
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            stages.append({"stage": name, "status": "BLOCKED", "reason": _reason(error)})
            return None
        stages.append({"stage": name, "status": "PASS"})
        return value

    def plain():
        if any(plain_entry(folder, S_ISDIR) is None for folder in (workspace, *workspace.parents)):
            raise ValueError("洋子分集須為一般本機目錄")

    stage("洋子分集目錄", plain)
    stage("05 正式劇本", lambda: confirmed_script(workspace), after=("洋子分集目錄",))
    stage("09 鏡頭表", lambda: confirmed_plan(workspace, read_json(workspace, PROJECT_FILE), read_json(workspace, PLAN_FILE)),
          after=("洋子分集目錄",))

    def manifest():
        if not manifest_path.is_file():
            raise ValueError(f"找不到採用清單 {manifest_path}；請存成分集內的 ls5/queue.json 或以 --manifest 指定")
        recipe = QueueRecipe.model_validate_json(bounded_read(manifest_path, MAX_METADATA))
        projected = recipe.story(str(NAMESPACE))
        recipe.checked_quality(projected)
        return recipe, projected

    parsed = stage("採用清單與台詞", manifest)
    stage("核准製片配方", lambda: StoryRuns.load_profile(profile))
    prepared = stage("定稿與採用素材比對", lambda: prepare_admission(workspace, manifest_path, profile),
                     after=("05 正式劇本", "09 鏡頭表", "採用清單與台詞", "核准製片配方"))
    if prepared is not None:
        stage("人物卡三視與基準音", lambda: prepared["projected"].quality.verify_characters(
            prepared["projected"], lambda pin, limit: read_file(workspace, pin.path, limit, pin.sha256), MAX_BYTES))
    if parsed is not None:
        spoken = bool(parsed[0].dialogue)
    else:
        try:
            spoken = bool(json.loads(bounded_read(manifest_path, MAX_METADATA)).get("dialogue"))
        except (OSError, ValueError, AttributeError):
            spoken = False
    if spoken:
        from production.queue_voice import runtime

        stage("本機配音環境", runtime)
    blocked = [item for item in stages if item["status"] != "PASS"]
    result = {"status": "BLOCKED" if blocked else "READY_TO_ADMIT", "workspace": str(workspace), "stages": stages}
    if prepared is not None:
        result["operation_id"] = prepared["operation_id"]
        existing = read_status(data, prepared["operation_id"])
        if existing.get("status") != "UNKNOWN":
            result.update(status="ALREADY_ADMITTED" if not blocked else result["status"],
                          queue_status=existing["status"])
    result["next"] = (
        "依 BLOCKED 項目補件後重跑檢查" if blocked else
        "已入列，下達「LS5 產片」放行" if result.get("queue_status") == "WAITING_FOR_START" else
        "已入列，用 queue status 查進度" if result["status"] == "ALREADY_ADMITTED" else
        "使用者明確採用後執行 queue admit"
    )
    return result


QUEUE_SUMMARY_FIELDS = ("episode_id", "batch_id")
GENERIC_REASON = ("UNRECOGNIZED", "此作品被阻擋，原因未列入公開清單，請查本機診斷與原收據。")
PUBLIC_REASONS = {
    "MISSING_LOCAL_AUDIO_DEPENDENCIES": "本機配音環境缺件，補齊後會自動續作。",
    "LOCAL_VOICE_WORKER_TIMEOUT": "本機配音逾時，請稍後由原操作續作。",
    "LOCAL_VOICE_RUNTIME_UNAVAILABLE": "本機配音環境暫時無法使用。",
    "DIALOGUE_VALIDATION_FAILED": "語音辨識或時長驗證未通過（已重試一次）。",
    "DIALOGUE_OUT_OF_WINDOW": "生成的台詞超出該鏡的凍結時窗。",
}
_REASON_PATTERNS = (
    (re.compile(r"MISSING_LOCAL_AUDIO_DEPENDENCIES(?:: .*)?"), "MISSING_LOCAL_AUDIO_DEPENDENCIES", False),
    (re.compile(r"LOCAL_VOICE_WORKER_TIMEOUT"), "LOCAL_VOICE_WORKER_TIMEOUT", False),
    (re.compile(r"LOCAL_VOICE_RUNTIME_UNAVAILABLE"), "LOCAL_VOICE_RUNTIME_UNAVAILABLE", False),
    (re.compile(r"Shot (\d{1,3}), dialogue operation [0-9a-f-]{36}: speech recognition or duration did not validate "
                r"after one retry"), "DIALOGUE_VALIDATION_FAILED", True),
    (re.compile(r"Shot (\d{1,3}): generated dialogue is outside its frozen window"), "DIALOGUE_OUT_OF_WINDOW", True),
)


def public_reason(reason):
    """Whitelist code, fixed message and optional shot number; the raw reason text never leaves the receipt."""
    for pattern, code, has_shot in _REASON_PATTERNS:
        if match := pattern.fullmatch(reason or ""):
            return {"reason_code": code, "message": PUBLIC_REASONS[code], **({"shot": int(match[1])} if has_shot else {})}
    return {"reason_code": GENERIC_REASON[0], "message": GENERIC_REASON[1]}


_EPISODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _valid_episode_id(value):
    if not isinstance(value, str) or not _EPISODE_ID_RE.fullmatch(value):
        return None
    return value


def _valid_uuid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                                     value, re.IGNORECASE):
        return None
    return str(UUID(value))


def read_queue_status(data, operation):
    """Studio view of `read_status`: business status, a public reason and a minimal receipt summary only."""
    work = read_status(data, operation)
    summary = {}
    if (episode_id := _valid_episode_id(work.get("episode_id"))) is not None:
        summary["episode_id"] = episode_id
    if (batch_id := _valid_uuid(work.get("batch_id"))) is not None:
        summary["batch_id"] = batch_id
    if work.get("operation_ids"):
        ids = [valid for item in work["operation_ids"] if (valid := _valid_uuid(item)) is not None]
        if ids:
            summary["operation_ids"] = ids
    result = {"operation_id": operation, "status": work["status"], "summary": summary}
    if work.get("reason"):
        result |= public_reason(work["reason"])
    if result.get("reason_code"):
        from production.failure_codes import classify_failure

        if fc := classify_failure(result["reason_code"]):
            result["failure_code"] = fc
    return result


def read_held_status(data, operation):
    """Read-only Studio view of an unreleased held revision: allowlisted fields only, never exposes local paths."""
    path = Path(data).absolute() / "receipts.sqlite3"
    absent = {"status": "UNKNOWN", "operation_id": operation}
    if not path.is_file():
        return absent
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='story_queue_held_revisions_v1'").fetchone():
            return absent
        row = db.execute("SELECT * FROM story_queue_held_revisions_v1 WHERE id=?", (operation,)).fetchone()
    if row is None:
        return absent
    detail = json.loads(row["detail"])
    takes = [
        {k: item[k] for k in ("index", "shot", "speaker", "start_ms", "end_ms", "duration_ms", "sha256") if k in item}
        for item in detail.get("takes", ())
    ]
    return {
        "operation_id": row["id"],
        "source_operation_id": row["source_operation_id"],
        "status": row["status"],
        "quarantined": bool(detail.get("quarantined", True)),
        "takes_count": len(takes),
        "takes": takes,
    }
