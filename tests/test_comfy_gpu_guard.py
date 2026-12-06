from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
import tempfile
import time
import unittest
from unittest.mock import patch

from clapperboard import gpu, gpu_process, headless, plugins, produce, visual, work
from gpu_fixture import isolated_gpu


class TestComfyResourceWiring(unittest.TestCase):
    def test_command_maps_both_roots_and_keeps_cross_root_slots(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "comfy"
            models = root / "shared"
            with patch.object(visual, "RUNTIME", runtime):
                visual.comfy_command(
                    root / "python",
                    models,
                    root,
                    8765,
                    {"unet": str(runtime / "models/diffusion_models/fixture.safetensors")},
                )
            paths = json.loads((root / "models.yaml").read_bytes())
            self.assertEqual(paths["clapperboard"]["base_path"], str(models))
            self.assertEqual(paths["clapperboard_runtime"]["base_path"], str(runtime / "models"))
            self.assertEqual(
                paths["clapperboard"]["diffusion_models"].splitlines(),
                [str(runtime / "models/diffusion_models"), str(models / "diffusion_models")],
            )

    def test_server_frees_models_before_terminating_mock_process(self):
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as tmp:
            process = Mock()
            process.poll.return_value = None
            events = []

            def request(url, body=None, **kwargs):
                events.append((url.rsplit("/", 1)[-1], body))
                return {}

            process.terminate.side_effect = lambda: events.append(("terminate", None))
            with (
                patch.object(visual.subprocess, "Popen", return_value=process),
                patch.object(visual, "request_json", side_effect=request),
            ):
                with visual.comfy_server(Path("python"), Path(tmp) / "weights", Path(tmp), cpu=True):
                    pass
            self.assertEqual(
                events,
                [("system_stats", None), ("free", {"unload_models": True, "free_memory": True}), ("terminate", None)],
            )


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
            with self.assertRaises(gpu.GPUQueueTimeout) as low, gpu_process.guarded_process(
                    engine="basalt", timeout=0, metrics=metrics):
                self.fail("cold Basalt admitted without its resident memory")
            self.assertEqual(low.exception.reason, "ram")
            self.assertIsNone(low.exception.owner)
            self.assertNotIn("owner", metrics)

    def test_owner_matches_lock_timeout_queue_event_and_renderer_receipt(self):
        with tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
            root = Path(directory)
            started = datetime.now(timezone.utc)
            with gpu.gpu_lease("observe") as held:
                before_wait = datetime.now(timezone.utc)
                with (root / ".clapperboard-gpu.guard").open("rb") as guard:
                    guard.seek(2)
                    record = json.loads(guard.readline(4096))
                events, metrics = [], {}
                with self.assertRaises(gpu.GPUQueueTimeout) as timeout:
                    with gpu.gpu_lease("mesh", timeout=0.1, metrics=metrics, on_wait=events.append):
                        self.fail("contender admitted")
                owner = timeout.exception.owner
                self.assertEqual(owner["pid"], held.owner.pid)
                self.assertEqual(owner["process_name"].lower(), Path(sys._base_executable).resolve().name.lower())
                self.assertEqual(owner["engine"], "observe")
                acquired = datetime.fromisoformat(owner["acquired_at"])
                self.assertLessEqual(started, acquired)
                self.assertLessEqual(acquired, before_wait)
                self.assertEqual(acquired.utcoffset().total_seconds(), 0)
                self.assertEqual(record, held.metrics["owner"])
                self.assertEqual(owner, record)
                self.assertEqual(events[0]["owner"], owner)
                self.assertEqual(metrics["owner"], owner)
                receipt = root / "renderer.json"
                plugins.supervise(str(receipt), str(root), sys.executable, "-c", "raise SystemExit(7)",
                                  gpu=True, timeout=0)
                failed = json.loads(receipt.read_bytes())
                self.assertEqual(failed["state"], "QUEUED")
                self.assertEqual(failed["resources"]["owner"], owner)
                for field in ("pid", "process_name", "acquired_at"):
                    self.assertIn(str(owner[field]), str(timeout.exception))
                    self.assertIn(str(owner[field]), failed["error"])
            with gpu.gpu_lease("mesh") as next_lease:
                self.assertGreater(datetime.fromisoformat(next_lease.metrics["owner"]["acquired_at"]), acquired)

    def test_owner_is_available_during_memory_measurement(self):
        with tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
            path = Path(directory) / ".clapperboard-gpu.guard"

            def measurement():
                with self.assertRaises(gpu.GPUQueueTimeout) as timeout, gpu.gpu_lease("mesh", timeout=0):
                    self.fail("entered during the holder's memory probe")
                self.assertEqual(timeout.exception.owner["pid"], os.getpid())
                self.assertTrue(timeout.exception.owner["process_name"])
                self.assertIsNotNone(datetime.fromisoformat(timeout.exception.owner["acquired_at"]).tzinfo)
                return {"vram_free_mib": 10, "ram_free_mib": 10}

            with patch.object(gpu, "memory_sample", measurement), gpu.admit(path, "blender", (1, 1), 0, Event()):
                pass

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
                # A dead owner's record can survive a hard stop.
                with guard.open("r+b") as stale:
                    stale.seek(2)
                    stale.write(b'{"guard_pid":-1,"engine":"stale","acquired_at":"yesterday"}\n')
                with self.assertRaises(gpu_process.GPUBusy) as busy:
                    with gpu_process.guarded_process([sys.executable, "-c", "print('unexpected')"],
                                                     cwd=engine_directory, log=log, timeout=0.1):
                        self.fail("engine started while the existing guard was held")
            self.assertGreaterEqual(busy.exception.wait_s, 0.1)
            self.assertIn(str(os.getpid()), busy.exception.detail)
            self.assertEqual(busy.exception.owner["pid"], os.getpid())
            self.assertIsNone(busy.exception.owner["acquired_at"])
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
    def test_timeout_sees_owner_during_each_publication_phase(self):
        from clapperboard import _win_job

        for phase in ("reserving", "intent_written", "native_reserved", "resolving_image"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
                root = Path(directory)
                entered, release = Event(), Event()
                admission = {}
                path = root / ".clapperboard-gpu.guard"
                module, name = {"intent_written": (gpu, "stamp_reservation"),
                                "resolving_image": (gpu, "_process_name")}.get(phase, (_win_job, "reserve_guard"))
                original = getattr(module, name)

                def pause():
                    entered.set()
                    if not release.wait(10):
                        raise TimeoutError("waiting for contention witness")

                def delayed(*args):
                    if phase in ("intent_written", "native_reserved"):
                        result = original(*args)
                        pause()
                        return result
                    pause()
                    return original(*args)

                def hold():
                    with gpu.admit(path, "observe", (1, 1), 0, Event(), metrics=admission):
                        pass

                sample = {"ram_free_mib": 2, "vram_free_mib": 2}
                with patch.object(module, name, delayed), patch.object(gpu, "memory_sample", return_value=sample):
                    with ThreadPoolExecutor(1) as pool:
                        holder = pool.submit(hold)
                        try:
                            self.assertTrue(entered.wait(5))
                            with path.open("a+b") as raw:
                                if phase in ("reserving", "intent_written", "resolving_image"):
                                    produce._lock_guard(raw)
                                else:
                                    with self.assertRaises(OSError):
                                        produce._lock_guard(raw)
                            metrics, events = {}, []
                            with self.assertRaises(gpu.GPUQueueTimeout) as err:
                                with gpu.gpu_lease("mesh", timeout=0, metrics=metrics, on_wait=events.append):
                                    self.fail("entered during ownership publication")
                            renderer = root / "renderer.json"
                            plugins.supervise(str(renderer), str(root), sys.executable, "-c", "pass", gpu=True, timeout=0)
                            receipt = json.loads(renderer.read_bytes())
                            owner = err.exception.owner
                            for recorded in (metrics["owner"], events[0]["owner"], receipt["resources"]["owner"]):
                                self.assertEqual(owner, recorded)
                            self.assertEqual(owner["pid"], os.getpid())
                            self.assertEqual(owner["engine"], "observe")
                            self.assertEqual(owner["process_name"], _win_job.process_image_name(os.getpid()))
                            if phase in ("reserving", "intent_written", "resolving_image"):
                                self.assertEqual(owner["state"], "acquiring")
                                self.assertIsNone(owner["acquired_at"])
                                self.assertTrue(owner["claim_started_at"])
                                self.assertIn("acquiring", receipt["error"])
                            else:
                                self.assertEqual(owner["state"], "held")
                                self.assertIn(owner["acquired_at"], receipt["error"])
                                self.assertIsNotNone(datetime.fromisoformat(owner["acquired_at"]).tzinfo)
                        finally:
                            release.set()
                        holder.result(timeout=5)
                        if phase not in ("reserving", "intent_written", "resolving_image"):
                            self.assertEqual(owner, admission["owner"])

    def test_clearing_primary_metadata_preserves_owner_until_native_unlock(self):
        cleared, finish = Event(), Event()
        publish = gpu.publish_owner
        original = {}

        @contextmanager
        def pause_after_clear(*args, **kwargs):
            with publish(*args, **kwargs) as record:
                yield record
            if not kwargs.get("claiming") and not kwargs.get("recovery"):
                original.update(record)
                cleared.set()
                if not finish.wait(10):
                    raise TimeoutError("waiting for release witness")

        with tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)), ThreadPoolExecutor(1) as pool:
            root = Path(directory)
            path = root / ".clapperboard-gpu.guard"

            def hold():
                sample = {"ram_free_mib": 2, "vram_free_mib": 2}
                with patch.object(gpu, "publish_owner", pause_after_clear), patch.object(gpu, "memory_sample",
                                                                                       return_value=sample):
                    with gpu.admit(path, "observe", (1, 1), 0, Event()):
                        pass

            holder = pool.submit(hold)
            try:
                self.assertTrue(cleared.wait(5))
                with path.open("a+b") as raw, self.assertRaises(OSError):
                    produce._lock_guard(raw)
                with self.assertRaises(gpu.GPUQueueTimeout) as err, gpu.gpu_lease("mesh", timeout=0):
                    self.fail("successor admitted during native release")
                self.assertEqual(err.exception.owner, original | {"state": "releasing"})
                receipt = root / "releasing.json"
                plugins.supervise(str(receipt), str(root), sys.executable, "-c", "pass", gpu=True, timeout=0)
                row = json.loads(receipt.read_bytes())
                self.assertEqual(row["resources"]["owner"], err.exception.owner)
                self.assertIn(original["acquired_at"], row["error"])
            finally:
                finish.set()
            holder.result(timeout=5)
            with gpu.gpu_lease("mesh", timeout=5) as successor:
                self.assertNotEqual(successor.metrics["owner"], original)

    def test_recovery_owner_is_reported_while_draining_after_supervisor_kill(self):
        from clapperboard import _win_job

        draining, release = Event(), Event()
        stop = _win_job.ProcessJob.stop

        def pause_recovery(job):
            draining.set()
            if not release.wait(10):
                raise TimeoutError("test did not release recovery")
            stop(job)

        with tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
            with patch.object(_win_job.ProcessJob, "stop", pause_recovery), self.assertRaises(produce.ProduceError):
                with gpu.gpu_lease("observe") as held:
                    held.owner.kill()
                    try:
                        self.assertTrue(draining.wait(5))
                        with self.assertRaises(gpu.GPUQueueTimeout) as timeout, gpu.gpu_lease("mesh", timeout=0):
                            self.fail("entered while the job was draining")
                        owner = timeout.exception.owner
                        self.assertEqual(owner["pid"], os.getpid())
                        self.assertEqual(owner["process_name"], _win_job.process_image_name(os.getpid()))
                        self.assertGreaterEqual(datetime.fromisoformat(owner["acquired_at"]),
                                                datetime.fromisoformat(held.metrics["owner"]["acquired_at"]))
                    finally:
                        release.set()
            with gpu.gpu_lease("mesh", timeout=5):
                pass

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
