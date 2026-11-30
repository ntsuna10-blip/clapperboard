"""Offline tests for deterministic plugin recommendations (production/plugin_recommend.py)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from production import capability_catalog
from production import plugin_recommend as pr

DATA_PATH = Path(pr.__file__).with_name("plugin_recommendations.json")


def entry(plugin, provides=(), **overrides):
    record = {"plugin": plugin, "provides": list(provides), "license": "MIT", "version": "1.0.0", "size_gib": 1.0, "compatible": True, "quality": 0.9}
    record.update(overrides)
    return record


def bundle(identifier, plugins=(), missing=(), mode="local", uses=()):
    capabilities = sorted({*[capability for _plugin, caps in plugins for capability in caps], *missing, *uses})
    return {"id": identifier, "label": {"en": identifier, "zh-Hant": identifier}, "mode": mode,
            "plugins": [{"plugin": plugin, "provides": sorted(caps)} for plugin, caps in plugins]
                       + [{"capability": capability, "missing": True} for capability in missing],
            "uses_capabilities": capabilities, "notes": "test bundle"}


def document(*bundles):
    return {"schema": pr.SCHEMA, "version": "test-1", "bundles": list(bundles)}


def intent(**overrides):
    value = {"mode": "local", "needs": [], "quality": "standard", "assistant": False, "extra": []}
    value.update(overrides)
    return value


def recommend(request=None, **overrides):
    parameters = {"bundles": document(bundle("pick", [("demo.p", ["demo.cap"])])),
                  "index_entries": [entry("demo.p", ["demo.cap"])]}
    parameters.update(overrides)
    return pr.recommend(request or intent(needs=["pick"]), **parameters)


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_default_bundle_data_is_versioned_and_complete():
    text = DATA_PATH.read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 120
    raw = json.loads(text)
    loaded = pr.load_bundles()
    assert loaded["schema"] == pr.SCHEMA and loaded["version"] == raw["version"]
    identifiers = [row["id"] for row in loaded["bundles"]]
    # P1 removed the retired local-assistant/llama.cpp bundle; the remaining 13 are current.
    assert len(identifiers) == 13 and identifiers == sorted(set(identifiers))
    assert "local-assistant" not in identifiers
    for row in loaded["bundles"]:
        assert row["mode"] in pr.MODES and row["label"]["en"] and row["label"]["zh-Hant"] and row["notes"] and row["uses_capabilities"]


def test_bundle_capability_ids_are_well_formed():
    entries = capability_catalog.catalog()
    catalog_ids = {row["id"] for row in entries} | set(capability_catalog.CAPABILITY_ALIASES)
    retired_ids = {row["id"] for row in entries
                   if row["status"] in capability_catalog.RETIRED_STATUSES}
    for row in pr.load_bundles()["bundles"]:
        used = set(row["uses_capabilities"])
        assert all(pr.CAPABILITY.match(capability) for capability in used)
        assert all(capability in catalog_ids for capability in used), row["id"]
        for plugin in row["plugins"]:
            assert pr.PLUGIN_ID.match(plugin["plugin"])
            assert set(plugin["provides"]) <= used
            assert capability_catalog.plugin_retirement_reason(plugin["plugin"]) is None
            assert not (set(plugin["provides"]) & retired_ids), (row["id"], plugin["plugin"])
        assert all(capability in catalog_ids for capability in row["missing"])
        assert not (used & retired_ids), row["id"]
        assert not ({capability_catalog.canonical_id(capability) for capability in used} & retired_ids)


def test_bundle_documents_are_validated(tmp_path):
    base = bundle("pick", [("demo.p", ["demo.cap"])])
    good = document(base)
    assert pr.load_bundles(write_json(tmp_path / "good.json", good))["bundles"][0]["id"] == "pick"
    bad_documents = {
        "schema": {**good, "schema": "wrong"},
        "version": {key: value for key, value in good.items() if key != "version"},
        "empty": {**good, "bundles": []},
        "duplicate": document(base, base),
        "bad-id": document(bundle("Pick", [("demo.p", ["demo.cap"])])),
        "bad-label": document({**base, "label": {"en": "pick"}}),
        "bad-mode": document({**base, "mode": "offline"}),
        "bad-missing": document({**base, "plugins": [{"capability": "demo.other", "missing": True}]}),
        "bad-provides": document({**base, "plugins": [{"plugin": "demo.p", "provides": ["demo extra"]}]}),
    }
    for name, value in bad_documents.items():
        with pytest.raises(pr.RecommendError):
            pr.load_bundles(write_json(tmp_path / f"{name}.json", value))
    with pytest.raises(pr.RecommendError):
        pr.load_bundles(tmp_path / "absent.json")


def test_installed_plugin_is_reused_without_download():
    result = recommend(installed={"demo.p": {"version": "2.0.0", "capabilities": ["demo.cap"]}},
                       index_entries=[entry("demo.p", ["demo.cap"], size_gib=2.5)])
    item = result["items"][0]
    assert item["status"] == "installed" and item["reuse"] is True and item["download_gib"] == 0.0
    assert pr.REUSE in item["reasons"]
    assert result["totals"] == {"download_gib": 0.0, "items": 1}


def test_installed_reuse_is_preferred_before_new_plugins():
    bundles = document(bundle("both", [("demo.new", ["demo.a", "demo.b"])]))
    result = pr.recommend(intent(needs=["both"]), bundles=bundles,
                          installed={"demo.old": {"version": "1.0.0", "capabilities": ["demo.a"]}},
                          index_entries=[entry("demo.new", ["demo.a", "demo.b"])])
    assert [item["plugin"] for item in result["items"]] == ["demo.new", "demo.old"]
    old = next(item for item in result["items"] if item["plugin"] == "demo.old")
    assert old["reuse"] is True and old["status"] == "installed" and pr.REUSE in old["reasons"]
    assert result["totals"]["download_gib"] == 1.0


def test_local_mode_excludes_cloud_required_plugin():
    parameters = {"bundles": document(bundle("cloudy", [("demo.cloud", ["cloud.media"])])),
                  "index_entries": [entry("demo.cloud", ["cloud.media"], cloud=True, provider="gemini")]}
    local = pr.recommend(intent(needs=["cloudy"]), **parameters)
    assert local["items"] == [] and local["excluded"] == [{"plugin": "demo.cloud", "reasons": [pr.CLOUD]}]
    assert local["gaps"] == [{"capability": "cloud.media", "reason": "all candidate plugins excluded", "bundles": ["cloudy"]}]
    cloud = pr.recommend(intent(mode="cloud", needs=["cloudy"]), **parameters)
    assert cloud["items"][0]["status"] == "install" and pr.CLOUD in cloud["items"][0]["warnings"]
    authorized = pr.recommend(intent(mode="cloud", needs=["cloudy"]), **parameters,
                              providers={"providers": {"gemini": {"enabled": True, "key_configured": True}}})
    assert pr.CLOUD not in authorized["items"][0]["warnings"]


def test_hardware_filter_uses_vram_requirement():
    bundles = document(bundle("gpu", [("demo.gpu", ["demo.gpu.cap"])]))
    entries = [entry("demo.gpu", ["demo.gpu.cap"], requires={"vram_gib": 8})]
    low = pr.recommend(intent(needs=["gpu"]), bundles=bundles, index_entries=entries, hardware={"vram_gib": 6.0})
    assert low["items"] == [] and low["excluded"] == [
        {"plugin": "demo.gpu", "reasons": ["hardware requirement not met (needs 8 GiB VRAM)"]}]
    high = pr.recommend(intent(needs=["gpu"]), bundles=bundles, index_entries=entries, hardware={"vram_gib": 12.0})
    assert high["items"][0]["hardware_ok"] is True
    unknown = pr.recommend(intent(needs=["gpu"]), bundles=bundles, index_entries=entries)
    assert unknown["items"][0]["hardware_ok"] is None and any("not verified" in warning for warning in unknown["items"][0]["warnings"])
    catalog = [{"id": "demo.gpu.cap", "hardware": {"vram_gib": 8}, "install": {"size_gib": 4.0}}]
    fallback = pr.recommend(intent(needs=["gpu"]), bundles=bundles,
                            index_entries=[entry("demo.gpu", ["demo.gpu.cap"], size_gib=None)],
                            catalog=catalog, hardware={"vram_gib": 6.0})
    assert fallback["excluded"][0]["reasons"] == ["hardware requirement not met (needs 8 GiB VRAM)"]
    enriched = pr.recommend(intent(needs=["gpu"]), bundles=bundles,
                            index_entries=[entry("demo.gpu", ["demo.gpu.cap"], size_gib=None)],
                            catalog=catalog, hardware={"vram_gib": 12.0})
    assert enriched["items"][0]["download_gib"] == 4.0


def test_license_source_and_quality_exclusions():
    bundles = document(bundle("pick", [("demo.p", ["demo.cap"])]))
    denied = pr.recommend(intent(needs=["pick"]), bundles=bundles,
                          index_entries=[entry("demo.p", ["demo.cap"], license="AGPL-3.0-only")])
    assert denied["excluded"] == [{"plugin": "demo.p", "reasons": [pr.LICENSE]}]
    allowed = pr.recommend(intent(needs=["pick"]), bundles=bundles, policy={"license_allowlist": ["AGPL-3.0-only"]},
                           index_entries=[entry("demo.p", ["demo.cap"], license="AGPL-3.0-only")])
    assert allowed["items"][0]["plugin"] == "demo.p"
    source = pr.recommend(intent(needs=["pick"]), bundles=bundles,
                          index_entries=[entry("demo.p", ["demo.cap"], source={"kind": "random"})])
    assert source["excluded"] == [{"plugin": "demo.p", "reasons": [pr.SOURCE]}]
    low = pr.recommend(intent(needs=["pick"]), bundles=bundles,
                       index_entries=[entry("demo.p", ["demo.cap"], quality=0.5)])
    assert low["excluded"] == [{"plugin": "demo.p", "reasons": ["quality below requested floor"]}]


def test_missing_evidence_is_marked_unknown_with_warning():
    result = recommend(index_entries=[entry("demo.p", ["demo.cap"], compatible=None, quality=None)])
    item = result["items"][0]
    assert item["status"] == "unknown" and pr.NO_COMPAT in item["warnings"] and pr.NO_QUALITY in item["warnings"]
    assert result["excluded"] == [] and result["gaps"] == []
    no_license = recommend(index_entries=[entry("demo.p", ["demo.cap"], license=None)])
    assert no_license["items"][0]["status"] == "unknown" and pr.NO_LICENSE in no_license["items"][0]["warnings"]


def test_minimal_set_cover_and_no_duplicate_same_tier_plugins():
    bundles = document(bundle("cover", [("demo.one", ["demo.a"]), ("demo.two", ["demo.b"]),
                                        ("demo.both", ["demo.a", "demo.b"]), ("demo.twin", ["demo.a", "demo.b"])]))
    entries = [entry("demo.one", ["demo.a"]), entry("demo.two", ["demo.b"]),
               entry("demo.both", ["demo.a", "demo.b"], size_gib=3.0),
               entry("demo.twin", ["demo.a", "demo.b"], size_gib=1.0)]
    result = pr.recommend(intent(needs=["cover"]), bundles=bundles, index_entries=entries)
    assert [item["plugin"] for item in result["items"]] == ["demo.both"]
    assert result["items"][0]["reasons"] == ["provides required capability demo.a", "provides required capability demo.b", "required by selected bundle cover", pr.DOWNLOADS]
    assert result["totals"]["download_gib"] == 3.0


def test_index_entries_merge_versions_and_sizes():
    result = recommend(index_entries=[entry("demo.p", ["demo.cap"], version="1.0.0", size_gib=2.0),
                                      entry("demo.p", ["demo.extra"], version="1.4.0", size_gib=3.5)])
    item = result["items"][0]
    assert item["version"] == "1.4.0" and item["provides"] == ["demo.cap", "demo.extra"] and item["download_gib"] == 3.5


def test_gap_reporting_for_missing_and_unknown_capabilities():
    bundles = document(bundle("needs", [("demo.p", ["demo.cap"])], missing=["demo.future"]))
    entries = [entry("demo.p", ["demo.cap"])]
    result = pr.recommend(intent(needs=["needs"]), bundles=bundles, index_entries=entries)
    assert result["gaps"] == [{"capability": "demo.future", "reason": "no plugin provides the capability", "bundles": ["needs"]}]
    direct = pr.recommend(intent(needs=[], extra=["demo.unknown"]), bundles=bundles)
    assert direct["gaps"] == [{"capability": "demo.unknown", "reason": "no plugin provides the capability", "bundles": []}]
    catalogued = pr.recommend(intent(needs=["needs"]), bundles=bundles, index_entries=entries,
                              catalog=[{"id": "demo.future"}])
    assert catalogued["gaps"][0]["reason"] == "catalog capability has no installable plugin"


def test_totals_and_estimate_count_only_new_downloads():
    bundles = document(bundle("mix", [("demo.old", ["demo.a"]), ("demo.new", ["demo.b"]), ("demo.other", ["demo.c"])]))
    entries = [entry("demo.old", ["demo.a"], size_gib=5.0), entry("demo.new", ["demo.b"], size_gib=2.0),
               entry("demo.other", ["demo.c"], size_gib=1.5)]
    result = pr.recommend(intent(needs=["mix"]), bundles=bundles, index_entries=entries,
                          installed={"demo.old": {"version": "1.0.0", "capabilities": ["demo.a"]}})
    assert result["totals"] == {"download_gib": 3.5, "items": 3}
    assert pr.estimate_download_gib(result["items"], entries) == 3.5
    reused = [{"plugin": "demo.old", "reuse": True, "status": "installed"}]
    assert pr.estimate_download_gib(reused, entries) == 0.0


def test_deploy_status_for_plugins_with_dependencies():
    result = recommend(index_entries=[entry("demo.p", ["demo.cap"], deps=["demo.engine"])])
    assert result["items"][0]["status"] == "deploy"


def test_retired_plugins_and_capabilities_are_never_recommended():
    retired_bundle = document(bundle("retired", [("engine.comfyui", ["engine.comfyui"])]))
    result = pr.recommend(intent(needs=["retired"]), bundles=retired_bundle,
                          index_entries=[entry("engine.comfyui", ["engine.comfyui"])])
    assert result["items"] == []
    assert any("已退役" in reason for reason in result["excluded"][0]["reasons"])
    # A dependency on a retired plugin is refused the same way.
    deps = pr.recommend(
        intent(needs=["pick"]),
        bundles=document(bundle("pick", [("demo.p", ["demo.cap"])])),
        index_entries=[entry("demo.p", ["demo.cap"], deps=["assistant.llama-cpp"])])
    assert deps["items"] == []
    assert any("llama-cpp" in reason for reason in deps["excluded"][0]["reasons"])
    # A retired direct capability produces a retirement gap, not a silently empty result.
    direct = pr.recommend(intent(extra=["cloud.voai_tts"]),
                          bundles=document(bundle("pick", [("demo.p", ["demo.cap"])])))
    assert direct["gaps"] and "已退役" in direct["gaps"][0]["reason"]


def test_deterministic_repeat_runs_and_output_shape():
    parameters = {"bundles": document(bundle("pick", [("demo.b", ["demo.cap"]), ("demo.a", ["demo.alt"])])),
                  "installed": {"demo.b": {"version": "1.0.0", "capabilities": ["demo.cap"]}},
                  "index_entries": [entry("demo.a", ["demo.alt"], cloud=True)]}
    first = pr.recommend(intent(needs=["pick"], extra=["demo.missing"]), **parameters)
    second = pr.recommend(intent(needs=["pick"], extra=["demo.missing"]), **parameters)
    assert first == second
    assert set(first) == {"bundles", "items", "gaps", "totals", "excluded"}
    assert set(first["totals"]) == {"download_gib", "items"}


def test_assistant_flag_selects_assistant_bundles():
    # The retired local llama.cpp assistant bundle is gone: the flag reports a retirement gap
    # instead of recommending a forbidden engine.
    local = pr.recommend(intent(assistant=True))
    assert local["bundles"] == []
    assert [gap["capability"] for gap in local["gaps"]] == ["assistant.local_llm"]
    assert "已退役" in local["gaps"][0]["reason"]
    cloud = pr.recommend(intent(mode="cloud", assistant=True))
    assert cloud["bundles"] == ["cloud-assistant"]
    assert [gap["capability"] for gap in cloud["gaps"]] == ["agent.gemini_cli"]


def test_paid_api_warning_respects_policy():
    bundles = document(bundle("cloudy", [("demo.cloud", ["cloud.media"])]))
    entries = [entry("demo.cloud", ["cloud.media"], cloud=True, provider="gemini", paid_api=True)]
    result = pr.recommend(intent(mode="cloud", needs=["cloudy"]), bundles=bundles, index_entries=entries)
    assert pr.CLOUD in result["items"][0]["warnings"] and pr.PAID in result["items"][0]["warnings"]
    authorized = pr.recommend(intent(mode="cloud", needs=["cloudy"]), bundles=bundles, index_entries=entries,
                              providers={"gemini": {"enabled": True, "key_configured": True}},
                              policy={"paid_api_authorized": True})
    assert authorized["items"][0]["warnings"] == []


def test_invalid_intent_and_unknown_needs_are_rejected():
    for request in ({"mode": "offline", "needs": []}, {"mode": "local", "needs": ["demo.cap"], "assistant": "yes"}):
        with pytest.raises(pr.RecommendError):
            pr.recommend(request)
    for request in (intent(needs=["Unknown Bundle"]), intent(needs=["demo.unknown"], extra=["Bad Cap"])):
        with pytest.raises(pr.RecommendError):
            pr.recommend(request)
