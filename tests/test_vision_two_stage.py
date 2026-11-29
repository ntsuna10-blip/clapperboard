from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

import pytest
import vision_batches

from gpu_guard import GPUReading, GPUResourceGuard
from local_vision_review import ModelExitUnknown
from studio import Receipts, StudioServer
from vision_batches import VisionBatch, VisionBatches, read_batch
import vision_two_stage as models


@pytest.mark.parametrize(
    "first,second,expect,manual,cpu,waiting,final",
    [
        ("no", None, "no", False, False, False, "NO_FLAG"),
        ("no", "no", "yes", False, False, True, "CONFIRMED_ISSUE"),
        ("unclear", "yes", "yes", False, False, True, "REVIEW_REQUIRED"),
        ("yes", "yes", "yes", True, False, True, "NO_FLAG"),
        ("yes", "no", "yes", True, True, True, "REVIEW_REQUIRED"),
        ("no", None, "yes", False, False, True, "REVIEW_REQUIRED"),
    ],
)
def test_studio_refinement_and_replay(tmp_path, monkeypatch, first, second, expect, manual, cpu, waiting, final):
    from playwright.sync_api import sync_playwright

    image = str(uuid4())
    fixture = {"status": "VERIFIED", "image_operation_id": image, "png_sha256": "a" * 64}
    monkeypatch.setattr(models, "read_image_for_use", lambda *_: (fixture.copy(), b"same fixture"))
    attempts = []

    def predict(runtime, log, alias, inputs, *, cpu):
        assert inputs == [(b"same fixture", "Is the spindle visible?")]
        attempts.append((alias, cpu))
        return [{"answer": first if alias == models.GEMMA else second}], {"fingerprint": alias}

    def run_inline(store, oid, *, refine=False):
        with store.worker_lock() as acquired:
            assert acquired
            if refine:
                store.refine_claimed_batch(oid)
            else:
                store.review_claimed_batch(oid)

    monkeypatch.setattr(models, "predict", predict)
    monkeypatch.setattr(models, "comfy_available", lambda: True)
    monkeypatch.setattr(VisionBatches, "run_worker", run_inline)
    monkeypatch.setattr("gpu_guard.quiet_hours_enforced", lambda: False)
    monkeypatch.setattr("vision_batches.GPUResourceGuard",
                        lambda uri: GPUResourceGuard(uri, meter=lambda: GPUReading(12227, 11000)))
    with StudioServer(0, Receipts.open(tmp_path)) as server, sync_playwright() as tools:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        browser = tools.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page()
            page.set_default_timeout(8000)
            page.route("**/api/production/first-episode/comfy-references", lambda route: route.fulfill(json={
                "candidates": [{"operation_id": image, "status": "READY_FOR_REVIEW", "shot_number": 5}],
            }))
            page.goto(server.origin)
            page.locator("#open-episode").click()
            page.locator("#episode-vision-panel > summary").click()
            if not cpu and waiting:
                guard = GPUResourceGuard(server.receipts.db_uri, meter=lambda: GPUReading(12227, 11000))
                busy = str(uuid4())
                assert guard.admit(busy, busy, 500, 100) == "CLAIMED"
            page.locator("#episode-vision-candidates input").check()
            page.locator("#episode-vision-check").fill("Is the spindle visible?")
            page.locator("#episode-vision-expect").select_option(expect)
            page.locator("#episode-vision-refinement").select_option("cpu" if cpu else "manual" if manual else "auto")
            with page.expect_response(lambda response: response.request.method == "POST"
                                      and response.url.endswith("/api/vision-batches")) as response:
                page.locator("#episode-vision-batch button[type=submit]").click()
            posted = response.value.request.post_data_json
            operation = posted["operation_id"]
            path = f"{server.origin}/api/vision-batches"
            receipt_url = f"{path}/{operation}"
            deadline = monotonic() + 8
            expected_status = "WAITING_REFINEMENT" if waiting else "REVIEW_READY"
            while page.request.get(receipt_url).json()["status"] != expected_status:
                assert monotonic() < deadline
                sleep(0.05)
            if waiting:
                reopened = VisionBatches(tmp_path)
                assert reopened.pending_refinement() == (operation if cpu else None)
                if not cpu:
                    assert guard.resolve_terminal(busy, busy, "COMPLETED")
                stop = Event()
                reconciler = Thread(target=reopened.run_reconciliation, args=(stop, 0.05), daemon=True)
                reconciler.start()
                try:
                    deadline = monotonic() + 8
                    while page.request.get(receipt_url).json()["status"] != "REVIEW_READY":
                        assert monotonic() < deadline
                        sleep(0.05)
                finally:
                    stop.set()
                    reconciler.join(5)
            receipt = page.request.get(receipt_url).json()
            assert receipt["review"]["disposition"] == final
            row = receipt["review"]["items"][0]
            assert row["vision"]["answer"] == first
            if waiting:
                assert row["refinement"]["answer"] == second
            retry = page.request.post(path, data=posted, headers={"Origin": server.origin})
            assert retry.json() == receipt
            conflict = page.request.post(path, data={**posted, "manual": not manual, "cpu": False},
                                         headers={"Origin": server.origin})
            assert conflict.status == 409
            assert attempts == [(models.GEMMA, True)] + ([(models.QWEN, cpu)] if waiting else [])
            assert server.gpu_guard.active() is None
            page.locator("#episode-vision-refresh").click()
            from playwright.sync_api import expect as browser_expect

            browser_expect(page.locator("#episode-vision-items")).to_contain_text("Gemma 初驗")
            if waiting:
                browser_expect(page.locator("#episode-vision-items")).to_contain_text("Qwen 精查")
        finally:
            browser.close()
            server.shutdown()
            worker.join(5)


