from pathlib import Path
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from production import auto_producer, plugin_dispatch, plugin_host, plugin_registry
from test_plugin_dispatch import make_plugin, ECHO


SCHEMA = {"type": "object", "required": ["value"], "properties": {
    "value": {"type": "array", "items": {"type": "integer", "enum": [1, 2]}}}}


def install(tmp_path, schema=None):
    source = make_plugin(tmp_path / "src", ECHO)
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if schema is not None:
        manifest["output"] = schema
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    data = tmp_path / "data"
    plugin_registry.install(data, source)
    return data


def test_valid_nested_output(tmp_path):
    data = install(tmp_path, SCHEMA)
    assert plugin_registry.run(data, "demo.adapter", {"value": [1, 2]})["value"] == [1, 2]


@pytest.mark.parametrize("reply", [{"ok": True}, {"value": [True]}, {"value": [3]}])
def test_invalid_output_falls_back_once(tmp_path, monkeypatch, reply):
    data = install(tmp_path, SCHEMA)
    monkeypatch.setattr(plugin_host, "call", lambda *a, **k: reply)
    calls = []
    result = plugin_dispatch.dispatch(data, "cap.demo", {}, lambda: calls.append(1) or "core")
    assert result["via"] == "core" and calls == [1]
    assert result["fallback_reason"]["failure"] == "protocol_error"
    assert plugin_dispatch.outcomes(data)["demo.adapter"]["ok"] is False


def test_absent_output_is_permissive(tmp_path):
    data = install(tmp_path)
    assert plugin_registry.run(data, "demo.adapter", {})["value"] is None


@pytest.mark.parametrize("schema", [None, {"type": "array"}, {"type": "object", "required": "x"},
                                    {"type": "object", "properties": {"x": {"type": "bogus"}}}])
def test_bad_schema_rejected_at_install(tmp_path, schema):
    source = make_plugin(tmp_path / "src", ECHO)
    path = source / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["output"] = schema
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry.install(tmp_path / "data", source)


def test_outcome_preserves_concurrent_control(tmp_path, monkeypatch):
    data = install(tmp_path)
    entered, release = threading.Event(), threading.Event()
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return {"ok": True}
    monkeypatch.setattr(plugin_registry, "run", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(plugin_dispatch.dispatch, data, "cap.demo", {}, lambda: None)
        assert entered.wait(10)
        plugin_registry.control(data, "demo.adapter", mode="manual")
        revision = plugin_registry._load_state(data)["revision"]
        release.set()
        assert future.result(timeout=10)["via"] == "plugin"
    state = plugin_registry._load_state(data)
    assert state["plugins"]["demo.adapter"]["mode"] == "manual"
    assert state["plugins"]["demo.adapter"]["last_outcome"]["ok"] is True
    assert state["revision"] == revision + 1


def test_stale_gpu_recovery_is_serialized(tmp_path, monkeypatch):
    lock = tmp_path / "auto_production_gpu.lock"
    lock.write_text("99999999", encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    monkeypatch.delenv("LS5_GPU_LOCK_PATH", raising=False)
    def dead(pid):
        entered.set()
        assert release.wait(10)
        return False
    monkeypatch.setattr(auto_producer, "_pid_alive", dead)
    def winner():
        with auto_producer.gpu_lock(tmp_path):
            assert lock.exists()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(winner)
        assert entered.wait(10)
        with pytest.raises(auto_producer.AutoStageError) as exc:
            with auto_producer.gpu_lock(tmp_path):
                pytest.fail("second contender entered")
        assert exc.value.reason_code == "COMFY_TIMEOUT"
        release.set()
        future.result(timeout=10)
    assert not lock.exists()
    assert not Path(str(lock) + ".recover").exists()
