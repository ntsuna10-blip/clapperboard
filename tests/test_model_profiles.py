"""Offline tests for the multi-tier model profile selector (production/model_profiles.py)."""
from __future__ import annotations

import copy

import pytest

from production import model_profiles as mp


def profile(identifier, **overrides):
    record = {"id": identifier, "kind": "llm", "license": "MIT", "backends": ["cuda"],
              "supports": ["llm.chat"], "quality": 0.8, "success_rate": 0.95,
              "vram_gib": 4.0, "ram_gib": 8.0, "disk_gib": 2.0}
    record.update(overrides)
    return record


def hardware(**overrides):
    value = {"backends": {"cpu": True, "cuda": True, "cloud": False}, "vram_gib": 12.0,
             "ram_gib": 64.0, "disk_free_gib": 500.0}
    value.update(overrides)
    return value


def task(**overrides):
    value = {"kind": "llm", "capability": "llm.chat", "complexity": "standard"}
    value.update(overrides)
    return value


def test_validate_profile_applies_documented_defaults():
    record = mp.validate_profile({"id": " alpha ", "kind": "LLM", "license": " MIT ", "extra": 1})
    assert record["id"] == "alpha"
    assert record["kind"] == "llm"
    assert record["license"] == "MIT"
    assert record["sha256"] is None
    assert record["arch"] == "" and record["quant"] == ""
    assert record["backends"] == ["cpu"] and record["supports"] == []
    assert record["locked"] is False
    assert record["ctx"] == 0 and record["tokens_per_task"] == 0
    for field in ("params_b", "moe_active_b", "disk_gib", "vram_gib", "ram_gib", "load_s",
                  "speed", "success_rate", "quality"):
        assert record[field] == 0.0
    assert "extra" not in record
    assert mp.validate_profile({"id": "x", "kind": "llm", "license": "MIT", "sha256": "a" * 64})["sha256"] == "a" * 64


def test_validate_profile_rejects_bad_records():
    counterexamples = [
        "not-a-profile",
        {},
        {"kind": "llm", "license": "MIT"},
        {"id": "x", "kind": "llm"},
        {"id": "x", "license": "MIT"},
        {"id": "x", "kind": "robot", "license": "MIT"},
        {"id": "x", "kind": "llm", "license": "MIT", "sha256": "abc"},
        {"id": "x", "kind": "llm", "license": "MIT", "sha256": "A" * 64},
        {"id": "x", "kind": "llm", "license": "MIT", "quality": 1.5},
        {"id": "x", "kind": "llm", "license": "MIT", "success_rate": -0.1},
        {"id": "x", "kind": "llm", "license": "MIT", "vram_gib": -2},
        {"id": "x", "kind": "llm", "license": "MIT", "params_b": True},
        {"id": "x", "kind": "llm", "license": "MIT", "backends": ["tpu"]},
        {"id": "x", "kind": "llm", "license": "MIT", "backends": "cuda"},
        {"id": "x", "kind": "llm", "license": "MIT", "locked": "yes"},
        {"id": "x", "kind": "llm", "license": "MIT", "supports": "llm.chat"},
        {"id": "x", "kind": "llm", "license": "MIT", "supports": [""]},
        {"id": "x", "kind": "llm", "license": "MIT", "ctx": 1.5},
        {"id": "x", "kind": "llm", "license": "MIT", "tokens_per_task": -1},
    ]
    for counterexample in counterexamples:
        with pytest.raises(mp.ProfileError):
            mp.validate_profile(counterexample)
    with pytest.raises(mp.ProfileError, match="required"):
        mp.validate_profile({"kind": "llm", "license": "MIT"})


def test_validate_profile_normalises_lists_without_mutating_input():
    source = {"id": "x", "kind": "llm", "license": "MIT", "backends": ["CUDA", "cpu", "cuda"],
              "supports": ["llm.tools", "llm.chat", " llm.chat "], "locked": True}
    snapshot = copy.deepcopy(source)
    record = mp.validate_profile(source)
    assert source == snapshot
    assert record["backends"] == ["cpu", "cuda"]
    assert record["supports"] == ["llm.chat", "llm.tools"]
    assert record["locked"] is True


