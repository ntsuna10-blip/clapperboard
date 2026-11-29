"""G1: optional per-stage model-profile ids in provider_hub.validate_stage_routing."""

from __future__ import annotations

from production.provider_hub import validate_stage_routing


def _profile(pid, quality=0.9):
    return {"id": pid, "kind": "image", "license": "apache-2.0", "quality": quality,
            "success_rate": 0.9, "backends": ["cuda"]}


def test_plain_routing_is_unchanged():
    ok = validate_stage_routing("automated", {"image": "local_comfyui"})
    assert ok["ok"] is True and "model_profiles" not in ok["routing"] and "adaptive" not in ok["routing"]
    assert validate_stage_routing("ai_enhanced")["reason"] == "PAID_AUTHORIZATION_REQUIRED"


def test_valid_model_profile_pin_is_kept_verbatim():
    adaptive = {"complexity": "hard", "candidates": {"KEYFRAMES": [_profile("flux-q8"), _profile("flux-fp16")]}}
    out = validate_stage_routing("automated", {"model_profiles": {"KEYFRAMES": "flux-q8"}, "adaptive": adaptive})
    assert out["ok"] is True and out["paid_stages"] == []
    assert out["routing"]["model_profiles"] == {"KEYFRAMES": "flux-q8"}
    assert out["routing"]["adaptive"] == adaptive
    assert out["routing"]["image"] == "local_comfyui"


def test_invalid_model_profile_ids_are_rejected_with_reason():
    bad = [
        ({"model_profiles": {"KEYFRAMES": ""}}, "not a valid id"),
        ({"model_profiles": {"KEYFRAMES": "../etc"}}, "not a valid id"),
        ({"model_profiles": {"KEYFRAMES": 7}}, "not a valid id"),
        ({"model_profiles": {"ASSEMBLE": "x"}}, "unknown stage"),
        ({"model_profiles": ["x"]}, "must map stage"),
        ({"model_profiles": {"CLIPS": "missing"},
          "adaptive": {"candidates": {"CLIPS": [{**_profile("h3"), "kind": "video"}]}}}, "not among"),
        ({"adaptive": {"candidates": {"KEYFRAMES": [{"id": "x", "kind": "nope", "license": "mit"}]}}},
         "INVALID_ADAPTIVE_ROUTING"),
        ({"adaptive": {"candidates": {"KEYFRAMES": "x"}}}, "must be a list"),
        ({"adaptive": "x"}, "must be an object"),
    ]
    for routing, fragment in bad:
        out = validate_stage_routing("automated", routing)
        assert out["ok"] is False, routing
        assert fragment in out["reason"], (routing, out["reason"])
        assert out["reason"].startswith(("INVALID_MODEL_PROFILE", "INVALID_ADAPTIVE_ROUTING"))


def test_paid_guard_still_applies_with_model_profiles():
    out = validate_stage_routing("automated", {"image": "gemini", "model_profiles": {"KEYFRAMES": "flux-q8"}})
    assert out["ok"] is False and out["reason"] == "PAID_AUTHORIZATION_REQUIRED" and out["paid_stages"] == ["image"]
