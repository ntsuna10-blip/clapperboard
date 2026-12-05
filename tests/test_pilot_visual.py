import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce, work
from test_work_manifest import install_dimension_manifest


class TestPilotVisualReference(unittest.TestCase):
    def test_pilot_pins_an_adopted_reference_and_rejects_changes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)):
            root = Path(tmp)
            image = root / "reference.png"
            image.write_bytes(b"reference")
            receipt = root / "receipt.json"
            saved = {"outputs": [{"path": image.name, "sha256": produce.sha256(image)}],
                     "decision": {"state": "MODIFY", "note": "review", "locks": {}}}
            produce.write_json(receipt, saved)
            install_dimension_manifest()
            take = work.run_dir("dimension-zero", "test")
            args = ["pilot", "dimension-zero", "--take", "test"]
            reference_args = ["--visual-receipt", str(receipt)]
            tools = dict.fromkeys(("python", "blender", "browser", "three", "device", "samples"), "test")

            tools["device"] = "CPU"

            def fake_process(cmd, **kwargs):
                if cmd[0] == "git":
                    return subprocess.CompletedProcess(cmd, 0, stdout="")
                if cmd[5] == "init":
                    take.mkdir(parents=True)
                    (take / "run.json").write_text("{}")
                else:
                    pilot_dir = take / "pilot"
                    pilot_dir.mkdir()
                    (pilot_dir / "real_1.png").write_bytes(b"still")
                return subprocess.CompletedProcess(cmd, 0)

            def fake_produce(run):
                (run.dir / run.job["outputs"]["video"]).write_bytes(b"reel")
                return run.receipt({"frames": {}}, {}, {"pass": True, "checks": {}})

            with (patch.object(work, "tools", return_value=tools),
                  patch.object(work.subprocess, "run", side_effect=fake_process) as run_process,
                  patch.object(work, "contact_sheet"),
                  patch.object(produce, "run", return_value="ffmpeg test version"),
                  patch.object(produce.Run, "produce", fake_produce),
                  contextlib.redirect_stdout(io.StringIO()),
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(produce.main(args + reference_args), 1)
                saved["decision"]["state"] = "ADOPT"
                produce.write_json(receipt, saved)
                self.assertEqual(produce.main(args + reference_args +
                                              ["--visual-receipt-sha256", "0" * 64]), 1)
                original = image.read_bytes()
                image.write_bytes(b"changed")
                self.assertEqual(produce.main(args + reference_args), 1)
                self.assertFalse(take.exists())
                run_process.assert_not_called()

                image.write_bytes(original)
                self.assertEqual(produce.main(args + reference_args +
                                              ["--visual-receipt-sha256", produce.sha256(receipt)]), 0)
                config = json.loads((take / "render_config.visual.json").read_bytes())
                reel = root / "runs" / "dimension-zero-test-pilot-reel" / "receipt.json"
                self.assertEqual(config, json.loads(reel.read_bytes())["inputs"]["visual_reference"])
                self.assertEqual(config["sha256"], produce.sha256(receipt))
                self.assertEqual(config["decision"], saved["decision"])
                self.assertEqual(config["outputs"][0]["sha256"], produce.sha256(image))

                saved["decision"]["note"] = "changed after pilot"
                produce.write_json(receipt, saved)
                run_process.reset_mock()
                self.assertEqual(produce.main(args), 1)
                run_process.assert_not_called()
