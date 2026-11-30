"""Deterministic output-sanity gate: the 16 kHz-mislabelled voice failure class.

The gate cross-checks three deterministic signals the old delivery verdict never
compared: text -> expected speech duration, director plan -> dialogue window, and
the plugin reply's WAV rate/sample count -> the file's actual header. A local-ASR
recognition check is optional and only fails closed when every line is
unintelligible. All tests are hermetic: WAVs are synthesized and ASR is injected.
"""
from __future__ import annotations

import json
from pathlib import Path
import wave

from production import output_sanity

# One line of the real acceptance story (quality-freeze 20261130); 12 chars.
TEXT_12 = "雨這麼大，先進來躲一下。"
TEXTS = ["雨這麼大，先進來躲一下。", "我這單還沒跑完，只是等雨小。",
         "這碗是多煮的，丟掉也可惜。", "……下次換我請。"]
# Transcripts the installed faster-whisper measured for the real takes (RESULT-final-master).
CLEAN_TRANSCRIPTS = ["你們這麼大 先你來補一下", "我這單還沒跑完,只是等於小。",
                     "這碗是多煮的丟掉也可惜", "下次溫和清"]
MASTER_TRANSCRIPTS = ["你們這麼大 先你來補一下", "我這單還沒跑完,只是等於小",
                      "这碗是多煮的丢掉也可惜", "好,我們下節目了"]
OLD_16K_TRANSCRIPTS = ["哈 哈 哈 哈", "超級狠狠狠狠狠狠", "沒人看過我", "阿彌陀佛"]


def write_wav(path: Path, *, rate: int, duration_ms: int, silence_ms: int = 0,
              amplitude: int = 12000) -> Path:
    """Constant-amplitude PCM16 mono WAV: non-silent, so speech extent == raw."""
    frames = int(round(rate * duration_ms / 1000))
    payload = amplitude.to_bytes(2, "little", signed=True) * frames
    payload += bytes(int(round(rate * silence_ms / 1000)) * 2)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(payload)
    return path


def line(index: int, shot: int, wav: Path, text: str, *, rate: int,
         samples: int | None = None, report_rate: bool = True,
         reply_overrides: dict | None = None) -> dict:
    reply = {"ok": True}
    if report_rate:
        reply["sample_rate"] = rate
        reply["rate"] = rate
    if samples is not None:
        reply["samples"] = samples
    if reply_overrides:
        reply.update(reply_overrides)
    return {"index": index, "shot": shot, "wav": str(wav), "text": text,
            "reply": {key: value for key, value in reply.items()
                      if value is not None}}


def transcriber_for(transcripts: list[str]):
    by_name = {f"line-{index:04d}.wav": heard
               for index, heard in enumerate(transcripts)}

    def transcribe(wav: Path, language: str) -> dict:
        assert language == "zh"
        heard = by_name.get(Path(wav).name, "")
        return {"ok": True, "language": "zh", "segments":
                [{"start": 0.0, "end": 1.0, "text": heard}]}

    return transcribe


def codes(result: dict, severity: str | None = None) -> list[str]:
    return [row["code"] for row in result["findings"]
            if severity is None or row["severity"] == severity]


def valid_take(tmp_path: Path, *, transcripts: list[str] | None = None,
               plan: dict[int, int] | None = None) -> dict:
    """The real 1.1.1 take1 numbers: 48 kHz, 2 shots, 4 lines."""
    durations = [1741, 3242, 2644, 1310]
    shots = [1, 1, 2, 2]
    lines = []
    for index, (text, shot, duration) in enumerate(zip(TEXTS, shots, durations)):
        wav = write_wav(tmp_path / f"line-{index:04d}.wav", rate=48000,
                        duration_ms=duration)
        frames = 48000 * duration // 1000
        lines.append(line(index, shot, wav, text, rate=48000, samples=frames))
    return output_sanity.evaluate_voice_prep(
        lines=lines, plan_ms_by_shot=plan or {1: 5730, 2: 4830},
        voice_manifest={},
        transcriber=transcriber_for(transcripts) if transcripts else None,
        asr_skip_reason=None if transcripts else "ASR not installed")


