"""Offline mock test suite for Gemini preproduction adapters (zero network, zero paid calls)."""

from __future__ import annotations

from base64 import b64encode
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import threading
import time
from urllib.request import Request, urlopen
import wave

import pytest
from pydantic import ValidationError

from production.gemini_media_adapters import (
    GeminiImageAdapter,
    GeminiImageEditAdapter,
    GeminiMediaConfigStore,
    GeminiMusicAdapter,
    GeminiPreproductionConfig,
    PreproductionMediaRouter,
    operation_for,
)
from provider_settings import ProviderSettings
from receipts import Receipts
from studio import StudioServer


def _make_wav_bytes(duration_ms: int = 200, rate: int = 48000) -> bytes:
    frames = int(rate * duration_ms / 1000)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x01\x00" * frames * 2)
    return buf.getvalue()


def _init_db(tmp_path: Path) -> str:
    db_file = tmp_path / "db.sqlite3"
    sqlite3.connect(db_file).close()
    return db_file.as_uri()


def _enable_gemini_budget(db_uri: str, max_cost: int = 100) -> None:
    ps = ProviderSettings(db_uri)
    # Bypass DPAPI key requirement in offline tests by using custom key_reader,
    # while still exercising ProviderSettings enabled + max_cost state in SQLite.
    with closing(ps.connect()) as db, db:
        db.execute(
            """
            INSERT INTO provider_preferences_v1 VALUES ('gemini', 1, ?, X'01020304')
            ON CONFLICT(provider) DO UPDATE SET enabled=1, max_cost=excluded.max_cost, protected_key=X'01020304'
            """,
            (max_cost,),
        )


def test_tc01_config_persistence_and_validation(tmp_path: Path) -> None:
    store = GeminiMediaConfigStore(tmp_path)
    default_cfg = store.load()
    assert default_cfg.route_mode == "comfyui"
    assert default_cfg.allow_paid_calls is False

    updated = store.save(
        {
            "route_mode": "comfyui_then_gemini",
            "allow_paid_calls": False,
            "image_model": "gemini-3-pro-image-preview",
            "image_edit_model": "gemini-3.1-flash-image-preview",
            "music_model": "lyria-3-pro-preview",
            "aspect_ratio": "9:16",
            "image_size": "2K",
            "max_reference_images": 5,
            "music_enabled": True,
        }
    )
    reloaded = store.load()
    assert reloaded == updated
    assert reloaded.image_model == "gemini-3-pro-image-preview"

    with pytest.raises(ValidationError):
        GeminiPreproductionConfig.model_validate({"route_mode": "invalid_route"})
    with pytest.raises(ValidationError):
        GeminiPreproductionConfig.model_validate({"not_a_config_field": True})


def test_tc02_tc03_paid_disabled_and_billing_gate(tmp_path: Path) -> None:
    db_uri = _init_db(tmp_path)
    store = GeminiMediaConfigStore(tmp_path)
    calls = []

    def transport(method, path, headers, payload):
        calls.append((method, path))
        return 200, {}, b"{}"

    adapter = GeminiImageAdapter(db_uri, store, transport=transport, key_reader=lambda _: "fake-key")
    res_disabled = adapter.generate_reference(story_operation_id="story-1", slot="C01", prompt="draw Azhe")
    assert res_disabled["status"] == "BLOCKED_PAID_DISABLED"
    assert calls == []

    cfg = store.save({"route_mode": "gemini", "allow_paid_calls": True, "estimated_image_cost_cents": 20})
    # Gemini not enabled in ProviderSettings -> BLOCKED_BILLING_GATE
    res_no_gate = adapter.generate_reference(story_operation_id="story-1", slot="C01", prompt="draw Azhe", config=cfg)
    assert res_no_gate["status"] == "BLOCKED_BILLING_GATE"
    assert calls == []

    # Enable Gemini with max_cost=10 (< 20 estimated) -> BLOCKED_BILLING_GATE
    _enable_gemini_budget(db_uri, max_cost=10)
    res_over_budget = adapter.generate_reference(story_operation_id="story-1", slot="C01", prompt="draw Azhe", config=cfg)
    assert res_over_budget["status"] == "BLOCKED_BILLING_GATE"
    assert calls == []


