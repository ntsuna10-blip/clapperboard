"""Sample verified LS4 video or reference assets entirely on this computer."""

import argparse
from contextlib import closing
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
import json
from pathlib import Path

from ls5_paths import VISION_ROOT
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import UUID

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, UUID4

from content_index import digest_json
from episode_assets import checked_reference
from episode_review import COMFY_HISTORY, MP4_NAME, ComfyEpisodeReview
from local_vision_review import MODEL, PROVENANCE, infer, local_model, review_pixels
from media_runtime import read_verified_video
from production.assemble_comfy import run_encoder
from reference_image import open_checked_image
from story_review import VIDEO_NAME, read_file as read_story_file, read_receipt as read_story_receipt
from vision_batches import studio_vision_pending, vision_worker_lock
from windows_process_job import attach_decoder_job


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
RUNTIME = VISION_ROOT


class ReviewRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Bundle(ReviewRecord):
    kind: Literal["bundle"]
    bundle_sha256: Digest


class StoryBundle(ReviewRecord):
    kind: Literal["story"]
    review_operation_id: UUID4
    bundle_sha256: Digest


class Clip(ReviewRecord):
    kind: Literal["clip"]
    workflow_id: UUID4
    provider_job_id: UUID4


class Asset(ReviewRecord):
    kind: Literal["asset"]
    operation_id: UUID4


class Check(ReviewRecord):
    frame: int = Field(default=0, ge=0)
    check: str = Field(min_length=1, max_length=240)
    max_edge: int = Field(default=640, ge=320, le=1920)
    expect: Literal["yes", "no"] = "yes"
    crop_percent: tuple[int, int, int, int] | None = None


class ReviewPlan(ReviewRecord):
    source: Annotated[Bundle | StoryBundle | Clip | Asset, Field(discriminator="kind")]
    checks: list[Check] = Field(min_length=1, max_length=12)


class SummaryRow(ReviewRecord):
    check_index: int = Field(ge=1, le=12)
    frame: int = Field(ge=0)
    frame_sha256: Digest
    model_frame_sha256: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    status: Literal["NO_FLAG", "REVIEW_REQUIRED", "INCONCLUSIVE"]
    crop_percent: tuple[int, int, int, int] | None = Field(default=None, exclude_if=lambda value: value is None)


class MediaSummary(ReviewRecord):
    source: Annotated[Bundle | StoryBundle | Clip | Asset, Field(discriminator="kind")]
    media_sha256: Digest
    model: Literal["gemma-4-e4b-it-q4-k-m"]
    runtime_sha256: dict[Literal["llama-server.exe", "llama-b12532-dll-set",
                                 "gemma-4-E4B-it-Q4_K_M.gguf", "mmproj-gemma-4-E4B-it-BF16.gguf"], Digest] | None
    items: list[SummaryRow] = Field(min_length=1, max_length=12)
    disposition: Literal["NO_FLAG", "REVIEW_REQUIRED"]


def stored_summary(data_dir, operation, plan_digest=None):
    uri = (data_dir / "receipts.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_schema WHERE name='local_media_reviews_v1'").fetchone()
        row = db.execute("""SELECT plan_sha256, summary FROM local_media_reviews_v1
                            WHERE operation_id=?""", (operation,)).fetchone() if exists else None
    if row is None:
        return {"operation_id": operation, "status": "NOT_FOUND"}
    if plan_digest is not None and row[0] != plan_digest:
        return {"operation_id": operation, "status": "CONFLICT"}
    safe = MediaSummary.model_validate_json(row[1]).model_dump(mode="json")
    return {"operation_id": operation, "status": "REVIEW_READY", **safe}


