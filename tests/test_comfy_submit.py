import asyncio
from base64 import b64encode
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from errno import ENOSPC
from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4
import wave
from io import BytesIO

import pytest
from mcp import Client, StdioServerParameters
from playwright.sync_api import expect, sync_playwright

from comfy_artifact import register_video, run_video_verification
from comfy_identity import NIGHT_HASH_LIMIT, verify_identity
from comfy_plan import preview, register_plan
from comfy_reconcile import json_sha256, reconcile
from comfy_reuse import SharedRequest, SourceReview, join_video, reuse_video
from comfy_submit import BrowserDispatch, ComfySubmission, LocalApproval, ReuseContext, VideoSpec, graph_weights, register_approval
from comfy_submit import StartImageGeneration, graph_blocker, submit_one, submit_registered
from comfy_submit import bound_prompt_suffix, frozen_dialogue_input, job_with_style_evidence
from dispatch import DispatchWorker, Observation
from episode_assets import AssetUpload, EpisodeAssets
from episode_dag import EpisodePlanning
from gpu_guard import GPUReading, GPUResourceGuard, TAIWAN
from job_queue import EPISODE_SOURCE, JobAction, JobQueue, JobRetry
from media_runtime import BIN, VIDEO_DIR
from production_plan import read_first_episode
from receipts import Receipts
from styles import PRESETS
from studio import StudioServer
from workflows import Edge, Node, SaveWorkflow, Workflow, Workflows


def test_dialogue_guide_slices_only_the_approved_shot_and_pads_to_video(monkeypatch):
    from production.episode_foley import encode_pcm

    episode = read_first_episode()
    shot = episode["plan"]["shots"][13]
    samples = array("h", [0]) * (88 * 48_000)
    first = shot["start_frame"] * 2000
    last = shot["end_frame"] * 2000
    samples[first] = 1024
    samples[last - 1] = -1024
    samples[last] = 2048
    wav = encode_pcm(samples)
    pin = {"operation_id": str(uuid4()), "sha256": sha256(wav).hexdigest()}
    snapshot = {"dialogue_track": pin, "episode": episode}
    monkeypatch.setattr("comfy_submit.complete_track", lambda *_: (pin, wav))
    spec = VideoSpec(width=576, height=1024, fps=24, frames=121)
    guide, body = frozen_dialogue_input(None, snapshot, shot, spec)
    assert str(guide.track_operation_id) == pin["operation_id"]
    assert guide.sha256 == sha256(body).hexdigest()
    with wave.open(BytesIO(body), "rb") as observed:
        assert observed.getnframes() == 121 * 2000
        assert observed.readframes(1) == b"\x00\x04"
        observed.setpos(120 * 2000 - 1)
        assert observed.readframes(2) == b"\x00\xfc\x00\x00"
    with pytest.raises(ValueError, match="spoken shot"):
        frozen_dialogue_input(None, snapshot, episode["plan"]["shots"][-1], spec)


class Upstream:
    namespace = "isolated-upstream"
    capabilities = frozenset({"script", "board"})

    def __init__(self, shots_sha256):
        self.shots_sha256 = shots_sha256

    def authorize(self, job_id, snapshot, node):
        return {"plan": snapshot["plan_sha256"]}

    def submit(self, intent):
        digest = self.shots_sha256 if intent["node"]["kind"] == "board" else "a" * 64
        return Observation(intent["provider_job_id"], "SUCCEEDED", digest)


def test_preflight_follows_native_save_video_dynamic_codec():
    saves = {"SaveVideo": {"python_module": "comfy_extras.nodes_video", "output_node": True, "input": {
        "required": {"format": ["COMFY_DYNAMICCOMBO_V3", {"options": [{"key": "mp4", "inputs": {
            "required": {"codec": ["COMFY_DYNAMICCOMBO_V3", {"options": [
                {"key": "h264", "inputs": {"required": {}}},
            ]}]},
        }}]}]},
        "optional": {"codec": [["h264"]]},
    }}}
    graph = {"1": {"class_type": "SaveVideo", "inputs": {"format": "mp4", "format.codec": "h264"}}}
    approval = LocalApproval(operation_id=uuid4(), node_id=uuid4(), plan_sha256="a" * 64,
                             graph_sha256=json_sha256(graph), input_sha256s={"shots": "b" * 64},
                             shot_number=11, prompt_node_id="2", output_node_id="1",
                             video_spec=VideoSpec(width=288, height=512, fps=24, frames=17), port=1,
                             comfyui_version="0.45.0", requested_mib=6000, timeout_seconds=60, approval_ref="fixture")
    worker = ComfySubmission(approval, graph, None, None)
    with patch.object(worker, "check_service", return_value=None), patch.object(worker, "get", return_value=saves):
        assert worker.preflight() is None
        graph["1"]["inputs"] = {"format": "mp4", "codec": "h264"}
        assert worker.preflight() == "NODE_INPUT_MISMATCH"
        graph["1"]["inputs"] = {"format": "mp4", "format.codec": "prores"}
        assert worker.preflight() == "MODEL_OR_OPTION_UNAVAILABLE"


def test_wan_first_frame_is_hash_checked_before_dispatch():
    image = (Path(__file__).resolve().parents[1] / "production" / "references" / "P01-v1.png").read_bytes()
    filename = f"ls4-i2v-{sha256(image).hexdigest()}.png"
    shots = b'{"shots":[{"number":11,"prompt":"spin"}]}'
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "spin"}},
        "2": {"class_type": "LoadImage", "inputs": {"image": filename}},
        "3": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"start_image": ["2", 0], "width": 288, "height": 512, "length": 17, "batch_size": 1}},
        "4": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "latent_image": ["3", 0]}},
        "5": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0]}},
        "6": {"class_type": "CreateVideo", "inputs": {"images": ["5", 0], "fps": 24.0}},
        "7": {"class_type": "SaveVideo", "inputs": {"video": ["6", 0], "format": "mp4", "format.codec": "h264"}},
    }
    approval = LocalApproval(operation_id=uuid4(), node_id=uuid4(), plan_sha256="a"*64,
                             graph_sha256=json_sha256(graph), input_sha256s={"shots": sha256(shots).hexdigest()},
                             shot_number=11, prompt_node_id="1", output_node_id="7",
                             video_spec=VideoSpec(width=288, height=512, fps=24, frames=17), port=1,
                             comfyui_version="0.45.0", requested_mib=6000, timeout_seconds=60, approval_ref="fixture")
    assert graph_blocker(approval, graph, shots) is None
    assert_keyframe_provenance(approval, graph, shots, image)
    for node, key, value in (("3", "width", 320), ("3", "length", 18), ("3", "batch_size", True),
                             ("3", "batch_size", 2), ("6", "fps", 25.0), ("7", "format.codec", "hevc")):
        before = graph[node]["inputs"][key]
        graph[node]["inputs"][key] = value
        wrong = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
        assert graph_blocker(wrong, graph, shots) == "VIDEO_SPEC_MISMATCH"
        graph[node]["inputs"][key] = before
    graph["2"]["inputs"]["image"] = "untracked.png"
    wrong = approval.model_copy(update={"graph_sha256":json_sha256(graph)})
    assert graph_blocker(wrong, graph, shots) == "START_IMAGE_BINDING_MISMATCH"
    graph["2"]["inputs"]["image"] = filename
    graph["3"]["inputs"]["start_image"] = ["1", 0]
    wrong = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
    assert graph_blocker(wrong, graph, shots) == "START_IMAGE_BINDING_MISMATCH"
    graph["3"]["inputs"]["start_image"] = ["2", 0]

    class ImageResponse:
        status = 200
        headers = SimpleNamespace(get_content_type=lambda: "image/png")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return self.content

    response = ImageResponse()
    calls = []
    connection = SimpleNamespace(request=lambda method,path,**kw: calls.append((method,path)), getresponse=lambda: response)
    worker = ComfySubmission(approval,graph,connection,lambda: datetime(2026,11,19,10,tzinfo=TAIWAN).timestamp())
    response.content = image
    assert worker.check_start_image() is None
    with patch.object(worker, "check_service", return_value=None):
        unlocked = worker.submit({"provider_job_id": str(uuid4())})
    assert (unlocked.status, unlocked.issue_code) == ("FAILED", "START_IMAGE_LOCK_UNAVAILABLE")
    response.content = image+b"changed"
    with patch.object(worker,"check_service",return_value=None), patch.object(worker,"check_start_image_lock",return_value=None):
        outcome = worker.submit({"provider_job_id":str(uuid4())})
    assert (outcome.status, outcome.issue_code) == ("FAILED", "START_IMAGE_UNAVAILABLE")
    assert calls == [("GET",f"/view?filename={filename}&type=input")] * 2


@pytest.mark.parametrize("parts", [(0, 8, 12), (0, 7, 10, 12)])
@pytest.mark.parametrize("conditioned_14b", [False, True])
def test_wan_sampling_stages_keep_start_image_and_continuous_noise(parts, conditioned_14b):
    from comfy_submit import wan_start_image

    digest = "a" * 64
    filename = f"ls4-i2v-{digest}.png"
    graph = {
        "1": {"class_type": "LoadImage", "inputs": {"image": filename}},
        "2": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"start_image": ["1", 0]}},
        "3": {"class_type": "VAEDecode", "inputs": {}},
        "4": {"class_type": "CreateVideo", "inputs": {"images": ["3", 0]}},
        "5": {"class_type": "SaveVideo", "inputs": {"video": ["4", 0]}},
    }
    latent_port = 0
    positive, negative = ["p", 0], ["n", 0]
    if conditioned_14b:
        graph["2"]["class_type"] = "WanImageToVideo"
        graph["2"]["inputs"].update(positive=positive, negative=negative)
        positive, negative = ["2", 0], ["2", 1]
        latent_port = 2
    previous = "2"
    for index, (start, end) in enumerate(zip(parts, parts[1:])):
        node_id = str(index + 6)
        graph[node_id] = {"class_type": "KSamplerAdvanced", "inputs": {
            "latent_image": [previous, latent_port if index == 0 else 0], "positive": positive, "negative": negative,
            "noise_seed": 123, "steps": 12, "scheduler": "simple",
            "start_at_step": start, "end_at_step": end,
            "add_noise": "enable" if not index else "disable",
            "return_with_leftover_noise": "disable" if end == parts[-1] else "enable",
        }}
        previous = node_id
    graph["3"]["inputs"]["samples"] = [previous, 0]
    assert wan_start_image(graph, "5") == (filename, digest)
    assert wan_start_image(graph, "5", prompt_node="p") == (filename, digest)
    with pytest.raises(ValueError):
        wan_start_image(graph, "5", prompt_node="unexpected")

    for node, field, value in (
        ("6", "start_at_step", 1), ("7", "start_at_step", 9),
        ("7", "add_noise", "enable"), ("7", "positive", ["unexpected", 0]),
        ("7", "scheduler", "normal"), ("7", "noise_seed", 456),
        (previous, "return_with_leftover_noise", "enable"),
        (previous, "end_at_step", 11),
    ):
        original = graph[node]["inputs"][field]
        graph[node]["inputs"][field] = value
        with pytest.raises(ValueError):
            wan_start_image(graph, "5")
        graph[node]["inputs"][field] = original

    if conditioned_14b:
        graph["6"]["inputs"]["latent_image"] = ["2", 0]
        with pytest.raises(ValueError):
            wan_start_image(graph, "5", prompt_node="p")
        graph["6"]["inputs"]["latent_image"] = ["2", 2]
        graph["2"]["inputs"]["positive"] = ["n", 0]
        with pytest.raises(ValueError):
            wan_start_image(graph, "5", prompt_node="p")