def test_tc04_tc05_tc06_available_skip_image_and_multi_ref_edit(tmp_path: Path) -> None:
    db_uri = _init_db(tmp_path)
    _enable_gemini_budget(db_uri, max_cost=500)
    store = GeminiMediaConfigStore(tmp_path)
    cfg = store.save({"route_mode": "gemini", "allow_paid_calls": True, "max_reference_images": 3})

    calls = []
    fake_png = b"\x89PNG\r\n\x1a\nmock-png-bytes"

    def transport(method, path, headers, payload):
        calls.append((method, path, payload))
        resp = {
            "responseId": f"resp-{len(calls)}",
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 120},
            "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64encode(fake_png).decode("ascii")}}]}}],
        }
        return 200, {}, json.dumps(resp).encode("utf-8")

    router = PreproductionMediaRouter(db_uri, tmp_path, transport=transport, key_reader=lambda _: "fake-key")
    preview = {
        "slots": ["C01", "L01", "shot-01-start"],
        "assets": {"C01": {"operation_id": "op-c01"}},  # AVAILABLE -> must be skipped!
        "stale_assets": {},
    }
    anchors = {
        "shot-01-start": [
            {"slot": "L01", "asset_operation_id": "op-l01", "bytes": b"loc-bytes", "media_type": "image/png"},
            {"slot": "C01", "asset_operation_id": "op-c01", "bytes": b"char-bytes", "media_type": "image/png"},
        ]
    }
    out = router.fill_missing(
        story_operation_id="11111111-1111-4111-8111-111111111111",
        draft_id="draft-1",
        preview=preview,
        prompts={"C01": "skip", "L01": "sunlit workshop", "shot-01-start": "Azhe in workshop"},
        shot_anchors_by_slot=anchors,
    )
    assert "C01" not in out["results"]  # AVAILABLE skipped
    assert out["results"]["L01"]["status"] == "READY_FOR_REVIEW"
    assert out["results"]["shot-01-start"]["status"] == "READY_FOR_REVIEW"
    assert [a["slot"] for a in out["results"]["shot-01-start"]["shot_anchors"]] == ["C01", "L01"]
    assert len(calls) == 2
    assert calls[0][2]["generationConfig"]["imageConfig"] == {"aspectRatio": "9:16", "imageSize": "2K"}
    # Exceeding max_reference_images (3) is rejected without calling transport
    too_many = [{"slot": f"C0{i}", "asset_operation_id": f"op-{i}", "bytes": b"x"} for i in range(4)]
    res_limit = router.edit_adapter.generate_or_edit_keyframe(
        story_operation_id="11111111-1111-4111-8111-111111111111",
        slot="shot-02-start",
        prompt="crowded",
        anchors=too_many,
        config=cfg,
    )
    assert res_limit["status"] == "FAILED"
    assert res_limit["reason"] == "TOO_MANY_SHOT_REFERENCES"
    assert len(calls) == 2


