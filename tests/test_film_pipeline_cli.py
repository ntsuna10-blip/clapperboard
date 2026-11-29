import json
import subprocess
import sys
from uuid import uuid4

import pytest


def invoke(*args):
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-m", *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )


@pytest.mark.parametrize(("new", "legacy"), [
    (("yoko", "schema"), ("production.yoko_story", "schema")),
    (("yoko", "preflight", "missing-workspace"), ("production.film_pipeline", "yoko-preflight", "missing-workspace")),
    (("yoko", "review", "missing-workspace", "missing.json"),
     ("production.film_pipeline", "yoko-review", "missing-workspace", "missing.json")),
])
def test_yoko_cli_matches_legacy_json(new, legacy):
    old = invoke(*legacy)
    current = invoke("production.film_pipeline", *new)
    assert current.returncode == old.returncode
    assert json.loads(current.stdout) == json.loads(old.stdout)


def test_yoko_pilot_check_keeps_original_id_on_failure(tmp_path):
    operation = str(uuid4())
    prefix = ("production.film_pipeline", "--data-dir", str(tmp_path / "missing"))
    old = invoke(*prefix, "yoko-pilot-check", operation)
    current = invoke(*prefix, "yoko", "pilot-check", operation)
    assert old.returncode == current.returncode == 2
    assert json.loads(old.stdout) == json.loads(current.stdout)
    assert json.loads(current.stdout)["operation_id"] == operation

@pytest.mark.parametrize("action", ["run", "resume", "night", "mova-stage"])
def test_retired_comedy_commands_report_cancellation(action):
    result = invoke("production.comedy_run", action)
    assert result.returncode == 0
    assert "已取消" in result.stdout


def test_retired_comedy_menu_does_not_spawn(monkeypatch, tmp_path, capsys):
    from production import comedy_run

    choices = iter(("1", "0"))
    monkeypatch.setattr("builtins.input", lambda _: next(choices))
    monkeypatch.setattr(comedy_run, "RUN", tmp_path / "must-not-be-created")
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: pytest.fail("spawned a worker"))
    comedy_run.menu()
    assert "已取消" in capsys.readouterr().out
    assert not comedy_run.RUN.exists()


def test_retired_mova_stage_and_submit_do_not_access_inputs(tmp_path):
    missing = str(tmp_path / "missing")
    prefix = ("production.film_pipeline", "--data-dir", str(tmp_path), "mova")
    commands = (("stage", missing, missing, "--output", missing), ("advance", missing, "--submit"))
    for command in commands:
        result = invoke(*prefix, *command)
        assert result.returncode == 2
        assert json.loads(result.stdout)["status"] == "MOVA_PRODUCTION_CANCELLED"
    assert list(tmp_path.iterdir()) == []

def test_yoko_new_and_legacy_commands_use_the_same_adopted_episode(tmp_path):
    from test_yoko_story import locked_workspace
    from production.yoko_story import RECIPE_FILE

    workspace = tmp_path / "episode"
    workspace.mkdir()
    locked_workspace(workspace)
    approved = tmp_path / "approved.json"
    approved.write_bytes((workspace / RECIPE_FILE).read_bytes())

    for command, legacy in [
        (("register", str(workspace), str(approved)), ("production.yoko_story", "register", str(workspace), str(approved))),
        (("preflight", str(workspace)), ("production.film_pipeline", "yoko-preflight", str(workspace))),
    ]:
        old = invoke(*legacy)
        current = invoke("production.film_pipeline", "yoko", *command)
        assert old.returncode == current.returncode == 0, (old.stderr, current.stderr)
        assert json.loads(old.stdout) == json.loads(current.stdout)

    old_srt = tmp_path / "old.srt"
    new_srt = tmp_path / "new.srt"
    assert invoke("production.yoko_story", "captions", str(approved), str(old_srt)).returncode == 0
    assert invoke("production.film_pipeline", "yoko", "captions", str(approved), str(new_srt)).returncode == 0
    assert old_srt.read_bytes() == new_srt.read_bytes()


