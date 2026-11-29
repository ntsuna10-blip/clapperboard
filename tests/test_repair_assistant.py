"""Tests for production.repair_assistant: deterministic rule-first advisory."""

from __future__ import annotations

import copy
import json

import pytest

from production.repair_assistant import (
    DEFAULT_CONTEXT_CHARS,
    advise,
    build_minimal_context,
    deterministic_first,
    record_fix,
    select_provider,
)


def provider(**overrides):
    row = {
        "enabled": True,
        "key_configured": True,
        "max_cost": 500,
        "unit": "USD_CENTS",
        "text_capable": True,
        "models": ["model-a"],
    }
    row.update(overrides)
    return row


def settings(providers, **assistant_overrides):
    assistant = {"enabled": True}
    assistant.update(assistant_overrides)
    return {"revision": 3, "language": None, "providers": providers, "assistant": assistant}


def issue(**overrides):
    base = {
        "error_code": "F-TIMEOUT",
        "error_message": "comfy job timed out",
        "stage": "CLIPS",
        "job_id": "job-1",
    }
    base.update(overrides)
    return base


def kb_rule(**overrides):
    rule = {
        "issue_id": "HIST-100",
        "stage": "AUDIO_PREP",
        "tier": "L0",
        "failure_code": "F-VOICE-ASR-WARN",
        "match_pattern": "speech recognition",
        "historical_fix": "tolerant Chinese voice QC",
        "auto_repair_action": "PASS_WITH_WARNING",
        "active": 1,
    }
    rule.update(overrides)
    return rule


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------


def test_configured_provider_selected_and_unconfigured_skipped():
    chosen = select_provider(
        settings(
            {
                "no-key-cloud": provider(enabled=False, key_configured=False),
                "text-cloud": provider(models=["custom-a", "custom-b"]),
                "image-cloud": provider(text_capable=False, models=[]),
            }
        )
    )
    assert chosen["enabled"] is True
    assert chosen["provider"] == "text-cloud"
    assert chosen["model"] == "custom-a"
    assert chosen["fallback"] is None
    assert any("selected text-cloud" in reason for reason in chosen["reasons"])
    assert "image-cloud" not in json.dumps(chosen)
    assert "no-key-cloud" not in json.dumps(chosen)


def test_only_unconfigured_providers_yield_disabled_with_reasons():
    no_key = select_provider(settings({"no-key-cloud": provider(key_configured=False)}))
    assert no_key["enabled"] is False
    assert no_key["provider"] is None and no_key["model"] is None
    assert any("not configured" in reason for reason in no_key["reasons"])
    disabled = select_provider(settings({"off-cloud": provider(enabled=False)}))
    assert disabled["enabled"] is False
    assert any("disabled" in reason for reason in disabled["reasons"])


def test_zero_budget_and_non_text_rows_are_skipped():
    chosen = select_provider(settings({"free-cloud": provider(max_cost=0), "paid-cloud": provider()}))
    assert chosen["provider"] == "paid-cloud"
    zero_only = select_provider(settings({"free-cloud": provider(max_cost=0)}))
    assert zero_only["enabled"] is False
    assert any("zero budget" in reason for reason in zero_only["reasons"])
    image = provider(text_capable=False, models=[])
    assert select_provider(settings({"image-cloud": image, "text-cloud": provider()}))["provider"] == "text-cloud"


def test_provider_settings_read_shape_is_accepted_and_not_mutated():
    read_shape = {
        "revision": 7,
        "language": "zh-TW",
        "providers": {
            "acme-cloud": {
                "enabled": True,
                "max_cost": 250,
                "key_configured": True,
                "unit": "USD_CENTS",
                "execution_available": True,
                "models": ["acme-text-9"],
            }
        },
    }
    live = dict(read_shape, assistant={"enabled": True})
    snapshot = copy.deepcopy(live)
    chosen = select_provider(live)
    assert live == snapshot
    assert chosen["provider"] == "acme-cloud"
    assert chosen["model"] == "acme-text-9"
    assert chosen["enabled"] is True


def test_assistant_must_be_enabled_explicitly():
    off = select_provider(settings({"text-cloud": provider()}, enabled=False))
    assert off["enabled"] is False and off["provider"] is None
    assert any("disabled" in reason for reason in off["reasons"])
    flagged = select_provider(settings({"text-cloud": provider()}, enabled=True, disabled=True))
    assert flagged["enabled"] is False
    absent = select_provider({"providers": {"text-cloud": provider()}})
    assert absent["enabled"] is False and absent["provider"] is None
    assert any("not enabled" in reason for reason in absent["reasons"])


