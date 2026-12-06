import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import affected_tests


class AffectedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def put(self, path, source=""):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")

    def test_follows_relative_local_dynamic_and_test_helper_imports(self):
        self.put("clapperboard/__init__.py")
        self.put("clapperboard/core.py")
        self.put("clapperboard/entry.py", "from . import core\n")
        self.put("tests/helper.py", "import clapperboard.entry\n")
        self.put("tests/test_entry.py", "import helper\n")
        self.put("tests/test_dynamic.py", 'import importlib\nimportlib.import_module("clapperboard.core")\n')
        self.put("tests/test_other.py", "import os\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"]),
                         ["test_dynamic", "test_entry"])
        self.assertEqual(affected_tests.select(self.root, ["tests/test_other.py"]), ["test_other"])

    def test_deleted_module_and_runtime_data_are_conservative(self):
        self.put("tests/test_removed.py", "from clapperboard import removed\n")
        self.put("tests/test_other.py", "import os\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/removed.py"]), ["test_removed"])
        self.assertEqual(affected_tests.select(self.root, ["config/tools.json"]), ["test_other", "test_removed"])
        self.assertEqual(affected_tests.select(self.root, ["docs/guide.md"]), [])

    def test_cli_passes_selected_modules_to_unittest_and_preserves_exit_code(self):
        self.put("tests/test_feature.py", "import unittest\n")
        with (patch.object(affected_tests, "ROOT", self.root),
              patch.object(affected_tests, "changed_paths", return_value=["tests/test_feature.py"]),
              patch.object(affected_tests.subprocess, "run", return_value=subprocess.CompletedProcess([], 7)) as run):
            self.assertEqual(affected_tests.main(["HEAD^..HEAD", "--run"]), 7)
        self.assertEqual(run.call_args.args[0], [sys.executable, "-m", "unittest", "test_feature"])
        self.assertEqual(run.call_args.kwargs["cwd"], self.root)