def make_identity(folder):
    folder.mkdir()
    digests = {}
    for name, body in {"story.json": b"{}", "fixture.safetensors": b"isolated fixture",
                       "nodes.py": b"# nodes\n", "main.py": b"# main\n"}.items():
        (folder / name).write_bytes(body)
        digests[name] = sha256(body).hexdigest()
    for name, data in {
        "models.json": {"files": {"fixture.safetensors": digests["fixture.safetensors"]}},
        "runtime.json": {"comfyui_version": "0.45.0", "files": {key: digests[key] for key in ("nodes.py", "main.py")}},
    }.items():
        body = json.dumps(data).encode()
        (folder / name).write_bytes(body)
        digests[name] = sha256(body).hexdigest()
    return digests


def test_locked_episode_video_approval_uses_the_linked_database_artifact(tmp_path):
    receipts = Receipts.open(tmp_path)
    jobs = JobQueue(receipts.db_uri)
    assets = EpisodeAssets(receipts.db_uri)
    root = Path(__file__).resolve().parents[1]

    def save_reference(slot, image_slot=None, replaces=None):
        png = (root / "production" / "references" / f"{image_slot or slot}-v1.png").read_bytes()
        return assets.save(AssetUpload(
            operation_id=uuid4(), source_sha256=read_first_episode()["source_sha256"], slot=slot,
            replaces=replaces, source="LS4", rights="Local fixture", local_use_confirmed=True,
            content=b64encode(png).decode(),
            generation={"engine": "Comfy", "evidence": "synthetic transport fixture"},
        ))

    reference = save_reference("P01")
    for slot in ("C02", "L01", "S01"):
        save_reference(slot)
    template, operation = uuid4(), uuid4()
    nodes = [Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "video", "compose")]
    workflow = Workflow(version=1, title="Locked episode", nodes=nodes, edges=[
        Edge(source=nodes[i].id, target=nodes[i+1].id, output=port, input=port)
        for i, port in enumerate(("script", "shots", "video"))
    ])
    Workflows(jobs.db_uri).save(SaveWorkflow(operation_id=template, workflow=workflow))
    receipt = jobs.admit(str(operation), str(template), source=EPISODE_SOURCE)
    approval = LocalApproval(
        operation_id=operation, node_id=nodes[2].id, plan_sha256=receipt["snapshot"]["plan_sha256"],
        graph_sha256="a" * 64, input_sha256s={"shots": "b" * 64}, shot_number=11,
        prompt_node_id="1", output_node_id="2", video_spec=VideoSpec(width=32, height=32, fps=24, frames=6),
        port=1, comfyui_version="0.45.0", requested_mib=6000, timeout_seconds=60, approval_ref="isolated",
    )
    assert register_approval(jobs, approval, {})["reason"] == "UPSTREAM_ARTIFACT_UNAVAILABLE"
    planner = EpisodePlanning()
    worker = DispatchWorker(jobs, planner)
    assert worker.claim(build_local=planner.build)["node"]["kind"] == "script"
    assert register_approval(jobs, approval, {})["reason"] == "UPSTREAM_ARTIFACT_UNAVAILABLE"
    board = worker.claim(build_local=planner.build)
    body = jobs.local_artifact(str(operation), board["provider_job_id"])
    shot = json.loads(body)["shots"][10]
    assert shot["number"] == 11
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": shot["prompt"]}},
        "2": {"class_type": "SaveVideo", "inputs": {"video": ["1", 0]}},
    }
    approved = approval.model_copy(update={"graph_sha256": json_sha256(graph), "input_sha256s": {"shots": sha256(body).hexdigest()}})
    assert_stage_keyframe_through_cli(jobs, approved, shot, tmp_path, root)
    changed_body = body + b"\n"
    wrong = approved.model_copy(update={"input_sha256s": {"shots": sha256(changed_body).hexdigest()}})
    assert register_approval(jobs, wrong, graph, changed_body)["reason"] == "UPSTREAM_ARTIFACT_MISMATCH"
    assert register_approval(jobs, approved, graph, changed_body)["reason"] == "UPSTREAM_ARTIFACT_MISMATCH"
    assert jobs.get(str(operation))["revision"] == 0
    approval_path, graph_path = tmp_path / "approval.json", tmp_path / "graph.json"
    approval_path.write_text(approved.model_dump_json(), encoding="utf-8")
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    updated = save_reference("P01", "C02", UUID(reference["operation_id"]))
    assert updated["revision"] == 2
    inspect = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_submit", "--inspect-prompt", "--data-dir", str(tmp_path),
               "--approval", str(approval_path)]
    previewed = subprocess.run(inspect, cwd=root, capture_output=True, check=True, timeout=10)
    preview_record = json.loads(previewed.stdout)
    assert preview_record["reference_input_mode"] == "REVIEW_ONLY"
    assert preview_record["reference_images"] == {
        "L01": {"status": "VERIFIED", **shot["reference_assets"]["L01"], "path": f"/api/jobs/{operation}/references/L01"},
        "P01": {"status": "VERIFIED", **shot["reference_assets"]["P01"], "path": f"/api/jobs/{operation}/references/P01"},
        "S01": {"status": "VERIFIED", **shot["reference_assets"]["S01"], "path": f"/api/jobs/{operation}/references/S01"},
    }
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE first_episode_assets SET media=? WHERE operation_id=?", (b"damaged", reference["operation_id"]))
    corrupted = subprocess.run(inspect, cwd=root, capture_output=True, check=True, timeout=10)
    assert json.loads(corrupted.stdout)["reference_images"]["P01"] == {
        "status": "UNAVAILABLE", **shot["reference_assets"]["P01"],
    }
    command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_submit", "--register", "--data-dir", str(tmp_path),
               "--approval", str(approval_path), "--graph", str(graph_path)]
    registered = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, check=True, timeout=10)
    assert json.loads(registered.stdout)["status"] == "REGISTERED"
    assert register_approval(jobs, approved, graph)["reason"] == "ALREADY_REGISTERED"
    guard = GPUResourceGuard(jobs.db_uri, lambda: GPUReading(12_288, 9000),
                             lambda: datetime(2026, 11, 19, 10, tzinfo=TAIWAN).timestamp())
    change = BrowserDispatch(revision=1, attempt=1)

    def replace_body(payload):
        with closing(jobs.connect()) as db, db:
            db.execute("UPDATE local_plan_artifacts_v1 SET payload=? WHERE provider_job_id=?",
                       (payload, board["provider_job_id"]))

    replace_body(changed_body)
    with patch("comfy_submit.HTTPConnection", side_effect=AssertionError("Cannot contact provider")):
        assert submit_registered(jobs, guard, str(operation), str(nodes[2].id), change)["reason"] == (
            "UPSTREAM_ARTIFACT_UNAVAILABLE"
        )
        assert submit_one(jobs, guard, approved, graph)["reason"] == "UPSTREAM_ARTIFACT_UNAVAILABLE"

    replace_body(body)
    with patch.object(ComfySubmission, "preflight", side_effect=lambda: replace_body(changed_body)), \
            patch.object(ComfySubmission, "submit", side_effect=AssertionError("Cannot submit altered inputs")):
        assert submit_registered(jobs, guard, str(operation), str(nodes[2].id), change)["status"] == "BLOCKED"
    assert guard.active() is None and len(jobs.get(str(operation))["node_attempts"]) == 2

    replace_body(body)
    with patch.object(ComfySubmission, "preflight", return_value=None), patch.object(ComfySubmission, "submit") as submit:
        submit.side_effect = lambda intent: Observation(intent["provider_job_id"], "PROVIDER_QUEUED")
        result = submit_registered(jobs, guard, str(operation), str(nodes[2].id), change)
        assert result["status"] == "PROVIDER_QUEUED"
        assert submit.call_args.args[0]["inputs"] == approved.input_sha256s
        replace_body(changed_body)
        assert submit_registered(jobs, guard, str(operation), str(nodes[2].id), change) == result
        submit.assert_called_once()


