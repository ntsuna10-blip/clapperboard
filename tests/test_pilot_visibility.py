import json
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from clapperboard import (director_providers, director_receipts, pilot_observed, pilot_visibility,
                          plugins, retained_shots, work)
from clapperboard.produce import ProduceError, digest, sha256, write_json


class PilotVisibilityGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.mock(work, "ROOT", self.root)
        self.work_id, self.take = "optical-test", "test-take"
        manifest = Path(work.new(self.work_id, "A runner approaches a marker.", "1", "32x24", 24)["manifest"])
        self.spec = json.loads(manifest.read_bytes())
        self.spec["production"] = {"renderer": plugins.STORYBOARD}
        write_json(manifest, self.spec)
        self.run = work.run_dir(self.work_id, self.take)
        self.output = work.renderer_work_dir(self.run)
        (self.output / "pilot").mkdir(parents=True)
        write_json(self.run / "pilot-reel.job.json", {})
        scene = {"objects": [{"id": "runner"}], "shots": [
            {"id": name, "description": "The runner approaches.", "visible_subjects": [
                {"id": "runner", "min_area": area, "min_contrast": contrast}]}
            for name, area, contrast in (("distant", 0.02, 0.03), ("near", 0.3, 0.2))]}
        plan = manifest.with_name("scene_plan.json")
        write_json(plan, scene)
        shots = [{"id": shot["id"], "cache_key": shot["id"], "start_frame": i * 12, "end_frame": i * 12 + 11}
                 for i, shot in enumerate(scene["shots"])]
        self.identity = {"name": plugins.STORYBOARD, "scene_plan": {"path": str(plan), "sha256": sha256(plan)},
                         "shots": shots, "render_quality": {"effective_device": "CPU"}}
        self.config = {"plugins": {"renderer": self.identity}}
        self.config["spec_sha256"] = digest(self.spec)
        write_json(self.run / "render_config.json", self.config)
        for i in range(2):
            self.set_image(i, (120 + i, 50, 10))
        self.decisions = {"distant": "ADOPT", "near": "ADOPT"}
        self.measurements = {"distant": {"runner": {"area_fraction": 0.02, "contrast": 0.03}},
                             "near": {"runner": {"area_fraction": 0.3, "contrast": 0.2}}}
        self.observer = self.mock(pilot_observed, "measure", side_effect=self.observe)
        session_class = self.mock(director_providers, "Session", autospec=True)
        self.session = session_class.return_value
        self.session.task_provider.return_value = director_providers.BASALT
        self.session.perform.side_effect = self.vision
        self.mock(work, "tools", return_value={"blender": "blender"})
        self.mock(work, "external_plan", return_value=(self.config, plugins.Plan(["blender"], self.output)))
        # Planning and input verification are covered by the real-render suite; these tests gate visibility.
        self.mock(work, "verify_storyboard", return_value=self.config["plugins"])
        self.mock(work, "process_started", return_value=1)
        self.launch = self.mock(work.subprocess, "Popen")
        self.launch.return_value.pid = 123

    def mock(self, obj, name, *args, **kwargs):
        replace = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(replace.stop)
        return replace.start()

    def set_image(self, i, color):
        shot = self.identity["shots"][i]
        middle = (shot["start_frame"] + shot["end_frame"]) // 2
        still = self.output / "pilot" / f"shot_{i:04}.png"
        Image.new("RGB", (32, 24), color).save(still)
        cache = self.output / "cache" / shot["cache_key"] / f"{middle}.png"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(still.read_bytes())
        cache.with_suffix(".png.sha256").write_text(sha256(still), encoding="utf-8")

    def observe(self, run, config, frames, blender, *, cached_only):
        frame, = frames
        self.assertEqual(sha256(Path(frame["path"])), frame["sha256"])
        self.assertEqual(frame["subjects"], {"runner": ["runner"]})
        name = frame["shot"]
        return {name: self.measurements[name]}

    def vision(self, task, request, schema, **kwargs):
        self.assertEqual(kwargs.get("stage"), "shot_review")
        name = json.loads(request["messages"][1]["content"])["shot"]
        evidence = request["review_images"]["pilot"]
        self.session.last_provider = {"name": director_providers.BASALT,
                                      "sent_images": {"pilot": {"source_sha256": sha256(Path(evidence["path"]))}}}
        self.session.stage_routes = {"shot_review": {"provider": director_providers.BASALT, "reason": "primary_director"}}
        return {"decision": self.decisions[name], "reason": "Visible outline against the background."}

    def review(self, **kwargs):
        return pilot_visibility.inspect(self.work_id, self.take, self.run, self.config, self.spec, "blender", **kwargs)

    def assert_render_blocked(self, reason):
        with self.assertRaisesRegex((ProduceError, ValueError), reason):
            work.render(self.work_id, self.take)
        self.launch.assert_not_called()
        self.assertFalse((self.run / "render.launch.json").exists())

    def test_render_reuses_verified_pixels_and_completed_reviews(self):
        reviews = self.review()
        self.assertTrue(all(row["accepted"] for row in reviews.values()))
        count = self.session.perform.call_count
        launch = work.render(self.work_id, self.take)
        self.assertEqual(launch["pilot_visibility"], {name: row["receipt"] for name, row in reviews.items()})
        self.assertEqual(self.session.perform.call_count, count)
        self.assertTrue(all(call.kwargs["cached_only"] for call in self.observer.call_args_list[-2:]))
        self.launch.assert_called_once()

    def test_qwen_revise_blocks_visible_subject(self):
        self.decisions["distant"] = "REVISE"
        rows = self.review()
        self.assertTrue(all(row["observed_pass"] for row in rows.values()))
        self.assert_render_blocked("distant")

    def test_failed_area_or_contrast_blocks_qwen_adoption(self):
        for metric, value in (("area_fraction", 0.299), ("contrast", 0.199)):
            with self.subTest(metric=metric):
                near = self.measurements["near"]["runner"]
                before = near[metric]
                near[metric] = value
                rows = self.review()
                self.assertTrue(rows["distant"]["accepted"])
                self.assertEqual(rows["near"]["vision"]["decision"], "ADOPT")
                self.assertFalse(rows["near"]["observed_pass"])
                self.assert_render_blocked("near")
                near[metric] = before

    def test_missing_or_changed_evidence_prevents_launch(self):
        self.assert_render_blocked("before render")
        self.session.perform.assert_not_called()
        self.review()
        original = self.observer.side_effect
        self.observer.side_effect = ProduceError("Pilot observation is missing for these inputs")
        self.assert_render_blocked("observation is missing")
        self.observer.side_effect = original
        self.set_image(0, (0, 0, 0))
        self.assert_render_blocked("before render")
        self.assertEqual(self.session.perform.call_count, 2)

    def test_cached_verdict_must_attest_to_the_reviewed_image(self):
        key = self.review()["distant"]["receipt"]
        path = director_receipts.attempt_directory(self.work_id, key) / "receipt.json"
        receipt = json.loads(path.read_bytes())
        receipt["report"]["provenance"]["sent_images"]["pilot"]["source_sha256"] = "0" * 64
        receipt["result_sha256"] = digest([receipt["plan"], receipt["report"]])
        write_json(path, receipt)
        self.assert_render_blocked("stale or mismatched")

    def test_review_of_changed_shots_cannot_release_unreviewed_retained_shot(self):
        origin = deepcopy(self.identity)
        self.identity["retained"] = {"shots": {"distant": {}}}
        write_json(self.run / "render_config.json", self.config)
        self.mock(retained_shots, "shot_sources", return_value={"distant": origin})
        changed = self.review(shot_ids=["near"])
        self.assertTrue(changed["near"]["accepted"])
        self.assert_render_blocked("distant")
        self.assertEqual(self.session.perform.call_count, 1)

    def retain_distant(self, take, parent):
        old_run, old_config = self.run, deepcopy(self.config)
        write_json(old_run / "render_config.json", old_config)
        self.take = take
        self.run = work.run_dir(self.work_id, take)
        shutil.copytree(old_run, self.run)
        self.output = work.renderer_work_dir(self.run)
        reference = old_config["plugins"]["renderer"].get("retained", {}).get("shots", {}).get("distant")
        if reference is None:
            frame = old_run / "renderer-work/pilot/shot_0000.png"
            receipt = old_run / "pilot-proof.json"
            write_json(receipt, {"plugins": old_config["plugins"], "inputs": {"frames": {
                "files_sha256": [{"frame": str(frame), "sha256": sha256(frame)}]}}})
            reference = {"receipt": str(receipt), "receipt_sha256": sha256(receipt),
                         "still": str(frame), "still_sha256": sha256(frame)}
        self.identity["retained"] = {"take": parent, "shots": {"distant": reference}}

    def test_two_hop_retained_gate_uses_existing_verdict_and_verified_mask(self):
        # The review was issued on an intermediate composite, not on the originating pilot.
        self.retain_distant("reviewed", self.take)
        reviewed = self.review(shot_ids=["distant"])["distant"]
        reviewed_run = self.run
        self.retain_distant("intermediate", self.take)
        self.retain_distant("final", self.take)

        def historical_mask(run, *args, **kwargs):
            self.assertTrue(kwargs["cached_only"])
            if run != reviewed_run:
                raise pilot_observed.MissingObservation("No mask here")
            return self.observe(run, *args, **kwargs)

        self.observer.side_effect = historical_mask
        result = self.review(shot_ids=["distant"], cached_only=True)["distant"]
        self.assertTrue(result["accepted"])
        self.assertEqual((result["receipt"], result["review_take"]), (reviewed["receipt"], "reviewed"))
        self.assertEqual(self.session.perform.call_count, 1)
        self.observer.side_effect = ProduceError("Altered mask")
        with self.assertRaisesRegex(ProduceError, "Altered mask"):
            self.review(shot_ids=["distant"], cached_only=True)

    def test_retention_cannot_upgrade_a_rejection_or_reuse_changed_pixels(self):
        self.decisions["distant"] = "REVISE"
        rejected = self.review(shot_ids=["distant"])["distant"]
        self.retain_distant("retained", self.take)
        result = self.review(shot_ids=["distant"], cached_only=True)["distant"]
        self.assertEqual(result["receipt"], rejected["receipt"])
        self.assertFalse(result["accepted"])
        self.set_image(0, (127, 0, 0))
        with self.assertRaisesRegex(ProduceError, "pixels or origin changed"):
            self.review(shot_ids=["distant"], cached_only=True)
        self.assertEqual(self.session.perform.call_count, 1)

    def test_missing_historical_masks_are_measured_in_the_new_take_only(self):
        self.review(shot_ids=["distant"])
        self.retain_distant("copied", self.take)

        def no_cached_mask(run, *args, **kwargs):
            if kwargs["cached_only"]:
                raise pilot_observed.MissingObservation("Missing index")
            self.assertEqual(run, self.run)
            return self.observe(run, *args, **kwargs)

        self.observer.side_effect = no_cached_mask
        with self.assertRaises(pilot_observed.MissingObservation):
            self.review(shot_ids=["distant"], cached_only=True)
        self.assertTrue(self.review(shot_ids=["distant"])["distant"]["accepted"])
        self.assertEqual(self.session.perform.call_count, 1)
