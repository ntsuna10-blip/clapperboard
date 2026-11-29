from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from gpu_guard import GPUReading, GPUResourceGuard, TAIWAN
from receipts import Receipts


class TestGPUResourceGuard(unittest.TestCase):
    def test_one_cpu_inspection_can_run_at_night_while_gpu_dispatch_waits(self):
        with (tempfile.TemporaryDirectory(prefix="ls4-cpu-night-") as directory,
              patch("gpu_guard.QUIET_HOURS_POLICY", Path(directory) / "policy.json"),
              patch("windows_process_job.attach_decoder_job")):
            night = datetime(2026, 11, 21, 2, 0, tzinfo=TAIWAN).timestamp()
            guard = GPUResourceGuard(Receipts.open(Path(directory)).db_uri, lambda: GPUReading(12227, 11000), lambda: night)
            operation = str(uuid4())
            self.assertEqual(guard.admit_local_review(operation, low_load_cpu=True), "CLAIMED")
            self.assertTrue(guard.resolve_terminal(operation, operation, "COMPLETED"))
            self.assertEqual(guard.admit(str(uuid4()), str(uuid4()), 9000, 10), "QUIET_HOURS")
            with self.assertRaises(ValueError):
                guard.admit_local_review(str(uuid4()), requested_mib=9000, low_load_cpu=True)

    def test_quiet_hours_block_heavy_work_without_waking_gpu_meter(self):
        with (tempfile.TemporaryDirectory(prefix="ls4-gpu-night-") as directory,
              patch("gpu_guard.QUIET_HOURS_POLICY", Path(directory) / "policy.json", create=True)):
            clock = [datetime(2026, 11, 18, 21, 59, 50, tzinfo=TAIWAN).timestamp()]
            readings = []

            def meter():
                readings.append(True)
                return GPUReading(12227, 11000)

            guard = GPUResourceGuard(Receipts.open(Path(directory)).db_uri, meter, lambda: clock[0])
            pair = (str(uuid4()), str(uuid4()))
            self.assertEqual(guard.admit(*pair, 8000, 10), "QUIET_HOURS")
            clock[0] = datetime(2026, 11, 18, 22, 0, tzinfo=TAIWAN).timestamp()
            self.assertTrue(guard.status()["quiet_hours"])
            self.assertEqual(guard.admit(*pair, 8000, 10), "QUIET_HOURS")
            clock[0] = datetime(2026, 11, 19, 7, 59, 59, tzinfo=TAIWAN).timestamp()
            self.assertEqual(guard.admit(*pair, 8000, 10), "QUIET_HOURS")
            self.assertEqual(readings, [])
            clock[0] += 1
            self.assertEqual(guard.admit(*pair, 8000, 10), "CLAIMED")

    def test_persisted_pause_updates_live_guard_without_bypassing_resources(self):
        with (tempfile.TemporaryDirectory(prefix="ls4-gpu-policy-") as directory,
              patch("gpu_guard.QUIET_HOURS_POLICY", Path(directory) / "policy.json", create=True)):
            path = Path(directory) / "policy.json"
            night = datetime(2026, 11, 19, 23, 0, tzinfo=TAIWAN).timestamp()
            guard = GPUResourceGuard(Receipts.open(Path(directory)).db_uri, lambda: GPUReading(12227, 11000), lambda: night)
            self.assertEqual(guard.admit(str(uuid4()), str(uuid4()), 8000, 10), "QUIET_HOURS")
            path.write_text('{"version":1,"enforced":false}', encoding="utf-8")
            self.assertFalse(guard.status()["quiet_hours"])
            self.assertFalse(guard.status()["quiet_hours_enforced"])
            self.assertEqual(guard.admit(str(uuid4()), str(uuid4()), 10000, 10), "VRAM_LIMIT")
            operation, provider = str(uuid4()), str(uuid4())
            self.assertEqual(guard.admit(operation, provider, 8000, 10), "CLAIMED")
            self.assertEqual(guard.admit(str(uuid4()), str(uuid4()), 8000, 10), "GPU_BUSY")
            path.write_text('{"version":1,"enforced":true}', encoding="utf-8")
            self.assertTrue(guard.status()["quiet_hours"])
            self.assertTrue(guard.resolve_terminal(operation, provider, "COMPLETED"))
            path.write_text("{invalid", encoding="utf-8")
            self.assertTrue(guard.status()["quiet_hours"])
            path.write_text('{"version":1,"enforced":false}' + " " * 1024 + "invalid", encoding="utf-8")
            self.assertTrue(guard.status()["quiet_hours"])

    def test_reservation_serializes_and_timeout_requires_terminal_evidence(self):
        with tempfile.TemporaryDirectory(prefix="ls4-gpu-") as directory:
            db_uri = Receipts.open(Path(directory)).db_uri
            now = [100.0]
            reading = [GPUReading(12227, 11000)]
            guard = GPUResourceGuard(db_uri, lambda: reading[0], lambda: now[0])
            other = GPUResourceGuard(db_uri, lambda: reading[0], lambda: now[0])
            first_id, second_id = str(uuid4()), str(uuid4())
            providers = {key: str(uuid4()) for key in (first_id, second_id)}
            barrier = Barrier(2)

            def enter(controller, operation_id):
                barrier.wait(timeout=5)
                return controller.admit(operation_id, providers[operation_id], 8000, 10)

            with ThreadPoolExecutor(2) as workers:
                first = workers.submit(enter, guard, first_id)
                second = workers.submit(enter, other, second_id)
                self.assertCountEqual([first.result(), second.result()], ["CLAIMED", "GPU_BUSY"])
                active_id = first_id if first.result() == "CLAIMED" else second_id
                next_id = second_id if active_id == first_id else first_id
            now[0] += 11
            self.assertEqual(other.active(), {"operation_id": active_id, "provider_job_id": providers[active_id], "state": "UNKNOWN"})
            self.assertEqual(other.admit(next_id, providers[next_id], 8000, 10), "GPU_BUSY")
            self.assertEqual(guard.admit(active_id, providers[active_id], 8000, 10), "RECONCILE_ORIGINAL")
            self.assertFalse(other.resolve_terminal(next_id, providers[next_id], "FAILED"))
            with self.assertRaises(ValueError):
                guard.resolve_terminal(active_id, providers[active_id], "UNKNOWN")
            self.assertFalse(other.resolve_terminal(active_id, providers[next_id], "FAILED"))
            self.assertTrue(other.resolve_terminal(active_id, providers[active_id], "FAILED"))
            self.assertEqual(guard.admit(active_id, providers[active_id], 8000, 10), "RECONCILE_ORIGINAL")

            reading[0] = None
            self.assertEqual(guard.admit(next_id, providers[next_id], 8000, 10), "GPU_UNKNOWN")
            reading[0] = GPUReading(12227, 8900)
            self.assertEqual(guard.admit(next_id, providers[next_id], 8000, 10), "VRAM_LIMIT")
            reading[0] = GPUReading(12227, 9050)
            self.assertEqual(guard.admit(next_id, providers[next_id], 8000, 10), "CLAIMED")
