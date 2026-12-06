import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clapperboard import comfy_locate


class ComfyLocateTest(unittest.TestCase):
    def portable(self, base: Path) -> Path:
        comfy = base / "ComfyUI_windows_portable" / "ComfyUI"
        comfy.mkdir(parents=True)
        (comfy / "main.py").write_text("", encoding="utf-8")
        python = base / "ComfyUI_windows_portable" / "python_embeded"
        python.mkdir()
        (python / "python.exe").write_bytes(b"")
        return comfy

    def test_finds_portable_and_saves_without_dropping_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            comfy = self.portable(Path(tmp))
            config = Path(tmp) / "tools.local.json"
            config.write_text(json.dumps({"models": "D:/models"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"COMFYUI_PATH": str(comfy)}), \
                    mock.patch.object(comfy_locate, "_excluded", return_value=False):
                found = [item for item in comfy_locate.locate() if item["comfyui"] == str(comfy.resolve())]
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0]["usable"])
            self.assertTrue(found[0]["python"].endswith("python_embeded\python.exe")
                            or found[0]["python"].endswith("python_embeded/python.exe"))
            saved = comfy_locate.save(found[0], config)
            self.assertEqual(saved["models"], "D:/models")
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["comfyui"], str(comfy.resolve()))

    def test_ls5_paths_are_never_offered(self):
        self.assertTrue(comfy_locate._excluded(Path("D:/LS5/ComfyUI")))
        self.assertFalse(comfy_locate._excluded(Path("D:/LS5x/ComfyUI")))

    def test_configured_paths_follow_local_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config" / "tools.local.json").write_text(
                json.dumps({"comfyui": "C:/Comfy/ComfyUI", "comfyui_python": "C:/Comfy/python.exe"}), encoding="utf-8")
            runtime, python = comfy_locate.configured(root)
            self.assertEqual(runtime, Path("C:/Comfy/ComfyUI").resolve())
            self.assertEqual(python, Path("C:/Comfy/python.exe").resolve())


if __name__ == "__main__":
    unittest.main()
