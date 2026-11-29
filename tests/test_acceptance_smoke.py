"""Tests for the 100-round Studio UI smoke acceptance harness contract."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import acceptance_smoke as harness  # noqa: E402

SCENARIOS = TOOLS / "acceptance_smoke_scenarios.json"


def load_payload() -> dict:
    return json.loads(SCENARIOS.read_text(encoding="utf-8"))


def test_scenario_file_is_valid_100_round_contract():
    scenarios = harness.load_scenarios(SCENARIOS)
    assert len(scenarios) == 100
    counts = {}
    for scenario in scenarios:
        counts[scenario.category] = counts.get(scenario.category, 0) + 1
    assert counts == harness.CATEGORY_COUNTS


def test_scenario_ids_and_actions_are_distinct():
    payload = load_payload()
    rows = payload["scenarios"]
    ids = [row["id"] for row in rows]
    actions = [row["action"].strip() for row in rows]
    assert len(set(ids)) == 100
    assert len(set(actions)) == 100


def test_every_scenario_has_a_registered_flow_and_real_action_text():
    scenarios = harness.load_scenarios(SCENARIOS)
    for scenario in scenarios:
        assert scenario.flow in harness.FLOWS, scenario.id
        assert len(scenario.action.strip()) >= 10, scenario.id
        assert len(scenario.expected.strip()) >= 10, scenario.id
        assert len(scenario.title.strip()) >= 4, scenario.id


def test_anti_slop_matrix_covers_80_items_without_overlap():
    payload = load_payload()
    scope = payload["anti_slop_out_of_scope"]
    covered = set()
    for row in payload["scenarios"]:
        assert row["anti_slop_ids"], row["id"]
        for item in row["anti_slop_ids"]:
            assert 1 <= item <= 80
            covered.add(item)
    declared = {int(key) for key in scope}
    assert covered | declared == set(range(1, 81))
    assert not covered & declared
    for key, reason in scope.items():
        assert 1 <= int(key) <= 80
        assert len(reason.strip()) >= 8


def test_category_minimum_shapes_are_met():
    payload = load_payload()
    counts = {}
    for row in payload["scenarios"]:
        counts[row["category"]] = counts.get(row["category"], 0) + 1
    assert counts["install-first-launch"] == 10
    assert counts["locales-settings"] == 10
    assert counts["hardware-recommendation"] == 10
    assert counts["plugin-lifecycle"] == 10
    assert counts["model-lora-node-prompt-workflow"] == 10
    assert counts["manual-production"] == 10
    assert counts["autonomous-jobs"] == 15
    assert counts["crash-recovery"] == 15
    assert counts["update-uninstall"] == 5
    assert counts["license-privacy"] == 5
    assert sum(counts.values()) == 100


def _tmpdir():
    return Path(tempfile.mkdtemp(prefix="harness-test-"))


def test_load_scenarios_rejects_wrong_round_count():
    tmp_path = _tmpdir()
    payload = load_payload()
    payload["scenarios"] = payload["scenarios"][:99]
    path = tmp_path / "short.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="expected 100 rounds"):
        harness.load_scenarios(path)


def test_load_scenarios_rejects_duplicate_ids():
    tmp_path = _tmpdir()
    payload = load_payload()
    payload["scenarios"][1]["id"] = payload["scenarios"][0]["id"]
    path = tmp_path / "dup.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        harness.load_scenarios(path)


def test_load_scenarios_rejects_duplicate_actions():
    tmp_path = _tmpdir()
    payload = load_payload()
    payload["scenarios"][1]["action"] = payload["scenarios"][0]["action"]
    path = tmp_path / "dupaction.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="distinct"):
        harness.load_scenarios(path)


def test_load_scenarios_rejects_uncovered_anti_slop_item():
    tmp_path = _tmpdir()
    payload = load_payload()
    scope = dict(payload["anti_slop_out_of_scope"])
    scope.pop("56")
    payload["anti_slop_out_of_scope"] = scope
    path = tmp_path / "uncovered.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="neither covered nor declared"):
        harness.load_scenarios(path)


def test_load_scenarios_rejects_out_of_range_anti_slop_id():
    tmp_path = _tmpdir()
    payload = load_payload()
    payload["scenarios"][0]["anti_slop_ids"] = [1, 2, 81]
    path = tmp_path / "range.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="out of range"):
        harness.load_scenarios(path)


def test_loopback_and_ui_request_classification():
    assert harness.is_loopback("http://127.0.0.1:18661/api/about")
    assert harness.is_loopback("http://localhost:18661/")
    assert harness.is_loopback("blob:http://127.0.0.1:18661/3f2a-uuid")
    assert harness.is_loopback("data:image/png;base64,AAAA")
    assert not harness.is_loopback("https://api.openai.com/v1/models")
    assert harness.is_ui_request("http://127.0.0.1:18661/api/plugins", "http://127.0.0.1:18661")
    assert not harness.is_ui_request("http://127.0.0.1:18661/web/app.js", "http://127.0.0.1:18661")
    assert harness.url_path("http://127.0.0.1:18661/api/onboarding?x=1") == "/api/onboarding"


def test_static_css_audit_detects_duplicate_rule_bodies():
    tmp_path = _tmpdir()
    (tmp_path / "a.css").write_text(
        ".x{color:red;padding:4px}\n.y{padding:4px}\n.x .z{color:red}\n", encoding="utf-8")
    audit = harness.audit_static_assets(tmp_path)
    assert audit["css_files"] == 1
    assert audit["selectors"] == 3
    assert audit["duplicate_rule_bodies"] == 0
    (tmp_path / "b.css").write_text(".b{color:red;padding:4px}\n", encoding="utf-8")
    audit = harness.audit_static_assets(tmp_path)
    assert audit["css_files"] == 2
    assert audit["duplicate_rule_bodies"] == 1


def test_marketing_and_jargon_scans_flag_real_hits():
    assert "無縫" in harness.marketing_hits("無縫整合你的流程")
    assert harness.marketing_hits("這是一段正常描述") == []
    assert "timeout_s" in harness.jargon_hits("請設定 timeout_s")
    assert harness.jargon_hits("請設定逾時秒數") == []


def test_ctx_helper_signatures_match_flow_call_sites():
    ctx = object.__new__(harness.Ctx)
    ctx.checks = []
    # 4th positional detail argument used by the g_auto_validation flow
    assert ctx.expect_in("標題", "請填寫標題", "error names the missing title", "detail")
    assert ctx.expect_not_in("失敗", "成功", "no failure word", "detail")
    assert hasattr(ctx, "expect_no_fake_success")
    assert harness.ROUND_BUDGET_S > 0
    # The reveal helper must open collapsed details, including nested ones.
    assert "DETAILS" in harness.REVEAL_JS and "querySelectorAll" in harness.REVEAL_JS
    assert "index" in harness.Ctx.select.__code__.co_varnames


def test_expect_no_fake_success_flags_failure_text_with_success_status():
    ctx = object.__new__(harness.Ctx)
    ctx.checks = []
    assert ctx.expect_no_fake_success(200, "已安裝插件 v1.0.0")
    assert not ctx.expect_no_fake_success(200, "安裝失敗，請稍後再試")
    assert ctx.expect_no_fake_success(500, "安裝失敗")


def test_report_help_is_installable_without_playwright_import():
    # importing the harness must not require Playwright at module import time
    assert "playwright" not in {name.split(".")[0] for name in sys.modules}
    assert callable(harness.main)


# --------------------------------------------------------------------------- #
# G05/G06 hang regression: bounded waiting, no Playwright response-body reads,
# hard per-round watchdog, product-vs-harness classification.
# --------------------------------------------------------------------------- #
import argparse
import inspect
import time

import acceptance_smoke


def _args(**overrides):
    values = {
        "scenarios": str(SCENARIOS),
        "install_root": str(TOOLS.parent / "nonexistent-install"),
        "evidence": str(_tmpdir()),
        "results": str(_tmpdir() / "results.json"),
        "report": str(_tmpdir() / "report.md"),
        "port": 18699,
        "only": "",
        "round_timeout": 0.0,
        "no_round_isolation": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class _FakePage:
    """Minimal stand-in for a Playwright page used by Ctx.wait_response."""

    def __init__(self, log):
        self.log = log
        self.waits = 0

    def evaluate(self, _script, _arg=None):
        return [dict(entry) for entry in self.log]

    def wait_for_timeout(self, _ms):
        self.waits += 1
        time.sleep(0.005)


def _faithful_ctx(log=None):
    ctx = object.__new__(harness.Ctx)
    ctx.page = _FakePage(log if log is not None else [])
    ctx.checks = []
    ctx.observed = []
    ctx.artifacts = {}
    ctx.last_api_entry = None
    ctx.started = time.monotonic()
    return ctx


def _used_names(function) -> set:
    """Every attribute/method name the function really uses (docstrings ignored)."""
    import ast
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def _body_reading_calls(function) -> set:
    """Response-body / blocking-expectation calls are the G05/G06 deadlock source."""
    forbidden = {"expect_response", "expect_request", "body", "json", "all_headers",
                 "post_data", "finished"}
    return _used_names(function) & forbidden


def test_wait_response_never_reads_playwright_response_bodies():
    assert _body_reading_calls(harness.Ctx.wait_response) == set()
    assert _body_reading_calls(harness.save_snapshot) == set()
    assert _body_reading_calls(harness.confirm_recommendation) == set()
    assert "wait_response" in inspect.getsource(harness.save_snapshot)
    # the observer is a page-side fetch wrapper that clone-reads the body
    assert "response.clone()" in harness.API_LOG_FN_JS
    assert "window.fetch" in harness.API_LOG_FN_JS
    assert "__ls5ApiLog" in harness.API_LOG_READ_JS


def test_wait_response_reads_in_page_log_and_prefers_the_write():
    ctx = _faithful_ctx()
    ctx.page.log.append({"url": "/api/auto-production/jobs", "method": "GET", "status": 200,
                         "text": '{"jobs": []}', "done": 1})

    def action():
        ctx.page.log.append({"url": "/api/auto-production/jobs", "method": "POST",
                             "status": 200, "body": '{"title": "x"}',
                             "text": '{"job_id": "abc", "title": "x"}', "done": 2})

    status, payload = ctx.wait_response("/api/auto-production/jobs", action, timeout=2000)
    assert status == 200
    assert payload == {"job_id": "abc", "title": "x"}
    assert ctx.last_api_entry["method"] == "POST"
    assert ctx.last_api_entry["body"] == '{"title": "x"}'
    assert ctx.artifacts["ui_payloads"]["/api/auto-production/jobs"] == payload


def test_wait_response_honours_method_filter_and_ignores_older_calls():
    ctx = _faithful_ctx()
    ctx.page.log.append({"url": "/api/operations/old", "method": "POST", "status": 200,
                         "text": '{"operation_id": "old"}', "done": 1})

    def action():
        ctx.page.log.append({"url": "/api/operations", "method": "GET", "status": 200,
                             "text": '{"operations": []}', "done": 2})
        ctx.page.log.append({"url": "/api/operations", "method": "POST", "status": 200,
                             "text": '{"operation_id": "new"}', "done": 3})

    status, payload = ctx.wait_response("/api/operations", action, timeout=2000, method="POST")
    assert status == 200 and payload == {"operation_id": "new"}
    # the pre-action call is not returned
    assert payload["operation_id"] != "old"


def test_wait_response_is_bounded_when_the_ui_request_never_happens():
    ctx = _faithful_ctx()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        ctx.wait_response("/api/does-not-exist", lambda: None, timeout=300)
    assert time.monotonic() - started < 5.0


def test_classify_origin_separates_harness_from_product_and_environment():
    assert harness.classify_origin({"status": "PASS"}) == "product"
    watch = {"status": "BLOCKED", "blocked_reason":
             "hard per-round watchdog: no verdict after 180s, the harness worker was killed"}
    assert harness.classify_origin(watch) == "harness"
    assert harness.classify_origin({"status": "BLOCKED", "harness_isolation": True,
                                    "blocked_reason": "harness worker exited without a round result"}) == "harness"
    assert harness.classify_origin({"status": "BLOCKED",
                                    "blocked_reason": "could not create an auto-production job"}) == "environment"
    harness_fail = {"status": "FAIL", "harness_exception": True,
                    "checks": [{"ok": False, "label": "harness exception", "detail": "x"}]}
    assert harness.classify_origin(harness_fail) == "harness"
    product_fail = {"status": "FAIL",
                    "checks": [{"ok": False, "label": "job list renders the paused state",
                                "detail": "missing"}]}
    assert harness.classify_origin(product_fail) == "product"


def test_isolated_round_has_a_hard_budget_and_is_marked_blocked():
    runner = harness.Runner(_args(round_timeout=2.0))
    runner.ensure_server = lambda: None
    runner.server = type("FakeServer", (), {"stop": lambda self: None, "port": 18699,
                                            "origin": "http://127.0.0.1:18699"})()
    runner.worker_command = lambda scenario: [sys.executable, "-c",
                                              "import time; time.sleep(60)"]
    scenario = runner.scenarios[0]
    started = time.monotonic()
    result = runner.run_one_isolated(scenario)
    elapsed = time.monotonic() - started
    assert result["status"] == "BLOCKED"
    assert "watchdog" in result["blocked_reason"]
    assert result["origin"] == "harness"
    assert harness.classify_origin(result) == "harness"
    assert elapsed < 30, elapsed


def test_worker_command_runs_one_round_of_this_harness():
    runner = harness.Runner(_args())
    scenario = runner.scenarios[0]
    command = runner.worker_command(scenario)
    assert command[0] == sys.executable
    assert command[1].endswith("acceptance_smoke.py")
    assert "worker" in command and "--id" in command
    assert scenario.id in command
    assert "--round-timeout" in command
    # The isolated worker must run the same candidate and install root as its parent.
    assert "--candidate-zip" in command and "--install-root" in command
    assert command[command.index("--install-root") + 1] == str(runner.install_root)


def test_results_payload_records_isolation_and_hard_budget():
    results_path = _tmpdir() / "results.json"
    runner = harness.Runner(_args(results=str(results_path), round_timeout=77.0))
    runner.results = {"A01": {"id": "A01", "status": "PASS"}}
    runner.save_results()
    payload = json.loads(results_path.read_text(encoding="utf-8"))
    assert payload["round_isolation"] is True
    assert payload["round_hard_timeout_s"] == 77.0
    assert payload["round_budget_s"] == harness.ROUND_BUDGET_S
    assert payload["rounds"]["A01"]["status"] == "PASS"


def test_worker_mode_does_not_overwrite_the_shared_results_file():
    results_path = _tmpdir() / "shared-results.json"
    runner = harness.Runner(_args(results=str(results_path)))
    runner.persist = False
    runner.results = {"A01": {"id": "A01", "status": "FAIL"}}
    runner.save_results()
    assert not results_path.exists()


def test_report_classifies_origins_and_recommends_release():
    rounds = {}
    for scenario in harness.load_scenarios(SCENARIOS):
        rounds[scenario.id] = {
            "id": scenario.id, "status": "PASS", "checks": [], "observed": [],
            "artifacts": {}, "screenshots": [], "origin": "product",
        }
    rounds["G05"] = dict(rounds["G05"], status="FAIL", origin="product",
                         checks=[{"ok": False, "label": "job list renders",
                                  "detail": "missing"}])
    rounds["H01"] = {"id": "H01", "status": "BLOCKED", "origin": "harness",
                     "blocked_reason": "hard per-round watchdog: worker killed",
                     "checks": [], "observed": [], "artifacts": {}, "screenshots": []}
    results_path = _tmpdir() / "results.json"
    results = {"schema": "acceptance-100-results/1", "env_label": harness.ENV_LABEL,
               "install_root": str(_tmpdir()), "updated_at": "2026-11-30T00:00:00+00:00",
               "round_isolation": True, "round_hard_timeout_s": 180.0,
               "round_budget_s": harness.ROUND_BUDGET_S, "rounds": rounds}
    results_path.write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
    report_path = _tmpdir() / "ACCEPTANCE-100-REPORT.md"
    code = harness.write_report(_args(results=str(results_path), report=str(report_path),
                                      install_root=str(_tmpdir() / "install")))
    assert code == 0
    text = report_path.read_text(encoding="utf-8")
    assert "產品缺陷 vs harness / 環境分類" in text
    assert "發行建議" in text
    assert "不建議發布" in text
    assert "hard per-round watchdog" in text
    assert "65" not in text.split("未執行")[-1][:40]


class _DelayedPage:
    """Page stand-in whose fetch observation only fills status/done after two polls."""

    def __init__(self):
        self.log = []
        self.polls = 0

    def evaluate(self, _script, _arg=None):
        self.polls += 1
        if self.polls >= 2:
            for entry in self.log:
                if entry.get("status") is None:
                    entry["status"] = 200
                    entry["text"] = '{"ok": true}'
                    entry["done"] = 1
        return [dict(entry) for entry in self.log]

    def wait_for_timeout(self, _ms):
        time.sleep(0.005)


def test_wait_response_waits_for_a_started_fetch_to_finish():
    # Playwright serializes a JS undefined property as None but keeps the key, so a
    # finished flag must be compared to None, never with a key-membership check.
    ctx = object.__new__(harness.Ctx)
    ctx.page = _DelayedPage()
    ctx.checks = []
    ctx.observed = []
    ctx.artifacts = {}
    ctx.last_api_entry = None
    ctx.started = time.monotonic()

    def action():
        ctx.page.log.append({"url": "/api/onboarding/recommendation", "method": "POST",
                             "status": None, "done": None, "text": None})

    status, payload = ctx.wait_response("/api/onboarding/recommendation", action, timeout=3000)
    assert ctx.page.polls >= 2
    assert status == 200
    assert payload == {"ok": True}


def test_wait_response_times_out_when_a_started_fetch_never_gets_a_response():
    ctx = _faithful_ctx()
    ctx.page.log.append({"url": "/api/onboarding/recommendation", "method": "POST",
                         "status": None, "done": None})
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        ctx.wait_response("/api/onboarding/recommendation", lambda: None, timeout=300)
    assert time.monotonic() - started < 5.0

# --------------------------------------------------------------------------- #
# Patch-release regression (candidate h full run): H01/I01/I02/J01 must derive the
# expected version/build from the candidate package or install.json, never from one
# hard-coded release lineage, and the update/rollback fixture must be derivable for
# any candidate build (2.1.x patch line included).
# --------------------------------------------------------------------------- #


def test_harness_and_scenario_contract_have_no_hard_coded_release_lineage():
    source = (TOOLS / "acceptance_smoke.py").read_text(encoding="utf-8")
    scenarios = SCENARIOS.read_text(encoding="utf-8")
    for text, label in ((source, "harness"), (scenarios, "scenario contract")):
        assert not re.search(r"2\.1\.\d", text), label
        assert not re.search(r"release-2026\d{6}", text), label
    assert "b/c 組建" not in source
    assert "candidate g" not in source


def test_discover_candidate_zip_uses_the_newest_real_release_build():
    root = _tmpdir()
    older = root / "2.1.0-release-20260101a" / "clapperboard-2.1.0-release-20260101a.zip"
    newer = root / "2.1.2-release-20260202b" / "clapperboard-2.1.2-release-20260202b.zip"
    staging = root / "_repro-x" / "clapperboard-2.1.2-release-20260202b.zip"
    for path in (older, newer, staging):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"zip")
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    os.utime(staging, (3000, 3000))
    assert harness.discover_candidate_zip(root) == newer
    assert harness.discover_candidate_zip(root / "missing") is None


def _fake_candidate_package(tmp_path, product_version="9.9.9", build_id=None):
    build_id = build_id or (product_version + "-release-test")
    package = tmp_path / "package"
    app = package / "versions" / build_id / "app"
    app.mkdir(parents=True)
    (app / "studio.py").write_text("# studio\n", encoding="utf-8")
    (app / "payload.txt").write_text("payload\n", encoding="utf-8")
    version = {"build_id": build_id, "product_version": product_version,
               "files": {"studio.py": "deadbeef"}}
    (package / "version.json").write_text(json.dumps(version), encoding="utf-8")
    return package, build_id


def _patch_candidate(monkeypatch, tmp_path, package):
    install_root = tmp_path / "run" / "Clapperboard"
    install_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(harness, "INSTALL_ROOT_PATH", str(install_root))
    monkeypatch.setattr(harness, "RUN_PORT", 18702)
    monkeypatch.setattr(harness, "candidate_package", lambda: package)
    monkeypatch.setattr(harness, "candidate_zip_path", lambda: tmp_path / "missing.zip")
    return install_root


def test_second_build_fixture_is_derived_from_the_candidate_package(tmp_path, monkeypatch):
    package, build_id = _fake_candidate_package(tmp_path, product_version="9.9.9")
    _patch_candidate(monkeypatch, tmp_path, package)
    second = harness.second_build()
    assert second["build_id"] == build_id + harness.SECOND_BUILD_SUFFIX
    assert second["product_version"] == "9.9.9"
    assert second["derived_from"] == build_id
    fixture_version = json.loads((second["package"] / "version.json").read_text(encoding="utf-8"))
    assert fixture_version["build_id"] == second["build_id"]
    assert fixture_version["product_version"] == "9.9.9"
    assert fixture_version["fixture"]["derived_from"] == build_id
    assert "files" not in fixture_version
    payload_app = second["package"] / "versions" / second["build_id"] / "app"
    assert (payload_app / "studio.py").is_file()
    assert (payload_app / harness.SECOND_BUILD_MARKER).is_file()
    # the candidate package itself is never modified
    original = json.loads((package / "version.json").read_text(encoding="utf-8"))
    assert original["build_id"] == build_id
    # deterministic on a second call
    assert harness.second_build()["build_id"] == second["build_id"]


def test_lifecycle_fixture_and_assertions_follow_the_candidate_lineage(tmp_path, monkeypatch):
    package, _build_id = _fake_candidate_package(tmp_path, product_version="9.9.9")
    install_root = _patch_candidate(monkeypatch, tmp_path, package)
    assert harness.install_root_path() == install_root
    assert harness.acceptance_dir() == tmp_path / "run"
    assert harness.life_root() == tmp_path / "run" / "Clapperboard-life"
    assert harness.life_port() == 18704
    second = harness.second_build()
    assert second["product_version"] == "9.9.9"
    update_source = inspect.getsource(harness.flow_i_update_to_b)
    rollback_source = inspect.getsource(harness.flow_i_rollback)
    for source in (update_source, rollback_source):
        assert "second_build()" in source
        assert "candidate_build_info()" in source
        assert "LIFE_ROOT" not in source
    assert 'state.get("previous") == baseline_build' in update_source
    assert 'state.get("current") == baseline' in rollback_source


def test_about_and_restart_flows_assert_the_installed_product_version(tmp_path, monkeypatch):
    root = tmp_path / "install"
    root.mkdir()
    (root / "install.json").write_text(json.dumps({"product_version": "9.9.9"}), encoding="utf-8")
    assert harness.installed_product_version(root) == "9.9.9"
    (root / "install.json").unlink()
    (root / "version.json").write_text(json.dumps({"product_version": "8.8.8"}), encoding="utf-8")
    assert harness.installed_product_version(root) == "8.8.8"
    (root / "version.json").unlink()
    assert harness.installed_product_version(root) == ""
    about_source = inspect.getsource(harness.flow_j_about_surface)
    restart_source = inspect.getsource(harness.flow_h_restart_reload)
    assert "installed_product_version(ctx.server.root)" in about_source
    assert "installed_product_version(ctx.server.root)" in restart_source
    assert "expected_version" in about_source and "expected_version" in restart_source

# --------------------------------------------------------------------------- #
# Lifecycle-backend teardown regression (candidate i full run): a fast start/stop
# can terminate the shipped launcher before it writes logs/studio.json. The old
# terminate()-only stop() then orphaned the Studio child, which kept the lifecycle
# root locked and made I04/I05 (uninstall/reinstall) fail as a harness fault.
# --------------------------------------------------------------------------- #
def _stop_manager(tmp_path, port):
    manager = harness.ServerManager(tmp_path / "root", port=port)
    killed = []
    manager._taskkill = lambda pid: killed.append(pid)
    return manager, killed


def test_server_stop_kills_the_launcher_tree_before_the_pid_record(tmp_path):
    manager, killed = _stop_manager(tmp_path, 18776)
    manager._port_open = lambda: False
    manager._listening_pid = lambda: 0
    manager.launcher = type("Launcher", (), {"pid": 4242,
                                             "wait": lambda self, timeout=0: 0})()
    manager.stop()
    assert killed == [4242]
    assert manager.launcher is None


def test_server_stop_reaps_a_backend_without_a_recorded_pid_via_its_port(tmp_path):
    manager, killed = _stop_manager(tmp_path, 18777)
    manager.launcher = None
    states = iter([True, True, False])
    manager._port_open = lambda: next(states, False)
    manager._listening_pid = lambda: 5151
    manager.stop()
    assert 5151 in killed


def test_server_stop_uses_the_recorded_pid_and_clears_it(tmp_path):
    root = tmp_path / "root"
    (root / "logs").mkdir(parents=True)
    (root / "logs" / "studio.json").write_text(json.dumps({"pid": 6161}), encoding="utf-8")
    manager, killed = _stop_manager(tmp_path, 18778)
    manager._port_open = lambda: False
    manager._listening_pid = lambda: 0
    manager.stop()
    assert killed == [6161]
    assert not manager.state_path.exists()


def test_listening_pid_reads_netstat_for_the_dedicated_port(tmp_path, monkeypatch):
    manager = harness.ServerManager(tmp_path / "root", port=18779)

    class _Done:
        stdout = ("  TCP    127.0.0.1:18779    0.0.0.0:0    LISTENING    4242\n"
                  "  TCP    127.0.0.1:18779    127.0.0.1:50000    ESTABLISHED    4242\n"
                  "  TCP    127.0.0.1:18780    0.0.0.0:0    LISTENING    9999\n")

    monkeypatch.setattr(harness.subprocess, "run", lambda *args, **kwargs: _Done())
    assert manager._listening_pid() == 4242