def test_select_model_applies_every_hard_filter():
    candidates = [
        profile("ok", quality=0.85),
        profile("wrong-kind", kind="image"),
        profile("no-capability", supports=["llm.embed"]),
        profile("no-backend", backends=["vulkan"]),
        profile("too-big", vram_gib=24.0),
        profile("too-heavy-ram", ram_gib=128.0),
        profile("too-big-disk", disk_gib=900.0),
        profile("copyleft", license="GPL-3.0-only"),
        profile("low-quality", quality=0.4),
    ]
    result = mp.select_model(task(), candidates, hardware(), {"allowed_licenses": ["MIT"]})
    assert result["model"] == "ok"
    assert set(result["scores"]) == {"ok"}
    skipped = {entry["id"]: " ".join(entry["reasons"]) for entry in result["skipped"]}
    assert set(skipped) == {"wrong-kind", "no-capability", "no-backend", "too-big",
                            "too-heavy-ram", "too-big-disk", "copyleft", "low-quality"}
    assert "kind" in skipped["wrong-kind"]
    assert "llm.chat" in skipped["no-capability"]
    assert "backends" in skipped["no-backend"]
    assert "vram" in skipped["too-big"]
    assert "ram" in skipped["too-heavy-ram"]
    assert "disk" in skipped["too-big-disk"]
    assert "license" in skipped["copyleft"]
    assert "floor 0.7" in skipped["low-quality"]
    assert "selected ok" in result["reasons"][0]
    assert any(reason.startswith("skipped too-big:") for reason in result["reasons"])
    unknown = mp.select_model(task(), [profile("needs-vram")], hardware(vram_gib=None))
    assert unknown["model"] is None
    assert "unknown" in unknown["skipped"][0]["reasons"][0]
    assert mp.select_model(task(), [profile("cuda-only")], hardware(backends=["cpu"]))["model"] is None


def test_select_model_quality_floor_follows_complexity():
    candidates = [profile("q60", quality=0.6), profile("q80", quality=0.8), profile("q95", quality=0.95)]
    simple = mp.select_model(task(complexity="simple"), candidates, hardware())
    standard = mp.select_model(task(complexity="standard"), candidates, hardware())
    hard = mp.select_model(task(complexity="hard"), candidates, hardware())
    assert simple["model"] == "q95"
    assert {entry["id"] for entry in standard["skipped"]} == {"q60"}
    assert {entry["id"] for entry in hard["skipped"]} == {"q60", "q80"}
    assert hard["model"] == "q95"
    with pytest.raises(ValueError):
        mp.select_model(task(complexity="extreme"), candidates, hardware())


def test_select_model_quality_min_overrides_tier_floor():
    candidates = [profile("q60", quality=0.6), profile("q80", quality=0.8), profile("q95", quality=0.95)]
    result = mp.select_model(task(complexity="simple", quality_min=0.9), candidates, hardware())
    assert result["model"] == "q95"
    assert {entry["id"] for entry in result["skipped"]} == {"q60", "q80"}


def test_select_model_prefers_loaded_tier():
    candidates = [profile("fresh", quality=0.95, success_rate=1.0, tokens_per_task=0, load_s=0.0),
                  profile("resident", quality=0.75, success_rate=0.9, tokens_per_task=100, load_s=10.0)]
    assert mp.select_model(task(), candidates, hardware())["model"] == "fresh"
    loaded = mp.select_model(task(context={"loaded": ["resident"]}), candidates, hardware())
    assert loaded["model"] == "resident"
    assert "mode loaded" in loaded["reasons"][0]


def test_select_model_cost_load_and_id_tie_break_are_deterministic():
    costly = profile("costly", quality=0.95, success_rate=1.0, tokens_per_task=1000, load_s=0.0)
    cheap = profile("cheap", quality=0.75, success_rate=1.0, tokens_per_task=0, load_s=0.0)
    assert mp.select_model(task(), [costly, cheap], hardware())["model"] == "cheap"
    assert mp.select_model(task(), [costly, cheap], hardware(), {"weights": {"cost": 0.0}})["model"] == "costly"
    slow = profile("alpha", quality=0.8, success_rate=1.0, tokens_per_task=0, load_s=10.0)
    quick = profile("beta", quality=0.8, success_rate=1.0, tokens_per_task=0, load_s=2.0)
    assert mp.select_model(task(), [slow, quick], hardware())["model"] == "beta"
    tie = mp.select_model(task(), [quick, slow], hardware(), {"weights": {"load": 0.0}})
    assert tie["model"] == "alpha"
    assert tie["scores"]["alpha"] == tie["scores"]["beta"]


