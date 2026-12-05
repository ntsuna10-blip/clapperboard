import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from clapperboard import gpu, gpu_process, headless, produce, visual, work
from gpu_fixture import isolated_gpu


class TestManagedGpuProcess(unittest.TestCase):
    def test_guarded_session_and_legacy_lease_contend_for_one_guard(self):
        with tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
            metrics = {}
            with gpu_process.guarded_process(engine="observe", metrics=metrics) as lease:
                with self.assertRaises(gpu_process.GPUBusy) as busy, gpu.gpu_lease("ace-step", timeout=0):
                    self.fail("second engine acquired an active guard")
                self.assertEqual(busy.exception.reason, "busy")
                self.assertIn("observe", busy.exception.detail)
                self.assertIn(str(lease.metrics["guard_pid"]), busy.exception.detail)
                self.assertIn(str(os.getpid()), busy.exception.detail)
                self.assertEqual(lease.metrics["engine"], "observe")
            self.assertEqual((metrics["peak_vram_mib"], metrics["peak_ram_mib"]), (17, 23))
            with self.assertRaises(gpu.GPUQueueTimeout) as low, gpu_process.guarded_process(engine="basalt", timeout=0):
                self.fail("cold Basalt admitted without its resident memory")
            self.assertEqual(low.exception.reason, "ram")

    def test_busy_guard_does_not_start_engine_or_overwrite_log(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            log = run / "engine.log"
            log.write_bytes(b"existing evidence")
            engine_directory = run / "alternate-runtime"
            engine_directory.mkdir()
            guard = run / ".clapperboard-gpu.guard"
            with patch.object(visual, "RUNTIME", run), guard.open("a+b") as handle:
                produce._lock_guard(handle)
                with self.assertRaises(gpu_process.GPUBusy) as busy:
                    with gpu_process.guarded_process([sys.executable, "-c", "print('unexpected')"],
                                                     cwd=engine_directory, log=log, timeout=0.1):
                        self.fail("engine started while the existing guard was held")
            self.assertGreaterEqual(busy.exception.wait_s, 0.1)
            self.assertIn(str(os.getpid()), busy.exception.detail)
            self.assertEqual(log.read_bytes(), b"existing evidence")

    def test_logged_command_waits_by_default(self):
        with tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
            root = Path(directory)
            changes = []
            with (root / ".clapperboard-gpu.guard").open("a+b") as guard:
                produce._lock_guard(guard)
                def release_on_wait(event):
                    changes.append(event)
                    guard.close()
                with gpu_process.guarded_process(
                        [sys.executable, "-c", "print('done')"], cwd=root, log=root / "log",
                        on_wait=release_on_wait) as process:
                    self.assertEqual(process.wait(timeout=10), 0)
            self.assertEqual(changes[0]["reason"], "busy")
            self.assertEqual((root / "log").read_text().strip(), "done")

    def test_exit_code_and_output_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            log = run / "engine.log"
            command = [sys.executable, "-c", "import os; print(os.environ['ENGINE_TEST']); raise SystemExit(7)"]
            with isolated_gpu(run):
                with gpu_process.guarded_process(command, cwd=run, log=log,
                                                 env={"ENGINE_TEST": "engine output"}) as owner:
                    self.assertEqual(owner.wait(timeout=15), 7)
            self.assertEqual(log.read_text(encoding="utf-8").strip(), "engine output")


@unittest.skipUnless(sys.platform == "win32", "Windows process tree and file-lock regression")
class TestComfyGpuGuard(unittest.TestCase):
    def test_hard_stopped_comfy_caller_keeps_lease_until_server_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            port = run / "ready.json"
            worker = run / "worker.py"
            worker.write_text(
                "import json, os, sys\n"
                "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
                "class Handler(BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n"
                "        self.send_response(200)\n"
                "        self.end_headers()\n"
                "        self.wfile.write(json.dumps({'pid': os.getpid()}).encode('ascii'))\n"
                "HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()\n",
                encoding="utf-8",
            )
            script = (
                "import sys\n"
                "from pathlib import Path\n"
                "from unittest.mock import patch\n"
                "from clapperboard import produce, visual\n"
                f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
                "from gpu_fixture import isolated_gpu\n"
                "run = Path(sys.argv[1])\n"
                "visual.RUNTIME = run\n"
                "def command(python, models, run, port, *args, **kwargs):\n"
                "    return [sys.executable, str(run / 'worker.py'), str(port)]\n"
                "with isolated_gpu(run), patch.object(visual, 'comfy_command', command):\n"
                "    with visual.comfy_server(sys.executable, run, run) as base:\n"
                "        produce.write_json(run / 'ready.json', visual.request_json(base + '/system_stats'))\n"
                "        import time\n"
                "        time.sleep(60)\n"
            )
            owner = subprocess.Popen([sys.executable, "-B", "-c", script, str(run)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **headless.options())
            child = None
            try:
                deadline = time.monotonic() + 15
                while not port.is_file() and time.monotonic() < deadline and owner.poll() is None:
                    time.sleep(0.05)
                child = json.loads(port.read_bytes())["pid"]
                guard = run / ".clapperboard-gpu.guard"
                with guard.open("a+b") as handle, self.assertRaises(OSError):
                    produce._lock_guard(handle)
                owner.kill()
                owner.wait(timeout=10)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    with guard.open("a+b") as handle:
                        try:
                            produce._lock_guard(handle)
                        except OSError:
                            pass
                        else:
                            self.assertIsNone(work.process_started(child), "GPU lease released with a live server")
                            break
                    time.sleep(0.05)
                else:
                    self.fail("GPU lease never became available")
            finally:
                if owner.poll() is None:
                    owner.kill()
                    owner.wait(timeout=10)
                if child and work.process_started(child) is not None:
                    subprocess.run(["taskkill", "/PID", str(child), "/T", "/F"], capture_output=True,
                                   **headless.options(), check=False)
