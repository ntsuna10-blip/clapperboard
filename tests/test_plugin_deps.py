"""Offline tests for the deterministic plugin dependency planner."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from production import plugin_deps

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64


def manifest(*deps, **overrides):
    document = {"schema": "ls5-plugin/1", "id": "demo.main", "version": "1.0.0", "deps": list(deps)}
    document.update(overrides)
    return document


def context(**overrides):
    base = {
        "platform": {"os": "windows", "arch": "x86_64"},
        "hardware": {"vram_gib": 12, "ram_gib": 64, "disk_free_gib": 100},
        "installed": {},
        "resource_index": [],
        "cache_dir": None,
    }
    base.update(overrides)
    return base


def index(plan):
    return {(step["kind"], step["id"]): step for step in plan["steps"]}


def download(plan, kind, item_id):
    return next(entry for entry in plan["downloads"] if entry["kind"] == kind and entry["id"] == item_id)


def test_every_kind_is_planned_in_deterministic_order():
    plan = plugin_deps.plan_deployment(
        manifest(
            {"kind": "model", "id": "model.flux", "sha256": SHA_A, "size_gib": 12.5,
             "source": {"type": "hf", "ref": "org/flux"}},
            {"kind": "asset", "id": "asset.style", "format": "safetensors", "sha256": SHA_B, "size_gib": 0.5},
            {"kind": "engine", "id": "comfy", "version": ">=0.3"},
            {"kind": "python", "name": "torch", "version": "==2.6.0"},
            {"kind": "plugin", "id": "demo.helper", "version": "==1.2.0"},
            {"kind": "cloud", "provider": "openai", "model": "gpt-5"},
        ),
        context=context(),
    )
    plan = plugin_deps.validate_plan(plan)
    assert plan["ok"] is True
    assert [step["kind"] for step in plan["steps"]] == ["plugin", "python", "engine", "model", "asset", "cloud"]
    steps = index(plan)
    assert steps[("plugin", "demo.helper")]["source"] == "registry"
    assert steps[("engine", "comfy")]["reuse"] is False
    assert steps[("cloud", "openai/gpt-5")]["source"] == "cloud"
    assert [entry["kind"] for entry in plan["downloads"]] == ["plugin", "python", "engine", "model", "asset"]
    assert download(plan, "plugin", "demo.helper")["ref"] == "plugin:demo.helper@==1.2.0"
    assert download(plan, "python", "torch")["ref"] == "pypi:torch==2.6.0"
    assert download(plan, "engine", "comfy")["ref"] == "engine:comfy@>=0.3"
    assert download(plan, "asset", "asset.style")["ref"] == "asset:asset.style.safetensors"
    model = download(plan, "model", "model.flux")
    assert model["source"] == "remote"
    assert model["url"] == "https://huggingface.co/org/flux"
    assert model["sha256"] == SHA_A
    assert plan["totals"] == {
        "download_gib": 13.0,
        "total_gib": 13.0,
        "counts": {"plugin": 1, "python": 1, "engine": 1, "model": 1, "asset": 1, "cloud": 1},
        "reused": 0,
        "downloads": 5,
    }


def test_installed_and_resource_index_items_are_reused(tmp_path):
    resource_path = tmp_path / "models" / "flux.safetensors"
    plan = plugin_deps.plan_deployment(
        manifest(
            {"kind": "plugin", "id": "demo.helper", "version": ">=1.0,<2"},
            {"kind": "model", "id": "model.flux", "sha256": SHA_C, "size_gib": 8.0},
        ),
        context=context(
            installed={"demo.helper": "1.4.0"},
            resource_index=[{"id": "model.flux", "path": str(resource_path), "sha256": SHA_C, "size": 8 * 2 ** 30}],
        ),
    )
    plan = plugin_deps.validate_plan(plan)
    steps = index(plan)
    assert steps[("plugin", "demo.helper")]["reuse"] is True
    assert steps[("plugin", "demo.helper")]["source"] == "local"
    assert steps[("model", "model.flux")]["reuse"] is True
    assert steps[("model", "model.flux")]["path"] == str(resource_path)
    assert plan["downloads"] == []
    assert plan["totals"]["reused"] == 2
    assert plan["totals"]["download_gib"] == 0.0
    assert plan["totals"]["total_gib"] == 8.0

    stale = plugin_deps.plan_deployment(
        manifest({"kind": "plugin", "id": "demo.helper", "version": ">=2"}),
        context=context(installed={"demo.helper": "1.4.0"}),
    )
    assert index(stale)[("plugin", "demo.helper")]["reuse"] is False
    assert download(stale, "plugin", "demo.helper")["source"] == "registry"


def test_remote_item_without_pinned_sha256_is_rejected():
    plan = plugin_deps.plan_deployment(
        manifest({"kind": "model", "id": "model.raw", "size_gib": 20,
                  "source": {"type": "url", "ref": "https://example.test/model.bin"}}),
        context=context(),
    )
    assert plan["ok"] is False
    assert any("sha256" in blocker["reason"] for blocker in plan["blockers"])
    remote = download(plan, "model", "model.raw")
    assert remote["source"] == "remote" and remote["sha256"] is None
    with pytest.raises(plugin_deps.PlanError, match="sha256"):
        plugin_deps.validate_plan(plan)


def test_platform_mismatch_skips_optional_but_blocks_required():
    engine = {"kind": "engine", "id": "engine.ollama", "version": "==0.5.0",
              "platform": {"os": ["linux"], "arch": ["x86_64"]}}
    optional = dict(engine, optional=True)
    plan = plugin_deps.plan_deployment(manifest(optional), context=context())
    assert [entry["id"] for entry in plan["skipped"]] == ["engine.ollama"]
    assert plan["steps"] == [] and plan["downloads"] == []
    assert plan["ok"] is True
    plugin_deps.validate_plan(plan)

    blocked = plugin_deps.plan_deployment(manifest(engine), context=context())
    assert blocked["ok"] is False
    assert blocked["skipped"] == []
    assert any("platform" in blocker["reason"] for blocker in blocked["blockers"])
    with pytest.raises(plugin_deps.PlanError, match="platform"):
        plugin_deps.validate_plan(blocked)


def test_conflicting_duplicates_are_rejected():
    plan = plugin_deps.plan_deployment(
        manifest(
            {"kind": "plugin", "id": "demo.a", "version": "==1.0.0"},
            {"kind": "plugin", "id": "demo.a", "version": ">=2.0.0"},
        ),
        context=context(),
    )
    assert plan["ok"] is False
    assert plan["conflicts"] == [{"kind": "plugin", "id": "demo.a", "reason": "incompatible version specifiers"}]
    assert [step["id"] for step in plan["steps"]] == ["demo.a"]
    with pytest.raises(plugin_deps.PlanError, match="conflict"):
        plugin_deps.validate_plan(plan)

    digest = plugin_deps.plan_deployment(
        manifest(
            {"kind": "model", "id": "model.m", "sha256": SHA_A, "size_gib": 1},
            {"kind": "model", "id": "model.m", "sha256": SHA_B, "size_gib": 1},
        ),
        context=context(),
    )
    assert digest["conflicts"][0]["reason"] == "sha256 mismatch"


def test_requires_edges_are_ordered_and_cycles_are_blocked():
    ordered = plugin_deps.plan_deployment(
        manifest(
            {"kind": "plugin", "id": "demo.a", "requires": ["model.base"]},
            {"kind": "model", "id": "model.base", "sha256": SHA_A, "size_gib": 2},
        ),
        context=context(),
    )
    plugin_deps.validate_plan(ordered)
    ids = [step["id"] for step in ordered["steps"]]
    assert ids.index("model.base") < ids.index("demo.a")

    cycle = plugin_deps.plan_deployment(
        manifest(
            {"kind": "plugin", "id": "demo.a", "requires": ["demo.b"]},
            {"kind": "plugin", "id": "demo.b", "requires": ["demo.a"]},
        ),
        context=context(),
    )
    assert cycle["ok"] is False
    assert cycle["steps"] == [] and cycle["downloads"] == []
    assert any("cycle" in blocker["reason"] for blocker in cycle["blockers"])
    with pytest.raises(plugin_deps.PlanError, match="cycle"):
        plugin_deps.validate_plan(cycle)


def test_disk_budget_is_enforced():
    plan = plugin_deps.plan_deployment(
        manifest({"kind": "model", "id": "model.big", "sha256": SHA_A, "size_gib": 30,
                  "source": {"type": "hf", "ref": "org/big"}}),
        context=context(hardware={"vram_gib": 12, "ram_gib": 64, "disk_free_gib": 5}),
    )
    assert plan["totals"]["download_gib"] == pytest.approx(30.0)
    assert plan["ok"] is True
    with pytest.raises(plugin_deps.PlanError, match="disk"):
        plugin_deps.validate_plan(plan)


def test_local_plugin_cache_avoids_the_remote(tmp_path):
    cache = tmp_path / "plugin-cache"
    cache.mkdir()
    cached = cache / f"{SHA_A}.zip"
    cached.write_bytes(b"zip")
    plan = plugin_deps.plan_deployment(
        manifest({"kind": "model", "id": "model.cached", "sha256": SHA_A, "size_gib": 1,
                  "source": {"type": "hf", "ref": "org/cached"}}),
        context=context(cache_dir=cache),
    )
    entry = download(plan, "model", "model.cached")
    assert entry["source"] == "cache" and entry["cache"] == str(cached)
    assert entry["url"] is None
    assert index(plan)[("model", "model.cached")]["source"] == "cache"
    assert plan["ok"] is True
    plugin_deps.validate_plan(plan)


def test_backward_compatible_string_and_id_deps_are_plugin_deps():
    plan = plugin_deps.plan_deployment(
        manifest("demo.dep", {"id": "demo.other"}),
        context=context(installed={"demo.dep": "1.0.0"}),
    )
    plugin_deps.validate_plan(plan)
    steps = index(plan)
    assert steps[("plugin", "demo.dep")]["reuse"] is True
    assert steps[("plugin", "demo.other")]["source"] == "registry"
    assert download(plan, "plugin", "demo.other")["ref"] == "plugin:demo.other@*"
    assert plan["totals"]["counts"]["plugin"] == 2


def test_plan_is_deterministic_and_pure():
    document = manifest({"kind": "model", "id": "model.z", "sha256": SHA_A, "size_gib": 3})
    first = plugin_deps.plan_deployment(copy.deepcopy(document), context=context())
    second = plugin_deps.plan_deployment(copy.deepcopy(document), context=context())
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert plugin_deps.validate_plan(copy.deepcopy(first))["schema"] == "ls5-plugin-deps/1"


def test_invalid_manifests_are_rejected_locally():
    cases = [
        ({"deps": {"id": "demo.a"}}, "deps"),
        (manifest({"kind": "unknown", "id": "demo.a"}), "kind"),
        (manifest({"kind": "model", "id": "model.m", "sha256": "nothex"}), "sha256"),
        (manifest({"kind": "plugin", "id": "demo.a", "version": "not a version"}), "specifier"),
        (manifest({"kind": "python"}), "python"),
        (manifest({"kind": "cloud"}), "provider"),
        (manifest({"kind": "model", "id": "model.m", "source": {"type": "ftp", "ref": "x"}}), "source"),
        (manifest({"kind": "engine", "id": "engine.e", "platform": "windows"}), "platform"),
    ]
    for raw, match in cases:
        raw.setdefault("id", "demo.main")
        raw.setdefault("version", "1.0.0")
        with pytest.raises(plugin_deps.PlanError, match=match):
            plugin_deps.plan_deployment(raw, context=context())


def test_validate_plan_rejects_crafted_conflicts():
    plan = plugin_deps.plan_deployment(manifest(), context=context())
    crafted = copy.deepcopy(plan)
    crafted["downloads"] = [
        {"kind": "model", "id": "model.dup", "source": "cache", "sha256": SHA_A, "size_gib": 1},
        {"kind": "model", "id": "model.dup", "source": "cache", "sha256": SHA_B, "size_gib": 1},
    ]
    with pytest.raises(plugin_deps.PlanError, match="duplicate"):
        plugin_deps.validate_plan(crafted)
    crafted["downloads"] = [{"kind": "model", "id": "model.raw", "source": "remote", "sha256": None, "size_gib": 1}]
    with pytest.raises(plugin_deps.PlanError, match="sha256"):
        plugin_deps.validate_plan(crafted)


def test_missing_requirement_target_is_reported():
    plan = plugin_deps.plan_deployment(
        manifest({"kind": "plugin", "id": "demo.a", "requires": ["demo.missing"]}),
        context=context(),
    )
    assert plan["ok"] is False
    assert any("unknown requirement" in blocker["reason"] for blocker in plan["blockers"])
    with pytest.raises(plugin_deps.PlanError, match="unknown requirement"):
        plugin_deps.validate_plan(plan)
