"""Immutable first-episode reference images and shot-audio receipts."""
import base64
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
from typing import Annotated, Literal
import wave

from pydantic import UUID4, AfterValidator, Field, model_validator

from production_plan import PlanRecord, read_first_episode
from reference_image import MAX_BASE64, MAX_BYTES, ReferenceImage
from shot import require_text

ASSETS_PATH = "/api/production/first-episode/assets"
TEXT = Annotated[str, Field(max_length=500), AfterValidator(require_text)]
DIGEST = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ImageGeneration(PlanRecord):
    engine: Literal["Comfy", "ChatGPT"]
    evidence: TEXT


class YokoAdoption(PlanRecord):
    """A reference the user adopted in Yoko: provenance is the Yoko candidate and its exact bytes."""
    source: Literal["yoko-adopted"]
    candidate_id: TEXT
    sha256: DIGEST


# Story references may be generated here or adopted in Yoko; generated frames stay ImageGeneration only.
ReferenceProvenance = ImageGeneration | YokoAdoption


def has_image_generation(binding):
    if not isinstance(binding, dict) or "generation" not in binding:
        return False
    try:
        ImageGeneration.model_validate(binding["generation"])
    except ValueError:
        return False
    return True


def checked_reference(row, *, source_sha256, slot):
    operation, revision, receipt_json, media = row
    receipt = json.loads(receipt_json)
    snapshot = receipt["snapshot"]
    asset = snapshot["asset"]
    if ((receipt["operation_id"], receipt["revision"], receipt["status"], snapshot["slot"], snapshot["source_sha256"]) != (
            operation, revision, "SAVED", slot, source_sha256,
        ) or snapshot["local_use_confirmed"] is not True):
        raise ValueError("Reference receipt does not match its slot")
    if (asset["media_type"] not in {"image/png", "image/jpeg"} or type(media) is not bytes
            or not 0 < len(media) <= MAX_BYTES or asset["size_bytes"] != len(media)
            or sha256(media).hexdigest() != asset["sha256"]):
        raise ValueError("Reference bytes changed")
    binding = {"operation_id": operation, "revision": revision, "sha256": asset["sha256"],
               "media_type": asset["media_type"]}
    if "generation" in snapshot:
        binding["generation"] = ImageGeneration.model_validate(snapshot["generation"]).model_dump()
    return binding


def freeze_references(db, episode):
    source = episode["source_sha256"]
    bindings = {}
    for slot in episode["plan"]["references"]:
        row = db.execute("""
            SELECT operation_id, revision, receipt_json, media FROM first_episode_assets
            WHERE source_sha256=? AND slot=? ORDER BY revision DESC LIMIT 1
        """, (source, slot)).fetchone()
        bindings[slot] = checked_reference(row, source_sha256=source, slot=slot) if row is not None else None
    return bindings


class AssetUpload(PlanRecord):
    operation_id: UUID4
    source_sha256: DIGEST
    slot: Annotated[str, Field(max_length=24)]
    replaces: UUID4 | None
    source: TEXT
    rights: TEXT
    local_use_confirmed: bool
    content: Annotated[str, Field(min_length=4, max_length=MAX_BASE64)]
    generation: ImageGeneration | None = None

    @model_validator(mode="after")
    def confirm_local_use(self):
        if not self.local_use_confirmed:
            raise ValueError("Local production rights must be confirmed")
        return self


def read_asset(upload: AssetUpload, plan: dict) -> tuple[dict, bytes]:
    if upload.slot in plan["references"]:
        image = ReferenceImage.read(upload.content)
        return image.metadata(), image.content

    shots = {f"audio-{shot['number']:02}": shot for shot in plan["shots"]}
    shot = shots.get(upload.slot)
    if shot is None:
        raise ValueError("Invalid production slot")

    content = base64.b64decode(upload.content, validate=True)
    if len(content) > MAX_BYTES:
        raise ValueError("Audio too large")
    with wave.open(BytesIO(content), "rb") as audio:
        rate = audio.getframerate()
        channels = audio.getnchannels()
        frames = audio.getnframes()
        duration_frames = shot["end_frame"] - shot["start_frame"]
        if (audio.getsampwidth() != 2 or channels not in (1, 2) or not (16000 <= rate <= 48000)
                or not (0 < frames * plan["video"]["fps"] <= duration_frames * rate)):
            raise ValueError("Unsupported WAV encoding or duration")
        samples = audio.readframes(frames + 1)
        if len(samples) != frames * channels * 2:
            raise ValueError("WAV frame data does not match header")
    digest = sha256(content).hexdigest()
    return {
        "asset_id": f"sha256:{digest}",
        "sha256": digest,
        "media_type": "audio/wav",
        "size_bytes": len(content),
        "sample_rate": rate,
        "channels": channels,
        "sample_frames": frames,
    }, content