# ---------------------------------------------------------------------------
# WAV header vs plugin reply
# ---------------------------------------------------------------------------

def test_rate_contract_rejects_header_mismatch(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=16000, duration_ms=1760)
    frames = 16000 * 1760 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames)],
        voice_manifest={})
    assert result["ok"] is False
    assert "AUDIO_RATE_MISMATCH" in result["hard_failures"]
    finding = next(row for row in result["findings"]
                   if row["code"] == "AUDIO_RATE_MISMATCH")
    assert finding["severity"] == "hard"
    assert finding["field"] == "sample_rate"
    assert finding["expected"] == 48000
    assert finding["actual"] == 16000
    assert finding["file"] == str(wav)
    assert result["lines"][0]["header_rate"] == 16000
    assert result["lines"][0]["reported_rate"] == 48000
    assert output_sanity.failure_reason(result) == "AUDIO_RATE_CONTRACT"


def test_rate_contract_accepts_matching_header(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=1760)
    frames = 48000 * 1760 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames)],
        voice_manifest={})
    assert result["ok"] is True
    assert result["hard_failures"] == []
    assert result["lines"][0]["speech_ratio"] == 0.815


def test_sample_count_mismatch_is_hard(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=1760)
    frames = 48000 * 1760 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames + 480)],
        voice_manifest={})
    assert result["ok"] is False
    assert "AUDIO_SAMPLE_COUNT_MISMATCH" in result["hard_failures"]


def test_unreadable_wav_fails_closed(tmp_path):
    missing = tmp_path / "missing.wav"
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, missing, TEXT_12, rate=48000)], voice_manifest={})
    assert result["ok"] is False
    assert "AUDIO_WAV_INVALID" in result["hard_failures"]
    assert output_sanity.failure_reason(result) == "AUDIO_WAV_INVALID"


# ---------------------------------------------------------------------------
# Manifest output contract (present / absent)
# ---------------------------------------------------------------------------

def test_manifest_output_contract_requires_declared_fields(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=1760)
    frames = 48000 * 1760 // 1000
    manifest = {"output": {
        "type": "object", "required": ["ok", "sample_rate", "sha256"],
        "properties": {"ok": {"type": "boolean"},
                       "sample_rate": {"type": "integer"},
                       "sha256": {"type": "string"}}}}
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames,
                    report_rate=False, reply_overrides={"rate": 48000})],
        voice_manifest=manifest)
    assert result["ok"] is False
    assert "AUDIO_REPLY_CONTRACT_MISSING" in result["hard_failures"]
    assert result["manifest"]["output_contract"] == "present"
    assert result["manifest"]["required"] == ["ok", "sample_rate", "sha256"]


def test_manifest_output_contract_enum_is_enforced_on_header(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=44100, duration_ms=1760)
    frames = 44100 * 1760 // 1000
    manifest = {"output": {
        "type": "object", "required": ["ok", "sample_rate"],
        "properties": {"sample_rate": {"type": "integer", "enum": [48000]}}}}
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=44100, samples=frames)],
        voice_manifest=manifest)
    assert result["ok"] is False
    assert "AUDIO_REPLY_CONTRACT_VIOLATION" in result["hard_failures"]


def test_manifest_contract_absent_is_advisory_only(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=1760)
    frames = 48000 * 1760 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames)],
        voice_manifest=None)
    assert result["ok"] is True
    assert "AUDIO_MANIFEST_CONTRACT_ABSENT" in result["advisories"]
    assert result["manifest"]["output_contract"] == "absent"


# ---------------------------------------------------------------------------
# Text budget and dialogue window vs director plan
# ---------------------------------------------------------------------------

def test_duration_budget_rejects_three_times_slow_line(tmp_path):
    # The real 1.0.0 shape: 12 chars, 5280 ms at a 16 kHz header (2.44x of 2160 ms).
    wav = write_wav(tmp_path / "line.wav", rate=16000, duration_ms=5280)
    frames = 16000 * 5280 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=16000, samples=frames)],
        voice_manifest={})
    assert result["ok"] is False
    finding = next(row for row in result["findings"]
                   if row["code"] == "AUDIO_DURATION_SUSPECT")
    assert finding["expected"] == 2160
    assert finding["actual"] == 5280
    assert result["lines"][0]["speech_ratio"] == 2.444
    assert output_sanity.failure_reason(result) == "AUDIO_DURATION_SUSPECT"


