from contextlib import closing
import json
import re
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

from provider_settings import ProviderSettings, ProviderUpdate
from receipts import Receipts
from studio import StudioServer


def test_workbench_writing_draft_uses_saved_key_once_and_survives_reopen(tmp_path, monkeypatch):
    receipts = Receipts.open(tmp_path)
    settings = ProviderSettings(receipts.db_uri)
    settings.update(ProviderUpdate.model_validate_json(json.dumps({
        "revision": 0, "providers": {"openai": {"enabled": True, "max_cost": 0, "api_key": "fixture-api-key"}},
    })))
    calls = []

    def send(key, operation, payload):
        assert key == "fixture-api-key"
        assert settings.get()["providers"]["openai"]["key_configured"]
        with closing(settings.connect()) as db:
            pending = db.execute("SELECT receipt FROM writing_assistance_v1 WHERE operation_id=?", (operation,)).fetchone()
            assert json.loads(pending[0])["status"] == "UNKNOWN"
        calls.append((operation, payload))
        if payload["input"] == "連線中斷":
            raise OSError("isolated lost response")
        return 200, "req_fixture", json.dumps({
            "id": "resp_fixture", "status": "completed", "usage": {"input_tokens": 48, "output_tokens": 15},
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "角色一垂眼看向地面。"}]}],
        }).encode()

    monkeypatch.setattr("shot_assist.send_openai", send)
    with StudioServer(0, receipts) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = server.origin + "/api/shot-assist"

            def post(body, section="", origin=server.origin):
                request = Request(endpoint + section, json.dumps(body).encode(),
                                  {"Origin": origin, "Content-Type": "application/json"})
                with urlopen(request, timeout=5) as response:
                    return json.load(response)

            suggestion = post({"story": "短影音喜劇", "shot": "木作店", "aspect": "", "language": ""}, "/settings")
            assert (suggestion["aspect_ratio"], suggestion["language"], suggestion["preset"], suggestion["api_calls"]) == (
                "9:16", "繁體中文", "2D 喜劇", 0,
            )
            operation = str(uuid4())
            data = {"operation_id": operation, "target": "prompt", "text": "角色一垂眼", "share_text": True}
            assert post(data)["reason"] == "COST_LIMIT" and not calls
            with pytest.raises(HTTPError) as foreign:
                post(data, origin="https://example.invalid")
            assert foreign.value.code == 403
            foreign.value.close()
            settings.update(ProviderUpdate.model_validate_json(
                '{"revision":1,"providers":{"openai":{"enabled":true,"max_cost":1}}}'
            ))
            draft = post(data)
            assert draft["status"] == "DRAFT" and draft["usage"]["output_tokens"] == 15
            assert post(data) == draft
            assert post({**data, "operation_id": str(uuid4())}) == {**draft, "reused": True}
            assert set(calls[0][1]) == {"model", "instructions", "input", "max_output_tokens", "reasoning", "store", "service_tier"}
            assert calls[0][1]["input"] == data["text"] and calls[0][1]["store"] is False

            interrupted = {**data, "operation_id": str(uuid4()), "text": "連線中斷"}
            assert post(interrupted)["status"] == "UNKNOWN"
            assert post({**interrupted, "operation_id": str(uuid4())})["operation_id"] == interrupted["operation_id"]
            assert len(calls) == 2
        finally:
            server.shutdown()
            worker.join(5)
    with StudioServer(0, Receipts.open(tmp_path)) as restarted:
        assert restarted.writing_assistance.get(operation) == draft
        assert restarted.writing_assistance.get(interrupted["operation_id"])["status"] == "UNKNOWN"



