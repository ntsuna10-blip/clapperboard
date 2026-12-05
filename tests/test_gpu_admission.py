from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from clapperboard import director_providers, gpu, headless
from gpu_fixture import isolated_gpu


def memory(vram, ram):
    return dict(vram_free_mib=vram, ram_free_mib=ram, vram_used_mib=100, ram_used_mib=100)


class ResourceAdmission(unittest.TestCase):
    def test_external_basalt_retains_guard_after_requester_is_killed(self):
        received, release, responded = Event(), Event(), Event()

        class Inference(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                received.set()
                if release.wait(20):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"choices": []}')
                    responded.set()

            def log_message(self, *args):
                pass

        with TemporaryDirectory() as directory, isolated_gpu(Path(directory)), ThreadingHTTPServer(
                ("127.0.0.1", 0), Inference) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            script = ("import sys; from pathlib import Path; from gpu_fixture import isolated_gpu; "
                      "from clapperboard.ai_review import post_chat\n"
                      "with isolated_gpu(Path(sys.argv[1])): post_chat(sys.argv[2], {}, timeout_s=20)")
            url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
            tests = Path(__file__).resolve().parent
            env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (tests.parent, tests))))
            with subprocess.Popen([sys._base_executable, "-B", "-c", script, directory, url],
                                  env=env, **headless.options()) as caller:
                try:
                    self.assertTrue(received.wait(10))
                    caller.kill()
                    caller.wait(timeout=5)
                    with self.assertRaises(gpu.GPUQueueTimeout) as busy:
                        with gpu.gpu_lease("blender", timeout=0):
                            self.fail("Successor admitted before the HTTP response")
                    self.assertEqual(busy.exception.reason, "busy")
                    release.set()
                    with gpu.gpu_lease("blender", timeout=5):
                        self.assertTrue(responded.is_set())
                finally:
                    release.set()
                    if caller.poll() is None:
                        caller.kill()
                    server.shutdown()
                    thread.join(timeout=5)

    def test_basalt_accounts_for_resident_experts_and_host_reserve(self):
        vram, ram = gpu.requirements("basalt")
        self.assertEqual(ram, (16 + 12) * 1024)
        with TemporaryDirectory() as folder, patch.object(gpu, "memory_sample", return_value=memory(vram, 20582)):
            with self.assertRaises(gpu.GPUQueueTimeout) as failure:
                with gpu.admit(Path(folder) / "guard", "basalt", (vram, ram), 0, Event()):
                    self.fail("Started under RAM pressure")
            self.assertEqual(failure.exception.reason, "ram")
            self.assertIn("20582 MiB free, 28672 MiB required", str(failure.exception))

    def test_lease_waits_for_headroom_and_releases_the_guard_between_probes(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "guard"
            class Waiter(Event):
                def wait(self, delay=None):
                    with path.open("a+b") as guard:
                        gpu._lock_guard(guard)
            with patch.object(gpu, "memory_sample", side_effect=[memory(1, 20), memory(12, 20)]):
                with gpu.admit(path, "blender", (12, 20), 5, Waiter()) as (wait, sample):
                    self.assertGreater(wait, 0)
                    self.assertEqual(sample, memory(12, 20))

    def test_vram_and_probe_failure_do_not_launch(self):
        with TemporaryDirectory() as folder:
            for reason, measure in (("vram", [memory(10, 20)]), ("probe", [OSError("unavailable")])):
                with self.subTest(reason=reason), patch.object(gpu, "memory_sample", side_effect=measure):
                    with self.assertRaises(gpu.GPUQueueTimeout) as failure:
                        with gpu.admit(Path(folder) / "guard", "mesh", (11, 20), 0, Event()):
                            self.fail("Unexpected admission")
                    self.assertEqual(failure.exception.reason, reason)

    def test_local_director_waits_for_an_existing_lease_without_contacting_server(self):
        contacted = Event()
        response = "Q" * 70000

        class Witness(BaseHTTPRequestHandler):
            def reply(self, value):
                contacted.set()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(value).encode("utf-8"))

            def do_GET(self):
                self.reply({"service": "basalt", "model": "cpu", "loaded": True})

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.reply({"choices": [{"message": {"content": response}}]})

            def log_message(self, *args):
                pass

        with (TemporaryDirectory() as folder, isolated_gpu(Path(folder)),
              ThreadingHTTPServer(("127.0.0.1", 0), Witness) as server):
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                path = Path(folder) / ".clapperboard-gpu.guard"
                context = {"messages": [], "legacy_text": True}
                provenance = {}
                options = {"model": "cpu", "endpoint": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                           "timeout": 0, "response_provenance": provenance}
                with path.open("a+b") as guard:
                    gpu._lock_guard(guard)
                    with self.assertRaises(gpu.GPUQueueTimeout) as failure:
                        director_providers.openai_plan("direct", context, {}, options)
                    self.assertEqual(failure.exception.reason, "busy")
                self.assertFalse(contacted.is_set())
                result = director_providers.openai_plan("direct", context, {}, options | {"timeout": 5})
                self.assertEqual(result, {"positive": response})
                self.assertEqual(provenance["resources"]["final_vram_mib"], 17)
            finally:
                server.shutdown()
                thread.join(timeout=5)