def test_duration_budget_accepts_valid_1_1_1_line(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=1760)
    frames = 48000 * 1760 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames)],
        voice_manifest={})
    assert result["ok"] is True
    assert result["hard_failures"] == []


def test_duration_budget_rejects_half_speed_line(tmp_path):
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=600)
    frames = 48000 * 600 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, TEXT_12, rate=48000, samples=frames)],
        voice_manifest={})
    assert result["ok"] is False
    assert "AUDIO_DURATION_SUSPECT" in result["hard_failures"]


def test_speech_budget_rejects_dialogue_window_over_plan(tmp_path):
    # Two 12-char lines (1800 ms each = 0.83x budget, individually fine) but the
    # director planned only 2000 ms for the shot: window is 1.8x the plan.
    lines = []
    for index in range(2):
        wav = write_wav(tmp_path / f"line-{index:04d}.wav", rate=48000,
                        duration_ms=1800)
        frames = 48000 * 1800 // 1000
        lines.append(line(index, 1, wav, TEXT_12, rate=48000, samples=frames))
    result = output_sanity.evaluate_voice_prep(
        lines=lines, plan_ms_by_shot={1: 2000}, voice_manifest={})
    assert result["ok"] is False
    assert "AUDIO_WINDOW_OVER_PLAN" in result["hard_failures"]
    assert result["hard_failures"] == ["AUDIO_WINDOW_OVER_PLAN"]
    assert result["window"]["shots"]["1"]["speech_ratio"] == 1.8


def test_short_dialogue_window_against_action_heavy_plan_is_not_hard(tmp_path):
    # A 6-char line (900 ms, 0.83x budget) in a 5730 ms action shot is legitimate:
    # the window is far below the plan, which must never fail.
    wav = write_wav(tmp_path / "line.wav", rate=48000, duration_ms=900)
    frames = 48000 * 900 // 1000
    result = output_sanity.evaluate_voice_prep(
        lines=[line(0, 1, wav, "湯要趁熱。", rate=48000, samples=frames)],
        plan_ms_by_shot={1: 5730}, voice_manifest={})
    assert result["ok"] is True
    assert "AUDIO_WINDOW_OVER_PLAN" not in result["hard_failures"]


# ---------------------------------------------------------------------------
# Local-ASR recognition (injected; no ASR plugin needed)
# ---------------------------------------------------------------------------

def test_recognition_gate_records_similarity(tmp_path):
    result = valid_take(tmp_path, transcripts=CLEAN_TRANSCRIPTS)
    assert result["ok"] is True
    recognition = result["recognition"]
    assert recognition["status"] == "passed"
    assert [round(row["similarity"], 3) for row in recognition["per_line"]] == [
        0.667, 0.917, 1.0, 0.4]
    assert recognition["mean"] == 0.746
    assert recognition["max"] == 1.0
    assert recognition["low_lines"] == []
    summary = output_sanity.summary(result)
    assert summary["recognition"]["mean"] == 0.746
    assert len(summary["recognition"]["per_line"]) == 4


def test_recognition_gate_does_not_fail_a_good_master_with_one_short_line(tmp_path):
    # b03b6f51 measured master transcripts: 0.667 / 0.917 / 1.0 / 0.167; the short
    # line 3 hallucination (0.182 in the original evidence) must not reject the take.
    result = valid_take(tmp_path, transcripts=MASTER_TRANSCRIPTS)
    assert result["ok"] is True
    recognition = result["recognition"]
    assert recognition["status"] == "passed"
    assert recognition["max"] == 1.0
    assert recognition["mean"] == 0.688
    assert recognition["low_lines"] == [3]
    assert "AUDIO_RECOGNITION_WEAK" not in result["advisories"]


