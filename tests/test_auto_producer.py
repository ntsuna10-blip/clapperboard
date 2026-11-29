from __future__ import annotations

import json
from pathlib import Path
import subprocess
import threading
import urllib.request
import wave

import pytest

from production.auto_producer import (
    AutoStageError,
    FFMPEG_DEFAULT,
    FFPROBE_DEFAULT,
    build_report,
    create_job,
    get_job,
    pause_job,
    record_paid_call,
    resume_job,
    retry_job,
    run_all,
    run_job,
)
from production.auto_subtitles import condense_zh_deterministic, generate_subtitles
from production.skill_rules import compute_retimed_shot_frames, load_contracts, validate_subtitle_cue
from receipts import Receipts
from studio import StudioServer


def _make_dummy_clips_and_audio(job: dict) -> None:
    ws = Path(job["workspace_dir"])
    # Create tiny valid 3.75s (90-frame) 24fps testsrc clips and 48kHz mono tone BGM + dialogue
    for n in range(1, 9):
        clip = ws / "clips" / f"shot-{n:02d}.mp4"
        subprocess.run([
            str(FFMPEG_DEFAULT), "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=navy:s=576x1024:r=24:d=3.75",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip),
        ], check=True, timeout=30)
    subprocess.run([
        str(FFMPEG_DEFAULT), "-v", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5",
        "-c:a", "pcm_s16le", "-ac", "1", str(ws / "inputs" / "bgm.wav"),
    ], check=True, timeout=30)
    for i in range(3):
        subprocess.run([
            str(FFMPEG_DEFAULT), "-v", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=1.5",
            "-c:a", "pcm_s16le", "-ac", "1", str(ws / "inputs" / "dialogue" / f"line-{i:04d}.wav"),
        ], check=True, timeout=30)


def test_skill_contracts_and_subtitles(tmp_path):
    contracts = load_contracts()
    assert contracts["ai_tier_policy"]["tier_4_coding_agent_required_for_daily_prod"] is False
    frames = compute_retimed_shot_frames({3: 4960})
    assert frames["1"] == 90
    assert frames["3"] >= 132  # 4960ms + 500ms at 24fps

    zh = condense_zh_deterministic("天啊！這顆毛球居然還會跟著音樂節奏彈來彈去！")
    ok, msg = validate_subtitle_cue(zh, "Fluff ball bounces to music!")
    assert ok, msg

    cache = tmp_path / "subtitles.json"
    subs1 = generate_subtitles([{"text_zh_raw": "天啊！這顆毛球居然會彈跳！", "text_en": "Fluff ball bounces!"}], cache_path=cache)
    assert len(subs1) == 1 and len(subs1[0]["zh"]) <= 12
    # Cache reuse
    subs2 = generate_subtitles([{"text_zh_raw": "ignored"}], cache_path=cache)
    assert subs2 == subs1


def test_full_pipeline_and_restart_artifact_reuse(tmp_path):
    job = create_job(tmp_path, "AutoTestEp", topic="貓咪與洗衣店")
    _make_dummy_clips_and_audio(job)

    res = run_job(tmp_path, job["job_id"])
    assert res["status"] == "COMPLETED"
    assert res["stage"] == "DONE"
    assert res["output_mp4"] and Path(res["output_mp4"]).is_file()
    assert res["output_sha256"]

    # Re-running a completed job must not re-run any stage
    calls = []
    res2 = run_job(
        tmp_path,
        job["job_id"],
        executors={"ASSEMBLE": lambda j, d: calls.append("ASSEMBLE") or {}},
    )
    assert res2["status"] == "COMPLETED"
    assert calls == []


