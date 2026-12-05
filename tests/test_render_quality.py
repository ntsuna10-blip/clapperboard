from contextlib import contextmanager, nullcontext
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from clapperboard import gpu, gpu_process, mesh, render_quality, visual
from clapperboard.produce import ProduceError
from gpu_fixture import isolated_gpu


class TestRenderQuality(unittest.TestCase):
    def setUp(self):
        self.cache_root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(mesh, "shared_root", return_value=self.cache_root))
        self.real_fingerprint = gpu.device_fingerprint
        self.fingerprint = self.enterContext(patch.object(gpu, "device_fingerprint", return_value="GPU-A/driver-1"))

    def test_busy_lease_prevents_gpu_probe_without_caching_cpu(self):
        with (patch.object(gpu_process, "guarded_process", side_effect=ProduceError("GPU lease is busy")) as guard,
              patch("clapperboard.gpu_process.Lease.popen") as run):
            with self.assertRaisesRegex(ProduceError, "GPU lease is busy"):
                render_quality.probe("blender", "ab12cd34ef56", "AUTO")
        guard.assert_called_once_with(engine="blender")
        run.assert_not_called()
        self.assertEqual(list(self.cache_root.rglob('*.json')), [])

    def test_failed_optix_falls_back_to_cuda_then_cpu(self):
        def child(code, output):
            process = MagicMock(returncode=code)
            process.__enter__.return_value = process
            process.communicate.return_value = output, None
            return process

        launch = Mock(side_effect=[child(1, ""), child(0, "CLAPPERBOARD_GPU_OK\n"), child(1, "")])
        lease = SimpleNamespace(popen=launch)
        with patch.object(gpu_process, "guarded_process", return_value=nullcontext(lease)):
            quality = render_quality.resolve("blender", "ab12cd34ef56", {}, "CYCLES")
            self.assertEqual([call.args[0][-2] for call in launch.call_args_list], ["OPTIX", "CUDA"])
            self.assertEqual((quality["effective_device"], quality["samples"], quality["denoiser"]),
                             ("CUDA", 32, "OPENIMAGEDENOISE"))
            quality = render_quality.resolve("blender", "ab12cd34ef56", {"device": "OPTIX", "denoise": False}, "CYCLES")
        self.assertEqual((quality["effective_device"], quality["denoiser"]), ("CPU", None))

    def test_cuda_starts_after_timed_out_optix_worker_has_exited(self):
        popen = gpu_process.Lease.popen
        launches = []
        with TemporaryDirectory() as directory, isolated_gpu(Path(directory)):
            natural_exit = Path(directory) / "optix-returned"

            def start_fixture(lease, argv, **options):
                backend = argv[-2]
                if backend == "OPTIX":
                    code = "import time; from pathlib import Path; time.sleep(5); Path('optix-returned').touch()"
                else:
                    self.assertEqual(backend, "CUDA")
                    self.assertIsNotNone(launches[0][1].poll(), "OptiX worker survived CUDA admission")
                    self.assertFalse(natural_exit.exists(), "OptiX timed out but was allowed to finish")
                    code = "print('CLAPPERBOARD_GPU_OK')"
                child = popen(lease, [sys._base_executable, "-B", "-c", code], cwd=directory, **options)
                launches.append((backend, child))
                if backend == "OPTIX":
                    communicate = child.communicate
                    child.communicate = lambda timeout: communicate(timeout=0.25)
                return child

            with patch.object(gpu_process.Lease, "popen", start_fixture):
                quality = render_quality.resolve("unlaunched-blender.exe", "fixture", {}, "CYCLES")
                self.assertEqual(quality["effective_device"], "CUDA")
                self.assertEqual([backend for backend, _ in launches], ["OPTIX", "CUDA"])

    def test_cache_survives_new_process_and_invalidates_on_driver_or_device_change(self):
        process = MagicMock(returncode=0)
        process.__enter__.return_value = process
        process.communicate.return_value = "CLAPPERBOARD_GPU_OK\n", None
        lease = SimpleNamespace(popen=Mock(return_value=process))
        with patch.object(gpu_process, "guarded_process", return_value=nullcontext(lease)) as guard:
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "AUTO"), "OPTIX")
            script = ("from pathlib import Path;import sys;from clapperboard import gpu,gpu_process,mesh,render_quality;"
                      "mesh.shared_root=lambda:Path(sys.argv[1]);gpu.device_fingerprint=lambda:'GPU-A/driver-1';"
                      "gpu_process.guarded_process=lambda **kw:sys.exit(3);"
                      "print(render_quality.probe('blender','ab12cd34ef56','AUTO'))")
            env = dict(os.environ, PYTHONPATH=str(Path(visual.__file__).resolve().parent.parent))
            result = subprocess.run([sys.executable, "-B", "-c", script, str(self.cache_root)],
                                    env=env, capture_output=True, text=True, timeout=10, check=True)
            self.assertEqual(result.stdout.strip(), "OPTIX")
            for fingerprint in ("GPU-A/driver-2", "GPU-B/driver-2"):
                self.fingerprint.return_value = fingerprint
                self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "AUTO"), "OPTIX")
            self.assertEqual(guard.call_count, 3)

    def test_replaced_blender_with_no_build_id_reprobes(self):
        for identity in ("", "Unknown", "000000000000"):
            with self.subTest(identity=identity):
                process = MagicMock(returncode=0)
                process.__enter__.return_value = process
                process.communicate.side_effect = [("CLAPPERBOARD_GPU_OK", None),
                                                   ("CLAPPERBOARD_GPU_UNAVAILABLE", None)]
                lease = SimpleNamespace(popen=Mock(return_value=process))
                with patch.object(gpu_process, "guarded_process", return_value=nullcontext(lease)) as guard:
                    self.assertEqual(render_quality.probe("blender", identity, "CUDA"), "CUDA")
                    self.assertEqual(render_quality.probe("blender", identity, "CUDA"), "CPU")
                self.assertEqual(guard.call_count, 2)
        self.assertEqual(list(self.cache_root.rglob("*.json")), [])

    def test_missing_fingerprint_and_transient_failures_remain_retryable(self):
        process = MagicMock(returncode=0)
        process.__enter__.return_value = process
        process.communicate.side_effect = [(line, None) for line in (
            "CLAPPERBOARD_GPU_OK", "", "CLAPPERBOARD_GPU_UNAVAILABLE")]
        lease = SimpleNamespace(popen=Mock(return_value=process))
        with patch.object(gpu_process, "guarded_process", return_value=nullcontext(lease)) as guard:
            self.fingerprint.return_value = None
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "OPTIX"), "OPTIX")
            self.fingerprint.return_value = "GPU-A/driver-1"
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "OPTIX"), "CPU")
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "OPTIX"), "CPU")
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "OPTIX"), "CPU")
            self.assertEqual(guard.call_count, 3)
            self.assertEqual(lease.popen.call_count, 3)

    def test_waiting_probe_rechecks_cache_at_admission(self):
        process = MagicMock(returncode=0)
        process.__enter__.return_value = process
        process.communicate.return_value = "CLAPPERBOARD_GPU_OK", None
        first = SimpleNamespace(popen=Mock(return_value=process))
        second = SimpleNamespace(popen=Mock())
        @contextmanager
        def queued(**kwargs):
            with patch.object(gpu_process, "guarded_process", return_value=nullcontext(first)):
                self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "CUDA"), "CUDA")
            yield second
        with patch.object(gpu_process, "guarded_process", queued):
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "CUDA"), "CUDA")
        first.popen.assert_called_once()
        second.popen.assert_not_called()

    def test_driver_uuid_visibility_and_telemetry_validity(self):
        # Exercise the actual fingerprint parser used to build persistent keys.
        with patch.object(gpu.subprocess, "run") as run:
            run.return_value.stdout = "0, GPU-A, 550.1\n"
            with patch.dict(os.environ, CUDA_VISIBLE_DEVICES="0"):
                first = self.real_fingerprint()
            with patch.dict(os.environ, CUDA_VISIBLE_DEVICES="1"):
                self.assertNotEqual(first, self.real_fingerprint())
            for output in ("0, GPU-A, 550.2", "0, GPU-B, 550.1"):
                run.return_value.stdout = output
                with patch.dict(os.environ, CUDA_VISIBLE_DEVICES="0"):
                    self.assertNotEqual(first, self.real_fingerprint())
            for output in ("", "0, N/A, N/A"):
                run.return_value.stdout = output
                self.assertIsNone(self.real_fingerprint())

    def test_authored_cpu_skips_fingerprint_and_guard(self):
        with patch.object(gpu_process, "guarded_process") as guard:
            self.assertEqual(render_quality.probe("blender", "ab12cd34ef56", "CPU"), "CPU")
        self.fingerprint.assert_not_called()
        guard.assert_not_called()

    def test_authored_overrides_and_eevee_sampling(self):
        with patch.object(render_quality, "probe") as probe:
            quality = render_quality.resolve("blender", "ab12cd34ef56", {"samples": 12}, "BLENDER_EEVEE")
        probe.assert_not_called()
        scene = SimpleNamespace(render=SimpleNamespace(engine="BLENDER_EEVEE"), eevee=SimpleNamespace())
        render_quality.apply(None, scene, quality)
        self.assertEqual(scene.eevee.taa_render_samples, 12)
        self.assertIsNone(quality["denoiser"])
        with self.assertRaises(ValueError):
            render_quality.settings({"samples": True})
