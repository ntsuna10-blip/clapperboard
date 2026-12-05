from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from clapperboard import cloud_visual, image_first, visual, work, workflow
from clapperboard.produce import sha256


class CloudVisualTests(unittest.TestCase):
    def test_cloud_catalogue_is_read_only_and_respects_work_opt_in(self):
        spec = {"work_id": "film", "external_providers": {"comfy-cloud": {
            "enabled": True, "allow_transfer": True, "work_limit": "100", "day_limit": "20"}}}
        client = Mock()
        client.object_info.return_value = {"SaveImage": {"output_node": True}}
        self.assertEqual(cloud_visual.object_info(spec, ["SaveImage"], client=client),
                         client.object_info.return_value)
        client.object_info.assert_called_once_with(["SaveImage"])
        with self.assertRaisesRegex(ValueError, "permission"):
            cloud_visual.object_info({"work_id": "film"}, ["SaveImage"], client=client)
        client.submit.assert_not_called()

    def test_asset_binding_rejects_unstaged_paths_and_non_file_fields(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input").mkdir()
            staged = root / "input" / "reference.png"
            staged.write_bytes(b"reference")
            unrelated = root / "unrelated.png"
            unrelated.write_bytes(b"unrelated")
            graph = {"1": {"class_type": "LoadImage", "inputs": {"image": "reference.png"}}}
            bindings = cloud_visual.input_bindings(graph, root)
            self.assertEqual(bindings, {("1", "image"): staged})
            with self.assertRaisesRegex(ValueError, "staged"):
                cloud_visual._checked_inputs(graph, root, {("1", "image"): unrelated})
            with self.assertRaisesRegex(ValueError, "staged"):
                cloud_visual._checked_inputs(graph, root, {("1", "other"): staged})
            graph["1"]["inputs"]["image"] = ["2", 0]
            with self.assertRaisesRegex(ValueError, "staged"):
                cloud_visual.input_bindings(graph, root)

    def test_comfy_template_lookup_uses_only_safe_catalogue_ids_and_filters(self):
        catalogue = [{"title": "Audio", "templates": [
            {"name": "ambient_rain", "title": "Rain ambience"},
            {"name": "music", "title": "Music cue"},
            {"name": "../unsafe", "title": "Rain"}]}]
        with patch.object(cloud_visual, "_template_index", return_value=catalogue):
            result = cloud_visual.templates("rain")
        self.assertEqual([item["id"] for item in result["templates"]], ["ambient_rain"])
        self.assertEqual(result["templates"][0]["workflow_url"], cloud_visual.TEMPLATES + "ambient_rain.json")

    def test_image_first_switches_backend_with_only_this_works_references(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            root = Path(directory)
            film = root / "runs" / "works" / "film"
            film.mkdir(parents=True)
            reference = film / "reference.png"
            reference.write_bytes(b"test-reference")
            args = Namespace(python=root / "not-installed.exe", timeout=1)
            remote = {"outputs": [{"path": "image-01.png", "sha256": "test"}],
                      "cloud": {"models": {"unet": "test.safetensors"}, "job_id": "test-job"}}
            graph = lambda names: ({"1": {"class_type": "LoadImage", "inputs": {"image": names[0]}}}, "2")
            spec = {"work_id": "film", "visual_backend": "comfy-cloud"}
            other = root / "unrelated.png"
            other.write_bytes(b"unrelated")
            with patch.object(cloud_visual, "execute", return_value=remote) as client:
                with self.assertRaisesRegex(ValueError, "authorized work"):
                    image_first.execute(args, film / "run", {}, [{"path": str(other), "sha256": sha256(other)}],
                                        graph, {"seed": 17}, spec=spec)
                client.assert_not_called()
                result = image_first.execute(args, film / "run", {"unet": "diffusion_models/test.safetensors"},
                    [{"path": str(reference), "sha256": sha256(reference)}], graph, {"seed": 17}, spec=spec)
            self.assertEqual(result["engine"], "comfy-cloud")
            self.assertEqual(result["cloud"]["job_id"], "test-job")
            self.assertEqual(client.call_args.kwargs["inputs"], {("1", "image"): film / "run/input/reference-00.png"})

    def test_cloud_preflight_can_stop_before_budget_reservation_and_upload(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            root = Path(directory)
            run = root / "runs" / "works" / "film" / "cloud"
            run.mkdir(parents=True)
            spec = {"work_id": "film", "external_providers": {"comfy-cloud": {
                "enabled": True, "allow_transfer": True, "work_limit": "100", "day_limit": "20",
                "max_job_credits": "10"}}}
            graph = {"1": {"class_type": "UnavailableExtension", "inputs": {}}}
            client = Mock()
            client.object_info.return_value = {}
            validator = Mock(return_value={"valid": False, "unsupported": ["UnavailableExtension"], "errors": []})
            with patch.object(workflow, "validate", validator):
                with self.assertRaisesRegex(ValueError, "UnavailableExtension: unsupported"):
                    cloud_visual.execute(spec, run, graph, "1", 1, client=client)
            validator.assert_called_once_with(graph, {}, require_output=True, uploads=())
            client.submit.assert_not_called()
            self.assertFalse((root / "runs" / "external-usage" / "ledger.json").exists())

    def test_unauthorized_budget_does_not_read_catalogue_or_submit(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            client = Mock()
            with self.assertRaisesRegex(ValueError, "permission"):
                cloud_visual.execute({"work_id": "film"}, Path(directory), {}, "1", 1, client=client)
            client.object_info.assert_not_called()
            client.submit.assert_not_called()

    def test_cloud_video_uses_receipted_container_and_the_same_recovery_path(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            root = Path(directory)
            run = root / "runs" / "works" / "film" / "cloud"
            run.mkdir(parents=True)
            spec = {"work_id": "film", "external_providers": {"comfy-cloud": {
                "enabled": True, "allow_transfer": True, "work_limit": "100", "day_limit": "20",
                "max_job_credits": "10"}}}
            graph = {"3": {"class_type": "VideoFixture", "inputs": {}},
                     "4": {"class_type": "SaveVideo", "inputs": {"video": ["3", 0]}}}
            client = Mock()
            client.object_info.return_value = {
                "VideoFixture": {"input": {"required": {}}, "output": ["VIDEO"]},
                "SaveVideo": {"input": {"required": {"video": ["VIDEO"]}}, "output_node": True, "output": []},
            }
            client.submit.return_value = {"status": "queued"}
            client.status.return_value = {"status": "succeeded", "job_id": "job-1",
                "outputs": [{"type": "video", "content_type": "video/mp4", "node_id": "4", "id": "a"}]}
            def download(_intent, path, **options):
                path.write_bytes(b"video fixture")
                return {"sha256": sha256(path)}
            client.download.side_effect = download
            result = cloud_visual.execute(spec, run, graph, "4", 1, kind="video", client=client)
            self.assertEqual(result["outputs"][0]["path"], "video-01.mp4")
            self.assertEqual(result["cloud"]["cost"],
                             {"currency": "credits", "actual_credits": None, "reserved_credits": "10",
                              "status": "unconfirmed"})
            self.assertEqual(client.download.call_args.kwargs["kind"], "video")
            self.assertEqual(cloud_visual.execute(spec, run, graph, "4", 1, kind="video", client=client), result)
            client.submit.assert_called_once()

    def test_existing_cloud_intent_reconciles_and_downloads_without_submission(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            root = Path(directory)
            (root / cloud_visual.INTENT).write_text("{}", encoding="utf-8")
            client = Mock()
            client.status.return_value = {"status": "succeeded", "job_id": "job-1",
                                          "outputs": [{"type": "image", "node_id": "9", "id": "a"}]}
            spec = {"work_id": "film", "external_providers": {"comfy-cloud": {
                "enabled": True, "allow_transfer": True, "work_limit": "100", "day_limit": "20"}}}

            def download(_intent, path, **options):
                path.write_bytes(b"test output")
                return {"sha256": sha256(path)}

            client.download.side_effect = download
            result = cloud_visual.execute(spec, root, {"9": {}}, "9", 1, client=client)
            self.assertEqual(result["cloud"]["job_id"], "job-1")
            self.assertIsNone(result["cloud"]["cost"]["actual_credits"])
            self.assertEqual(cloud_visual.execute(spec, root, {"9": {}}, "9", 1, client=client), result)
            client.submit.assert_not_called()
            client.status.assert_called_once()
            client.download.assert_called_once()
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                cloud_visual.execute(spec, root, {"9": {"new": True}}, "9", 1, client=client)
