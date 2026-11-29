"""Persistent-config Gemini preproduction adapters (image, image-edit, Lyria 3 BGM).

Designed to coexist with local ComfyUI (`story-preproduction-comfy.json`).
No paid API call is ever executed unless `allow_paid_calls=True` AND the
DPAPI-protected `ProviderSettings` billing gate passes.
"""

from __future__ import annotations

from base64 import b64decode, b64encode
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPSConnection
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from typing import Any, Callable, Literal
import uuid
import wave

from pydantic import BaseModel, ConfigDict, Field

from content_index import digest_json
from provider_settings import ProviderSettings, unprotect_key


import release_env
def operation_for(kind: str, story_id: str, slot: str) -> uuid.UUID:
    """Deterministic UUIDv5 operation ID for preproduction slots and repairs."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"ls5:{kind}:{story_id}:{slot}")

GEMINI_API_HOST = "generativelanguage.googleapis.com"
GEMINI_CONFIG_FILENAME = "gemini-preproduction-config.json"
DEFAULT_FFMPEG = Path(
    release_env.ffmpeg_exe()
)

RouteMode = Literal["comfyui", "gemini", "comfyui_then_gemini", "gemini_then_comfyui"]
ImageModel = Literal[
    "gemini-3.1-flash-image-preview",
    "gemini-3-pro-image-preview",
    "gemini-2.5-flash-image",
]
MusicModel = Literal[
    "lyria-3-clip-preview",
    "lyria-3-pro-preview",
]
AspectRatio = Literal["1:1", "3:4", "4:3", "9:16", "16:9"]
ImageSize = Literal["1K", "2K", "4K"]

# Transport signature: (method, path, headers, payload_dict) -> (status, resp_headers, body_bytes)
TransportFn = Callable[[str, str, dict[str, str], dict[str, Any]], tuple[int, dict[str, str], bytes]]
TranscodeFn = Callable[[bytes, str], bytes]


class GeminiAdapterError(RuntimeError):
    def __init__(self, status: str, message: str, *, receipt: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.receipt = receipt or {}


class GeminiPreproductionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    route_mode: RouteMode = "comfyui"
    allow_paid_calls: bool = False
    image_model: ImageModel = "gemini-3.1-flash-image-preview"
    image_edit_model: ImageModel = "gemini-3.1-flash-image-preview"
    music_model: MusicModel = "lyria-3-clip-preview"
    aspect_ratio: AspectRatio = "9:16"
    image_size: ImageSize = "2K"
    max_reference_images: int = Field(default=5, ge=1, le=14)
    estimated_image_cost_cents: int = Field(default=4, ge=0, le=100_000)
    estimated_music_cost_cents: int = Field(default=10, ge=0, le=100_000)
    music_enabled: bool = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db_connect(db_uri: str, *, mode: str = "rw", isolation_level: str | None = "") -> sqlite3.Connection:
    sep = "&" if "?" in db_uri else "?"
    conn = sqlite3.connect(f"{db_uri}{sep}mode={mode}", uri=True, timeout=5.0, isolation_level=isolation_level)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_gemini_receipts_schema(db_uri: str) -> None:
    with closing(_db_connect(db_uri, mode="rwc")) as db, db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS gemini_media_receipts_v1 (
                operation_id TEXT PRIMARY KEY NOT NULL,
                story_operation_id TEXT NOT NULL,
                slot TEXT NOT NULL,
                adapter_kind TEXT NOT NULL,
                model TEXT NOT NULL,
                request_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                response_id TEXT,
                cost_cents INTEGER NOT NULL DEFAULT 0,
                asset_sha256 TEXT,
                media_type TEXT,
                receipt_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS workbench_story_music_v1 (
                operation_id TEXT PRIMARY KEY NOT NULL,
                content BLOB NOT NULL
            )
            """
        )