def test_locked_camera_binds_the_registered_video_prompt(tmp_path):
    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    assets = EpisodeAssets(jobs.db_uri)
    episode = read_first_episode()
    for slot in ("L01", "P01", "S01"):
        png = (Path(__file__).resolve().parents[1] / "production" / "references" / f"{slot}-v1.png").read_bytes()
        assets.save(AssetUpload(
            operation_id=uuid4(), source_sha256=episode["source_sha256"], slot=slot,
            replaces=None, source="LS4", rights="Local fixture", local_use_confirmed=True, content=b64encode(png).decode(),
            generation={"engine": "Comfy", "evidence": "synthetic transport fixture"},
        ))
    template, operation = uuid4(), uuid4()
    nodes = {kind: Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "camera", "video", "compose")}
    workflow = Workflow(version=1, title="Locked camera", nodes=list(nodes.values()), edges=[
        Edge(source=nodes[source].id, target=nodes[target].id, output=port, input=port)
        for source, target, port in (("script", "board", "script"), ("board", "video", "shots"),
                                     ("board", "camera", "shots"), ("camera", "video", "camera"),
                                     ("video", "compose", "video"))
    ])
    Workflows(jobs.db_uri).save(SaveWorkflow(operation_id=template, workflow=workflow))
    snapshot = jobs.admit(str(operation), str(template), source=EPISODE_SOURCE)["snapshot"]
    worker = DispatchWorker(jobs, EpisodePlanning())
    worker.claim(build_local=EpisodePlanning.build)
    board = worker.claim(build_local=EpisodePlanning.build)
    shots = jobs.local_artifact(str(operation), board["provider_job_id"])
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": json.loads(shots)["shots"][10]["prompt"]}},
        "2": {"class_type": "SaveVideo", "inputs": {"video": ["3", 0]}},
        "3": {"class_type": "KSampler", "inputs": {"positive": ["1", 0]}},
    }
    base = LocalApproval(
        operation_id=operation, node_id=nodes["video"].id, plan_sha256=snapshot["plan_sha256"],
        graph_sha256=json_sha256(graph), input_sha256s={"shots": sha256(shots).hexdigest()}, shot_number=11,
        prompt_node_id="1", output_node_id="2", video_spec=VideoSpec(width=32, height=32, fps=24, frames=6),
        port=1, comfyui_version="0.45.0", requested_mib=6000, timeout_seconds=60, approval_ref="isolated",
    )
    assert register_approval(jobs, base, graph)["reason"] == "CAMERA_UNAVAILABLE"
    camera = worker.claim(build_local=EpisodePlanning.build)
    payload = jobs.local_artifact(str(operation), camera["provider_job_id"])
    assert register_approval(jobs, base, graph)["reason"] == "CAMERA_BINDING_MISMATCH"
    candidate = base.model_copy(update={"input_sha256s": {**base.input_sha256s, "camera": sha256(payload).hexdigest()}})
    assert register_approval(jobs, candidate, graph)["reason"] == "GRAPH_SHOT_BINDING_MISMATCH"
    with closing(jobs.connect()) as db:
        suffix, reason = bound_prompt_suffix(db, snapshot, candidate)
    assert not reason and "尖軸接地" in suffix
    graph["1"]["inputs"]["text"] += "\n\n" + suffix
    candidate = candidate.model_copy(update={"graph_sha256": json_sha256(graph)})
    assert register_approval(jobs, candidate, graph)["status"] == "REGISTERED"
    assert jobs.get(str(operation))["execution_nodes"][str(nodes["video"].id)]["state"] == "PREFLIGHT_REQUIRED"
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE local_plan_artifacts_v1 SET payload=? WHERE provider_job_id=?",
                   (b"{}", camera["provider_job_id"]))
    with patch("comfy_submit.HTTPConnection", side_effect=AssertionError("Cannot contact provider")):
        guard = GPUResourceGuard(jobs.db_uri)
        assert submit_registered(jobs, guard, str(operation), str(nodes["video"].id),
                                 BrowserDispatch(revision=1, attempt=1))["reason"] == "CAMERA_UNAVAILABLE"


def test_video_plan_shows_model_adjacency_without_combining_different_seeds(tmp_path):
    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    template = uuid4()
    nodes = [Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "video", "compose")]
    workflow = Workflow(version=1, title="Plan", nodes=nodes, edges=[
        Edge(source=nodes[i].id, target=nodes[i+1].id, output=port, input=port)
        for i, port in enumerate(("script", "shots", "video"))
    ])
    Workflows(jobs.db_uri).save(SaveWorkflow(operation_id=template, workflow=workflow))
    operations = [uuid4() for _ in range(4)]
    receipts = [jobs.admit(str(key), str(template)) for key in operations]
    shots = b'{"shots":[{"number":1,"prompt":"locked prompt"}]}'
    digest = sha256(shots).hexdigest()
    upstream = DispatchWorker(jobs, Upstream(digest))
    identity = tmp_path / "execution"
    hashes = make_identity(identity)
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "locked prompt"}},
        "2": {"class_type": "SaveVideo", "inputs": {"model": "fixture.safetensors", "video": ["3", 0]}},
        "3": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "seed": 42}},
    }
    approval = LocalApproval(
        operation_id=operations[0], node_id=nodes[2].id, plan_sha256=receipts[0]["snapshot"]["plan_sha256"],
        graph_sha256=json_sha256(graph), input_sha256s={"shots": digest}, shot_number=1,
        prompt_node_id="1", output_node_id="2", video_spec=VideoSpec(width=32, height=32, fps=24, frames=6),
        port=1, comfyui_version="0.45.0", requested_mib=1000, timeout_seconds=30, approval_ref="test-only",
        reuse_context=ReuseContext(rights_scope="test-scope", story_revision_sha256=hashes["story.json"],
                                   model_manifest_sha256=hashes["models.json"], runtime_manifest_sha256=hashes["runtime.json"],
                                   seed_node_id="3", seed_input="seed", seed=42),
    )
    assert register_plan(jobs, approval, graph, shots, identity_dir=identity)["reason"] == "TARGET_NOT_READY"
    assert all(upstream.tick()["status"] == "SUCCEEDED" for _ in range(8))
    assert preview(jobs)["ready"] == []

    def register(item, value=graph):
        return register_plan(jobs, item, value, shots, identity_dir=identity)

    assert register(approval)["reason"] == "PLANNING_ONLY"
    assert register(approval)["reason"] == "ALREADY_REGISTERED"
    assert register(approval.model_copy(update={"approval_ref": "other"}))["reason"] == "PLAN_EVIDENCE_CONFLICT"
    second = approval.model_copy(update={"operation_id": operations[1]})
    command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_plan", "--data-dir", str(tmp_path),
               "--identity-dir", str(identity)]
    for name, value in {"approval": second.model_dump_json().encode(), "graph": json.dumps(graph).encode(), "shot-list": shots}.items():
        path = tmp_path / f"plan-{name}.json"
        path.write_bytes(value)
        command.extend(["--" + name, str(path)])
    cli = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True, timeout=10)
    assert json.loads(cli.stdout)["reason"] == "PLANNING_ONLY"
    changed_graph = {**graph, "3": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "seed": 43}}}
    third = approval.model_copy(update={"operation_id": operations[2], "graph_sha256": json_sha256(changed_graph),
                                       "reuse_context": approval.reuse_context.model_copy(update={"seed": 43})})
    assert register(third, changed_graph)["status"] == "REGISTERED"
    assert register(approval.model_copy(update={"operation_id": operations[3]}))["status"] == "REGISTERED"
    assert jobs.act(str(operations[3]), JobAction(action="pause", revision=0))["status"] == "PAUSED"
    result = preview(JobQueue(jobs.db_uri))
    ids = [str(value) for value in operations[:3]]
    assert [entry["operation_id"] for entry in result["ready"]] == ids
    assert [entry["same_model_as_previous"] for entry in result["ready"]] == [False, True, True]
    assert list(result["merge_candidates"].values()) == [ids[:2]]
    assert result["micro_batch_runs"] == result["recorded_reuses"] == 0 and result["gpu_batch_limit"] == 1
    assert jobs.get(ids[0]).get("dispatch_approved_nodes") is None
    assert all(len(jobs.get(operation)["node_attempts"]) == 2 for operation in ids)
    assert jobs.act(str(operations[3]), JobAction(action="resume", revision=1))["status"] == "QUEUED"
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE comfy_planning_v1 SET approval='{}' WHERE job_id=?", (str(operations[3]),))
    assert preview(jobs) == result
    with StudioServer(0, Receipts.open(tmp_path)) as server:
        service = Thread(target=server.serve_forever, daemon=True)
        service.start()
        try:
            with urlopen(server.origin + "/api/jobs/plan-preview", timeout=5) as response:
                assert json.load(response) == result
            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(server.origin)
                workflow_button = page.locator("#open-workflow")
                expect(workflow_button).to_have_accessible_name("拼圖流程")
                workflow_button.click()
                page.get_by_text("影片編排預覽", exact=True).click()
                panel = page.locator("#queue-plan-preview")
                expect(panel.get_by_role("status")).to_contain_text("實際張量批次 0 次")
                expect(panel.get_by_text("可共用請求候選", exact=False)).to_have_count(2)
                expect(panel.get_by_text("與前一候選同模型", exact=False)).to_have_count(2)
        finally:
            server.shutdown()
            service.join(5)


