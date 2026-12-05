import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from clapperboard import ai_review, visual
from clapperboard.__main__ import COMMANDS, main


class TestCLIHelp(unittest.TestCase):
    def help_output(self, *route):
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as exit:
            main([*route, "--help"])
        self.assertEqual(exit.exception.code, 0)
        return output.getvalue()

    def test_root_lists_each_delegated_command_once(self):
        rows = self.help_output().splitlines()
        for command in (*COMMANDS, "produce", "new", "direct", "pilot", "render",
                        "status", "cancel", "review", "approve", "deliver"):
            with self.subTest(command=command):
                self.assertEqual(sum(row == f"    {command}" or row.startswith(f"    {command} ") for row in rows), 1)

    def test_nested_help_uses_the_command_parser(self):
        for route, option in (
            (("visual", "shot-video"), "--mid-image-receipt"),
            (("ai-review", "preflight"), "--verify-model-hash"),
            (("director", "delegate"), "scene_plan"),
            (("context", "resolve"), " REF"),
            (("mesh", "generate"), "--model-revision"),
        ):
            with self.subTest(route=route):
                output = self.help_output(*route)
                self.assertIn("usage: clapperboard " + " ".join(route), output)
                self.assertIn(option, output)

    def test_module_aliases_forward_arguments_and_status(self):
        for command, module, handler in (("visual", visual, "cli"), ("ai-review", ai_review, "main")):
            with self.subTest(command=command), patch.object(module, handler, return_value=7) as run:
                self.assertEqual(main([command, "subcommand", "--flag"]), 7)
                run.assert_called_once_with(["subcommand", "--flag"])
