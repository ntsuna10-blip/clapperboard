"""Verify Windows GPU guard handoff after killing an owning process."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from clapperboard import ai_review, gpu, gpu_process, headless, local_art_review, mesh
from clapperboard.produce import ProduceError, _lock_guard
from gpu_fixture import isolated_gpu


def close_worker(handle):
    import _winapi

    try:
        if _winapi.WaitForSingleObject(handle, 250) == _winapi.WAIT_TIMEOUT:
            _winapi.TerminateProcess(handle, 1)
            _winapi.WaitForSingleObject(handle, 5000)
    finally:
        _winapi.CloseHandle(handle)


def run_managed_basalt_fixture(root):
    worker = """
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        response = {"loaded": True, "service": "basalt", "model": "qwen4-35b-a3b-nvfp4", "images": True}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(response).encode("utf-8"))
    def log_message(self, *args):
        pass

port = int(sys.argv[sys.argv.index("--port") + 1])
with HTTPServer(("127.0.0.1", port), Health) as server:
    Path("service.pid").write_text(str(os.getpid()), encoding="utf-8")
    server.timeout = .5
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        server.handle_request()
"""
    config = {"status": "READY", "model": {"sha256": "0" * 64}, "serve_cwd": str(root),
              "runtime": {"basalt_dir": str(root)}, "serve_command": [sys._base_executable, "-B", "-c", worker,
                                                                   "--port", "0"]}
    guarded = gpu_process.guarded_process
    supervisor_pid = None

    @contextmanager
    def track_lease(*args, **kwargs):
        nonlocal supervisor_pid
        with guarded(*args, **kwargs) as lease:
            supervisor_pid = lease.owner.pid
            yield lease

    with (isolated_gpu(root, ram_free_mib=32768),
          patch.object(ai_review, "preflight", return_value=config),
          patch.object(gpu_process, "guarded_process", track_lease),
          local_art_review.BasaltBatch(prefix_cache=False) as batch):
        batch.connect(root, {}, 5)
        ready = root / "ready.tmp"
        ready.write_text(str(supervisor_pid), encoding="utf-8")
        ready.replace(root / "ready")
        time.sleep(20)


@unittest.skipUnless(sys.platform == "win32", "Windows Job Object lifetime")
class SupervisorHardStop(unittest.TestCase):
    def test_engine_tree_exits_by_first_guard_handoff(self):
        for engine in ("comfyui", "ace-step", "observe", "basalt"):
            with self.subTest(engine=engine), TemporaryDirectory() as directory:
                root = Path(directory)
                with isolated_gpu(root, ram_free_mib=32768):
                    self.check_handoff(engine, root)

    def check_handoff(self, engine, root):
        import _winapi

        # Pin process instances before killing their owner so PID reuse cannot mask a survivor.
        script = ("import os, sys, json, subprocess; from pathlib import Path; "
                  "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                  "ready = Path('ready.tmp'); ready.write_text(json.dumps([os.getpid(), child.pid]), encoding='utf-8'); "
                  "ready.replace('ready.json'); child.wait()")
        with ExitStack() as cleanup:
            held = cleanup.enter_context(ExitStack())
            lease = held.enter_context(gpu.gpu_lease(engine, timeout=5))
            launcher = lease.popen([sys._base_executable, "-c", script], cwd=root,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ready = root / "ready.json"
            deadline = time.monotonic() + 10
            while True:
                try:
                    pids = json.loads(ready.read_bytes())
                    break
                except (FileNotFoundError, PermissionError):
                    self.assertIsNone(launcher.poll())
                    self.assertLess(time.monotonic(), deadline, "worker did not announce its descendant")
                    time.sleep(0.01)
            processes = {}
            for pid in [launcher.pid, *pids]:
                handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 1, False, pid)
                cleanup.callback(close_worker, handle)
                processes[pid] = handle
                self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_TIMEOUT)
            self.assertEqual(lease.owner.pid, lease.metrics["guard_pid"])
            with mesh.system_guard() as guard:
                with self.assertRaises(PermissionError):
                    _lock_guard(guard)
                lease.owner.kill()
                deadline = time.monotonic() + 5
                while True:
                    try:
                        _lock_guard(guard)
                        break
                    except PermissionError:
                        self.assertLess(time.monotonic(), deadline, "guard was not reclaimed")
                live = [pid for pid, handle in processes.items()
                        if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0]
            with self.assertRaisesRegex(ProduceError, "GPU lease owner exited"):
                held.close()
            self.assertFalse(live, f"guard admitted a successor with live processes {live}")
            self.assertIsNotNone(launcher.returncode, "failed supervisor left its launcher unreaped")
            with gpu.gpu_lease("blender", timeout=5) as successor:
                self.assertEqual(successor.metrics["engine"], "blender")

    def test_managed_basalt_service_exits_before_guard_handoff(self):
        import _winapi

        source = Path(__file__).resolve()
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (source.parents[1], source.parent))))
        bootstrap = ("import sys; from pathlib import Path; from test_gpu_supervisor import run_managed_basalt_fixture; "
                     "run_managed_basalt_fixture(Path(sys.argv[1]))")
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            root = Path(directory)
            errors = root / "requester.stderr"
            owner = cleanup.enter_context(subprocess.Popen(
                [sys._base_executable, "-B", "-c", bootstrap, directory],
                stdin=subprocess.DEVNULL, stderr=cleanup.enter_context(errors.open("wb")),
                env=env, **headless.options()))

            def stop_requester():
                if owner.poll() is None:
                    owner.kill()
                    owner.wait(timeout=5)

            cleanup.callback(stop_requester)
            deadline = time.monotonic() + 15
            while not (root / "ready").is_file():
                if owner.poll() is not None:
                    self.fail(errors.read_text(encoding="utf-8", errors="replace"))
                self.assertLess(time.monotonic(), deadline, "Basalt requester did not start")
                time.sleep(.02)
            pid = int((root / "service.pid").read_text(encoding="utf-8"))
            worker = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 1, False, pid)
            cleanup.callback(close_worker, worker)
            pid = int((root / "ready").read_text(encoding="utf-8"))
            supervisor = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 1, False, pid)
            cleanup.callback(close_worker, supervisor)
            with isolated_gpu(root, ram_free_mib=32768):
                with self.assertRaises(gpu.GPUQueueTimeout):
                    with gpu.gpu_lease("blender", timeout=0):
                        self.fail("Blender acquired the service's active GPU lease")
                stop_requester()
                with gpu.gpu_lease("blender", timeout=5):
                    self.assertEqual(_winapi.WaitForSingleObject(worker, 0), _winapi.WAIT_OBJECT_0)
                self.assertEqual(_winapi.WaitForSingleObject(supervisor, 5000), _winapi.WAIT_OBJECT_0)
                self.assertEqual(errors.read_text(encoding="utf-8", errors="replace"), "")
