from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
import wave

import pytest
from PIL import Image

from production import yoko_mailbox


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(data)
    return sha256(data).hexdigest()


def confirmed_workspace(root):
    project, episode = str(uuid4()), "EP001"
    script = "小星把木珠放進盤裡。"
    prompt = "固定中景。小星把同一顆木珠放進盤裡。"
    screenplay = "05-正式剧本/screenplay-v001.md"
    script_hash = put(root / screenplay, script.encode())
    meta = root / "00-项目管理"
    put(root / ".yokoEpisode.json", {"id": episode, "root": str(root.parent)})
    put(meta / "artifact-state.json", {
        "current": {"05 正式剧本::全项目::": {"confirmed": screenplay, "status": "已确认-当前"}},
        "artifacts": [{"kind": "05 正式剧本", "status": "已确认-当前", "path": screenplay, "sha256": script_hash}],
    })
    media, slots, candidates, assets, references = {}, [], [], {}, {}
    for slot_id, kind in [("C01", "character"), ("L01", "scene"), ("P01", "prop")]:
        native_id, candidate_id = str(uuid4()), str(uuid4())
        path = f"assets/{slot_id}.png"
        image = BytesIO()
        Image.new("RGB", (12, 16), "orange").save(image, format="PNG")
        digest = put(root / path, image.getvalue())
        slots.append({"id": native_id, "kind": kind, "currentCandidateId": candidate_id, "bindingVersion": 1})
        candidates.append({"id": candidate_id, "path": path, "sha256": digest})
        assets[slot_id] = {"name": slot_id, "identity": slot_id, "reference_status": "pending"}
        references[slot_id] = {"slot_id": native_id, "candidate_id": candidate_id, "sha256": digest,
                               "generation": {"engine": "Comfy", "evidence": "synthetic fixture"},
                               "rights": "本機測試已授權"}
        media[slot_id] = digest
    native_plan = "09-镜头视频提示词/confirmed.md"
    native_hash = put(root / native_plan, prompt.encode())
    put(meta / "工作台/project.json", {
        "schemaVersion": 1, "projectId": project, "revision": 3, "slots": slots, "candidates": candidates,
        "workflow": {"completed": {"09": {"path": native_plan, "sha256": native_hash}}},
    })
    store = "ls5/story.json"
    keyframes = {
        f"shot-01-{side}": f"核准{side}。" + "保留木珠與原場景，採相同角色造型。" * 36
        for side in ("start", "end")
    }
    audio = {}
    for key, name in [("soundtrack", "soundtrack.wav"), ("subtitles", "sound-captions.srt")]:
        path = f"assets/{name}"
        if key == "soundtrack":
            buffer = BytesIO()
            with wave.open(buffer, "wb") as wav:
                wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\x01\x00" * 240000)
            content = buffer.getvalue()
        else:
            content = "1\n00:00:00,000 --> 00:00:01,000\n木珠落盤\n".encode()
        audio[key] = {"path": path, "sha256": put(root / path, content)}
    source = {
        "version": 1, "screenplay_sha256": script_hash, "native_plan_sha256": native_hash,
        "draft": {
            "version": 1, "story_id": "synthetic-native-source", "revision": 1, "language": "zh-TW",
            "aspect_ratio": "9:16", "fps": 24, "total_frames": 120, "script": script, "prompt_target": "LTX-2.5",
            "assets": assets, "shots": [{
                "number": 1, "start_frame": 0, "end_frame": 120, "assets": {slot: slot for slot in assets},
                "entry": "手持木珠", "exit": "盤中木珠", "action": "放木珠", "camera": "固定",
                "gaze": "盤子", "lighting": "柔光", "audio": "木珠落盤", "prompt": prompt,
            }],
        },
        "references": references, "keyframes": keyframes, "audio": audio,
        "checks": [{"frame": 100, "check": "木珠在盤中嗎？", "expect": "yes"}],
    }
    source_hash = put(root / store, source)
    put(meta / "工作台/productionPlan.json", {
        "revision": 8, "source": {"path": native_plan, "sha256": native_hash},
        "format": {"width": 1080, "height": 1920, "fps": "24"},
        "shots": [{"id": str(uuid4()), "promptStatus": "compiled", "prompt": prompt, "duration": 5, "ratio": "9:16",
                   "assetIds": [slot["id"] for slot in slots]}],
    })
    return script_hash, source_hash, media


