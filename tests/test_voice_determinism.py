"""VoxCPM2 determinism: stable seed derivation, manifest 1.1.0, wire compatibility.

The plugin versions are the committed staging sources under plugins-work/: v1.0 is the
rollback copy of the installed 1.0.0 plugin and v1.1 adds deterministic seeding.  Adapter
tests run the real adapter script against a stub worker, so the seed wire and the backward
compatible 1.0.0 request shape are exercised without loading VoxCPM2.  Runner tests stub
only the plugin dispatch and the formal core retiming; the dispatch stub mirrors the real
signature, including the P2 deterministic candidate-chain keyword, so the runner's actual
call shape is exercised.  The seed derivation and the fail-closed verification are the
production code paths.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import wave

import pytest

from production import plugin_registry
from tools import new_work_production as nw

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_V10 = REPO_ROOT / "plugins-work" / "voice-voxcpm2-v1.0"
PLUGIN_V11 = REPO_ROOT / "plugins-work" / "voice-voxcpm2-v1.1"

STUB_WORKER = '''\
import json
import sys
import wave

request = json.loads(sys.stdin.read() or "{}")
out = request["out_wav"]
rate = 16000
with wave.open(out, "wb") as handle:
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(rate)
    handle.writeframes(bytes(3200))
print(json.dumps({"ok": True, "wav": out, "rate": rate, "samples": 1600,
                  "seed": request.get("seed"),
                  "seed_source": "request" if "seed" in request else None,
                  "payload": request}, ensure_ascii=False))
'''


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _manifest(version_dir: Path) -> dict:
    return json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))


def _install_adapter(tmp_path: Path, source: Path) -> Path:
    plugin_dir = tmp_path / ("adapter-" + source.name)
    plugin_dir.mkdir()
    (plugin_dir / "adapter.py").write_bytes((source / "adapter.py").read_bytes())
    (plugin_dir / "worker.py").write_text(STUB_WORKER, encoding="utf-8")
    return plugin_dir / "adapter.py"


def _run_adapter(adapter: Path, request: dict) -> dict:
    env = {**os.environ, "LS5_VOX_PYTHON": sys.executable}
    proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(adapter)],
                          input=json.dumps(request, ensure_ascii=False),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _derived_seed(text: str, line_id: str = "") -> int:
    material = f"{line_id}\x00{text}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest(), "big") % 2 ** 31


# ---------------------------------------------------------------------------
# Seed derivation (runner + worker share one contract)
# ---------------------------------------------------------------------------


def test_dialogue_seed_is_the_documented_stable_hash() -> None:
    story_sha = "ab" * 32
    text = "雨這麼大，先進來躲一下。"
    expected = int.from_bytes(
        hashlib.sha256(f"{story_sha}\x000\x00{text}".encode("utf-8")).digest(), "big"
    ) % 2 ** 31
    seed = nw.dialogue_seed(story_sha, 0, text)
    assert seed == expected
    assert 0 <= seed < 2 ** 31
    assert nw.dialogue_seed(story_sha, 0, text) == seed
    assert len({
        seed,
        nw.dialogue_seed(story_sha, 1, text),
        nw.dialogue_seed("cd" * 32, 0, text),
        nw.dialogue_seed(story_sha, 0, text + "。"),
    }) == 4
    assert nw.VOICE_SEED_ALGORITHM == (
        "sha256(story_spec_sha256 + NUL + line_index + NUL + text) mod 2**31")


def test_worker_seed_resolution_prefers_request_then_derives() -> None:
    worker = _load_module(PLUGIN_V11 / "worker.py", "voice_worker_v11")
    text = "我這單還沒跑完，只是等雨小。"
    assert worker.normalized_seed(None, text, "line-0001") == (
        _derived_seed(text, "line-0001"), "derived")
    assert worker.normalized_seed(2 ** 31 + 5, text, "line-0001") == (5, "request")
    assert worker.normalized_seed(True, text, "line-0001") == (
        _derived_seed(text, "line-0001"), "derived")
    assert worker.normalized_seed(None, text, "") == (_derived_seed(text), "derived")


def test_worker_reseeds_every_rng_before_generate(monkeypatch) -> None:
    worker = _load_module(PLUGIN_V11 / "worker.py", "voice_worker_v11")
    calls: list[tuple[str, int]] = []

    class _FakeCuda:
        @staticmethod
        def is_available() -> bool:
            return True

        @staticmethod
        def manual_seed_all(seed: int) -> None:
            calls.append(("cuda", seed))

    class _FakeTorch:
        cuda = _FakeCuda

        @staticmethod
        def manual_seed(seed: int) -> None:
            calls.append(("torch", seed))

    monkeypatch.setitem(sys.modules, "torch", _FakeTorch)
    monkeypatch.setattr(random, "seed", lambda seed: calls.append(("python", seed)))
    applied = worker.seed_rng(1234567)
    assert applied == {"python": 1234567, "numpy": 1234567,
                       "torch": 1234567, "cuda": 1234567}
    assert {kind for kind, _ in calls} == {"python", "torch", "cuda"}
    assert all(seed == 1234567 for _, seed in calls)


# ---------------------------------------------------------------------------
# Manifest 1.1.0 upgrade keeps 1.0.0 valid for rollback
# ---------------------------------------------------------------------------


def test_manifest_1_1_is_valid_and_seed_is_optional() -> None:
    clean10 = plugin_registry.validate_manifest(_manifest(PLUGIN_V10))
    clean11 = plugin_registry.validate_manifest(_manifest(PLUGIN_V11))
    assert clean10["version"] == "1.0.0"
    assert clean11["version"] == "1.1.0"
    assert clean10["id"] == clean11["id"] == "voice.voxcpm2"
    assert clean10["capabilities"] == clean11["capabilities"] == ["voice.voxcpm2_local"]
    props10 = clean10["settings"]["schema"]["properties"]
    props11 = clean11["settings"]["schema"]["properties"]
    assert "seed" not in props10
    assert props11["seed"] == {"type": "integer"}
    assert "default" not in props11["seed"]
    # Optional means it is not injected into the stored effective settings: requests that
    # never mention a seed keep the exact 1.0.0 default map.
    assert plugin_registry._defaults(clean11) == plugin_registry._defaults(clean10)
    assert plugin_registry._check_value("seed", props11["seed"], 7) == 7
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry._check_value("seed", props11["seed"], "7")


def test_optional_seed_setting_is_1_1_only() -> None:
    clean10 = plugin_registry.validate_manifest(_manifest(PLUGIN_V10))
    clean11 = plugin_registry.validate_manifest(_manifest(PLUGIN_V11))
    resolved = plugin_registry._resolved_request_settings(
        "voice.voxcpm2", clean11, {"settings": {"seed": 99}},
        plugin_registry._defaults(clean11))
    assert resolved["seed"] == 99
    with pytest.raises(plugin_registry.PluginError):
        plugin_registry._resolved_request_settings(
            "voice.voxcpm2", clean10, {"settings": {"seed": 99}},
            plugin_registry._defaults(clean10))


# ---------------------------------------------------------------------------
# Wire compatibility through the real adapter script + stub worker
# ---------------------------------------------------------------------------


def test_adapter_1_1_accepts_a_1_0_wire_request_and_derives_a_seed(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V11)
    text = "這碗是多煮的，丟掉也可惜。"
    out_wav = tmp_path / "line-0.wav"
    reply = _run_adapter(adapter, {"text": text, "out_wav": str(out_wav),
                                   "device": "cuda", "timesteps": 10})
    assert reply["ok"] is True
    expected = _derived_seed(text)
    assert reply["seed"] == expected
    assert reply["payload"]["seed"] == expected
    assert sorted(reply["payload"]) == ["device", "line_id", "out_wav", "seed",
                                       "seed_source", "text", "timesteps"]
    assert reply["sha256"] == _sha256(out_wav)
    assert out_wav.is_file()


def test_adapter_1_1_uses_the_runner_seed_verbatim(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V11)
    text = "……下次換我請。"
    out_wav = tmp_path / "line-3.wav"
    seed = 123456789  # any stable integer, runner-shaped request
    reply = _run_adapter(adapter, {"text": text, "out_wav": str(out_wav),
                                   "device": "cuda", "timesteps": 10,
                                   "seed": seed, "line_id": "line-0003"})
    assert reply["ok"] is True
    assert reply["seed"] == seed
    assert reply["payload"]["line_id"] == "line-0003"


def test_adapter_1_1_derives_per_line_from_line_id_or_index(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V11)
    text = "我這單還沒跑完，只是等雨小。"
    by_id = _run_adapter(adapter, {"text": text, "out_wav": str(tmp_path / "a.wav"),
                                   "device": "cuda", "timesteps": 10,
                                   "line_id": "line-0001"})
    by_index = _run_adapter(adapter, {"text": text, "out_wav": str(tmp_path / "b.wav"),
                                      "device": "cuda", "timesteps": 10,
                                      "line_index": 1})
    plain = _run_adapter(adapter, {"text": text, "out_wav": str(tmp_path / "c.wav"),
                                   "device": "cuda", "timesteps": 10})
    assert by_id["seed"] == _derived_seed(text, "line-0001")
    assert by_index["seed"] == _derived_seed(text, "1")
    assert plain["seed"] == _derived_seed(text)
    assert len({by_id["seed"], by_index["seed"], plain["seed"]}) == 3


def test_adapter_1_1_reads_the_optional_manifest_setting(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V11)
    reply = _run_adapter(adapter, {"text": "多煮一碗。", "out_wav": str(tmp_path / "s.wav"),
                                   "device": "cuda", "timesteps": 10,
                                   "settings": {"seed": 424242}})
    assert reply["seed"] == 424242


def test_adapter_1_0_wire_is_unchanged_for_rollback(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V10)
    out_wav = tmp_path / "legacy.wav"
    reply = _run_adapter(adapter, {"text": "雨這麼大。", "out_wav": str(out_wav),
                                   "device": "cuda", "timesteps": 10})
    assert reply["ok"] is True
    assert sorted(reply["payload"]) == ["device", "out_wav", "text", "timesteps"]
    assert reply["payload"].get("seed") is None


# ---------------------------------------------------------------------------
# Runner: AUDIO_PREP sends the stable seed and records it
# ---------------------------------------------------------------------------


class _FakeRecorder:
    def __init__(self, root: Path) -> None:
        self.scope = nw.RunScope(root)
        self.stages: list[dict] = []

    def record(self, stage: str, payload: dict) -> None:
        self.stages.append({"stage": stage, **payload})


def _workspace(tmp_path: Path) -> tuple[Path, Path, dict]:
    workspace = tmp_path / "job"
    (workspace / "inputs").mkdir(parents=True)
    spec = {"title": "多煮一碗", "dialogue": [
        {"shot": 1, "speaker": "C01", "text": "雨這麼大，先進來躲一下。",
         "text_en": "Rain is heavy."},
        {"shot": 1, "speaker": "C02", "text": "我這單還沒跑完，只是等雨小。",
         "text_en": "Still on a delivery."},
    ]}
    spec_path = workspace / "inputs" / "story_spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return workspace, spec_path, spec


def _fake_dispatch_factory(captured: list[dict], *, echo_seed: bool = True):
    """Stub of production.plugin_dispatch.dispatch with the real call signature.

    P2 added the optional ``candidates`` keyword: the stage passes the deterministic
    candidate chain it discovered.  The stub accepts and records it so the runner's call
    shape stays covered without loading the plugin host.
    """

    def dispatch(data_dir, capability, request, fallback, *, candidates=None):
        captured.append({"request": dict(request), "candidates": candidates})
        out_wav = Path(request["out_wav"])
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        # Non-silent PCM16 whose length tracks the line text (~1.22x the 180 ms/char
        # planning estimate), so the AUDIO_PREP output-sanity gate sees a plausible
        # take instead of a 0.1 s / silent stub.
        rate = 16000
        frames = int(rate * max(0.7, 0.22 * len(str(request.get("text") or ""))))
        with wave.open(str(out_wav), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes((12000).to_bytes(2, "little", signed=True) * frames)
        result = {"ok": True, "wav": str(out_wav), "sha256": _sha256(out_wav),
                  "bytes": out_wav.stat().st_size, "rate": rate, "samples": frames,
                  "generate_s": 0.25}
        if echo_seed:
            result.update({"seed": request["seed"], "seed_source": "request"})
        return {"via": "plugin", "capability": capability, "plugin": "voice.voxcpm2",
                "result": result}
    return dispatch


def _prepare_audio_prep(tmp_path, monkeypatch, *, echo_seed: bool = True,
                        seed_supported: bool = True):
    workspace, spec_path, spec = _workspace(tmp_path)
    story_sha = _sha256(spec_path)
    captured: list[dict] = []
    monkeypatch.setattr(nw.plugin_dispatch, "dispatch",
                        _fake_dispatch_factory(captured, echo_seed=echo_seed))
    monkeypatch.setattr(nw.auto_producer, "_default_audio_prep",
                        lambda job, data_dir: {"total_frames": 48})
    monkeypatch.setattr(nw, "voice_seed_supported", lambda data_dir, plugin_id: seed_supported)
    recorder = _FakeRecorder(tmp_path)
    job = {"job_id": "test-job", "workspace_dir": str(workspace)}
    result = nw.voice_audio_prep_executor(recorder, device="cuda",
                                          timesteps=10)(job, tmp_path / "data")
    return {"result": result, "captured": captured, "recorder": recorder,
            "workspace": workspace, "spec": spec, "story_sha": story_sha}


def test_audio_prep_sends_and_records_the_stable_line_seeds(tmp_path, monkeypatch) -> None:
    prepared = _prepare_audio_prep(tmp_path, monkeypatch)
    story_sha = prepared["story_sha"]
    expected = [nw.dialogue_seed(story_sha, index, cue["text"])
                for index, cue in enumerate(prepared["spec"]["dialogue"])]
    assert [call["request"]["seed"] for call in prepared["captured"]] == expected
    assert [call["request"]["line_id"] for call in prepared["captured"]] == [
        "line-0000", "line-0001"]
    # P2: dispatch receives the stage's discovered candidate chain for every line.  This
    # fixture installs no plugin, so the chain is empty and the runner passes candidates=None.
    assert [call["candidates"] for call in prepared["captured"]] == [None, None]
    voice_tts = prepared["result"]["voice_tts"]
    assert voice_tts["seed_algorithm"] == nw.VOICE_SEED_ALGORITHM
    assert voice_tts["story_spec_sha256"] == story_sha
    assert voice_tts["seed_supported"] is True
    assert voice_tts["seeds_applied"] == 2
    assert [line["seed"] for line in voice_tts["lines"]] == expected
    assert all(line["seed_applied"] is True for line in voice_tts["lines"])
    window = json.loads((prepared["workspace"] / "inputs" / "dialogue_window.json")
                        .read_text(encoding="utf-8"))
    assert [line["index"] for line in window["lines"]] == [0, 1]
    audio = next(stage for stage in prepared["recorder"].stages
                 if stage["stage"] == "AUDIO_PREP")
    assert audio["voice_seeds"] == expected
    assert audio["voice_seed_supported"] is True
    assert audio["voice_seeds_applied"] == 2


def test_audio_prep_fails_closed_when_a_seed_aware_plugin_ignores_the_seed(
        tmp_path, monkeypatch) -> None:
    with pytest.raises(nw.auto_producer.AutoStageError, match="ignored the stable seed"):
        _prepare_audio_prep(tmp_path, monkeypatch, echo_seed=False, seed_supported=True)


def test_audio_prep_legacy_1_0_plugin_records_the_seed_without_requiring_it(
        tmp_path, monkeypatch) -> None:
    prepared = _prepare_audio_prep(tmp_path, monkeypatch, echo_seed=False,
                                   seed_supported=False)
    voice_tts = prepared["result"]["voice_tts"]
    assert voice_tts["seed_supported"] is False
    assert voice_tts["seeds_applied"] == 0
    assert all(line["seed_applied"] is False for line in voice_tts["lines"])
    assert all(isinstance(line["seed"], int) for line in voice_tts["lines"])
