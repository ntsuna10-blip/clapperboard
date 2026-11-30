"""Manifest `output` contract: declared generated-media rate/channels/format.

The optional declarative block is additive to ls5-plugin/1. This module proves three
things:

1. the pre-contract behaviour is byte-identical when no `output` block exists: the
   contract-absent gate result is compared with a golden captured at baseline 7ba9bef;
2. a declaration is validated at install time (types, positive rate/channel enums,
   matching sample_rate/rate) so a typo cannot silently disable the gate;
3. the voice output-sanity gate reads the installed declaration from the registry and
   enforces it against the generated WAV, not just the adapter reply.

The pipeline-level wiring (new-work reads the installed manifest and passes it to the
gate) is covered by tests/test_new_work_production.py::test_output_contract_* .
"""
from __future__ import annotations

import array
import hashlib
import json
import math
from pathlib import Path
import wave

import pytest

from production import output_sanity, plugin_registry

ROOT = Path(__file__).resolve().parents[1]
VOICE_STAGING = ROOT / "plugins-work" / "voice-voxcpm2-v1.1.1"
BASELINE_GOLDEN = (Path(__file__).resolve().parent / "fixtures"
                   / "output-sanity-absent-baseline.json")
TEXT = "最後一碗給你我先走了"


def write_wav(path: Path, *, rate: int = 48000, duration_ms: int = 1760) -> Path:
    frames = rate * duration_ms // 1000
    samples = array.array("h")
    for index in range(frames):
        samples.append(int(12000 * math.sin(2 * math.pi * 220.0 * index / rate)))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())
    return path


def gate(manifest: dict | None, *, rate: int = 48000, report_rate: int | None = None,
         duration_ms: int = 1760, tmp: Path, drop_reply: tuple[str, ...] = ()) -> dict:
    wav = write_wav(tmp / "line-0000.wav", rate=rate, duration_ms=duration_ms)
    frames = rate * duration_ms // 1000
    reply = {"ok": True, "wav": str(wav),
             "rate": report_rate if report_rate is not None else rate,
             "sample_rate": report_rate if report_rate is not None else rate,
             "samples": frames,
             "sha256": hashlib.sha256(wav.read_bytes()).hexdigest()}
    for key in drop_reply:
        reply.pop(key, None)
    return output_sanity.evaluate_voice_prep(
        lines=[{"index": 0, "shot": 1, "wav": str(wav), "text": TEXT, "reply": reply}],
        plan_ms_by_shot={1: 2000}, voice_manifest=manifest)


def staging_manifest() -> dict:
    return json.loads((VOICE_STAGING / "manifest.json").read_text(encoding="utf-8"))


def media_contract(*, sample_rate=48000, rate=48000, channels=1, fmt="wav") -> dict:
    return {
        "type": "object",
        "required": ["ok", "wav", "sample_rate", "samples", "sha256"],
        "properties": {
            "ok": {"type": "boolean"},
            "wav": {"type": "string"},
            "sample_rate": {"type": "integer", "enum": [sample_rate]},
            "rate": {"type": "integer", "enum": [rate]},
            "channels": {"type": "integer", "enum": [channels]},
            "format": {"type": "string", "enum": [fmt]},
            "samples": {"type": "integer"},
            "sha256": {"type": "string"},
        },
    }


# ---------------------------------------------------------------------------
# Staging manifest declaration
# ---------------------------------------------------------------------------

def test_staging_voice_manifest_declares_the_48k_media_contract():
    manifest = plugin_registry.validate_manifest(staging_manifest())
    contract = manifest["output"]
    assert contract["type"] == "object"
    assert contract["properties"]["sample_rate"]["enum"] == [48000]
    assert contract["properties"]["rate"]["enum"] == [48000]
    assert contract["properties"]["channels"]["enum"] == [1]
    assert contract["properties"]["format"]["enum"] == ["wav"]
    assert set(contract["required"]) == {"ok", "wav", "sample_rate", "samples", "sha256"}


def test_pre_contract_manifest_without_output_still_validates():
    raw = staging_manifest()
    raw.pop("output")
    clean = plugin_registry.validate_manifest(raw)
    assert "output" not in clean
    assert clean["id"] == "voice.voxcpm2" and clean["version"] == "1.1.1"


