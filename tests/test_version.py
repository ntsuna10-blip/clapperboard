import contextlib
import io
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import __version__, git_commit, version_string
from clapperboard import __main__ as entry
from clapperboard import diagnose

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None

ROOT = Path(__file__).resolve().parent.parent


class TestVersionSource(unittest.TestCase):
    def test_version_is_semver_like(self):
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    @unittest.skipIf(tomllib is None, "tomllib requires Python 3.11")
    def test_pyproject_reads_version_from_package(self):
        with open(ROOT / "pyproject.toml", "rb") as f:
            data = tomllib.load(f)
        self.assertEqual(data["project"]["dynamic"], ["version"])
        self.assertNotIn("version", data["project"])
        self.assertEqual(data["tool"]["setuptools"]["dynamic"]["version"],
                         {"attr": "clapperboard.__version__"})

    def test_version_string_includes_commit(self):
        with patch("clapperboard.git_commit", return_value="abc1234"):
            self.assertEqual(version_string(), f"clapperboard {__version__} (git abc1234)")

    def test_version_string_without_git(self):
        with patch("clapperboard.git_commit", return_value=None):
            self.assertEqual(version_string(), f"clapperboard {__version__} (git unknown)")

    def test_cli_version_exit_zero(self):
        out = io.StringIO()
        with patch("clapperboard.git_commit", return_value="abc1234"), \
                contextlib.redirect_stdout(out):
            code = entry.main(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), f"clapperboard {__version__} (git abc1234)")

    def test_git_commit_reads_checkout(self):
        if not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        self.assertRegex(git_commit(ROOT) or "", r"^[0-9a-f]{7,}$")


class TestDoctorVersion(unittest.TestCase):
    def test_doctor_json_and_summary_show_version_and_commit(self):
        ok = {"available": True, "endpoint": "http://127.0.0.1:9"}
        with patch.object(diagnose, "probe_ffmpeg", return_value={"available": True}), \
                patch.object(diagnose, "probe_blender", return_value={"available": True}), \
                patch.object(diagnose, "probe_git", return_value={"available": True}), \
                patch.object(diagnose, "probe_runs", return_value={"available": True}), \
                patch.object(diagnose, "probe_knowledge", return_value={"available": True}), \
                patch.object(diagnose, "probe_model_endpoint", return_value=ok), \
                patch.object(diagnose, "git_commit", return_value="abc1234"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = diagnose.doctor([])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        res = json.loads(lines[0])
        self.assertEqual(res["version"], __version__)
        self.assertEqual(res["git_commit"], "abc1234")
        self.assertIn(f"v{__version__}@abc1234", lines[1])


if __name__ == "__main__":
    unittest.main()
