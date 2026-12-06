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
            self.assertTrue(found[0]["python"].endswith(r"python_embeded\python.exe")
                            or found[0]["python"].endswith("python_embeded/python.exe"))
            saved = comfy_locate.save(found[0], config)
            self.assertEqual(saved["models"], "D:/models")
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["comfyui"], str(comfy.resolve()))
            self.assertTrue((comfy / "extra_model_paths.yaml").is_file())

    def test_extra_model_paths_follow_the_shared_weight_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runtime = root / "runtime" / "comfyui-v0.99.0"
            runtime.mkdir(parents=True)
            models = root / "shared"
            models.mkdir()
            target = comfy_locate.extra_model_paths(runtime, models)
            text = target.read_text(encoding="utf-8")
            self.assertIn(f"base_path: {models.as_posix()}", text)
            self.assertIn("is_default: true", text)
            for name in ("diffusion_models", "text_encoders", "vae", "background_removal", "foley"):
                self.assertIn(f"  {name}: {name}", text)
            unchanged = target.stat().st_mtime_ns
            comfy_locate.extra_model_paths(runtime, models)
            self.assertEqual(target.stat().st_mtime_ns, unchanged)
            other = root / "other"
            other.mkdir()
            comfy_locate.extra_model_paths(runtime, other)
            self.assertIn(f"base_path: {other.as_posix()}", target.read_text(encoding="utf-8"))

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

    def test_model_folder_choices_follow_existing_config_and_comfy_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            comfy = self.portable(root)
            portable = comfy / "models"
            desktop = root / "Desktop 安裝"
            shared = root / "共用模型"
            appdata = root / "AppData"
            config = root / "installed/config"
            for folder in (portable, desktop / "models", shared / "vae", shared / "text_encoders", appdata / "ComfyUI", config):
                folder.mkdir(parents=True)
            (appdata / "ComfyUI/config.json").write_text(json.dumps({"basePath": str(desktop)}), encoding="utf-8")
            (comfy / "extra_model_paths.yaml").write_text(f'shared:\n  base_path: "{shared}"\n  vae: vae\n'
                                                        '  text_encoders: |\n    text_encoders\n', encoding="utf-8")
            custom = root / "preferred"
            local_file = config / "tools.local.json"
            with (mock.patch.dict(os.environ, {"APPDATA": str(appdata)}),
                  mock.patch.object(comfy_locate, "configured", return_value=(root / "default", root / "python.exe"))):
                installs = [{"comfyui": str(comfy), "usable": True}]
                self.assertEqual(comfy_locate.model_folder_choices(config.parent, installs=installs),
                                 [desktop / "models", portable, shared, config.parent / "models"])
                local_file.write_text(json.dumps({"models": str(custom)}), encoding="utf-8")
                self.assertEqual(comfy_locate.model_folder_choices(config.parent, installs=installs)[0], custom)
                (comfy / "extra_model_paths.yaml").unlink()
                local_file.unlink()
                (appdata / "ComfyUI/config.json").unlink()
                self.assertEqual(comfy_locate.model_folder_choices(config.parent, installs=[]), [config.parent / "models"])


if __name__ == "__main__":
    unittest.main()
