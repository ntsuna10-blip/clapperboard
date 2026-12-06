import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import assemble, director_receipts, image_first, object_continuity, scoped_visual, shot_review, visual, work
from clapperboard.produce import sha256


class ScopedMotionTests(unittest.TestCase):
    def test_only_shot_bound_t2_and_zero_outside_delta_are_admissible(self):
        binding = {"work": "film", "shot": "s6", "first": 240, "frames": 36}
        checksum = "a" * 64
        key = "b" * 64
        summary = {"id": "s6", "status": "PASS", "metrics": {"outside_mask_delta": 0}}
        report = {"status": "COMPLETE", "T0": [summary],
                  "decisions": [{"id": "s6", "decision": "ADOPT"}],
                  "T2": {"key": "c" * 64}}
        receipt = {"work": "film", "task": "review_cascade", "report": report}
        with patch("clapperboard.director_receipts.key", return_value=key) as signature, \
             patch("clapperboard.director_receipts.load", return_value=receipt):
            self.assertEqual(scoped_visual.motion_approval(binding, checksum, key), "c" * 64)
            self.assertIn("s6", signature.call_args.args[2]["note"])
            self.assertEqual(signature.call_args.args[2]["candidates"], [{"id": "s6", "sha256": checksum}])
            summary["metrics"]["outside_mask_delta"] = 1
            with self.assertRaisesRegex(ValueError, "outside"):
                scoped_visual.motion_approval(binding, checksum, key)
            summary["metrics"]["outside_mask_delta"] = 0
            report["decisions"][0]["decision"] = "REVISE"
            with self.assertRaisesRegex(ValueError, "ADOPT"):
                scoped_visual.motion_approval(binding, checksum, key)
            report["decisions"][0]["decision"] = "ADOPT"
            signature.return_value = "d" * 64
            with self.assertRaisesRegex(ValueError, "binding"):
                scoped_visual.motion_approval(binding, checksum, key)

    def test_rejects_even_one_changed_pixel_outside_authored_scope(self):
        original = bytes(12)
        okay = b"\x01\x02\x03" + bytes(9)
        mask = bytes((255, 0, 0, 0))
        scoped_visual.verify_motion_pixels(original, okay, mask)
        with self.assertRaisesRegex(ValueError, "outside"):
            scoped_visual.verify_motion_pixels(original, okay[:-1] + b"\x01", mask)


    def test_assembly_admits_the_reviewed_scoped_take_and_rechecks_the_receipt(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            work_id, shot_id = "film", "insert"
            created = work.new(work_id, "A cup moves", "0.5", "64x48", 4)
            strategy = {"mode": "hybrid", "allow": [{"region": [0, 0, .5, .5], "attributes": ["appearance"]}]}
            visual.save(Path(created["storyboard"]), {"shots": [
                {"id": shot_id, "start_frame": 0, "end_frame": 1, "production_strategy": strategy}]})
            authored = {"id": shot_id, "start": 0, "end": 2, "production_strategy": strategy,
                        "description": "A small practical moves"}
            with patch.object(object_continuity, "current_plan", return_value={"shots": [authored]}):
                spec, binding = scoped_visual._motion_context(work_id, shot_id)
                config = image_first.motion_configuration(work_id, spec)
                run = Path(directory) / "scoped"
                run.mkdir()
                outputs = []
                for i in range(2):
                    path = run / f"{i:04}.png"
                    path.write_bytes(str(i).encode())
                    outputs.append({"path": path.name, "sha256": sha256(path)})
                binding["outputs"] = [frame["sha256"] for frame in outputs]
                checksum = "a" * 64
                review = director_receipts.key(work_id, "review_cascade", {
                    "note": scoped_visual._motion_note(binding), "top_k": 1,
                    "candidates": [{"id": shot_id, "sha256": checksum}],
                })
                report = {"status": "COMPLETE", "T0": [
                    {"id": shot_id, "status": "PASS", "metrics": {"outside_mask_delta": 0}}],
                    "decisions": [{"id": shot_id, "decision": "ADOPT"}], "T2": {"key": "b" * 64}}
                director_receipts.save(work_id, review, "review_cascade", {"status": "COMPLETE"}, report)
                record = {"kind": "scoped-motion", "work": work_id, "shot": shot_id, "outputs": outputs,
                          "binding": binding, "clip_sha256": checksum, "review": review,
                          "director_receipt": "b" * 64}
                visual.save(run / "receipt.json", record)
                take = work.run_dir(work_id, "motion")
                image_first.publish_motion_take(take, spec, config, record, run)
                shot_review.review(work_id, "motion", shot_id, "Director", "adopt")
                result, _, evidence = assemble.prepare_shots(work_id, "motion", None, None)
                self.assertTrue(result["ready"], result)
                self.assertIn(director_receipts.attempt_directory(work_id, review) / "receipt.json", evidence)
                report["T0"][0]["metrics"]["outside_mask_delta"] = 1
                director_receipts.save(work_id, review, "review_cascade", {"status": "COMPLETE"}, report)
                blocked, _, _ = assemble.prepare_shots(work_id, "motion", None, None)
                self.assertFalse(blocked["ready"])
                self.assertIn("outside the matte", blocked["shots"][0]["issue"])


if __name__ == "__main__":
    unittest.main()