def test_tc07_tc08_tc09_idempotency_conflict_and_unknown_halt(tmp_path: Path) -> None:
    db_uri = _init_db(tmp_path)
    _enable_gemini_budget(db_uri, max_cost=500)
    store = GeminiMediaConfigStore(tmp_path)
    cfg = store.save({"route_mode": "gemini", "allow_paid_calls": True})

    fake_png = b"\x89PNG\r\n\x1a\nmock"
    call_count = 0

    def ok_transport(method, path, headers, payload):
        nonlocal call_count
        call_count += 1
        return 200, {}, json.dumps({
            "responseId": "resp-idemp",
            "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64encode(fake_png).decode("ascii")}}]}}],
        }).encode("utf-8")

    adapter = GeminiImageAdapter(db_uri, store, transport=ok_transport, key_reader=lambda _: "fake-key")
    op_id = str(operation_for("image", "story-idemp", "C01"))
    r1 = adapter.generate_reference(story_operation_id="story-idemp", slot="C01", prompt="p1", config=cfg, operation_id=op_id)
    r2 = adapter.generate_reference(story_operation_id="story-idemp", slot="C01", prompt="p1", config=cfg, operation_id=op_id)
    assert r1["status"] == "READY_FOR_REVIEW"
    assert r2["reused_receipt"] is True
    assert call_count == 1  # No duplicate API call

    r_conflict = adapter.generate_reference(story_operation_id="story-idemp", slot="C01", prompt="DIFFERENT", config=cfg, operation_id=op_id)
    assert r_conflict["status"] == "CONFLICT"
    assert call_count == 1

    # Network timeout -> UNKNOWN halt
    timeout_calls = 0

    def timeout_transport(method, path, headers, payload):
        nonlocal timeout_calls
        timeout_calls += 1
        raise TimeoutError("socket read timed out")

    adapter_to = GeminiImageAdapter(db_uri, store, transport=timeout_transport, key_reader=lambda _: "fake-key")
    op_to = str(operation_for("image", "story-timeout", "C02"))
    u1 = adapter_to.generate_reference(story_operation_id="story-timeout", slot="C02", prompt="p2", config=cfg, operation_id=op_to)
    u2 = adapter_to.generate_reference(story_operation_id="story-timeout", slot="C02", prompt="p2", config=cfg, operation_id=op_to)
    assert u1["status"] == "UNKNOWN"
    assert u2["status"] == "UNKNOWN"
    assert u2["reused_receipt"] is True
    assert timeout_calls == 1


def test_tc10_tc11_lyria3_music_and_preserve_existing_wav(tmp_path: Path) -> None:
    db_uri = _init_db(tmp_path)
    _enable_gemini_budget(db_uri, max_cost=500)
    store = GeminiMediaConfigStore(tmp_path)
    cfg = store.save({"route_mode": "gemini", "allow_paid_calls": True, "music_enabled": True})

    wav_data = _make_wav_bytes(duration_ms=250)
    calls = []

    def music_transport(method, path, headers, payload):
        calls.append((method, path, payload))
        return 200, {}, json.dumps({
            "id": "inter-lyria-1",
            "output_audio": {"mime_type": "audio/mp3", "data": b64encode(b"FAKE_MP3").decode("ascii")},
        }).encode("utf-8")

    music = GeminiMusicAdapter(
        db_uri, store, transport=music_transport, key_reader=lambda _: "fake-key", transcoder=lambda raw, fmt: wav_data
    )
    res = music.generate_bgm(
        story_operation_id="story-bgm",
        draft_id="draft-bgm-new",
        prompt="Upbeat Taiwanese acoustic guitar folk",
        config=cfg,
    )
    assert res["status"] == "SAVED"
    assert calls[0][1] == "/v1beta/interactions"
    assert calls[0][2]["store"] is False
    assert calls[0][2]["model"] == "lyria-3-clip-preview"

    # Existing WAV in workbench_story_music_v1 must NOT be overwritten
    with closing(sqlite3.connect(f"{db_uri}?mode=rw", uri=True)) as db, db:
        db.execute("INSERT INTO workbench_story_music_v1 VALUES (?, ?)", ("draft-bgm-existing", wav_data))
    res_keep = music.generate_bgm(
        story_operation_id="story-bgm",
        draft_id="draft-bgm-existing",
        prompt="Upbeat Taiwanese acoustic guitar folk",
        config=cfg,
    )
    assert res_keep["status"] == "AVAILABLE"
    assert res_keep["preserved_existing_bgm"] is True
    assert len(calls) == 1