def test_user_provider_lock_and_locked_model_are_honored():
    rows = {
        "first-cloud": provider(models=["first-1"]),
        "second-cloud": provider(models=["second-1", "second-2"]),
    }
    locked = select_provider(settings(rows, provider="second-cloud"))
    assert locked["provider"] == "second-cloud"
    assert locked["model"] == "second-1"
    assert any("user lock honored" in reason for reason in locked["reasons"])
    locked_model = select_provider(settings(rows, provider="second-cloud", model="second-2"))
    assert locked_model["model"] == "second-2"


def test_missing_locked_provider_is_not_silently_replaced():
    missing = select_provider(settings({"text-cloud": provider()}, provider="missing-cloud"))
    assert missing["enabled"] is False and missing["provider"] is None
    assert any("missing-cloud" in reason and "not configured" in reason for reason in missing["reasons"])
    unavailable = select_provider(settings({"text-cloud": provider()}, provider="text-cloud", enabled=True))
    assert unavailable["enabled"] is True  # locked provider itself is usable


def test_fallback_requires_explicit_permission_and_health():
    rows = {"first-cloud": provider(models=["first-1"]), "second-cloud": provider(models=["second-1"])}
    denied = select_provider(settings(rows))
    assert denied["fallback"] is None
    assert any("fallback not allowed" in reason for reason in denied["reasons"])
    allowed = select_provider(settings(rows, fallback=True))
    assert allowed["fallback"] == {"provider": "second-cloud", "model": "second-1"}
    assert any("fallback allowed: second-cloud" in reason for reason in allowed["reasons"])
    unhealthy = select_provider(
        settings({"first-cloud": provider(), "second-cloud": provider(healthy=False)}, fallback=True)
    )
    assert unhealthy["fallback"] is None
    assert any("no healthy fallback" in reason for reason in unhealthy["reasons"])


def test_locked_provider_falls_back_only_when_allowed():
    rows = {"fallback-cloud": provider(models=["fallback-1"]), "locked-off": provider(enabled=False)}
    chosen = select_provider(settings(rows, provider="locked-off", fallback=True))
    assert chosen["enabled"] is True
    assert chosen["provider"] == "fallback-cloud"
    assert any("locked provider locked-off unavailable: disabled" in reason for reason in chosen["reasons"])
    strict = select_provider(settings(rows, provider="locked-off"))
    assert strict["enabled"] is False and strict["provider"] is None


def test_allowlist_restricts_candidates():
    rows = {"first-cloud": provider(), "second-cloud": provider()}
    assert select_provider(settings(rows), allow=("second-cloud",))["provider"] == "second-cloud"
    blocked = select_provider(settings(rows), allow=("unknown-cloud",))
    assert blocked["enabled"] is False
    assert blocked["reasons"] and all("allowlist" in reason for reason in blocked["reasons"])


def test_selection_never_returns_credentials():
    rows = {"leaky-cloud": provider(api_key="sk-live-abcdef123456", protected_key="DPAPI-BLOB")}
    live = settings(rows)
    chosen = select_provider(live)
    dumped = json.dumps(chosen)
    for secret in ("sk-live-abcdef123456", "DPAPI-BLOB", "api_key", "protected_key"):
        assert secret not in dumped


# ---------------------------------------------------------------------------
# Rule-first decisions
# ---------------------------------------------------------------------------


def test_pattern_rule_hit_avoids_ai():
    knowledge = {"rules": [kb_rule()]}
    hit = issue(error_message="speech recognition mismatch on homophone", stage="AUDIO_PREP")
    decision = deterministic_first(hit, knowledge)
    assert decision["mode"] == "rule"
    assert decision["rule"]["issue_id"] == "HIST-100"
    assert "pattern" in decision["reason"]
    result = advise(hit, settings({"text-cloud": provider()}), knowledge)
    assert result["used_ai"] is False
    assert result["provider"] is None and result["prompt"] is None
    assert result["tokens_estimate"] == 0
    assert result["mode"] == "rule"
    assert result["rule"]["historical_fix"] == "tolerant Chinese voice QC"


def test_exact_stage_and_code_rule_match():
    rule = kb_rule(issue_id="R-EXACT", stage="CLIPS", tier="L1", failure_code="F-TIMEOUT", match_pattern="")
    decision = deterministic_first(issue(), {"rules": [rule]})
    assert decision["mode"] == "rule"
    assert decision["rule"]["issue_id"] == "R-EXACT"
    assert "failure_code+stage" in decision["reason"]


