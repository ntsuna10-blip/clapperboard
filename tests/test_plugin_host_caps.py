"""Plugin host output caps: bounded stdout, capped stderr file, bounded cleanup.

D05: a plugin that streams output must not be able to exhaust core memory before
the host classifies the failure, and the child tree must die on a cap breach.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import tempfile
import textwrap
import threading
import time
import tracemalloc

import pytest

from production import plugin_host

MANIFEST = {
    "schema": "ls5-plugin/1",
    "id": "demo.adapter",
    "version": "1.0.0",
    "name": "Demo adapter",
    "author": "local",
    "license": "GPL-3.0-only",
    "source": {"kind": "local-folder"},
    "kind": "capability-adapter",
    "entry": "adapter.py",
    "protocol": "stdin-json/1",
    "compat": {"core_min": "2.0.0"},
    "settings": {"schema": {}},
    "permissions": {"fs": False, "net": False, "exec": True},
    "capabilities": ["adapter.demo"],
    "resources": {"timeout_s": 25},
}

ECHO = """
import json, sys
request = json.loads(sys.stdin.read() or "{}")
print(json.dumps({"ok": True, "op": request.get("op"), "echo": request.get("value")}))
"""

# Prints 2 MB of stdout, then stays alive: a cap that did not kill the child
# would show up as the 25 s host timeout instead of oversized_response.
STDOUT_FLOOD = """
import os, sys, time
from pathlib import Path
Path("pid.txt").write_text(str(os.getpid()), encoding="utf-8")
sys.stdout.write("x" * 2_000_000)
sys.stdout.flush()
time.sleep(30)
Path("survived.txt").write_text("not killed", encoding="utf-8")
"""

STDERR_FLOOD = """
import sys
sys.stderr.write("A" * 2_000_000 + "TAIL-MARK")
sys.stderr.flush()
sys.exit(3)
"""

TIMEOUT = """
import os, time
from pathlib import Path
Path("pid.txt").write_text(str(os.getpid()), encoding="utf-8")
time.sleep(30)
print("{}")
"""


def write_plugin(root: Path, script: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (root / "adapter.py").write_text(textwrap.dedent(script), encoding="utf-8")
    return root


def adapter_pid(plugin: Path) -> int:
    return int((plugin / "pid.txt").read_text(encoding="utf-8").strip())


_SYNCHRONIZE = 0x00100000


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        kernel32.CloseHandle(handle)


def wait_until_dead(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def host_thread_names() -> list[str]:
    return sorted(t.name for t in threading.enumerate() if t.name.startswith("plugin-host-"))


def test_stdout_flood_is_oversized_and_kills_the_child(tmp_path):
    plugin = write_plugin(tmp_path / "flood", STDOUT_FLOOD)
    started = time.monotonic()
    tracemalloc.start()
    try:
        with pytest.raises(plugin_host.HostError) as excinfo:
            plugin_host.call(plugin, {"op": "run"}, timeout=25)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    elapsed = time.monotonic() - started
    assert excinfo.value.failure == "oversized_response"
    assert elapsed < 15, f"cap took {elapsed:.1f}s"
    assert peak < 8 * 1024 * 1024, f"peak traced memory {peak} bytes"
    assert wait_until_dead(adapter_pid(plugin)), "adapter survived the size cap"
    assert not (plugin / "survived.txt").exists()
    assert host_thread_names() == []


def test_stderr_flood_is_capped_and_the_exit_is_reported(tmp_path):
    plugin = write_plugin(tmp_path / "noisy", STDERR_FLOOD)
    started = time.monotonic()
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"}, timeout=25)
    elapsed = time.monotonic() - started
    message = str(excinfo.value)
    assert excinfo.value.failure == "nonzero_exit"
    assert message.startswith("adapter exited 3:")
    assert "TAIL-MARK" in message
    assert len(message) <= plugin_host.STDERR_TAIL_CHARS + len("adapter exited 3: ")
    assert elapsed < 15
    assert host_thread_names() == []


def test_normal_echo_still_returns_a_reply(tmp_path):
    plugin = write_plugin(tmp_path / "echo", ECHO)
    reply = plugin_host.call(plugin, {"op": "plan", "value": "shot-1"})
    assert reply["ok"] is True and reply["echo"] == "shot-1" and reply["op"] == "plan"
    assert host_thread_names() == []


def test_timeout_still_kills_the_adapter(tmp_path):
    plugin = write_plugin(tmp_path / "slow", TIMEOUT)
    started = time.monotonic()
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"}, timeout=1.0)
    assert excinfo.value.failure == "timeout"
    assert time.monotonic() - started < 15
    assert wait_until_dead(adapter_pid(plugin)), "timed-out adapter was not killed"
    assert host_thread_names() == []


def test_missing_entry_is_still_a_spawn_error(tmp_path):
    plugin = write_plugin(tmp_path / "broken", ECHO)
    (plugin / "adapter.py").unlink()
    with pytest.raises(plugin_host.HostError) as excinfo:
        plugin_host.call(plugin, {"op": "run"})
    assert excinfo.value.failure == "spawn_error"


def test_stderr_temp_files_and_reader_threads_are_cleaned_up(tmp_path, monkeypatch):
    scratch = tmp_path / "host-temp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    flood = write_plugin(tmp_path / "flood", STDOUT_FLOOD)
    noisy = write_plugin(tmp_path / "noisy", STDERR_FLOOD)
    echo = write_plugin(tmp_path / "echo", ECHO)
    slow = write_plugin(tmp_path / "slow", TIMEOUT)
    with pytest.raises(plugin_host.HostError):
        plugin_host.call(flood, {"op": "run"}, timeout=25)
    assert list(scratch.iterdir()) == []
    with pytest.raises(plugin_host.HostError):
        plugin_host.call(noisy, {"op": "run"}, timeout=25)
    assert list(scratch.iterdir()) == []
    assert plugin_host.call(echo, {"op": "health"})["ok"] is True
    assert list(scratch.iterdir()) == []
    with pytest.raises(plugin_host.HostError):
        plugin_host.call(slow, {"op": "run"}, timeout=1.0)
    assert list(scratch.iterdir()) == []
    assert host_thread_names() == []
