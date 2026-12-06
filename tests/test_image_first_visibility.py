import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from clapperboard import director_providers, image_first, observed, observed_worker, pilot_visibility, visual, work
from clapperboard.produce import ProduceError, sha256, write_json


class EndpointVisibilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.mock(work, "ROOT", self.root)
        self.name, self.take = "subject-test", "klein"
        work.new(self.name, "Two views of a runner", "1", "32x32", 24)
        self.spec = work.manifest(self.name)
        self.batch = image_first.batch_directory(self.name, self.take)
        shot_dir = self.batch / "near"
        shot_dir.mkdir(parents=True)
        self.plan = {"objects": [{"id": "runner"}], "shots": [{"id": "near", "description": "A runner at the center",
            "start": 0, "end": 24, "visible_subjects": [{"id": "runner", "min_area": 0.1, "min_contrast": 0.2}]}]}
        plan_path = self.root / "plan.json"
        write_json(plan_path, self.plan)
        self.inputs = {"scene_sha256": "scene", "plan": str(plan_path), "plan_sha256": sha256(plan_path),
                       "config": {"plugins": {"renderer": {"shots": [{"id": "near"}]}}}}
        self.pilot = {"work": self.name, "take": self.take, "shots": [{"shot": "near", "endpoints": {}}]}
        guide = {"shot": "near", "scene": {"sha256": "scene"},
                 "scene_plan": {"sha256": sha256(plan_path)}, "outputs": {}}
        self.refs = {}
        for label, frame, color in (("start", 0, 255), ("end", 23, 210)):
            path = shot_dir / (label + ".png")
            image = Image.new("RGB", (32, 32))
            image.paste((color, color, color), (8, 8, 24, 24))
            image.save(path)
            ref_path = shot_dir / (label + ".json")
            write_json(ref_path, {"references": [{"purpose": visual.CONTROL_VISUAL, "sha256": label}]})
            self.refs[ref_path] = {"path": str(path), "sha256": sha256(path), "receipt_sha256": sha256(ref_path)}
            self.pilot["shots"][0]["endpoints"][label] = str(ref_path)
            guide["outputs"][label] = {"frame": frame, "sha256": label}
        guide_path = shot_dir / "control-receipt.json"
        write_json(guide_path, guide)
        write_json(shot_dir / "control.json", {"sha256": sha256(guide_path)})
        self.pilot["shots"][0]["control"] = str(guide_path)
        write_json(self.batch / "pilot.json", self.pilot)
        write_json(self.batch / "request.json", self.inputs)
        self.mock(image_first, "batch_inputs", return_value=self.inputs)
        self.mock(image_first, "motion_reference", side_effect=lambda p, *_: self.refs[p])
        self.control_dir = work.run_dir(self.name, "control")
        self.control_dir.mkdir(parents=True)
        write_json(self.control_dir / "pilot-reel.job.json", {})
        self.cfg = {"plugins": {"renderer": {"name": "blender-storyboard", "scene": {"sha256": "scene"},
                    "scene_plan": {"sha256": sha256(plan_path)}, "blender": {"path": "blender"}}}}
        self.mock(work, "renderer_config", return_value=self.cfg)
        self.mock(work, "verify_storyboard")
        self.mock(pilot_visibility, "require", return_value={"near":"middle-only"})
        self.session = self.mock(director_providers, "Session", autospec=True).return_value
        self.session.task_provider.return_value = director_providers.BASALT
        self.decision = "ADOPT"
        self.session.perform.side_effect = self.vision
        self.observer = self.mock(observed, "main", side_effect=self.observe)

    def mock(self, obj, key, *args, **kwargs):
        managed = patch.object(obj, key, *args, **kwargs)
        self.addCleanup(managed.stop)
        return managed.start()

    def vision(self, _, req, schema, **options):
        self.assertEqual(options.get("stage"), "shot_review")
        image = req["review_images"]["pilot"]
        self.session.last_provider = {"name": director_providers.BASALT,
            "sent_images": {"pilot": {"source_sha256": image["sha256"]}}}
        self.session.stage_routes = {"shot_review": {"provider": director_providers.BASALT, "reason": "primary_director"}}
        result = {"decision": self.decision, "reason": "The runner is centered."}
        if self.decision == "ADOPT":
            result["boxes"] = {"runner": [0.25, 0.25, 0.75, 0.75]}
        return result

    def observe(self, args):
        frames, output, _, seed_file, _, _ = map(str, args)
        path = Path(output)
        path.mkdir()
        req = {"frames": frames, "frames_sha256": sha256(Path(frames)), "track_seeds": visual.load(Path(seed_file)),
               "provider": {"name": observed.BUILTIN, "worker_sha256": sha256(Path(observed_worker.__file__))}}
        write_json(path / "request.json", req)
        mask_path = path / "mask.png"
        m = Image.new("L", (32, 32))
        m.paste(255, (8, 8, 24, 24))
        m.save(mask_path)
        row, = visual.load(Path(frames))
        track = {"seed_id": "runner", "mask": mask_path.name, "mask_sha256": sha256(mask_path)}
        write_json(path / "detections.json", {"schema": "clapperboard-observed-tracks/1",
                   "frames": [row | {"tracks": [track]}], "request_sha256": sha256(path / "request.json"),
                   "model_sha256_manifest": observed_worker.PINS["sam2.1-hiera-tiny"]})

    def test_actual_endpoint_proofs_bind_each_pixel_source_and_recheck_masks(self):
        reviewed = image_first.review_visibility(self.name, self.take)
        self.assertTrue(reviewed["near"]["accepted"])
        results = reviewed["near"]["endpoints"]
        self.assertNotEqual(results["start"]["vision_receipt"], results["end"]["vision_receipt"])
        self.assertEqual(results["end"]["subjects"]["runner"]["area_fraction"], 0.25)
        self.assertEqual(self.observer.call_count, 2)
        self.assertEqual(image_first._require_endpoint_visibility(self.name, self.take, self.batch,
                                                                 self.inputs, self.pilot), reviewed)
        self.assertEqual(self.session.perform.call_count, 2)
        next(self.batch.rglob("mask.png")).write_bytes(b"changed")
        with self.assertRaisesRegex(ProduceError, "mask"):
            image_first._require_endpoint_visibility(self.name, self.take, self.batch, self.inputs, self.pilot)

    def test_control_alone_cannot_launch_wan_and_revise_blocks(self):
        launch = self.mock(image_first, "generate_shot_video")
        self.cfg["plugins"]["renderer"]["scene_plan"]["sha256"] = "different"
        with self.assertRaisesRegex(ProduceError, "differ"):
            image_first.review_visibility(self.name, self.take, control_take="control")
        self.cfg["plugins"]["renderer"]["scene_plan"]["sha256"] = self.inputs["plan_sha256"]
        with self.assertRaisesRegex(ProduceError, "pilot-visibility"):
            image_first.render_batch(self.name, self.take)
        self.decision = "REVISE"
        reviewed = image_first.review_visibility(self.name, self.take)
        self.assertFalse(reviewed["near"]["accepted"])
        with self.assertRaisesRegex(ProduceError, "requires revision"):
            image_first.render_batch(self.name, self.take)
        launch.assert_not_called()
        self.observer.assert_not_called()
