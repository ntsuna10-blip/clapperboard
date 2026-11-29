"""Deterministic repair advisor: knowledge base first, optional cloud AI last.

No network or LLM calls. It selects an already-configured provider from the
read-only provider_settings data shape, builds a minimal redacted prompt, and keeps
effective fixes as versioned reusable rules. Token estimate: len(prompt) // 4.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

DEFAULT_CONTEXT_CHARS = 4000
CHARS_PER_TOKEN = 4
_TIERS = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}
_SECRETS = (
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|github_pat|xox[abprs]?|AKIA|ASIA)[-_][A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key|apikey|password|passwd|secret|token|authorization|credential|private[_-]?key)\b\s*[:=]\s*[\"']?[^\s\"',;]{4,}"),
)
def _text(value, limit):
    return "" if value is None else str(value).strip()[:limit]
def _tail(text, limit):
    return text if len(text) <= limit else "..." + text[-limit:]
def _redact(value):
    text = value if isinstance(value, str) else ""
    for pattern in _SECRETS:
        text = pattern.sub(lambda m: (m.group(1) + " [REDACTED]") if m.lastindex else "[REDACTED]", text)
    return text
def _canonical(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def _pick_model(row, locked=None):
    models = row.get("models") if isinstance(row.get("models"), (list, tuple)) else []
    options = (locked, row.get("model"), *(m for m in models if isinstance(m, str) and m.strip()))
    return next((choice.strip() for choice in options if isinstance(choice, str) and choice.strip()), None)
def _inactive(reasons):
    return {"provider": None, "model": None, "fallback": None, "enabled": False, "reasons": reasons}

def _blocker(name, row, allow):
    if allow is not None and name not in allow:
        return "not in caller allowlist"
    checks = (
        (row.get("healthy") is False, "unhealthy"),
        (row.get("enabled") is not True, "disabled"),
        (row.get("key_configured") is not True and row.get("configured") is not True, "not configured"),
        (isinstance(row.get("max_cost"), int) and row["max_cost"] <= 0, "zero budget"),
        (row.get("text_capable") is False, "not text-capable"),
    )
    return next((reason for failed, reason in checks if failed), None if _pick_model(row) else "not text-capable")

def select_provider(settings, *, allow=None):
    """Pick a configured text provider from the provider_settings shape; no keys.

    settings is ProviderSettings.read() (never mutated) plus assistant prefs:
    enabled (user opt-in), provider+model (user lock), fallback (explicit allow,
    alias allow_fallback), disabled. Provider rows use enabled, key_configured,
    max_cost, healthy, text_capable, models/model; no provider or model name is
    hard-coded. The lock is strict; fallback is reported only when allowed.
    """
    settings = settings if isinstance(settings, dict) else {}
    config = settings.get("assistant") if isinstance(settings.get("assistant"), dict) else {}
    if config.get("disabled") is True or config.get("enabled") is False:
        return _inactive(["assistant disabled by user"])
    if config.get("enabled") is not True:
        return _inactive(["assistant not enabled"])
    providers = settings.get("providers")
    rows = [(str(n), r) for n, r in providers.items() if isinstance(r, dict)] if isinstance(providers, dict) else []
    if not rows:
        return _inactive(["no providers configured"])
    allow_set = {str(item) for item in allow} if isinstance(allow, (list, tuple, set)) else None
    lock = _text(config.get("provider") or config.get("lock_provider"), 200) or None
    locked_model = _text(config.get("model"), 200) or None
    fallback_ok = config.get("fallback") is True or config.get("allow_fallback") is True
    blockers = {name: _blocker(name, row, allow_set) for name, row in rows}
    usable = [name for name, _ in rows if blockers[name] is None]
    reasons, selected = [], None
    if lock is not None:
        if lock in blockers and blockers[lock] is None:
            selected = lock
            reasons.append(f"user lock honored: {lock}")
        else:
            reasons.append(f"locked provider {lock} unavailable: {blockers.get(lock, 'not configured')}")
        if selected is None and not fallback_ok:
            return _inactive(reasons)
    if selected is None and usable:
        selected = usable[0]
    if selected is None:
        return _inactive(reasons + [f"{name}: {blockers[name]}" for name, _ in rows])
    model = _pick_model(dict(rows)[selected], locked_model if lock is not None else None)
    reasons.append(f"selected {selected} model={model}")
    fallback, runners_up = None, [name for name in usable if name != selected]
    if not fallback_ok:
        reasons.append("fallback not allowed")
    elif not runners_up:
        reasons.append("no healthy fallback provider")
    else:
        fallback = {"provider": runners_up[0], "model": _pick_model(dict(rows)[runners_up[0]])}
        reasons.append(f"fallback allowed: {runners_up[0]}")
    return {"provider": selected, "model": model, "fallback": fallback, "enabled": True, "reasons": reasons}

def _plugin_entry(plugin):
    if not isinstance(plugin, dict):
        return None
    entry = {}
    for key, value, limit in (("id", plugin.get("id") or plugin.get("plugin_id"), 120), ("version", plugin.get("version") or plugin.get("plugin_version"), 40)):
        if _text(value, limit):
            entry[key] = _redact(_text(value, limit))
    outcome = plugin.get("last_outcome")
    if isinstance(outcome, str):
        if outcome.strip().lower() not in {"", "ok", "success", "succeeded", "passed"}:
            entry["last_failure"] = {"error": _redact(_tail(outcome.strip(), 400))}
    elif isinstance(outcome, dict) and outcome.get("ok") is False:
        failure, error = {}, outcome.get("error")
        if isinstance(error, dict):
            for key in ("failure", "error"):
                if _text(error.get(key), 400):
                    failure[key] = _redact(_text(error.get(key), 400))
            if isinstance(error.get("attempt"), int) and error["attempt"] > 0:
                failure["attempt"] = error["attempt"]
        elif _text(error, 400):
            failure["error"] = _redact(_text(error, 400))
        if _text(outcome.get("capability"), 80):
            failure["capability"] = _redact(_text(outcome.get("capability"), 80))
        if failure:
            entry["last_failure"] = failure
    return entry or None

def _tool_names(issue):
    names = issue.get("tool_names", issue.get("tools"))
    names = [names] if isinstance(names, str) else names
    if not isinstance(names, (list, tuple)):
        return []
    cleaned = []
    for item in names:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip():
            cleaned.append(_redact(name.strip()[:80]))
    return sorted(set(cleaned))[:12]

def build_minimal_context(issue, *, plugin=None, limit_chars=DEFAULT_CONTEXT_CHARS):
    """Whitelisted context: redacted, deterministically ordered, hard char budget.

    Only error_code, error_message tail, stage, job_id, tool_names and plugin
    (id/version/last_failure) appear; budget.chars (canonical JSON) <= limit_chars.
    """
    issue = issue if isinstance(issue, dict) else {}
    limit = limit_chars if isinstance(limit_chars, int) and limit_chars >= 32 else DEFAULT_CONTEXT_CHARS
    raw = _text(issue.get("error_message") or issue.get("message"), 1 << 20)
    message_limit = min(1200, max(80, limit // 3))
    fields = {}
    code = _text(issue.get("error_code") or issue.get("failure_code"), 120)
    if code:
        fields["error_code"] = _redact(code)
    if raw:
        fields["error_message"] = _redact(_tail(raw, message_limit))
    for key, value in (("stage", issue.get("stage")), ("job_id", issue.get("job_id") or issue.get("job"))):
        if _text(value, 160):
            fields[key] = _redact(_text(value, 160))
    tools = _tool_names(issue)
    if tools:
        fields["tool_names"] = tools
    plugin_entry = _plugin_entry(plugin)
    if plugin_entry:
        fields["plugin"] = plugin_entry
    truncated = bool(raw) and len(raw) > message_limit
    message = fields.get("error_message", "")
    keep = max(60, len(message) // 2)
    while message and len(_canonical(fields)) > limit and keep >= 60:
        truncated = True
        fields["error_message"] = _tail(message, keep)
        keep //= 2
    if len(_canonical(fields)) > limit:
        truncated = True
        for key in ("tool_names", "plugin", "job_id", "stage", "error_message", "error_code"):
            if len(_canonical(fields)) <= limit:
                break
            fields.pop(key, None)
    return {"fields": fields, "budget": {"limit_chars": limit, "chars": len(_canonical(fields)), "truncated": truncated}}

def _rules(knowledge):
    found = knowledge.get("rules") if isinstance(knowledge, dict) else None
    found = list(found.values()) if isinstance(found, dict) else found
    return [dict(r) for r in found if isinstance(r, dict) and r.get("active", 1) not in (0, False)] if isinstance(found, (list, tuple)) else []
def _pattern(pattern, message):
    if not isinstance(pattern, str) or not pattern.strip() or not message:
        return False
    try:
        return re.search(pattern, message, re.IGNORECASE) is not None
    except re.error:
        return False
def _signature(issue):
    stage = str(issue.get("stage") or "").strip().lower()
    code = str(issue.get("error_code") or issue.get("failure_code") or "").strip().lower()
    return sha256(f"ls5-repair:{stage}|{code}".encode("utf-8")).hexdigest()[:16]

def deterministic_first(issue, knowledge):
    """Return the matching knowledge rule before any AI is considered.

    Order: match_pattern or failure_code+stage (tier order), learned
    problem_signature (latest record_fix version), then failure_code only.
    """
    issue = issue if isinstance(issue, dict) else {}
    stage = str(issue.get("stage") or "")
    code = str(issue.get("error_code") or issue.get("failure_code") or "")
    message = str(issue.get("error_message") or issue.get("message") or "")
    rules = _rules(knowledge)
    base = sorted((r for r in rules if "problem_signature" not in r), key=lambda r: (_TIERS.get(str(r.get("tier") or "L3"), 9), str(r.get("issue_id") or "")))
    for rule in base:
        pattern = _pattern(rule.get("match_pattern"), message)
        exact = bool(code and stage) and rule.get("failure_code") == code and rule.get("stage") == stage
        if pattern or exact:
            return {"mode": "rule", "rule": dict(rule), "reason": f"matched rule {rule.get('issue_id') or '?'} by {'pattern' if pattern else 'failure_code+stage'}"}
    learned = [r for r in rules if r.get("problem_signature") == _signature(issue)]
    if learned:
        rule = max(learned, key=lambda r: (int(r.get("version") or 0), str(r.get("id") or "")))
        return {"mode": "rule", "rule": dict(rule), "reason": f"matched learned fix {rule.get('id') or '?'} v{rule.get('version') or 0}"}
    for rule in base:
        if code and rule.get("failure_code") == code:
            return {"mode": "rule", "rule": dict(rule), "reason": f"matched rule {rule.get('issue_id') or '?'} by failure_code"}
    return {"mode": "ai", "rule": None, "reason": "no deterministic rule matched"}

_PROMPT_HEADER = ("You are the LS5 repair assistant. Reply with compact JSON "
                  '{"cause":str,"fix":str,"verify":str,"reusable_rule":bool}. '
                  "Give one deterministic fix; never ask for or repeat credentials.")
def advise(issue, settings, knowledge, *, plugin=None):
    """Combine rule-first decision, provider choice and a minimal prompt.

    provider/prompt are None unless AI is used; tokens_estimate is len(prompt) // 4.
    """
    decision = deterministic_first(issue, knowledge)
    context = build_minimal_context(issue, plugin=plugin)
    if decision["mode"] == "rule":
        return {"used_ai": False, "provider": None, "prompt": None, "context": context, "mode": "rule", "rule": decision["rule"], "reason": decision["reason"], "tokens_estimate": 0}
    choice = select_provider(settings)
    if not choice["enabled"]:
        return {"used_ai": False, "provider": None, "prompt": None, "context": context, "mode": "disabled", "rule": None, "reason": "cloud assistant unavailable: " + "; ".join(choice["reasons"]), "tokens_estimate": 0}
    prompt = _PROMPT_HEADER + f"\nprovider={choice['provider']} model={choice['model']}\ncontext=" + _canonical(context["fields"])
    return {"used_ai": True, "provider": choice, "prompt": prompt, "context": context, "mode": "ai", "rule": None, "reason": f"no deterministic rule matched; selected {choice['provider']} for AI advice", "tokens_estimate": len(prompt) // CHARS_PER_TOKEN}

def record_fix(issue, fix, *, store):
    """Append a versioned reusable rule to a caller-provided in-memory store.

    store holds {"rules": [...]}; the same problem_signature increments version; no
    filesystem/DB writes and the appended rule is returned.
    """
    if not isinstance(store, dict) or not isinstance(fix, dict):
        raise TypeError("store and fix must be dicts")
    rules = store.setdefault("rules", [])
    if not isinstance(rules, list):
        raise TypeError("store['rules'] must be a list")
    signature = _signature(issue if isinstance(issue, dict) else {})
    version = 1 + max([int(rule.get("version") or 0) for rule in rules if isinstance(rule, dict) and rule.get("problem_signature") == signature], default=0)
    rule = {"id": f"fix-{signature}-v{version}", "problem_signature": signature, "fix": copy.deepcopy(fix), "version": version, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    rules.append(rule)
    return rule
