import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import dependencies


class DependenciesTest(unittest.TestCase):
    def test_hardware_picks_wheels_not_newer_than_driver(self):
        result = type("R", (), {"stdout": "Product Name : NVIDIA GeForce RTX 5070\nCUDA Version : 12.8\n"})()
        with patch.object(dependencies.shutil, "which", return_value="nvidia-smi"), \
                patch.object(dependencies.subprocess, "run", return_value=result):
            hw = dependencies.hardware()
        self.assertEqual(hw["torch_indexes"], ["cu128", "cu126", "cpu"])
        with patch.object(dependencies.shutil, "which", return_value=None):
            self.assertEqual(dependencies.hardware()["torch_indexes"], ["cpu"])

    def test_install_refuses_when_comfyui_already_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            comfy = Path(tmp)
            (comfy / "main.py").write_text("", encoding="utf-8")
            python = comfy / "python.exe"
            python.write_bytes(b"")
            with patch.object(dependencies.comfy_locate, "configured", return_value=(comfy, python)):
                with self.assertRaisesRegex(ValueError, "已有可用"):
                    dependencies.install_comfyui()

    def test_manual_path_requires_comfyui_and_rejects_ls5(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "main.py"):
                dependencies.set_comfyui(tmp)
        with patch.object(dependencies.comfy_locate, "_excluded", return_value=True), \
                tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "main.py").write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "LS5"):
                dependencies.set_comfyui(tmp)

    def test_pinned_models_have_license_and_checksums(self):
        for model in dependencies.pinned_models().values():
            self.assertRegex(model["sha256"], "^[0-9a-f]{64}$")
            self.assertRegex(model["license_sha256"], "^[0-9a-f]{64}$")
            self.assertTrue(model["url"].startswith("https://huggingface.co/"))


if __name__ == "__main__":
    unittest.main()