def default_http_transport(
    method: str,
    path: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[int, dict[str, str], bytes]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with closing(HTTPSConnection(GEMINI_API_HOST, timeout=60)) as conn:
        conn.request(method, path, body, headers)
        with conn.getresponse() as resp:
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, resp.read(32 * 1024 * 1024)


def transcode_audio_to_pcm_wav(raw_bytes: bytes, input_ext: str = "mp3", ffmpeg_path: Path = DEFAULT_FFMPEG) -> bytes:
    """Transcode MP3/audio bytes into 48kHz stereo 16-bit PCM WAV via FFmpeg."""
    if input_ext.lower().lstrip(".") == "wav":
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            if wf.getframerate() > 0 and wf.getnframes() > 0:
                return raw_bytes
    with tempfile.TemporaryDirectory(prefix="ls5-lyria-") as tmp:
        tmp_dir = Path(tmp)
        src = tmp_dir / f"in.{input_ext.lstrip('.')}"
        dst = tmp_dir / "out.wav"
        src.write_bytes(raw_bytes)
        subprocess.run(
            [
                str(ffmpeg_path),
                "-v",
                "error",
                "-y",
                "-i",
                str(src),
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(dst),
            ],
            check=True,
            timeout=60,
        )
        return dst.read_bytes()


def validate_pcm_wav(wav_bytes: bytes, *, max_bytes: int = 30 * 1024 * 1024) -> dict[str, Any]:
    if not wav_bytes or len(wav_bytes) > max_bytes:
        raise GeminiAdapterError("FAILED", f"WAV size out of bounds: {len(wav_bytes)} bytes")
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            frames = wf.getnframes()
            width = wf.getsampwidth()
            channels = wf.getnchannels()
            rate = wf.getframerate()
            pcm = wf.readframes(frames)
            if rate <= 0 or frames <= 0 or width not in (1, 2, 3, 4) or channels not in (1, 2):
                raise GeminiAdapterError("FAILED", "Invalid WAV audio parameters")
            if len(pcm) != frames * width * channels:
                raise GeminiAdapterError("FAILED", "Incomplete WAV PCM frames")
            duration_ms = round(frames * 1000 / rate)
    except wave.Error as exc:
        raise GeminiAdapterError("FAILED", f"Invalid WAV container: {exc}") from exc
    return {
        "media_type": "audio/wav",
        "size_bytes": len(wav_bytes),
        "sha256": sha256(wav_bytes).hexdigest(),
        "duration_ms": duration_ms,
        "sample_rate": rate,
        "channels": channels,
    }


def _read_gemini_key(db_uri: str) -> str | None:
    with closing(_db_connect(db_uri, mode="ro")) as db:
        row = db.execute(
            "SELECT protected_key FROM provider_preferences_v1 WHERE provider='gemini'"
        ).fetchone()
    if row is None or row[0] is None:
        return None
    return unprotect_key(row[0])


class GeminiMediaConfigStore:
    """Persists `GeminiPreproductionConfig` and enforces billing/budget gates."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / GEMINI_CONFIG_FILENAME

    def load(self) -> GeminiPreproductionConfig:
        if not self.config_path.exists():
            return GeminiPreproductionConfig()
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        return GeminiPreproductionConfig.model_validate(raw)

    def save(self, config: GeminiPreproductionConfig | dict[str, Any]) -> GeminiPreproductionConfig:
        validated = config if isinstance(config, GeminiPreproductionConfig) else GeminiPreproductionConfig.model_validate(config)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(validated.model_dump(mode="json"), ensure_ascii=False, indent=2)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.data_dir, prefix=".gemini-cfg-", suffix=".tmp", delete=False
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(payload)
        os.replace(tmp_path, self.config_path)
        return validated

    def validate_billing_gate(
        self,
        db_uri: str,
        config: GeminiPreproductionConfig,
        estimated_cents: int,
        *,
        key_reader: Callable[[str], str | None] = _read_gemini_key,
    ) -> dict[str, Any]:
        if not config.allow_paid_calls:
            return {"ok": False, "status": "BLOCKED_PAID_DISABLED", "reason": "allow_paid_calls is false"}
        settings = ProviderSettings(db_uri).get()
        gem = settings["providers"]["gemini"]
        if not gem["enabled"] or not gem["key_configured"]:
            return {
                "ok": False,
                "status": "BLOCKED_BILLING_GATE",
                "reason": "Gemini provider must be enabled with an encrypted API key and paid_project_confirmed=True",
            }
        with closing(_db_connect(db_uri, mode="ro")) as db:
            spent_row = db.execute(
                "SELECT COALESCE(SUM(cost_cents), 0) FROM gemini_media_receipts_v1 WHERE status IN ('SUBMITTING', 'SAVED', 'READY_FOR_REVIEW', 'UNKNOWN')"
            ).fetchone()
            spent_cents = int(spent_row[0]) if spent_row else 0
        max_cost = int(gem["max_cost"])
        if spent_cents + estimated_cents > max_cost:
            return {
                "ok": False,
                "status": "BLOCKED_BILLING_GATE",
                "reason": f"Budget cap exceeded: spent={spent_cents} + next={estimated_cents} > max_cost={max_cost}",
            }
        api_key = key_reader(db_uri)
        if not api_key:
            return {"ok": False, "status": "BLOCKED_BILLING_GATE", "reason": "Gemini API key missing"}
        return {"ok": True, "api_key": api_key, "spent_cents": spent_cents, "max_cost": max_cost}


class _BaseGeminiReceiptMixin:
    def __init__(
        self,
        db_uri: str,
        config_store: GeminiMediaConfigStore,
        *,
        transport: TransportFn = default_http_transport,
        key_reader: Callable[[str], str | None] = _read_gemini_key,
    ) -> None:
        self.db_uri = db_uri
        self.config_store = config_store
        self.transport = transport
        self.key_reader = key_reader
        ensure_gemini_receipts_schema(db_uri)

    def _lookup_receipt(self, operation_id: str) -> dict[str, Any] | None:
        with closing(_db_connect(self.db_uri, mode="ro")) as db:
            row = db.execute(
                "SELECT request_sha256, status, receipt_json FROM gemini_media_receipts_v1 WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
        if row is None:
            return None
        return {"request_sha256": row["request_sha256"], "status": row["status"], **json.loads(row["receipt_json"])}

    def _begin_idempotent(
        self,
        *,
        operation_id: str,
        story_operation_id: str,
        slot: str,
        adapter_kind: str,
        model: str,
        request_sha: str,
        cost_cents: int,
    ) -> dict[str, Any] | None:
        existing = self._lookup_receipt(operation_id)
        if existing is not None:
            if existing["request_sha256"] != request_sha:
                return {"status": "CONFLICT", "operation_id": operation_id, "slot": slot, "reason": "REQUEST_SHA_MISMATCH"}
            if existing["status"] == "UNKNOWN":
                return {**existing, "reused_receipt": True, "halted_unknown": True}
            return {**existing, "reused_receipt": True}

        now = _now_iso()
        initial_receipt = {
            "operation_id": operation_id,
            "story_operation_id": story_operation_id,
            "slot": slot,
            "adapter_kind": adapter_kind,
            "model": model,
            "status": "SUBMITTING",
            "cost_cents": cost_cents,
        }
        with closing(_db_connect(self.db_uri, mode="rw")) as db, db:
            db.execute(
                """
                INSERT INTO gemini_media_receipts_v1
                (operation_id, story_operation_id, slot, adapter_kind, model, request_sha256, status, cost_cents, receipt_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'SUBMITTING', ?, ?, ?, ?)
                """,
                (
                    operation_id,
                    story_operation_id,
                    slot,
                    adapter_kind,
                    model,
                    request_sha,
                    cost_cents,
                    json.dumps(initial_receipt, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return None

    def _reserve_and_begin_idempotent(
        self,
        *,
        config: GeminiPreproductionConfig,
        operation_id: str,
        story_operation_id: str,
        slot: str,
        adapter_kind: str,
        model: str,
        request_sha: str,
        cost_cents: int,
    ) -> dict[str, Any]:
        existing = self._lookup_receipt(operation_id)
        if existing is not None:
            if existing["request_sha256"] != request_sha:
                return {"status": "CONFLICT", "operation_id": operation_id, "slot": slot, "reason": "REQUEST_SHA_MISMATCH"}
            if existing["status"] == "UNKNOWN":
                return {**existing, "reused_receipt": True, "halted_unknown": True}
            return {**existing, "reused_receipt": True}

        if not config.allow_paid_calls:
            return {"status": "BLOCKED_PAID_DISABLED", "operation_id": operation_id, "slot": slot, "reason": "allow_paid_calls is false"}
        settings = ProviderSettings(self.db_uri).get()
        gem = settings["providers"]["gemini"]
        if not gem["enabled"] or not gem["key_configured"]:
            return {
                "status": "BLOCKED_BILLING_GATE",
                "operation_id": operation_id,
                "slot": slot,
                "reason": "Gemini provider must be enabled with an encrypted API key and paid_project_confirmed=True",
            }
        api_key = self.key_reader(self.db_uri)
        if not api_key:
            return {"status": "BLOCKED_BILLING_GATE", "operation_id": operation_id, "slot": slot, "reason": "Gemini API key missing"}
        max_cost = int(gem["max_cost"])

        now = _now_iso()
        initial_receipt = {
            "operation_id": operation_id,
            "story_operation_id": story_operation_id,
            "slot": slot,
            "adapter_kind": adapter_kind,
            "model": model,
            "status": "SUBMITTING",
            "cost_cents": cost_cents,
        }
        with closing(_db_connect(self.db_uri, mode="rw", isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT request_sha256, status, receipt_json FROM gemini_media_receipts_v1 WHERE operation_id=?",
                    (operation_id,),
                ).fetchone()
                if row is not None:
                    db.execute("ROLLBACK")
                    prev = {"request_sha256": row["request_sha256"], "status": row["status"], **json.loads(row["receipt_json"])}
                    if prev["request_sha256"] != request_sha:
                        return {"status": "CONFLICT", "operation_id": operation_id, "slot": slot, "reason": "REQUEST_SHA_MISMATCH"}
                    if prev["status"] == "UNKNOWN":
                        return {**prev, "reused_receipt": True, "halted_unknown": True}
                    return {**prev, "reused_receipt": True}

                spent_row = db.execute(
                    "SELECT COALESCE(SUM(cost_cents), 0) FROM gemini_media_receipts_v1 WHERE status IN ('SUBMITTING', 'SAVED', 'READY_FOR_REVIEW', 'UNKNOWN')"
                ).fetchone()
                spent_cents = int(spent_row[0]) if spent_row else 0
                if spent_cents + cost_cents > max_cost:
                    db.execute("ROLLBACK")
                    return {
                        "status": "BLOCKED_BILLING_GATE",
                        "operation_id": operation_id,
                        "slot": slot,
                        "reason": f"Budget cap exceeded: spent={spent_cents} + next={cost_cents} > max_cost={max_cost}",
                    }
                db.execute(
                    """
                    INSERT INTO gemini_media_receipts_v1
                    (operation_id, story_operation_id, slot, adapter_kind, model, request_sha256, status, cost_cents, receipt_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'SUBMITTING', ?, ?, ?, ?)
                    """,
                    (
                        operation_id,
                        story_operation_id,
                        slot,
                        adapter_kind,
                        model,
                        request_sha,
                        cost_cents,
                        json.dumps(initial_receipt, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        return {"_reserved": True, "api_key": api_key}

    def _finalize_receipt(
        self,
        *,
        operation_id: str,
        status: str,
        cost_cents: int,
        receipt: dict[str, Any],
        response_id: str | None = None,
        asset_sha256: str | None = None,
        media_type: str | None = None,
    ) -> dict[str, Any]:
        full = {"operation_id": operation_id, "status": status, "cost_cents": cost_cents, **receipt}
        with closing(_db_connect(self.db_uri, mode="rw")) as db, db:
            db.execute(
                """
                UPDATE gemini_media_receipts_v1
                SET status=?, response_id=?, cost_cents=?, asset_sha256=?, media_type=?, receipt_json=?, updated_at=?
                WHERE operation_id=?
                """,
                (
                    status,
                    response_id,
                    cost_cents,
                    asset_sha256,
                    media_type,
                    json.dumps(full, ensure_ascii=False),
                    _now_iso(),
                    operation_id,
                ),
            )
        return full


def _extract_image_part(body_json: dict[str, Any]) -> tuple[bytes, str] | None:
    for cand in body_json.get("candidates", []):
        content = cand.get("content") or {}
        for part in content.get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                return b64decode(inline["data"]), mime
    return None


class GeminiImageAdapter(_BaseGeminiReceiptMixin):
    """Generates missing canonical reference images (`C/L/P` slots) via Gemini generateContent."""

    def generate_reference(
        self,
        *,
        story_operation_id: str,
        slot: str,
        prompt: str,
        config: GeminiPreproductionConfig | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        cfg = config or self.config_store.load()
        op_id = operation_id or str(operation_for("image", story_operation_id, slot))
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {"aspectRatio": cfg.aspect_ratio, "imageSize": cfg.image_size},
            },
        }
        req_sha = digest_json({"model": cfg.image_model, "slot": slot, "payload": payload})
        reservation = self._reserve_and_begin_idempotent(
            config=cfg,
            operation_id=op_id,
            story_operation_id=story_operation_id,
            slot=slot,
            adapter_kind="image",
            model=cfg.image_model,
            request_sha=req_sha,
            cost_cents=cfg.estimated_image_cost_cents,
        )
        if not reservation.get("_reserved"):
            return reservation

        path = f"/v1beta/models/{cfg.image_model}:generateContent"
        headers = {"x-goog-api-key": reservation["api_key"], "Content-Type": "application/json", "Accept": "application/json"}
        try:
            http_status, _, raw_body = self.transport("POST", path, headers, payload)
        except Exception as exc:
            return self._finalize_receipt(
                operation_id=op_id,
                status="UNKNOWN",
                cost_cents=cfg.estimated_image_cost_cents,
                receipt={"story_operation_id": story_operation_id, "slot": slot, "adapter_kind": "image", "error": str(exc)},
            )

        if http_status != 200:
            return self._finalize_receipt(
                operation_id=op_id,
                status="FAILED",
                cost_cents=0,
                receipt={"story_operation_id": story_operation_id, "slot": slot, "adapter_kind": "image", "http_status": http_status},
            )

        parsed = json.loads(raw_body.decode("utf-8"))
        extracted = _extract_image_part(parsed)
        if extracted is None:
            return self._finalize_receipt(
                operation_id=op_id,
                status="FAILED",
                cost_cents=cfg.estimated_image_cost_cents,
                response_id=parsed.get("responseId"),
                receipt={"story_operation_id": story_operation_id, "slot": slot, "adapter_kind": "image", "reason": "NO_IMAGE_PART"},
            )
        img_bytes, mime = extracted
        img_sha = sha256(img_bytes).hexdigest()
        return self._finalize_receipt(
            operation_id=op_id,
            status="READY_FOR_REVIEW",
            cost_cents=cfg.estimated_image_cost_cents,
            response_id=parsed.get("responseId"),
            asset_sha256=img_sha,
            media_type=mime,
            receipt={
                "story_operation_id": story_operation_id,
                "slot": slot,
                "adapter_kind": "image",
                "model": cfg.image_model,
                "response_id": parsed.get("responseId"),
                "usage": parsed.get("usageMetadata", {}),
                "asset_sha256": img_sha,
                "media_type": mime,
                "image_bytes_b64": b64encode(img_bytes).decode("ascii"),
                "generation": {"engine": "Gemini", "model": cfg.image_model, "evidence": parsed.get("responseId") or op_id},
            },
        )


class GeminiImageEditAdapter(_BaseGeminiReceiptMixin):
    """Generates/repairs shot keyframes (`shot-NN-start`/`shot-NN-end`) using anchor inlineData."""

    def generate_or_edit_keyframe(
        self,
        *,
        story_operation_id: str,
        slot: str,
        prompt: str,
        anchors: list[dict[str, Any]],
        replaces_operation_id: str | None = None,
        config: GeminiPreproductionConfig | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        cfg = config or self.config_store.load()
        if len(anchors) > cfg.max_reference_images:
            return {
                "status": "FAILED",
                "slot": slot,
                "reason": "TOO_MANY_SHOT_REFERENCES",
                "limit": cfg.max_reference_images,
                "received": len(anchors),
            }

        pins = {a["slot"]: a["asset_operation_id"] for a in anchors}
        if operation_id is not None:
            op_id = operation_id
        elif replaces_operation_id:
            op_id = str(operation_for("keyframe-repair", replaces_operation_id, digest_json(pins)))
        else:
            op_id = str(operation_for("image", story_operation_id, slot))

        parts: list[dict[str, Any]] = []
        anchor_lineage = []
        for a in sorted(anchors, key=lambda x: x["slot"]):
            raw = a["bytes"]
            mime = a.get("media_type", "image/png")
            parts.append({"inlineData": {"mimeType": mime, "data": b64encode(raw).decode("ascii")}})
            anchor_lineage.append(
                {
                    "slot": a["slot"],
                    "asset_operation_id": a["asset_operation_id"],
                    "sha256": sha256(raw).hexdigest(),
                    "media_type": mime,
                }
            )
        parts.append({"text": prompt})

        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {"aspectRatio": cfg.aspect_ratio, "imageSize": cfg.image_size},
            },
        }
        req_sha = digest_json({"model": cfg.image_edit_model, "slot": slot, "anchors": anchor_lineage, "prompt": prompt})
        reservation = self._reserve_and_begin_idempotent(
            config=cfg,
            operation_id=op_id,
            story_operation_id=story_operation_id,
            slot=slot,
            adapter_kind="image_edit",
            model=cfg.image_edit_model,
            request_sha=req_sha,
            cost_cents=cfg.estimated_image_cost_cents,
        )
        if not reservation.get("_reserved"):
            return reservation

        path = f"/v1beta/models/{cfg.image_edit_model}:generateContent"
        headers = {"x-goog-api-key": reservation["api_key"], "Content-Type": "application/json", "Accept": "application/json"}
        try:
            http_status, _, raw_body = self.transport("POST", path, headers, payload)
        except Exception as exc:
            return self._finalize_receipt(
                operation_id=op_id,
                status="UNKNOWN",
                cost_cents=cfg.estimated_image_cost_cents,
                receipt={"story_operation_id": story_operation_id, "slot": slot, "adapter_kind": "image_edit", "error": str(exc)},
            )

        if http_status != 200:
            return self._finalize_receipt(
                operation_id=op_id,
                status="FAILED",
                cost_cents=0,
                receipt={"story_operation_id": story_operation_id, "slot": slot, "adapter_kind": "image_edit", "http_status": http_status},
            )

        parsed = json.loads(raw_body.decode("utf-8"))
        extracted = _extract_image_part(parsed)
        if extracted is None:
            return self._finalize_receipt(
                operation_id=op_id,
                status="FAILED",
                cost_cents=cfg.estimated_image_cost_cents,
                response_id=parsed.get("responseId"),
                receipt={"story_operation_id": story_operation_id, "slot": slot, "adapter_kind": "image_edit", "reason": "NO_IMAGE_PART"},
            )
        img_bytes, mime = extracted
        img_sha = sha256(img_bytes).hexdigest()
        return self._finalize_receipt(
            operation_id=op_id,
            status="READY_FOR_REVIEW",
            cost_cents=cfg.estimated_image_cost_cents,
            response_id=parsed.get("responseId"),
            asset_sha256=img_sha,
            media_type=mime,
            receipt={
                "story_operation_id": story_operation_id,
                "slot": slot,
                "adapter_kind": "image_edit",
                "model": cfg.image_edit_model,
                "response_id": parsed.get("responseId"),
                "shot_anchors": anchor_lineage,
                "asset_sha256": img_sha,
                "media_type": mime,
                "image_bytes_b64": b64encode(img_bytes).decode("ascii"),
                "generation": {"engine": "Gemini", "model": cfg.image_edit_model, "evidence": parsed.get("responseId") or op_id},
            },
        )


class GeminiMusicAdapter(_BaseGeminiReceiptMixin):
    """Generates optional BGM via Gemini Interactions API (Lyria 3, stateless `store: false`)."""

    def __init__(
        self,
        db_uri: str,
        config_store: GeminiMediaConfigStore,
        *,
        transport: TransportFn = default_http_transport,
        key_reader: Callable[[str], str | None] = _read_gemini_key,
        transcoder: TranscodeFn = transcode_audio_to_pcm_wav,
    ) -> None:
        super().__init__(db_uri, config_store, transport=transport, key_reader=key_reader)
        self.transcoder = transcoder

    def has_existing_bgm(self, draft_id: str) -> bool:
        with closing(_db_connect(self.db_uri, mode="ro")) as db:
            row = db.execute("SELECT 1 FROM workbench_story_music_v1 WHERE operation_id=?", (draft_id,)).fetchone()
        return row is not None

    def generate_bgm(
        self,
        *,
        story_operation_id: str,
        draft_id: str,
        prompt: str,
        config: GeminiPreproductionConfig | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        if self.has_existing_bgm(draft_id):
            return {"status": "AVAILABLE", "slot": "bgm", "draft_id": draft_id, "preserved_existing_bgm": True}

        cfg = config or self.config_store.load()
        op_id = operation_id or str(operation_for("music", story_operation_id, "bgm"))
        payload = {"model": cfg.music_model, "input": prompt, "store": False}
        req_sha = digest_json({"model": cfg.music_model, "draft_id": draft_id, "payload": payload})
        reservation = self._reserve_and_begin_idempotent(
            config=cfg,
            operation_id=op_id,
            story_operation_id=story_operation_id,
            slot="bgm",
            adapter_kind="music",
            model=cfg.music_model,
            request_sha=req_sha,
            cost_cents=cfg.estimated_music_cost_cents,
        )
        if not reservation.get("_reserved"):
            return reservation

        headers = {"x-goog-api-key": reservation["api_key"], "Content-Type": "application/json", "Accept": "application/json"}
        try:
            http_status, _, raw_body = self.transport("POST", "/v1beta/interactions", headers, payload)
        except Exception as exc:
            return self._finalize_receipt(
                operation_id=op_id,
                status="UNKNOWN",
                cost_cents=cfg.estimated_music_cost_cents,
                receipt={"story_operation_id": story_operation_id, "slot": "bgm", "adapter_kind": "music", "error": str(exc)},
            )

        if http_status != 200:
            return self._finalize_receipt(
                operation_id=op_id,
                status="FAILED",
                cost_cents=0,
                receipt={"story_operation_id": story_operation_id, "slot": "bgm", "adapter_kind": "music", "http_status": http_status},
            )

        parsed = json.loads(raw_body.decode("utf-8"))
        out_audio = parsed.get("output_audio") or {}
        b64_audio = out_audio.get("data")
        if not b64_audio:
            return self._finalize_receipt(
                operation_id=op_id,
                status="FAILED",
                cost_cents=cfg.estimated_music_cost_cents,
                response_id=parsed.get("id"),
                receipt={"story_operation_id": story_operation_id, "slot": "bgm", "adapter_kind": "music", "reason": "NO_AUDIO_OUTPUT"},
            )

        raw_audio = b64decode(b64_audio)
        fmt = (out_audio.get("mime_type") or "audio/mp3").split("/")[-1]
        wav_bytes = self.transcoder(raw_audio, fmt)
        wav_meta = validate_pcm_wav(wav_bytes)
        with closing(_db_connect(self.db_uri, mode="rw")) as db, db:
            db.execute("INSERT OR IGNORE INTO workbench_story_music_v1 VALUES (?, ?)", (draft_id, wav_bytes))

        return self._finalize_receipt(
            operation_id=op_id,
            status="SAVED",
            cost_cents=cfg.estimated_music_cost_cents,
            response_id=parsed.get("id"),
            asset_sha256=wav_meta["sha256"],
            media_type="audio/wav",
            receipt={
                "story_operation_id": story_operation_id,
                "draft_id": draft_id,
                "slot": "bgm",
                "adapter_kind": "music",
                "model": cfg.music_model,
                "response_id": parsed.get("id"),
                "wav_meta": wav_meta,
                "generation": {"engine": "Gemini", "model": cfg.music_model, "evidence": parsed.get("id") or op_id},
            },
        )


class PreproductionMediaRouter:
    """Routes missing preproduction slots between local ComfyUI and Gemini."""

    def __init__(
        self,
        db_uri: str,
        data_dir: Path | str,
        *,
        transport: TransportFn = default_http_transport,
        key_reader: Callable[[str], str | None] = _read_gemini_key,
        transcoder: TranscodeFn = transcode_audio_to_pcm_wav,
    ) -> None:
        self.db_uri = db_uri
        self.config_store = GeminiMediaConfigStore(data_dir)
        self.image_adapter = GeminiImageAdapter(db_uri, self.config_store, transport=transport, key_reader=key_reader)
        self.edit_adapter = GeminiImageEditAdapter(db_uri, self.config_store, transport=transport, key_reader=key_reader)
        self.music_adapter = GeminiMusicAdapter(
            db_uri, self.config_store, transport=transport, key_reader=key_reader, transcoder=transcoder
        )

    def plan_missing_assets(
        self,
        preview: dict[str, Any],
        *,
        draft_id: str | None = None,
        has_music: bool = False,
    ) -> dict[str, Any]:
        cfg = self.config_store.load()
        missing_refs: list[str] = []
        missing_keyframes: list[str] = []
        available_slots: list[str] = []

        assets = preview.get("assets", {})
        stale = preview.get("stale_assets", {})
        for slot in preview.get("slots", []):
            if slot in assets and (not slot.startswith("shot-") or "candidate" in assets[slot]) and slot not in stale:
                available_slots.append(slot)
            elif slot.startswith("shot-"):
                missing_keyframes.append(slot)
            else:
                missing_refs.append(slot)

        bgm_needed = cfg.music_enabled and not has_music and (draft_id is None or not self.music_adapter.has_existing_bgm(draft_id))
        return {
            "route_mode": cfg.route_mode,
            "allow_paid_calls": cfg.allow_paid_calls,
            "available_slots": available_slots,
            "missing_refs": missing_refs,
            "missing_keyframes": missing_keyframes,
            "bgm_needed": bgm_needed,
        }

    def fill_missing(
        self,
        *,
        story_operation_id: str,
        draft_id: str,
        preview: dict[str, Any],
        prompts: dict[str, str],
        shot_anchors_by_slot: dict[str, list[dict[str, Any]]] | None = None,
        bgm_prompt: str | None = None,
        comfy_handler: Callable[[str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        cfg = self.config_store.load()
        has_music = self.music_adapter.has_existing_bgm(draft_id)
        plan = self.plan_missing_assets(preview, draft_id=draft_id, has_music=has_music)
        results: dict[str, Any] = {}

        def _dispatch(slot: str, fn_gemini: Callable[[], dict[str, Any]]) -> dict[str, Any]:
            if cfg.route_mode == "comfyui":
                if comfy_handler is not None:
                    return comfy_handler(slot)
                return {"status": "DEFERRED_TO_COMFYUI", "slot": slot}
            if cfg.route_mode == "comfyui_then_gemini":
                if comfy_handler is not None:
                    local_res = comfy_handler(slot)
                    if local_res.get("status") in {"SAVED", "READY_FOR_REVIEW", "AVAILABLE"}:
                        return local_res
                return fn_gemini()
            if cfg.route_mode == "gemini_then_comfyui":
                gem_res = fn_gemini()
                if gem_res.get("status") in {"SAVED", "READY_FOR_REVIEW", "AVAILABLE", "UNKNOWN", "CONFLICT"}:
                    return gem_res
                if comfy_handler is not None:
                    return comfy_handler(slot)
                return gem_res
            return fn_gemini()

        for slot in plan["missing_refs"]:
            results[slot] = _dispatch(
                slot,
                lambda s=slot: self.image_adapter.generate_reference(
                    story_operation_id=story_operation_id,
                    slot=s,
                    prompt=prompts[s],
                    config=cfg,
                ),
            )

        stale = preview.get("stale_assets", {})
        for slot in plan["missing_keyframes"]:
            anchors = (shot_anchors_by_slot or {}).get(slot, [])
            results[slot] = _dispatch(
                slot,
                lambda s=slot, anc=anchors: self.edit_adapter.generate_or_edit_keyframe(
                    story_operation_id=story_operation_id,
                    slot=s,
                    prompt=prompts[s],
                    anchors=anc,
                    replaces_operation_id=stale.get(s),
                    config=cfg,
                ),
            )

        if plan["bgm_needed"] and bgm_prompt and cfg.route_mode != "comfyui":
            results["bgm"] = self.music_adapter.generate_bgm(
                story_operation_id=story_operation_id,
                draft_id=draft_id,
                prompt=bgm_prompt,
                config=cfg,
            )

        return {
            "story_operation_id": story_operation_id,
            "draft_id": draft_id,
            "plan": plan,
            "results": results,
        }
