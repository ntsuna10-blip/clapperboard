import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from clapperboard import headless, plugins


class TestHeadless(unittest.TestCase):
    def test_windows_blender_automation_disables_ngx_bootstrap_in_child_environment(self):
        env = {"KEEP": "value", "__NGX_DISABLE_UPDATER": "0"}
        with patch.object(headless.sys, "platform", "win32"):
            self.assertEqual(headless.environment(env)["__NGX_DISABLE_UPDATER"], "1")
            self.assertEqual(headless.blender_options(env=env)["env"],
                             {"KEEP": "value", "__NGX_DISABLE_UPDATER": "1"})
        with patch.object(headless.sys, "platform", "linux"):
            self.assertEqual(headless.blender_options(env=env)["env"], env)
        self.assertEqual(env["__NGX_DISABLE_UPDATER"], "0")

    def test_windows_console_and_render_group_flags(self):
        if sys.platform == "win32":
            self.assertEqual(headless.options(), {"creationflags": 0x08000000})
            self.assertEqual(headless.options(group=True), {"creationflags": 0x08000200})
        with patch.object(headless.sys, "platform", "linux"):
            self.assertEqual(headless.options(), {})
            self.assertEqual(headless.options(group=True), {"start_new_session": True})

    def test_automation_background_switch_only_for_blender(self):
        for executable in (r"C:\Program Files\Blender\Blender.EXE", "blender", "custom-render.exe"):
            with self.subTest(executable=executable):
                command = [executable, "scene.blend", "--", "--background"]
                self.assertEqual(headless.command(command, blender="custom-render.exe"),
                                 [executable, "--background", *command[1:]])
                self.assertEqual(command, [executable, "scene.blend", "--", "--background"])
        already_background = ["blender.exe", "-b", "scene.blend"]
        self.assertEqual(headless.command(already_background), already_background)
        for executable in ("ffmpeg.exe", "python.exe"):
            self.assertEqual(headless.command([executable, "--version"]), [executable, "--version"])

    @unittest.skipUnless(sys.platform == "win32", "Windows process flags")
    def test_supervisor_applies_headless_policy_to_planned_argv(self):
        with (patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run,
              patch.object(plugins, "write_json") as write):
            plugins.supervise("result.json", ".", "blender.exe", "scene.blend", gpu=False)
        self.assertEqual(run.call_args.args[0], ["blender.exe", "--background", "scene.blend"])
        self.assertEqual(run.call_args.kwargs["creationflags"], 0x08000000)
        record = write.call_args.args[1]
        self.assertEqual(record["exit_code"], 7)
        self.assertEqual((record["resources"]["gpu_seconds"], record["resources"]["peak_vram_mib"]), (0, 0))
        self.assertIn("elapsed_seconds", record["resources"])


    def test_launch_only_change_preserves_pinned_storyboard_inputs(self):
        source = Path(headless.__file__).parent
        for filename, (_, previous_hashes) in headless._RENDER_SOURCE_UPGRADES.items():
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as directory:
                revised = Path(directory) / filename
                revised.write_bytes((source / filename).read_bytes())
                for previous in previous_hashes:
                    self.assertEqual(headless.render_source_hash(revised, previous), previous)
                revised.write_bytes(revised.read_bytes() + b"# Future renderer edit")
                self.assertNotEqual(headless.render_source_hash(revised, previous), previous)
