from hashlib import sha256
from io import BytesIO
import json
from math import pi, sin
from uuid import uuid4
import wave

import pytest

from episode_animatic import (
    EXPANDED_FILES, EXPANDED_PACKAGE, EXPANDED_PATH, LIP_SYNC_PACKAGE, LIP_SYNC_PATH, MOTION_FILES, MOTION_PACKAGE,
    MOTION_PATH, PACKAGE, PACKAGE_FILES, SCORED_FILES, SCORED_PACKAGE, SCORED_PATH, EpisodeAnimatic,
)
from episode_review import BUNDLE, SRT_NAME, EpisodeReview
from production.episode_score import render_scored_foley
from production.lip_sync import VERSION as LIP_VERSION, mouth_cues, mouth_pose
from production.motion_profile import REACTION_LAYER, REACTION_LAYER_SHA256, V3_ACTORS, V3_SHOTS, V4_ACTORS, V4_SHOTS
from production.motion_profile import verify_reaction_layer
from production.review_subtitles import MEASURED_DRY_SHA256, retime_subtitles, timecode
from production_plan import read_first_episode


@pytest.mark.parametrize(("expanded", "scored", "lip_sync"), [
    (False, False, False), (True, False, False), (True, True, False), (True, True, True),
])
def test_motion_review_validates_sound_scope_and_does_not_execute_package_motion_script(tmp_path, expanded, scored, lip_sync):
    review = EpisodeAnimatic(tmp_path, motion=True, expanded=expanded, scored=scored, lip_sync=lip_sync)
    if lip_sync:
        package, path_name, layers = LIP_SYNC_PACKAGE, LIP_SYNC_PATH, SCORED_FILES
    elif scored:
        package, path_name, layers = SCORED_PACKAGE, SCORED_PATH, SCORED_FILES
    elif expanded:
        package, path_name, layers = EXPANDED_PACKAGE, EXPANDED_PATH, EXPANDED_FILES
    else:
        package, path_name, layers = MOTION_PACKAGE, MOTION_PATH, MOTION_FILES
    root = tmp_path / package
    shots = list(V4_SHOTS if expanded else V3_SHOTS)
    actors = V4_ACTORS if expanded else V3_ACTORS
    (root / "shots").mkdir(parents=True)
    (root / "motion").mkdir()
    source_dir = tmp_path / "VOAI-ep01-dialogue-review-v1"
    source_dir.mkdir()
    episode = read_first_episode()
    samples = bytearray(88 * 48000 * 2)

    def wav():
        buffer = BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            writer.writeframes(samples)
        return buffer.getvalue()

    original = wav()
    (source_dir / "ep01-dialogue-review-88s.wav").write_bytes(original)
    for second in (40, 63):
        samples[second * 48000 * 2] = 1
    plan = episode["plan"]
    cues = {
        "shots": [{"captionEnd": shot["start_frame"] / 24} for shot in plan["shots"]],
        "motion": {"shots": shots, "envelopes": {
            str(n): [0.1] * (plan["shots"][n - 1]["end_frame"] - plan["shots"][n - 1]["start_frame"])
            for n in actors
        }},
    }
    if lip_sync:
        cues["motion"]["mouth"] = mouth_cues(original, plan)
    payload = {name: b"fixture" for name in PACKAGE_FILES | layers}
    payload["cues.js"] = ("window.ls4Animatic = " + json.dumps(cues) + ";\n").encode()
    if scored:
        payload["dialogue.wav"], payload["effects.wav"], sound_design = render_scored_foley(original, plan)
        sound = {"sound_design": sound_design}
    else:
        payload["dialogue.wav"] = wav()
        sound = {"scratch_effects": [8, 11]}
    payload["motion.js"] = b"throw Error('untrusted package');"
    for name, body in payload.items():
        (root / name).write_bytes(body)
    manifest = {
        "status": "ANIMATIC_REVIEW", "plan_sha256": episode["source_sha256"], "fps": 24, "frames": 2112,
        "files": {name: sha256(body).hexdigest() for name, body in payload.items()},
        "audio_review_sha256": sha256(original).hexdigest(),
        "animated_shots": shots, **sound,
    }
    path = root / "manifest.json"
    if lip_sync:
        manifest["lip_sync"] = LIP_VERSION
    if scored:
        trials = [{"shot": shot["number"], "provider_trial_operation_id": str(uuid4())}
                  for shot in plan["shots"] if shot["dialogue"]]
        manifest["trial_operation_ids"] = {str(item["shot"]): item["provider_trial_operation_id"] for item in trials}
        source_receipt = {
            "status": "LOCAL_CANDIDATE_REVIEW", "plan_sha256": episode["source_sha256"], "fps": 24, "frames": 2112,
            "sha256": sha256(original).hexdigest(), "subtitle_preview": {"sha256": manifest["files"]["dialogue.srt"]},
            "original_trials": trials,
        }
        (source_dir / "manifest.json").write_text(json.dumps(source_receipt), encoding="utf-8")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert review.status()["path"] == path_name
    assert review.serve("motion.js")[1] != payload["motion.js"]

    if lip_sync:
        confirmed = json.loads(review.serve("cues.json")[1])["motion"]["mouth"]
        assert set(confirmed["poses"]["9"]) == {"C"}
        cues["motion"]["mouth"]["poses"]["9"] = "O" + confirmed["poses"]["9"][1:]
        forged = ("window.ls4Animatic = " + json.dumps(cues) + ";\n").encode()
        (root / "cues.js").write_bytes(forged)
        manifest["files"]["cues.js"] = sha256(forged).hexdigest()
        path.write_text(json.dumps(manifest), encoding="utf-8")
        assert review.status() == {"available": False}
        with pytest.raises(ValueError, match="verified dialogue"):
            review.serve("cues.json")
        (root / "cues.js").write_bytes(payload["cues.js"])
        manifest["files"]["cues.js"] = sha256(payload["cues.js"]).hexdigest()

    if scored:
        assert review.serve("effects.wav")[1] == payload["effects.wav"]
        changed = bytearray(payload["effects.wav"])
        changed[-8] ^= 1
        name, error = "effects.wav", "does not match its source"
    else:
        samples[46 * 48000 * 2] = 1
        changed = wav()
        name, error = "dialogue.wav", "outside their declared shots"
    (root / name).write_bytes(changed)
    manifest["files"][name] = sha256(changed).hexdigest()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert review.status() == {"available": False}
    with pytest.raises(ValueError, match=error):
        review.serve(name)

    if scored:
        samples[-40] ^= 1
        replacement = wav()
        (source_dir / "ep01-dialogue-review-88s.wav").write_bytes(replacement)
        mix, effects, design = render_scored_foley(replacement, plan)
        for name, content in (("dialogue.wav", mix), ("effects.wav", effects)):
            (root / name).write_bytes(content)
            manifest["files"][name] = sha256(content).hexdigest()
        manifest["audio_review_sha256"] = sha256(replacement).hexdigest()
        manifest["sound_design"] = design
        path.write_text(json.dumps(manifest), encoding="utf-8")
        assert review.status() == {"available": False}
        with pytest.raises(ValueError, match="original dialogue receipt"):
            review.serve("dialogue.wav")


