"""A timed-out GPU worker must release its pipes and exit before control returns."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from clapperboard import gpu, sound
from gpu_fixture import isolated_gpu


WORKER = """
import json, os, subprocess, sys
from pathlib import Path

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
ready = Path("ready.tmp")
ready.write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
ready.replace("ready.json")
child.wait()
Path("finished").touch()
"""


class LeaseProcessTimeout(unittest.TestCase):
    def test_wait_timeout_stops_only_its_worker_tree(self):
        self.check_timeout("wait")

    def test_communicate_timeout_drains_tree_before_closing_pipes(self):
        self.check_timeout("communicate")

    def test_timeout_after_launcher_exit_stops_remaining_pipe_writer(self):
        writer = "import time; from pathlib import Path; time.sleep(5); Path('finished').touch()"
        script = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', sys.argv[1]], "
                  "stdout=sys.stdout, stderr=sys.stderr)")
        with TemporaryDirectory() as directory, isolated_gpu(Path(directory)), sound.queued_gpu(5) as lease:
            with self.assertRaises(subprocess.TimeoutExpired):
                with lease.popen([sys._base_executable, "-c", script, writer], cwd=directory,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
                    self.assertEqual(worker.wait(timeout=5), 0)
                    worker.communicate(timeout=.05)
            self.assertFalse((Path(directory) / "finished").exists())
            self.assertTrue(worker.stdout.closed)

    def test_caught_timeout_allows_retry_in_the_same_context(self):
        with TemporaryDirectory() as directory, isolated_gpu(Path(directory)), sound.queued_gpu(5) as lease:
            with lease.popen([sys._base_executable, "-c", "print(input())"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as worker:
                with self.assertRaises(subprocess.TimeoutExpired):
                    worker.wait(timeout=.05)
                output, _ = worker.communicate(input="retry\n", timeout=5)
            self.assertEqual((output, worker.returncode), ("retry\n", 0))

    def check_timeout(self, operation):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            root = Path(directory)
            cleanup.enter_context(isolated_gpu(root))
            with sound.queued_gpu(5) as lease:
                self.assertTrue((root / ".clapperboard-gpu.guard").is_file())
                sibling = lease.popen([sys._base_executable, "-c", "import time; time.sleep(60)"])
                with self.assertRaises(subprocess.TimeoutExpired) as caught:
                    with lease.popen([sys._base_executable, "-c", WORKER], cwd=root,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
                        ready = root / "ready.json"
                        deadline = time.monotonic() + 10
                        while True:
                            try:
                                pids = json.loads(ready.read_bytes())
                                break
                            except (FileNotFoundError, PermissionError):
                                self.assertIsNone(worker.poll())
                                self.assertLess(time.monotonic(), deadline)
                                time.sleep(.01)
                        if os.name == "nt":
                            import _winapi

                            handles = []
                            for pid in [worker.pid, *pids]:
                                handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
                                cleanup.callback(_winapi.CloseHandle, handle)
                                handles.append(handle)
                        getattr(worker, operation)(timeout=.05)
                self.assertEqual(caught.exception.timeout, .05)
                self.assertFalse((root / "finished").exists(), "context waited for natural exit")
                self.assertIsNotNone(worker.returncode)
                if os.name == "nt":
                    for handle in handles:
                        self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_OBJECT_0)
                self.assertTrue(worker.stdout.closed)
                self.assertTrue(worker.stderr.closed)
                self.assertIsNone(sibling.poll())
                with self.assertRaises(gpu.GPUQueueTimeout), sound.queued_gpu(0):
                    self.fail("timed-out worker released its enclosing lease")
                with lease.popen([sys._base_executable, "-c", "raise SystemExit(7)"]) as next_worker:
                    self.assertEqual(next_worker.wait(timeout=5), 7)
            self.assertIsNotNone(sibling.returncode)
            with sound.queued_gpu(5):
                pass