def test_yoko_review_cli_publishes_the_same_bound_review(tmp_path):
    workspace = tmp_path / "episode"
    ls5 = workspace / "ls5"
    ls5.mkdir(parents=True)
    operation = str(uuid4())
    target = "ls5/reviews/fixture.json"
    gate = {"binding_sha256": "c" * 64, "stage": "pilot", "path": target, "required_checks": ["continuity"]}
    (ls5 / "status.json").write_text(json.dumps({"receipt": {
        "operation_id": operation, "status": "WAITING_FOR_PILOT_REVIEW", "review_gate": gate,
    }}), encoding="utf-8")
    fixture = tmp_path / "approved.json"
    fixture.write_text(json.dumps({
        "binding_sha256": gate["binding_sha256"], "reviewer": "fixture", "passed": True, "checks": ["continuity"],
    }), encoding="utf-8")
    params = (str(workspace), str(fixture))
    old = invoke("production.film_pipeline", "yoko-review", *params)
    assert old.returncode == 0, old.stdout
    saved = (workspace / target).read_bytes()
    (workspace / target).unlink()
    current = invoke("production.film_pipeline", "yoko", "review", *params)
    assert current.returncode == 0, current.stdout
    assert json.loads(old.stdout) == json.loads(current.stdout)
    assert (workspace / target).read_bytes() == saved

def test_retired_mova_reconcile_cannot_submit_when_original_intent_disappears(monkeypatch, tmp_path):
    from production import last_day_mova as mova

    operation = str(uuid4())
    plan = {"operation_id": operation, "weight_revision": "fixture"}
    intent = tmp_path / "intent.json"
    intent_exists = iter((True, False))
    exists = type(intent).exists
    monkeypatch.setattr(type(intent), "exists",
                        lambda path: next(intent_exists) if path == intent else exists(path))
    (tmp_path / "process.json").write_text(json.dumps({"pid": 42, "creation_date": "fixture"}), encoding="utf-8")
    (tmp_path / "launch-plan.json").write_text(json.dumps({"port": 1}), encoding="utf-8")
    monkeypatch.setattr(mova, "load_json", lambda path: plan if path.name == "plan.json"
                        else json.loads(path.read_text(encoding="utf-8")))
    monkeypatch.setattr(mova, "validated_graph", lambda *_: ({}, None, None))
    monkeypatch.setattr(mova, "creation_date", lambda _: "fixture")
    monkeypatch.setattr(mova, "weight_info", lambda _: "fixture")
    monkeypatch.setattr(mova, "GPUResourceGuard", lambda _: object())
    monkeypatch.setattr(mova, "rejected", lambda *_: False)
    monkeypatch.setattr(mova, "verify_ready", lambda *_: pytest.fail("entered the submission path"))
    assert mova.advance(tmp_path, tmp_path, submit=False, runtime_folder=tmp_path) == {
        "status": "UNKNOWN", "operation_id": operation,
    }

def test_retired_mova_probe_reads_an_original_receipt_without_creating_an_attempt(tmp_path):
    from comfy_reconcile import json_sha256
    from production.mova_probe import run

    absent = tmp_path / "missing"
    assert run(absent) == {"status": "MOVA_PRODUCTION_CANCELLED"}
    assert not absent.exists()
    operation = str(uuid4())
    graph = {"1": {"class_type": "fixture"}}
    (tmp_path / "plan.json").write_text(json.dumps({
        "operation_id": operation, "graph": graph, "graph_sha256": json_sha256(graph),
    }), encoding="utf-8")
    assert run(tmp_path) == {"status": "UNKNOWN", "operation_id": operation}
    (tmp_path / "provider-job.json").write_text(json.dumps({
        "id": operation, "status": "completed", "workflow": {"prompt": graph},
    }), encoding="utf-8")
    assert run(tmp_path) == {"status": "COMPLETED", "operation_id": operation}
