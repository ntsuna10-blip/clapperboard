import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import visual, work, workflow_commands


class WorkflowCommandTests(unittest.TestCase):
    def test_local_object_info_uses_only_loopback_and_selected_classes(self):
        for url in ("http://example.com:8188", "http://127.0.0.1@example.com", "http://127.0.0.1:8188/prompt"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                workflow_commands.read_object_info("local", url)
        with patch("clapperboard.visual.request_json", return_value={"SaveImage": {}}) as request:
            self.assertEqual(workflow_commands.read_object_info("local", classes=["SaveImage"]), {"SaveImage": {}})
            request.assert_called_once_with("http://127.0.0.1:8188/object_info/SaveImage")

    def test_catalogue_can_use_a_configured_loopback_runtime(self):
        with (patch.dict("os.environ", {"CLAPPERBOARD_COMFYUI_URL": "http://localhost:9072"}),
              patch("clapperboard.visual.request_json", return_value={}) as request):
            workflow_commands.read_object_info("local", classes=["SaveImage"])
            request.assert_called_once_with("http://127.0.0.1:9072/object_info/SaveImage")

    def test_director_operations_are_decoded_as_json_not_executed(self):
        result = {"operations": [{"op": "set", "id": "5", "input": "denoise", "value": "0.4"},
                                 {"op": "add", "id": "6", "class_type": "PreviewImage", "inputs": "{}"}]}
        operations = workflow_commands._planner_operations(result)
        self.assertEqual(operations[0]["value"], 0.4)
        self.assertEqual(operations[1]["inputs"], {})
        self.assertEqual(result["operations"][0]["value"], "0.4")

    def test_local_cancel_is_scoped_to_the_run_and_never_submits_to_comfy(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            work.new("sample", "Sample", "1", "64x48", 24)
            run = workflow_commands._run_directory("sample", "opening")
            run.mkdir(parents=True)
            visual.save(run / "binding.json", {"work": "sample", "target": "local"})
            visual.save(run / "local-state.json", {"state": "RUNNING"})
            args = argparse.Namespace(work="sample", run_id="opening", workflow_action="cancel")
            result = workflow_commands.run_control(args)
            self.assertEqual(result["state"], "CANCEL_REQUESTED")
            with patch("clapperboard.visual.request_json") as request:
                with self.assertRaises(visual.WorkflowCancelled):
                    visual.run_workflow("http://127.0.0.1:8188", {}, run, 1, 10,
                                        cancelled=(run / "cancel.request").is_file)
                request.assert_not_called()

    def test_graph_edit_uses_validated_operations_before_saving(self):
        graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "old"}}}
        operations = [{"op": "set", "id": "1", "input": "filename_prefix", "value": "new"}]
        with (patch("clapperboard.workflow_commands.read_object_info", return_value={}),
              patch("clapperboard.workflow.apply", side_effect=ValueError("unsupported")),
              patch("clapperboard.workflow.save") as save):
            with self.assertRaisesRegex(ValueError, "unsupported"):
                workflow_commands.commit_operations("sample", graph, operations, "local")
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