@pytest.mark.parametrize("selected_provider", ["gemini", "openai"])
def test_browser_can_apply_ai_suggestion_and_reopen_the_same_draft(tmp_path, monkeypatch, selected_provider):
    from playwright.sync_api import expect, sync_playwright

    receipts = Receipts.open(tmp_path)
    settings = ProviderSettings(receipts.db_uri)
    if selected_provider == "openai":
        settings.update(ProviderUpdate.model_validate_json(json.dumps({
            "revision": 0,
            "providers": {"openai": {"enabled": True, "max_cost": 2, "api_key": "isolated-browser-key"}},
        })))
    sent = []

    def provider(key, operation, payload):
        assert key == "isolated-browser-key"
        sent.append(operation)
        if selected_provider == "gemini":
            return gemini_response("固定中近景，角色一垂眼看向木地板。")
        return 200, "req_fixture", json.dumps({
            "id": "resp_fixture", "status": "completed", "usage": {"input_tokens": 39, "output_tokens": 16},
            "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "固定中近景，角色一垂眼看向木地板。"}]}],
        }).encode()

    monkeypatch.setattr(f"shot_assist.send_{selected_provider}", provider)
    with StudioServer(0, receipts) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(server.origin + "/#workspace-title")
                if selected_provider == "gemini":
                    page.locator("#open-services").click()
                    services = page.locator("#services-dialog")
                    row = services.locator('[data-provider="gemini"]')
                    row.get_by_label("啟用 Gemini 文字擴寫").check()
                    row.get_by_label("每次上限（USD）").fill("0.02")
                    row.get_by_label("Gemini API Key", exact=True).fill("isolated-browser-key")
                    services.get_by_role("button", name="保存服務設定").click()
                    expect(services.locator("#service-feedback")).to_contain_text("確認 Google AI Studio")
                    row.locator("#gemini-paid-confirmation").check()
                    services.get_by_role("button", name="保存服務設定").click()
                    expect(row.locator("[data-service-status]")).to_contain_text("API Key 已保存")
                    expect(row.get_by_label("Gemini API Key", exact=True)).to_have_value("")
                    assert sent == []
                    page.keyboard.press("Escape")
                story = page.get_by_label("故事", exact=True)
                shot = page.get_by_label("鏡頭描述", exact=True)
                prompt = page.get_by_label("生成提示詞", exact=True)
                story.fill("短影音喜劇，角色一練道具。")
                shot.fill("角色一看向落點")
                prompt.fill("角色一垂眼")
                page.locator("#assist-panel summary").click()
                page.locator("#assist-settings").click()
                expect(page.locator("#assist-result")).to_have_value(re.compile(r"繁體中文 · 9:16.*2D 喜劇"))
                expect(page.get_by_label("畫幅", exact=True)).to_have_value("")
                page.locator("#assist-apply").click()
                expect(page.get_by_label("畫幅", exact=True)).to_have_value("9:16")

                provider_select = page.locator("#assist-provider")
                expect(provider_select).to_have_value("gemini")
                if selected_provider == "openai":
                    provider_select.select_option("openai")
                page.locator("#assist-write").click()
                expect(page.locator("#assist-review-text")).to_have_value("角色一垂眼")
                expect(page.locator("#assist-review-summary")).to_contain_text(
                    "gemini-3.8-flash" if selected_provider == "gemini" else "gpt-6-luna"
                )
                expect(page.locator("#assist-review-summary")).to_contain_text("US$")
                assert sent == []
                page.keyboard.press("Escape")
                expect(page.locator("#assist-status")).to_have_text("已取消擴寫。")
                assert sent == []
                page.locator("#assist-write").click()
                page.locator("#assist-confirm").click()
                expect(page.locator("#assist-result")).to_have_value("固定中近景，角色一垂眼看向木地板。")
                expect(prompt).to_have_value("角色一垂眼")
                prompt.fill("較新的手動編輯")
                page.locator("#assist-apply").click()
                expect(prompt).to_have_value("較新的手動編輯")
                expect(page.locator("#assist-status")).to_contain_text("表單已變更")

                prompt.fill("角色一垂眼")
                page.locator("#assist-apply").click()
                expect(prompt).to_have_value("固定中近景，角色一垂眼看向木地板。")

                page.close()
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(server.origin + "/#workspace-title")
                page.locator("#assist-panel summary").click()
                page.locator("#assist-operation").fill(sent[0])
                page.locator("#assist-resume").click()
                expect(page.locator("#assist-result")).to_have_value("固定中近景，角色一垂眼看向木地板。")
                assert len(sent) == 1
                expect(page.locator("#assist-status")).to_contain_text(sent[0])
                expect(page.locator("#assist-preview")).to_be_hidden()
        finally:
            server.shutdown()
            thread.join(5)


def gemini_response(text):
    return 200, None, json.dumps({
        "responseId": "gemini_fixture",
        "usageMetadata": {"promptTokenCount": 48, "candidatesTokenCount": 15, "thoughtsTokenCount": 12},
        "candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": "private thought", "thought": True}, {"text": text}
        ]}}],
    }).encode()


