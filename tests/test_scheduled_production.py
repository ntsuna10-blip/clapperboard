"""Tests for tools/scheduled_production.py.

Covers the formal seven-stage scheduler chain:
(a) a tiny end-to-end run records STORY, SCRIPT, STORYBOARD and SOUND as
    reused_approved with the approved hashes and runs ANIMATION, EDIT and QC;
(b) the idempotent SKIP path uses the bumped SCRIPT_VERSION, and a receipt from
    the previous script version is never silently reused;
(c) an unavailable render plugin or a missing source fails bounded, writes a
    failed receipt and leaves no master file;
(d) an approved-provenance mismatch and a contradicting formal receipts database
    both fail closed;
(e) a matching formal receipts database is recorded as cross-check evidence;
(f) the receipt validator rejects malformed, reordered and missing stages.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import wave
from hashlib import sha256
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import scheduled_production as sp  # noqa: E402

FPS = 24
CLIP_FRAMES = 2
TOTAL_FRAMES = 3 * CLIP_FRAMES
COLOURS = {1: "red", 2: "green", 3: "blue"}
WORK_ID = "internal sample-DEV-20261128-01"
STORY_OPERATION_ID = "d12070f7-cfbd-4e88-8f71-6a704575ae30"
STORY_SHA256 = sha256(b"scheduled production story fixture").hexdigest()
OLD_SCRIPT_VERSION = "ls5-scheduled-production/2"
BT709_COLOR = {"color_primaries": "bt709", "color_transfer": "bt709",
               "color_space": "bt709", "color_range": "tv"}
SRT_TEXT = ("1\n00:00:00,100 --> 00:00:00,150\n\u7b2c\u4e8c\u93e1\u5c0d\u767d\n\n"
            "2\n00:00:00,170 --> 00:00:00,240\n\u7b2c\u4e09\u93e1\u5c0d\u767d\n\n")


def _sha256(path: Path) -> str:
    return sha256(Path(path).read_bytes()).hexdigest()


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def _run_tool(arguments, *, timeout=120):
    process = subprocess.run([str(argument) for argument in arguments],
                             capture_output=True, timeout=timeout)
    assert process.returncode == 0, process.stderr.decode("utf-8", "replace")[-800:]
    return process


def _make_clip(ffmpeg: Path, target: Path, colour: str, frames: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    _run_tool([ffmpeg, "-v", "error", "-y", "-f", "lavfi",
               "-i", f"color=c={colour}:s=540x960:r={FPS}",
               "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-movflags", "+faststart", target])


def _make_wav(ffmpeg: Path, target: Path, seconds: float = 1.0) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    _run_tool([ffmpeg, "-v", "error", "-y", "-f", "lavfi",
               "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
               "-ac", "1", "-c:a", "pcm_s16le", target])


def _relabel_wav_rate(path: Path, rate: int) -> None:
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


def make_source(root: Path) -> Path:
    """Build the tiny approved-source fixture the scheduled chain consumes."""
    ffmpeg, _ffprobe = sp.media_tools()
    source = root / "source"
    clips = {}
    for shot in (1, 2, 3):
        path = source / "clips" / f"shot-{shot}.mp4"
        _make_clip(ffmpeg, path, COLOURS[shot], CLIP_FRAMES)
        clips[shot] = path
    # Approved P0 audio contract fixture: the take WAVs match their approved cue
    # windows exactly (50 ms / 70 ms at 48 kHz); only the soundtrack spans the
    # full one-second assembled mix the tiny timeline is muxed with.
    _make_wav(ffmpeg, source / "audio" / "2-48k.wav", 0.050)
    _make_wav(ffmpeg, source / "audio" / "3-48k.wav", 0.070)
    _make_wav(ffmpeg, source / "audio" / "soundtrack.wav", 1.0)
    (source / "audio" / "sound-captions.srt").write_text(SRT_TEXT, encoding="utf-8",
                                                         newline="\n")
    audio_receipt = {
        "work_id": WORK_ID,
        "story_operation_id": STORY_OPERATION_ID,
        "story_sha256": STORY_SHA256,
        "frames": TOTAL_FRAMES,
        "voice_status": "fixture adopted 48 kHz takes",
        "files": {
            "soundtrack.wav": _sha256(source / "audio" / "soundtrack.wav"),
            "sound-captions.srt": _sha256(source / "audio" / "sound-captions.srt"),
        },
        "dialogue": [
            {"shot": 2, "voice": "fixture-voice-a", "samples": 2400, "start_ms": 100,
             "end_ms": 150, "source_sha256": _sha256(source / "audio" / "2-48k.wav")},
            {"shot": 3, "voice": "fixture-voice-b", "samples": 3360, "start_ms": 170,
             "end_ms": 240, "source_sha256": _sha256(source / "audio" / "3-48k.wav")},
        ],
    }
    _write_json(source / "audio" / "audio-receipt.json", audio_receipt)
    master_receipt = {
        "schema": "fixture/1",
        "work_id": WORK_ID,
        "story_operation_id": STORY_OPERATION_ID,
        "audio_sha256": audio_receipt["files"]["soundtrack.wav"],
        "subtitles_sha256": audio_receipt["files"]["sound-captions.srt"],
        "shots": [{"shot": shot, "source_sha256": _sha256(clips[shot])} for shot in (1, 2, 3)],
    }
    _write_json(source / "receipt.json", master_receipt)
    assembly = {
        "work_id": WORK_ID,
        "story_operation_id": STORY_OPERATION_ID,
        "story_sha256": STORY_SHA256,
        "frames": TOTAL_FRAMES,
        "fps": FPS,
        "shots": [{"shot": shot, "start_frame": (shot - 1) * CLIP_FRAMES,
                   "end_frame": shot * CLIP_FRAMES, "status": "READY",
                   "source_sha256": _sha256(clips[shot]), "used_frames": CLIP_FRAMES}
                  for shot in (1, 2, 3)],
    }
    _write_json(source / "data" / "assembly-report.json", assembly)
    return source


def _fake_plugin(source: Path) -> dict:
    return {"plugin": "npr.illustration", "version": "fixture", "directory": source,
            "manifest": {}, "timeout_s": 120.0}


def _fake_call(source: Path):
    """Stand-in for the NPR plugin host: copy fixture clips into the stage out_dir."""
    def call(plugin, request, *, timeout):
        out_dir = Path(request["out_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        clips = []
        for shot in (1, 2, 3):
            destination = out_dir / f"shot-{shot}.mp4"
            shutil.copyfile(source / "clips" / f"shot-{shot}.mp4", destination)
            clips.append({"shot": shot, "mp4": str(destination),
                          "sha256": _sha256(destination),
                          "bytes": destination.stat().st_size,
                          "frames": CLIP_FRAMES})
        return {"ok": True, "clips": clips, "fps": FPS, "resolution": [540, 960]}
    return call


@pytest.fixture(scope="session")
def fixture_source(tmp_path_factory) -> Path:
    return make_source(tmp_path_factory.mktemp("scheduled-chain-fixture"))


@pytest.fixture
def stub_render(monkeypatch, fixture_source):
    monkeypatch.setattr(sp, "_select_render_plugin", lambda data_dir: _fake_plugin(fixture_source))
    monkeypatch.setattr(sp, "_call_plugin", _fake_call(fixture_source))
    return fixture_source


def _run(source: Path, data_dir: Path, out_root: Path) -> int:
    return sp.run(data_dir=data_dir, source_dir=source, out_root=out_root)


def _receipt(out_root: Path, source: Path) -> tuple[dict, Path]:
    manifest = sp.build_source_manifest(source)
    run_dir = out_root / f"run-{manifest['run_id']}"
    return json.loads((run_dir / "receipt.json").read_text(encoding="utf-8")), run_dir


def test_end_to_end_records_formal_chain(stub_render, tmp_path):
    out_root = tmp_path / "out"
    assert _run(stub_render, tmp_path / "data", out_root) == 0, \
        "the tiny end-to-end chain must succeed"
    manifest = sp.build_source_manifest(stub_render)
    run_dir = out_root / f"run-{manifest['run_id']}"
    receipt = json.loads((run_dir / "receipt.json").read_text(encoding="utf-8"))
    master = run_dir / "master" / "shots-01-03.mp4"

    assert master.is_file()
    assert receipt["status"] == "ok"
    assert receipt["schema"] == sp.RECEIPT_SCHEMA == "ls5-scheduled-master/3"
    assert receipt["script_version"] == sp.SCRIPT_VERSION == "ls5-scheduled-production/4"
    assert receipt["run_id"] == manifest["run_id"]
    assert receipt["source"]["manifest_sha256"] == manifest["manifest_sha256"]
    assert receipt["source"]["files"]["receipt.json"]["sha256"] == _sha256(
        stub_render / "receipt.json")
    assert list(receipt["stages"]) == list(sp.STAGE_ORDER) == [
        "STORY", "SCRIPT", "STORYBOARD", "SOUND", "ANIMATION", "EDIT", "QC"]
    assert receipt["chain"]["order"] == list(sp.STAGE_ORDER)
    assert receipt["chain"]["reused_approved"] == [
        "STORY", "SCRIPT", "STORYBOARD", "SOUND"]
    assert receipt["chain"]["work_id"] == WORK_ID
    assert receipt["chain"]["story_operation_id"] == STORY_OPERATION_ID
    assert receipt["chain"]["story_sha256"] == STORY_SHA256

    story = receipt["stages"]["STORY"]
    assert story["mode"] == "reused_approved"
    assert story["regenerated"] is False
    assert story["work_id"] == WORK_ID
    assert story["story_operation_id"] == STORY_OPERATION_ID
    assert story["story_sha256"] == STORY_SHA256
    assert story["db_cross_check"]["status"] == "absent"
    assert story["db_cross_check"]["read_only"] is True
    assert story["approved_artifacts"]["receipt.json"] == _sha256(stub_render / "receipt.json")
    assert all(check["ok"] for check in story["cross_checks"])

    script = receipt["stages"]["SCRIPT"]
    assert script["mode"] == "reused_approved"
    assert script["script_sha256"] == _sha256(stub_render / "audio" / "sound-captions.srt")
    assert script["cues"] == 2
    assert script["cue_timing_matches_voice"] is True
    assert [cue["shot"] for cue in script["voice_cues"]] == [2, 3]

    storyboard = receipt["stages"]["STORYBOARD"]
    assert storyboard["mode"] == "reused_approved"
    assert storyboard["frames"] == TOTAL_FRAMES
    assert len(storyboard["storyboard_sha256"]) == 64
    for entry in storyboard["shots"]:
        assert entry["source_sha256"] == _sha256(
            stub_render / "clips" / f"shot-{entry['shot']}.mp4")
        assert entry["frames"] == CLIP_FRAMES
    assert all(check["ok"] for check in storyboard["approved_receipt_checks"])

    sound = receipt["stages"]["SOUND"]
    assert sound["mode"] == "reused_approved"
    assert sound["regenerated"] is False
    assert sound["voice_regenerated"] is False
    assert sound["voice_status"] == "fixture adopted 48 kHz takes"
    assert sound["db_voice_receipts"]["status"] == "absent"
    assert len(sound["voice_takes"]) == 2
    for take in sound["voice_takes"]:
        assert take["sha256"] == _sha256(run_dir / "audio" / f"{take['shot']}-48k.wav")
    for name in sp.AUDIO_FILES:
        assert sound["files"][name]["sha256"] == _sha256(run_dir / "audio" / name)
    assert sound["soundtrack_matches_receipt"] is True
    # Approved audio contract: 48 kHz takes whose header duration/sample count
    # agree with the approved cue and receipt (no ASR runs in SOUND).
    contract = sound["audio_contract"]
    assert contract["schema"] == "ls5-output-sanity/1"
    assert contract["mode"] == "pre_approved"
    assert contract["ok"] is True
    assert contract["hard_failures"] == []
    assert [row["header_rate"] for row in contract["takes"]] == [48000, 48000]
    assert [row["duration_ms"] for row in contract["takes"]] == [50, 70]
    assert [row["expected_ms"] for row in contract["takes"]] == [50, 70]
    assert contract["soundtrack"]["header"]["rate"] == 48000
    assert contract["recognition"]["status"] == "skipped"

    animation = receipt["stages"]["ANIMATION"]
    assert animation["mode"] == "regenerated"
    assert animation["plugin"] == "npr.illustration"
    assert animation["fallback"] is None
    assert animation["reproduces_approved_source"] is True
    assert len(animation["clips"]) == 3
    for clip in animation["clips"]:
        assert clip["matches_approved_source"] is True
        assert clip["sha256"] == _sha256(run_dir / "clips" / f"shot-{clip['shot']}.mp4")

    edit = receipt["stages"]["EDIT"]
    assert edit["mode"] == "assembled"
    assert edit["bytes"] == master.stat().st_size
    assert edit["approved_master_sha256"] is None
    assert edit["matches_approved_master"] is None
    # The default mode is recorded as the tagged BT.709 delivery everywhere.
    assert receipt["delivery_color"] == {"enabled": True, "mode": "bt709"}
    assert edit["delivery_color"] == {"enabled": True, "mode": "bt709"}

    qc = receipt["stages"]["QC"]
    assert qc["mode"] == "validated"
    assert qc["full_decode"] == "passed"
    assert qc["ffprobe"]["frames"] == TOTAL_FRAMES
    assert qc["matches_approved_master"] is None
    assert qc["ffprobe"]["streams"][0]["color_primaries"] == "bt709"
    assert qc["delivery_color"] == {"enabled": True, "mode": "bt709"}
    # Delivered master audio vs the approved soundtrack: decoded PCM preserves the
    # approved rate/mono/duration/sample contract; no ASR plugin here, so the
    # pre-approved recognition is recorded as skipped advisory evidence.
    voice_output = qc["voice_output"]
    assert voice_output["schema"] == "ls5-output-sanity/1"
    assert voice_output["mode"] == "pre_approved"
    assert voice_output["ok"] is True
    assert voice_output["hard_failures"] == []
    assert voice_output["master_audio"]["sample_rate"] == 48000
    assert voice_output["master_audio"]["channels"] == 1
    assert voice_output["master_audio"]["duration_ms"] == 1000
    assert voice_output["master_audio"]["duration_delta_ms"] == 0
    assert voice_output["recognition"]["mode"] == "advisory"
    assert voice_output["recognition"]["gate"] == "advisory"
    assert voice_output["recognition"]["status"] == "skipped"
    assert "AUDIO_RECOGNITION_SKIPPED" in voice_output["advisories"]
    assert qc["recognition"] == voice_output["recognition"]

    # Both producer paths emit the same versioned delivery verdict, and the master itself
    # carries the BT.709 tags the verdict asserts.
    verdict = receipt["delivery_verdict"]
    assert verdict == qc["delivery_verdict"]
    assert verdict["schema"] == "ls5-delivery-verdict/1"
    assert verdict["ok"] is True
    assert verdict["master_sha256"] == receipt["master"]["sha256"] == _sha256(master)
    assert (verdict["frames"], verdict["fps"]) == (TOTAL_FRAMES, FPS)
    assert all(check["status"] == "PASS" for check in verdict["checks"])
    # The verdict is additive: the five legacy check ids and their order are
    # unchanged, and the voice_output contract is appended as a sixth check.
    assert [check["id"] for check in verdict["checks"]] == [
        "probe", "duration", "audio", "full_decode", "color", "voice_output"]
    assert verdict["voice_output"] == voice_output
    assert verdict["recognition"] == voice_output["recognition"]
    assert verdict["color"]["bt709"] is True and verdict["color"]["required"] is True
    assert verdict["color"]["enabled"] is True and verdict["color"]["mode"] == "bt709"
    for field, value in BT709_COLOR.items():
        assert verdict["color"][field] == value
    assert verdict["audio"]["stream"] is True and verdict["audio"]["channels"] == 1

    assert receipt["studio_used"] is False
    assert receipt["comfy_used"] is False
    assert receipt["llama_used"] is False
    assert receipt["master"]["sha256"] == _sha256(master)
    assert receipt["master"]["bytes"] == master.stat().st_size
    assert sp.receipt_problems(receipt, run_id=manifest["run_id"],
                               source_manifest_sha256=manifest["manifest_sha256"],
                               master_path=master) == []

    # Independent decode and probe: the delivered master must actually play.
    ffmpeg, ffprobe = sp.media_tools()
    decoded = _run_tool([ffmpeg, "-v", "error", "-xerror", "-nostdin", "-i", master,
                         "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])
    assert decoded.stdout == b""
    probe = json.loads(_run_tool([ffprobe, "-v", "error", "-count_frames",
                                  "-select_streams", "v:0",
                                  "-show_entries",
                                  "stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_read_frames,"
                                  "color_primaries,color_transfer,color_space,color_range",
                                  "-of", "json", master]).stdout)
    video = probe["streams"][0]
    assert video["codec_name"] == "h264"
    assert (video["width"], video["height"]) == (540, 960)
    assert video["pix_fmt"] == "yuv420p"
    assert video["avg_frame_rate"] == "24/1"
    assert int(video["nb_read_frames"]) == TOTAL_FRAMES
    assert {field: video[field] for field in BT709_COLOR} == BT709_COLOR


def test_idempotent_skip_on_new_version(stub_render, tmp_path, monkeypatch, capsys):
    out_root = tmp_path / "out"
    manifest = sp.build_source_manifest(stub_render)
    old_run_id = sha256(
        f"{manifest['manifest_sha256']}\n{OLD_SCRIPT_VERSION}".encode("utf-8")).hexdigest()[:16]
    assert manifest["run_id"] != old_run_id, "SCRIPT_VERSION bump must change the run id"

    # A run directory left by the previous version must not be reused.
    stale_run = out_root / f"run-{old_run_id}"
    stale_run.mkdir(parents=True)
    _write_json(stale_run / "receipt.json",
                {"schema": "ls5-scheduled-master/1", "status": "ok"})
    assert _run(stub_render, tmp_path / "data", out_root) == 0
    captured = capsys.readouterr().out
    assert "SKIP run_id=" not in captured
    run_dir = out_root / f"run-{manifest['run_id']}"
    assert run_dir.is_dir()
    receipt_path = run_dir / "receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["script_version"] == sp.SCRIPT_VERSION
    assert receipt["schema"] == sp.RECEIPT_SCHEMA
    master = run_dir / "master" / "shots-01-03.mp4"
    digest_before = _sha256(master)
    mtime_before = master.stat().st_mtime_ns

    calls = []

    def must_not_render(*args, **kwargs):
        calls.append(args)
        raise AssertionError("the idempotent skip path must not re-render")

    monkeypatch.setattr(sp, "_call_plugin", must_not_render)
    assert _run(stub_render, tmp_path / "data", out_root) == 0
    captured = capsys.readouterr().out
    assert "SKIP run_id=" in captured
    assert calls == []
    assert _sha256(master) == digest_before
    assert master.stat().st_mtime_ns == mtime_before
    assert len(list(out_root.glob("run-*"))) == 2

    # A receipt written under the previous script version must not be skipped.
    receipt["script_version"] = OLD_SCRIPT_VERSION
    _write_json(receipt_path, receipt)
    rendered = []

    def counting_call(plugin, request, *, timeout):
        rendered.append(request["job_id"])
        return _fake_call(stub_render)(plugin, request, timeout=timeout)

    monkeypatch.setattr(sp, "_call_plugin", counting_call)
    assert _run(stub_render, tmp_path / "data", out_root) == 0
    captured = capsys.readouterr().out
    assert "SKIP run_id=" not in captured
    assert rendered, "a previous-version receipt must be re-run, not silently reused"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["script_version"] == sp.SCRIPT_VERSION


def test_failure_when_render_plugin_unavailable(fixture_source, tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "_select_render_plugin", lambda data_dir: None)
    out_root = tmp_path / "out"
    assert _run(fixture_source, tmp_path / "data", out_root) == 1
    run_dirs = list(out_root.glob("run-*"))
    assert len(run_dirs) == 1, "a bounded failure still gets one deterministic run dir"
    receipt = json.loads((run_dirs[0] / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["stage"] == "ANIMATION"
    assert receipt["failure"] == "render_plugin_unavailable"
    assert receipt["master"] is None
    assert not (run_dirs[0] / "master").exists()
    assert list(receipt["stages"]) == ["STORY", "SCRIPT", "STORYBOARD", "SOUND", "ANIMATION"]
    assert receipt["stages"]["STORY"]["mode"] == "reused_approved"
    log = (run_dirs[0] / "logs.txt").read_text(encoding="utf-8")
    assert "render_plugin_unavailable" in log


def test_failure_when_source_missing(fixture_source, tmp_path):
    broken = tmp_path / "broken-source"
    shutil.copytree(fixture_source, broken)
    (broken / "clips" / "shot-2.mp4").unlink()
    out_root = tmp_path / "out"
    assert _run(broken, tmp_path / "data", out_root) == 1
    run_dirs = list(out_root.glob("run-*"))
    assert len(run_dirs) == 1
    receipt = json.loads((run_dirs[0] / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["stage"] == "SOURCE"
    assert receipt["failure"] == "source_missing"
    assert "clips/shot-2.mp4" in receipt["error"]
    assert not (run_dirs[0] / "master").exists(), "no master may be written on failure"


def test_provenance_mismatch_fails_closed(fixture_source, tmp_path):
    source = tmp_path / "source"
    shutil.copytree(fixture_source, source)
    audio_receipt_path = source / "audio" / "audio-receipt.json"
    audio_receipt = json.loads(audio_receipt_path.read_text(encoding="utf-8"))
    audio_receipt["story_sha256"] = "0" * 64
    _write_json(audio_receipt_path, audio_receipt)
    out_root = tmp_path / "out"
    assert _run(source, tmp_path / "data", out_root) == 1
    receipt, run_dir = _receipt(out_root, source)
    assert receipt["status"] == "failed"
    assert receipt["stage"] == "STORY"
    assert receipt["failure"] == "provenance_mismatch"
    assert "assembly-report.story_sha256" in receipt["error"]
    assert receipt["master"] is None
    assert not (run_dir / "master").exists()


def test_mislabelled_16k_voice_take_fails_closed_before_rendering(stub_render, tmp_path):
    """A 48 kHz payload relabelled 16 kHz must stop the scheduled chain at SOUND.

    This is the exact voice-rate failure class: the approved contract is a 48 kHz
    recording, so a 16 kHz WAV header is a true contract violation. The run must
    fail closed with a clear reason and write the audio-contract evidence, without
    rendering clips or a master.
    """
    source = tmp_path / "source"
    shutil.copytree(stub_render, source)
    take = source / "audio" / "2-48k.wav"
    _relabel_wav_rate(take, 16000)
    audio_receipt_path = source / "audio" / "audio-receipt.json"
    audio_receipt = json.loads(audio_receipt_path.read_text(encoding="utf-8"))
    audio_receipt["dialogue"][0]["source_sha256"] = _sha256(take)
    _write_json(audio_receipt_path, audio_receipt)
    out_root = tmp_path / "out"
    assert _run(source, tmp_path / "data", out_root) == 1
    receipt, run_dir = _receipt(out_root, source)
    assert receipt["status"] == "failed"
    assert receipt["stage"] == "SOUND"
    assert receipt["failure"] == "audio_contract"
    assert "AUDIO_RATE_MISMATCH" in receipt["error"]
    assert "16000" in receipt["error"]
    assert "evidence/audio-contract.json" in receipt["error"]
    assert receipt["master"] is None
    assert not (run_dir / "master").exists()
    assert not (run_dir / "clips").exists()
    evidence = json.loads(
        (run_dir / "evidence" / "audio-contract.json").read_text(encoding="utf-8"))
    assert evidence["schema"] == "ls5-output-sanity/1"
    assert evidence["mode"] == "pre_approved"
    assert evidence["ok"] is False
    assert "AUDIO_RATE_MISMATCH" in evidence["hard_failures"]
    finding = next(row for row in evidence["findings"]
                   if row["code"] == "AUDIO_RATE_MISMATCH")
    assert finding["severity"] == "hard"
    assert finding["expected"] == 48000 and finding["actual"] == 16000
    assert finding["shot"] == 2


def test_qc_output_contract_fails_closed_on_master_audio_mismatch(
        stub_render, tmp_path, monkeypatch):
    """A delivered audio/soundtrack duration mismatch must fail QC, clear the master and
    expose a clear reason; a deterministic contract breach is never retried."""
    measured = {"rate": 48000, "frames": 144000, "channels": 1, "sampwidth": 2,
                "duration_ms": 3000}
    monkeypatch.setattr(sp, "_decode_master_audio", lambda *args, **kwargs: measured)
    monkeypatch.setattr(sp, "_cut_dialogue_windows",
                        lambda *args, **kwargs: [])
    out_root = tmp_path / "out"
    assert _run(stub_render, tmp_path / "data", out_root) == 1
    receipt, run_dir = _receipt(out_root, stub_render)
    assert receipt["status"] == "failed"
    assert receipt["stage"] == "QC"
    assert receipt["failure"] == "qc_output_contract"
    assert "AUDIO_DURATION_SUSPECT" in receipt["error"]
    assert "AUDIO_SAMPLE_COUNT_MISMATCH" in receipt["error"]
    assert "evidence/delivery-audio.json" in receipt["error"]
    assert receipt["master"] is None
    assert not (run_dir / "master").exists()
    log = (run_dir / "logs.txt").read_text(encoding="utf-8")
    assert "QC attempt 2" not in log, "a deterministic contract breach must not retry"
    evidence = json.loads(
        (run_dir / "evidence" / "delivery-audio.json").read_text(encoding="utf-8"))
    assert evidence["ok"] is False
    assert "AUDIO_DURATION_SUSPECT" in evidence["hard_failures"]
    assert evidence["master_audio"]["duration_ms"] == 3000
    assert evidence["soundtrack"]["header"]["duration_ms"] == 1000


def test_provenance_db_conflict_fails_closed(fixture_source, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    database = data_dir / "receipts.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE story_asset_receipts_v1 "
                       "(operation_id TEXT, story_operation_id TEXT, slot TEXT, "
                       "revision INTEGER, receipt TEXT)")
    conflicting = json.dumps({"operation_id": "row-operation",
                              "story_operation_id": STORY_OPERATION_ID,
                              "slot": "C01", "revision": 1,
                              "story_sha256": "0" * 64})
    connection.execute("INSERT INTO story_asset_receipts_v1 VALUES (?, ?, ?, ?, ?)",
                       ("row-operation", STORY_OPERATION_ID, "C01", 1, conflicting))
    connection.commit()
    connection.close()
    mtime_before = database.stat().st_mtime_ns
    out_root = tmp_path / "out"
    assert _run(fixture_source, data_dir, out_root) == 1
    receipt, run_dir = _receipt(out_root, fixture_source)
    assert receipt["status"] == "failed"
    assert receipt["stage"] == "STORY"
    assert receipt["failure"] == "provenance_conflict"
    assert "story_sha256=" in receipt["error"]
    assert receipt["master"] is None
    assert not (run_dir / "master").exists()
    assert database.stat().st_mtime_ns == mtime_before, \
        "the formal receipts database must stay read-only"


def test_provenance_db_match_records_evidence(stub_render, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    database = data_dir / "receipts.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE story_asset_receipts_v1 "
                       "(operation_id TEXT, story_operation_id TEXT, slot TEXT, "
                       "revision INTEGER, receipt TEXT)")
    story_row = json.dumps({"operation_id": "story-asset-operation",
                            "story_operation_id": STORY_OPERATION_ID,
                            "slot": "C01", "revision": 1,
                            "work_id": WORK_ID, "story_sha256": STORY_SHA256})
    connection.execute("INSERT INTO story_asset_receipts_v1 VALUES (?, ?, ?, ?, ?)",
                       ("story-asset-operation", STORY_OPERATION_ID, "C01", 1, story_row))
    connection.execute("CREATE TABLE voai_voice_trials "
                       "(operation_id TEXT, status TEXT, receipt_json TEXT, audio BLOB)")
    voice_row = json.dumps({"operation_id": "voice-operation", "status": "TAKE_READY",
                            "work_id": WORK_ID, "story_sha256": STORY_SHA256,
                            "audio": {"sha256": _sha256(
                                stub_render / "audio" / "2-48k.wav")}})
    connection.execute("INSERT INTO voai_voice_trials VALUES (?, ?, ?, ?)",
                       ("voice-operation", "TAKE_READY", voice_row, None))
    connection.commit()
    connection.close()
    out_root = tmp_path / "out"
    assert _run(stub_render, data_dir, out_root) == 0
    receipt, run_dir = _receipt(out_root, stub_render)
    story = receipt["stages"]["STORY"]
    assert story["db_cross_check"]["status"] == "matched"
    assert story["db_cross_check"]["read_only"] is True
    assert story["db_cross_check"]["rows"] == 1
    assert story["db_cross_check"]["discovered_tables"] == ["story_asset_receipts_v1"]
    assert story["db_cross_check"]["story_sha256_recorded"] == [STORY_SHA256]
    sound = receipt["stages"]["SOUND"]
    assert sound["db_voice_receipts"]["status"] == "matched"
    assert sound["db_voice_receipts"]["rows"] == 1
    assert sound["db_voice_receipts"]["discovered_tables"] == ["voai_voice_trials"]
    manifest = sp.build_source_manifest(stub_render)
    master = run_dir / "master" / "shots-01-03.mp4"
    assert sp.receipt_problems(receipt, run_id=manifest["run_id"],
                               source_manifest_sha256=manifest["manifest_sha256"],
                               master_path=master) == []


def test_edit_reports_approved_master_match(stub_render, tmp_path):
    source = tmp_path / "source"
    shutil.copytree(stub_render, source)
    out_root = tmp_path / "out"
    assert _run(source, tmp_path / "data", out_root) == 0
    first_manifest = sp.build_source_manifest(source)
    first_master = out_root / f"run-{first_manifest['run_id']}" / "master" / "shots-01-03.mp4"
    first_sha = _sha256(first_master)

    master_receipt = json.loads((source / "receipt.json").read_text(encoding="utf-8"))
    master_receipt["video_sha256"] = first_sha
    _write_json(source / "receipt.json", master_receipt)
    second_manifest = sp.build_source_manifest(source)
    assert second_manifest["run_id"] != first_manifest["run_id"]
    assert _run(source, tmp_path / "data", out_root) == 0
    receipt, run_dir = _receipt(out_root, source)
    edit = receipt["stages"]["EDIT"]
    qc = receipt["stages"]["QC"]
    master = run_dir / "master" / "shots-01-03.mp4"
    assert _sha256(master) == first_sha
    assert edit["approved_master_sha256"] == first_sha
    assert edit["master_sha256"] == first_sha
    assert edit["matches_approved_master"] is True
    assert qc["approved_master_sha256"] == first_sha
    assert qc["matches_approved_master"] is True


def _probed_color(path: Path) -> dict:
    _ffmpeg, ffprobe = sp.media_tools()
    probe = json.loads(_run_tool([
        ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=color_primaries,color_transfer,color_space,color_range", "-of", "json",
        path]).stdout)
    stream = probe["streams"][0]
    return {field: stream.get(field) for field in BT709_COLOR}


def test_untagged_env_reproduces_approved_master_and_default_stays_tagged(
        stub_render, tmp_path, monkeypatch, capsys):
    """LS5_DELIVERY_COLOR=0 reproduces the approved untagged master byte-for-byte.

    The legacy untagged pipeline is selected by the env flag only; the default stays
    the tagged BT.709 delivery. Each mode gets its own run id, so neither can SKIP or
    overwrite the other mode's run directory.
    """
    source = tmp_path / "source"
    shutil.copytree(stub_render, source)
    data_dir = tmp_path / "data"
    out_root = tmp_path / "out"

    monkeypatch.setenv("LS5_DELIVERY_COLOR", "0")
    assert _run(source, data_dir, out_root) == 0
    untagged_manifest = sp.build_source_manifest(source)
    assert untagged_manifest["delivery_color"] == {"enabled": False, "mode": "untagged"}
    untagged_run = out_root / f"run-{untagged_manifest['run_id']}"
    untagged_master = untagged_run / "master" / "shots-01-03.mp4"
    untagged_sha = _sha256(untagged_master)
    assert _probed_color(untagged_master) == {field: None for field in BT709_COLOR}
    receipt = json.loads((untagged_run / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["delivery_color"] == {"enabled": False, "mode": "untagged"}
    assert receipt["stages"]["EDIT"]["delivery_color"]["mode"] == "untagged"
    assert receipt["stages"]["QC"]["delivery_color"]["mode"] == "untagged"
    verdict = receipt["delivery_verdict"]
    assert verdict["ok"] is True
    assert verdict["color"]["bt709"] is False
    assert verdict["color"]["required"] is False
    assert verdict["color"]["enabled"] is False
    assert verdict["color"]["mode"] == "untagged"
    assert {check["id"]: check["status"] for check in verdict["checks"]}["color"] == "PASS"
    assert sp.receipt_problems(receipt, run_id=untagged_manifest["run_id"],
                               source_manifest_sha256=untagged_manifest["manifest_sha256"],
                               master_path=untagged_master) == []

    # The same-mode rerun is an idempotent SKIP: no re-encode, no overwrite.
    mtime = untagged_master.stat().st_mtime_ns
    assert _run(source, data_dir, out_root) == 0
    assert f"SKIP run_id={untagged_manifest['run_id']}" in capsys.readouterr().out
    assert untagged_master.stat().st_mtime_ns == mtime
    assert _sha256(untagged_master) == untagged_sha

    # Record this untagged master as the approved one: a rerun reproduces it exactly.
    approved_receipt = json.loads((source / "receipt.json").read_text(encoding="utf-8"))
    approved_receipt["video_sha256"] = untagged_sha
    _write_json(source / "receipt.json", approved_receipt)
    assert _run(source, data_dir, out_root) == 0
    manifest = sp.build_source_manifest(source)
    reproduced_run = out_root / f"run-{manifest['run_id']}"
    reproduced_master = reproduced_run / "master" / "shots-01-03.mp4"
    assert _sha256(reproduced_master) == untagged_sha
    reproduced = json.loads((reproduced_run / "receipt.json").read_text(encoding="utf-8"))
    assert reproduced["delivery_color"] == {"enabled": False, "mode": "untagged"}
    assert reproduced["stages"]["EDIT"]["approved_master_sha256"] == untagged_sha
    assert reproduced["stages"]["EDIT"]["matches_approved_master"] is True
    assert reproduced["stages"]["QC"]["matches_approved_master"] is True
    assert reproduced["delivery_verdict"]["ok"] is True

    # The default mode still tags the new master and does not touch the untagged runs.
    monkeypatch.delenv("LS5_DELIVERY_COLOR", raising=False)
    assert _run(source, data_dir, out_root) == 0
    tagged_manifest = sp.build_source_manifest(source)
    assert tagged_manifest["delivery_color"] == {"enabled": True, "mode": "bt709"}
    assert tagged_manifest["run_id"] != manifest["run_id"]
    tagged_run = out_root / f"run-{tagged_manifest['run_id']}"
    tagged_master = tagged_run / "master" / "shots-01-03.mp4"
    tagged_sha = _sha256(tagged_master)
    assert tagged_sha != untagged_sha
    assert _probed_color(tagged_master) == BT709_COLOR
    tagged = json.loads((tagged_run / "receipt.json").read_text(encoding="utf-8"))
    assert tagged["delivery_color"] == {"enabled": True, "mode": "bt709"}
    assert tagged["delivery_verdict"]["color"]["bt709"] is True
    assert tagged["delivery_verdict"]["color"]["enabled"] is True
    assert tagged["delivery_verdict"]["color"]["mode"] == "bt709"
    assert tagged["stages"]["EDIT"]["matches_approved_master"] is False
    assert _sha256(untagged_master) == untagged_sha
    assert _sha256(reproduced_master) == untagged_sha


def _valid_voice_output() -> dict:
    """The additive pre-approved output-contract block a valid receipt records."""
    summary = {
        "schema": "ls5-output-sanity/1", "mode": "pre_approved", "ok": True,
        "status": "pass", "contract_rate": 48000, "thresholds": {"contract_rate": 48000},
        "hard_failures": [], "advisories": ["AUDIO_RECOGNITION_SKIPPED"],
        "takes": [{"index": 1, "header_rate": 48000}],
        "soundtrack": {"file": "audio/soundtrack.wav"},
        "master_audio": {"sample_rate": 48000, "channels": 1, "duration_ms": 1000},
        "recognition": {"status": "skipped", "available": False, "mode": "advisory",
                        "gate": "advisory", "applies_to": "delivered_master_dialogue",
                        "mean": None, "max": None, "low_lines": [], "reason": "fixture",
                        "per_line": [], "errors": []},
        "findings": [],
    }
    return summary


def _valid_verdict(sha: str) -> dict:
    module = sp._review_video_qc()
    voice_output = _valid_voice_output()
    verdict = module.delivery_verdict(
        checks=[module.delivery_check(check_id, True, "fixture")
                for check_id in ("probe", "duration", "audio", "full_decode", "color")]
                + [module.delivery_check(sp.VOICE_OUTPUT_CHECK, True, "fixture")],
        master_sha256=sha, duration=TOTAL_FRAMES / FPS, frames=TOTAL_FRAMES, fps=FPS,
        audio={"stream": True, "codec": "aac", "sample_rate": "48000", "channels": 1},
        color={**module.DELIVERY_COLOR, "bt709": True, "required": True},
    )
    verdict["voice_output"] = voice_output
    verdict["recognition"] = voice_output["recognition"]
    return verdict


def _valid_receipt() -> dict:
    sha = "a" * 64
    return {
        "schema": sp.RECEIPT_SCHEMA,
        "status": "ok",
        "script_version": sp.SCRIPT_VERSION,
        "run_id": "0123456789abcdef",
        "source": {"manifest_sha256": "b" * 64},
        "chain": {"order": list(sp.STAGE_ORDER),
                  "reused_approved": list(sp.REUSED_APPROVED_STAGES)},
        "stages": {
            "STORY": {"mode": "reused_approved", "work_id": WORK_ID,
                      "story_operation_id": STORY_OPERATION_ID,
                      "story_sha256": sha, "db_cross_check": {"status": "absent"},
                      "regenerated": False},
            "SCRIPT": {"mode": "reused_approved", "script_sha256": sha, "cues": 1,
                       "regenerated": False},
            "STORYBOARD": {"mode": "reused_approved", "storyboard_sha256": sha,
                           "shots": [{"shot": shot, "source_sha256": sha, "frames": 2}
                                     for shot in (1, 2, 3)], "regenerated": False},
            "SOUND": {"mode": "reused_approved",
                      "files": {name: {"sha256": sha} for name in sp.AUDIO_FILES},
                      "voice_takes": [{"shot": 2, "sha256": sha}],
                      "regenerated": False, "voice_regenerated": False},
            "ANIMATION": {"mode": "regenerated", "plugin": "npr.illustration",
                          "clips": [{"shot": shot, "sha256": sha}
                                    for shot in (1, 2, 3)]},
            "EDIT": {"mode": "assembled", "bytes": 1024, "master_stage": "stage/master.mp4"},
            "QC": {"mode": "validated", "full_decode": "passed",
                   "ffprobe": {"streams": []},
                   "voice_output": _valid_voice_output(),
                   "recognition": _valid_voice_output()["recognition"]},
        },
        "master": {"path": "master/shots-01-03.mp4", "sha256": sha, "bytes": 1024},
        "delivery_verdict": _valid_verdict(sha),
        "studio_used": False,
        "comfy_used": False,
        "llama_used": False,
    }


def test_receipt_rejects_malformed_and_missing_stages():
    module = sp._review_video_qc()
    receipt = _valid_receipt()
    # A receipt written before the delivery color mode was recorded stays readable: an
    # absent color mode means the tagged BT.709 default.
    assert "delivery_color" not in receipt
    assert sp.receipt_problems(receipt) == []

    old_schema = json.loads(json.dumps(receipt))
    old_schema["schema"] = "ls5-scheduled-master/1"
    assert "schema must be ls5-scheduled-master/3" in sp.receipt_problems(old_schema)

    old_version = json.loads(json.dumps(receipt))
    old_version["script_version"] = OLD_SCRIPT_VERSION
    assert any("script_version must be" in problem
               for problem in sp.receipt_problems(old_version))

    missing_sound = json.loads(json.dumps(receipt))
    missing_sound["stages"].pop("SOUND")
    assert "stages.SOUND is missing" in sp.receipt_problems(missing_sound)

    missing_qc = json.loads(json.dumps(receipt))
    missing_qc["stages"].pop("QC")
    assert "stages.QC is missing" in sp.receipt_problems(missing_qc)

    reordered_names = list(sp.STAGE_ORDER)
    reordered_names[0], reordered_names[1] = reordered_names[1], reordered_names[0]
    reordered = json.loads(json.dumps(receipt))
    reordered["stages"] = {name: receipt["stages"][name] for name in reordered_names}
    assert any("in that order" in problem for problem in sp.receipt_problems(reordered))

    regenerated_story = json.loads(json.dumps(receipt))
    regenerated_story["stages"]["STORY"]["mode"] = "regenerated"
    assert "stages.STORY.mode must be reused_approved" in sp.receipt_problems(
        regenerated_story)

    malformed_clips = json.loads(json.dumps(receipt))
    malformed_clips["stages"]["ANIMATION"]["clips"] = "not-a-list"
    assert any("ANIMATION.clips" in problem
               for problem in sp.receipt_problems(malformed_clips))

    bad_audio = json.loads(json.dumps(receipt))
    bad_audio["stages"]["SOUND"]["files"].pop("soundtrack.wav")
    assert any("SOUND.files.soundtrack.wav" in problem
               for problem in sp.receipt_problems(bad_audio))

    bad_qc = json.loads(json.dumps(receipt))
    bad_qc["stages"]["QC"]["full_decode"] = "failed"
    assert "stages.QC.full_decode must be passed" in sp.receipt_problems(bad_qc)

    bad_master = json.loads(json.dumps(receipt))
    bad_master["master"]["sha256"] = "not-a-digest"
    assert "master.sha256 is invalid" in sp.receipt_problems(bad_master)

    bad_flags = json.loads(json.dumps(receipt))
    bad_flags["studio_used"] = True
    assert "studio_used must be false" in sp.receipt_problems(bad_flags)

    failed_status = json.loads(json.dumps(receipt))
    failed_status["status"] = "failed"
    assert "status must be ok" in sp.receipt_problems(failed_status)

    changed_source = json.loads(json.dumps(receipt))
    assert sp.receipt_problems(changed_source, source_manifest_sha256="c" * 64)
    missing_master = json.loads(json.dumps(receipt))
    problems = sp.receipt_problems(missing_master,
                                   master_path=Path("/definitely/not/here/master.mp4"))
    assert "master file is missing" in problems

    missing_verdict = json.loads(json.dumps(receipt))
    missing_verdict.pop("delivery_verdict")
    assert "delivery_verdict is missing" in sp.receipt_problems(missing_verdict)

    old_verdict = json.loads(json.dumps(receipt))
    old_verdict["delivery_verdict"]["schema"] = "ls5-delivery-verdict/0"
    assert any("delivery_verdict.schema must be" in problem
               for problem in sp.receipt_problems(old_verdict))

    failed_verdict = json.loads(json.dumps(receipt))
    failed_verdict["delivery_verdict"]["ok"] = False
    assert "delivery_verdict.ok must be true" in sp.receipt_problems(failed_verdict)

    failed_check = json.loads(json.dumps(receipt))
    failed_check["delivery_verdict"]["checks"][0]["status"] = "FAIL"
    assert "delivery_verdict.checks must all pass" in sp.receipt_problems(failed_check)

    # The additive audio-contract evidence is mandatory in a version-4 receipt, and
    # the verdict must keep the legacy check ids while appending voice_output.
    missing_voice_output = json.loads(json.dumps(receipt))
    missing_voice_output["stages"]["QC"].pop("voice_output")
    assert "stages.QC.voice_output is missing" in sp.receipt_problems(missing_voice_output)

    failed_voice_output = json.loads(json.dumps(receipt))
    failed_voice_output["stages"]["QC"]["voice_output"]["ok"] = False
    failed_voice_output["stages"]["QC"]["voice_output"]["hard_failures"] = [
        "AUDIO_RATE_MISMATCH"]
    assert "stages.QC.voice_output.ok must be true" in sp.receipt_problems(
        failed_voice_output)

    advisory_recognition = json.loads(json.dumps(receipt))
    advisory_recognition["stages"]["QC"]["recognition"]["mode"] = "hard"
    assert "stages.QC.recognition.mode must be advisory for pre-approved audio" in \
        sp.receipt_problems(advisory_recognition)

    dropped_voice_output_check = json.loads(json.dumps(receipt))
    dropped_voice_output_check["delivery_verdict"]["checks"] = [
        check for check in dropped_voice_output_check["delivery_verdict"]["checks"]
        if check["id"] != sp.VOICE_OUTPUT_CHECK]
    assert "delivery_verdict.checks must append the additive voice_output check" in         sp.receipt_problems(dropped_voice_output_check)

    dropped_legacy_check = json.loads(json.dumps(receipt))
    dropped_legacy_check["delivery_verdict"]["checks"] = [
        check for check in dropped_legacy_check["delivery_verdict"]["checks"]
        if check["id"] != "duration"]
    assert "delivery_verdict.checks must keep the legacy check ids" in         sp.receipt_problems(dropped_legacy_check)

    untagged_verdict = json.loads(json.dumps(receipt))
    untagged_verdict["delivery_verdict"]["color"]["bt709"] = False
    assert "delivery_verdict.color must be BT.709 tagged" in sp.receipt_problems(
        untagged_verdict)

    # A recorded untagged mode is accepted without the BT.709 assertion, and a
    # contradictory mode record or run mode is rejected.
    untagged_mode = json.loads(json.dumps(receipt))
    untagged_mode["delivery_color"] = {"enabled": False, "mode": "untagged"}
    untagged_mode["delivery_verdict"]["color"] = {
        **{field: None for field in module.DELIVERY_COLOR}, "bt709": False,
        "required": False, "enabled": False, "mode": "untagged"}
    assert sp.receipt_problems(untagged_mode) == []
    assert sp.receipt_problems(untagged_mode, delivery_color={
        "enabled": False, "mode": "untagged"}) == []
    mismatched_mode = json.loads(json.dumps(untagged_mode))
    mismatched_mode["delivery_color"] = {"enabled": True, "mode": "bt709"}
    assert "delivery_color.enabled disagrees with delivery_verdict.color" in \
        sp.receipt_problems(mismatched_mode)
    assert "delivery_verdict.color mode differs from the run delivery color mode" \
        in sp.receipt_problems(untagged_mode,
                               delivery_color={"enabled": True, "mode": "bt709"})

    split_master = json.loads(json.dumps(receipt))
    split_master["delivery_verdict"]["master_sha256"] = "c" * 64
    assert "delivery_verdict.master_sha256 must match master.sha256" in sp.receipt_problems(
        split_master)


def _clean_probe() -> dict:
    return {"streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 540, "height": 960,
         "pix_fmt": "yuv420p", "avg_frame_rate": "24/1", "r_frame_rate": "24/1",
         "nb_read_frames": str(TOTAL_FRAMES), **BT709_COLOR},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 1},
    ], "format": {"duration": f"{TOTAL_FRAMES / FPS:.6f}"}}


def test_master_probe_accepts_untagged_master_when_color_disabled():
    probe = _clean_probe()
    for field in BT709_COLOR:
        probe["streams"][0].pop(field)
    summary = sp._validate_master_probe(probe, total_frames=TOTAL_FRAMES,
                                        expected_duration=TOTAL_FRAMES / FPS,
                                        expect_color=False)
    assert summary["streams"][0]["color_primaries"] is None
    with pytest.raises(sp.ScheduledError, match="BT.709"):
        sp._validate_master_probe(probe, total_frames=TOTAL_FRAMES,
                                  expected_duration=TOTAL_FRAMES / FPS)


def test_master_probe_requires_bt709_tags():
    summary = sp._validate_master_probe(_clean_probe(), total_frames=TOTAL_FRAMES,
                                        expected_duration=TOTAL_FRAMES / FPS)
    assert summary["streams"][0]["color_primaries"] == "bt709"
    for field in BT709_COLOR:
        probe = _clean_probe()
        probe["streams"][0].pop(field)
        with pytest.raises(sp.ScheduledError, match="BT.709"):
            sp._validate_master_probe(probe, total_frames=TOTAL_FRAMES,
                                      expected_duration=TOTAL_FRAMES / FPS)