class EpisodeAssets:
    def __init__(self, db_uri: str):
        self.db_uri = db_uri
        with closing(sqlite3.connect(f"{db_uri}?mode=rw", uri=True)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS first_episode_assets (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    receipt_json TEXT NOT NULL,
                    media BLOB NOT NULL,
                    UNIQUE (source_sha256, slot, revision)
                )
            """)

    def save(self, upload: AssetUpload, *, verify_predecessor=None) -> dict:
        operation = str(upload.operation_id)
        snapshot = upload.model_dump(mode="json", exclude={"content", "operation_id"})
        if upload.generation is None:
            snapshot.pop("generation")
        previous = self.get(operation)
        if previous["status"] == "SAVED":
            return self.replay(previous, upload.content, snapshot)

        episode = read_first_episode()
        if upload.source_sha256 != episode["source_sha256"]:
            return {"operation_id": operation, "status": "CONFLICT", "message": "首集版本已變更，請重開分鏡。"}
        if (upload.slot in episode["plan"]["references"]) != (upload.generation is not None):
            raise ValueError("首集參考圖必須填寫 Comfy 或 ChatGPT 的生成來源與紀錄。")
        metadata, content = read_asset(upload, episode["plan"])
        with closing(sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            original = self.find(db, operation)
            if original is not None:
                return self.replay(original, upload.content, snapshot)

            if verify_predecessor is not None:
                verify_predecessor(db)
            return self.insert(db, operation, snapshot, metadata, content)

    @staticmethod
    def insert(db, operation, snapshot, metadata, content):
        digest, slot = snapshot["source_sha256"], snapshot["slot"]
        latest = db.execute("""
            SELECT operation_id, revision FROM first_episode_assets
            WHERE source_sha256 = ? AND slot = ? ORDER BY revision DESC LIMIT 1
        """, (digest, slot)).fetchone()
        if snapshot["replaces"] != (latest[0] if latest else None):
            return {"operation_id": operation, "status": "CONFLICT", "message": "此欄位已更新，請重新核對後採用。"}
        revision = latest[1] + 1 if latest else 1
        receipt = {
            "operation_id": operation, "status": "SAVED", "revision": revision,
            "snapshot": {**snapshot, "asset": metadata}, "created_at": datetime.now(timezone.utc).isoformat(),
        }
        db.execute("""
            INSERT INTO first_episode_assets (operation_id, source_sha256, slot, revision, receipt_json, media)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (operation, digest, slot, revision, json.dumps(receipt, ensure_ascii=False), content))
        return receipt

    @staticmethod
    def replay(original: dict, encoded: str, snapshot: dict) -> dict:
        original_snapshot = {**original["snapshot"]}
        digest = original_snapshot.pop("asset")["sha256"]
        if original_snapshot == snapshot and sha256(base64.b64decode(encoded, validate=True)).hexdigest() == digest:
            return original
        return {
            "operation_id": original["operation_id"], "status": "CONFLICT",
            "message": "此 ID 已保存不同素材。請查原收據。",
        }

    def get(self, operation: str) -> dict:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            return self.find(db, operation) or {
                "operation_id": operation, "status": "UNKNOWN", "message": "目前未查到素材收據，請保留原操作 ID。",
            }

    def current(self, source_sha256: str) -> dict:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            rows = db.execute("""
                SELECT slot, receipt_json FROM first_episode_assets AS asset WHERE source_sha256 = ?
                AND revision = (
                    SELECT MAX(revision) FROM first_episode_assets
                    WHERE source_sha256 = asset.source_sha256 AND slot = asset.slot
                )
            """, (source_sha256,))
            return {slot: json.loads(receipt) for slot, receipt in rows}

    def media(self, operation: str) -> tuple[str, bytes] | None:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            row = db.execute("""
                SELECT receipt_json, media FROM first_episode_assets WHERE operation_id = ?
            """, (operation,)).fetchone()
        if row:
            return json.loads(row[0])["snapshot"]["asset"]["media_type"], row[1]
        return None

    @staticmethod
    def find(db: sqlite3.Connection, operation: str) -> dict | None:
        row = db.execute(
            "SELECT receipt_json FROM first_episode_assets WHERE operation_id = ?", (operation,),
        ).fetchone()
        return json.loads(row[0]) if row else None
