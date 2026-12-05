import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce, work


def install_dimension_manifest():
    path = work.manifest_path("dimension-zero")
    path.parent.mkdir(parents=True)
    shutil.copyfile(produce.ROOT / "works/dimension_zero/work.json", path)
    (path.parent / "production.py").touch()
    return path


class TestWorkManifest(unittest.TestCase):
    def test_entry_uses_the_registered_script_and_work_specific_tools(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)):
            path = work.manifest_path("another-film")
            path.parent.mkdir(parents=True)
            spec = {"schema": work.SPEC_SCHEMA, "sources": [], "production": {"entry": "scene.py"}}
            produce.write_json(path, spec)
            take = work.run_dir("another-film", "take-001")
            tools = work.tools("another-film")
            with self.assertRaisesRegex(produce.ProduceError, "scene.py"):
                work.entry("another-film", take, "pilot", tools)
            (path.parent / "scene.py").touch()
            cmd, src = work.entry("another-film", take, "render", tools)
            self.assertEqual(cmd[2:], [str(path.parent / "scene.py"), "--run", str(take), "render"])
            self.assertEqual(src, path.parent)
            self.assertEqual(work.spec_ref("another-film", spec),
                             {"path": str(path), "sha256": produce.sha256(path)})
            with self.assertRaises(produce.ProduceError):
                work.run_dir("another-film", "../unrelated")

    def test_dimension_zero_keeps_take_002_render_configuration(self):
        recorded = produce.ROOT / "runs/dimension-zero-take-002/render_config.json"
        if not recorded.is_file():
            self.skipTest("local take-002 evidence is unavailable")
        name = "dimension-zero"
        spec = work.manifest(name)
        self.assertEqual(work.spec_ref(name, spec)["sha256"],
                         "c60169539705694524e7482861ee5f3d60b6750aab50d58fff3beeb40025d99a")
        tools = work.tools(name)
        config = work.cycles_config(tools)
        generated = json.dumps(config, indent=2).replace("\n", os.linesep).encode()
        self.assertEqual(generated, recorded.read_bytes())
        self.assertEqual(hashlib.sha256(generated).hexdigest(),
                         "7554ecafd6bd2f471551712065745b757e6c12145ac40184bf5509ad4b9bf212")
        cmd, cwd = work.entry(name, recorded.parent, "render", tools)
        self.assertEqual(Path(cmd[2]).name, "frame_render.py")
        self.assertEqual(cwd, work.manifest_path(name).parent)
        self.assertEqual(cmd[7:], ["--blender", tools["blender"], "--browser", tools["browser"],
                                  "--three", tools["three"], "--device", tools["device"],
                                  "--samples", str(tools["samples"])])