def test_select_model_hard_task_never_chooses_cheap_low_quality():
    candidates = [profile("cheap", quality=0.55, success_rate=1.0, tokens_per_task=0),
                  profile("solid", quality=0.92, success_rate=1.0, tokens_per_task=4000, load_s=10.0),
                  profile("premium", quality=0.97, success_rate=1.0, tokens_per_task=9000, load_s=25.0)]
    result = mp.select_model(task(complexity="hard"), candidates, hardware())
    assert result["model"] == "solid"
    assert {entry["id"] for entry in result["skipped"]} == {"cheap"}
    assert "floor 0.9" in result["skipped"][0]["reasons"][0]


def test_select_model_lock_bypass_and_required_lock():
    ranked = [profile("better", quality=0.95, success_rate=1.0, tokens_per_task=0),
              profile("pinned", locked=True, quality=0.72, success_rate=0.9, tokens_per_task=0)]
    assert mp.select_model(task(), ranked, hardware())["model"] == "better"
    assert mp.select_model(task(), ranked, hardware(), {"respect_locks": True})["model"] == "pinned"
    required = mp.select_model(task(locked_required=True), [profile("better", quality=0.95)], hardware())
    assert required["model"] is None
    assert any("locked_required" in reason for reason in required["reasons"])
    unusable = mp.select_model(task(), [profile("pinned-big", locked=True, vram_gib=99.0),
                                        profile("better", quality=0.95, success_rate=1.0)],
                               hardware(), {"respect_locks": True})
    assert unusable["model"] == "better"
    assert {entry["id"] for entry in unusable["skipped"]} == {"pinned-big"}


def test_select_model_returns_none_deterministically():
    empty = mp.select_model(task(), [], hardware())
    assert empty["model"] is None and empty["scores"] == {} and empty["skipped"] == []
    assert empty["reasons"]
    filtered = mp.select_model(task(), [profile("other", kind="image")], hardware())
    assert filtered["model"] is None
    assert filtered["skipped"][0]["id"] == "other"
    candidates = [profile("a", quality=0.9, tokens_per_task=10), profile("b", quality=0.9, tokens_per_task=10)]
    assert mp.select_model(task(), candidates, hardware()) == mp.select_model(task(), candidates, hardware())


def test_select_model_does_not_mutate_inputs():
    candidates = [profile("a", quality=0.8), profile("b", quality=0.9, tokens_per_task=10)]
    task_value, hardware_value = task(), hardware()
    configuration = {"quality_floor": {"hard": 0.95}, "respect_locks": False, "weights": {"cost": 0.1}}
    snapshot = copy.deepcopy((task_value, candidates, hardware_value, configuration))
    mp.select_model(task_value, candidates, hardware_value, configuration)
    assert (task_value, candidates, hardware_value, configuration) == snapshot


def test_find_redundant_identical_hash_groups_and_locked_protection():
    digest = "a" * 64
    records = [profile("copy-a", sha256=digest), profile("copy-b", sha256=digest),
               profile("copy-locked", sha256=digest, locked=True)]
    result = mp.find_redundant(records)
    assert result["identical"] == [["copy-a", "copy-b"]]
    assert result["candidates"] == []


def test_find_redundant_quality_equivalent_without_advantage():
    result = mp.find_redundant([
        profile("alpha", quality=0.80, success_rate=0.90, speed=5.0, vram_gib=8.0),
        profile("beta", quality=0.79, success_rate=0.90, speed=5.0, vram_gib=8.0),
    ])
    assert len(result["candidates"]) == 1
    group = result["candidates"][0]
    assert group["keep"] == "alpha" and group["drop"] == ["beta"]
    assert "beta" in group["reasons"][0] and "within epsilon" in group["reasons"][0]
    big_gap = mp.find_redundant([profile("a", quality=0.70), profile("b", quality=0.80)])
    assert big_gap["candidates"] == []