def test_tc12_comfyui_route_and_studio_config_route(tmp_path: Path) -> None:
    db_uri = _init_db(tmp_path)
    store = GeminiMediaConfigStore(tmp_path)
    store.save({"route_mode": "comfyui", "allow_paid_calls": False})
    comfy_slots = []
    router = PreproductionMediaRouter(
        db_uri,
        tmp_path,
        transport=lambda *a: pytest.fail("Gemini transport must not be called in comfyui route_mode"),
    )
    res = router.fill_missing(
        story_operation_id="story-comfy",
        draft_id="draft-comfy",
        preview={"slots": ["C01"], "assets": {}, "stale_assets": {}},
        prompts={"C01": "Azhe"},
        comfy_handler=lambda slot: comfy_slots.append(slot) or {"status": "SAVED", "slot": slot},
    )
    assert comfy_slots == ["C01"]

    # Verify Studio GET / PUT /api/preproduction/gemini-adapters
    studio_dir = tmp_path / "studio-data"
    with StudioServer(0, Receipts.open(studio_dir), api_only=True) as srv:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urlopen(f"{srv.origin}/api/preproduction/gemini-adapters", timeout=5) as resp:
                assert resp.status == 200
                initial = json.loads(resp.read().decode("utf-8"))
                assert initial["capabilities"]["image_models"]
                assert initial["config"]["route_mode"] == "comfyui"

            new_cfg = {
                "schema_version": 1,
                "route_mode": "comfyui_then_gemini",
                "allow_paid_calls": False,
                "image_model": "gemini-3.1-flash-image-preview",
                "image_edit_model": "gemini-3.1-flash-image-preview",
                "music_model": "lyria-3-clip-preview",
                "aspect_ratio": "9:16",
                "image_size": "2K",
                "max_reference_images": 5,
                "estimated_image_cost_cents": 4,
                "estimated_music_cost_cents": 10,
                "music_enabled": True,
            }
            req = Request(
                f"{srv.origin}/api/preproduction/gemini-adapters",
                data=json.dumps(new_cfg).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": srv.origin},
                method="PUT",
            )
            with urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                saved = json.loads(resp.read().decode("utf-8"))
                assert saved["status"] == "SAVED"
                assert saved["config"]["route_mode"] == "comfyui_then_gemini"
                assert saved["config"]["music_enabled"] is True
        finally:
            srv.shutdown()
            t.join(timeout=2)


def test_tc13_concurrent_gemini_budget_exhaustion_is_atomic(tmp_path: Path) -> None:
    db_uri = _init_db(tmp_path)
    _enable_gemini_budget(db_uri, max_cost=5)
    store = GeminiMediaConfigStore(tmp_path)
    cfg = store.save({"route_mode": "gemini", "allow_paid_calls": True, "estimated_image_cost_cents": 4})

    fake_png = b"\x89PNG\r\n\x1a\nconc"
    barrier = threading.Barrier(2)
    transport_calls = 0
    call_lock = threading.Lock()

    def slow_transport(method, path, headers, payload):
        nonlocal transport_calls
        with call_lock:
            transport_calls += 1
        time.sleep(0.05)
        return 200, {}, json.dumps({
            "responseId": f"resp-{transport_calls}",
            "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64encode(fake_png).decode("ascii")}}]}}],
        }).encode("utf-8")

    adapter = GeminiImageAdapter(db_uri, store, transport=slow_transport, key_reader=lambda _: "fake-key")
    results: list[dict] = []
    res_lock = threading.Lock()

    def worker(slot: str) -> None:
        barrier.wait(timeout=5)
        out = adapter.generate_reference(story_operation_id="story-conc", slot=slot, prompt=f"p-{slot}", config=cfg)
        with res_lock:
            results.append(out)

    t1 = threading.Thread(target=worker, args=("C01",))
    t2 = threading.Thread(target=worker, args=("C02",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(results) == 2
    assert transport_calls == 1
    statuses = sorted(r["status"] for r in results)
    assert statuses == ["BLOCKED_BILLING_GATE", "READY_FOR_REVIEW"]
    with closing(sqlite3.connect(f"{db_uri}?mode=ro", uri=True)) as db:
        total = db.execute("SELECT COALESCE(SUM(cost_cents), 0) FROM gemini_media_receipts_v1").fetchone()[0]
    assert total == 4