def test_confirmed_yoko_episode_freezes_script_shots_and_adopted_assets(tmp_path):
    script, source, media = confirmed_workspace(tmp_path)
    reader = getattr(yoko_mailbox, "read_confirmed_story", None)
    assert reader is not None, "The production mailbox must resolve the native confirmed episode"
    result = reader(tmp_path)
    assert result["episode_id"] == "EP001"
    assert result["script"]["sha256"] == script
    assert result["source"]["sha256"] == source
    assert result["references"]["P01"]["sha256"] == media["P01"]
    (tmp_path / "assets/P01.png").write_bytes(b"changed")
    with pytest.raises(ValueError, match="素材"):
        reader(tmp_path)


def test_yoko_profile_rejects_changed_approval_and_unwired_reference(tmp_path):
    from production.yoko_checks import preflight_profile

    episode = tmp_path / "episode"
    confirmed_workspace(episode)
    profile = tmp_path / "profile.json"
    weight = tmp_path / "native.safetensors"
    weight.write_bytes(b"fixture")
    launch = {"session": str(tmp_path), "port": 18717, "version": "0.45.0",
              "command": ["--offline", "--disable-all-custom-nodes"],
              "model_paths": {"ls4": {"base_path": str(tmp_path), "diffusion_models": "."}}}
    image = {"1": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": 1440, "height": 2560}},
             "2": {"class_type": "UNETLoader", "inputs": {"unet_name": weight.name}}}
    video = {"1": {"class_type": "LTXVLatentUpsampler", "inputs": {}}, "2": image["2"]}
    pins = {key: {"path": key + ".json", "sha256": put(tmp_path / (key + ".json"), value)}
            for key, value in (("launch", launch), ("keyframe", image), ("video", video))}
    digest = put(profile, pins)
    good = preflight_profile(episode, profile, digest)
    assert good["shots"][0]["references"] == {"<ref_image_0>": "C01", "<ref_image_1>": "L01", "<ref_image_2>": "P01"}
    profile.write_bytes(profile.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="核准設定已變更"):
        preflight_profile(episode, profile, digest)

    recipe_path = episode / "ls5" / "story.json"
    recipe = json.loads(recipe_path.read_bytes())
    recipe["keyframes"]["shot-01-start"] += " <ref_image_3>"
    put(recipe_path, recipe)
    with pytest.raises(ValueError, match=r"第 1 鏡 start.*<ref_image_3>"):
        preflight_profile(episode, profile)


def test_yoko_pilot_rejects_changed_preview_before_decode(tmp_path, monkeypatch):
    from comfy_reconcile import json_sha256
    from production import yoko_checks

    original = b"verified bytes"
    name = "shots-01-01.mp4"
    clips = {name: sha256(original).hexdigest()}
    shots = [{"shot": 1, "start_frame": 0, "end_frame": 120, "source_spec": {"fps": 24}}]
    put(tmp_path / "receipt.json", {"binding": json_sha256(shots), "files": clips})
    (tmp_path / name).write_bytes(original + b"changed")
    monkeypatch.setattr(yoko_checks, "probe_mp4", lambda *_: pytest.fail("Changed preview was probed"))
    with pytest.raises(ValueError, match="預覽檔與原收據雜湊不符"):
        yoko_checks.check_previews(tmp_path, {"shots": shots, "previews": clips})

 

