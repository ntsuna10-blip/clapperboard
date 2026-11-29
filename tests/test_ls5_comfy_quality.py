import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from production import story_runs
from production.yoko_story import YokoStory


def test_profile_keeps_legacy_default_and_accepts_managed_h3():
    base = {
        "launch": {"path": "base/launch-plan.json", "sha256": "a" * 64},
        "keyframe": {"path": "flux.json", "sha256": "b" * 64},
        "video": {"path": "ltx.json", "sha256": "c" * 64},
    }
    legacy = story_runs.Profile.model_validate(base)
    assert getattr(legacy, "managed_recycle", None) is False
    profile = story_runs.Profile.model_validate({
        **base, "managed_recycle": True,
        "h3_launch": {"path": "h3/launch-plan.json", "sha256": "d" * 64},
        "keyframe_reservation_mib": 9300,
    })
    assert profile.managed_recycle and profile.h3_launch.path.startswith("h3/")
    assert profile.keyframe_reservation_mib == 9300


def test_confirmed_h3_route_is_per_shot_and_uses_h3_frame_rules(tmp_path):
    from test_yoko_story import confirmed_workspace

    confirmed_workspace(tmp_path)
    recipe = json.loads((tmp_path / "ls5/story.json").read_bytes())
    recipe["draft"]["total_frames"] = 124
    recipe["draft"]["shots"][0]["end_frame"] = 124
    recipe["video_routes"] = {"1": {
        "model": "pika-h3-flex", "mode": "ref2va",
        "prompt": "subject_definitions:\nC01\nsummary:\nScene\nretention_analysis:\nSame\n"
                  "detailed_description:\nMotion\noverall_soundscape:\nQuiet\nnon_diegetic_music:\nNone",
    }}
    assert YokoStory.model_validate_json(json.dumps(recipe)).video_routes["1"].mode == "ref2va"
    recipe["video_routes"]["1"]["resolution"] = "576x1024"
    assert YokoStory.model_validate_json(json.dumps(recipe)).video_routes["1"].resolution == "576x1024"
    recipe["video_routes"]["2"] = recipe["video_routes"]["1"]
    with pytest.raises(ValueError, match="不存在"):
        YokoStory.model_validate_json(json.dumps(recipe))


def test_recovery_spends_at_most_one_restart_on_the_same_unsent_operation(tmp_path, monkeypatch):
    from production import comfy_recovery

    op = str(uuid4())
    calls = []
    monkeypatch.setattr(comfy_recovery, "read_gpu", lambda: SimpleNamespace(free_mib=10000))
    monkeypatch.setattr(comfy_recovery, "sleep", lambda _: None)
    monkeypatch.setattr(comfy_recovery, "quiet_hours", lambda *args: False)
    monkeypatch.setattr(comfy_recovery, "owned_runtime", lambda _: True)

    def unload(store, launch, process, folder, operations):
        calls.append(("unload", operations))
        intent = folder / "model-release-intent.json"
        if intent.exists():
            return {"status": "ACCEPTED"}
        intent.touch()
        return {"status": "ACCEPTED"}

    monkeypatch.setattr(comfy_recovery, "release_models", unload)
    def restart(*args):
        calls.append(("restart", args[-1]))
        return {"status": "READY"}

    monkeypatch.setattr(comfy_recovery, "restart_owned", restart)
    assert comfy_recovery.restore_headroom(None, {}, {}, tmp_path, op, 10724) == "VRAM_LIMIT"
    assert calls == [("unload", [op])]
    process = {"pid": 1234}
    assert comfy_recovery.restart_offline(None, {}, process, tmp_path, op) == "RESTARTING_OWNED_COMFY"
    assert comfy_recovery.restart_offline(None, {}, process, tmp_path, op) == "RESTART_ALREADY_USED"
    assert calls == [("unload", [op]), ("restart", op)]
    assert comfy_recovery.restart_blocker(tmp_path, op) is None
    assert json.loads((Path(tmp_path) / f"release-{op}/restart-intent.json").read_bytes())["operation_id"] == op



def test_process_exit_requires_a_signaled_handle_or_confirmed_pid_departure(monkeypatch):
    import os
    from subprocess import Popen
    import sys

    from production import comfy_recovery

    with Popen([sys.executable, "-c", "pass"]) as proc:
        proc.wait(timeout=10)
        assert comfy_recovery.process_departed({"pid": proc.pid, "creation_date": "registered"})
    monkeypatch.setattr(comfy_recovery, "creation_date", lambda _: None)
    assert not comfy_recovery.process_departed({"pid": os.getpid(), "creation_date": "registered"})


def test_h3_high_resolution_budget_uses_the_measured_short_clip_bound():
    from comfy_h3 import reservation_for

    assert reservation_for({"resolution": "576x1024", "native_frames": 124}) == 9_800
    assert reservation_for({"resolution": "576x1024", "native_frames": 141}) == 10_000
    assert reservation_for({"native_frames": 124}) == 9_000


