"""DeepSeek's OpenAI-compatible chat protocol and conservative USD accounting."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from importlib.resources import files
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from clapperboard import ai_review, external_budget
from clapperboard.produce import ProduceError, digest

NAME = "deepseek"
ORIGIN = "https://api.deepseek.com"
ENDPOINT = f"{ORIGIN}/chat/completions"
KEY_ENV = "DEEPSEEK_API_KEY"
PRICE_FIELDS = ("input_cache_hit", "input_cache_miss", "output")
MODEL_ID = re.compile(r"[a-zA-Z0-9_.-]{1,100}")
BEARER_TOKEN = re.compile(r"[a-zA-Z0-9._~+/-]+=*")
IMAGE_DATA_URL = re.compile(r"data:image/(?:jpeg|png|gif|webp);base64,")


class Unavailable(ProduceError):
    def __init__(self, message, reason="unavailable"):
        super().__init__(message)
        self.reason = reason


class RequestPolicyError(ValueError):
    """Invalid configuration or request detected before transfer."""


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def catalogue(path=None):
    """Load the shipped or explicitly configured non-secret pricing snapshot."""
    try:
        if path is not None and (not isinstance(path, str) or not path.strip()):
            raise ValueError
        resource = files("clapperboard").joinpath("deepseek_models.json") if path is None else Path(path)
        data = json.loads(resource.read_text(encoding="utf-8"))
        if (data["currency"] != "USD" or data["pricing_unit_tokens"] != 1_000_000
                or data["default_model"] not in data["models"]):
            raise ValueError
        thinking = data["thinking"]
        if (not isinstance(thinking["efforts"], list)
                or not all(isinstance(value, str) for value in thinking["efforts"])
                or thinking["default_effort"] not in thinking["efforts"]):
            raise ValueError
        for model, entry in data["models"].items():
            if (not MODEL_ID.fullmatch(model) or not _integer(entry["context_window"], 1)
                    or not _integer(entry["max_output_tokens"], 1)
                    or entry["max_output_tokens"] > entry["context_window"]
                    or not {"chat_completions", "json_object", "thinking"} <= set(entry["features"])
                    or "text" not in entry["input_modalities"]):
                raise ValueError
            peak, off_peak = (entry["prices"][band] for band in ("peak", "off_peak"))
            for field in PRICE_FIELDS:
                high, low = Decimal(str(peak[field])), Decimal(str(off_peak[field]))
                if not high.is_finite() or not low.is_finite() or not high >= low > 0:
                    raise ValueError
            if Decimal(str(peak["input_cache_hit"])) > Decimal(str(peak["input_cache_miss"])):
                raise ValueError
    except (OSError, KeyError, ValueError, TypeError, AttributeError, InvalidOperation):
        raise ValueError("Invalid DeepSeek model catalogue") from None
    return data


def configuration(policy):
    data = catalogue(policy.get("catalog_path"))
    model = policy.get("model", data["default_model"])
    if not isinstance(model, str) or model not in data["models"]:
        raise ValueError("Choose a DeepSeek model from the configured catalogue")
    limits = data["models"][model]
    cap = policy.get("max_output_tokens", limits["max_output_tokens"])
    if not _integer(cap, 1) or cap > limits["max_output_tokens"]:
        raise ValueError("DeepSeek max_output_tokens exceeds the configured model limit")
    thinking = data["thinking"]
    effort = policy.get("reasoning_effort", thinking["default_effort"])
    if effort not in thinking["efforts"]:
        raise ValueError("DeepSeek reasoning_effort is not listed in the configured catalogue")
    return {"model": model, "limits": limits, "cap": cap, "reasoning_effort": effort,
            "catalogue_sha256": digest(data)}


def _api_key():
    key = os.environ.get(KEY_ENV)
    if not key or not BEARER_TOKEN.fullmatch(key):
        raise RequestPolicyError(f"DeepSeek requires {KEY_ENV} in the environment")
    return key


def live_models(timeout=15):
    """Return identifiers from a read-only catalogue query."""
    key = _api_key()
    request = Request(f"{ORIGIN}/models", headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    try:
        opener = build_opener(ProxyHandler({}), ai_review._NoRedirect)
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read(1024 * 1024))
        ids = [row["id"] for row in data["data"]]
        if any(not isinstance(model, str) or not MODEL_ID.fullmatch(model) or key in model for model in ids):
            raise ValueError
        external_budget.no_credentials(ids)
        return sorted(set(ids))
    except HTTPError as exc:
        exc.close()
        raise ProduceError(f"DeepSeek model catalogue request failed (HTTP {exc.code})") from None
    except (OSError, HTTPException, ValueError, TypeError, KeyError):
        raise ProduceError("DeepSeek model catalogue request failed") from None


def _body(context, schema, configuration):
    messages = deepcopy(context["messages"])
    for message in messages:
        parts = message["content"]
        if isinstance(parts, str):
            continue
        if not isinstance(parts, list):
            raise ValueError("DeepSeek messages require text or embedded images")
        for part in parts:
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                continue
            url = part.get("image_url", {}).get("url")
            if (part.get("type") != "image_url" or "image" not in configuration["limits"]["input_modalities"]
                    or not isinstance(url, str) or not IMAGE_DATA_URL.match(url)):
                raise ValueError("This DeepSeek request requires a supported model and embedded image data")
    max_tokens = context.get("max_tokens", 8192)
    if not _integer(max_tokens, 1):
        raise ValueError("DeepSeek requires a positive output token limit")
    body = {"model": configuration["model"], "messages": messages,
            "max_tokens": min(max_tokens, configuration["cap"]),
            "thinking": {"type": "disabled" if context.get("no_thinking") else "enabled"}}
    if context.get("no_thinking"):
        body["temperature"] = 0
    else:
        body["reasoning_effort"] = configuration["reasoning_effort"]
    if not context.get("legacy_text"):
        schema_json = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        messages.insert(0, {"role": "system", "content": "Return one JSON object matching this JSON Schema. "
                            "Do not include Markdown or extra text.\n" + schema_json})
        body["response_format"] = {"type": "json_object"}
    return body


def _cost(rates, cached, uncached, output):
    tokens = (cached, uncached, output)
    amount = sum(Decimal(str(rates[field])) * count for field, count in zip(PRICE_FIELDS, tokens))
    return amount / 1_000_000


def _usage(response):
    metrics = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(metrics, dict):
        return None
    prompt, output = (metrics.get(field) for field in ("prompt_tokens", "completion_tokens"))
    if not _integer(prompt) or not _integer(output):
        return None
    cached, missed = (metrics.get(field) for field in ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens"))
    if not _integer(cached) or not _integer(missed) or cached + missed != prompt:
        # Treat undifferentiated input as cache misses for budget accounting.
        cached, missed = 0, prompt
    result = {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output,
              "prompt_cache_hit_tokens": cached, "prompt_cache_miss_tokens": missed}
    details = metrics.get("completion_tokens_details")
    if isinstance(details, dict) and _integer(details.get("reasoning_tokens")):
        result["reasoning_tokens"] = details["reasoning_tokens"]
    return result


def complete(task, context, schema, *, spec, configuration, timeout, receipts, parse):
    key = _api_key()
    try:
        body = _body(context, schema, configuration)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise RequestPolicyError("DeepSeek requires structured text or supported embedded image input") from None
    if key in json.dumps(body, ensure_ascii=False):
        raise RequestPolicyError("DeepSeek request contains its API credential")
    external_budget.no_credentials(body)
    model = configuration["limits"]
    rates = model["prices"]["peak"]
    # Reserve against the full published input context. This also bounds image tokens
    # without requiring a provider tokenizer or knowledge of the cached prefix.
    amount = _cost(rates, 0, model["context_window"], body["max_tokens"])
    reservation = external_budget.reserve(spec, NAME, amount)
    receipt = {"provider": NAME, "task": task, "model": body["model"], "reservation": reservation,
               "catalogue_sha256": configuration["catalogue_sha256"], "pricing": "peak_usd_per_million_tokens",
               "thinking": body["thinking"]["type"], "reasoning_effort": body.get("reasoning_effort"),
               "rates": {field: str(rates[field]) for field in PRICE_FIELDS},
               "reserved_usd": format(amount, "f"), "usage": None, "estimated_cost_usd": None}
    receipts.append(receipt)
    try:
        response = ai_review.post_chat(ENDPOINT, body, timeout_s=timeout, api_key=key)
    except (ProduceError, OSError, HTTPException) as exc:
        cause = exc.__cause__ if isinstance(exc, ProduceError) else exc
        status = cause.code if isinstance(cause, HTTPError) else None
        if status in (400, 401, 402, 403, 404, 422, 429):
            external_budget.settle(spec, NAME, reservation, actual=0)
            receipt["billing_status"] = "rejected"
        else:
            external_budget.settle(spec, NAME, reservation)
            receipt["billing_status"] = "unknown"
        if status in (402, 429):
            raise Unavailable(f"DeepSeek request was rejected (HTTP {status})", "quota") from None
        if status in (400, 401, 403, 404, 422):
            raise ProduceError(f"DeepSeek request was rejected (HTTP {status})") from None
        raise Unavailable("DeepSeek did not confirm a completed request") from None

    usage = _usage(response)
    expected_model = isinstance(response, dict) and response.get("model") == body["model"]
    actual = None
    if usage is not None and expected_model:
        actual = _cost(rates, usage["prompt_cache_hit_tokens"], usage["prompt_cache_miss_tokens"],
                       usage["completion_tokens"])
    external_budget.settle(spec, NAME, reservation, actual=actual)
    receipt.update(usage=usage, estimated_cost_usd=None if actual is None else format(actual, "f"),
                   billing_status="unknown" if actual is None else "estimated")
    if not expected_model:
        raise ValueError("DeepSeek reported a different model than requested")
    if actual is not None and actual > amount:
        raise ValueError("DeepSeek reported usage above the reserved amount")
    choices = response.get("choices")
    if (isinstance(choices, list) and choices and isinstance(choices[0], dict)
            and choices[0].get("finish_reason") == "length"):
        raise ValueError("DeepSeek reached the output token limit")
    choice = ai_review.chat_choice(response)
    content = choice["message"]["content"]
    if choice.get("finish_reason") not in (None, "stop") or len(content) > 100_000:
        raise ValueError("Incomplete or oversized DeepSeek response")
    try:
        result = {"positive": content.strip()} if context.get("legacy_text") else parse(content)
    except ValueError:
        raise ValueError("DeepSeek did not return a valid JSON object") from None
    if key in json.dumps(result, ensure_ascii=False):
        raise ValueError("DeepSeek response contains its API credential")
    external_budget.no_credentials(result)
    return result