def test_code_only_match_uses_tier_order_and_invalid_pattern_is_ignored():
    generic = kb_rule(issue_id="R-GENERIC", stage="OTHER", tier="L2", failure_code="F-TIMEOUT", match_pattern="")
    bad = kb_rule(issue_id="R-BAD", stage="OTHER", tier="L0", failure_code="F-OTHER", match_pattern="([unclosed")
    decision = deterministic_first(issue(stage="DIFFERENT"), {"rules": [generic, bad]})
    assert decision["mode"] == "rule"
    assert decision["rule"]["issue_id"] == "R-GENERIC"
    assert "by failure_code" in decision["reason"]
    miss = deterministic_first(issue(), {"rules": []})
    assert miss == {"mode": "ai", "rule": None, "reason": "no deterministic rule matched"}


def test_inactive_rules_are_ignored():
    decision = deterministic_first(issue(error_message="speech recognition"), {"rules": [kb_rule(active=0)]})
    assert decision["mode"] == "ai"


# ---------------------------------------------------------------------------
# Minimal context: redaction, budget, ordering
# ---------------------------------------------------------------------------


def test_secrets_are_redacted_and_non_whitelisted_keys_dropped():
    leaky = issue(
        error_message=(
            "upload failed: api_key=sk-live-abcdef123456 password=hunter2 "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature"
        ),
        api_key="sk-dropped-abcdef123456",
        token="tok-dropped-abcdef123456",
        stage="UPLOAD",
        job_id="job-9",
    )
    plugin = {
        "id": "iso-host",
        "version": "1.2.3",
        "last_outcome": {
            "ok": False,
            "capability": "upload",
            "error": {"failure": "timeout", "error": "token=ghp_abcdefgh1234 rejected", "attempt": 2},
        },
    }
    context = build_minimal_context(leaky, plugin=plugin)
    dumped = json.dumps(context, ensure_ascii=False)
    for secret in (
        "sk-live-abcdef123456",
        "hunter2",
        "eyJhbGciOiJIUzI1NiJ9",
        "ghp_abcdefgh1234",
        "sk-dropped-abcdef123456",
        "tok-dropped-abcdef123456",
    ):
        assert secret not in dumped
    assert "[REDACTED]" in dumped
    assert "api_key" not in context["fields"]
    assert "token" not in context["fields"]
    failure = context["fields"]["plugin"]["last_failure"]
    assert failure["failure"] == "timeout"
    assert failure["attempt"] == 2
    assert "ghp_abcdefgh1234" not in failure["error"]


def test_plugin_only_contributes_failure_detail():
    ok_plugin = {"id": "iso-host", "version": "1.2.3", "last_outcome": {"ok": True, "capability": "clips"}}
    context = build_minimal_context(issue(), plugin=ok_plugin)
    assert context["fields"]["plugin"] == {"id": "iso-host", "version": "1.2.3"}
    string_plugin = {"id": "iso-host", "version": "1.2.3", "last_outcome": "host crashed"}
    string_context = build_minimal_context(issue(), plugin=string_plugin)
    assert string_context["fields"]["plugin"]["last_failure"] == {"error": "host crashed"}


