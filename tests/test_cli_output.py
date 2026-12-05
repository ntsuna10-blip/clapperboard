import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import __main__ as cli


def invoke(args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        status = cli.main(args)
    return status, stdout.getvalue(), stderr.getvalue()


class CliOutputTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.trace_dir = Path(directory.name)
        trace_patch = patch("clapperboard.cli_output.TRACE_DIR", self.trace_dir)
        trace_patch.start()
        self.addCleanup(trace_patch.stop)

    def test_preserves_native_json_and_wraps_explicit_machine_request(self):
        def native(args):
            self.assertEqual(args, ["--json"])
            print('{"status": "MISSING"}')
            return 1

        with patch("clapperboard.audit.main", native):
            status, out, err = invoke(["audit", "--json"])
            self.assertEqual((status, json.loads(out), err), (1, {"status": "MISSING"}, ""))
            status, out, err = invoke(["--json", "audit"])
        result = json.loads(out)
        self.assertEqual((status, err), (1, ""))
        self.assertEqual(result["result"], {"status": "MISSING"})
        self.assertEqual(result["exit_code"], 1)
        receipt = json.loads(Path(result["trace_receipt"]).read_text(encoding="utf-8"))
        self.assertEqual(receipt["trace_id"], result["trace_id"])
        self.assertEqual(receipt["command"], "audit")

    def test_existing_json_and_summary_are_separate_fields(self):
        def doctor(args):
            self.assertEqual(args, [])
            print('{"ok": true}')
            print("All tools available")
            return 0

        with patch("clapperboard.diagnose.doctor", doctor):
            status, out, err = invoke(["doctor", "--json"])
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(json.loads(out)["result"], {"ok": True})
        self.assertEqual(json.loads(out)["messages"], ["All tools available"])
        self.assertEqual(list(self.trace_dir.iterdir()), [])

    def test_operational_failure_retains_exit_status_and_trace(self):
        with patch("clapperboard.work.status", side_effect=ValueError("take not found")):
            status, out, err = invoke(["--json", "status", "my-work", "--take", "missing"])
        result = json.loads(out)
        self.assertEqual((status, err), (1, ""))
        self.assertIn("take not found", result["error"]["message"])
        receipt = Path(result["trace_receipt"]).read_text(encoding="utf-8")
        self.assertNotIn("my-work", receipt)
        self.assertNotIn("take not found", receipt)

    def test_end_of_options_leaves_literal_json_argument(self):
        with patch.object(cli, "_dispatch", return_value=0) as dispatch:
            status, out, err = invoke(["--json", "direct", "work", "--", "--json"])
        dispatch.assert_called_once_with(["direct", "work", "--", "--json"])
        self.assertEqual((status, err), (0, ""))
        self.assertTrue(json.loads(out)["ok"])

    def test_studio_publishes_readiness_before_server_returns(self):
        out, err = io.StringIO(), io.StringIO()
        with (redirect_stdout(out), redirect_stderr(err),
              patch("clapperboard.studio.StudioServer") as factory):
            server = factory.return_value.__enter__.return_value
            server.server_port = 12345

            def serving():
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(json.loads(err.getvalue()),
                                 {"event": "ready", "url": "http://127.0.0.1:12345/"})

            server.serve_forever.side_effect = serving
            self.assertEqual(cli.main(["--json", "studio", "work", "--port", "0"]), 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])


    def test_provider_policy_error_is_nonzero_without_calling_provider(self):
        from clapperboard.director_providers import ProviderPolicyError

        with patch("clapperboard.director.direct", side_effect=ProviderPolicyError("provider disabled")):
            status, out, err = invoke(["--json", "direct", "work"])
        self.assertEqual((status, err), (1, ""))
        result = json.loads(out)
        self.assertIn("provider disabled", result["error"]["message"])
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(json.loads(Path(result["trace_receipt"]).read_text(encoding="utf-8"))["command"],
                         "direct")