def test_mouth_pose_covers_closure_and_four_distinct_openings():
    def tone(gain, hz):
        return [round(gain * sin(2 * pi * hz * word / 48_000)) for word in range(2000)]

    assert [mouth_pose(tone(gain, hz)) for gain, hz in [(0, 650), (450, 650), (1500, 650),
                                                       (2000, 1800), (6000, 650)]] == list("CSRWO")


def test_reaction_rejects_legacy_actor_with_baked_eyes():
    verify_reaction_layer({REACTION_LAYER: REACTION_LAYER_SHA256})
    legacy_digest = "6084d38e827aec34ace0d53dfa7f08bdbc5227374999fd2a71289592fad30ba5"
    with pytest.raises(ValueError, match="without baked eyes"):
        verify_reaction_layer({REACTION_LAYER: legacy_digest})


def test_subtitles_split_only_the_long_shot_with_shared_precise_timecodes(tmp_path, monkeypatch):
    plan = read_first_episode()["plan"]
    spoken = [shot for shot in plan["shots"] if shot["dialogue"]]
    source = []
    for index, shot in enumerate(spoken, 1):
        start = timecode(round(shot["start_frame"] * 1000 / 24))
        end = timecode(round((shot["end_frame"] - 5) * 1000 / 24))
        lines = "\n".join(line["text"] for line in shot["dialogue"])
        source.append(f"{index}\n{start} --> {end}\n{lines}")
    original = ("\n\n".join(source) + "\n").encode()
    result, timeline = retime_subtitles(original, plan, MEASURED_DRY_SHA256)
    assert len(result.decode().strip().split("\n\n")) == len(spoken) + 3
    assert [(cue["start_ms"], cue["end_ms"]) for cue in timeline["9"][:3]] == [
        (46000, 48500), (48750, 51500), (51708, 52958),
    ]
    assert timeline["9"][-1]["start_ms"] == 53083
    assert "".join(cue["text"] for cue in timeline["9"]) == "".join(line["text"] for line in spoken[7]["dialogue"])
    assert all(len(cues) == (4 if number == "9" else 1) for number, cues in timeline.items())
    with pytest.raises(ValueError, match="locked dialogue"):
        retime_subtitles(original.replace("今天".encode(), "明天".encode(), 1), plan, MEASURED_DRY_SHA256)
    with pytest.raises(ValueError, match="measured dry dialogue"):
        retime_subtitles(original, plan, "a" * 64)

    _, animation = retime_subtitles(original, plan, MEASURED_DRY_SHA256, animation_beats=True)
    assert sum(map(len, animation.values())) == 22
    assert animation["9"] == timeline["9"]
    assert animation["14"][0]["end_ms"] == 82000
    assert animation["14"][1]["start_ms"] == 82167
    for shot in spoken:
        cues = animation[str(shot["number"])]
        assert "".join(cue["text"] for cue in cues) == "".join(line["text"] for line in shot["dialogue"])
        assert all(left["end_ms"] <= right["start_ms"] for left, right in zip(cues, cues[1:]))

    voice_root = tmp_path / "VOAI-ep01-dialogue-review-v1"
    voice_root.mkdir()
    dry = b"dry source fixture"
    digest = sha256(dry).hexdigest()
    monkeypatch.setattr("production.review_subtitles.MEASURED_DRY_SHA256", digest)
    (voice_root / "ep01-dialogue-review-88s.wav").write_bytes(dry)
    (voice_root / "ep01-dialogue-review.srt").write_bytes(original)
    source = {"subtitle_timing": "ep01-sh09-subtitles-v1", "source_subtitle_sha256": sha256(original).hexdigest(),
              "audio_review_sha256": digest}
    frontend = EpisodeAnimatic(tmp_path, retimed=True)
    assert frontend.verified_subtitles(source, plan, rendered=result) == timeline
    export = tmp_path / BUNDLE
    export.mkdir()
    (export / SRT_NAME).write_bytes(result)
    manifest = {"files": {SRT_NAME: sha256(result).hexdigest()}, "source": source}
    assert EpisodeReview(tmp_path).read(SRT_NAME, manifest)[1] == result
    forged = result.replace(b"00:00:48,500", b"00:00:48,100")
    (export / SRT_NAME).write_bytes(forged)
    manifest["files"][SRT_NAME] = sha256(forged).hexdigest()
    with pytest.raises(ValueError, match="verified timing"):
        EpisodeReview(tmp_path).read(SRT_NAME, manifest)
    with pytest.raises(ValueError, match="verified source"):
        frontend.verified_subtitles(source, plan, rendered=forged)