def test_expired_refinement_retains_initial_review_and_original_id(tmp_path, monkeypatch):
    from contextlib import closing
    import json

    (tmp_path / "receipts.sqlite3").touch()
    store = VisionBatches(tmp_path)
    spec = VisionBatch.model_validate({"operation_id": str(uuid4()), "policy": "two_stage", "cpu": True,
                                      "manual": True, "items": [{"image_operation_id": str(uuid4()), "check": "Visible?"}]})
    operation = str(spec.operation_id)
    initial = {"model": models.GEMMA, "items": [], "disposition": "WAITING_REFINEMENT"}
    with closing(store.connect()) as db, db:
        db.execute("INSERT INTO vision_batches_v1 VALUES (?, ?, 'WAITING_REFINEMENT', 0, ?)",
                   (operation, spec.model_dump_json(), json.dumps(initial)))
    def late_result(*args, **kwargs):
        with closing(store.connect()) as db, db:
            db.execute("UPDATE vision_batches_v1 SET expires_at=0 WHERE operation_id=?", (operation,))
        assert read_batch(tmp_path, operation)["status"] == "PENDING_RECONCILIATION"
        return {**initial, "disposition": "CONFIRMED_ISSUE"}
    monkeypatch.setattr(models, "prepare", lambda *_: [])
    monkeypatch.setattr(models, "refine", late_result)
    store.refine_claimed_batch(operation)
    expected = {"operation_id": operation, "status": "INTERRUPTED", "review": initial}
    assert read_batch(tmp_path, operation) == expected
    assert VisionBatches(tmp_path).submit(spec, foreground=True) == expected