def test_completed_resume_revalidates_delivery_receipt(tmp_path):
    job = create_job(tmp_path, "VerdictResume", topic="確定性交付")
    _make_dummy_clips_and_audio(job)
    done = run_job(tmp_path, job["job_id"])
    assert done["status"] == "COMPLETED"
    ws = Path(job["workspace_dir"])
    receipt_path = ws / "delivery" / "delivery-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    verdict = receipt["verdict"]
    assert receipt["schema"] == "ls5-delivery-receipt/2"
    assert verdict["schema"] == "ls5-delivery-verdict/1" and verdict["ok"] is True
    assert verdict["master_sha256"] == done["output_sha256"]
    assert (verdict["frames"], verdict["fps"]) == (720, 24)
    assert verdict["color"]["bt709"] is True and verdict["color"]["required"] is True
    assert done["artifacts"]["delivery_verdict"]["schema"] == "ls5-delivery-verdict/1"
    assert all(check["status"] == "PASS" for check in verdict["checks"])

    # The produced master itself carries the tags the verdict asserts.
    probe = json.loads(subprocess.run([
        str(FFPROBE_DEFAULT), "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=color_primaries,color_transfer,color_space,color_range", "-of", "json",
        done["output_mp4"],
    ], check=True, capture_output=True, timeout=30).stdout)
    stream = probe["streams"][0]
    assert {field: stream[field] for field in
            ("color_primaries", "color_transfer", "color_space", "color_range")} == {
        "color_primaries": "bt709", "color_transfer": "bt709",
        "color_space": "bt709", "color_range": "tv"}

    # A resumed COMPLETED job re-derives the verdict and runs no stage again.
    calls = []
    resumed = run_job(tmp_path, job["job_id"],
                      executors={"ASSEMBLE": lambda j, d: calls.append("ASSEMBLE") or {}})
    assert resumed["status"] == "COMPLETED" and calls == []

    # An old receipt (written before the versioned verdict) stays readable.
    legacy = {key: receipt[key] for key in
              ("job_id", "final_mp4", "sha256", "bytes", "decode_exit_code", "video_qc")}
    receipt_path.write_text(json.dumps(legacy), encoding="utf-8")
    assert run_job(tmp_path, job["job_id"])["status"] == "COMPLETED"

    # A mismatched receipt fails closed instead of trusting the COMPLETED row.
    receipt_path.write_text(json.dumps({**legacy, "sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(AutoStageError) as mismatch:
        run_job(tmp_path, job["job_id"])
    assert mismatch.value.reason_code == "DELIVERY_VERDICT_MISMATCH"

    # A missing receipt fails closed too, and the row is not relabelled.
    receipt_path.unlink()
    with pytest.raises(AutoStageError) as missing:
        run_job(tmp_path, job["job_id"])
    assert missing.value.reason_code == "DELIVERY_RECEIPT_MISSING"
    assert get_job(tmp_path, job["job_id"])["status"] == "COMPLETED"


def test_untagged_delivery_env_mirrors_color_mode_and_stays_revalidatable(tmp_path, monkeypatch):
    """LS5_DELIVERY_COLOR=0 drives both the auto-producer delivery encode and its QC.

    The delivery is untagged, the verdict records the untagged mode, and a resumed
    COMPLETED job re-validates against that recorded mode (no BT.709 gate). With the
    default environment the same pipeline still delivers a tagged BT.709 master.
    """
    monkeypatch.setenv("LS5_DELIVERY_COLOR", "0")
    job = create_job(tmp_path, "UntaggedDelivery", topic="無色交付")
    _make_dummy_clips_and_audio(job)
    done = run_job(tmp_path, job["job_id"])
    assert done["status"] == "COMPLETED"
    ws = Path(job["workspace_dir"])
    receipt = json.loads((ws / "delivery" / "delivery-receipt.json")
                         .read_text(encoding="utf-8"))
    verdict = receipt["verdict"]
    assert verdict["ok"] is True
    assert verdict["color"]["bt709"] is False
    assert verdict["color"]["required"] is False
    assert verdict["color"]["enabled"] is False
    assert verdict["color"]["mode"] == "untagged"
    stream = json.loads(subprocess.run([
        str(FFPROBE_DEFAULT), "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=color_primaries,color_transfer,color_space,color_range", "-of", "json",
        done["output_mp4"],
    ], check=True, capture_output=True, timeout=30).stdout)["streams"][0]
    assert all(stream.get(field) is None for field in
               ("color_primaries", "color_transfer", "color_space", "color_range"))
    # A resumed COMPLETED job re-derives the verdict from the recorded untagged mode.
    resumed = run_job(tmp_path, job["job_id"])
    assert resumed["status"] == "COMPLETED"

    # Default environment: the tagged BT.709 delivery is unchanged.
    monkeypatch.delenv("LS5_DELIVERY_COLOR", raising=False)
    tagged_job = create_job(tmp_path, "TaggedDelivery", topic="預設有色")
    _make_dummy_clips_and_audio(tagged_job)
    tagged_done = run_job(tmp_path, tagged_job["job_id"])
    assert tagged_done["status"] == "COMPLETED"
    tagged_receipt = json.loads(
        (Path(tagged_job["workspace_dir"]) / "delivery" / "delivery-receipt.json")
        .read_text(encoding="utf-8"))
    tagged_verdict = tagged_receipt["verdict"]
    assert tagged_verdict["ok"] is True
    assert tagged_verdict["color"]["bt709"] is True
    assert tagged_verdict["color"]["enabled"] is True
    assert tagged_verdict["color"]["mode"] == "bt709"


def test_crash_resume_pause_retry_and_failure_isolation(tmp_path):
    job_a = create_job(tmp_path, "FailJob", topic="fail")
    job_b = create_job(tmp_path, "PassJob", topic="pass")
    _make_dummy_clips_and_audio(job_b)

    # Pause & resume
    paused = pause_job(tmp_path, job_b["job_id"])
    assert paused["status"] == "PAUSED"
    resumed = resume_job(tmp_path, job_b["job_id"])
    assert resumed["status"] == "QUEUED"

    # Simulate Job A failing in KEYFRAMES with bounded retries (max=2 -> 3 total attempts)
    kf_calls = []

    def fail_kf(j, d):
        kf_calls.append(1)
        if j["job_id"] == job_a["job_id"]:
            raise AutoStageError("COMFY_TIMEOUT", "Simulated GPU timeout")
        return {"reused_keyframes": True}

    results = run_all(tmp_path, executors={"KEYFRAMES": fail_kf})
    by_id = {r["job_id"]: r for r in results}
    assert by_id[job_a["job_id"]]["status"] == "FAILED"
    assert by_id[job_a["job_id"]]["failure_code"] == "F-TIMEOUT"
    assert len(kf_calls) == 4  # 3 for job_a (1 + 2 retries), 1 for job_b
    assert by_id[job_b["job_id"]]["status"] == "COMPLETED"

    # Retry Job A resets retries and allows completion
    retried = retry_job(tmp_path, job_a["job_id"])
    assert retried["status"] == "QUEUED"
    assert retried["retries"] == 0


def test_paid_api_guard_prevents_duplicate_charges(tmp_path):
    free_job = create_job(tmp_path, "FreeJob", allow_paid_apis=False)
    try:
        record_paid_call(tmp_path, free_job["job_id"], "VOICE", "line-0", 0.05, lambda: {"id": "tx1"})
        assert False, "Expected AutoStageError when allow_paid_apis=False"
    except AutoStageError as exc:
        assert exc.reason_code == "COMFY_SUBMIT_REJECTED"

    paid_job = create_job(tmp_path, "PaidJob", allow_paid_apis=True)
    calls = []
    r1 = record_paid_call(tmp_path, paid_job["job_id"], "VOICE", "line-0", 0.05, lambda: calls.append(1) or {"id": "tx1"})
    r2 = record_paid_call(tmp_path, paid_job["job_id"], "VOICE", "line-0", 0.05, lambda: calls.append(2) or {"id": "tx2"})
    assert r1["reused_receipt"] is False
    assert r2["reused_receipt"] is True
    assert len(calls) == 1
    assert get_job(tmp_path, paid_job["job_id"])["cost_usd"] == 0.05


def test_studio_auto_production_loopback_api(tmp_path):
    with StudioServer(0, Receipts.open(tmp_path), api_only=False) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Create job via POST
            req = urllib.request.Request(
                f"{server.origin}/api/auto-production/jobs",
                data=json.dumps({"title": "StudioUITest", "topic": "洗衣店"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": server.origin},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                created = json.loads(resp.read().decode("utf-8"))
            job_id = created["job_id"]

            # Complete job deterministically then verify GET jobs & GET media
            _make_dummy_clips_and_audio(created)
            done = run_job(tmp_path, job_id)
            assert done["status"] == "COMPLETED"

            with urllib.request.urlopen(f"{server.origin}/api/auto-production/jobs", timeout=5) as resp:
                assert resp.status == 200
                jobs = json.loads(resp.read().decode("utf-8"))["jobs"]
                assert any(j["job_id"] == job_id and j["status"] == "COMPLETED" for j in jobs)

            with urllib.request.urlopen(f"{server.origin}/api/auto-production/contracts", timeout=5) as resp:
                assert resp.status == 200
                assert json.loads(resp.read().decode("utf-8"))["schema"] == "ls5-skill-contracts-v1"

            with urllib.request.urlopen(f"{server.origin}/api/auto-production/jobs/{job_id}/media", timeout=5) as resp:
                assert resp.status == 200
                assert resp.headers.get("Content-Type") == "video/mp4"
                assert len(resp.read()) > 1000

            with urllib.request.urlopen(f"{server.origin}/auto-production.js", timeout=5) as resp:
                assert resp.status == 200
                assert b"auto-prod-form" in resp.read()

            rep = build_report(tmp_path)
            assert rep["coding_agent_tokens_used"] == 0
        finally:
            server.shutdown()


def test_custom_9shot_multicue_retiming_and_spec_cli(tmp_path: Path) -> None:
    from production.auto_producer import _default_audio_prep, _default_subtitles, list_jobs, main as ap_main

    spec = {
        "mode": "custom_story",
        "title": "NineShotCustom",
        "shots": [{"number": n, "ref_slots": [], "keyframe_prompt": f"k{n}", "video_prompt": f"v{n}"} for n in range(1, 10)],
        "dialogue": [
            {"shot": 1, "speaker": "A", "text": "第一句", "text_zh_compact": "第一句", "text_en": "Line one."},
            {"shot": 1, "speaker": "B", "text": "第二句", "text_zh_compact": "第二句", "text_en": "Line two."},
            {"shot": 9, "speaker": "A", "text": "第九鏡台詞", "text_zh_compact": "第九鏡台詞", "text_en": "Shot nine line."},
        ],
    }
    spec_file = tmp_path / "custom_spec.json"
    spec_file.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    data_dir = tmp_path / "ap-data"
    assert ap_main(["create", "--data-dir", str(data_dir), "--title", "NineShotCustom", "--spec-file", str(spec_file)]) == 0
    jobs = list_jobs(data_dir)
    assert len(jobs) == 1
    job = jobs[0]
    ws = Path(job["workspace_dir"])
    import wave as _wave
    for idx, dur_ms in ((0, 2600), (1, 2400), (2, 2000)):
        wp = ws / "inputs" / "dialogue" / f"line-{idx:04d}.wav"
        wp.parent.mkdir(parents=True, exist_ok=True)
        with _wave.open(str(wp), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(48000)
            wf.writeframes(b"\x01\x00" * int(48000 * dur_ms / 1000))

    prep = _default_audio_prep(job, data_dir)
    assert prep["reused_timeline"] is False
    tl = json.loads((ws / "inputs" / "timeline.json").read_text(encoding="utf-8"))
    assert len(tl["shot_frames"]) == 9
    # Shot 1 has 2600 + 250 + 2400 = 5250ms (+500ms pad = 5750ms -> >=138 frames)
    assert tl["shot_frames"]["1"] >= 138
    assert tl["shot_frames"]["9"] >= 90

    sub_res = _default_subtitles(job, data_dir)
    assert sub_res["count"] == 3
    subs = json.loads((ws / "inputs" / "subtitles.json").read_text(encoding="utf-8"))
    assert subs[0] == {"zh": "第一句", "en": "Line one."}
    assert subs[2] == {"zh": "第九鏡台詞", "en": "Shot nine line."}


# ---------------------------------------------------------------------------
# G1 (LS5_ADAPTIVE_MODEL_PLAN) and G3 (LS5_CONSISTENCY_GATE) glue
# ---------------------------------------------------------------------------
import sqlite3 as _sqlite3


def _kf_profile(pid, quality, success, **extra):
    return {"id": pid, "kind": "image", "license": "apache-2.0", "quality": quality,
            "success_rate": success, "backends": ["cuda"], **extra}


_ADAPTIVE_ROUTING = {
    "adaptive": {
        "complexity": "hard",
        "scene": {"character_count": 1, "motion_intensity": "low"},
        "hardware": {"backends": ["cuda"], "vram_gib": 12},
        "candidates": {
            "KEYFRAMES": [
                _kf_profile("kf-a", 0.92, 0.80),
                _kf_profile("kf-b", 0.95, 0.85),
                # Highest raw score, but below the hard-tier floor 0.9: must never win.
                _kf_profile("kf-c", 0.85, 1.00),
                # Clears the floor but does not fit 12 GiB VRAM.
                _kf_profile("kf-d", 0.99, 0.99, vram_gib=24),
            ],
            "CLIPS": [{**_kf_profile("h3-int8", 0.93, 0.9), "kind": "video"}],
        },
    },
}


def _fake_stage_executors(seen):
    def stage(name):
        def run(job, data_dir):
            seen.append((name, job.get("adaptive_plan")))
            return {}
        return run
    return {name: stage(name) for name in ("AUDIO_PREP", "SUBTITLES", "KEYFRAMES", "CLIPS", "ASSEMBLE", "QC")}


def _experience_rows(data_dir):
    with _sqlite3.connect(data_dir / "auto_production.sqlite3") as conn:
        conn.row_factory = _sqlite3.Row
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='generation_experience_v1'").fetchone()
        if not exists:
            return []
        return [dict(r) for r in conn.execute("SELECT * FROM generation_experience_v1 ORDER BY created_at")]


def test_g1_flag_off_keeps_routing_and_records_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("LS5_ADAPTIVE_MODEL_PLAN", raising=False)
    job = create_job(tmp_path, "AdaptiveOff", topic="t", stage_routing=_ADAPTIVE_ROUTING)
    seen = []
    res = run_job(tmp_path, job["job_id"], executors=_fake_stage_executors(seen))
    assert res["status"] == "COMPLETED"
    assert all(plan is None for _, plan in seen)
    assert "adaptive_plan" not in res["artifacts"]
    assert _experience_rows(tmp_path) == []


def test_g1_plan_respects_floor_picks_deterministic_winner_and_records_experience(tmp_path, monkeypatch):
    monkeypatch.setenv("LS5_ADAPTIVE_MODEL_PLAN", "1")
    job = create_job(tmp_path, "AdaptiveOn", topic="t", stage_routing=_ADAPTIVE_ROUTING)
    seen = []
    res = run_job(tmp_path, job["job_id"], executors=_fake_stage_executors(seen))
    assert res["status"] == "COMPLETED"
    plans = {name: plan for name, plan in seen if plan is not None}
    assert set(plans) == {"KEYFRAMES", "CLIPS"}
    kf = plans["KEYFRAMES"]
    assert kf["model"] == "kf-b" and kf["applied"] is True and kf["complexity"] == "hard"
    assert "kf-c" not in kf["scores"] and "kf-d" not in kf["scores"]
    assert kf["route"] == "LOCAL"
    assert plans["CLIPS"]["model"] == "h3-int8"
    assert res["artifacts"]["adaptive_plan"]["KEYFRAMES"]["model"] == "kf-b"
    assert all(plan is None for name, plan in seen if name not in ("KEYFRAMES", "CLIPS"))

    rows = _experience_rows(tmp_path)
    assert [(r["model_name"], r["qc_passed"], r["platform"]) for r in rows] == [
        ("kf-b", 1, "LOCAL"), ("h3-int8", 1, "LOCAL")]
    params = json.loads(rows[0]["params_json"])
    assert params["stage"] == "KEYFRAMES" and params["quality"] == 0.95 and params["success"] is True

    # Deterministic: a second job with the same evidence picks the same winner.
    job2 = create_job(tmp_path, "AdaptiveOn2", topic="t", stage_routing=_ADAPTIVE_ROUTING)
    seen2 = []
    run_job(tmp_path, job2["job_id"], executors=_fake_stage_executors(seen2))
    assert [p["model"] for n, p in seen2 if n == "KEYFRAMES"] == ["kf-b"]


def test_g1_pinned_profile_below_floor_falls_back_and_failure_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("LS5_ADAPTIVE_MODEL_PLAN", "1")
    routing = {**_ADAPTIVE_ROUTING, "model_profiles": {"KEYFRAMES": "kf-c"}}
    job = create_job(tmp_path, "AdaptivePinned", topic="t", stage_routing=routing)
    seen = []
    executors = _fake_stage_executors(seen)

    def failing_kf(job_row, data_dir):
        seen.append(("KEYFRAMES", job_row.get("adaptive_plan")))
        raise AutoStageError("COMFY_UNKNOWN", "lost")

    executors["KEYFRAMES"] = failing_kf
    res = run_job(tmp_path, job["job_id"], executors=executors)
    assert res["status"] == "FAILED"
    plan = seen[-1][1]
    assert plan["pinned"] == "kf-c" and plan["model"] is None and plan["applied"] is False
    rows = _experience_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["qc_passed"] == 0 and rows[0]["model_name"] == ""


def _solid_png(path, color):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (90, 160), color).save(path, "PNG")


def _solid_clip(path, color_hex, frames=24):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        str(FFMPEG_DEFAULT), "-v", "error", "-y", "-f", "lavfi",
        "-i", f"color=c=0x{color_hex}:s=144x256:r=24:d={frames / 24:.4f}",
        "-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path),
    ], check=True, timeout=30)


def _gate_workspace(tmp_path, drift_shots=(2,)):
    job = create_job(tmp_path, "GateJob", topic="t")
    ws = Path(job["workspace_dir"])
    (ws / "inputs" / "timeline.json").write_text(json.dumps({
        "shot_frames": {"1": 24, "2": 24, "3": 24}, "total_frames": 72, "total_dur_s": 3.0, "cues": [],
    }), encoding="utf-8")
    for n in (1, 2, 3):
        _solid_png(ws / "keyframes" / f"shot-{n:02d}-start.png", (40, 60, 120))
        _solid_clip(ws / "clips" / f"shot-{n:02d}.mp4", "D23C1E" if n in drift_shots else "283C78")
    return job, ws


def _regenerator(calls, color_hex="283C78"):
    def regenerate(job, data_dir):
        ws = Path(job["workspace_dir"])
        for n in (1, 2, 3):
            clip = ws / "clips" / f"shot-{n:02d}.mp4"
            if not clip.is_file():  # same per-slot skip rule as comfy_local_exec.ensure_clips
                calls.append(n)
                _solid_clip(clip, color_hex)
        return {}
    return regenerate


def test_g3_flag_off_is_exactly_current_behaviour(tmp_path, monkeypatch):
    from production.auto_producer import _consistency_gate
    monkeypatch.delenv("LS5_CONSISTENCY_GATE", raising=False)
    job, ws = _gate_workspace(tmp_path)
    before = {p.name: p.read_bytes() for p in (ws / "clips").iterdir()}
    assert _consistency_gate(job, tmp_path, _regenerator([])) is None

    clip_calls = []
    executors = _fake_stage_executors([])
    executors["CLIPS"] = lambda j, d: clip_calls.append(1) or {}
    res = run_job(tmp_path, job["job_id"], executors=executors)
    assert res["status"] == "COMPLETED" and clip_calls == [1] and "consistency_gate" not in res["artifacts"]
    assert {p.name: p.read_bytes() for p in (ws / "clips").iterdir()} == before
    assert not (ws / "comfy_prompts.json").exists()


def test_g3_detects_drift_and_regenerates_only_that_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("LS5_CONSISTENCY_GATE", "1")
    job, ws = _gate_workspace(tmp_path)
    untouched = {n: (ws / "clips" / f"shot-{n:02d}.mp4").read_bytes() for n in (1, 3)}
    regen_calls = []
    executors = _fake_stage_executors([])
    executors["CLIPS"] = _regenerator(regen_calls)
    res = run_job(tmp_path, job["job_id"], executors=executors)
    assert res["status"] == "COMPLETED"
    gate = res["artifacts"]["consistency_gate"]
    assert gate["initial"]["suspects"] == [2]
    assert gate["repair"]["cleared_slots"] == ["clip-02"] and gate["repair"]["tier"] == "L1"
    assert regen_calls == [2]
    assert gate["status"] == "REPAIRED" and gate["after"]["suspects"] == []
    for n, raw in untouched.items():
        assert (ws / "clips" / f"shot-{n:02d}.mp4").read_bytes() == raw
    quarantined = [p.name for p in (ws / "repair-quarantine").iterdir()]
    assert len(quarantined) == 1 and quarantined[0].endswith("-shot-02.mp4")
    prompts = json.loads((ws / "comfy_prompts.json").read_text(encoding="utf-8"))
    assert set(prompts) == {"clip-02"} and prompts["clip-02"]["regenerate_attempt"] == 1


def test_g3_no_regenerator_is_deterministic_noop(tmp_path, monkeypatch):
    from production.auto_producer import _consistency_gate
    monkeypatch.setenv("LS5_CONSISTENCY_GATE", "1")
    job, ws = _gate_workspace(tmp_path)
    before = {p.name: p.read_bytes() for p in (ws / "clips").iterdir()}
    first = _consistency_gate(job, tmp_path, None)
    second = _consistency_gate(job, tmp_path, None)
    assert first["status"] == second["status"] == "REPORTED"
    assert first["initial"]["suspects"] == second["initial"]["suspects"] == [2]
    assert {p.name: p.read_bytes() for p in (ws / "clips").iterdir()} == before
    assert not (ws / "repair-quarantine").exists()


def test_g3_circuit_breaker_still_trips_when_drift_persists(tmp_path, monkeypatch):
    from production.auto_producer import _consistency_gate
    monkeypatch.setenv("LS5_CONSISTENCY_GATE", "1")
    job, ws = _gate_workspace(tmp_path)
    calls = []
    drifting_again = _regenerator(calls, color_hex="D23C1E")
    first = _consistency_gate(job, tmp_path, drifting_again)
    assert first["status"] == "UNRESOLVED" and calls == [2] and first["after"]["suspects"] == [2]
    second = _consistency_gate(job, tmp_path, drifting_again)
    assert second["repair"]["action"] == "CIRCUIT_BREAKER_TRIPPED" and second["status"] == "UNRESOLVED"
    assert calls == [2]  # never a second regeneration
    assert (ws / "clips" / "shot-02.mp4").is_file()