def test_animatic_never_serves_package_script_and_rejects_corrupted_asset(tmp_path):
    review = EpisodeAnimatic(tmp_path)
    assert review.status() == {"available": False}
    root = tmp_path / PACKAGE
    (root / "shots").mkdir(parents=True)
    audio = BytesIO()
    with wave.open(audio, "wb") as writer:
        writer.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        writer.writeframes(bytes(88 * 48000 * 2))
    episode = read_first_episode()
    cues = {"shots": [
        {"captionEnd": shot["start_frame"] / 24, "image": "https://invalid.example/test"}
        for shot in episode["plan"]["shots"]
    ]}
    payload = {name: b"fixture" for name in PACKAGE_FILES}
    payload["dialogue.wav"] = audio.getvalue()
    payload["cues.js"] = ("window.ls4Animatic = " + json.dumps(cues) + ";\n").encode()
    for name, body in payload.items():
        (root / name).write_bytes(body)
    files = {name: sha256(body).hexdigest() for name, body in payload.items()}
    (root / "manifest.json").write_text(json.dumps({
        "status": "ANIMATIC_REVIEW", "plan_sha256": episode["source_sha256"], "fps": 24, "frames": 2112,
        "files": files, "audio_review_sha256": files["dialogue.wav"],
    }), encoding="utf-8")

    assert review.status()["available"]
    _, player = review.serve("")
    assert b' src="cues.js"' not in player
    _, safe_cues = review.serve("cues.json")
    assert json.loads(safe_cues)["shots"][8]["image"] == "shots/09.jpg"
    assert b"invalid.example" not in safe_cues
    for name in ("cues.js", "manifest.json", "../receipts.sqlite3", "shots/../manifest.json"):
        with pytest.raises(FileNotFoundError):
            review.serve(name)

    (root / "shots/09.jpg").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="does not match"):
        review.serve("shots/09.jpg")
    assert review.status() == {"available": False}
