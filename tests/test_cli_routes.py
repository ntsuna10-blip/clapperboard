import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from clapperboard.__main__ import COMMANDS, main


MALFORMED_OPTION = "--clapperboard-route-scan-unknown-option"
# These context routes select a separate parser before argparse reads any arguments.
MANUAL_ROUTES = (("context", "impact"), ("context", "resolve"))


class ParserCaptured(BaseException):
    """Stop parser discovery before invoking the command handler's operations."""

    def __init__(self, parser):
        self.parser = parser


def capture_parser(route):
    def capture(parser, *args, **kwargs):
        raise ParserCaptured(parser)

    with (
        patch.object(argparse.ArgumentParser, "parse_args", capture),
        patch.object(argparse.ArgumentParser, "parse_intermixed_args", capture),
    ):
        try:
            main(list(route))
        except ParserCaptured as captured:
            return captured.parser
    raise AssertionError(f"No argparse parser for route {route!r}")


def parser_routes(parser, route):
    yield route
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from parser_routes(child, (*route, name))


def discover_routes():
    routes = set(parser_routes(capture_parser(()), ()))
    group_routes = [(name,) for name in COMMANDS]
    for route in (*group_routes, *MANUAL_ROUTES):
        routes.update(parser_routes(capture_parser(route), route))
    return sorted(routes)


@dataclass(frozen=True)
class Invocation:
    exit_code: int
    stdout: str
    stderr: str


def invoke(*args):
    with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
        try:
            exit_code = main(list(args))
        except SystemExit as exc:
            exit_code = exc.code
    return Invocation(exit_code, stdout.getvalue(), stderr.getvalue())


class TestCLIRoutes(unittest.TestCase):
    def test_native_visual_command_without_optional_knowledge_directory(self):
        with tempfile.TemporaryDirectory() as missing, patch("clapperboard.visual.CONFIG", Path(missing)):
            result = invoke("visual", "workflow", "routes", "--capability", "audio_foley")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertIn("audio_foley", json.loads(result.stdout))

    @classmethod
    def setUpClass(cls):
        cls.routes = discover_routes()

    def setUp(self):
        trace_dir = tempfile.TemporaryDirectory()
        self.addCleanup(trace_dir.cleanup)
        trace_patch = patch("clapperboard.cli_output.TRACE_DIR", Path(trace_dir.name))
        trace_patch.start()
        self.addCleanup(trace_patch.stop)

    def assert_json_result(self, result, *, ok, exit_code):
        self.assertEqual(result.exit_code, exit_code)
        self.assertEqual(result.stderr, "")
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            self.fail(f"Expected one JSON object on stdout: {exc}")
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["schema"], "clapperboard-cli/1")
        self.assertIs(payload["ok"], ok)
        self.assertEqual(payload["exit_code"], exit_code)
        return payload

    def test_help_for_every_route(self):
        for route in self.routes:
            with self.subTest(route=route):
                help_text = invoke(*route, "--help")
                self.assertEqual(help_text.exit_code, 0)
                self.assertEqual(help_text.stderr, "")
                usage = "usage: " + " ".join(("clapperboard", *route))
                self.assertTrue(help_text.stdout.startswith(usage))

                machine_help = self.assert_json_result(invoke("--json", *route, "--help"), ok=True, exit_code=0)
                self.assertEqual(machine_help["result"], help_text.stdout)
                self.assertNotIn("trace_id", machine_help)

    def test_malformed_arguments_for_every_route(self):
        for route in self.routes:
            with self.subTest(route=route):
                human_error = invoke(*route, MALFORMED_OPTION)
                self.assertEqual(human_error.exit_code, 2)
                self.assertEqual(human_error.stdout, "")
                self.assertIn("usage: ", human_error.stderr)

                machine_error = self.assert_json_result(invoke("--json", *route, MALFORMED_OPTION), ok=False, exit_code=2)
                self.assertIsNone(machine_error["result"])
                self.assertEqual(machine_error["error"]["kind"], "usage")
                self.assertEqual(machine_error["error"]["message"], human_error.stderr.strip())