def test_frozen_recipe_applies_to_the_approved_video_prompt(tmp_path):
    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    template, operation = uuid4(), uuid4()
    nodes = [Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "video", "compose")]
    nodes[2] = nodes[2].model_copy(update={"prompt": "保持窗邊側光"})
    profile = PRESETS["夢幻水彩"].model_copy(update={"genre": "喜劇", "rhythm": "保留一拍停頓"})
    workflow = Workflow(version=1, title="Mixed", nodes=nodes, style=profile, edges=[
        Edge(source=nodes[i].id, target=nodes[i+1].id, output=port, input=port)
        for i, port in enumerate(("script", "shots", "video"))
    ])
    Workflows(jobs.db_uri).save(SaveWorkflow(operation_id=template, workflow=workflow))
    saved = jobs.admit(str(operation), str(template))
    snapshot = saved["snapshot"]
    style = snapshot["style_plan"]["nodes"]
    assert style[str(nodes[0].id)]["prompt_mode"] == "GUIDANCE_ONLY"
    assert style[str(nodes[2].id)]["prompt_mode"] == "BOUND_TEXT"
    shots = json.dumps({"shots": [{"number": 1, "prompt": "原始分鏡：兩人對視"}]}, ensure_ascii=False).encode()
    upstream = DispatchWorker(jobs, Upstream(sha256(shots).hexdigest()))
    assert all(upstream.tick()["status"] == "SUCCEEDED" for _ in range(2))
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "原始分鏡：兩人對視"}},
        "2": {"class_type": "SaveVideo", "inputs": {"video": ["3", 0]}},
        "3": {"class_type": "KSampler", "inputs": {"positive": ["4", 0], "negative": ["1", 0]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "另一段文字"}},
    }
    approval = LocalApproval(
        operation_id=operation, node_id=nodes[2].id, plan_sha256=snapshot["plan_sha256"],
        graph_sha256=json_sha256(graph), input_sha256s={"shots": sha256(shots).hexdigest()}, shot_number=1,
        prompt_node_id="1", output_node_id="2", video_spec=VideoSpec(width=32, height=32, fps=24, frames=6),
        port=1, comfyui_version="0.45.0", requested_mib=6000, timeout_seconds=60, approval_ref="isolated",
    )
    assert register_approval(jobs, approval, graph, shots)["reason"] == "GRAPH_SHOT_BINDING_MISMATCH"
    approval_path, shot_path = tmp_path / "style-approval.json", tmp_path / "style-shots.json"
    approval_path.write_text(approval.model_dump_json(), encoding="utf-8")
    shot_path.write_bytes(shots)
    command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_submit", "--inspect-prompt",
               "--data-dir", str(tmp_path), "--approval", str(approval_path), "--shot-list", str(shot_path)]
    inspected = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True, timeout=10)
    prompt_data = json.loads(inspected.stdout)
    assert prompt_data["status"] == "PREVIEW" and prompt_data["output_spec"] == approval.video_spec.model_dump()
    prompt = prompt_data["positive_prompt"]
    assert prompt.startswith("原始分鏡：兩人對視\n\n保持窗邊側光\n\n")
    assert "水彩繪本" in prompt and "保留一拍停頓" in prompt
    graph["1"]["inputs"]["text"] = prompt
    approval = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
    assert register_approval(jobs, approval, graph, shots)["reason"] == "STYLE_POSITIVE_PATH_UNSUPPORTED"
    graph["3"]["inputs"] = {"positive": ["1", 0], "negative": ["4", 0], "steps": 17, "cfg": 4.5,
                            "noise": ["5", 0], "sigmas": ["6", 0]}
    graph["5"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": 2**64 - 1}}
    graph["6"] = {"class_type": "ManualSigmas", "inputs": {"sigmas": "1.0, 0.5, 0.0"}}
    graph["7"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": 99}}
    approval = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
    graph_path = tmp_path / "style-graph.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    approval_path.write_text(approval.model_dump_json(), encoding="utf-8")
    with_graph = subprocess.run([*command, "--graph", str(graph_path)], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, check=True, timeout=10)
    sampling_parameters = [
        {"node_id": "3", "class_type": "KSampler", "values": {"steps": 17, "cfg": 4.5}},
        {"node_id": "5", "class_type": "RandomNoise", "values": {"noise_seed": "18446744073709551615"}},
        {"node_id": "6", "class_type": "ManualSigmas", "values": {"sigmas": "1.0, 0.5, 0.0"}},
    ]
    assert json.loads(with_graph.stdout)["sampling_parameters"] == sampling_parameters
    assert register_approval(jobs, approval, graph, shots)["status"] == "REGISTERED"
    with StudioServer(0, Receipts.open(tmp_path)) as server:
        service = Thread(target=server.serve_forever, daemon=True)
        service.start()
        try:
            with urlopen(server.origin + "/api/jobs/" + str(operation), timeout=5) as response:
                receipt = json.load(response)
            binding = receipt["style_execution_evidence"][str(nodes[2].id)]
            assert binding == {
                "status": "REGISTERED", "positive_prompt": prompt, "graph_sha256": approval.graph_sha256,
                "output_spec": approval.video_spec.model_dump(),
                "sampling_parameters": sampling_parameters,
            }

            async def read_mcp_receipt():
                root = Path(__file__).resolve().parents[1]
                parameters = StdioServerParameters(command=sys.executable, cwd=root, args=[
                    "-X", "utf8", "-B", str(root / "server.py"), "--data-dir", str(tmp_path),
                ])
                async with asyncio.timeout(15), Client(parameters, mode="legacy") as client:
                    result = await client.call_tool("get_job", {"operation_id": str(operation)})
                    assert not result.is_error
                    return result.structured_content

            assert asyncio.run(read_mcp_receipt()) == receipt
            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(server.origin)
                page.locator("#open-workflow").click()
                page.get_by_text("節點與嘗試", exact=True).click()
                expect(page.get_by_text("已登記的影片正向提示", exact=False)).to_contain_text("原始分鏡")
                expect(page.get_by_text("steps = 17", exact=False)).to_contain_text("cfg = 4.5")
                expect(page.get_by_text("noise_seed = 18446744073709551615", exact=False)).to_be_visible()
        finally:
            server.shutdown()
            service.join(5)
    guard = GPUResourceGuard(jobs.db_uri, lambda: GPUReading(12_288, 9000),
                             lambda: datetime(2026, 11, 19, 10, tzinfo=TAIWAN).timestamp())
    with patch.object(ComfySubmission, "preflight", return_value=None), patch.object(ComfySubmission, "submit") as submit:
        submit.side_effect = lambda intent: Observation(intent["provider_job_id"], "PROVIDER_QUEUED")
        assert submit_one(jobs, guard, approval, graph, shots)["status"] == "PROVIDER_QUEUED"
        submit.assert_called_once()
    assert jobs.get(str(operation))["snapshot"] == snapshot
    with closing(jobs.connect()) as db, db:
        db.execute("""
            UPDATE node_dispatch_v1 SET namespace='verified-video-reuse-v1', status='FAILED', retry_requested=1
            WHERE job_id=? AND node_id=?
        """, (str(operation), str(nodes[2].id)))
    assert jobs.get(str(operation))["execution_nodes"][str(nodes[2].id)] == {
        "state": "BLOCKED", "reasons": ["ORIGINAL_RETRY_ADAPTER_MISMATCH"], "missing_inputs": {},
    }
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE comfy_browser_approvals_v1 SET graph='{}' WHERE job_id=?", (str(operation),))
    assert job_with_style_evidence(jobs, str(operation))["style_execution_evidence"] == {
        str(nodes[2].id): {"status": "UNAVAILABLE"},
    }


def test_approved_video_submission_keeps_original_lease_after_lost_reply(tmp_path):
    jobs = JobQueue(Receipts.open(tmp_path).db_uri)
    readings = [GPUReading(12_288, 2000)]
    clock = [datetime(2026, 11, 19, 1, tzinfo=TAIWAN).timestamp()]
    guard = GPUResourceGuard(jobs.db_uri, lambda: readings[0], lambda: clock[0])
    template = uuid4()
    operation = str(uuid4())
    nodes = [Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "video", "compose")]
    plan = Workflow(version=1, title="Fixture", nodes=nodes, edges=[
        Edge(source=nodes[i].id, target=nodes[i+1].id, output=port, input=port)
        for i, port in enumerate(("script", "shots", "video"))
    ])
    Workflows(jobs.db_uri).save(SaveWorkflow(operation_id=template, workflow=plan))
    queued = jobs.admit(operation, str(template))
    shot_list = json.dumps({"shots": [{"number": 1, "prompt": "固定鏡頭，木道具在木桌前旋轉。"}]},
                           ensure_ascii=False).encode()
    shots_hash = sha256(shot_list).hexdigest()
    upstream = DispatchWorker(jobs, Upstream(shots_hash))
    assert upstream.tick()["status"] == "SUCCEEDED"
    assert upstream.tick()["status"] == "SUCCEEDED"
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": json.loads(shot_list)["shots"][0]["prompt"]}},
        "2": {"class_type": "SaveVideo", "inputs": {"model": "fixture.safetensors", "video": ["3", 0]}},
        "3": {"class_type": "KSampler", "inputs": {"seed": 42, "positive": ["1", 0]}},
    }
    identity = tmp_path / "execution"
    hashes = make_identity(identity)
    schema = {"input": {"required": {"model": [["fixture.safetensors"], {}], "video": ["VIDEO"]}},
              "python_module": "comfy_extras.nodes_video", "output_node": True}
    version = ["0.45.0"]
    requests, posts = [], []
    results = {}
    body_for_view = [None]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            requests.append(self.path)
            routes = {
                "/system_stats": {"system": {"comfyui_version": version[0]}},
                "/queue": {"queue_pending": [], "queue_running": []},
                "/object_info/SaveVideo": {"SaveVideo": schema},
                "/object_info/CLIPTextEncode": {"CLIPTextEncode": {
                    "input": {"required": {"text": ["STRING"]}}, "python_module": "nodes", "output_node": False,
                }},
                "/object_info/KSampler": {"KSampler": {
                    "input": {"required": {"seed": ["INT"], "positive": ["CONDITIONING"]}},
                    "python_module": "nodes", "output_node": False,
                }},
                **results,
            }
            if self.path == "/view?filename=isolated.mp4&subfolder=clip&type=output" and body_for_view[0] is not None:
                body = body_for_view[0]
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            value = routes.get(self.path)
            body = json.dumps(value).encode()
            self.send_response(404 if value is None else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            assert self.path == "/prompt"
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append(sent)
            lease = guard.active()
            assert lease["provider_job_id"] == sent["prompt_id"]
            assert jobs.get(lease["operation_id"])["node_attempts"][-1]["status"] == "DISPATCHING"
            self.close_connection = True

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            approval = LocalApproval(
                operation_id=UUID(operation), node_id=nodes[2].id,
                plan_sha256=queued["snapshot"]["plan_sha256"], graph_sha256=json_sha256(graph),
                input_sha256s={"shots": shots_hash}, shot_number=1, prompt_node_id="1", output_node_id="2",
                video_spec=VideoSpec(width=32, height=32, fps=24, frames=6),
                port=server.server_port, comfyui_version=version[0],
                requested_mib=6000, timeout_seconds=60, approval_ref="isolated-fixture",
                reuse_context=ReuseContext(rights_scope="test-scope", story_revision_sha256=hashes["story.json"],
                                           model_manifest_sha256=hashes["models.json"],
                                           runtime_manifest_sha256=hashes["runtime.json"],
                                           seed_node_id="3", seed_input="seed", seed=42),
            )
            def submit(candidate, selected_graph, shots):
                return submit_one(jobs, guard, candidate, selected_graph, shots, identity_dir=identity)

            assert submit_one(jobs, guard, approval, graph, shot_list)["reason"] == "QUIET_HOURS"
            assert requests == posts == []
            clock[0] = datetime(2026, 11, 19, 10, tzinfo=TAIWAN).timestamp()
            assert submit_one(jobs, guard, approval, {}, shot_list)["reason"] == "GRAPH_MISMATCH"
            detached = {**graph, "2": {"class_type": "SaveVideo", "inputs": {"model": "fixture.safetensors"}}}
            detached_approval = approval.model_copy(update={"graph_sha256": json_sha256(detached)})
            assert submit_one(jobs, guard, detached_approval, detached, shot_list)["reason"] == "GRAPH_SHOT_BINDING_MISMATCH"
            assert requests == []
            assert submit_one(jobs, guard, approval, graph, shot_list)["reason"] == "EXECUTION_IDENTITY_UNVERIFIED"
            version[0] = "0.45.1"
            assert submit(approval, graph, shot_list)["reason"] == "PROVIDER_VERSION_MISMATCH"
            version[0] = "0.45.0"
            schema["api_node"] = True
            assert submit(approval, graph, shot_list)["reason"] == "NON_LOCAL_NODE"
            del schema["api_node"]
            assert submit(approval, graph, shot_list)["reason"] == "VRAM_LIMIT"
            readings[0] = GPUReading(12_288, 9000)
            other_file = shot_list + b"\n"
            wrong = approval.model_copy(update={"input_sha256s": {"shots": sha256(other_file).hexdigest()}})
            assert submit(wrong, graph, other_file)["reason"] == "UPSTREAM_ARTIFACT_MISMATCH"
            assert not posts and guard.active() is None and len(jobs.get(operation)["node_attempts"]) == 2

            submitted = submit(approval, graph, shot_list)
            original = submitted["provider_job_id"]
            execution_identity = json_sha256(approval.reuse_context.model_dump())
            assert submitted["status"] == "UNKNOWN"
            assert posts == [{
                "prompt_id": original, "prompt": graph, "partial_execution_targets": ["2"],
                "extra_data": {"extra_pnginfo": {"ls4_provider_job_id": original,
                                                 "ls4_execution_identity": execution_identity}},
            }]
            prior_requests = len(requests)
            reopened = JobQueue(jobs.db_uri)
            assert submit_one(reopened, guard, approval, graph, shot_list) == submitted
            assert len(requests) == prior_requests

            def restart_and_reconcile():
                command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_reconcile",
                           "--data-dir", str(tmp_path), operation, original]
                process = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                                         capture_output=True, check=True, timeout=10)
                return json.loads(process.stdout)

            assert restart_and_reconcile()["status"] == "UNKNOWN"
            assert guard.active()["operation_id"] == operation
            shared, shared_approval, cancelled = verify_shared_waiting(
                reopened, guard, upstream, tmp_path, str(template), approval, graph, shot_list, original, identity, clock,
            )
            assert reopened.act(operation, JobAction(action="cancel", revision=0))["status"] == "CANCELLING"
            assert guard.active()["provider_job_id"] == original
            results["/api/jobs/" + original] = {
                "id": original, "status": "completed", "workflow": {"prompt": graph},
                "execution_status": {"status_str": "success"},
                "outputs": {"2": {"images": [{"filename": "isolated.mp4", "subfolder": "clip", "type": "output"}]}},
            }
            assert restart_and_reconcile()["status"] == "PROVIDER_COMPLETED"
            assert reopened.get(operation)["status"] == "CANCELLED"
            assert guard.active() is None and len(posts) == 1
            with closing(guard.connect()) as db:
                assert db.execute("SELECT outcome FROM gpu_operations_v1 WHERE provider_job_id=?",
                                  (original,)).fetchone() == ("COMPLETED",)
            verify_provider_artifact(reopened, tmp_path, operation, original, body_for_view, results, clock,
                                     identity, execution_identity)
            prior_requests = len(requests)
            artifact = reopened.get(operation)["node_attempts"][2]["artifact"]
            review = SourceReview(provider_job_id=UUID(original), artifact_sha256=artifact["sha256"], rights_scope="test-scope",
                                  review_ref="isolated-quality-review", expires_at=datetime.now(UTC) + timedelta(days=1))
            saved = reuse_video(reopened, shared_approval, graph, shot_list, review, identity_dir=identity,
                                clock=lambda: datetime.fromtimestamp(clock[0], UTC))
            assert saved["status"] == "SUCCEEDED" and saved["receipt_id"] == shared["receipt_id"]
            assert reopened.get(cancelled["operation_id"])["node_attempts"][-1]["status"] == "CANCELLED"
            assert len(reopened.get(shared["operation_id"])["node_attempts"]) == 3
            verify_reuse(reopened, upstream, tmp_path, str(template), approval, graph, shot_list, original, identity)
            assert len(requests) == prior_requests and len(posts) == 1 and guard.active() is None
            verify_browser_registration(reopened, upstream, tmp_path, str(template), approval, graph,
                                        results, body_for_view, requests, clock)
            assert len(posts) == 1
            verify_browser_dispatch(reopened, guard, upstream, tmp_path, str(template), approval, graph, shot_list,
                                    results, requests, posts, clock)
        finally:
            server.shutdown()
            worker.join(5)


