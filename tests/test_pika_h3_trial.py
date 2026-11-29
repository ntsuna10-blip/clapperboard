from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from comfy_reconcile import ComfyReadback, json_sha256
from development import run_pika_h3_trial
from development.local_comfy_trial import write_new
from development.prepare_pika_h3_trial import MODE_INPUTS, api_graph


def test_legacy_h3_probe_pins_provider_float_normalization_only():
    operation = str(uuid4())
    graph = api_graph("fl2va", [f"ls4-pika-{str(index) * 64}.png" for index in (1, 2)], operation)
    assert type(graph["14"]["inputs"]["fps"]) is int
    reader = ComfyReadback({"graph_sha256": json_sha256(graph)}, registered_graph=graph)
    actual = deepcopy(graph)
    actual["14"]["inputs"]["fps"] = 24.0
    assert reader.graph_matches(actual)
    actual["6"]["inputs"]["prompt"] += " altered"
    assert not reader.graph_matches(actual)


@pytest.mark.parametrize("mode", ["ref2va", "fl2va"])
def test_night_window_blocks_pika_dispatch_without_creating_intent(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(run_pika_h3_trial, "DATA", tmp_path)
    monkeypatch.setattr(run_pika_h3_trial, "quiet_hours", lambda *_: True)
    operation = str(uuid4())
    stage = tmp_path / mode
    stage.mkdir()
    refs = [{"slot": slot, "sha256": str(index) * 64, "filename": f"ls4-pika-{str(index) * 64}.png"}
            for index, slot in enumerate(MODE_INPUTS[mode], 1)]
    graph = api_graph(mode, [ref["filename"] for ref in refs], operation)
    plan = {"operation_id": operation, "mode": mode, "references": refs, "width": 288, "height": 512,
            "fps": 24, "native_frames": 124, "graph_sha256": json_sha256(graph)}
    write_new(stage / "plan.json", plan)
    write_new(stage / "graph.json", graph)
    assert run_pika_h3_trial.run(stage) == {"status": "WAITING_FOR_DAYLIGHT", "operation_id": operation}
    assert not (stage / "submit-intent.json").exists()


def test_provider_completion_recovers_from_video_published_before_receipt(tmp_path):
    stage = tmp_path / "shot"
    stage.mkdir()
    delivered = stage / "probe.mp4"
    delivered.write_bytes(b"verified provider original")
    staged = tmp_path / "download.mp4"
    staged.write_bytes(delivered.read_bytes())
    digest = sha256(staged.read_bytes()).hexdigest()
    run_pika_h3_trial.retain_verified_video(staged, delivered, digest, staged.stat().st_size)
    assert delivered.read_bytes() == staged.read_bytes()
    delivered.write_bytes(b"unrelated local material")
    with pytest.raises(ValueError, match="differs from provider output"):
        run_pika_h3_trial.retain_verified_video(staged, delivered, digest, staged.stat().st_size)
    assert delivered.read_bytes() == b"unrelated local material"


def test_existing_intent_reconciles_original_without_submitting_again(tmp_path, monkeypatch):
    trial = run_pika_h3_trial
    monkeypatch.setattr(trial, "DATA", tmp_path)
    monkeypatch.setattr(trial, "quiet_hours", lambda *_: False)
    monkeypatch.setattr(trial, "creation_date", lambda _: "original process")
    stage = tmp_path / "fl2va"
    stage.mkdir()
    operation = str(uuid4())
    refs = [{"slot": slot, "sha256": str(index) * 64, "filename": f"ls4-pika-{str(index) * 64}.png"}
            for index, slot in enumerate(MODE_INPUTS["fl2va"], 1)]
    graph = api_graph("fl2va", [ref["filename"] for ref in refs], operation)
    plan = {"operation_id": operation, "mode": "fl2va", "references": refs, "width": 288, "height": 512,
            "fps": 24, "native_frames": 124, "graph_sha256": json_sha256(graph), "comfyui_version": "0.46.0"}
    write_new(stage / "plan.json", plan)
    write_new(stage / "graph.json", graph)
    write_new(stage / "submit-intent.json", plan)
    session = tmp_path / "LS4-pika-h3-flex-runtime-v1"
    session.mkdir()
    write_new(session / "launch-plan.json", {"port": trial.PORT, "version": "0.46.0", "session": str(session)})
    write_new(session / "process.json", {"port": trial.PORT, "creation_date": "original process", "pid": 101})
    job = {"provider_job_id": operation}
    media = b"stored trial video"
    (stage / "probe.mp4").write_bytes(media)
    from dispatch import Observation

    observation = Observation(operation, "PROVIDER_COMPLETED", json_sha256(job))
    queried = []
    finalized = []
    verified = []

    def lookup(original):
        queried.append(original)
        return observation

    def download(_, query, path):
        assert query == job
        path.write_bytes(media)
        return sha256(media).hexdigest(), len(media)

    # This fake connection has no POST method. Any resubmit attempt fails.
    monkeypatch.setattr(trial, "HTTPConnection", lambda *_args, **_kwargs: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(trial, "ComfyReadback", lambda *_args, **_kwargs: SimpleNamespace(
        lookup=lookup, get=lambda _conn, path: job if path == "/api/jobs/" + operation else None))
    monkeypatch.setattr(trial, "GPUResourceGuard", lambda _: SimpleNamespace(
        resolve_terminal=lambda *args: finalized.append(args)))
    monkeypatch.setattr(trial, "output_query", lambda readback, _: readback)
    monkeypatch.setattr(trial, "download", download)
    monkeypatch.setattr(trial, "verify_file", lambda video, original, _spec: verified.append((video.read_bytes(), original)))

    result = trial.run(stage)
    assert (result["status"], result["operation_id"]) == ("PASS_TECHNICAL", operation)
    assert trial.run(stage) == result
    assert queried == [operation]
    assert finalized == [(operation, operation, "COMPLETED")]
    assert verified == [(media, operation)]


def test_preflight_and_gpu_reservation_commit_on_the_same_database_connection(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from io import BytesIO

    import gpu_guard
    from receipts import Receipts

    trial = run_pika_h3_trial
    operation = str(uuid4())
    story_id = str(uuid4())
    stage = tmp_path / "fl2va"
    stage.mkdir()
    refs = [{"slot": slot, "sha256": str(index) * 64, "asset_operation_id": str(uuid4()),
             "filename": f"ls4-pika-{str(index) * 64}.png"}
            for index, slot in enumerate(MODE_INPUTS["fl2va"], 1)]
    graph = api_graph("fl2va", [ref["filename"] for ref in refs], operation)
    write_new(stage / "plan.json", {"operation_id": operation, "mode": "fl2va", "references": refs,
              "width": 288, "height": 512, "fps": 24, "native_frames": 124, "graph_sha256": json_sha256(graph),
              "comfyui_version": "0.46.0", "story_operation_id": story_id, "story_sha256": "a" * 64})
    write_new(stage / "graph.json", graph)
    session = tmp_path / "LS4-pika-h3-flex-runtime-v1"
    session.mkdir()
    write_new(session / "launch-plan.json", {"port": trial.PORT, "version": "0.46.0", "session": str(session)})
    write_new(session / "process.json", {"port": trial.PORT, "creation_date": "isolated", "pid": 42})
    refs_by_slot = {ref["slot"]: ref for ref in refs}
    guard = gpu_guard.GPUResourceGuard(Receipts.open(tmp_path).db_uri,
                                       meter=lambda: gpu_guard.GPUReading(12288, 12288))

    def source(db, original):
        assert original == story_id
        assert db.execute("SELECT count(*) FROM gpu_operations_v1").fetchone() == (0,)
        return {"story_sha256": "a" * 64}, {}

    def asset(db, source, slot):
        ref = refs_by_slot[slot]
        return {"operation_id": ref["asset_operation_id"], "asset": {"sha256": ref["sha256"]}}, b"fixture"

    response = BytesIO(b'{"error":"isolated rejection","node_errors":{}}')
    response.status = 400
    posted = []

    def submit(method, path, body, headers):
        assert (method, path) == ("POST", "/prompt")
        assert guard.active()["provider_job_id"] == operation
        assert (stage / "submit-intent.json").exists()
        posted.append(operation)

    monkeypatch.setattr(trial, "DATA", tmp_path)
    monkeypatch.setattr(trial, "quiet_hours", lambda *_: False)
    monkeypatch.setattr(gpu_guard, "quiet_hours", lambda *_: False)
    monkeypatch.setattr(trial, "creation_date", lambda _: "isolated")
    monkeypatch.setattr(trial, "free_ram", lambda: trial.MIN_RAM_BYTES)
    monkeypatch.setattr(trial, "verify_ready", lambda *_: "READY")
    monkeypatch.setattr(trial, "check_native_graph", lambda *_: None)
    monkeypatch.setattr(trial.ComfyReadback, "get", lambda *_: {})
    monkeypatch.setattr(trial, "read_source", source)
    monkeypatch.setattr(trial, "current_asset", asset)
    monkeypatch.setattr(trial, "hold_inputs", lambda *_: None)
    monkeypatch.setattr(trial, "GPUResourceGuard", lambda _: guard)
    monkeypatch.setattr(trial, "HTTPConnection", lambda *_args, **_kwargs: SimpleNamespace(
        close=lambda: None, request=submit, getresponse=lambda: nullcontext(response)))
    result = trial.run(stage)
    assert result["status"] == "REJECTED"
    assert trial.run(stage) == result
    assert posted == [operation]
    assert guard.active() is None