def test_find_redundant_keeps_faster_or_lower_vram_variant():
    faster = mp.find_redundant([profile("slow", speed=3.0, vram_gib=8.0),
                                profile("fast", speed=9.0, vram_gib=8.0)])
    assert [(group["keep"], group["drop"]) for group in faster["candidates"]] == [("fast", ["slow"])]
    lean = mp.find_redundant([profile("big", speed=5.0, vram_gib=12.0),
                              profile("lean", speed=5.0, vram_gib=6.0)])
    assert [(group["keep"], group["drop"]) for group in lean["candidates"]] == [("lean", ["big"])]


def test_find_redundant_never_merges_different_function_or_locked():
    result = mp.find_redundant([
        profile("chat", supports=["llm.chat"], quality=0.8),
        profile("tools", supports=["llm.tools"], quality=0.8),
        profile("chat-locked", supports=["llm.chat"], locked=True, quality=0.8),
    ])
    assert result["identical"] == []
    assert result["candidates"] == []


def test_plan_model_reuse_reuses_smallest_adequate_installed():
    installed = [profile("installed-cheap", quality=0.80, tokens_per_task=100, vram_gib=6.0),
                 profile("installed-better", quality=0.90, tokens_per_task=500, vram_gib=10.0),
                 profile("installed-low", quality=0.50, tokens_per_task=0, vram_gib=2.0)]
    requirements = [{"kind": "llm", "capability": "llm.chat", "complexity": "standard"}]
    snapshot = copy.deepcopy((requirements, installed))
    plan = mp.plan_model_reuse(requirements, installed, hardware())
    assert [entry["model"] for entry in plan["reuse"]] == ["installed-cheap"]
    assert plan["download"] == [] and plan["blocked"] == []
    assert plan["reuse"][0]["requirement"] == requirements[0]
    assert "floor 0.7" in plan["reuse"][0]["reasons"][0]
    assert (requirements, installed) == snapshot


def test_plan_model_reuse_downloads_smallest_adequate_catalog():
    catalog = [profile("big", quality=0.90, vram_gib=12.0, ram_gib=32.0, disk_gib=30.0, params_b=32.0),
               profile("small", quality=0.85, vram_gib=6.0, ram_gib=16.0, disk_gib=8.0, params_b=7.0),
               profile("middle", quality=0.80, vram_gib=8.0, ram_gib=16.0, disk_gib=12.0, params_b=8.0)]
    requirements = [{"kind": "llm", "capability": "llm.chat"}]
    plan = mp.plan_model_reuse(requirements, [], hardware(), {"catalog": catalog})
    assert [entry["model"] for entry in plan["download"]] == ["small"]
    assert plan["reuse"] == [] and plan["blocked"] == []
    from_dict = mp.plan_model_reuse(requirements, {"installed": [], "catalog": catalog}, hardware())
    assert [entry["model"] for entry in from_dict["download"]] == ["small"]


def test_plan_model_reuse_blocks_with_concrete_reasons():
    requirements = [{"kind": "video", "capability": "gen.video", "complexity": "hard"}]
    plan = mp.plan_model_reuse(requirements, [profile("llm-only")], hardware())
    assert plan["reuse"] == [] and plan["download"] == []
    assert len(plan["blocked"]) == 1
    blocked = plan["blocked"][0]
    assert blocked["requirement"] == requirements[0]
    assert blocked["reasons"][0].startswith("installed: ") and "llm-only" in blocked["reasons"][0]
    assert blocked["reasons"][1].startswith("catalog: ") and "no profiles declared" in blocked["reasons"][1]


def test_plan_model_reuse_respects_lock():
    requirements = [{"kind": "llm", "capability": "llm.chat", "complexity": "standard"}]
    installed = [profile("cheap", quality=0.8, tokens_per_task=0),
                 profile("pinned", locked=True, quality=0.8, tokens_per_task=900)]
    assert mp.plan_model_reuse(requirements, installed, hardware())["reuse"][0]["model"] == "cheap"
    locked_plan = mp.plan_model_reuse(requirements, installed, hardware(), {"respect_locks": True})
    assert locked_plan["reuse"][0]["model"] == "pinned"
