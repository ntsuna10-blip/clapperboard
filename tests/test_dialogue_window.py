"""Shot-local dialogue window: cap takes by the shot, keep frozen receipts valid."""
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from production import dialogue_window
from production import queue_voice
from production.queue_voice_recovery import recovered_take
from production.story_queue import Cue, child_id

SHOT = SimpleNamespace(number=2, start_frame=90, end_frame=180)   # 3750..7500 ms at 24 fps
SHOT_6 = SimpleNamespace(number=6, start_frame=450, end_frame=540)  # 18750..22500 ms


def cue(shot=2, start=3750, end=6650, text="測試台詞"):
    return Cue(shot=shot, speaker="C01", start_ms=start, end_ms=end, text=text)


def card():
    return SimpleNamespace(voice_operation_id="00000000-0000-4000-8000-000000000001",
                           reference_audio=SimpleNamespace(
                               model_dump=lambda mode: {"path": "ls5/voice.wav", "sha256": "1" * 64}))


def test_window_is_min_of_shot_capacity_and_configured_limit_then_margin():
    assert dialogue_window.shot_bounds(SHOT, 24) == (3750, 7500)
    assert dialogue_window.window_ms(SHOT, 24, margin=0) == 3750
    assert dialogue_window.window_ms(SHOT, 24) == 3650
    assert dialogue_window.window_ms(SHOT, 24, limit=3000) == 2900
    assert dialogue_window.window_ms(SHOT, 24, limit=2900) == 2800
    assert dialogue_window.window_ms(SHOT, 24, limit=9000) == 3650
    assert dialogue_window.window_ms(SHOT, 30, margin=0) == 3000


def test_configured_margin_and_limit_come_from_the_environment(monkeypatch):
    monkeypatch.setenv(dialogue_window.MARGIN_ENV, "40")
    monkeypatch.setenv(dialogue_window.LIMIT_ENV, "3000")
    assert dialogue_window.window_ms(SHOT, 24) == 2960
    monkeypatch.delenv(dialogue_window.LIMIT_ENV)
    assert dialogue_window.window_ms(SHOT, 24) == 3710
    for name in (dialogue_window.MARGIN_ENV, dialogue_window.LIMIT_ENV):
        monkeypatch.setenv(name, "not-a-number")
        with pytest.raises(ValueError, match="whole number"):
            dialogue_window.window_ms(SHOT, 24)
    monkeypatch.setenv(dialogue_window.MARGIN_ENV, "-1")
    with pytest.raises(ValueError, match="at least"):
        dialogue_window.window_ms(SHOT, 24)


def test_frozen_cue_window_is_not_the_take_cap_and_neighbours_clamp():
    line = cue(start=4200, end=7100)  # authored 2900 ms window inside the 3750 ms shot
    assert dialogue_window.capacity_ms(line, SHOT, 24, margin=0) == 3300
    assert dialogue_window.capacity_ms(line, SHOT, 24) == 3200
    sibling = cue(shot=2, start=7200, end=7450, text="另一句")
    head, tail = dialogue_window.bounds(line, SHOT, 24, dialogue=[line, sibling])
    assert (head, tail) == (3750, 7200)
    overlap = cue(start=3900, end=5000)
    with pytest.raises(ValueError, match="overlap"):
        dialogue_window.bounds(overlap, SHOT, 24, dialogue=[overlap, line])


def test_placement_end_anchors_long_takes_inside_the_shot():
    line = cue(shot=6, start=19400, end=22200)
    assert dialogue_window.placement(3380, line, SHOT_6, 24) == (19070, 22450)
    assert dialogue_window.placement(3650, line, SHOT_6, 24) == (18800, 22450)
    with pytest.raises(ValueError, match="shot-local window"):
        dialogue_window.placement(3660, line, SHOT_6, 24)
    with pytest.raises(ValueError, match="10 ms cue grid"):
        dialogue_window.placement(3395, line, SHOT_6, 24)
    with pytest.raises(ValueError, match="positive"):
        dialogue_window.placement(0, line, SHOT_6, 24)


def test_take_binding_keeps_the_frozen_keys_and_only_adds_a_window():
    line = cue()
    legacy = queue_voice.take_binding("00000000-0000-4000-8000-000000000002", 0, 0, line, card())
    extended = queue_voice.take_binding("00000000-0000-4000-8000-000000000002", 0, 0, line, card(), 3650)
    assert legacy == {"text": line.text, "speaker": line.speaker,
                      "voice_id": card().voice_operation_id,
                      "basis": card().reference_audio.model_dump(mode="json"),
                      "limit_ms": 2900,
                      "operation_id": child_id("00000000-0000-4000-8000-000000000002", "voice:0:0")}
    assert set(legacy) < set(extended)
    assert extended["window_ms"] == 3650
    assert extended["limit_ms"] == 2900


