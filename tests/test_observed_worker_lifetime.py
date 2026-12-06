"""Exercise observe's real CUDA admission and Windows job with CPU subprocesses."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from clapperboard import gpu, gpu_process, headless, mesh, observed, visual
from clapperboard.produce import _lock_guard


from gpu_fixture import isolated_gpu


def run_fixture(role, root):
    command = [sys._base_executable, __file__]
    if role == "worker":
        child = subprocess.Popen([*command, "descendant", str(root)], **headless.options())
        marker = root / "ready.tmp"
        marker.write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
        marker.replace(root / "ready.json")
        child.wait(timeout=60)
    elif role == "descendant":
        time.sleep(60)
    else:
        def planner(spec, run, action, tools):
            return dict(cmd=[*command, "worker", str(root)], cwd=run, env={}, progress_spec=None)

        frames = root / "frames.json"
        frames.write_text("[]", encoding="utf-8")
        with isolated_gpu(root), patch.object(observed, "plan", planner):
            observed.main([str(frames), str(root / "run"), "--device", "cuda", "--prompt", "test"])


class ObservedLaunchTest(unittest.TestCase):
    def test_builtin_plan_uses_the_supplied_interpreter(self):
        run = Path(__file__).parent
        result = observed.plan({}, run, "observe", {"python": sys.executable})
        self.assertEqual(result["cmd"][0], sys.executable)
        with self.assertRaisesRegex(ValueError, "Observed Python runtime is missing"):
            observed.plan({}, run, "observe", {"python": str(run / "missing-interpreter.exe")})

    def test_busy_gpu_does_not_start_worker_or_create_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frames = root / "frames.json"
            frames.write_text("[]", encoding="utf-8")
            run = root / "run"
            with isolated_gpu(root), mesh.system_guard() as guard:
                _lock_guard(guard)
                for seconds in (0, 0.15):
                    with self.subTest(seconds=seconds):
                        with self.assertRaises(gpu.GPUQueueTimeout) as error:
                            observed.main([str(frames), str(run), "--device", "cuda", "--prompt", "test",
                                           "--wait-gpu", str(seconds)])
                        self.assertEqual(error.exception.reason, "busy")
                        self.assertGreaterEqual(error.exception.wait_s, seconds)
                        self.assertFalse(run.exists())

    def test_failed_worker_records_pid_and_final_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frames = root / "frames.json"
            frames.write_text("[]", encoding="utf-8")
            run = root / "run"
            launch_path = run / "worker-launch.json"

            def planner(spec, run, action, tools):
                return dict(cmd=[sys.executable, "-c", "print('fixture output'); raise SystemExit(7)"],
                            cwd=run, env={}, progress_spec=None)

            with (isolated_gpu(root), patch.object(observed, "plan", planner),
                  patch.object(gpu_process, "guarded_process", wraps=gpu_process.guarded_process) as acquire):
                with self.assertRaises(subprocess.CalledProcessError) as error:
                    observed.main([str(frames), str(run), "--device", "cuda", "--prompt", "test"])
            acquire.assert_called_once_with(engine="observe", timeout=gpu.PATIENT)
            self.assertEqual(error.exception.returncode, 7)
            self.assertEqual((run / "worker.log").read_text(encoding="utf-8").strip(), "fixture output")
            launch = json.loads(launch_path.read_bytes())
            self.assertEqual(launch["caller_pid"], os.getpid())
            self.assertGreater(launch["managed_process_pid"], 0)
            metrics = launch["lease"]
            self.assertEqual(metrics["engine"], "observe")
            self.assertGreaterEqual(metrics["wait_s"], 0)
            self.assertEqual((metrics["peak_vram_mib"], metrics["peak_ram_mib"]), (17, 23))


@unittest.skipUnless(sys.platform == "win32", "Windows process ownership")
class ObservedWorkerLifetimeTest(unittest.TestCase):
    def test_forced_owner_exit_reaps_tree_and_releases_guard(self):
        import _winapi

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = dict(os.environ, PYTHONPATH=str(Path(observed.__file__).resolve().parents[1]))
            with subprocess.Popen([sys._base_executable, __file__, "owner", directory], env=env,
                                  **headless.options()) as owner:
                handles = []
                try:
                    deadline = time.monotonic() + 15
                    while not (root / "ready.json").exists():
                        self.assertIsNone(owner.poll(), "observe exited before the test worker started")
                        self.assertLess(time.monotonic(), deadline, "worker startup timed out")
                        time.sleep(0.05)
                    pids = json.loads((root / "ready.json").read_bytes())
                    launch = json.loads((root / "run" / "worker-launch.json").read_bytes())
                    self.assertEqual(launch["caller_pid"], owner.pid)
                    pids = [launch["managed_process_pid"], *pids]
                    for pid in pids:
                        handles.append(_winapi.OpenProcess(_winapi.SYNCHRONIZE | 0x0001, False, pid))
                        self.assertEqual(_winapi.WaitForSingleObject(handles[-1], 0), _winapi.WAIT_TIMEOUT)
                    with patch.object(visual, "RUNTIME", root):
                        with mesh.system_guard() as guard, self.assertRaises(PermissionError):
                            _lock_guard(guard)
                        owner.kill()
                        deadline = time.monotonic() + 10
                        while True:
                            with mesh.system_guard() as guard:
                                try:
                                    _lock_guard(guard)
                                except PermissionError:
                                    pass
                                else:
                                    waits = [_winapi.WaitForSingleObject(handle, 0) for handle in handles]
                                    self.assertEqual(waits, [_winapi.WAIT_OBJECT_0] * len(handles),
                                                     f"guard released before launcher/worker/descendant {pids} exited")
                                    break
                            self.assertLess(time.monotonic(), deadline, "guard never released")
                            time.sleep(0.005)
                finally:
                    if owner.poll() is None:
                        owner.kill()
                    for handle in handles:
                        try:
                            if _winapi.WaitForSingleObject(handle, 1000) == _winapi.WAIT_TIMEOUT:
                                _winapi.TerminateProcess(handle, 1)
                                _winapi.WaitForSingleObject(handle, 3000)
                        finally:
                            _winapi.CloseHandle(handle)


if __name__ == "__main__":
    run_fixture(sys.argv[1], Path(sys.argv[2]))