def test_native_flux3_binds_high_resolution_references_without_changing_weights():
    from comfy_reference import ImageApproval, check_graph
    from comfy_reconcile import json_sha256
    from development.prepare_episode_keyframes import keyframe_graph

    def n(cls, **inputs):
        return {"class_type": cls, "inputs": inputs}

    g = {
        "1": n("UNETLoader", unet_name="flux3-image-klein-base-int8-convrot.safetensors", weight_dtype="default"),
        "2": n("CLIPLoader", clip_name="qwen3vl_4b_int8_convrot.safetensors", type="flux3", device="cpu"),
        "3": n("VAELoader", vae_name="flux2-vae.safetensors"),
        "4": n("CLIPTextEncode", clip=["2", 0], text="unused"),
        "5": n("CLIPTextEncode", clip=["2", 0], text=""),
        "6": n("ReferenceMultiLatent", positive=["4", 0], negative=["5", 0], vae=["3", 0],
               resolution="resize", **{"resolution.megapixels": 0.28}),
        "7": n("EmptyFlux2LatentImage", width=1440, height=2560, batch_size=1),
        "8": n("KSampler", model=["1", 0], positive=["6", 0], negative=["6", 1], latent_image=["7", 0],
               seed=20, steps=50, cfg=3.5, sampler_name="euler", scheduler="simple", denoise=1),
        "9": n("VAEDecodeTiled", samples=["8", 0], vae=["3", 0], tile_size=512, overlap=64,
               temporal_size=64, temporal_overlap=8),
        "10": n("SaveImage", images=["9", 0], filename_prefix="image"),
    }
    operation = str(uuid4())
    graph = keyframe_graph(g, ["C01", "P01"], "固定構圖，保留原角色與道具。" * 45, 309, f"ls5ref_{uuid4().hex}")
    pins = [{"slot": slot, "asset_operation_id": str(uuid4()), "sha256": digit * 64, "media_type": "image/png"}
            for slot, digit in (("C01", "a"), ("P01", "b"))]
    for anchor in pins:
        node, = (node for node in graph.values() if node["class_type"] == "LoadImage" and
                 node["inputs"]["image"].endswith(anchor["slot"] + "__"))
        node["inputs"]["image"] = f'ls4-ref-{anchor["sha256"]}.png'
    approval = ImageApproval.model_validate_json(json.dumps({
        "operation_id": operation, "story_operation_id": str(uuid4()), "source_sha256": "e" * 64,
        "graph_sha256": json_sha256(graph), "slot": "shot-01-start", "output_node_id": "10",
        "width": 1440, "height": 2560, "port": 18717, "comfyui_version": "0.45.0",
        "requested_mib": 9400, "timeout_seconds": 240, "variant": "keyframe",
        "shot_number": 1, "shot_anchors": pins,
    }))
    loaders = [node for node in graph.values() if node["class_type"] == "LoadImage"]
    for node, anchor in zip(loaders, approval.input_anchors, strict=True):
        node["inputs"]["image"] = anchor.filename
    check_graph(approval.model_copy(update={"graph_sha256": json_sha256(graph)}), graph)
    graph["8"]["inputs"]["steps"] = 4
    with pytest.raises(ValueError, match="FLUX.3"):
        check_graph(approval.model_copy(update={"graph_sha256": json_sha256(graph)}), graph)



def test_native_schema_accepts_only_contiguous_comfy_reference_slots():
    from comfy_submit import check_node_inputs

    schema = {"optional": {"images": ["COMFY_AUTOGROW_V3", {
        "template": {"input": {"required": {}, "optional": {"image": ["IMAGE", {}]}},
                     "prefix": "image", "min": 1, "max": 5},
    }]}}
    graph = {"1": {}, "2": {}}
    assert check_node_inputs(graph, {"images.image0": ["1", 0], "images.image1": ["2", 0]}, schema) is None
    assert check_node_inputs(graph, {"images.image0": ["1", 0], "images.image2": ["2", 0]}, schema) == "NODE_INPUT_MISMATCH"
    assert check_node_inputs(graph, {"images.image0": "a.png"}, schema) == "NODE_INPUT_MISMATCH"


def test_flux3_readback_accepts_only_the_provider_denoise_type_conversion():
    from comfy_reconcile import json_sha256
    from comfy_reference import reference_graph_matches

    graph = {"1": {"class_type": "ReferenceMultiLatent", "inputs": {}},
             "2": {"class_type": "KSampler", "inputs": {"denoise": 1, "seed": 2}}}
    approval = {"variant": "keyframe", "story_operation_id": str(uuid4()), "graph_sha256": json_sha256(graph)}
    graph["2"]["inputs"]["denoise"] = 1.0
    assert reference_graph_matches(graph, approval)
    assert type(graph["2"]["inputs"]["denoise"]) is float
    graph["2"]["inputs"]["seed"] = 3
    assert not reference_graph_matches(graph, approval)


def test_large_keyframes_keep_the_generic_upload_limit():
    from base64 import b64encode
    from io import BytesIO
    from random import Random

    from PIL import Image
    from reference_image import ReferenceImage, approved_reference_limit

    width, height = 1152, 2048
    with BytesIO() as png:
        Image.frombytes("RGB", (width, height), Random(4).randbytes(width * height * 3)).save(png, format="PNG")
        encoded = b64encode(png.getvalue()).decode()
    with pytest.raises(ValueError, match="5 MiB"):
        ReferenceImage.read(encoded)
    approval = {"story_operation_id": str(uuid4()), "variant": "keyframe", "width": width, "height": height}
    image = ReferenceImage.read(encoded, maximum=approved_reference_limit(approval))
    assert (image.width, image.height, image.media_type) == (width, height, "image/png")

