from pathlib import Path
import hashlib
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from clapperboard import director_providers, review_cascade, work


class TestReviewCascade(TestCase):
    def test_hardware_read_pending_is_retryable(self):
        receipt = {"status": "pending", "context": {"failure": review_cascade.MODEL_READ_PREFLIGHT,
                   "route": {"provider": director_providers.BASALT}}}
        self.assertTrue(review_cascade._hash_preflight(receipt))
        receipt["context"]["route"]["provider"] = "openai-compatible"
        self.assertFalse(review_cascade._hash_preflight(receipt))

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        scope = patch.object(work, "ROOT", root)
        scope.start()
        self.addCleanup(scope.stop)
        work.new("lantern", "Light and water", "1", "64x48", 24)
        self.spec = work.manifest("lantern")
        self.rows = []
        for name in ("first", "second", "third"):
            path = root / f"{name}.png"
            path.write_bytes(name.encode())
            self.rows.append({"id": name, "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                              "kind": "image"})

    def run_review(self, rows=None, **options):
        return review_cascade.review("lantern", self.spec, rows or self.rows, "Keep the light in frame", **options)

    def test_t0_failure_skips_models(self):
        with (patch.object(review_cascade, "technical_gate", side_effect=ValueError("decode failed")),
              patch.object(director_providers.Session, "perform") as model):
            report = self.run_review()
        self.assertEqual(report["status"], "T0_REJECTED")
        self.assertEqual(len(report["T0"]), 3)
        model.assert_not_called()

    def test_top_k_and_uncertain_escalation_and_cache(self):
        def call(session, task, context, schema, *, tier, **kwargs):
            session.last_provider = {"name": director_providers.BASALT,
                                     "usage": {"prompt_tokens": 80, "completion_tokens": 20},
                                     "resources": {"elapsed_seconds": 5}}
            ids = list(context["review_images"])
            seen.append((tier, ids))
            if tier == "T1":
                return {"ranking": [
                    {"id": ids[1], "verdict": "PASS", "confidence": 0.96, "note": "Clear"},
                    {"id": ids[0], "verdict": "PASS", "confidence": 0.91, "note": "Visible"},
                    {"id": ids[2], "verdict": "REVISE", "confidence": 0.38, "note": "Ambiguous"},
                ]}
            return {"decisions": [{"id": item, "decision": "ADOPT" if number == 0 else "REVISE",
                                    "note": "Visible"} for number, item in enumerate(ids)]}

        seen = []
        with (patch.object(review_cascade, "technical_gate", return_value={"decoded": True}),
              patch.object(director_providers.Session, "perform", autospec=True, side_effect=call) as model):
            report = self.run_review(top_k=1)
            repeat = self.run_review(list(reversed(self.rows)), top_k=1)
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(seen, [("T1", ["candidate_1", "candidate_2", "candidate_3"]),
                                ("T2", ["candidate_2", "candidate_3"])])
        self.assertEqual(model.call_count, 2)
        self.assertEqual(report["decisions"], repeat["decisions"])
        self.assertTrue(repeat["T2"]["reused"])
        self.assertEqual(repeat["budget"]["used"]["tokens"], 200)

    def test_budget_stops_at_t1_and_retains_results(self):
        self.spec["director"]["review_budget"] = {"tokens": 8192}
        screening = {"ranking": [{"id": f"candidate_{i}", "verdict": "PASS", "confidence": 0.95,
                                  "note": "Clear"} for i in range(1, 4)]}
        with (patch.object(review_cascade, "technical_gate", return_value={"decoded": True}),
              patch.object(director_providers.Session, "perform", return_value=screening) as model):
            report = self.run_review(top_k=1)
        self.assertEqual(report["status"], "BUDGET_PENDING")
        self.assertEqual(len(report["T1"]["ranking"]), 3)
        self.assertNotIn("decisions", report)
        model.assert_called_once()

    def test_explicit_retry_only_resumes_the_same_failed_hash_preflight(self):
        command = ["python", "-m", "clapperboard", "visual", "workflow", "review", "lantern"]
        screened = {"ranking": [{"id": "candidate_1", "verdict": "PASS", "confidence": 0.95, "note": "Visible"}]}
        adopted = {"decisions": [{"id": "candidate_1", "decision": "ADOPT", "note": "Visible"}]}
        error = review_cascade.ProduceError(review_cascade.MODEL_HASH_PREFLIGHT)
        candidates = self.rows[:1]
        with (patch.object(review_cascade, "technical_gate", return_value={"decoded": True}),
              patch.object(director_providers.Session, "perform", side_effect=[screened, error, adopted]) as model):
            pending = self.run_review(candidates, retry=command)
            stalled = self.run_review(candidates, retry=command)
            self.assertEqual(pending["pending_key"], stalled["pending_key"])
            self.assertNotEqual(pending["key"], pending["pending_key"])
            with self.assertRaises(review_cascade.ProduceError):
                self.run_review(self.rows[1:2], retry=command, resume=pending["pending_key"])
            finished = self.run_review(candidates, retry=command, resume=pending["pending_key"])
        self.assertEqual(finished["status"], "COMPLETE")
        self.assertTrue(finished["T1"]["reused"])
        self.assertEqual(model.call_count, 3)


class MotionDetailTests(TestCase):
    def test_detail_frames_are_within_one_verified_clip(self):
        row = {"kind": "video", "metrics": {"width": 640, "height": 360, "frames": 36},
               "detail_frames": [[18, 330, 55, 86, 86], [24, 329, 276, 92, 83]]}
        self.assertEqual(review_cascade._detail_frames(row), row["detail_frames"])
        row["detail_frames"].append([36, 330, 55, 86, 86])
        with self.assertRaisesRegex(ValueError, "outside"):
            review_cascade._detail_frames(row)