def test_native_production_intent_is_durable_across_reopen(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from job_queue import JobQueue
    from receipts import Receipts

    episode = tmp_path / "episode"
    confirmed_workspace(episode)
    data = tmp_path / "data"
    data.mkdir()
    jobs = JobQueue(Receipts.open(data).db_uri)
    profile = tmp_path / "profile.json"
    put(profile, {"launch": {"path": "launch.json", "sha256": "c" * 64}, "keyframe": {"path": "flux.json", "sha256": "a" * 64},
                  "video": {"path": "ltx.json", "sha256": "b" * 64}})
    receipts = getattr(yoko_mailbox, "StoryRuns", None)
    assert receipts is not None, "The native start needs a persisted parent receipt"
    real_submit = receipts.submit
    submissions = Mock()
    def counted_submit(store, plan, profile):
        submissions(plan["operation_id"])
        return real_submit(store, plan, profile)
    monkeypatch.setattr(receipts, "submit", counted_submit)
    runs = receipts(data, jobs)
    mailbox = yoko_mailbox.ProductionMailbox(episode, runs, profile)
    mailbox.poll()
    plan = episode / "ls5/production.json"
    original = json.loads(plan.read_bytes())["operation_id"]
    assert runs.get(original)["status"] == "UNKNOWN"
    put(episode / "ls5/begin.json", {"operation_id": original, "plan_sha256": "0" * 64})
    mailbox.poll()
    assert runs.get(original)["status"] == "UNKNOWN"
    put(episode / "ls5/begin.json", {"operation_id": original, "plan_sha256": sha256(plan.read_bytes()).hexdigest()})
    mailbox.poll()
    receipt = runs.get(original)
    assert receipt["status"] == "QUEUED"
    assert len(receipt["shots"]) == 1
    intent = episode / "ls5/begin.json"
    intent.write_bytes(intent.read_bytes())
    mailbox.poll()
    assert runs.get(original) == receipt
    reopened = receipts(data, jobs)
    yoko_mailbox.ProductionMailbox(episode, reopened, profile).poll()
    assert reopened.get(original) == receipt
    status = json.loads((episode / "ls5/status.json").read_bytes())
    assert status["requested_operation_id"] == original
    assert status["receipt"] == receipt
    submissions.assert_called_once_with(original)


def test_source_freezes_in_sqlite_and_waiting_does_not_write_again(tmp_path, monkeypatch):
    from production.story_runs import WaitForComfy
    from receipts import Receipts
    from studio import StudioServer

    episode = tmp_path / "episode"
    confirmed_workspace(episode)
    data = tmp_path / "data"
    data.mkdir()
    profile = tmp_path / "profile.json"
    launch_digest = put(tmp_path / "launch.json", {
        "version": "0.45.0", "port": 18717, "session": str(tmp_path),
        "command": ["--offline", "--disable-all-custom-nodes"],
    })
    put(profile, {
        "launch": {"path": "launch.json", "sha256": launch_digest},
        "keyframe": {"path": "flux.json", "sha256": put(tmp_path / "flux.json", {})},
        "video": {"path": "ltx.json", "sha256": put(tmp_path / "ltx.json", {"1": {"class_type": "LTXVLatentUpsampler"}})},
    })

    def unavailable(*args):
        raise WaitForComfy("PROVIDER_TEST_WAIT")

    monkeypatch.setattr(yoko_mailbox.StoryRuns, "ready", unavailable)
    with StudioServer(0, Receipts.open(data), api_only=True) as server:
        runs = server.story_runs
        actor = yoko_mailbox.ProductionMailbox(episode, runs, profile)
        actor.poll()
        manifest = (episode / "ls5/production.json").read_bytes()
        operation = json.loads(manifest)["operation_id"]
        put(episode / "ls5/begin.json", {"operation_id": operation, "plan_sha256": sha256(manifest).hexdigest()})
        actor.poll()
        runs.advance(operation)
        first = runs.get(operation)
        assert first["status"] == "WAITING_FOR_COMFY", first
        assert first["reason"] == "PROVIDER_TEST_WAIT"
        assert server.jobs.story_production.preview(first["story_operation_id"])["assets"].keys() == {"C01", "L01", "P01"}
        assert server.jobs.list()["active_count"] == 0
        with closing(server.jobs.connect("ro")) as observer:
            before = observer.execute("PRAGMA data_version").fetchone()[0]
            for _ in range(3):
                runs.advance(operation)
            assert observer.execute("PRAGMA data_version").fetchone()[0] == before
        assert runs.get(operation) == first
        (episode / "05-正式剧本/screenplay-v001.md").write_bytes(b"changed")
        runs.advance(operation)
        stale = runs.get(operation)
        assert stale["status"] == "BLOCKED"
        yoko_mailbox.ProductionMailbox(episode, runs, profile).poll()
        status = json.loads((episode / "ls5/status.json").read_bytes())
        assert status["requested_operation_id"] == operation
        assert status["receipt"] == stale



def test_comfy_process_identity_is_available_on_the_production_thread():
    from concurrent.futures import ThreadPoolExecutor
    import os

    from development.local_comfy_trial import creation_date

    pid = os.getpid()
    expected = creation_date(pid)
    assert expected
    with ThreadPoolExecutor(max_workers=1) as worker:
        assert worker.submit(creation_date, pid).result() == expected



def test_register_recipe_binds_native_artifacts_and_rejects_later_stage_changes(tmp_path):
    from production.yoko_story import PLAN_FILE, RECIPE_FILE, read_confirmed_story, register_recipe

    confirmed_workspace(tmp_path)
    saved = tmp_path / RECIPE_FILE
    draft = json.loads(saved.read_bytes())
    del draft["native_plan_sha256"]
    del draft["screenplay_sha256"]
    approval = tmp_path / "approved.json"
    put(approval, draft)
    result = register_recipe(tmp_path, approval)
    assert result["native_plan"]["path"].endswith("confirmed.md")
    assert read_confirmed_story(tmp_path)["source"] == result["source"]
    plan = json.loads((tmp_path / PLAN_FILE).read_bytes())
    plan["source"]["sha256"] = "d" * 64
    put(tmp_path / PLAN_FILE, plan)
    with pytest.raises(ValueError, match="第 09"):
        read_confirmed_story(tmp_path)



def test_new_story_requires_quality_contract(tmp_path):
    from production.yoko_story import RECIPE_FILE, read_confirmed_story

    confirmed_workspace(tmp_path)
    source = json.loads((tmp_path / RECIPE_FILE).read_bytes())
    source["version"] = 2
    with pytest.raises(ValueError, match="人物卡"):
        read_confirmed_story(tmp_path, recipe=json.dumps(source).encode())


def test_animated_white_captions_match_locked_beats():
    from production.story_quality import DialogueBeat, caption_ass, caption_srt

    beat = DialogueBeat(shot=1, speaker="C01", operation_id=uuid4(),
                        voice_operation_id=uuid4(), recording={"path": "line.wav", "sha256": "a" * 64},
                        start_ms=1000, end_ms=1600, text="木珠落盤。")
    srt = caption_srt([beat])
    assert b"00:00:01,000 --> 00:00:01,600" in srt
    ass = caption_ass(srt, 1080, 1920).decode()
    assert "PlayResY: 1920" in ass
    assert "&H00FFFFFF" in ass and "&H00141414" in ass
    assert "Dialogue: 0,0:00:01.00,0:00:01.60" in ass


def locked_workspace(root):
    from production.yoko_story import RECIPE_FILE
    from production.story_quality import StoryQuality, caption_srt

    confirmed_workspace(root)
    source = json.loads((root / RECIPE_FILE).read_bytes())
    def asset(name, body):
        path = f"assets/{name}"
        return {"path": path, "sha256": put(root / path, body)}

    def picture(color, name):
        output = BytesIO()
        Image.new("RGB", (20, 30), color).save(output, format="PNG")
        return asset(name, output.getvalue())

    def sound(name, length, tone=None):
        output = BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            if tone is None:
                stream.writeframes(b"\x01\x00" * length)
            else:
                start, end = tone
                stream.writeframes(b"\x00\x00" * start + b"\x01\x00" * (end - start)
                                   + b"\x00\x00" * (length - end))
        return asset(name, output.getvalue())

    card = {**{view: picture(color, view + ".png") for view, color in zip(
        ("frontal", "three_quarter", "full_body"), ("white", "black", "blue"), strict=True)},
        "image_operation_id": str(uuid4()), "reference_audio": sound("anchor.wav", 48000),
        "voice_operation_id": str(uuid4()), "voice_version": "v1", "rights": "測試授權"}
    card["frontal"] = {"path": "assets/C01.png", "sha256": source["references"]["C01"]["sha256"]}
    beat = {"shot": 1, "speaker": "C01", "operation_id": str(uuid4()),
            "voice_operation_id": card["voice_operation_id"], "recording": sound("line.wav", 48000),
            "start_ms": 1000, "end_ms": 2000, "text": source["draft"]["script"]}
    source.update(version=2, quality={"characters": {"C01": card}, "dialogue_track": sound("dry.wav", 240000, (48000, 96000)),
                                      "dialogue": [beat], "pilot_shots": [1]})
    source["draft"]["shots"][0]["dialogue"] = beat["text"]
    source["audio"]["soundtrack"] = source["quality"]["dialogue_track"]
    quality = StoryQuality.model_validate_json(json.dumps(source["quality"]))
    source["audio"]["subtitles"] = asset("sound-captions.srt", caption_srt(quality.dialogue))
    put(root / RECIPE_FILE, source)
    return source


def test_locked_yoko_rejects_wrong_speaker_voice_and_changed_media(tmp_path):
    from production.yoko_story import read_confirmed_story

    source = locked_workspace(tmp_path)
    assert read_confirmed_story(tmp_path)["episode_id"] == "EP001"
    beat = source["quality"]["dialogue"][0]
    beat["speaker"] = "C02"
    with pytest.raises(ValueError, match="說話者"):
        read_confirmed_story(tmp_path, recipe=json.dumps(source).encode())
    beat["speaker"] = "C01"
    beat["voice_operation_id"] = str(uuid4())
    with pytest.raises(ValueError, match="聲線原操作"):
        read_confirmed_story(tmp_path, recipe=json.dumps(source).encode())
    (tmp_path / "assets/full_body.png").write_bytes(b"wrong")
    with pytest.raises(ValueError, match="雜湊已變更"):
        read_confirmed_story(tmp_path)


def test_pilot_gate_survives_reopen_and_rejects_stale_evidence(tmp_path):
    from production.story_runs import StoryRuns

    (tmp_path / "ls5").mkdir()
    operation = str(uuid4())
    request = {"source": {"sha256": "a" * 64}, "profile_sha256": "b" * 64}
    result = {"operation_id": operation}
    checks = ["identity", "speech", "prop-contact", "continuity"]
    evidence = {"previews": {"shots-01-02.mp4": "c" * 64}}
    run = object.__new__(StoryRuns)
    assert not run.review_gate(tmp_path, request, result, "pilot", evidence, checks)
    gate = result["review_gate"]
    put(tmp_path / gate["path"], {"binding_sha256": gate["binding_sha256"], "passed": True,
                                 "reviewer": "local tester", "checks": checks})
    reopened = object.__new__(StoryRuns)
    assert reopened.review_gate(tmp_path, request, result, "pilot", evidence, checks)
    assert "pilot_review_sha256" in result
    with pytest.raises(ValueError, match="另一版"):
        reopened.review_gate(tmp_path, request, result, "pilot", {"previews": {}}, checks)


def test_new_story_blocks_unspoken_lines_wrong_mix_and_inconsistent_route(tmp_path):
    from production.yoko_story import read_confirmed_story

    source = locked_workspace(tmp_path)
    source["quality"]["dialogue"].clear()
    with pytest.raises(ValueError, match="逐句清單"):
        read_confirmed_story(tmp_path, recipe=json.dumps(source).encode())
    source = locked_workspace(tmp_path)
    source["quality"]["video_model"] = "h3-ref2va"
    with pytest.raises(ValueError, match="同一影片模型"):
        read_confirmed_story(tmp_path, recipe=json.dumps(source).encode())
    source = locked_workspace(tmp_path)
    pin = source["audio"]["soundtrack"]
    path = tmp_path / "assets/soundtrack.wav"
    source["audio"]["soundtrack"] = {**pin, "path": "assets/soundtrack.wav", "sha256": sha256(path.read_bytes()).hexdigest()}
    with pytest.raises(ValueError, match="成片混音"):
        read_confirmed_story(tmp_path, recipe=json.dumps(source).encode())


def test_h3_source_routes_bind_each_visible_character():
    from comfy_h3 import api_graph, image_bindings, reference_slots

    slots = reference_slots("ref2va", 2, ["C01", "C02", "L01", "P01"])
    assert slots == ("C01", "C02", "L01", "P01", "shot-02-start")
    images = [f"ls4-pika-{index:064x}.png" for index in range(len(slots))]
    graph = api_graph("ref2va", images, "fixture", "two speakers", 107)
    assert [name for _, name, _ in image_bindings(graph, "15")] == images


def test_episode_model_seal_pins_content_and_rejects_changed_weights(tmp_path):
    from production.story_runs import check_weight_seal

    weight = tmp_path / "model.safetensors"
    weight.write_bytes(b"approved weights")
    pin = check_weight_seal({weight})
    assert pin[str(weight)]["sha256"] == sha256(b"approved weights").hexdigest()
    assert check_weight_seal({weight}, pin) == pin
    weight.write_bytes(b"different")
    with pytest.raises(ValueError, match="權重已變更"):
        check_weight_seal({weight}, pin)


def test_ref2va_fallback_records_exact_dialogue_reference():
    from comfy_h3 import api_graph
    from comfy_submit import video_media_files

    images = [f"ls4-pika-{index:064x}.png" for index in range(4)]
    digest = "d" * 64
    graph = api_graph("ref2va", images, "fixture", "Use <Audio 1>", 107, dialogue_sha256=digest)
    media = video_media_files(graph, "15")
    assert (f"ls4-a2v-{digest}.wav", digest, "audio/wav") in media
