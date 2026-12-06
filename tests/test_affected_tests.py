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

    def test_function_changes_follow_aliases_and_local_callers(self):
        before = "def change(): return 1\ndef from_cli(): return change()\ndef unrelated(): return 3\n"
        self.put("clapperboard/core.py", before.replace("return 1", "return 2"))
        self.put("tests/test_direct.py", "from clapperboard.core import change as fn\nfn()\n")
        self.put("tests/test_wrapper.py", "import clapperboard.core as core\ncore.from_cli()\n")
        self.put("tests/test_other.py", "from clapperboard import core\ncore.unrelated()\n")
        self.put("tests/test_dynamic.py", 'from clapperboard import core\ngetattr(core, input())()\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"],
                         previous={"clapperboard/core.py": before}),
                         ["test_direct", "test_dynamic", "test_wrapper"])

    def test_shape_and_dynamic_cli_registry_are_conservative(self):
        before = "def cli(): return 1\ndef other(): return 2\n"
        self.put("clapperboard/core.py", before.replace("return 1", "return 3"))
        self.put("clapperboard/__main__.py", 'COMMANDS = {"go": ("core", "cli", "help")}\n')
        self.put("tests/test_cli.py", "from clapperboard.__main__ import COMMANDS\n")
        self.put("tests/test_other.py", "from clapperboard.core import other\n")
        path = "clapperboard/core.py"
        self.assertEqual(affected_tests.select(self.root, [path], previous={path: before}), ["test_cli"])
        self.assertEqual(affected_tests.select(self.root, [path], previous={path: before + "X = 1\n"}),
                         ["test_cli", "test_other"])

    def test_reexports_and_package_import_side_effects(self):
        before = "def changed(): return 1\ndef stable(): return 0\n"
        self.put("clapperboard/core.py", before.replace("return 1", "return 2"))
        self.put("clapperboard/api.py", "from .core import changed as exported, stable\n")
        self.put("tests/test_changed.py", "from clapperboard.api import exported\nexported()\n")
        self.put("tests/test_stable.py", "from clapperboard.api import stable\nstable()\n")
        path = "clapperboard/core.py"
        self.assertEqual(affected_tests.select(self.root, [path], previous={path: before}), ["test_changed"])
        self.put("clapperboard/__init__.py", "READY = True\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/__init__.py"],
                         previous={"clapperboard/__init__.py": "READY = False\n"}),
                         ["test_changed", "test_stable"])

    def test_dotted_module_import_uses_the_full_attribute(self):
        before = "def changed(): return 1\ndef stable(): return 0\n"
        path = "clapperboard/core.py"
        self.put(path, before.replace("return 1", "return 2"))
        self.put("tests/test_changed.py", "import clapperboard.core\nclapperboard.core.changed()\n")
        self.put("tests/test_stable.py", "import clapperboard.core\nclapperboard.core.stable()\n")
        self.assertEqual(affected_tests.select(self.root, [path], previous={path: before}), ["test_changed"])

    def test_command_line_invocation_follows_lazy_entrypoints(self):
        before = "def cli(): return 1\n"
        self.put("clapperboard/core.py", before.replace("1", "2"))
        self.put("clapperboard/__main__.py", 'COMMANDS = {"go": ("core", "cli", "help")}\n')
        self.put("tests/test_cli.py", 'COMMAND = ["python", "-m", "clapperboard", "go"]\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"],
                         previous={"clapperboard/core.py": before}), ["test_cli"])

    def test_importers_are_not_script_invocations(self):
        before = 'def cli(): return 1\ndef stable(): return 0\nif __name__ == "__main__": cli()\n'
        self.put("clapperboard/core.py", before.replace("return 1", "return 2"))
        self.put("tests/test_stable.py", "from clapperboard.core import stable\nstable()\n")
        self.put("tests/test_script.py", 'import runpy\nrunpy.run_module("clapperboard.core", run_name="__main__")\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"],
                         previous={"clapperboard/core.py": before}), ["test_script"])

    def test_self_script_entry_reaches_the_entry_path(self):
        worker = ("from pathlib import Path\n"
                  "def inner(): return 1\n"
                  "def measure(): return str(Path(__file__))\n"
                  'if __name__ == "__main__":\n'
                  "    inner()\n")
        self.put("clapperboard/worker.py", worker)
        self.put("tests/test_worker.py", "from clapperboard import worker\nworker.measure()\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/worker.py"],
                         previous={"clapperboard/worker.py": worker.replace("return 1", "return 2")}),
                         ["test_worker"])

    def test_another_modules_file_hash_pins_every_edit(self):
        self.put("clapperboard/worker.py", "def run(): return 1\ndef inner(): return 0\n")
        self.put("clapperboard/pinner.py",
                 "from pathlib import Path\nfrom clapperboard import worker\n"
                 "def verify(): return str(Path(worker.__file__))\n")
        self.put("tests/test_pinner.py", "from clapperboard import pinner\npinner.verify()\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/worker.py"],
                         previous={"clapperboard/worker.py": "def run(): return 1\ndef inner(): return 9\n"}),
                         ["test_pinner"])

    def test_cli_entrypoint_changes_reach_every_invocation(self):
        before = ('COMMANDS = {"go": ("core", "cli")}\n'
                  "def main(): return 1\ndef _dispatch(): return 2\n")
        self.put("clapperboard/__main__.py", before.replace("return 1", "return 3"))
        self.put("tests/test_registered.py", 'CMD = ["python", "-m", "clapperboard", "go"]\n')
        self.put("tests/test_unknown.py", 'CMD = ["python", "-m", "clapperboard", "deliver", "shot"]\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/__main__.py"],
                         previous={"clapperboard/__main__.py": before}),
                         ["test_registered", "test_unknown"])

    def test_decorators_and_defaults_belong_to_module_initialization(self):
        self.put("clapperboard/deco.py", "def wrap(function): return function\n")
        self.put("clapperboard/uses.py",
                 "from clapperboard.deco import wrap\n\n@wrap\ndef feature():\n    return 1\n")
        self.put("tests/test_import.py", "import clapperboard.uses\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/deco.py"],
                         previous={"clapperboard/deco.py": "def wrap(function): pass\n"}),
                         ["test_import"])

    def test_bare_sibling_imports_resolve_inside_the_package(self):
        self.put("clapperboard/worker.py", "def run(): return 1\n")
        self.put("clapperboard/entry.py", "def go():\n    import worker\n    return worker.run()\n")
        self.put("tests/test_entry.py", "from clapperboard import entry\nentry.go()\n")
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/worker.py"],
                         previous={"clapperboard/worker.py": "def run(): return 2\n"}), ["test_entry"])

    def test_dotted_string_patch_follows_module_initialization(self):
        source = "DEFAULT = 1\ndef stable(): return 2\n"
        self.put("clapperboard/core.py", source)
        self.put("tests/test_patch.py", 'TARGET = "clapperboard.core.DEFAULT"\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"],
                         previous={"clapperboard/core.py": "DEFAULT = 0\ndef stable(): return 2\n"}),
                         ["test_patch"])

    def test_code_strings_contribute_imported_modules(self):
        self.put("clapperboard/core.py", "def work(): return 1\n")
        self.put("tests/test_dynamic.py",
                 'RUN = "import runpy; runpy.run_module(\'clapperboard.core\', run_name=\'__main__\')"\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"],
                         previous={"clapperboard/core.py": "def work(): return 2\n"}), ["test_dynamic"])

    def test_f_string_code_contributes_imported_modules(self):
        self.put("clapperboard/core.py", "def work(): return 1\n")
        self.put("tests/test_dynamic.py",
                 'RUN = ("import sys; " f"path = {0!r}; " "from clapperboard.core import work")\n')
        self.assertEqual(affected_tests.select(self.root, ["clapperboard/core.py"],
                         previous={"clapperboard/core.py": "def work(): return 2\n"}), ["test_dynamic"])
