"""Exercise the real ACE-Step GPU queue with CPU-only worker processes."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from clapperboard import ace_step, gpu, headless, produce, sound, visual


@contextmanager
def isolated_lease(root):
    from clapperboard import gpu_process

    # Run the production supervisor in another process with deterministic telemetry.
    def command(role, *args):
        return [sys._base_executable, __file__, "lease", role, *map(os.fspath, args)]

    checkout = str(Path(visual.__file__).resolve().parents[1])
    with (patch.object(visual, "RUNTIME", root), patch.object(gpu_process, "_command", command),
          # The supervisor runs this test file as a script, which never puts the checkout on sys.path.
          patch.dict(os.environ, {"PYTHONPATH": checkout})):
        yield


def run_fixture(role, root):
    command = [sys._base_executable, __file__]
    if role == "descendant":
        time.sleep(60)
        return
    if role == "worker":
        child = subprocess.Popen([*command, "descendant", str(root)], **headless.options())
        ready = root / "ready.tmp"
        ready.write_text(json.dumps([os.getpid(), child.pid]), encoding="utf-8")
        ready.replace(root / "ready.json")
        child.wait(timeout=60)
        return

    spec = {"locked": {"frames": 24, "fps": 24}, "production": {"scene_plan": "plan.json"}}
    produce.write_json(root / "plan.json", {
        "total_frames": 24, "fps": 24, "audio_cues": [{"frame": 0, "kind": "music", "note": "piano"}],
    })

    def plan(spec, run, action, tools):
        return {"cmd": [*command, "worker", str(root)], "cwd": run, "env": {}, "progress_spec": None}

    with (patch.object(sound.work, "ROOT", root),
          patch.object(sound.work, "manifest", return_value=spec),
          patch.object(sound.work, "manifest_path", return_value=root / "work.json"),
          isolated_lease(root),
          patch.object(ace_step, "plan", plan),
          patch.object(ace_step, "verify", return_value={})):
        sound.run_score("film", "score", 1, 0)


@unittest.skipUnless(sys.platform == "win32", "Windows process ownership")
class SoundWorkerLifetimeTest(unittest.TestCase):
    def test_hard_stop_reaps_worker_tree_before_next_gpu_lease(self):
        import _winapi

        with TemporaryDirectory() as directory:
            root = Path(directory)
            env = dict(os.environ, PYTHONPATH=str(Path(sound.__file__).resolve().parents[1]))
            with subprocess.Popen([sys._base_executable, __file__, "owner", directory],
                                  env=env, **headless.options()) as owner:
                handles = []
                try:
                    deadline = time.monotonic() + 15
                    ready = root / "ready.json"
                    while not ready.is_file():
                        self.assertIsNone(owner.poll(), "Sound exited before the worker started")
                        self.assertLess(time.monotonic(), deadline, "Sound worker did not start")
                        time.sleep(0.05)
                    for pid in json.loads(ready.read_bytes()):
                        handles.append(_winapi.OpenProcess(_winapi.SYNCHRONIZE | 0x0001, False, pid))
                    with isolated_lease(root):
                        with self.assertRaises(sound.GPUQueueTimeout), sound.queued_gpu(0):
                            self.fail("A competing sound run entered while the owner was alive")
                        owner.kill()
                        owner.wait(timeout=10)
                        with sound.queued_gpu(10):
                            for handle in handles:
                                self.assertEqual(
                                    _winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_OBJECT_0,
                                    "A replacement GPU lease was granted while the old tree was alive",
                                )
                finally:
                    if owner.poll() is None:
                        owner.kill()
                        owner.wait(timeout=10)
                    for handle in handles:
                        try:
                            if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT:
                                _winapi.TerminateProcess(handle, 1)
                                _winapi.WaitForSingleObject(handle, 3000)
                        finally:
                            _winapi.CloseHandle(handle)


if __name__ == "__main__":
    if sys.argv[1] == "lease":
        sys.argv = [__file__, *sys.argv[2:]]
        memory = {"vram_free_mib": 16384, "vram_used_mib": 0, "ram_free_mib": 32768, "ram_used_mib": 0}
        with patch.object(gpu, "memory_sample", return_value=memory):
            runpy.run_module("clapperboard.gpu_process", run_name="__main__")
    else:
        run_fixture(sys.argv[1], Path(sys.argv[2]))
