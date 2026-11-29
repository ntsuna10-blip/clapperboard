from contextlib import closing
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

from vision_batches import VisionBatch, VisionBatches, read_batch


def spec():
    return VisionBatch.model_validate({
        "operation_id": uuid4(),
        "items": [{"image_operation_id": uuid4(), "check": "Is a wooden top visible?"}],
    })


def test_running_batch_survives_timeout_until_real_worker_exits(tmp_path, monkeypatch):
    (tmp_path / "receipts.sqlite3").touch()
    store = VisionBatches(tmp_path)
    monkeypatch.setattr(VisionBatches, "run_worker", lambda *_: None)
    original, pending = spec(), spec()
    original_id = str(original.operation_id)
    assert store.submit(original, foreground=True)["status"] == "QUEUED"
    ready = tmp_path / "worker-pid"
    script = """
import os
from pathlib import Path
import sys
from time import sleep
import vision_batches

def hold_worker(*args, **options):
    path = Path(sys.argv[2])
    preparing = path.with_suffix(".pending")
    preparing.write_text(str(os.getpid()), encoding="ascii")
    preparing.replace(path)
    sleep(60)
    raise AssertionError("Fixture worker was not stopped")

vision_batches.review = hold_worker
vision_batches.VisionBatches(Path(sys.argv[1])).execute(sys.argv[3])
"""
    worker = subprocess.Popen([sys.executable, "-X", "utf8", "-B", "-c", script,
                               str(tmp_path), str(ready), original_id],
                              cwd=Path(__file__).resolve().parents[1])
    try:
        deadline = monotonic() + 15
        while not ready.exists() and worker.poll() is None and monotonic() < deadline:
            sleep(0.05)
        assert ready.exists()
        with closing(store.connect()) as db, db:
            db.execute("UPDATE vision_batches_v1 SET expires_at=0 WHERE operation_id=?", (original_id,))
        reopened = VisionBatches(tmp_path)
        assert read_batch(tmp_path, original_id)["status"] == "PENDING_RECONCILIATION"
        assert reopened.submit(pending, foreground=True)["status"] == "BUSY"
    finally:
        if worker.poll() is None:
            if ready.exists():
                os.kill(int(ready.read_text(encoding="ascii")), signal.SIGTERM)
            else:
                worker.kill()
            worker.wait(timeout=10)

    interrupted = {"operation_id": original_id, "status": "INTERRUPTED"}
    stop = Event()
    reconcile = Thread(target=reopened.run_reconciliation, args=(stop, 0.05))
    reconcile.start()
    try:
        deadline = monotonic() + 5
        while read_batch(tmp_path, original_id) != interrupted and monotonic() < deadline:
            sleep(0.05)
        assert read_batch(tmp_path, original_id) == interrupted
    finally:
        stop.set()
        reconcile.join(timeout=5)
    assert reopened.submit(original, foreground=True) == interrupted
    assert reopened.submit(pending, foreground=True)["status"] == "QUEUED"


def test_recovery_leaves_untracked_legacy_batch_undecided(tmp_path):
    (tmp_path / "receipts.sqlite3").touch()
    store = VisionBatches(tmp_path)
    legacy = spec()
    operation = str(legacy.operation_id)
    with closing(store.connect()) as db, db:
        db.execute("INSERT INTO vision_batches_v1 VALUES (?, ?, 'RUNNING', 0, NULL)",
                   (operation, legacy.model_dump_json()))
    store.reconcile_abandoned()
    assert read_batch(tmp_path, operation)["status"] == "PENDING_RECONCILIATION"


def test_queued_before_launch_is_reconciled_only_after_expiry(tmp_path, monkeypatch):
    (tmp_path / "receipts.sqlite3").touch()
    store = VisionBatches(tmp_path)
    monkeypatch.setattr(VisionBatches, "run_worker", lambda *_: None)
    queued, following = spec(), spec()
    operation = str(queued.operation_id)
    assert store.submit(queued, foreground=True)["status"] == "QUEUED"
    restarted = VisionBatches(tmp_path)
    assert restarted.submit(following, foreground=True)["status"] == "BUSY"
    with closing(store.connect()) as db, db:
        db.execute("UPDATE vision_batches_v1 SET expires_at=0 WHERE operation_id=?", (operation,))
    assert restarted.submit(following, foreground=True)["status"] == "QUEUED"
    assert read_batch(tmp_path, operation)["status"] == "INTERRUPTED"


def test_media_lock_and_queued_studio_batch_block_each_other(tmp_path, monkeypatch):
    from local_media_review import ReviewPlan, run_review

    (tmp_path / "receipts.sqlite3").touch()
    store = VisionBatches(tmp_path)
    monkeypatch.setattr(VisionBatches, "run_worker", lambda *_: None)
    image = spec()
    operation = str(image.operation_id)
    media = ReviewPlan.model_validate({
        "source": {"kind": "bundle", "bundle_sha256": "a" * 64},
        "checks": [{"check": "Visible?"}],
    })
    batch = tmp_path / "offline.json"
    batch.write_text(json.dumps([item.model_dump(mode="json") for item in image.items]), encoding="utf-8")
    offline_log = tmp_path / "offline.log"

    def check_offline_contended():
        result = subprocess.run([
            sys.executable, "-X", "utf8", "-B", "-m", "local_vision_review", "--data-dir", str(tmp_path),
            "--batch", str(batch), "--log", str(offline_log),
        ], capture_output=True, timeout=10)
        assert result.returncode == 2
        assert json.loads(result.stdout) == {"status": "REVIEW_BUSY"}
        assert not offline_log.exists()

    with store.worker_lock() as acquired:
        assert acquired
        assert store.submit(image, foreground=True) == {"operation_id": operation, "status": "BUSY"}
        assert read_batch(tmp_path, operation)["status"] == "UNKNOWN"
        check_offline_contended()
    assert store.submit(image, foreground=True)["status"] == "QUEUED"
    check_offline_contended()
    log = tmp_path / "media.log"
    assert run_review(tmp_path, media, log) == {"status": "REVIEW_BUSY"}
    assert not log.exists()
    assert read_batch(tmp_path, operation)["status"] == "QUEUED"