def test_legacy_accepted_take_still_validates_after_the_window_change(tmp_path):
    line = cue()
    samples = b"\x01\x02" * 480 * 40  # 400 ms of 48 kHz stereo PCM16
    body = queue_voice.wav_bytes(samples)
    legacy = queue_voice.take_binding("00000000-0000-4000-8000-000000000003", 0, 0, line, card())
    receipt = tmp_path / "takes" / "0000-0" / "receipt.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"binding": legacy, "status": "ACCEPTED",
                                   "sha256": sha256(samples).hexdigest()}), encoding="utf-8")
    receipt.with_suffix(".wav").write_bytes(body)
    expected = queue_voice.take_binding("00000000-0000-4000-8000-000000000003", 0, 0, line, card(), 3650)
    proof = queue_voice.read_take(receipt, expected)
    assert proof["status"] == "ACCEPTED" and proof["samples"] == samples
    tampered = {**expected, "limit_ms": expected["limit_ms"] + 10}
    with pytest.raises(ValueError, match="no longer matches"):
        queue_voice.read_take(receipt, tampered)
    # A receipt that already carries the shot-local window must match it exactly.
    extended = {**legacy, "window_ms": 3650}
    receipt.write_text(json.dumps({"binding": extended, "status": "ACCEPTED",
                                   "sha256": sha256(samples).hexdigest()}), encoding="utf-8")
    assert queue_voice.read_take(receipt, expected)["samples"] == samples
    with pytest.raises(ValueError, match="no longer matches"):
        queue_voice.read_take(receipt, {**expected, "window_ms": 3640})


def test_take_limit_prefers_the_shot_window_and_fails_closed_on_garbage():
    assert queue_voice.take_limit_ms({"limit_ms": 2900}) == 2900
    assert queue_voice.take_limit_ms({"limit_ms": 2900, "window_ms": 3650}) == 3650
    for window in (0, -100, "3650", 36.5):
        with pytest.raises(ValueError, match="positive whole number"):
            queue_voice.take_limit_ms({"limit_ms": 2900, "window_ms": window})


def _recovery_folder(tmp_path, operation, index, samples):
    folder = tmp_path
    takes = folder / "ls5" / "queue-audio" / "takes"
    takes.mkdir(parents=True)
    evidence = {}
    for attempt in range(2):
        attempt_folder = takes / f"{index:04d}-{attempt}"
        attempt_folder.mkdir()
        (attempt_folder / "receipt.json").write_text("{}", encoding="utf-8")
        evidence[child_id(operation, f"voice:{index}:{attempt}")] = None
    root = folder / "ls5" / "queue-audio" / "recoveries" / f"{index:04d}"
    root.mkdir(parents=True)
    body = queue_voice.wav_bytes(samples)
    (root / "candidate.wav").write_bytes(body)
    failed = {"text": "台詞", "limit_ms": 2900}
    record = {"work_operation_id": operation,
              "operation_id": child_id(operation, f"voice:recovery:{index}:{sha256(body).hexdigest()}"),
              "failed_binding": failed, "audio_sha256": sha256(body).hexdigest(),
              "duration_ms": len(samples) // 96, "window_ms": 3000,
              "evidence": {"original_receipt_sha256": evidence}}
    (root / "receipt.json").write_text(json.dumps(record), encoding="utf-8")
    return folder, failed


def test_recovery_accepts_the_shot_window_and_rejects_beyond_it(tmp_path):
    operation = "00000000-0000-4000-8000-000000000004"
    samples = b"\x01\x00" * 48 * 3000  # 3000 ms, inside the 3100 ms capacity that was 2900 frozen
    folder, failed = _recovery_folder(tmp_path, operation, 0, samples)
    record, found = recovered_take(folder, operation, 0, failed, 3000)
    assert len(found) == len(samples) and record["duration_ms"] == 3000
    with pytest.raises(ValueError, match="admissible window"):
        recovered_take(folder, operation, 0, failed, 2990)
    with pytest.raises(ValueError, match="admissible window"):
        recovered_take(folder, operation, 0, failed, 3100)


def test_window_computation_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    line = cue()
    dialogue_window.window_ms(SHOT, 24)
    dialogue_window.capacity_ms(line, SHOT, 24)
    dialogue_window.placement(3000, line, SHOT, 24)
    assert list(tmp_path.iterdir()) == []

def test_pending_take_request_adopts_the_shot_window(tmp_path):
    line = cue()
    operation = "00000000-0000-4000-8000-000000000005"
    legacy = queue_voice.take_binding(operation, 0, 0, line, card())
    extended = queue_voice.take_binding(operation, 0, 0, line, card(), 3650)
    request = tmp_path / "input" / "0000-0.json"
    request.parent.mkdir(parents=True)
    request.write_bytes(queue_voice.body_json(legacy))
    queue_voice.publish_take_request(request, extended)
    assert json.loads(request.read_text(encoding="utf-8")) == extended
    queue_voice.publish_take_request(request, extended)  # replayed request is byte-identical
    tampered = {**legacy, "text": "不同台詞"}
    request.write_bytes(queue_voice.body_json(tampered))
    with pytest.raises(ValueError, match="Frozen queue audio output changed"):
        queue_voice.publish_take_request(request, extended)