def save_summary(data_dir, operation, plan_digest, result):
    encoded = MediaSummary.model_validate_json(json.dumps(result)).model_dump_json()
    uri = (data_dir / "receipts.sqlite3").as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS local_media_reviews_v1 (
            operation_id TEXT PRIMARY KEY, plan_sha256 TEXT NOT NULL, summary TEXT NOT NULL
        )""")
        db.execute("INSERT OR IGNORE INTO local_media_reviews_v1 VALUES (?,?,?)", (operation, plan_digest, encoded))
    return stored_summary(data_dir, operation, plan_digest)


def verified_source(data_dir, choice, *, include_rate=False):
    if isinstance(choice, Bundle):
        folder = data_dir / COMFY_HISTORY / choice.bundle_sha256
        review = ComfyEpisodeReview(data_dir, directory=folder, version=choice.bundle_sha256)
        manifest = review.manifest()
        _, media = review.read(MP4_NAME, manifest)
        picture = manifest["probe"]["streams"][0]
        source = (media, manifest["files"][MP4_NAME], int(picture["nb_frames"]))
        return (*source, picture["avg_frame_rate"]) if include_rate else source

    if isinstance(choice, StoryBundle):
        operation = str(choice.review_operation_id)
        receipt = read_story_receipt(data_dir, operation)
        if digest_json(receipt) != choice.bundle_sha256:
            raise ValueError("The adopted story review bundle changed")
        _, media = read_story_file(data_dir, operation, VIDEO_NAME, receipt=receipt)
        picture = receipt["video"]
        source = (media, receipt["files"][VIDEO_NAME], picture["frames"])
        return (*source, picture.get("fps") or picture.get("avg_frame_rate")) if include_rate else source

    uri = (data_dir / "receipts.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if isinstance(choice, Asset):
            row = db.execute("""
                SELECT operation_id, revision, receipt_json, media, source_sha256, slot
                FROM first_episode_assets WHERE operation_id=?
            """, (str(choice.operation_id),)).fetchone()
            if row is None:
                raise ValueError("Reference receipt unavailable")
            binding = checked_reference(row[:4], source_sha256=row[4], slot=row[5])
            source = (row[3], binding["sha256"], 1)
            return (*source, None) if include_rate else source
        row = db.execute("""
            SELECT receipt_json, evidence_sha256 FROM verified_artifacts_v1
            JOIN node_dispatch_v1 USING(provider_job_id)
            WHERE job_id=? AND provider_job_id=? AND status='SUCCEEDED'
        """, (str(choice.workflow_id), str(choice.provider_job_id))).fetchone()
    if row is None:
        raise ValueError("Verified clip receipt unavailable")
    receipt = json.loads(row[0])
    if ((receipt["provider_job_id"], receipt["sha256"], receipt["full_decode"])
            != (str(choice.provider_job_id), row[1], "PASS")):
        raise ValueError("Clip receipt does not match the operation")
    media = read_verified_video(data_dir, row[1])
    if len(media) != receipt["bytes"]:
        raise ValueError("Clip size differs from receipt")
    source = (media, row[1], receipt["video"]["frames"])
    return (*source, receipt["video"].get("fps") or receipt["video"].get("avg_frame_rate")) if include_rate else source


def extract_frames(media, frames, folder):
    source = folder / "source.mp4"
    source.write_bytes(media)
    return extract_frames_from_path(source, frames, folder)


def extract_frames_from_path(source, frames, folder):
    source = source.resolve(strict=True)
    selection = "+".join(f"eq(n\\,{index})" for index in frames)
    run_encoder(["-protocol_whitelist", "file,pipe", "-threads", "2", "-i", str(source), "-map", "0:v:0",
                 "-vf", f"select={selection}", "-fps_mode", "passthrough", "-threads:v", "2",
                 "-frames:v", str(len(frames)), "sample-%02d.png"], folder=folder, timeout=75)
    return {index: (folder / f"sample-{position:02d}.png").read_bytes()
            for position, index in enumerate(frames, 1)}


def model_image(frame, item):
    pixels = review_pixels(frame, item.crop_percent)
    with Image.open(BytesIO(pixels)) as image:
        if max(image.size) <= item.max_edge:
            return pixels
        image.thumbnail((item.max_edge, item.max_edge), Image.Resampling.LANCZOS)
        result = BytesIO()
        image.save(result, format="PNG")
        return result.getvalue()


def check_media(data_dir, plan, log):
    media, digest, frame_count = verified_source(data_dir, plan.source)
    requested = sorted({item.frame for item in plan.checks})
    if requested[-1] >= frame_count:
        raise ValueError("Sample frame outside the verified media")
    with TemporaryDirectory(prefix=".ls4-local-media-", dir=log.parent) as scratch:
        if isinstance(plan.source, Asset):
            with open_checked_image(media) as image:
                buffer = BytesIO()
                image.save(buffer, format="PNG")
                frames = {0: buffer.getvalue()}
        else:
            frames = extract_frames(media, requested, Path(scratch))
    rows = [{"check_index": index, "frame": item.frame, "frame_sha256": sha256(frames[item.frame]).hexdigest(),
             "status": "INCONCLUSIVE"} for index, item in enumerate(plan.checks, 1)]
    provenance = None
    prepared = {}
    answers = {}
    try:
        with local_model(RUNTIME, log) as (port, key):
            provenance = PROVENANCE
            for item, row in zip(plan.checks, rows, strict=True):
                if item.crop_percent is not None:
                    row["crop_percent"] = list(item.crop_percent)
                try:
                    key_fields = (item.frame, item.crop_percent, item.max_edge)
                    if key_fields not in prepared:
                        pixels = model_image(frames[item.frame], item)
                        prepared[key_fields] = (pixels, sha256(pixels).hexdigest())
                    pixels, row["model_frame_sha256"] = prepared[key_fields]
                    question = (row["model_frame_sha256"], item.check)
                    if question not in answers:
                        answers[question] = infer(port, key, pixels, item.check)
                    prediction = answers[question]
                except (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError):
                    continue
                if prediction != "unclear":
                    row["status"] = "NO_FLAG" if prediction == item.expect else "REVIEW_REQUIRED"
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    return {"source": plan.source.model_dump(mode="json"), "media_sha256": digest, "model": MODEL,
            "runtime_sha256": provenance, "items": rows,
            "disposition": "NO_FLAG" if all(row["status"] == "NO_FLAG" for row in rows) else "REVIEW_REQUIRED"}


def run_review(root, plan, log, operation=None):
    if operation is not None:
        digest = sha256(plan.model_dump_json().encode("utf-8")).hexdigest()
        receipt = stored_summary(root, operation, digest)
        if receipt["status"] != "NOT_FOUND":
            return receipt
    with vision_worker_lock(root) as acquired:
        if operation is not None:
            # A worker may have published between the first read and lock acquisition.
            receipt = stored_summary(root, operation, digest)
            if receipt["status"] != "NOT_FOUND":
                return receipt
        if not acquired or studio_vision_pending(root):
            busy = {"status": "REVIEW_BUSY"}
            if operation is not None:
                busy["operation_id"] = operation
            return busy
        result = check_media(root, plan, log)
        return result if operation is None else save_summary(root, operation, digest, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("data-dir", "plan", "log"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--operation-id", type=UUID, help="Persist a safe summary once under this UUID v4")
    options = parser.parse_args()
    try:
        attach_decoder_job()
        with options.plan.open("rb") as plan:
            content = plan.read(32769)
        if len(content) > 32768:
            raise ValueError("Review plan exceeds 32 KiB")
        specification = ReviewPlan.model_validate_json(content)
        if options.operation_id is not None and options.operation_id.version != 4:
            raise ValueError("Expected a UUID v4")
        operation = str(options.operation_id) if options.operation_id is not None else None
        result = run_review(options.data_dir.resolve(), specification, options.log.resolve(), operation)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, Image.DecompressionBombError,
            sqlite3.Error, subprocess.SubprocessError):
        print(json.dumps({"status": "MEDIA_REVIEW_UNAVAILABLE"}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("disposition") == "NO_FLAG" else 2


if __name__ == "__main__":
    raise SystemExit(main())