def test_context_tail_truncates_long_messages():
    long_message = "HEAD-" + ("x" * 6000) + "-TAIL-MARKER"
    context = build_minimal_context(issue(error_message=long_message))
    assert context["budget"]["limit_chars"] == DEFAULT_CONTEXT_CHARS
    assert context["budget"]["truncated"] is True
    assert context["budget"]["chars"] <= DEFAULT_CONTEXT_CHARS
    assert "TAIL-MARKER" in context["fields"]["error_message"]
    assert "HEAD-" not in context["fields"]["error_message"]
    canonical = json.dumps(context["fields"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert len(canonical) == context["budget"]["chars"]


def test_context_hard_budget_drops_optional_fields():
    long_message = "HEAD-" + ("y" * 3000) + "-TAIL-MARKER"
    plugin = {
        "id": "iso-host",
        "version": "1.2.3",
        "last_outcome": {"ok": False, "error": {"failure": "timeout", "error": "z" * 600}},
    }
    context = build_minimal_context(
        issue(error_message=long_message, tool_names=["alpha", "beta"]), plugin=plugin, limit_chars=220
    )
    assert context["budget"]["limit_chars"] == 220
    assert context["budget"]["chars"] <= 220
    assert context["budget"]["truncated"] is True
    assert "plugin" not in context["fields"]
    assert "TAIL-MARKER" in context["fields"]["error_message"]
    canonical = json.dumps(context["fields"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert len(canonical) == context["budget"]["chars"] <= 220


def test_context_is_deterministic_and_ordered():
    plugin = {
        "id": "iso-host",
        "version": "1.2.3",
        "last_outcome": {"ok": False, "error": {"failure": "timeout", "error": "boom", "attempt": 1}},
    }
    first = build_minimal_context(issue(tool_names=["gamma", "alpha", "beta", "alpha"]), plugin=plugin)
    reversed_issue = dict(reversed(list(issue(tool_names=["gamma", "alpha", "beta", "alpha"]).items())))
    second = build_minimal_context(reversed_issue, plugin=dict(reversed(list(plugin.items()))))
    assert first == second
    assert first["fields"]["tool_names"] == ["alpha", "beta", "gamma"]
    assert list(first["fields"]) == ["error_code", "error_message", "stage", "job_id", "tool_names", "plugin"]
    assert list(first["fields"]["plugin"]) == ["id", "version", "last_failure"]
    assert list(first["fields"]["plugin"]["last_failure"]) == ["failure", "error", "attempt"]


# ---------------------------------------------------------------------------
# Advise and reusable fixes
# ---------------------------------------------------------------------------


def test_advise_builds_minimal_ai_prompt_only_when_needed():
    result = advise(issue(), settings({"text-cloud": provider(models=["text-1", "text-2"])}), {"rules": []})
    assert result["used_ai"] is True
    assert result["mode"] == "ai"
    assert result["provider"]["provider"] == "text-cloud"
    assert "provider=text-cloud" in result["prompt"]
    assert "model=text-1" in result["prompt"]
    assert "context=" in result["prompt"]
    assert result["tokens_estimate"] == len(result["prompt"]) // 4
    embedded = json.loads(result["prompt"].split("context=", 1)[1])
    assert embedded == result["context"]["fields"]
    assert "key_configured" not in result["prompt"]
    assert result["context"]["budget"]["chars"] <= DEFAULT_CONTEXT_CHARS


def test_advise_reports_disabled_cloud_without_prompt_and_zero_tokens():
    result = advise(issue(), settings({"text-cloud": provider()}, enabled=False), {"rules": []})
    assert result["used_ai"] is False
    assert result["mode"] == "disabled"
    assert result["provider"] is None and result["prompt"] is None
    assert result["tokens_estimate"] == 0
    assert "disabled" in result["reason"]


def test_record_fix_versioning_and_learned_rule_reuse():
    store = {}
    fix = {"action": "retry", "nested": {"attempts": 2}}
    rule1 = record_fix(issue(), fix, store=store)
    assert set(rule1) == {"id", "problem_signature", "fix", "version", "created_at"}
    assert rule1["version"] == 1 and rule1["id"].endswith("-v1")
    fix["nested"]["attempts"] = 99
    assert store["rules"][0]["fix"] == {"action": "retry", "nested": {"attempts": 2}}
    rule2 = record_fix(issue(), {"action": "smaller batch"}, store=store)
    rule3 = record_fix(issue(error_code="F-GPU"), {"action": "clear stale lock"}, store=store)
    assert [rule["version"] for rule in store["rules"]] == [1, 2, 1]
    assert store["rules"][0] is rule1 and store["rules"][1] is rule2
    assert rule1["problem_signature"] == rule2["problem_signature"] != rule3["problem_signature"]
    assert len({rule1["id"], rule2["id"], rule3["id"]}) == 3
    assert all(isinstance(rule["created_at"], str) and rule["created_at"] for rule in store["rules"])
    decision = deterministic_first(issue(), {"rules": store["rules"]})
    assert decision["mode"] == "rule"
    assert decision["rule"]["id"] == rule2["id"]
    assert decision["rule"]["fix"] == {"action": "smaller batch"}
    assert "learned fix" in decision["reason"]


def test_record_fix_rejects_bad_store_and_fix():
    with pytest.raises(TypeError):
        record_fix(issue(), {"action": "retry"}, store=[])
    with pytest.raises(TypeError):
        record_fix(issue(), "not-a-dict", store={})
    with pytest.raises(TypeError):
        record_fix(issue(), {"action": "retry"}, store={"rules": {}})
