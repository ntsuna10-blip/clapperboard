"""Local setting advice and explicitly requested AI writing drafts."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, UUID4

from provider_settings import KeyStorageError, unprotect_key
from shot import require_text


ASSIST_PATH = "/api/shot-assist"
MODEL = "gpt-6-luna"
MAX_OUTPUT_TOKENS = 400
GEMINI_MODEL = "gemini-3.8-flash"
DEEPSEEK_MODEL = "deepseek-flash"
DEEPSEEK_MAX_OUTPUT_TOKENS = 4096
GEMINI_MAX_OUTPUT_TOKENS = 1024
# Use the higher published Standard rates that take effect on 2027-01-01.
GEMINI_INPUT_NANODOLLARS_PER_TOKEN = 1500
GEMINI_OUTPUT_NANODOLLARS_PER_TOKEN = 7500
INPUT_NANODOLLARS_PER_TOKEN = 100
OUTPUT_NANODOLLARS_PER_TOKEN = 500
NANODOLLARS_PER_CENT = 10_000_000

Target = Literal["story", "shot", "prompt"]
INSTRUCTIONS = {
    "story": "將素材擴寫為一小段可改稿的繁體中文劇情，保留原人物、事件、原意與逐字對白。補足可見動作和事件前後關係。只輸出草稿。",
    "shot": "將素材擴寫成單鏡繁體中文拍攝描述，明確寫構圖、視線、動作和停點。保留原人物、場景與逐字對白。只輸出草稿。",
    "prompt": "將素材改寫為可給圖生影片的繁體中文提示詞。寫連續動作、視角、光線和須固定的細節，保留原人物、道具與逐字對白。只輸出一段。",
}


class SettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    story: str = Field(max_length=10_000)
    shot: str = Field(max_length=4_000)
    language: str = Field(max_length=40)
    aspect: Literal["", "9:16", "16:9"]
    has_reference: bool = False


class WritingQuote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    provider: Literal["openai", "gemini", "local-llama-cpp", "deepseek"] = "openai"
    target: Target
    text: Annotated[str, Field(max_length=1800), AfterValidator(require_text)]


class WritingInput(WritingQuote):
    operation_id: UUID4
    share_text: Literal[True]


def suggest_settings(request):
    brief = request.shot + "\n" + request.story
    if not brief.strip():
        raise ValueError("請先輸入故事或鏡頭描述。")
    portrait = re.search(r"9\s*[:：]\s*16|直式|短影音|短視頻|shorts|reels", brief, re.I)
    landscape = re.search(r"16\s*[:：]\s*9|橫式|寬螢幕", brief)
    aspect = request.aspect or ("16:9" if landscape and not portrait else "9:16")
    preset = next((name for pattern, name in (
        (r"科普|圖解|知識解說", "科普解說"),
        (r"水彩|繪本", "夢幻水彩"),
        (r"魔法", "魔法故事"),
        (r"奇幻|冒險", "奇幻冒險"),
        (r"3D.{0,10}溫馨|溫馨.{0,10}3D", "3D 溫馨短劇"),
        (r"喜劇|幽默|笑點", "2D 喜劇"),
    ) if re.search(pattern, brief, re.I)), None)
    reason = "保留目前畫幅。" if request.aspect else (
        "依文字中的橫式需求建議。" if landscape and not portrait else
        "符合短影音直式敘事。" if portrait and not landscape else "以工作室直式短片為建議起點。"
    )
    start = "先核對已選參考圖的來源、版本與連戲。" if request.has_reference else "先準備可核准的角色或場景首圖。"
    advice = [start, "以同一首圖做短片試跑，畫質改善後再增加採樣或延長鏡頭。"]
    if re.search(r"對白|台詞|說道|[「『]", brief):
        advice.append("先鎖定配音對白與停頓，再對口型和剪接。")
    return {"status": "SUGGESTION", "language": request.language or "繁體中文", "aspect_ratio": aspect,
            "preset": preset, "reason": reason, "workflow_advice": advice, "api_calls": 0}


def send_openai(key, operation, data):
    payload = json.dumps(data, ensure_ascii=False).encode()
    with closing(HTTPSConnection("api.openai.com", timeout=25)) as connection:
        connection.request("POST", "/v1/responses", payload, {
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
            "Accept": "application/json", "X-Client-Request-Id": operation,
        })
        with connection.getresponse() as response:
            return (response.status, response.getheader("x-request-id"), response.read(96_001))


def send_gemini(key, _operation, data):
    payload = json.dumps(data, ensure_ascii=False).encode()
    with closing(HTTPSConnection("generativelanguage.googleapis.com", timeout=25)) as connection:
        connection.request("POST", f"/v1beta/models/{GEMINI_MODEL}:generateContent", payload, {
            "x-goog-api-key": key, "Content-Type": "application/json", "Accept": "application/json",
        })
        with connection.getresponse() as response:
            return (response.status, response.getheader("x-request-id"), response.read(96_001))


def send_deepseek(key, operation, data):
    payload = json.dumps(data, ensure_ascii=False).encode()
    with closing(HTTPSConnection("api.deepseek.com", timeout=180)) as connection:
        connection.request("POST", "/chat/completions", payload, {
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
            "Accept": "application/json", "X-Client-Request-Id": operation,
        })
        with connection.getresponse() as response:
            return (response.status, response.getheader("x-request-id"), response.read(512_001))
def deepseek_result(http, request_id, body):
    result = {"request_id": request_id}
    try:
        value = json.loads(body)
        if not isinstance(value, dict):
            return {**result, "status": "FAILED", "reason": "PROVIDER_REJECTED"}
        result["response_id"] = value.get("id")
        if http not in (200, 201):
            return {**result, "status": "FAILED", "reason": {401: "KEY_REJECTED", 402: "BILLING_REQUIRED", 403: "MODEL_ACCESS_DENIED", 404: "MODEL_UNAVAILABLE", 429: "PROVIDER_LIMIT"}.get(http, "PROVIDER_REJECTED")}
        choices = value.get("choices"); usage = value.get("usage")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(usage, dict):
            return {**result, "status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        text = (choices[0].get("message") or {}).get("content") or ""
        if not isinstance(text, str): return {**result, "status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        text = text.strip(); input_tokens = usage.get("prompt_tokens"); output_tokens = usage.get("completion_tokens")
        if not (type(input_tokens) is int and type(output_tokens) is int): return {**result, "status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        result["usage"] = {"input_tokens": input_tokens, "output_tokens": output_tokens}
        if choices[0].get("finish_reason") != "stop": return {**result, "status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        if not text or len(text) > 4000: return {**result, "status": "FAILED", "reason": "EMPTY_OR_LONG_DRAFT"}
        return {**result, "status": "DRAFT", "text": text}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {**result, "status": "FAILED", "reason": "PROVIDER_REJECTED"}
def writing_parameters(request):
    instructions = INSTRUCTIONS[request.target]
    if request.provider == "local-llama-cpp":
        return "bonsai-2.5-27b-ptq1_0-mtp", {
            "instructions": instructions, "input": request.text,
        }, 0
    if request.provider == "deepseek":
        payload = {"model": DEEPSEEK_MODEL, "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": request.text}], "max_tokens": DEEPSEEK_MAX_OUTPUT_TOKENS, "temperature": 0.7, "stream": False, "reasoning_effort": "none"}
        return DEEPSEEK_MODEL, payload, 0
    if request.provider == "openai":
        payload = {"model": MODEL, "instructions": instructions, "input": request.text,
                   "max_output_tokens": MAX_OUTPUT_TOKENS, "reasoning": {"effort": "none"},
                   "store": False, "service_tier": "default"}
        return MODEL, payload, estimate_cents(payload)
    payload = {
        "systemInstruction": {"parts": [{"text": instructions}]},
        "contents": [{"role": "user", "parts": [{"text": request.text}]}],
        "generationConfig": {"maxOutputTokens": GEMINI_MAX_OUTPUT_TOKENS,
                             "thinkingConfig": {"thinkingLevel": "LOW"}},
    }
    input_allowance = len(request.text.encode()) + len(instructions.encode()) + 512
    # The candidate token cap covers visible output and model thinking together.
    allowance = (input_allowance * GEMINI_INPUT_NANODOLLARS_PER_TOKEN
                 + GEMINI_MAX_OUTPUT_TOKENS * GEMINI_OUTPUT_NANODOLLARS_PER_TOKEN)
    return GEMINI_MODEL, payload, (allowance + NANODOLLARS_PER_CENT - 1) // NANODOLLARS_PER_CENT


def estimate_cents(payload):
    text_bytes = len(payload["input"].encode()) + len(payload["instructions"].encode())
    allowance = (text_bytes + 512) * INPUT_NANODOLLARS_PER_TOKEN + MAX_OUTPUT_TOKENS * OUTPUT_NANODOLLARS_PER_TOKEN
    return (allowance + NANODOLLARS_PER_CENT - 1) // NANODOLLARS_PER_CENT


def response_status(http, request_id, body):
    result = {"status": "UNKNOWN"}
    if request_id is not None:
        result["request_id"] = request_id[:160]
    reasons = {400: "PROVIDER_REJECTED", 401: "KEY_REJECTED", 402: "BILLING_REQUIRED",
               403: "MODEL_ACCESS_DENIED", 404: "MODEL_UNAVAILABLE", 429: "PROVIDER_LIMIT"}
    if http in reasons:
        return {**result, "status": "FAILED", "reason": reasons[http]}, False
    return result, http == 200 and len(body) <= 96_000


def response_result(http, request_id, body):
    result, readable = response_status(http, request_id, body)
    if not readable:
        return result
    try:
        value = json.loads(body)
        usage = value["usage"]
        counts = {name: usage[name] for name in ("input_tokens", "output_tokens") if type(usage[name]) is int and usage[name] >= 0}
        if len(counts) != 2:
            return result
        result.update(response_id=value["id"], usage=counts)
        if value["status"] != "completed" or counts["output_tokens"] > MAX_OUTPUT_TOKENS:
            return {**result, "status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        parts = [part["text"] for item in value["output"] if item["type"] == "message" and item["role"] == "assistant"
                 for part in item["content"] if part["type"] == "output_text"]
        text = "\n".join(parts).strip()
        if not text or len(text) > 4000:
            return {**result, "status": "FAILED", "reason": "EMPTY_OR_LONG_DRAFT"}
        return {**result, "status": "DRAFT", "text": text}
    except (ValueError, KeyError, TypeError):
        return result


def gemini_result(http, request_id, body):
    result, readable = response_status(http, request_id, body)
    if not readable:
        return result
    try:
        value = json.loads(body)
        response_id = value.get("responseId")
        if isinstance(response_id, str):
            result["response_id"] = response_id[:160]
        candidates = value.get("candidates", [])
        usage = value.get("usageMetadata", {})
        prompt = usage.get("promptTokenCount")
        output = usage.get("candidatesTokenCount", 0)
        thoughts = usage.get("thoughtsTokenCount", 0)
        if all(type(count) is int and count >= 0 for count in (prompt, output, thoughts)):
            result["usage"] = {"input_tokens": prompt, "output_tokens": output + thoughts,
                               "thinking_tokens": thoughts}
        if (value.get("promptFeedback", {}).get("blockReason")
                or candidates and candidates[0].get("finishReason") not in (None, "STOP")):
            return {**result, "status": "FAILED", "reason": "INCOMPLETE_DRAFT"}
        if (len(candidates) != 1 or candidates[0].get("finishReason") != "STOP"
                or "usage" not in result or output + thoughts > GEMINI_MAX_OUTPUT_TOKENS):
            return result
        parts = candidates[0]["content"]["parts"]
        text = "\n".join(part["text"] for part in parts if "text" in part and not part.get("thought")).strip()
        if not text or len(text) > 4000:
            return {**result, "status": "FAILED", "reason": "EMPTY_OR_LONG_DRAFT"}
        return {**result, "status": "DRAFT", "text": text}
    except (ValueError, KeyError, TypeError, AttributeError):
        return result


def provider_config(db, provider, estimate):
    if provider == "deepseek":
        from deepseek_credentials import available
        reason = available()
        return (None, reason) if reason else ((True, 0, None), None)
    if provider == "local-llama-cpp":
        from local_writing import available
        reason = available()
        return (None, reason) if reason else ((True, 0, None), None)
    row = db.execute(
        "SELECT enabled, max_cost, protected_key FROM provider_preferences_v1 WHERE provider=?", (provider,),
    ).fetchone()
    if not row or not row[0] or row[2] is None:
        return row, provider.upper() + "_DISABLED_OR_NO_KEY"
    return row, "COST_LIMIT" if row[1] < estimate else None


def writing_digest(provider, model, payload):
    # Preserve the serialized OpenAI hash used by previously stored receipts.
    identity = payload if provider == "openai" else {"model": model, "provider": provider, "payload": payload}
    return sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def reusable_draft(db, digest):
    row = db.execute("""SELECT receipt FROM writing_assistance_v1 WHERE payload_sha256=?
                        AND json_extract(receipt, '$.status') IN ('DRAFT', 'UNKNOWN')
                        ORDER BY rowid DESC LIMIT 1""", (digest,)).fetchone()
    return {**json.loads(row[0]), "reused": True} if row else None


class WritingAssistance:
    def __init__(self, settings):
        self.settings = settings
        with closing(settings.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS writing_assistance_v1 (
                          operation_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL, receipt TEXT NOT NULL)""")

    def get(self, operation):
        with closing(self.settings.connect()) as db:
            row = db.execute("SELECT receipt FROM writing_assistance_v1 WHERE operation_id=?", (operation,)).fetchone()
        return json.loads(row[0]) if row else {"operation_id": operation, "status": "NOT_FOUND"}

    def quote(self, request):
        model, payload, estimate = writing_parameters(request)
        digest = writing_digest(request.provider, model, payload)
        with closing(self.settings.connect()) as db:
            existing = reusable_draft(db, digest)
            if existing:
                return existing
            config, reason = provider_config(db, request.provider, estimate)
        return {"provider": request.provider, "model": model, "estimated_cost_cents": estimate,
                "max_cost_cents": config[1] if config else 0,
                **({"status": "BLOCKED", "reason": reason} if reason else {"status": "READY"})}

    def submit(self, request):
        operation = str(request.operation_id)
        model, payload, estimate = writing_parameters(request)
        digest = writing_digest(request.provider, model, payload)
        base = {"operation_id": operation, "target": request.target, "model": model, "estimated_cost_cents": estimate}
        if request.provider != "openai":
            base["provider"] = request.provider
        with closing(self.settings.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            same = db.execute("SELECT payload_sha256, receipt FROM writing_assistance_v1 WHERE operation_id=?",
                              (operation,)).fetchone()
            if same:
                return json.loads(same[1]) if same[0] == digest else {**base, "status": "CONFLICT"}
            usable = reusable_draft(db, digest)
            if usable:
                return usable
            config, reason = provider_config(db, request.provider, estimate)
            if reason:
                return {**base, "status": "BLOCKED", "reason": reason}
            key = None
            if request.provider == "deepseek":
                from deepseek_credentials import read_api_key
                key = read_api_key()
                if not key:
                    return {**base, "status": "BLOCKED", "reason": "DEEPSEEK_DISABLED_OR_NO_KEY"}
            elif request.provider != "local-llama-cpp":
                try:
                    key = unprotect_key(config[2])
                except KeyStorageError:
                    return {**base, "status": "BLOCKED", "reason": "KEY_UNREADABLE"}
            db.execute("INSERT INTO writing_assistance_v1 VALUES (?, ?, ?)",
                       (operation, digest, json.dumps({**base, "status": "UNKNOWN"})))
        try:
            if request.provider == "local-llama-cpp":
                process = subprocess.run(
                    [sys.executable, str(Path(__file__).with_name("local_writing.py"))],
                    input=json.dumps({"db_uri": self.settings.db_uri, "operation_id": operation,
                                      "payload": payload}, ensure_ascii=False).encode("utf-8"),
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4900,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                response = json.loads(process.stdout) if process.returncode == 0 else {"status": "UNKNOWN"}
                if not isinstance(response, dict) or response.get("status") not in ("DRAFT", "FAILED", "BLOCKED", "UNKNOWN"):
                    response = {"status": "UNKNOWN"}
            elif request.provider == "gemini":
                response = gemini_result(*send_gemini(key, operation, payload))
            elif request.provider == "deepseek":
                response = deepseek_result(*send_deepseek(key, operation, payload))
            else:
                response = response_result(*send_openai(key, operation, payload))
            result = {**base, **response}
        except (OSError, HTTPException, ValueError, subprocess.SubprocessError):
            return {**base, "status": "UNKNOWN"}
        with closing(self.settings.connect()) as db, db:
            db.execute("UPDATE writing_assistance_v1 SET receipt=? WHERE operation_id=?",
                       (json.dumps(result, ensure_ascii=False), operation))
        return result