def verify_shared_waiting(jobs, guard, upstream, folder, template, approval, graph, shots, original, identity, clock):
    targets = [approval.model_copy(update={"operation_id": uuid4()}) for _ in range(3)]
    for target in targets:
        jobs.admit(str(target.operation_id), template)
    assert all(upstream.tick()["status"] == "SUCCEEDED" for _ in range(6))
    def now():
        return datetime.fromtimestamp(clock[0], UTC)

    request = SharedRequest(provider_job_id=UUID(original), rights_scope="test-scope", review_ref="isolated-share",
                            expires_at=now() + timedelta(days=1))
    first, second, third = targets
    assert join_video(jobs, first, graph, shots, request.model_copy(update={"expires_at": now()}),
                      identity_dir=identity, clock=now)["status"] == "BLOCKED"
    wrong = first.model_copy(update={"reuse_context": first.reuse_context.model_copy(update={"rights_scope": "other"})})
    assert join_video(jobs, wrong, graph, shots, request, identity_dir=identity, clock=now)["reason"] == "REUSE_SCOPE_MISMATCH"

    # The CLI runs in a separate process, so give it the same fixture clock.
    frozen_cli = """
import sys
from datetime import datetime
import comfy_reuse

timestamp = float(sys.argv.pop(1))

class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(timestamp, tz)

comfy_reuse.datetime = FrozenDateTime
comfy_reuse.main()
"""
    command = [sys.executable, "-X", "utf8", "-B", "-c", frozen_cli, str(clock[0]),
               "--data-dir", str(folder), "--identity-dir", str(identity)]
    for name, value in {"approval": first.model_dump_json().encode(), "graph": json.dumps(graph).encode(),
                        "shot-list": shots, "share-request": request.model_dump_json().encode()}.items():
        path = folder / f"shared-{name}.json"
        path.write_bytes(value)
        command.extend(["--" + name, str(path)])
    result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True, timeout=10)
    shared = json.loads(result.stdout)
    assert shared["status"] == "WAITING_SHARED" and shared["source_provider_job_id"] == original
    assert join_video(jobs, first, graph, shots, request, identity_dir=identity, clock=now) == shared
    cancelled = join_video(jobs, second, graph, shots, request, identity_dir=identity, clock=now)
    assert cancelled["status"] == "WAITING_SHARED"
    assert guard.active()["provider_job_id"] == original
    reloaded = JobQueue(jobs.db_uri).get(shared["operation_id"])["node_attempts"][-1]
    assert reloaded["provider_job_id"] == shared["receipt_id"] and reloaded["shared_source_provider_job_id"] == original
    change = JobAction(action="cancel", revision=1)
    assert jobs.act(cancelled["operation_id"], change)["status"] == "CANCELLED"
    short = request.model_copy(update={"expires_at": now() + timedelta(minutes=1)})
    expired = join_video(jobs, third, graph, shots, short, identity_dir=identity, clock=now)
    assert expired["status"] == "WAITING_SHARED"
    jobs.expire_shared(now() + timedelta(minutes=1))
    failure = jobs.get(expired["operation_id"])
    assert failure["revision"] == 2
    assert failure["node_attempts"][-1]["issue_code"] == "SHARED_REQUEST_EXPIRED"
    retry = JobRetry(revision=2, node_id=third.node_id, provider_job_id=UUID(expired["receipt_id"]))
    assert jobs.request_retry(expired["operation_id"], retry)["status"] == "QUEUED"
    assert guard.active()["provider_job_id"] == original
    assert jobs.get(shared["operation_id"])["node_attempts"][-1]["status"] == "WAITING_SHARED"
    return shared, first, cancelled


def sample_video(folder, marker, name, identity_tag=None):
    target = folder / name
    context = [] if identity_tag is None else ["-metadata", "ls4_execution_identity=" + json.dumps(identity_tag)]
    subprocess.run([
        str(BIN / "ffmpeg.exe"), "-nostdin", "-v", "error", "-n", "-f", "lavfi",
        "-i", "color=black:s=32x32:r=24", "-frames:v", "6", "-c:v", "libx264", "-threads:v", "1",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart+use_metadata_tags",
        "-metadata", "ls4_provider_job_id=" + json.dumps(marker), *context, str(target),
    ], check=True, capture_output=True, timeout=8)
    return target.read_bytes()