# ---------------------------------------------------------------------------
# Install-time validation of the declared media fields
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mutate,message", [
    (lambda c: c["properties"]["sample_rate"].update(enum=["48000"]),
     "must be integers"),
    (lambda c: c["properties"]["channels"].update(enum=[0]),
     "channels"),
    (lambda c: c["properties"]["format"].update(type="integer"),
     "must declare type string"),
    (lambda c: c["properties"]["rate"].update(enum=[44100]),
     "sample_rate and rate enums must agree"),
])
def test_registry_rejects_invalid_media_declarations(mutate, message):
    raw = staging_manifest()
    mutate(raw["output"])
    with pytest.raises(plugin_registry.PluginError, match=message):
        plugin_registry.validate_manifest(raw)


def test_registry_accepts_a_generic_reply_schema_without_media_fields():
    manifest = plugin_registry.validate_manifest({
        **staging_manifest(), "output": {
            "type": "object", "required": ["ok"],
            "properties": {"ok": {"type": "boolean"}}}})
    assert manifest["output"]["required"] == ["ok"]


# ---------------------------------------------------------------------------
# Installed manifest -> gate enforcement
# ---------------------------------------------------------------------------

def test_install_records_the_contract_and_gate_enforces_it(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_STAGING)
    installed = plugin_registry.installed_manifest(data, "voice.voxcpm2")
    assert installed["output"]["properties"]["sample_rate"]["enum"] == [48000]

    mismatch = gate(installed, rate=44100, tmp=tmp_path)
    assert mismatch["ok"] is False
    assert "AUDIO_REPLY_CONTRACT_VIOLATION" in mismatch["hard_failures"]
    assert mismatch["manifest"]["output_contract"] == "present"
    assert mismatch["manifest"]["required"] == ["ok", "wav", "sample_rate", "samples",
                                                "sha256"]
    assert mismatch["manifest"]["declared"] == {
        "sample_rate": [48000], "rate": [48000], "channels": [1], "format": ["wav"]}
    assert output_sanity.failure_reason(mismatch) == "AUDIO_RATE_CONTRACT"
    fields = {row["field"] for row in mismatch["findings"] if row["severity"] == "hard"}
    assert {"sample_rate", "rate", "header.sample_rate"} <= fields


def test_matching_generated_media_passes_the_declared_contract(tmp_path):
    data = tmp_path / "data"
    plugin_registry.install(data, VOICE_STAGING)
    result = gate(plugin_registry.installed_manifest(data, "voice.voxcpm2"),
                  rate=48000, tmp=tmp_path)
    assert result["ok"] is True
    assert result["hard_failures"] == []
    assert "AUDIO_REPLY_CONTRACT_VIOLATION" not in result["advisories"]
    assert result["manifest"]["output_contract"] == "present"


def test_channel_and_format_declarations_are_enforced(tmp_path):
    contract = media_contract(channels=2, fmt="flac")
    result = gate({"output": contract}, tmp=tmp_path)
    assert result["ok"] is False
    fields = {row["field"] for row in result["findings"] if row["severity"] == "hard"}
    assert {"header.channels", "format"} <= fields


def test_declared_required_reply_fields_are_enforced(tmp_path):
    result = gate({"output": media_contract()}, tmp=tmp_path, drop_reply=("sha256",))
    assert result["ok"] is False
    assert "AUDIO_REPLY_CONTRACT_MISSING" in result["hard_failures"]


# ---------------------------------------------------------------------------
# Additivity: no output block -> the baseline bytes, unchanged
# ---------------------------------------------------------------------------

def test_contract_absent_gate_result_is_identical_to_the_baseline_golden(tmp_path):
    golden = json.loads(BASELINE_GOLDEN.read_text(encoding="utf-8"))
    assert golden["head"].startswith("7ba9bef")
    wav = write_wav(tmp_path / "line-0000.wav")
    frames = 48000 * 1760 // 1000
    line = {"index": 0, "shot": 1, "wav": str(wav), "text": TEXT,
            "reply": {"ok": True, "rate": 48000, "sample_rate": 48000,
                      "samples": frames,
                      "sha256": hashlib.sha256(wav.read_bytes()).hexdigest()}}

    def transcriber(path: Path, language: str) -> dict:
        assert language == "zh"
        return {"ok": True, "language": "zh",
                "segments": [{"start": 0.0, "end": 1.0, "text": TEXT}]}

    original = output_sanity._now
    output_sanity._now = lambda: "2026-11-30T00:00:00+00:00"
    try:
        result = output_sanity.evaluate_voice_prep(
            lines=[line], plan_ms_by_shot={1: 2000}, voice_manifest={},
            transcriber=transcriber, asr_skip_reason=None)
    finally:
        output_sanity._now = original
    normalised = json.loads(json.dumps(result, ensure_ascii=False)
                            .replace(str(tmp_path).replace("\\", "\\\\"),
                                     "<fixture>"))
    assert normalised == golden["result"]
