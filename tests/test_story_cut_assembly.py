from array import array
from hashlib import sha256
import json
from math import sin, tau
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from job_queue import COMFY_NAMESPACE
from media_runtime import BIN, VIDEO_DIR
from production.assemble_comfy import run_encoder, trim_and_normalize
from production.assemble_story_cut import assemble, cut_segment
from production.episode_foley import encode_pcm
from story_cut import Cut, check_selected


STORY = "73a9a17e-a3fe-4c80-b6bf-ef87d3347aa4"
SELECTION = Cut.model_validate_json(json.dumps({"story_operation_id": STORY, "selected": []}))


def test_h3_cut_keeps_both_endpoints_and_rejects_a_changed_plan():
    from comfy_reconcile import json_sha256

    picked = [0, 2, 5, 7]
    shot = {"used_frames": 4, "source_spec": {"frames": 8},
            "conform_index_sha256": json_sha256(picked)}
    assert cut_segment(shot) == {"in_frame": 0, "frames": 4, "frame_indices": picked}
    with pytest.raises(ValueError, match="conform"):
        cut_segment({**shot, "conform_index_sha256": "0" * 64})
    assert cut_segment({"used_frames": 4}) == {"in_frame": 0, "frames": 4}


def test_h3_conform_decodes_selected_source_frames_in_order(tmp_path):
    from comfy_reconcile import json_sha256

    if not (BIN / "ffmpeg.exe").is_file():
        pytest.skip("LS4 pinned media runtime is unavailable")
    source = tmp_path / "source.mp4"
    target = tmp_path / "normalized.mp4"
    run_encoder(["-f", "lavfi", "-i", "color=black:s=16x16:r=24", "-filter_threads", "1",
                 "-vf", "geq=lum=20+20*N:cb=128:cr=128", "-frames:v", "8", "-c:v", "libx264",
                 "-threads:v", "1", source.name], folder=tmp_path, timeout=10)
    picked = [0, 2, 5, 7]
    segment = cut_segment({"used_frames": 4, "source_spec": {"frames": 8},
                           "conform_index_sha256": json_sha256(picked)})
    trim_and_normalize(source, target, segment, {"width": 16, "height": 16, "fps": 24}, timeout=10)

    def luma(path):
        raw = run_encoder(["-threads", "1", "-i", path.name, "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
                          folder=tmp_path, timeout=10).stdout
        return raw[::384]

    source_frames = luma(source)
    expected = [source_frames[index] for index in picked]
    assert all(abs(a - b) <= 2 for a, b in zip(luma(target), expected, strict=True))


@pytest.mark.parametrize(("mismatch", "status"), [
    ("provider_id", "UNVERIFIED_CLIP"),
    ("digest", "UNVERIFIED_CLIP"),
    ("native_frames", "VIDEO_SPEC_MISMATCH"),
    (None, "READY"),
])
def test_selection_checks_the_original_h3_output_and_fixes_conform(mismatch, status):
    source = {"story_operation_id": STORY, "story_sha256": "a" * 64}
    provider = "fbc1c06d-17e4-4172-9cff-996a3fffd11a"
    digest = "b" * 64
    route = {"model": "pika-h3-flex", "native_frames": 226, "width": 288, "height": 512, "fps": 24}
    job = {
        "operation_id": "2a430af5-4e53-45db-accd-6182cd479ee4", "status": "COMPLETED",
        "snapshot": {"story_operation_id": STORY, "plan_sha256": "c" * 64,
                     "story_trial": {"number": 6, "source_sha256": source["story_sha256"], "assets": {},
                                     "video_route": route}},
        "node_attempts": [{
            "provider_job_id": provider, "adapter": COMFY_NAMESPACE, "status": "SUCCEEDED",
            "artifact_available": True, "evidence_sha256": digest,
            "artifact": {"provider_job_id": "other" if mismatch == "provider_id" else provider,
                         "sha256": "d" * 64 if mismatch == "digest" else digest, "full_decode": "PASS",
                         "video": {"width": 288, "height": 512, "fps": 24,
                                   "frames": 225 if mismatch == "native_frames" else 226}},
        }],
    }
    story = SimpleNamespace(fps=24, aspect_ratio="9:16")
    shot = SimpleNamespace(number=6, start_frame=960, end_frame=1152)
    result = check_selected(job, source, story, shot, provider, {})
    assert result["status"] == status
    if status == "READY":
        indices = cut_segment(result)["frame_indices"]
        assert (indices[0], indices[-1], len(indices), len(set(indices))) == (0, 225, 192, 192)


def test_incomplete_cut_has_no_output(tmp_path, monkeypatch):
    monkeypatch.setattr("production.assemble_story_cut.check", lambda *_: {"status": "CUT_INCOMPLETE"})
    output = tmp_path / "cut"
    assert assemble(tmp_path, SELECTION, tmp_path / "missing", output)["status"] == "CUT_INCOMPLETE"
    assert not output.exists()


@pytest.fixture
def cut_inputs(tmp_path, monkeypatch, request):
    if not (BIN / "ffmpeg.exe").is_file():
        pytest.skip("LS4 pinned media runtime is unavailable")
    video_dir = tmp_path / VIDEO_DIR
    video_dir.mkdir()
    aspect = getattr(request, "param", "9:16")
    contrast = aspect == "contrast"
    if contrast:
        aspect = "9:16"
    moving = aspect == "moving"
    if moving:
        aspect = "9:16"
    size = "256x144" if aspect == "16:9" else "144x256"
    rows = []
    colors = ("0x222222", "0xEEEEEE") if contrast else ("red", "blue")
    for index, color in enumerate(colors, 1):
        source = tmp_path / f"{index}.mp4"
        subprocess.run([str(BIN / "ffmpeg.exe"), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        (f"{'testsrc2' if index == 1 else 'testsrc'}=s={size}:r=24" if moving
                         else f"color={color}:s={size}:r=24"),
                        "-frames:v", "13", "-c:v", "libx264",
                        "-threads", "1", str(source)], check=True, timeout=15)
        digest = sha256(source.read_bytes()).hexdigest()
        source.rename(video_dir / f"{digest}.mp4")
        rows.append({"shot": index, "status": "READY", "operation_id": str(index),
                     "provider_job_id": str(index), "source_sha256": digest,
                     "start_frame": (index - 1) * 12, "end_frame": index * 12, "used_frames": 12})
    report = {"status": "CUT_READY", "story_operation_id": STORY, "story_sha256": "a" * 64,
              "frames": 24, "fps": 24, "aspect_ratio": aspect, "shots": rows}
    monkeypatch.setattr("production.assemble_story_cut.check", lambda *_: report)
    monkeypatch.setattr("production.assemble_story_cut.quiet_hours", lambda *_: False)
    audio = tmp_path / "audio"
    audio.mkdir()
    wav = encode_pcm(array("h", [0] * 12000 + [int(3000 * sin(tau * i / 120)) for i in range(24000)] + [0] * 12000))
    captions = "1\n00:00:00,250 --> 00:00:00,750\n［音效］\n".encode()
    files = {"soundtrack.wav": wav, "sound-captions.srt": captions}
    for name, body in files.items():
        (audio / name).write_bytes(body)
    (audio / "audio-receipt.json").write_text(json.dumps({
        "story_operation_id": STORY, "story_sha256": report["story_sha256"], "frames": 24,
        "files": {name: sha256(body).hexdigest() for name, body in files.items()},
    }), encoding="utf-8")
    return audio, report


def test_assembly_uses_frozen_picture_sound_and_subtitles(tmp_path, cut_inputs):
    audio, report = cut_inputs
    output = tmp_path / "cut"
    saved = {"operation_id": STORY, "preflight": report}
    result = assemble(tmp_path, SELECTION, audio, output, saved_cut=saved)
    assert result["status"] == "ASSEMBLED_FOR_REVIEW"
    assert result["video"] == {"width": 1080, "height": 1920, "fps": 24, "frames": 24}
    assert result["full_decode"] == "PASS"
    assert result["shots"] == report["shots"]
    assert result["cut_operation_id"] == STORY
    assert result["technical_checks"]["suspected_freeze_intervals_ms"] == [[0, 500], [500, 1000]]
    assert (output / "sound-captions.srt").read_bytes() == (audio / "sound-captions.srt").read_bytes()
    assert json.loads((output / "receipt.json").read_bytes()) == result


def test_local_portrait_2k_burns_traditional_chinese_subtitles(tmp_path, cut_inputs):
    from production.film_pipeline import FONT

    if not FONT.is_file():
        pytest.skip("LS4 Traditional Chinese font is unavailable")
    audio, _ = cut_inputs
    output = tmp_path / "portrait-2k"
    result = assemble(tmp_path, SELECTION, audio, output, portrait_size=(1440, 2560), burn_font=FONT)
    assert result["video"] == {"width": 1440, "height": 2560, "fps": 24, "frames": 24}
    assert result["full_decode"] == "PASS"
    assert result["burned_subtitle_font_sha256"] == sha256(FONT.read_bytes()).hexdigest()
    source = output / "story.mp4"
    outside = run_encoder(["-ss", "0.083333", "-i", str(source), "-vf", "scale=144:256",
                           "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                          folder=tmp_path, timeout=10).stdout
    caption = run_encoder(["-ss", "0.333333", "-i", str(source), "-vf", "scale=144:256",
                           "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                          folder=tmp_path, timeout=10).stdout
    assert len(outside) == len(caption) == 144 * 256
    assert max(caption) > max(outside) + 30


@pytest.mark.parametrize("cut_inputs", ["16:9"], indirect=True)
def test_generic_cut_exports_landscape_mp4_and_separate_tracks(tmp_path, cut_inputs):
    audio, _ = cut_inputs
    output = tmp_path / "landscape"
    result = assemble(tmp_path, SELECTION, audio, output)
    assert result["video"] == {"width": 1920, "height": 1080, "fps": 24, "frames": 24}
    assert result["full_decode"] == "PASS"
    assert set(result["files"]) == {"story.mp4", "soundtrack.wav", "sound-captions.srt"}


def test_assembly_rejects_changed_sound_before_output(tmp_path, cut_inputs):
    audio, _ = cut_inputs
    (audio / "soundtrack.wav").write_bytes(b"changed")
    output = tmp_path / "cut"
    with pytest.raises(ValueError, match="changed"):
        assemble(tmp_path, SELECTION, audio, output)
    assert not output.exists()


def test_assembly_rechecks_saved_cut_before_output(tmp_path, cut_inputs):
    audio, report = cut_inputs
    saved = {"operation_id": STORY, "preflight": {**report, "story_sha256": "different"}}
    output = tmp_path / "cut"
    with pytest.raises(ValueError, match="no longer matches"):
        assemble(tmp_path, SELECTION, audio, output, saved_cut=saved)
    assert not output.exists()


def test_assembly_waits_for_disk_space(tmp_path, cut_inputs, monkeypatch):
    audio, _ = cut_inputs
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage._replace(free=0))
    output = tmp_path / "cut"
    assert assemble(tmp_path, SELECTION, audio, output)["status"] == "DISK_SPACE_LIMIT"
    assert not output.exists()


def test_story_assembly_reuses_only_verified_segments(tmp_path, cut_inputs, monkeypatch):
    from production.segment_cache import CACHE_DIR, PART_NAME

    audio, report = cut_inputs
    cold = assemble(tmp_path, SELECTION, audio, tmp_path / "cold", reuse_segments=True)
    assert cold["segment_reuse"] == {"reused": 0, "encoded": 2}
    warm = assemble(tmp_path, SELECTION, audio, tmp_path / "warm", reuse_segments=True)
    assert warm["segment_reuse"] == {"reused": 2, "encoded": 0}
    assert warm["segment_work"] == [row | {"action": "reused"} for row in cold["segment_work"]]
    assert warm["files"] == cold["files"]
    entries = sorted((tmp_path / CACHE_DIR).glob("*/" + PART_NAME))
    assert len(entries) == 2
    entries[0].write_bytes(b"corrupted cached video")
    repaired = assemble(tmp_path, SELECTION, audio, tmp_path / "repaired", reuse_segments=True)
    assert repaired["segment_reuse"] == {"reused": 1, "encoded": 1}
    assert repaired["files"] == cold["files"]
    assert entries[0].read_bytes() == b"corrupted cached video"

    def failed_save(*_):
        raise OSError("fixture cache disk is unavailable")

    monkeypatch.setattr("production.segment_cache.SegmentCache.save", failed_save)
    fallback = assemble(tmp_path, SELECTION, audio, tmp_path / "write-failed", reuse_segments=True)
    assert fallback["segment_reuse"] == {"reused": 1, "encoded": 1, "cache_write_failures": 1}
    assert fallback["files"] == cold["files"]

@pytest.mark.parametrize("cut_inputs", ["moving"], indirect=True)
def test_finish_reuses_original_id_and_delivers_verified_files_after_reopen(tmp_path, cut_inputs, monkeypatch):
    from contextlib import closing
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    from threading import Thread
    from uuid import uuid4

    from content_index import digest_json
    from production.story_finish import FinishRequest
    from receipts import Receipts
    from studio import StudioServer
    from story_review import FILES
    from vision_batches import VisionBatches

    audio, preflight = cut_inputs
    monkeypatch.setattr("production.story_finish.check", lambda *_: preflight)
    cut_id, original = str(uuid4()), str(uuid4())
    saved = {"status": "SAVED", "operation_id": cut_id, "story_operation_id": STORY,
             "selected": [], "preflight": preflight}
    payload = {"operation_id": original, "cut_operation_id": cut_id,
               "audio_dir": "audio", "audio_receipt_sha256": digest_json(json.loads(
                   (audio / "audio-receipt.json").read_bytes())),
               "checks": [{"frame": 4, "check": "Is this a moving test pattern?", "expect": "yes"}]}
    monkeypatch.setattr(VisionBatches, "run_worker", lambda *_args, **_kwargs: None)
    receipts = Receipts.open(tmp_path)
    with StudioServer(0, receipts, api_only=True) as server:
        with closing(server.jobs.connect()) as db, db:
            db.execute("INSERT INTO story_cuts_v1 VALUES (?,?,?,?,?)",
                       (cut_id, STORY, 1, "0" * 64, json.dumps(saved)))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            def submit(value):
                request = Request(server.origin + "/api/story-finishes", data=json.dumps(value).encode(),
                                  headers={"Origin": server.origin, "Content-Type": "application/json"})
                with urlopen(request, timeout=5) as response:
                    return json.load(response)

            started = submit(payload)
            assert started["status"] == "QUEUED"
            assert submit(payload) == started
            assert submit({**payload, "operation_id": str(uuid4())}) == started
            with pytest.raises(HTTPError, match="409"):
                submit({**payload, "audio_receipt_sha256": "0" * 64})
            offline = audio.with_name("audio-offline")
            audio.rename(offline)
            server.story_finishes.advance(original)
            assert server.story_finishes.get(original)["status"] == "WAITING_FOR_LOCAL_INPUT"
            offline.rename(audio)

            broken = audio.with_name("audio-broken")
            broken.mkdir()
            (broken / "sound-captions.srt").write_bytes((audio / "sound-captions.srt").read_bytes())
            invalid_wav = b"not a sound file"
            (broken / "soundtrack.wav").write_bytes(invalid_wav)
            broken_receipt = json.loads((audio / "audio-receipt.json").read_bytes())
            broken_receipt["files"]["soundtrack.wav"] = sha256(invalid_wav).hexdigest()
            (broken / "audio-receipt.json").write_text(json.dumps(broken_receipt), encoding="utf-8")
            malformed = submit({**payload, "operation_id": str(uuid4()), "audio_dir": broken.name,
                                "audio_receipt_sha256": digest_json(broken_receipt)})
            server.story_finishes.advance(malformed["operation_id"])
            assert server.story_finishes.get(malformed["operation_id"])["status"] == "BLOCKED"

            server.story_finishes.advance(original)
            waiting = server.story_finishes.get(original)
            assert waiting["status"] == "WAITING_FOR_VISION"
            assert waiting["review_operation_id"] == started["review_operation_id"]
            vision_id = waiting["vision_operation_id"]
            with closing(server.jobs.connect("ro")) as db:
                request = json.loads(db.execute("SELECT request FROM vision_batches_v1 WHERE operation_id=?",
                                                (vision_id,)).fetchone()[0])
            assert request["policy"] == "two_stage"
            assert request["media"]["source"]["bundle_sha256"] == waiting["bundle_sha256"]
            with monkeypatch.context() as guarded:
                def repeated_io(*_):
                    pytest.fail("An unchanged pending vision batch did extra I/O")

                guarded.setattr(server.story_finishes, "sound", repeated_io)
                guarded.setattr(server.story_finishes, "save_state", repeated_io)
                guarded.setattr("production.story_finish.read_receipt", repeated_io)
                for _ in range(30):  # 60 seconds at the production 2-second cadence
                    server.story_finishes.advance(original)
        finally:
            server.shutdown()
            worker.join(5)

    with StudioServer(0, receipts, api_only=True) as reopened:
        with closing(reopened.jobs.connect()) as db, db:
            db.execute("UPDATE vision_batches_v1 SET status='REVIEW_READY',result=? WHERE operation_id=?",
                       (json.dumps({"disposition": "CONFIRMED_ISSUE"}), vision_id))
        attempts = iter([{"status": "WAITING_FOR_APPROVED_RETAKE", "missing_shots": [2]},
                         {"status": "REPAIR_SELECTION_SAVED"}])
        monkeypatch.setattr("production.story_finish.repair", lambda *_args: next(attempts))
        reopened.story_finishes.advance(original)
        held = reopened.story_finishes.get(original)
        assert held["status"] == "WAITING_FOR_APPROVED_RETAKE"
        assert held["missing_shots"] == [2]
        replacement = held["repair_ids"]
        with closing(reopened.jobs.connect()) as db, db:
            replacement_cut = replacement["cut_operation_id"]
            db.execute("INSERT INTO story_cuts_v1 VALUES (?,?,?,?,?)",
                       (replacement_cut, STORY, 2, "1" * 64,
                        json.dumps({**saved, "operation_id": replacement_cut})))
        reopened.story_finishes.advance(original)
        restarted = reopened.story_finishes.get(original)
        assert restarted["status"] == "QUEUED"
        assert restarted["prior_cut"]["vision_operation_id"] == vision_id
        reopened.story_finishes.advance(original)
        with closing(reopened.jobs.connect()) as db, db:
            db.execute("UPDATE vision_batches_v1 SET status='REVIEW_READY',result=? WHERE operation_id=?",
                       (json.dumps({"disposition": "NO_FLAG"}), replacement["vision_operation_id"]))
        reopened.story_finishes.advance(original)
        finished = reopened.story_finishes.get(original)
        assert finished["status"] == "READY_FOR_DELIVERY"
        assert finished["operation_id"] == original
        assert finished["prior_cut"]["review_operation_id"] == started["review_operation_id"]
        assert finished["review_operation_id"] == replacement["review_operation_id"]
        assert finished["vision_operation_id"] == replacement["vision_operation_id"]
        assert set(finished["files"]) == FILES.keys()
        reopened.story_finishes.advance(original)
        assert reopened.story_finishes.get(original) == finished

        foreign_id = str(uuid4())
        foreign_request = FinishRequest.model_validate_json(json.dumps({
            **payload, "operation_id": foreign_id,
            "checks": [{"frame": 4, "check": "Are the colors visible?", "expect": "yes"}],
        }))
        foreign = reopened.story_finishes.submit(foreign_request)
        reopened.story_finishes.advance(foreign_id)
        with closing(reopened.jobs.connect()) as db, db:
            child = foreign["vision_operation_id"]
            row = db.execute("SELECT request FROM vision_batches_v1 WHERE operation_id=?", (child,)).fetchone()
            wrong = json.loads(row[0])
            wrong["media"]["checks"][0]["check"] = "Does the unrelated picture show a cow?"
            db.execute("UPDATE vision_batches_v1 SET request=?,status='REVIEW_READY',result=? WHERE operation_id=?",
                       (json.dumps(wrong), json.dumps({"disposition": "NO_FLAG"}), child))
        reopened.story_finishes.advance(foreign_id)
        blocked = reopened.story_finishes.get(foreign_id)
        assert blocked["status"] == "BLOCKED" and "different request" in blocked["reason"]
        assert "files" not in blocked


@pytest.mark.parametrize("cut_inputs", ["contrast"], indirect=True)
def test_styled_public_export_keeps_white_glyphs_and_dark_outline(tmp_path, cut_inputs):
    from story_review import ASS_NAME, DIALOGUE_NAME, bundle_dir, read_file, read_receipt

    audio, report = cut_inputs
    dry = (audio / "soundtrack.wav").read_bytes()
    (audio / DIALOGUE_NAME).write_bytes(dry)
    receipt = audio / "audio-receipt.json"
    sound = json.loads(receipt.read_bytes())
    sound["files"][DIALOGUE_NAME] = sha256(dry).hexdigest()
    receipt.write_text(json.dumps(sound), encoding="utf-8")
    output = bundle_dir(tmp_path, STORY)
    result = assemble(tmp_path, SELECTION, audio, output, styled=True,
                      saved_cut={"operation_id": STORY, "preflight": report}, review_id=STORY)
    assert result["full_decode"] == "PASS"
    assert read_receipt(tmp_path, STORY) == result
    assert result["caption_style"] == "white-v1"
    assert read_file(tmp_path, STORY, DIALOGUE_NAME)[1] == dry
    assert b"&H00FFFFFF" in read_file(tmp_path, STORY, ASS_NAME)[1]

    def luma(time):
        return run_encoder(["-ss", time, "-i", str(output / "story.mp4"), "-vf",
                            "crop=500:220:290:1570", "-frames:v", "1",
                            "-f", "rawvideo", "-pix_fmt", "gray", "-"], folder=tmp_path, timeout=15).stdout

    dim, light = luma("0.333333"), luma("0.625")
    assert len(dim) == len(light) == 500 * 220
    assert max(dim) > 230 and min(light) < 85
