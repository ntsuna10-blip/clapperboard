from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from threading import Barrier
from uuid import uuid4

from gpu_guard import GPUReading, GPUResourceGuard, TAIWAN
from host_admission import HostAdmission
from receipts import Receipts


def test_cross_root_claim_survives_restart_and_requires_terminal_receipt(tmp_path):
    now = [datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()]
    path = tmp_path / "host.sqlite3"

    def utc():
        return now[0]

    host = HostAdmission(path, pressure=lambda: None)
    roots = [tmp_path / name for name in ("first", "second")]
    uris = [Receipts.open(root).db_uri for root in roots]
    guards = [GPUResourceGuard(uri, lambda: GPUReading(12227, 11000), utc, host=host)
              for uri in uris]
    operations = [str(uuid4()), str(uuid4())]
    barrier = Barrier(2)

    def claim(index):
        barrier.wait(5)
        return guards[index].admit(operations[index], operations[index], 1 + 8000 * index, 20)

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(claim, range(2)))
    assert sorted(outcomes) == ["CLAIMED", "HOST_BUSY"]
    running = outcomes.index("CLAIMED")
    waiting = 1 - running
    now[0] += 21
    restarted = HostAdmission(path, pressure=lambda: None)
    new_guard = GPUResourceGuard(uris[waiting], lambda: GPUReading(12227, 11000), utc,
                                 host=restarted)
    assert new_guard.admit(operations[waiting], operations[waiting], 8000, 20) == "HOST_BUSY"
    assert restarted.status()["active"]["operation_id"] == operations[running]
    assert guards[running].resolve_terminal(operations[running], operations[running], "COMPLETED")
    assert new_guard.admit(operations[waiting], operations[waiting], 8000, 20) == "CLAIMED"

def test_prompt_authorization_is_one_attempt_and_denies_unreserved(tmp_path):
    now = datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()
    path = tmp_path / "host.sqlite3"
    host = HostAdmission(path, pressure=lambda: None)
    uri = Receipts.open(tmp_path / "work").db_uri
    guard = GPUResourceGuard(uri, lambda: GPUReading(12227, 11000), lambda: now, host=host)
    operation = str(uuid4())
    assert not host.consume_prompt(operation)
    assert guard.admit(operation, operation, 8000, 60) == "CLAIMED"
    assert not host.consume_prompt(str(uuid4()))
    assert host.consume_prompt(operation)
    assert not HostAdmission(path).consume_prompt(operation)
    host.pause(True)
    assert guard.resolve_terminal(operation, operation, "FAILED")
    assert guard.admit(str(uuid4()), str(uuid4()), 8000, 60) == "HOST_PAUSED"



def test_rolled_back_intent_releases_but_consumed_prompt_stays_unknown(tmp_path):
    now = datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()
    host = HostAdmission(tmp_path / "host.sqlite3", pressure=lambda: None)
    first, second = (GPUResourceGuard(Receipts.open(tmp_path / name).db_uri,
                 lambda: GPUReading(12227, 11000), lambda: now, host=host)
                 for name in ("first", "second"))
    cpu, video, next_job = (str(uuid4()) for _ in range(3))
    with closing(first.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        assert first.reserve(db, cpu, cpu, 1, 60, cpu_only=True) == "CLAIMED"
        assert host.status()["active"]["kind"] == "cpu"
        assert second.admit(video, video, 8000, 60) == "HOST_BUSY"
        db.rollback()
    assert second.admit(video, video, 8000, 60) == "CLAIMED"
    assert host.consume_prompt(video)
    with closing(second.connect()) as db, db:
        db.execute("DELETE FROM gpu_operations_v1 WHERE operation_id=?", (video,))
    assert first.admit(next_job, next_job, 8000, 60) == "HOST_BUSY"
    assert host.status()["active"]["state"] == "UNKNOWN"


def test_pressure_failure_leaves_receipt_unclaimed(tmp_path):
    now = datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()
    host = HostAdmission(tmp_path / "host.sqlite3", pressure=lambda: "HOST_TELEMETRY_UNAVAILABLE")
    guard = GPUResourceGuard(Receipts.open(tmp_path / "job").db_uri,
                             lambda: GPUReading(12227, 11000), lambda: now, host=host)
    operation = str(uuid4())
    assert guard.admit(operation, operation, 8000, 60) == "HOST_TELEMETRY_UNAVAILABLE"
    assert guard.active() is None
    assert host.status()["active"] is None



def test_provider_drain_waits_for_verified_output(tmp_path):
    now = datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()
    host = HostAdmission(tmp_path / "host.sqlite3", pressure=lambda: None)
    guard = GPUResourceGuard(Receipts.open(tmp_path / "job").db_uri,
                             lambda: GPUReading(12227, 11000), lambda: now, host=host)
    operation = str(uuid4())
    assert guard.admit(operation, operation, 8000, 60) == "CLAIMED"
    assert host.consume_prompt(operation)
    with closing(guard.connect()) as db, db:
        db.execute("CREATE TABLE node_dispatch_v1(provider_job_id TEXT PRIMARY KEY,status TEXT)")
        db.execute("INSERT INTO node_dispatch_v1 VALUES (?, 'PROVIDER_COMPLETED')", (operation,))
    assert guard.resolve_terminal(operation, operation, "COMPLETED")
    assert not host.can_drain()
    with closing(guard.connect()) as db, db:
        db.execute("UPDATE node_dispatch_v1 SET status='SUCCEEDED' WHERE provider_job_id=?", (operation,))
    assert host.can_drain()
    assert host.can_drain()
    assert not host.consume_prompt(operation)



def test_comfy_startup_uses_same_slot_and_defers_when_paused(tmp_path, monkeypatch):
    import pytest

    from development import local_comfy_trial

    now = datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()
    host = HostAdmission(tmp_path / "host.sqlite3", pressure=lambda: None)
    uri = Receipts.open(tmp_path / "peer").db_uri

    def guard(db_uri, **options):
        return GPUResourceGuard(db_uri, lambda: GPUReading(12227, 11000), lambda: now, **options)

    other = guard(uri, host=host)
    monkeypatch.setattr(local_comfy_trial, "configured_host", lambda: host)
    monkeypatch.setattr(local_comfy_trial, "GPUResourceGuard", guard)
    host.pause(True)
    with pytest.raises(local_comfy_trial.ProviderStartupWaiting, match="HOST_PAUSED"):
        with local_comfy_trial.provider_startup():
            pytest.fail("A paused scheduler cannot start ComfyUI")
    host.pause(False)
    operation = str(uuid4())
    with local_comfy_trial.provider_startup() as startup:
        assert other.admit(operation, operation, 8000, 60) == "HOST_BUSY"
        startup.update(spawned=True, terminal="COMPLETED")
    assert other.admit(operation, operation, 8000, 60) == "CLAIMED"