def test_interrupted_refinement_holds_original_lease_until_model_exit(tmp_path, monkeypatch):
    from contextlib import closing

    (tmp_path / "receipts.sqlite3").touch()
    store = VisionBatches(tmp_path)
    spec = VisionBatch.model_validate({"operation_id": str(uuid4()), "policy": "two_stage", "manual": True,
                                     "items": [{"image_operation_id": str(uuid4()), "check": "Visible?"}]})
    operation = str(spec.operation_id)
    monkeypatch.setattr("gpu_guard.quiet_hours_enforced", lambda: False)
    monkeypatch.setattr(models, "comfy_available", lambda: True)
    monkeypatch.setattr(models, "prepare", lambda *_: [])
    monkeypatch.setattr(models, "initial", lambda *args, **kwargs: {
        "model": models.GEMMA, "items": [], "disposition": "WAITING_REFINEMENT",
    })
    run_worker = VisionBatches.run_worker
    monkeypatch.setattr(VisionBatches, "run_worker", lambda *_: None)
    guard = GPUResourceGuard(store.db_uri, meter=lambda: GPUReading(12227, 11000))

    class FixtureGuard(GPUResourceGuard):
        def __init__(self, uri):
            super().__init__(uri, meter=lambda: GPUReading(12227, 11000))

    monkeypatch.setattr("vision_batches.GPUResourceGuard", FixtureGuard)
    assert store.submit(spec, foreground=True)["status"] == "QUEUED"
    store.review_claimed_batch(operation)
    assert read_batch(tmp_path, operation)["status"] == "WAITING_REFINEMENT"

    def crash(*args, **kwargs):
        raise ModelExitUnknown("interrupted test model")

    monkeypatch.setattr(models, "refine", crash)
    with pytest.raises(ModelExitUnknown):
        with store.worker_lock() as acquired:
            assert acquired
            store.refine_claimed_batch(operation)
    assert guard.active()["operation_id"] == operation
    monkeypatch.setattr(models, "gpu_model_has_exited", lambda _: False)
    monkeypatch.setattr(vision_batches.subprocess, "run", lambda *args, **kwargs: None)
    run_worker(store, operation, refine=True)
    store.reconcile_abandoned()
    assert read_batch(tmp_path, operation)["status"] == "INTERRUPTED"
    assert guard.active()["operation_id"] == operation
    monkeypatch.setattr(models, "gpu_model_has_exited", lambda exact: exact == operation)
    store.reconcile_abandoned()
    assert guard.active() is None
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM vision_refinement_leases_v1").fetchone() == (0,)
    assert store.submit(spec, foreground=True)["status"] == "INTERRUPTED"


@pytest.mark.parametrize("command,expected", [
    (None, False),
    ("llama-server.exe --alias other-model", True),
    ('llama-server.exe --alias "Qwen3.8-27B-Q4_K_M-fixture-qwen" --port 11234', False),
])
def test_refinement_exit_requires_complete_process_inventory(monkeypatch, command, expected):
    import json

    monkeypatch.setattr(models.subprocess, "check_output",
                        lambda *args, **kwargs: json.dumps([{"ProcessId": 1, "CommandLine": command}]))
    assert models.gpu_model_has_exited("fixture") is expected


def test_installed_cuda_profile_matches_local_dlls():
    from pathlib import Path
    from local_vision_review import digest_json, sha256_path

    runtime = Path(__file__).resolve().parents[1] / ".runtime" / "ls4-vision"
    binary, _, _, _, hashes, key, *_ = models.profile(runtime, models.QWEN, cpu=False)
    if not binary.is_file():
        pytest.skip("Installed CUDA runtime is needed for this fingerprint check")
    assert digest_json({path.name: sha256_path(path) for path in binary.parent.glob("*.dll")}) == hashes[key]


def test_wait_for_initial_resources_under_original_operation(tmp_path, monkeypatch):
    from local_vision_review import ModelAdmissionDeferred

    store = VisionBatches(Receipts.open(tmp_path).data_dir)
    operation = str(uuid4())
    item = {"image_operation_id": str(uuid4()), "check": "Is the prop visible?", "expect": "yes"}
    batch = VisionBatch.model_validate({"operation_id": operation, "policy": "two_stage", "items": [item]})
    clock = [1000.0]
    monkeypatch.setattr(vision_batches, "time", lambda: clock[0])
    monkeypatch.setattr(vision_batches, "quiet_hours", lambda *_: False)
    monkeypatch.setattr(VisionBatches, "run_worker", lambda *_: None)
    monkeypatch.setattr(models, "prepare", lambda *_: [])

    def denied(*_args, **_kwargs):
        raise ModelAdmissionDeferred("GPU_BUSY")

    monkeypatch.setattr(models, "initial", denied)
    assert store.submit(batch, foreground=True)["status"] == "QUEUED"
    store.review_claimed_batch(operation)
    assert read_batch(tmp_path, operation)["status"] == "WAITING_INITIAL"
    assert store.pending_initial() is None
    clock[0] += 31
    assert store.pending_initial() == operation
    monkeypatch.setattr(models, "initial", lambda *_, **__: {"disposition": "NO_FLAG"})
    store.review_claimed_batch(operation)
    assert store.submit(batch, foreground=True)["status"] == "REVIEW_READY"
