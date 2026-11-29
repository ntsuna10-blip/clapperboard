r"""Prepared Windows daily-production task: wrapper fail-closed and registration dry run.

Hermetic by construction: the wrapper test uses a tmp Studio provider DB and a tmp run root,
so there is no HTTP, no real provider key, no formal <data-dir> read/write and no story or
master. The registration tests only invoke the default/-WhatIf dry-run paths and compare
scheduled-task presence before/after; they never create, change, enable or start a task.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WRAPPER = REPO_ROOT / "tools" / "Daily-Production.cmd"
REGISTER = REPO_ROOT / "tools" / "Register-DailyProductionTask.ps1"
TASK_NAME = "LS5 Daily Production"

pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("cmd") is None or shutil.which("powershell") is None,
    reason="Windows cmd/PowerShell-only production task wrappers")


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _run(argv: list[str], *, env: dict | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=str(REPO_ROOT), env=env, capture_output=True, timeout=timeout)


def _studio_db_without_providers(tmp_path: Path) -> Path:
    """A tmp Studio DB with the provider schema but no provider row: always blocked, no key."""
    sys.path.insert(0, str(REPO_ROOT))
    from provider_settings import ProviderSettings

    path = tmp_path / "studio" / "receipts.sqlite3"
    path.parent.mkdir(parents=True)
    sqlite3.connect(str(path)).close()
    ProviderSettings(path.absolute().as_uri())
    return path


def _wrapper_env(tmp_path: Path, studio_db: Path) -> dict:
    env = os.environ.copy()
    for name in ("LS5_PYTHON", "LS5_DAILY_RUN_ROOT", "LS5_DAILY_PROVIDER_DB", "LS5_DAILY_LOG"):
        env.pop(name, None)
    env.update({
        "LS5_PYTHON": sys.executable,
        "LS5_DAILY_RUN_ROOT": str(tmp_path / "runs"),
        "LS5_DAILY_PROVIDER_DB": str(studio_db),
        "LS5_DAILY_LOG": str(tmp_path / "logs" / "daily-production.log"),
    })
    return env


def test_wrapper_blocked_exits_2_without_story_or_master(tmp_path):
    studio_db = _studio_db_without_providers(tmp_path)
    before = studio_db.read_bytes()

    proc = _run(["cmd.exe", "/c", str(WRAPPER)], env=_wrapper_env(tmp_path, studio_db))
    stdout = _decode(proc.stdout)
    stderr = _decode(proc.stderr)

    assert proc.returncode == 2, (proc.returncode, stdout, stderr)
    run_dirs = sorted((tmp_path / "runs").glob("*-openai"))
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    receipt = json.loads((run_dir / "daily-receipt.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "CREATIVE_BLOCKED"
    assert receipt["nothing_produced"] is True
    assert receipt["pipeline"] == {"status": "not_started", "stages": []}
    assert not (run_dir / "inputs" / "story_spec.json").exists()
    assert not (run_dir / "receipt.json").exists()
    assert not list(run_dir.rglob("*.mp4"))

    log = (tmp_path / "logs" / "daily-production.log").read_text(encoding="utf-8", errors="replace")
    assert "daily-production start" in log
    assert "CREATIVE_BLOCKED" in log
    assert "OPENAI_DISABLED_OR_NO_KEY" in log
    assert "daily-production exit=2" in log
    assert "CREATIVE_BLOCKED" in stdout and "nothing was produced" in stdout
    # the Studio DB is only ever opened read-only: byte-identical after the blocked run
    assert studio_db.read_bytes() == before


def _task_presence() -> bool:
    proc = _run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                 "$t = Get-ScheduledTask -TaskName '" + TASK_NAME + "' -ErrorAction SilentlyContinue; "
                 "if ($t) { 'present' } else { 'absent' }"])
    assert proc.returncode == 0, _decode(proc.stderr)
    out = _decode(proc.stdout).strip().lower()
    assert out in {"present", "absent"}
    return out == "present"


def _register(*args: str) -> tuple[int, str]:
    proc = _run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(REGISTER), *args])
    return proc.returncode, _decode(proc.stdout) + _decode(proc.stderr)


def _plan(output: str) -> dict:
    return json.loads(output[output.index("{"):output.rindex("}") + 1])


def test_registration_default_is_dry_run_and_creates_no_task():
    before = _task_presence()
    code, output = _register()
    assert code == 0, output
    plan = _plan(output)
    assert plan["TaskName"] == TASK_NAME
    assert plan["Mode"] == "dry-run"
    assert Path(plan["Execute"]) == WRAPPER
    assert plan["Trigger"] == "Daily at 09:30 local time"
    assert plan["LogonType"] == "Interactive"
    assert "-Enable" in plan["EnableCommand"]
    assert "Dry run only" in output
    assert _task_presence() is before


def test_registration_enable_whatif_is_a_noop():
    before = _task_presence()
    code, output = _register("-Enable", "-WhatIf")
    assert code == 0, output
    plan = _plan(output)
    assert plan["TaskName"] == TASK_NAME
    assert plan["Mode"] == "enable"
    assert "WhatIf" in output
    assert _task_presence() is before


def test_registration_uses_one_fixed_task_name_and_never_enables_implicitly():
    source = REGISTER.read_text(encoding="utf-8-sig")
    assert "LS5 Daily Production" in source
    assert "[switch]$Enable" in source
    assert source.count("Register-ScheduledTask") == 1
    for forbidden in ("Enable-ScheduledTask", "Start-ScheduledTask", "Unregister-ScheduledTask"):
        assert forbidden not in source


def test_wrapper_runs_the_prepared_daily_runner_on_the_local_run_root():
    source = WRAPPER.read_bytes().decode("ascii")  # console code pages must parse it
    assert "tools\\daily_production.py" in source
    assert "--run-root" in source
    assert "<daily-run-dir>" in source
    assert "D:\\LS5\\.venv\\Scripts\\python.exe" in source
