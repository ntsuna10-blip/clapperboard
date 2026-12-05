import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce, visual, work


class TestNewWork(unittest.TestCase):
    def test_cli_creates_spec_and_shot_brief_storyboard_once(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            args = ["new", "second-film", "--premise", "A city loses its shadow",
                    "--duration", "2", "--size", "320x180", "--fps", "24"]
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(produce.main(args), 0)
            result = json.loads(output.getvalue())
            spec = work.manifest("second-film")
            self.assertEqual(spec["premise"], "A city loses its shadow")
            self.assertEqual(spec["schema"], work.SPEC_SCHEMA)
            self.assertEqual({key: spec["locked"][key] for key in ("frames", "width", "height", "fps")},
                             {"frames": 48, "width": 320, "height": 180, "fps": 24})
            storyboard = Path(result["storyboard"])
            self.assertEqual(json.loads(storyboard.read_text(encoding="utf-8")), {"shots": []})
            self.assertEqual(sorted(path.name for path in storyboard.parent.iterdir()),
                             ["storyboard.json", "work.json"])
            produce.write_json(storyboard, {"shots": [{"id": "opening", "description": "City at night"}]})
            self.assertIsInstance(visual.shot_brief(storyboard, "opening", [], 2), dict)
            before = {path.name: path.read_bytes() for path in storyboard.parent.iterdir()}
            with redirect_stderr(io.StringIO()):
                self.assertEqual(produce.main(args), 1)
            self.assertEqual({path.name: path.read_bytes() for path in storyboard.parent.iterdir()}, before)
            self.assertFalse((Path(temp) / "runs").exists())

    def test_rejects_invalid_project_settings_before_writing(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            for args in (("../outside", "Premise", "2", "320x180", 24),
                         ("second-film", "", "2", "320x180", 24),
                         ("second-film", "Premise", "2", "320x180", 0),
                         ("second-film", "Premise", "0.01", "320x180", 24),
                         ("second-film", "Premise", "2", "321x180", 24)):
                with self.subTest(args=args), self.assertRaises(produce.ProduceError):
                    work.new(*args)
            self.assertEqual(list(Path(temp).iterdir()), [])