def test_gemini_http_review_billing_and_original_receipts(tmp_path, monkeypatch, capsys):
    calls = []

    def send(key, operation, payload):
        assert key == "fixture-gemini-secret"
        text = payload["contents"][0]["parts"][0]["text"]
        calls.append((operation, text))
        if text == "逾時":
            raise OSError("fixture-gemini-secret")
        if text == "拒絕":
            return 403, None, b"fixture-gemini-secret"
        return gemini_response("角色一抬起手。")

    monkeypatch.setattr("shot_assist.send_gemini", send)
    with StudioServer(0, Receipts.open(tmp_path)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def request(path, body=None):
            req = Request(server.origin + path, None if body is None else json.dumps(body).encode(),
                          {"Origin": server.origin, "Content-Type": "application/json"})
            try:
                with urlopen(req, timeout=5) as response:
                    return response.status, json.load(response)
            except HTTPError as response:
                with response:
                    return response.code, json.load(response)

        try:
            endpoint = "/api/shot-assist"
            settings = "/api/provider-settings"
            data = {"provider": "gemini", "target": "shot", "text": "角色一抬手"}
            operation = {"operation_id": str(uuid4()), "share_text": True}
            defaults = request(settings)[1]["providers"]["gemini"]
            assert (defaults["enabled"], defaults["max_cost"], defaults["key_configured"]) == (False, 0, False)
            assert request(endpoint + "/quote", data)[1]["reason"] == "GEMINI_DISABLED_OR_NO_KEY"
            assert request(endpoint, {**data, **operation})[1]["reason"] == "GEMINI_DISABLED_OR_NO_KEY"
            config = {"enabled": True, "max_cost": 0, "api_key": "fixture-gemini-secret"}
            assert request(settings, {"revision": 0, "providers": {"gemini": config}})[0] == 422
            saved = request(settings, {"revision": 0, "providers": {
                "gemini": {**config, "paid_project_confirmed": True},
            }})
            assert saved[0] == 200 and "fixture-gemini-secret" not in str(saved) and not calls
            assert request(endpoint, {**data, **operation})[1]["reason"] == "COST_LIMIT"
            assert request(settings, {"revision": 1, "providers": {"gemini": {"enabled": True, "max_cost": 2}}})[0] == 200
            quote = request(endpoint + "/quote", data)[1]
            assert quote["status"] == "READY" and quote["model"] == "gemini-3.8-flash"
            assert 0 < quote["estimated_cost_cents"] <= quote["max_cost_cents"] == 2 and not calls
            draft = request(endpoint, {**data, **operation})[1]
            assert draft["status"] == "DRAFT" and draft["provider"] == "gemini"
            assert draft["text"] == "角色一抬起手。" and draft["response_id"] == "gemini_fixture"
            assert draft["usage"] == {"input_tokens": 48, "output_tokens": 27, "thinking_tokens": 12}
            assert request(endpoint, {**data, **operation})[1] == draft
            assert request(endpoint, {**data, **operation, "operation_id": str(uuid4())})[1]["reused"]
            assert request(endpoint, {**data, **operation, "provider": "openai"})[0] == 409
            assert request(endpoint, {**data, **operation, "text": "其他"})[0] == 409
            rejected = request(endpoint, {**data, **operation, "operation_id": str(uuid4()), "text": "拒絕"})[1]
            assert rejected["status"] == "FAILED" and "fixture-gemini-secret" not in str(rejected)
            timed_out = {**data, **operation, "operation_id": str(uuid4()), "text": "逾時"}
            assert request(endpoint, timed_out)[1]["status"] == "UNKNOWN"
            assert request(endpoint + "/" + timed_out["operation_id"])[1]["status"] == "UNKNOWN"
            assert request(endpoint, {**timed_out, "operation_id": str(uuid4())})[1]["operation_id"] == timed_out["operation_id"]
            assert request(settings, {"revision": 2, "providers": {"gemini": {
                "enabled": True, "max_cost": 2, "api_key": "unconfirmed-replacement",
            }}})[0] == 422
            assert request(settings, {"revision": 2, "providers": {"gemini": {"enabled": False, "max_cost": 0}}})[0] == 200
            assert request(endpoint + "/quote", data)[1] == {**draft, "reused": True}
            assert len(calls) == 3
            assert request(endpoint + "/" + operation["operation_id"])[1] == draft
        finally:
            server.shutdown()
            worker.join(5)
    captured = capsys.readouterr()
    assert "fixture-gemini-secret" not in captured.out + captured.err


def test_gemini_https_contract_uses_header_and_only_confirmed_text(monkeypatch):
    from shot_assist import WritingQuote, send_gemini, writing_parameters

    request = WritingQuote(provider="gemini", target="story", text="貓在門口停下。")
    model, payload, _ = writing_parameters(request)

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def getheader(self, name):
            assert name == "x-request-id"
            return "google-request"

        def read(self, size):
            assert size == 96_001
            return b"{}"

    class Connection:
        def __init__(self, host, timeout):
            assert host == "generativelanguage.googleapis.com" and timeout == 25

        def request(self, method, path, body, headers):
            assert method == "POST" and path == f"/v1beta/models/{model}:generateContent"
            assert headers["x-goog-api-key"] == "fake-google-key"
            assert b"fake-google-key" not in body
            decoded = json.loads(body)
            assert set(decoded) == {"systemInstruction", "contents", "generationConfig"}
            assert decoded["contents"] == [{"role": "user", "parts": [{"text": request.text}]}]
            assert decoded["generationConfig"] == {"maxOutputTokens": 1024, "thinkingConfig": {"thinkingLevel": "LOW"}}

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr("shot_assist.HTTPSConnection", Connection)
    assert send_gemini("fake-google-key", str(uuid4()), payload) == (200, "google-request", b"{}")