def verify_provider_artifact(jobs, folder, operation, provider_id, body_for_view, results, clock, identity, execution):
    def sample(marker, name, identity_tag=execution):
        return sample_video(folder, marker, name, identity_tag)

    def register():
        return register_video(jobs, operation, provider_id, clock=lambda: clock[0], identity_dir=identity)

    def state():
        return jobs.get(operation)["node_attempts"][-1]

    class Composer(Upstream):
        capabilities = frozenset({"compose"})

    consumer = DispatchWorker(jobs, Composer(None))
    assert consumer.claim() is None
    assert state()["verification_requires_identity"] is True
    assert register_video(jobs, operation, provider_id, clock=lambda: clock[0])["reason"] == "EXECUTION_IDENTITY_REQUIRED"
    receipt_disk_full = sqlite3.OperationalError("fixture database full")
    receipt_disk_full.sqlite_errorcode = sqlite3.SQLITE_FULL

    class FullOnCommit(sqlite3.Connection):
        def __exit__(self, *error):
            if self.total_changes:
                self.rollback()
                raise receipt_disk_full
            return super().__exit__(*error)

    def disk_full_connection():
        db = sqlite3.connect(jobs.db_uri + "?mode=rw", uri=True, factory=FullOnCommit)
        db.row_factory = sqlite3.Row
        return db

    with patch("comfy_artifact.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
        with patch.object(jobs, "connect", side_effect=disk_full_connection):
            assert register()["issue_persisted"] is False
        assert "issue_code" not in state()
        space = register()
    assert (space["reason"], space["issue_persisted"], space["provider_job_id"]) == (
        "DISK_SPACE_LIMIT", True, provider_id,
    )
    assert state()["status"] == "PROVIDER_COMPLETED" and state()["issue_code"] == "DISK_SPACE_LIMIT"
    with patch("comfy_artifact.download", side_effect=OSError(ENOSPC, "fixture disk full")):
        assert register()["reason"] == "DISK_SPACE_LIMIT"
    assert consumer.claim() is None
    body_for_view[0] = sample(str(uuid4()), "wrong.mp4")
    assert register()["reason"] == "ARTIFACT_VALIDATION_FAILED"
    assert state()["status"] == "PROVIDER_COMPLETED"
    body_for_view[0] = sample(provider_id, "wrong-execution.mp4", "a" * 64)
    assert register()["reason"] == "ARTIFACT_VALIDATION_FAILED"
    good = sample(provider_id, "correct.mp4")
    body_for_view[0] = good[:-20]
    truncated = folder / "truncated.mp4"
    truncated.write_bytes(body_for_view[0])
    probe = subprocess.run([str(BIN / "ffprobe.exe"), "-v", "error", "-show_streams", "-of", "json", str(truncated)],
                           check=True, capture_output=True, timeout=8)
    assert json.loads(probe.stdout)["streams"][0]["nb_frames"] == "6"
    assert register()["reason"] == "ARTIFACT_VALIDATION_FAILED"
    body_for_view[0] = good
    detail = results["/api/jobs/" + provider_id]
    detail["outputs"]["2"]["images"][0]["filename"] = "other.mp4"
    assert register()["reason"] == "ORIGINAL_PROVIDER_RESULT_CHANGED"
    detail["outputs"]["2"]["images"][0]["filename"] = "isolated.mp4"
    with patch.object(DispatchWorker, "settle", side_effect=receipt_disk_full):
        assert register()["reason"] == "DISK_SPACE_LIMIT"
    assert state()["status"] == "PROVIDER_COMPLETED" and "artifact" not in state()
    success = register()
    assert success["status"] == "SUCCEEDED" and success["sha256"] == sha256(good).hexdigest()
    record = state()["artifact"]
    assert "issue_code" not in state()
    assert record["sha256"] == success["sha256"] and record["full_decode"] == "PASS"
    assert register()["reason"] == "ALREADY_VERIFIED"
    cached = folder / VIDEO_DIR / f"{record['sha256']}.mp4"
    verify_studio_delivery(folder, operation, provider_id, good, cached)
    assert consumer.claim() is None
    before_restore = jobs.get(operation, verify_artifacts=False)
    cached_before = cached.read_bytes()
    body_for_view[0] = sample(provider_id, "different-but-valid.mp4", "f" * 64)
    assert register()["reason"] == "VERIFIED_ARTIFACT_CHANGED"
    assert cached.read_bytes() == cached_before
    body_for_view[0] = good

    def substitute_hardlink(staged, *_args):
        staged.unlink()
        staged.hardlink_to(folder / "correct.mp4")

    with patch("comfy_artifact.verify_file", side_effect=substitute_hardlink):
        assert register()["reason"] == "ARTIFACT_VALIDATION_FAILED"
    assert cached.read_bytes() == cached_before
    cached.unlink()
    recovered = register_video(jobs, operation, provider_id, clock=lambda: clock[0])
    assert recovered["reason"] == "RESTORED_VERIFIED_ARTIFACT"
    assert cached.read_bytes() == good and jobs.get(operation, verify_artifacts=False) == before_restore
    assert consumer.tick() is None


def verify_studio_delivery(folder, operation, provider_id, good, cached, *, source_provider_id=None):
    with StudioServer(0, Receipts.open(folder)) as studio:
        service = Thread(target=studio.serve_forever, daemon=True)
        service.start()
        try:
            media = f"{studio.origin}/api/jobs/{operation}/artifact/{provider_id}"
            with urlopen(Request(media, headers={"Range": "bytes=4-7"}), timeout=5) as response:
                assert response.status == 206 and response.read() == b"ftyp"
            with pytest.raises(HTTPError) as mismatched:
                urlopen(f"{studio.origin}/api/jobs/{uuid4()}/artifact/{provider_id}", timeout=5)
            assert mismatched.value.code == 404
            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(studio.origin)
                page.evaluate("import('/workflow.js')")
                page.locator("#open-workflow").click(timeout=5000)
                row = page.locator("#queue-entries > li").filter(has_text=operation)
                row.locator("summary").click()
                if source_provider_id is not None:
                    expect(row.get_by_text("已驗證影片重用", exact=False)).to_be_visible()
                    expect(row.get_by_text(source_provider_id, exact=True)).to_be_visible()
                expect(row.get_by_role("link", name="播放影片")).to_have_attribute(
                    "href", f"/api/jobs/{operation}/artifact/{provider_id}",
                )
                with page.expect_download() as transfer:
                    row.get_by_role("link", name="下載影片").click()
                assert transfer.value.path().read_bytes() == good
                row.get_by_role("link", name="播放影片").click()
                player = page.locator("video")
                expect(player).to_have_js_property("duration", .25)
                player.evaluate("(video) => video.play()")
                expect(player).to_have_js_property("ended", True)
                cached.write_bytes(b"corrupted local cache")
                reopened = browser.new_page(viewport={"width": 390, "height": 844})
                reopened.goto(studio.origin)
                reopened.evaluate("import('/workflow.js')")
                reopened.locator("#open-workflow").click(timeout=5000)
                current = reopened.locator("#queue-entries > li").filter(has_text=operation)
                current.locator("summary").click()
                expect(current.get_by_text("影片檔目前不可用", exact=False)).to_be_visible()
                expect(current.get_by_role("link", name="播放影片")).to_have_count(0)
                expect(current.get_by_role("link", name="下載影片")).to_have_count(0)
                if source_provider_id is not None:
                    source = studio.jobs.get(operation)["node_attempts"][-1]["artifact"]["source_operation_id"]
                    current.get_by_role("button", name="查重用來源流程").click()
                    expect(reopened.get_by_label("製作流程原 ID", exact=True)).to_have_value(source)
                    expect(reopened.locator("#queue-lookup-attempts").get_by_role(
                        "button", name="復原原影片",
                    )).to_be_visible()
            with pytest.raises(HTTPError) as rejected:
                urlopen(media, timeout=5)
            assert rejected.value.code == 404
        finally:
            studio.shutdown()
            service.join(5)


def verify_reuse(jobs, upstream, folder, template, approval, graph, shot_list, original, identity):
    operation = uuid4()
    target = jobs.admit(str(operation), template)
    approval = approval.model_copy(update={"operation_id": operation})
    now = datetime(2026, 11, 19, tzinfo=UTC)
    source = upstream.read(original)
    digest = source["evidence_sha256"]
    review = SourceReview(provider_job_id=UUID(original), artifact_sha256=digest, rights_scope="test-scope",
                          review_ref="isolated-rights-and-quality", expires_at=now + timedelta(days=1))

    def reuse(candidate=approval, checked=review):
        return reuse_video(jobs, candidate, graph, shot_list, checked, clock=lambda: now, identity_dir=identity)

    assert reuse()["reason"] == "TARGET_NOT_READY"
    assert upstream.tick()["status"] == upstream.tick()["status"] == "SUCCEEDED"
    mixed = {**graph, "3": {**graph["3"], "inputs": {**graph["3"]["inputs"], "lora": "hidden.sft"}}}
    assert graph_weights(mixed, "2") == {"fixture.safetensors", "hidden.sft"}
    mixed_approval = approval.model_copy(update={"graph_sha256": json_sha256(mixed)})
    assert reuse_video(jobs, mixed_approval, mixed, shot_list, review, identity_dir=identity,
                       clock=lambda: now)["reason"] == "EXECUTION_IDENTITY_UNVERIFIED"
    changed_runtime = approval.reuse_context.model_copy(update={"runtime_manifest_sha256": "e" * 64})
    assert reuse(approval.model_copy(update={"reuse_context": changed_runtime}))["reason"] == "EXECUTION_IDENTITY_UNVERIFIED"
    story = identity / "story.json"
    original_story = story.read_bytes()
    story.write_bytes(b'{"revision":2}')
    changed_story = approval.reuse_context.model_copy(update={"story_revision_sha256": sha256(story.read_bytes()).hexdigest()})
    assert reuse(approval.model_copy(update={"reuse_context": changed_story}))["reason"] == "EFFECTIVE_REQUEST_MISMATCH"
    story.write_bytes(original_story)
    wrong_seed = approval.reuse_context.model_copy(update={"seed": 43})
    assert reuse(approval.model_copy(update={"reuse_context": wrong_seed}))["reason"] == "GRAPH_SHOT_BINDING_MISMATCH"
    assert reuse(checked=review.model_copy(update={"expires_at": now}))["reason"] == "SOURCE_REVIEW_EXPIRED"
    assert reuse(checked=review.model_copy(update={"rights_scope": "other"}))["reason"] == "REUSE_SCOPE_MISMATCH"
    assert reuse(checked=review.model_copy(update={"artifact_sha256": "e" * 64}))["reason"] == "VERIFIED_SOURCE_NOT_FOUND"
    assert jobs.get(str(operation))["revision"] == target["revision"]
    weight = identity / "fixture.safetensors"
    original_weight = weight.read_bytes()
    with weight.open("r+b") as expanded:
        expanded.truncate(NIGHT_HASH_LIMIT + 1)
    scans = iter((False, True))
    with pytest.raises(ValueError, match="quiet-hours"):
        verify_identity(identity, approval, {weight.name}, quiet=lambda: next(scans))
    weight.write_bytes(b"same name, different model")
    assert reuse()["reason"] == "EXECUTION_IDENTITY_UNVERIFIED"
    weight.write_bytes(original_weight)
    cached = folder / VIDEO_DIR / f"{digest}.mp4"
    good = cached.read_bytes()
    cached.write_bytes(b"corrupted before admission")
    assert reuse()["reason"] == "VERIFIED_ARTIFACT_CHANGED"
    cached.write_bytes(good)

    cli_review = review.model_copy(update={"expires_at": datetime.now(UTC) + timedelta(days=1)})
    documents = {"approval": approval.model_dump_json(), "graph": json.dumps(graph),
                 "shot-list": shot_list.decode(), "source-review": cli_review.model_dump_json()}
    command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_reuse", "--data-dir", str(folder),
               "--identity-dir", str(identity)]
    for name, content in documents.items():
        path = folder / f"{name}.json"
        path.write_text(content, encoding="utf-8")
        command.extend(["--" + name, str(path)])

    def run_cli():
        output = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True, timeout=10)
        return json.loads(output.stdout)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(run_cli), pool.submit(run_cli)
        stored = first.result()
        assert second.result() == stored
    assert stored["status"] == "SUCCEEDED" and stored["source_provider_job_id"] == original
    assert run_cli() == stored
    assert reuse()["reason"] == "TARGET_HAS_ATTEMPT"
    assert list((folder / VIDEO_DIR).glob("*.mp4")) == [cached]
    receipt = JobQueue(jobs.db_uri).get(str(operation))
    assert receipt["revision"] == target["revision"] + 1 and len(receipt["node_attempts"]) == 3
    last = receipt["node_attempts"][-1]
    assert last["artifact_available"] and last["artifact"]["source_operation_id"] == source["job_id"]
    finished_source = jobs.get(source["job_id"])
    assert jobs.act(source["job_id"], JobAction(action="archive", revision=finished_source["revision"]))["status"] == "ARCHIVED"
    verify_studio_delivery(folder, str(operation), stored["receipt_id"], good, cached, source_provider_id=original)

    class Composer(Upstream):
        capabilities = frozenset({"compose"})

    consumer = DispatchWorker(jobs, Composer(None))
    assert consumer.claim() is None
    cached.write_bytes(good)
    assert consumer.tick()["inputs"] == {"video": digest}