def test_recognition_gate_rejects_unintelligible_max_similarity(tmp_path):
    result = valid_take(tmp_path, transcripts=["zzzz"] * 4)
    assert result["ok"] is False
    assert "AUDIO_RECOGNITION_LOW" in result["hard_failures"]
    recognition = result["recognition"]
    assert recognition["status"] == "failed"
    assert recognition["mean"] == 0.0
    assert recognition["max"] == 0.0
    assert output_sanity.failure_reason(result) == "AUDIO_RECOGNITION_LOW"


def test_recognition_gate_is_advisory_between_weak_and_fail(tmp_path):
    # One recognizable line (0.667) lifts max above the fail band, so a partly
    # hallucinated take is an advisory, not a rejection.
    transcripts = ["你們這麼大 先你來補一下", "zzzz", "zzzz", "zzzz"]
    result = valid_take(tmp_path, transcripts=transcripts)
    assert result["ok"] is True
    assert result["recognition"]["status"] == "advisory"
    assert "AUDIO_RECOGNITION_WEAK" in result["advisories"]


def test_asr_unavailable_records_skipped_not_failure(tmp_path):
    result = valid_take(tmp_path, transcripts=None)
    assert result["ok"] is True
    assert result["recognition"]["status"] == "skipped"
    assert result["recognition"]["available"] is False
    assert result["recognition"]["mean"] is None
    assert "AUDIO_RECOGNITION_SKIPPED" in result["advisories"]


def test_asr_error_records_partial_and_does_not_fail(tmp_path):
    calls = {"count": 0}

    def flaky(wav: Path, language: str) -> dict:
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("ASR worker timeout")
        return {"ok": True, "segments": [{"text": "你們這麼大 先你來補一下"}]}

    wavs = []
    for index, text in enumerate(TEXTS):
        wavs.append(write_wav(tmp_path / f"line-{index:04d}.wav", rate=48000,
                             duration_ms=[1741, 3242, 2644, 1310][index]))
    lines = [line(index, 1 if index < 2 else 2, wav, TEXTS[index], rate=48000)
             for index, wav in enumerate(wavs)]
    result = output_sanity.evaluate_voice_prep(lines=lines, voice_manifest={},
                                              transcriber=flaky)
    assert result["ok"] is True
    assert result["recognition"]["status"] == "partial"
    assert len(result["recognition"]["errors"]) == 1
    assert "AUDIO_RECOGNITION_PARTIAL" in result["advisories"]


def test_no_voice_lines_keeps_no_gate_behaviour(tmp_path):
    result = output_sanity.evaluate_voice_prep(lines=[], voice_manifest={})
    assert result["ok"] is True
    assert result["status"] == "skipped"
    assert "AUDIO_SANITY_NO_VOICE" in result["advisories"]


def test_asr_gate_env_flag(monkeypatch):
    monkeypatch.delenv(output_sanity.ASR_GATE_ENV, raising=False)
    assert output_sanity.asr_gate_enabled() is True
    monkeypatch.setenv(output_sanity.ASR_GATE_ENV, "0")
    assert output_sanity.asr_gate_enabled() is False


def test_resolve_transcriber_reports_missing_plugin(tmp_path):
    transcriber, reason = output_sanity.resolve_transcriber(tmp_path, enabled=True)
    assert transcriber is None
    assert "not installed" in reason


# ---------------------------------------------------------------------------
# Whole valid take and master duration (reusable by the delivery verdict slice)
# ---------------------------------------------------------------------------

def test_valid_1_1_1_take_passes_every_check(tmp_path):
    result = valid_take(tmp_path, transcripts=CLEAN_TRANSCRIPTS)
    assert result["ok"] is True
    assert result["status"] == "pass"
    assert result["hard_failures"] == []
    assert [row["speech_ratio"] for row in result["lines"]] == [0.806, 1.287, 1.13, 0.91]
    assert result["window"]["shots"]["1"]["speech_ratio"] == 0.87
    assert result["window"]["shots"]["2"]["speech_ratio"] == 0.819
    assert result["recognition"]["status"] == "passed"


