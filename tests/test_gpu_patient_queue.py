import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from clapperboard import gpu


class PatientQueueTest(unittest.TestCase):
    def run_admit(self, states, timeout):
        """Feed admit() a sequence of reservation states: 'busy' or 'free'."""
        sequence = iter(states)

        @contextmanager
        def reservation(path, engine, requester_pid):
            state = next(sequence, "free")
            yield (None, {"engine": "blender", "pid": 1, "process_name": "x.exe", "acquired_at": "t", "state": "held"}) if state == "busy" else ({"pid": 2}, None)

        sample = {"vram_free_mib": 99999, "ram_free_mib": 99999}
        stopped = threading.Event()
        with patch.object(gpu, "_reservation", reservation), patch.object(gpu, "memory_sample", return_value=sample), \
                patch.object(gpu, "DEFAULT_WAIT", 0.2), patch.object(stopped, "wait", lambda s: None), \
                patch.object(gpu.time, "monotonic", side_effect=(i * 0.1 for i in range(10_000))):
            with gpu.admit("guard", "tela", (1, 1), timeout, stopped) as admitted:
                return admitted

    def test_patient_waits_behind_a_live_holder_past_the_budget(self):
        waited, _ = self.run_admit(["busy"] * 20, gpu.PATIENT)
        self.assertGreater(waited, 0.2)

    def test_explicit_timeout_still_fails_while_busy(self):
        with self.assertRaises(gpu.GPUQueueTimeout) as failure:
            self.run_admit(["busy"] * 20, 0.3)
        self.assertEqual(failure.exception.reason, "busy")


if __name__ == "__main__":
    unittest.main()