def verify_browser_registration(jobs, upstream, folder, template, approval, graph, results, payload, requests, clock):
    operation = uuid4()
    jobs.admit(str(operation), template)
    assert upstream.tick()["status"] == upstream.tick()["status"] == "SUCCEEDED"
    approval = approval.model_copy(update={"operation_id": operation, "reuse_context": None})
    worker = DispatchWorker(jobs, ComfySubmission(approval, graph, None, lambda: clock[0]))
    intent = worker.claim()
    original = intent["provider_job_id"]
    detail = {
        "id": original, "status": "completed", "workflow": {"prompt": graph},
        "execution_status": {"status_str": "success"},
        "outputs": {"2": {"images": [{"filename": "isolated.mp4", "subfolder": "clip", "type": "output"}]}},
    }
    results["/api/jobs/" + original] = detail
    payload[0] = sample_video(folder, original, "plain.mp4")
    worker.settle(original, Observation(original, "PROVIDER_COMPLETED", json_sha256(detail)))
    local_verifier = partial(register_video, clock=lambda: clock[0])
    with patch("studio.run_video_verification", local_verifier), StudioServer(0, Receipts.open(folder)) as studio:
        service = Thread(target=studio.serve_forever, daemon=True)
        service.start()
        route = f"/api/jobs/{operation}/artifact/{original}"
        try:
            def http_verify(path=route, *, origin=studio.origin, body=b"{}"):
                return urlopen(Request(studio.origin + path + "/verify", data=body,
                                       headers={"Origin": origin, "Content-Type": "application/json"}), timeout=10)

            before = len(requests)
            for arguments, status in (({"origin": "http://127.0.0.1:9999"}, 403),
                                      ({"body": b'{"path":"elsewhere"}'}, 422),
                                      ({"path": route.replace(str(operation), str(uuid4()))}, 404)):
                with pytest.raises(HTTPError) as refused:
                    http_verify(**arguments)
                assert refused.value.code == status
            assert len(requests) == before

            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(studio.origin)
                page.locator("#open-workflow").click()
                item = page.locator("#queue-entries > li").filter(has_text=str(operation))
                item.locator("summary").click()
                expect(item.get_by_role("link", name="播放影片")).to_have_count(0)
                verify = item.get_by_role("button", name="驗證原影片")
                daylight = clock[0]
                clock[0] = datetime(2026, 11, 19, 2, tzinfo=TAIWAN).timestamp()
                try:
                    verify.click()
                    expect(page.get_by_text("夜間暫停影片驗證", exact=False)).to_be_visible()
                    expect(verify).to_be_enabled()
                finally:
                    clock[0] = daylight
                with closing(sqlite3.connect(folder / VIDEO_DIR / ".verification.sqlite3")) as gate:
                    gate.execute("BEGIN IMMEDIATE")
                    verify.click()
                    expect(page.get_by_text("工作室正在驗片", exact=False)).to_be_visible()
                    expect(verify).to_be_enabled()
                assert len(requests) == before

                committed = []

                def lose_reply(intercepted):
                    response = intercepted.fetch()
                    committed.append(response.status)
                    response.dispose()
                    intercepted.abort()

                page.route(studio.origin + route + "/verify", lose_reply)
                verify.click()
                expect(item.get_by_role("link", name="播放影片")).to_have_attribute("href", route)
                assert committed == [200]
                page.unroute(studio.origin + route + "/verify")
                with page.expect_download() as transfer:
                    item.get_by_role("link", name="下載影片").click()
                assert transfer.value.path().read_bytes() == payload[0]

                exact_receipt = jobs.get(str(operation), verify_artifacts=False)
                original_video = exact_receipt["node_attempts"][-1]["artifact"]
                cached = folder / VIDEO_DIR / f"{original_video['sha256']}.mp4"
                cached.write_bytes(b"corrupt cache")
                page.reload()
                page.locator("#open-workflow").click()
                item.locator("summary").click()
                expect(item.get_by_role("link", name="播放影片")).to_have_count(0)
                restore = item.get_by_role("button", name="復原原影片")
                expect(restore).to_be_visible()
                read_start = len(requests)
                with page.expect_response(studio.origin + route + "/verify") as restored:
                    restore.click()
                assert restored.value.json()["reason"] == "RESTORED_VERIFIED_ARTIFACT"
                assert requests[read_start:] == [
                    "/system_stats", f"/api/jobs/{original}", "/view?filename=isolated.mp4&subfolder=clip&type=output",
                ]
                expect(item.get_by_role("link", name="播放影片")).to_have_attribute("href", route)
                with page.expect_download() as restored_transfer:
                    item.get_by_role("link", name="下載影片").click()
                assert restored_transfer.value.path().read_bytes() == payload[0] == cached.read_bytes()
                assert jobs.get(str(operation), verify_artifacts=False) == exact_receipt

            after = len(requests)
            with http_verify() as replay:
                assert json.load(replay)["reason"] == "ALREADY_VERIFIED"
            assert run_video_verification(jobs, str(operation), original)["reason"] == "ALREADY_VERIFIED"
            assert len(requests) == after and requests[before:after].count(
                "/view?filename=isolated.mp4&subfolder=clip&type=output",
            ) == 2
        finally:
            studio.shutdown()
            service.join(5)


def verify_browser_dispatch(jobs, guard, upstream, folder, template, approval, graph, shots, results, requests, posts, clock):
    operation = uuid4()
    jobs.admit(str(operation), template)
    approval = approval.model_copy(update={"operation_id": operation, "reuse_context": None})
    docs = {"approval": approval.model_dump_json().encode(), "graph": json.dumps(graph).encode(), "shot-list": shots}
    command = [sys.executable, "-X", "utf8", "-B", "-m", "comfy_submit", "--register", "--data-dir", str(folder)]
    for name, body in docs.items():
        path = folder / f"browser-{name}.json"
        path.write_bytes(body)
        command.extend(["--" + name, str(path)])
    output = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True, timeout=10)
    assert json.loads(output.stdout)["status"] == "REGISTERED"
    assert register_approval(jobs, approval, graph, shots)["reason"] == "ALREADY_REGISTERED"
    incompatible = approval.model_copy(update={"approval_ref": "different"})
    assert register_approval(jobs, incompatible, graph, shots)["reason"] == "APPROVAL_CONFLICT"
    assert len(posts) == 1
    before = len(requests)
    record = jobs.get(str(operation))
    assert record["dispatch_approved_nodes"] == [str(approval.node_id)]
    assert record["execution_nodes"][str(approval.node_id)]["reasons"] == ["WAITING_FOR_INPUTS"]
    assert "fixture.safetensors" not in json.dumps(record)
    with StudioServer(0, Receipts.open(folder)) as studio:
        studio.gpu_guard = guard
        server = Thread(target=studio.serve_forever, daemon=True)
        server.start()
        route = studio.origin + f"/api/jobs/{operation}/nodes/{approval.node_id}/dispatch"
        try:
            def post(*, origin=studio.origin, data=None, target=route):
                body = {"revision": record["revision"], "attempt": 1} if data is None else data
                with urlopen(Request(target, data=json.dumps(body).encode(), headers={
                    "Origin": origin, "Content-Type": "application/json",
                }), timeout=15) as response:
                    return json.load(response)

            for parameters, status in (({"origin": "http://127.0.0.1:9999"}, 403),
                                       ({"target": route.replace(str(approval.node_id), str(uuid4()))}, 404),
                                       ({"data": {"revision": record["revision"], "attempt": 1, "port": 99}}, 422)):
                with pytest.raises(HTTPError) as denied:
                    post(**parameters)
                assert denied.value.code == status
            with pytest.raises(HTTPError) as waiting:
                post()
            assert json.load(waiting.value)["reason"] == "NODE_NOT_READY_OR_ALREADY_DISPATCHED"
            assert len(requests) == before

            with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(studio.origin)
                page.locator("#open-workflow").click()
                item = page.locator("#queue-entries > li").filter(has_text=str(operation))
                item.locator("summary").click()
                expect(item.get_by_text("缺少可用的上游產物", exact=False).first).to_be_visible()
                expect(item.get_by_role("button", name="送出已核准影片")).to_have_count(0)
                assert upstream.tick()["status"] == upstream.tick()["status"] == "SUCCEEDED"
                record = jobs.get(str(operation))
                assert record["execution_nodes"][str(approval.node_id)]["state"] == "PREFLIGHT_REQUIRED"
                item.locator("summary").click()
                item.locator("summary").click()
                expect(item.get_by_text("已核准，等待執行前檢查", exact=False)).to_be_visible()
                send = item.get_by_role("button", name="送出已核准影片")
                daylight = clock[0]
                clock[0] = datetime(2026, 11, 19, 2, tzinfo=TAIWAN).timestamp()
                try:
                    send.click()
                    expect(page.get_by_text("夜間暫停本機生成", exact=False)).to_be_visible()
                    expect(send).to_be_enabled()
                finally:
                    clock[0] = daylight
                assert len(requests) == before and len(posts) == 1

                responses = []

                def lose_reply(intercepted):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        concurrent = pool.submit(post)
                        response = intercepted.fetch()
                        responses.extend([response.json(), concurrent.result()])
                        response.dispose()
                    intercepted.abort()

                page.route(route, lose_reply)
                send.click()
                expect(item.get_by_text("結果未知", exact=False)).to_be_visible()
                original = posts[-1]["prompt_id"]
                expect(item.get_by_text(original, exact=True)).to_be_visible()
                assert len(posts) == 2 and all(reply["provider_job_id"] == original for reply in responses)
                expect(send).to_have_count(0)

            results["/api/jobs/" + original] = {
                "id": original, "status": "failed", "workflow": {"prompt": graph},
                "execution_status": {"status_str": "error"},
            }
            assert reconcile(jobs, str(operation), original, gpu_guard=guard)["status"] == "FAILED"
            assert jobs.request_retry(str(operation), JobRetry(revision=record["revision"], node_id=approval.node_id,
                                                              provider_job_id=UUID(original)))["status"] == "QUEUED"
            assert post()["provider_job_id"] == original and len(posts) == 2
            claims = []

            def busy_after_other_claim():
                other = ComfySubmission(approval, graph, None, guard.clock)
                claims.append(DispatchWorker(jobs, other, gpu_guard=guard).claim())
                return "PROVIDER_QUEUE_BUSY_OR_UNAVAILABLE"

            with patch.object(ComfySubmission, "preflight", side_effect=busy_after_other_claim):
                retry = post(data={"revision": record["revision"] + 1, "attempt": 2})
            assert retry["provider_job_id"] == claims[0]["provider_job_id"] and retry["attempt"] == 2
            assert len(posts) == 2
        finally:
            studio.shutdown()
            server.join(5)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object lifecycle")