def test_master_duration_flags_the_mislabelled_take():
    old = output_sanity.evaluate_master_duration(
        actual_ms=19500, plan_ms_by_shot={1: 3400, 2: 3040}, label="old master")
    assert old["ok"] is False
    assert old["ratio"] == 3.028
    assert old["hard_failures"] == ["AUDIO_MASTER_DURATION_SUSPECT"]
    new = output_sanity.evaluate_master_duration(
        actual_ms=10583, plan_ms_by_shot={1: 5730, 2: 4830}, label="b03b6f51")
    assert new["ok"] is True
    assert new["ratio"] == 1.002


def test_load_plan_ms_by_shot_reads_director_plan(tmp_path):
    plan_path = tmp_path / "director_plan.json"
    plan_path.write_text(json.dumps({"shots": [
        {"shot_id": "S01", "duration_ms": 5730},
        {"shot_id": "S02", "duration_ms": 4830}]}), encoding="utf-8")
    assert output_sanity.load_plan_ms_by_shot(plan_path) == {1: 5730, 2: 4830}
    assert output_sanity.load_plan_ms_by_shot(tmp_path / "absent.json") == {}


# ---------------------------------------------------------------------------
# Pre-approved audio contract (scheduled chain: reused P0 Microsoft TTS recordings)
# ---------------------------------------------------------------------------


def relabel_wav_rate(path: Path, rate: int) -> Path:
    """Keep the PCM payload but rewrite the WAV header rate (the old 16 kHz defect)."""
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        payload = handle.readframes(handle.getnframes())
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(payload)
    return path


PRE_APPROVED_TEXTS = ["這張牌，等六點。", "鐘照走，牌我留著。"]
PRE_APPROVED_TRANSCRIPTS = ["這張牌等六點。", "鐘照走，牌我留著。"]


def pre_approved(tmp_path: Path, *, transcripts: list[str] | None = None,
                 transcriber=None, skip_reason: str | None = None,
                 take_rate: int = 48000, declared_samples: int | None = None,
                 relabel_take: tuple[int, int] | None = None,
                 master: dict | None = None) -> dict:
    """The approved P0 audio shape: two 48 kHz takes, a 1 s soundtrack, a 48 kHz mix."""
    takes = []
    durations = [100, 120]
    for index, (text, duration) in enumerate(zip(PRE_APPROVED_TEXTS, durations)):
        wav = write_wav(tmp_path / f"line-{index:04d}.wav", rate=take_rate,
                        duration_ms=duration)
        frames = int(round(take_rate * duration / 1000))
        takes.append({"index": index, "shot": index + 2, "wav": str(wav),
                      "expected_ms": duration,
                      "declared_samples": frames if declared_samples is None
                      else declared_samples,
                      "text": text})
    if relabel_take is not None:
        index, header_rate = relabel_take
        relabel_wav_rate(Path(takes[index]["wav"]), header_rate)
    soundtrack = write_wav(tmp_path / "soundtrack.wav", rate=48000, duration_ms=1000)
    if transcripts is not None:
        transcriber = transcriber_for(transcripts)
    return output_sanity.evaluate_pre_approved_audio(
        takes=takes, soundtrack={"wav": str(soundtrack)},
        master_audio=master or {"sample_rate": 48000, "channels": 1, "frames": 48000,
                                "duration_ms": 1000,
                                "source": "decoded master audio"},
        transcriber=transcriber, asr_skip_reason=skip_reason)


def test_pre_approved_audio_accepts_valid_48k_bundle(tmp_path):
    result = pre_approved(tmp_path, transcripts=PRE_APPROVED_TRANSCRIPTS)
    assert result["schema"] == "ls5-output-sanity/1"
    assert result["mode"] == "pre_approved"
    assert result["ok"] is True
    assert result["status"] == "pass"
    assert result["hard_failures"] == []
    assert [row["header_rate"] for row in result["takes"]] == [48000, 48000]
    assert [row["duration_ms"] for row in result["takes"]] == [100, 120]
    assert result["soundtrack"]["header"]["rate"] == 48000
    assert result["master_audio"]["duration_ms"] == 1000
    assert result["master_audio"]["duration_delta_ms"] == 0
    # Pre-approved recognition is evidence, never a gate.
    assert result["recognition"]["status"] == "passed"
    assert result["recognition"]["mode"] == "advisory"
    assert result["recognition"]["gate"] == "advisory"


