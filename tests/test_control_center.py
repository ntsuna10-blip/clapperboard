from __future__ import annotations

import json
import threading
import urllib.request

from production.control_center import (
    build_overview,
    classify_studio_processes,
    main as cc_main,
    read_service_log,
    service_registry,
    validate_control_action,
)
from receipts import Receipts
from studio import StudioServer


def test_service_registry_has_core_and_optional_services():
    services = service_registry(probe_ports=False)
    ids = {svc["id"] for svc in services}
    assert {"studio", "comfy_flux", "comfy_h3", "prompt_opt_venv", "heretic_venv"} <= ids
    studio_svc = next(svc for svc in services if svc["id"] == "studio")
    assert studio_svc["port"] == 18656
    assert studio_svc["optional"] is False


def test_shim_parent_child_is_single_writer_tree():
    shim_tree = [
        {"pid": 33172, "ppid": 1000, "name": "powershell.exe", "cmdline": "powershell -File Start-HostAdmission.ps1"},
        {"pid": 4252, "ppid": 33172, "name": "python.exe", "cmdline": "app\\.venv\\Scripts\\python.exe studio.py"},
        {"pid": 39712, "ppid": 4252, "name": "python.exe", "cmdline": "pythoncore-3.14-64\\python.exe studio.py"},
    ]
    res = classify_studio_processes(shim_tree)
    assert res["process_count"] == 3
    assert res["writer_tree_count"] == 1
    assert res["duplicate_writers"] is False

    two_writers = shim_tree + [
        {"pid": 99999, "ppid": 2000, "name": "python.exe", "cmdline": "python.exe studio.py --port 18657"},
    ]
    res2 = classify_studio_processes(two_writers)
    assert res2["writer_tree_count"] == 2
    assert res2["duplicate_writers"] is True


def test_log_redacts_secrets_and_handles_missing_file(tmp_path):
    missing = read_service_log(tmp_path / "does-not-exist.log")
    assert missing["exists"] is False
    assert missing["lines"] == []

    log_file = tmp_path / "studio.log"
    log_file.write_text(
        "INFO starting\n"
        "VOAI_API_KEY=voai_secret_12345\n"
        "Authorization: Bearer super_secret_bearer_token\n"
        "token=sk-proj-abcdefghijklmnop\n"
        "ghp_1234567890abcdefghijklmnop\n",
        encoding="utf-8",
    )
    res = read_service_log(log_file, max_lines=10)
    assert res["exists"] is True
    assert res["redacted_count"] >= 4
    joined = "\n".join(res["lines"])
    assert "voai_secret_12345" not in joined
    assert "super_secret_bearer_token" not in joined
    assert "sk-proj-abcdefghijklmnop" not in joined
    assert "ghp_1234567890abcdefghijklmnop" not in joined
    assert "[REDACTED]" in joined


def test_missing_root_overview_is_degraded_and_read_only(tmp_path):
    missing_repo = tmp_path / "missing-repo"
    missing_data = tmp_path / "missing-data"
    overview = build_overview(missing_repo, missing_data, processes=[], probe_ports=False)
    assert overview["status"] == "degraded"
    assert overview["read_only"] is True
    assert overview["scheduled_tasks"]["paused_by_policy"] is True
    assert overview["queue_summary"]["available"] is False
    assert not missing_data.exists()


def test_unauthorized_mutating_actions_are_denied():
    for action in ("start", "stop", "restart", "resume_schedule", "enqueue", "switch_live"):
        res = validate_control_action(action, authorized=False)
        assert res["allowed"] is False
        assert res["reason_code"] == "AUTHORIZATION_REQUIRED"
    assert validate_control_action("overview", authorized=False)["allowed"] is True
    assert validate_control_action("stop", authorized=True)["allowed"] is True


def test_cli_overview_and_unauthorized_exit_code(tmp_path, capsys):
    rc_denied = cc_main(["--repo-root", str(tmp_path), "--action", "stop"])
    assert rc_denied == 2
    _ = capsys.readouterr()
    rc_ok = cc_main(["--repo-root", str(tmp_path), "--data-dir", str(tmp_path), "--action", "services"])
    assert rc_ok == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["services"]) >= 5


def test_studio_control_center_loopback_endpoints(tmp_path):
    (tmp_path / "studio.log").write_text("OPENAI_API_KEY=sk-testsecret1234567890\nready\n", encoding="utf-8")
    with StudioServer(0, Receipts.open(tmp_path), api_only=False) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"{server.origin}/api/control-center/overview", timeout=5) as resp:
                assert resp.status == 200
                overview = json.loads(resp.read().decode("utf-8"))
                assert overview["read_only"] is True
                assert overview["scheduled_tasks"]["paused_by_policy"] is True
                assert overview["queue_summary"]["available"] is True

            with urllib.request.urlopen(f"{server.origin}/api/control-center/services", timeout=5) as resp:
                assert resp.status == 200
                svcs = json.loads(resp.read().decode("utf-8"))
                assert any(s["id"] == "studio" for s in svcs["services"])

            with urllib.request.urlopen(f"{server.origin}/api/control-center/logs?name=studio.log", timeout=5) as resp:
                assert resp.status == 200
                logs = json.loads(resp.read().decode("utf-8"))
                assert logs["exists"] is True
                assert "sk-testsecret1234567890" not in "\n".join(logs["lines"])

            with urllib.request.urlopen(f"{server.origin}/control-center.js", timeout=5) as resp:
                assert resp.status == 200
                assert b"control-center-refresh" in resp.read()
        finally:
            server.shutdown()