def test_verifier_crash_terminates_decoder_descendants_and_unlocks(tmp_path):
    import _winapi

    fixture = """
import sqlite3
import subprocess
import sys
from time import sleep
from windows_process_job import attach_decoder_job

attach_decoder_job()
connection = sqlite3.connect(sys.argv[1])
connection.execute('BEGIN IMMEDIATE')
child = subprocess.Popen([sys.executable, '-c', 'from time import sleep; sleep(30)'])
print(child.pid, flush=True)
sleep(30)
"""
    gate = tmp_path / "verifier.sqlite3"
    command = [sys.executable, "-X", "utf8", "-B", "-c", fixture, str(gate)]
    with subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as parent:
        handle = None
        try:
            line = parent.stdout.readline().strip()
            assert line.isdecimal(), parent.stderr.read()
            handle = _winapi.OpenProcess(0x00100000, False, int(line))  # SYNCHRONIZE only
            assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
            with closing(sqlite3.connect(gate, timeout=0)) as overlapping, pytest.raises(sqlite3.OperationalError):
                overlapping.execute("BEGIN IMMEDIATE")
            parent.terminate()
            parent.wait(timeout=5)
            assert _winapi.WaitForSingleObject(handle, 5000) == _winapi.WAIT_OBJECT_0
            with closing(sqlite3.connect(gate, timeout=3)) as restarted:
                restarted.execute("BEGIN IMMEDIATE")
        finally:
            if parent.poll() is None:
                parent.terminate()
            if handle is not None:
                _winapi.CloseHandle(handle)


def assert_keyframe_provenance(approval, graph, shots, image):
    episode = read_first_episode()
    slots = episode["plan"]["shots"][10]["references"]
    candidate_id = str(uuid4())
    digest = sha256(image).hexdigest()
    generation = StartImageGeneration(engine="Comfy", evidence="Comfy prompt " + candidate_id, sha256=digest)
    approval = approval.model_copy(update={"start_image_generation": generation})
    bindings = {slot: {"sha256": sha256(slot.encode()).hexdigest(), "operation_id": str(uuid4()),
                       "media_type": "image/png", "generation": {"engine": "Comfy", "evidence": "fixture"}}
                for slot in slots}
    snapshot = {"source": EPISODE_SOURCE, "episode": episode, "reference_bindings": bindings}
    candidate = {"operation_id": candidate_id, "source_sha256": episode["source_sha256"], "slot": "SHOT",
                 "variant": "keyframe", "shot_number": 11,
                 "shot_anchors": [{"slot": slot, "asset_operation_id": bindings[slot]["operation_id"],
                                   "sha256": bindings[slot]["sha256"], "media_type": "image/png"} for slot in slots]}
    with closing(sqlite3.connect(":memory:")) as db:
        def reason():
            return graph_blocker(approval, graph, shots, snapshot=snapshot, db=db)
        assert reason() == "START_IMAGE_GENERATOR_UNVERIFIED"
        db.execute("""CREATE TABLE comfy_reference_candidates_v1 (
                    operation_id TEXT, approval TEXT, status TEXT, evidence_sha256 TEXT, image BLOB, image_sha256 TEXT)""")
        db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?, ?, ?, ?, ?, ?)",
                   (candidate_id, json.dumps(candidate), "READY_FOR_REVIEW", "a" * 64, image, digest))
        assert reason() is None

        db.execute("UPDATE comfy_reference_candidates_v1 SET status='PROVIDER_COMPLETED'")
        assert reason() == "START_IMAGE_GENERATOR_UNVERIFIED"
        db.execute("UPDATE comfy_reference_candidates_v1 SET status='READY_FOR_REVIEW'")
        db.execute("UPDATE comfy_reference_candidates_v1 SET approval=?",
                   (json.dumps({**candidate, "shot_number": 14}),))
        assert reason() == "START_IMAGE_GENERATOR_UNVERIFIED"
        db.execute("UPDATE comfy_reference_candidates_v1 SET approval=?", (json.dumps(candidate),))
        bindings[slots[0]]["operation_id"] = str(uuid4())
        assert reason() == "START_IMAGE_GENERATOR_UNVERIFIED"
        bindings[slots[0]]["operation_id"] = candidate["shot_anchors"][0]["asset_operation_id"]
        db.execute("UPDATE comfy_reference_candidates_v1 SET image=?", (b"corrupt",))
        assert reason() == "START_IMAGE_GENERATOR_UNVERIFIED"


def assert_stage_keyframe_through_cli(jobs, approval, shot, directory, root):
    from comfy_reference import ImageCandidates

    ImageCandidates(GPUResourceGuard(jobs.db_uri))
    image = (root / "production" / "references" / "C01-v1.png").read_bytes()
    digest = sha256(image).hexdigest()
    candidate_id = str(uuid4())
    candidate = {"operation_id": candidate_id, "source_sha256": read_first_episode()["source_sha256"], "slot": "SHOT",
                 "variant": "keyframe", "shot_number": 11,
                 "shot_anchors": [{"slot": slot, "asset_operation_id": binding["operation_id"],
                                   "sha256": binding["sha256"], "media_type": binding["media_type"]}
                                  for slot, binding in shot["reference_assets"].items()]}
    with closing(jobs.connect()) as db, db:
        db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?, ?, ?, ?, ?, ?)",
                   (candidate_id, json.dumps(candidate), "READY_FOR_REVIEW", "b" * 64, image, digest))
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": shot["prompt"]}},
        "2": {"class_type": "LoadImage", "inputs": {"image": "ls4-i2v-" + "b" * 64 + ".png"}},
        "3": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"start_image": ["2", 0], "width": 288, "height": 512, "length": 17, "batch_size": 1}},
        "4": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "latent_image": ["3", 0]}},
        "5": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0]}},
        "6": {"class_type": "CreateVideo", "inputs": {"images": ["5", 0], "fps": 24.0}},
        "7": {"class_type": "SaveVideo", "inputs": {"video": ["6", 0], "format": "mp4", "format.codec": "h264"}},
    }
    template = approval.model_copy(update={"graph_sha256": json_sha256(graph), "output_node_id": "7",
                                          "video_spec": VideoSpec(width=288, height=512, fps=24, frames=17)})
    approval_path, graph_path = directory / "template-approval.json", directory / "template-graph.json"
    approval_path.write_text(template.model_dump_json(), encoding="utf-8")
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    inputs, output = directory / "comfy-input", directory / "bound-keyframe"
    inputs.mkdir()
    command = [sys.executable, "-X", "utf8", "-m", "comfy_submit", "--stage-keyframe", candidate_id,
               "--data-dir", str(directory), "--approval", str(approval_path), "--graph", str(graph_path),
               "--input-dir", str(inputs), "--output-dir", str(output)]
    before = jobs.get(str(approval.operation_id))
    result = subprocess.run(command, cwd=root, capture_output=True, check=True, timeout=15)
    staged = json.loads(result.stdout)
    assert staged["status"] == "KEYFRAME_STAGED" and staged["candidate_operation_id"] == candidate_id
    filename = f"ls4-i2v-{digest}.png"
    assert (inputs / filename).read_bytes() == image
    staged_graph = json.loads((output / "workflow.json").read_text(encoding="utf-8"))
    graph["2"]["inputs"]["image"] = filename
    assert staged_graph == graph
    bound = LocalApproval.model_validate_json((output / "approval.json").read_bytes())
    assert bound.start_image_generation.evidence == "Comfy prompt " + candidate_id
    assert bound.graph_sha256 == json_sha256(staged_graph)
    assert jobs.get(str(approval.operation_id)) == before