def test_pre_approved_audio_mislabelled_16k_take_fails_closed(tmp_path):
    result = pre_approved(tmp_path, relabel_take=(0, 16000))
    assert result["ok"] is False
    assert result["status"] == "fail"
    assert "AUDIO_RATE_MISMATCH" in result["hard_failures"]
    finding = next(row for row in result["findings"]
                   if row["code"] == "AUDIO_RATE_MISMATCH")
    assert finding["severity"] == "hard"
    assert finding["expected"] == 48000 and finding["actual"] == 16000
    assert output_sanity.failure_reason(result) == "AUDIO_RATE_CONTRACT"


def test_pre_approved_audio_master_duration_mismatch_fails_closed(tmp_path):
    master = {"sample_rate": 48000, "channels": 1, "frames": 144000,
              "duration_ms": 3000, "source": "decoded master audio"}
    result = pre_approved(tmp_path, master=master)
    assert result["ok"] is False
    assert "AUDIO_DURATION_SUSPECT" in result["hard_failures"]
    assert "AUDIO_SAMPLE_COUNT_MISMATCH" in result["hard_failures"]
    assert output_sanity.failure_reason(result) == "AUDIO_DURATION_SUSPECT"


def test_pre_approved_audio_master_rate_mismatch_fails_closed(tmp_path):
    master = {"sample_rate": 16000, "channels": 1, "frames": 48000,
              "duration_ms": 1000, "source": "decoded master audio"}
    result = pre_approved(tmp_path, master=master)
    assert result["ok"] is False
    assert "AUDIO_RATE_MISMATCH" in result["hard_failures"]


def test_pre_approved_audio_recognition_is_advisory_only(tmp_path):
    # A weak/absent transcript on already-approved audio must never fail the chain.
    result = pre_approved(tmp_path, transcripts=["zzzz", "zzzz"])
    assert result["ok"] is True
    assert result["hard_failures"] == []
    assert result["recognition"]["status"] == "failed"
    assert result["recognition"]["mode"] == "advisory"
    assert "AUDIO_RECOGNITION_ADVISORY" in result["advisories"]
    finding = next(row for row in result["findings"]
                   if row["code"] == "AUDIO_RECOGNITION_ADVISORY")
    assert finding["severity"] == "advisory"


def test_pre_approved_audio_missing_asr_is_skipped_advisory(tmp_path):
    result = pre_approved(tmp_path, skip_reason="asr.faster_whisper plugin is not installed")
    assert result["ok"] is True
    assert result["recognition"]["status"] == "skipped"
    assert result["recognition"]["available"] is False
    assert "AUDIO_RECOGNITION_SKIPPED" in result["advisories"]


def test_pre_approved_summary_is_additive_and_keeps_the_contract(tmp_path):
    result = pre_approved(tmp_path, transcripts=PRE_APPROVED_TRANSCRIPTS)
    summary = output_sanity.pre_approved_summary(result)
    assert summary["schema"] == result["schema"]
    assert summary["ok"] is True and summary["mode"] == "pre_approved"
    assert summary["recognition"]["mode"] == "advisory"
    assert summary["recognition"]["gate"] == "advisory"
    assert [row["header_rate"] for row in summary["takes"]] == [48000, 48000]
    assert summary["master_audio"]["sample_rate"] == 48000
    # The compact summary never carries dialogue text or ASR transcripts.
    assert "text" not in summary["takes"][0]
    assert "transcript" not in json.dumps(summary, ensure_ascii=False)


def test_failure_message_carries_evidence():
    result = {"hard_failures": ["AUDIO_RATE_MISMATCH"],
              "findings": [{"code": "AUDIO_RATE_MISMATCH", "severity": "hard",
                            "message": "line 0: 48000 vs 16000",
                            "file": "line-0000.wav", "line_index": 0}]}
    message = output_sanity.failure_message(result, evidence="evidence/voice-sanity.json")
    assert "AUDIO_RATE_MISMATCH" in message
    assert "line-0000.wav" in message
    assert "evidence/voice-sanity.json" in message
    assert len(message) <= 900
