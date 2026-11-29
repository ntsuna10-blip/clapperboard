"""Immutable approved story images and the shared storyboard preflight."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from typing import Annotated

from pydantic import Field, UUID4, model_validator

from content_index import digest_json
from episode_assets import ImageGeneration, ReferenceProvenance, TEXT, YokoAdoption
from reference_image import STORY_KEYFRAME_MAX_BASE64, ReferenceImage, approved_reference_limit
from story_draft import Record, StoryDraft
from workflows import Workflows


STORY_PRODUCTION_PATH = "/api/story-production"
STORY_ASSETS_PATH = "/api/story-assets"


class StoryAssetUpload(Record):
    operation_id: UUID4
    story_operation_id: UUID4
    slot: Annotated[str, Field(pattern=r"^(?:[CLP]\d{2}|shot-\d{2}-(?:start|end))$")]
    replaces: UUID4 | None
    rights: TEXT
    local_use_confirmed: bool
    generation: ReferenceProvenance
    content: Annotated[str, Field(min_length=4, max_length=STORY_KEYFRAME_MAX_BASE64)]

    @model_validator(mode="after")
    def confirm_local_use(self):
        if not self.local_use_confirmed:
            raise ValueError("Local production rights must be confirmed")
        if isinstance(self.generation, YokoAdoption) and not self.slot[0] in "CLP":
            raise ValueError("Only character, scene and prop references can be adopted from Yoko")
        return self


class StoryCandidateAdoption(Record):
    operation_id: UUID4
    story_operation_id: UUID4
    candidate_id: UUID4
    replaces: UUID4 | None
    rights: TEXT
    local_use_confirmed: bool


def read_source(db, operation):
    row = db.execute("SELECT payload FROM workflow_templates_v1 WHERE operation_id=?", (operation,)).fetchone()
    workflow = json.loads(row[0]) if row else {}
    if not workflow.get("story_draft"):
        return {"status": "NOT_FOUND", "message": "查無已採用的故事。"}, None
    draft = StoryDraft.model_validate_json(json.dumps(workflow["story_draft"]))
    head = Workflows.story_head(db, draft.story_id)
    if head is None or tuple(head) != (operation, draft.revision):
        return {"status": "STALE", "message": "故事修訂已變更，請重新選版。",
                "current_operation_id": head[0] if head else None}, None
    return {"story_operation_id": operation, "title": workflow["title"], "story_id": draft.story_id,
            "revision": draft.revision, "story_sha256": digest_json(workflow["story_draft"])}, draft


def requirements(draft):
    return {shot.number: sorted(shot.assets) + [f"shot-{shot.number:02}-{edge}" for edge in ("start", "end")]
            for shot in draft.shots}


def checked_asset(row, source):
    slot, operation, revision, raw, media = row
    receipt = json.loads(raw)
    generation = receipt["generation"]
    if isinstance(generation, dict) and generation.get("source") == "yoko-adopted":
        adopted = YokoAdoption.model_validate(generation)
        if slot[0] not in "CLP" or adopted.sha256 != receipt["asset"]["sha256"]:
            raise ValueError("Adopted Yoko reference does not match its saved bytes")
    else:
        ImageGeneration.model_validate(generation)
    if (receipt["operation_id"], receipt["revision"], receipt["slot"], receipt["story_operation_id"],
            receipt["story_sha256"], receipt["local_use_confirmed"], receipt["status"]) != (
            operation, revision, slot, source["story_operation_id"], source["story_sha256"], True, "SAVED"):
        raise ValueError("Asset receipt does not match the current slot")
    if (receipt["asset"]["size_bytes"] != len(media)
            or sha256(media).hexdigest() != receipt["asset"]["sha256"]):
        raise ValueError("Asset bytes changed")
    return receipt


def current_asset(db, source, slot):
    row = db.execute("""
        SELECT slot, operation_id, revision, receipt, media FROM story_asset_receipts_v1
        WHERE story_operation_id=? AND slot=? ORDER BY revision DESC LIMIT 1
    """, (source["story_operation_id"], slot)).fetchone()
    if row is None:
        raise ValueError("Missing current story material")
    return checked_asset(row, source), row[4]


class StoryProduction:
    def __init__(self, db_uri):
        self.db_uri = db_uri
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS story_asset_receipts_v1 (
                    operation_id TEXT PRIMARY KEY, story_operation_id TEXT NOT NULL,
                    slot TEXT NOT NULL, revision INTEGER NOT NULL, receipt TEXT NOT NULL, media BLOB NOT NULL,
                    UNIQUE(story_operation_id, slot, revision)
                )
            """)

    def connect(self, mode="rw"):
        return sqlite3.connect(f"{self.db_uri}?mode={mode}", uri=True)

    @staticmethod
    def preflight(db, operation):
        source, draft = read_source(db, operation)
        if draft is None:
            return source
        needed = requirements(draft)
        rows = db.execute("""
            SELECT a.slot, a.operation_id, a.revision, a.receipt, a.media FROM story_asset_receipts_v1 a
            JOIN (
                SELECT slot, max(revision) AS revision FROM story_asset_receipts_v1
                WHERE story_operation_id=? GROUP BY slot
            ) current ON current.slot=a.slot AND current.revision=a.revision
            WHERE a.story_operation_id=?
        """, (operation, operation))
        verified, damaged = {}, {}
        for row in rows:
            slot, asset_operation = row[:2]
            try:
                verified[slot] = checked_asset(row, source)
            except (ValueError, KeyError, TypeError):
                damaged[slot] = asset_operation
        stale = {}
        for slot, receipt in list(verified.items()):
            lineage = receipt.get("candidate", {}).get("anchors", {})
            if any(verified.get(ref, {}).get("operation_id") != saved for ref, saved in lineage.items()):
                stale[slot] = verified.pop(slot)["operation_id"]
        shots = [{
            "number": number,
            "missing": [slot for slot in slots if slot not in verified and slot not in damaged and slot not in stale],
            "damaged": [slot for slot in slots if slot in damaged],
            **({"stale": [slot for slot in slots if slot in stale]} if any(slot in stale for slot in slots) else {}),
        } for number, slots in needed.items()]
        slots = sorted(set().union(*needed.values()))
        ready = sum(not shot["missing"] and not shot["damaged"] and not shot.get("stale") for shot in shots)
        return {**source, "status": "STORY_PREFLIGHT", "shots_total": len(shots), "shots_ready": ready,
                "slots": slots, "assets": verified, "damaged_assets": damaged, "stale_assets": stale, "shots": shots}

    def preview(self, operation):
        with closing(self.connect("ro")) as db:
            db.execute("BEGIN")
            return self.preflight(db, operation)

    @staticmethod
    def freeze_trial(db, preview, number, route_slots=()):
        source, draft = read_source(db, preview["story_operation_id"])
        if draft is None:
            return None
        required = requirements(draft).get(number)
        assets = preview["assets"]
        if not required:
            return None
        required = tuple(dict.fromkeys((*required, *route_slots)))
        if any(slot not in assets for slot in required):
            return None
        selected = {slot: assets[slot] for slot in required}
        if any(assets[slot].get("candidate") is None for slot in required if slot.startswith("shot-")):
            return None
        shot = next(shot for shot in draft.shots if shot.number == number)
        return {"number": number, "source_sha256": source["story_sha256"], "revision": source["revision"],
                "fps": draft.fps, "aspect_ratio": draft.aspect_ratio, "shot": shot.model_dump(mode="json"),
                "assets": selected}

    def save(self, args, *, candidate=None):
        operation = str(args.operation_id)
        source_id = str(args.story_operation_id)
        maximum = approved_reference_limit(candidate["approval"] if candidate is not None else {})
        image = ReferenceImage.read(args.content, maximum=maximum)
        choice = args.model_dump(mode="json", exclude={"content"})
        choice["asset"] = image.metadata()
        if isinstance(args.generation, YokoAdoption) and args.generation.sha256 != choice["asset"]["sha256"]:
            return {"status": "INVALID_PROVENANCE", "message": "洋子採用素材的雜湊與上傳圖片不符。"}
        if candidate is not None:
            choice["candidate"] = {"operation_id": candidate["operation_id"],
                                   "receipt_sha256": candidate["evidence_sha256"],
                                   "anchors": {anchor["slot"]: anchor["asset_operation_id"]
                                               for anchor in candidate["approval"].get("shot_anchors", [])}}
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = self.find(db, operation)
            if existing:
                if all(existing.get(key) == value for key, value in choice.items()) and (
                        "candidate" in existing) == (candidate is not None):
                    return existing
                return {"status": "CONFLICT", "operation_id": operation, "message": "原操作 ID 已保存其他圖片。"}
            source, draft = read_source(db, source_id)
            if draft is None:
                return source
            if args.slot not in set().union(*requirements(draft).values()):
                return {"status": "INVALID_SLOT", "message": "此素材槽位不屬於該修訂。"}
            if candidate is not None and not candidate_matches(db, source, draft, args.slot, candidate):
                return {"status": "STALE", "message": "候選圖的故事或參考圖已改版，請重新產生此影格。"}
            previous = db.execute("""
                SELECT operation_id, revision FROM story_asset_receipts_v1
                WHERE story_operation_id=? AND slot=? ORDER BY revision DESC LIMIT 1
            """, (source_id, args.slot)).fetchone()
            current, revision = previous or (None, 0)
            if choice["replaces"] != current:
                return {"status": "STALE", "message": "素材已改版，請重新載入。",
                        "current_operation_id": current}
            receipt = {**choice, "status": "SAVED", "revision": revision + 1, "story_sha256": source["story_sha256"]}
            db.execute("INSERT INTO story_asset_receipts_v1 VALUES (?, ?, ?, ?, ?, ?)",
                       (operation, source_id, args.slot, revision + 1, json.dumps(receipt), image.content))
            return receipt

    @staticmethod
    def find(db, operation):
        row = db.execute("SELECT receipt FROM story_asset_receipts_v1 WHERE operation_id=?", (operation,)).fetchone()
        return json.loads(row[0]) if row else None

    def get(self, operation):
        with closing(self.connect("ro")) as db:
            return self.find(db, operation) or {"status": "UNKNOWN", "operation_id": operation}

    def media(self, operation):
        with closing(self.connect("ro")) as db:
            row = db.execute("SELECT receipt, media FROM story_asset_receipts_v1 WHERE operation_id=?",
                             (operation,)).fetchone()
        if row is None:
            return None
        receipt, media = row
        metadata = json.loads(receipt)["asset"]
        if (metadata["media_type"] not in {"image/png", "image/jpeg"} or metadata["size_bytes"] != len(media)
                or metadata["sha256"] != sha256(media).hexdigest()):
            return None
        return metadata["media_type"], media


def candidate_matches(db, source, draft, slot, candidate):
    approval = candidate["approval"]
    if (approval.get("slot"), approval.get("story_operation_id"), approval.get("source_sha256")) != (
            slot, source["story_operation_id"], source["story_sha256"]):
        return False
    if slot in draft.assets:
        return approval.get("variant", "canonical") == "canonical" and not approval.get("shot_anchors")
    shot = next((item for item in draft.shots
                 if slot in {f"shot-{item.number:02}-start", f"shot-{item.number:02}-end"}), None)
    anchors = approval.get("shot_anchors", [])
    if (shot is None or approval.get("variant") != "keyframe" or approval.get("shot_number") != shot.number
            or [anchor["slot"] for anchor in anchors] != sorted(shot.assets)):
        return False
    try:
        for anchor in anchors:
            receipt, _ = current_asset(db, source, anchor["slot"])
            if (receipt["operation_id"], receipt["asset"]["sha256"], receipt["asset"]["media_type"]) != (
                    anchor["asset_operation_id"], anchor["sha256"], anchor["media_type"]):
                return False
    except (ValueError, KeyError, TypeError):
        return False
    return True
