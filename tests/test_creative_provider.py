"""Creative-provider story path and prepared daily runner.

No network and no real keys: the provider transport is monkeypatched and the fixture key is
protected with the local DPAPI exactly as the Studio path does. The formal data dir is never
used by these tests; the fixture Studio DB is a tmp_path receipts.sqlite3.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

import shot_assist
from provider_settings import ProviderSettings, ProviderUpdate
from tools import daily_production as daily
from tools import new_work_production as nw

PROVIDER_KEY = "fixture-provider-key"
OPERATION = "8f1f0f6c-2d4a-4a1e-9d59-0b5b0f0f0f01"

DRAFT_STORY = {
    "title": "最後一班",
    "characters": {
        "C01": {"name": "角色一", "role": "麵攤幫手"},
        "C02": {"name": "夜歸乘客", "role": "最後一位客人"},
    },
    "settings": {"place": "騎樓麵攤", "time": "雨夜收攤前"},
    "shots": [
        {"shot": 1, "beat": "角色一收攤時看見夜歸乘客", "blocking": "角色一擦桌，乘客停下"},
        {"shot": 2, "beat": "角色一把最後一碗推過去", "blocking": "角色一推碗，乘客接過"},
    ],
    "dialogue": [
        {"shot": 1, "speaker": "C01", "text": "還沒收嗎？",
         "text_en": "Still open?", "text_zh_compact": "還沒收嗎"},
        {"shot": 2, "speaker": "C02", "text": "謝謝。",
         "text_en": "Thank you.", "text_zh_compact": "謝謝"},
    ],
}


def studio_db(tmp_path: Path, providers: dict | None = None) -> Path:
    """A tmp Studio receipts DB with provider settings (never D:\\LS5\\data)."""
    path = tmp_path / "studio" / "receipts.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(str(path)).close()  # ProviderSettings opens mode=rw
    settings = ProviderSettings(path.absolute().as_uri())
    if providers is not None:
        settings.update(ProviderUpdate.model_validate_json(
            json.dumps({"revision": 0, "providers": providers})))
    return path


def provider_row(max_cost: int = 5) -> dict:
    return {"openai": {"enabled": True, "max_cost": max_cost, "api_key": PROVIDER_KEY}}


def openai_response(text: str, *, output_tokens: int = 15) -> tuple:
    return 200, "req_fixture", json.dumps({
        "id": "resp_fixture", "status": "completed",
        "usage": {"input_tokens": 48, "output_tokens": output_tokens},
        "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": text}]}],
    }).encode()


def valid_draft() -> tuple:
    return openai_response(json.dumps(DRAFT_STORY, ensure_ascii=False))


def forbidden_transport(*_args):
    raise AssertionError("the provider transport must not be called on this path")


@pytest.mark.parametrize("providers,reason", [
    (None, "OPENAI_DISABLED_OR_NO_KEY"),
    ({"openai": {"enabled": True, "max_cost": 0, "api_key": PROVIDER_KEY}}, "COST_LIMIT"),
])
def test_generate_story_via_provider_blocked_fails_closed(tmp_path, monkeypatch, providers, reason):
    monkeypatch.setattr(shot_assist, "send_openai", forbidden_transport)
    db = studio_db(tmp_path, providers)
    before = db.read_bytes()
    run_dir = tmp_path / "run"

    with pytest.raises(nw.NewWorkError) as excinfo:
        nw.generate_story_via_provider("openai", run_dir, provider_db=db)

    assert excinfo.value.code == "CREATIVE_BLOCKED"
    assert excinfo.value.details["quote"]["status"] == "BLOCKED"
    assert excinfo.value.details["quote"]["reason"] == reason
    assert "Studio" in str(excinfo.value)
    assert not (run_dir / "inputs" / "story_spec.json").exists()
    # the Studio DB is read-only at source: byte-identical after the blocked attempt
    assert db.read_bytes() == before
    evidence = json.loads((run_dir / "evidence" / "provider-generation.json").read_text(
        encoding="utf-8"))
    assert evidence["failure"]["code"] == "CREATIVE_BLOCKED"
    assert evidence["settings"]["source_access"].startswith("read-only")


def test_generate_story_via_provider_401_key_rejected_fails_closed(tmp_path, monkeypatch):
    calls = []

    def rejected(key, operation, payload):
        calls.append(operation)
        return 401, "req_401", b"{}"

    monkeypatch.setattr(shot_assist, "send_openai", rejected)
    db = studio_db(tmp_path, provider_row())
    run_dir = tmp_path / "run"

    with pytest.raises(nw.NewWorkError) as excinfo:
        nw.generate_story_via_provider("openai", run_dir, provider_db=db)

    assert excinfo.value.code == "CREATIVE_PROVIDER_FAILED"
    assert excinfo.value.details["receipt"]["reason"] == "KEY_REJECTED"
    assert len(calls) == 1
    assert "Studio" in str(excinfo.value)
    assert not (run_dir / "inputs" / "story_spec.json").exists()


def test_generate_story_via_provider_unknown_retries_once_then_accepts(tmp_path, monkeypatch):
    calls = []
    responses = [OSError("lost response"), valid_draft()]

    def flaky(key, operation, payload):
        calls.append(operation)
        outcome = responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(shot_assist, "send_openai", flaky)
    db = studio_db(tmp_path, provider_row())

    spec = nw.generate_story_via_provider("openai", tmp_path / "run", provider_db=db)

    assert len(calls) == 2 and calls[0] == calls[1]  # one bounded retry, same operation id
    source = spec["source"]
    assert source["kind"] == "provider" and source["provider"] == "openai"
    assert source["attempts"] == 2
    assert source["operation_id"] == calls[1]
    assert source["usage"] == {"input_tokens": 48, "output_tokens": 15}
    assert source["estimated_cost_cents"] == 1
    assert source["response_id"] == "resp_fixture" and source["request_id"] == "req_fixture"
    assert source["share_text"] is True and source["instruction_sha256"]
    staged = nw.stage_story(tmp_path / "run", spec=spec)
    assert staged["source"]["kind"] == "provider"
    saved = json.loads((tmp_path / "run" / "inputs" / "story_spec.json").read_text(
        encoding="utf-8"))
    assert saved["source"]["operation_id"] == calls[1]
    assert saved["title"] == DRAFT_STORY["title"]


def test_generate_story_via_provider_unknown_twice_stops_after_one_retry(tmp_path, monkeypatch):
    calls = []

    def lost(key, operation, payload):
        calls.append(operation)
        raise OSError("lost response")

    monkeypatch.setattr(shot_assist, "send_openai", lost)
    db = studio_db(tmp_path, provider_row())
    run_dir = tmp_path / "run"

    with pytest.raises(nw.NewWorkError) as excinfo:
        nw.generate_story_via_provider("openai", run_dir, provider_db=db)

    assert excinfo.value.code == "CREATIVE_PROVIDER_UNKNOWN"
    assert len(calls) == 2  # 1 attempt + the single bounded retry
    assert not (run_dir / "inputs" / "story_spec.json").exists()


@pytest.mark.parametrize("draft,code", [
    ("這不是 JSON", "CREATIVE_PROVIDER_INVALID_JSON"),
    (json.dumps({"title": "只有一鏡", "shots": []}, ensure_ascii=False),
     "CREATIVE_PROVIDER_INVALID_STORY"),
])
def test_generate_story_via_provider_rejects_invalid_draft(tmp_path, monkeypatch, draft, code):
    monkeypatch.setattr(shot_assist, "send_openai", lambda *args: openai_response(draft))
    db = studio_db(tmp_path, provider_row())
    run_dir = tmp_path / "run"

    with pytest.raises(nw.NewWorkError) as excinfo:
        nw.generate_story_via_provider("openai", run_dir, provider_db=db)

    assert excinfo.value.code == code
    assert not (run_dir / "inputs" / "story_spec.json").exists()
    assert not (run_dir / "auto_production.sqlite3").exists()


def test_generate_story_via_provider_reuses_a_same_day_draft_without_repaying(tmp_path, monkeypatch):
    calls = []

    def once(key, operation, payload):
        calls.append(operation)
        return valid_draft()

    monkeypatch.setattr(shot_assist, "send_openai", once)
    db = studio_db(tmp_path, provider_row())
    first = nw.generate_story_via_provider("openai", tmp_path / "run", provider_db=db)
    second = nw.generate_story_via_provider("openai", tmp_path / "run", provider_db=db)
    assert len(calls) == 1  # the existing reusable-draft receipt path avoided a second call
    assert second["source"]["operation_id"] == first["source"]["operation_id"]


def test_daily_runner_blocked_exits_2_and_produces_no_story_or_master(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(shot_assist, "send_openai", forbidden_transport)
    db = studio_db(tmp_path, provider_row(max_cost=0))
    before = db.read_bytes()

    code = daily.main(["--run-root", str(tmp_path / "runs"), "--provider-db", str(db),
                       "--date", "2026-11-30"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "CREATIVE_BLOCKED"
    assert payload["nothing_produced"] is True
    assert payload["reason"] == "COST_LIMIT"
    assert "nothing was produced" in payload["message"]
    run_dir = tmp_path / "runs" / "2026-11-30-openai"
    receipt = json.loads((run_dir / "daily-receipt.json").read_text(encoding="utf-8"))
    assert receipt["schema"] == daily.SCHEMA
    assert receipt["status"] == "CREATIVE_BLOCKED"
    assert receipt["nothing_produced"] is True
    assert receipt["pipeline"] == {"status": "not_started", "stages": []}
    assert not (run_dir / "inputs" / "story_spec.json").exists()
    assert not (run_dir / "receipt.json").exists()
    assert not list(run_dir.rglob("*.mp4"))
    assert db.read_bytes() == before


def test_daily_runner_gemini_without_a_provider_row_is_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(shot_assist, "send_gemini", forbidden_transport)
    db = studio_db(tmp_path, None)
    code = daily.main(["--run-root", str(tmp_path / "runs"), "--provider", "gemini",
                       "--provider-db", str(db), "--date", "2026-11-30"])
    assert code == 2
    receipt = json.loads((tmp_path / "runs" / "2026-11-30-gemini" / "daily-receipt.json")
                         .read_text(encoding="utf-8"))
    assert receipt["readiness"]["quote"]["reason"] == "GEMINI_DISABLED_OR_NO_KEY"
    assert receipt["nothing_produced"] is True


def test_daily_runner_ready_path_wires_provider_story_and_formal_pipeline(tmp_path, monkeypatch):
    db = studio_db(tmp_path, provider_row())
    spec = nw.validate_story_spec({
        **DRAFT_STORY, "schema": nw.STORY_SCHEMA, "mode": "custom_story",
        "source": {"kind": "provider", "provider": "openai", "model": "gpt-6-luna",
                   "usage": {"input_tokens": 48, "output_tokens": 15},
                   "estimated_cost_cents": 1, "response_id": "resp_fixture",
                   "request_id": "req_fixture", "operation_id": OPERATION, "attempts": 1,
                   "share_text": True},
    })
    monkeypatch.setattr(nw, "provider_story_readiness", lambda *args, **kwargs: {
        "quote": {"status": "READY", "provider": "openai", "model": "gpt-6-luna",
                  "estimated_cost_cents": 1, "max_cost_cents": 5},
        "brief": "2026-11-30，主題：收攤前最後一位客人",
        "instruction_sha256": "0" * 64})
    monkeypatch.setattr(nw, "generate_story_via_provider", lambda *args, **kwargs: spec)
    monkeypatch.setattr(nw, "stage_story", lambda run_dir, spec=None, **kwargs: {
        "story_spec": str(Path(run_dir) / "inputs" / "story_spec.json"),
        "story_sha256": "a" * 64})
    pipeline_receipt = {
        "ok": True, "job": {"job_id": "nw-fixture", "status": "COMPLETED", "stage": "QC"},
        "stages": {"stages": [{"stage": "AUDIO_PREP"}, {"stage": "KEYFRAMES"},
                              {"stage": "CLIPS"}]},
        "master": {"path": "master.mp4"},
    }

    def fake_run_pipeline(run_dir):
        path = Path(run_dir) / "receipt.json"
        path.write_text(json.dumps(pipeline_receipt), encoding="utf-8")
        return {"receipt": pipeline_receipt, "receipt_path": str(path)}

    monkeypatch.setattr(nw, "run_pipeline", fake_run_pipeline)
    code = daily.main(["--run-root", str(tmp_path / "runs"), "--provider-db", str(db),
                       "--date", "2026-11-30"])
    assert code == 0
    receipt = json.loads((tmp_path / "runs" / "2026-11-30-openai" / "daily-receipt.json")
                         .read_text(encoding="utf-8"))
    assert receipt["status"] == "COMPLETED" and receipt["nothing_produced"] is False
    assert receipt["creative_source"]["kind"] == "provider"
    assert receipt["creative_source"]["operation_id"] == OPERATION
    assert receipt["pipeline"]["stages"] == ["AUDIO_PREP", "KEYFRAMES", "CLIPS"]
    assert receipt["pipeline"]["ok"] is True
    # a second invocation the same day never re-generates or re-bills
    assert daily.main(["--run-root", str(tmp_path / "runs"), "--provider-db", str(db),
                       "--date", "2026-11-30"]) == 0
