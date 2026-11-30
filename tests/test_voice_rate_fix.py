"""VoxCPM2 WAV sample-rate fix (plugin 1.1.1): rate resolution and wire compatibility.

1.1.0 wrote the model's 48 kHz decode waveform into a 16 kHz WAV header
(`getattr(model.sample_rate, 0) or 16000`; the voxcpm.VoxCPM wrapper has no rate
attribute), so takes played 3x slow/low and local ASR could not transcribe them.  1.1.1
resolves `model.tts_model.sample_rate` first, then `model.sample_rate`, then the VoxCPM2
default 48000 and never falls back to 16000.  These tests cover the resolution order, the
absence of a 16 kHz fallback, the rate actually written into the WAV by `worker.main`,
the explicit override path, and the unchanged 1.0.0/1.1.0 wire through the real adapter
script (stub worker, no model load).
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import types
import wave

import numpy as np

from production import plugin_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_V10 = REPO_ROOT / "plugins-work" / "voice-voxcpm2-v1.0"
PLUGIN_V11 = REPO_ROOT / "plugins-work" / "voice-voxcpm2-v1.1"
PLUGIN_V111 = REPO_ROOT / "plugins-work" / "voice-voxcpm2-v1.1.1"

STUB_WORKER = '''\
import json
import sys
import wave

request = json.loads(sys.stdin.read() or "{}")
out = request["out_wav"]
rate = 48000
with wave.open(out, "wb") as handle:
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(rate)
    handle.writeframes(bytes(4800 * 2))
print(json.dumps({"ok": True, "wav": out, "rate": rate, "sample_rate": rate,
                  "sample_rate_source": "tts_model", "samples": 4800,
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


def _wav_rate(path: Path) -> tuple[int, int]:
    with wave.open(str(path), "rb") as handle:
        return handle.getframerate(), handle.getnframes()


def _derived_seed(text: str, line_id: str = "") -> int:
    material = f"{line_id}\x00{text}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest(), "big") % 2 ** 31


def _fake_model(*, tts_rate=None, model_rate=None, tts_model_none: bool = False):
    model = types.SimpleNamespace()
    if tts_model_none:
        model.tts_model = None
    elif tts_rate is not None:
        model.tts_model = types.SimpleNamespace(sample_rate=tts_rate)
    if model_rate is not None:
        model.sample_rate = model_rate
    model.generate = lambda **kwargs: np.linspace(-0.5, 0.5, 4800, dtype=np.float32)
    return model


def _main_worker(worker, monkeypatch, capsys, request: dict, tmp_path: Path) -> dict:
    class _FakeCuda:
        @staticmethod
        def is_available() -> bool:
            return False

    fake_torch = types.ModuleType("torch")
    fake_torch.__version__ = "2.11.0+cu130"
    fake_torch.cuda = _FakeCuda
    fake_torch.manual_seed = lambda seed: None

    class _FakeVoxCPM:
        @classmethod
        def from_pretrained(cls, *args, **kwargs):
            return _fake_model(tts_rate=48000)

    fake_voxcpm = types.ModuleType("voxcpm")
    fake_voxcpm.VoxCPM = _FakeVoxCPM
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "voxcpm", fake_voxcpm)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert worker.main() == 0
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# Worker rate resolution
# ---------------------------------------------------------------------------


def test_worker_rate_prefers_tts_model_sample_rate() -> None:
    worker = _load_module(PLUGIN_V111 / "worker.py", "voice_worker_v111")
    # model-level 16000 must never win over the VoxCPM2 decode rate
    model = _fake_model(tts_rate=48000, model_rate=16000)
    assert worker.resolve_sample_rate(model) == (48000, "tts_model")


def test_worker_rate_falls_back_to_model_level_sample_rate() -> None:
    worker = _load_module(PLUGIN_V111 / "worker.py", "voice_worker_v111")
    model = _fake_model(tts_model_none=True, model_rate=24000)
    assert worker.resolve_sample_rate(model) == (24000, "model")


def test_worker_rate_explicit_override_wins() -> None:
    worker = _load_module(PLUGIN_V111 / "worker.py", "voice_worker_v111")
    model = _fake_model(tts_rate=48000)
    assert worker.resolve_sample_rate(model, 44100) == (44100, "request")
    assert worker.resolve_sample_rate(model, 48000) == (48000, "request")


def test_worker_rate_never_falls_back_to_16k() -> None:
    worker = _load_module(PLUGIN_V111 / "worker.py", "voice_worker_v111")
    # voxcpm.VoxCPM wrapper has no rate attribute at all: 1.1.0 returned 16000 here.
    assert worker.resolve_sample_rate(_fake_model()) == (48000, "default")
    # unusable values are ignored rather than becoming a 16 kHz header
    for bad in (0, -1, True, "48000", 1, 8000 - 1, 192000 + 1, 10 ** 9):
        assert worker.resolve_sample_rate(_fake_model(), bad) == (48000, "default")
        assert worker.resolve_sample_rate(_fake_model(tts_rate=48000), bad) == (
            48000, "tts_model")
    assert worker.VOXCPM2_DEFAULT_SAMPLE_RATE == 48000
    assert worker.resolve_sample_rate(_fake_model(tts_rate=16000)) == (16000, "tts_model")


def test_worker_main_writes_the_resolved_rate_without_resampling(
        tmp_path, monkeypatch, capsys) -> None:
    worker = _load_module(PLUGIN_V111 / "worker.py", "voice_worker_v111")
    out_wav = tmp_path / "line-0.wav"
    reply = _main_worker(worker, monkeypatch, capsys,
                         {"text": "雨這麼大，先進來躲一下。", "out_wav": str(out_wav),
                          "device": "cuda", "timesteps": 10}, tmp_path)
    assert reply["ok"] is True
    assert reply["rate"] == reply["sample_rate"] == 48000
    assert reply["sample_rate_source"] == "tts_model"
    rate, frames = _wav_rate(out_wav)
    assert rate == 48000
    # the 0.1 s fake waveform is 4800 samples either way: the rate is labelled, not resampled
    assert frames == reply["samples"] == 4800


def test_worker_main_honours_an_explicit_rate_override(tmp_path, monkeypatch, capsys) -> None:
    worker = _load_module(PLUGIN_V111 / "worker.py", "voice_worker_v111")
    out_wav = tmp_path / "diagnostic.wav"
    reply = _main_worker(worker, monkeypatch, capsys,
                         {"text": "多煮一碗。", "out_wav": str(out_wav),
                          "sample_rate": 44100}, tmp_path)
    assert (reply["rate"], reply["sample_rate_source"]) == (44100, "request")
    assert _wav_rate(out_wav)[0] == 44100


# ---------------------------------------------------------------------------
# 1.1.1 manifest keeps 1.0.0/1.1.0 semantics for rollback
# ---------------------------------------------------------------------------


def test_manifest_1_1_1_is_valid_and_adds_no_effective_default() -> None:
    clean10 = plugin_registry.validate_manifest(_manifest(PLUGIN_V10))
    clean11 = plugin_registry.validate_manifest(_manifest(PLUGIN_V11))
    clean111 = plugin_registry.validate_manifest(_manifest(PLUGIN_V111))
    assert clean111["version"] == "1.1.1"
    assert clean10["id"] == clean11["id"] == clean111["id"] == "voice.voxcpm2"
    assert clean111["capabilities"] == ["voice.voxcpm2_local"]
    assert clean111["source"]["path"] == "plugins-work/voice-voxcpm2-v1.1.1"
    props = clean111["settings"]["schema"]["properties"]
    assert "seed" not in clean10["settings"]["schema"]["properties"]
    assert props["seed"] == {"type": "integer"}
    assert props["sample_rate"]["type"] == "integer"
    assert "default" not in props["seed"]
    assert "default" not in props["sample_rate"]
    assert plugin_registry._defaults(clean111) == plugin_registry._defaults(clean10)
    # rollback copies stay untouched and valid
    for version_dir, version in ((PLUGIN_V10, "1.0.0"), (PLUGIN_V11, "1.1.0")):
        assert version_dir.is_dir()
        assert _manifest(version_dir)["version"] == version
    assert PLUGIN_V111.is_dir()


# ---------------------------------------------------------------------------
# Wire compatibility through the real adapter script + stub worker
# ---------------------------------------------------------------------------


def test_adapter_1_1_1_keeps_the_1_1_0_wire_when_no_rate_is_given(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V111)
    text = "這碗是多煮的，丟掉也可惜。"
    reply = _run_adapter(adapter, {"text": text, "out_wav": str(tmp_path / "line.wav"),
                                   "device": "cuda", "timesteps": 10,
                                   "seed": 123456789, "line_id": "line-0002"})
    assert reply["ok"] is True
    assert sorted(reply["payload"]) == ["device", "line_id", "out_wav", "seed",
                                       "seed_source", "text", "timesteps"]
    assert reply["payload"]["seed"] == 123456789
    assert reply["payload"]["line_id"] == "line-0002"
    assert reply["sample_rate"] == 48000
    assert reply["sample_rate_source"] == "tts_model"


def test_adapter_1_1_1_forwards_a_validated_rate_override(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V111)
    reply = _run_adapter(adapter, {"text": "多煮一碗。", "out_wav": str(tmp_path / "a.wav"),
                                   "sample_rate": 44100})
    assert reply["payload"]["sample_rate"] == 44100
    by_settings = _run_adapter(adapter, {
        "text": "多煮一碗。", "out_wav": str(tmp_path / "b.wav"),
        "settings": {"sample_rate": 48000}})
    assert by_settings["payload"]["sample_rate"] == 48000
    # an explicit request rate outranks the stored setting
    both = _run_adapter(adapter, {
        "text": "多煮一碗。", "out_wav": str(tmp_path / "c.wav"),
        "sample_rate": 24000, "settings": {"sample_rate": 48000}})
    assert both["payload"]["sample_rate"] == 24000


def test_adapter_1_1_1_rejects_an_unusable_rate_override(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V111)
    for bad in (16000 // 3, 100, True, "48000"):
        reply = _run_adapter(adapter, {"text": "多煮一碗。",
                                       "out_wav": str(tmp_path / "bad.wav"),
                                       "sample_rate": bad})
        assert reply["ok"] is False
        assert reply["failure"] == "protocol_error"


def test_adapter_1_1_1_still_accepts_a_1_0_0_wire_request(tmp_path) -> None:
    adapter = _install_adapter(tmp_path, PLUGIN_V111)
    text = "雨這麼大。"
    reply = _run_adapter(adapter, {"text": text, "out_wav": str(tmp_path / "v10.wav"),
                                   "device": "cuda", "timesteps": 10})
    assert reply["ok"] is True
    assert reply["seed"] == _derived_seed(text)
    assert "sample_rate" not in reply["payload"]
    assert reply["payload"]["device"] == "cuda"
