from pathlib import Path
import hashlib
import subprocess
import tempfile
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from clapperboard import director_providers, produce, review_cascade, scene_plan, work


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
        # This suite exercises the Basalt budget and hash-preflight contract.
        # The machine may select a different local engine globally.
        provider = patch.object(director_providers.strata_runtime, "selected_provider",
                                return_value=director_providers.BASALT)
        provider.start()
        self.addCleanup(provider.stop)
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
                                    "note": "Visible", "ai_native": 0.9, "craft": 0.8,
                                    **({"failures": [{"code": "spatial", "action": "fix_layout",
                                                      "element": "subject", "shot": "lantern",
                                                      "frame": 0, "input": "layout block"}]}
                                       if number else {})}
                                   for number, item in enumerate(ids)]}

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

    def test_decisions_carry_the_shot_or_candidate_id(self):
        def call(session, task, context, schema, *, tier, **kwargs):
            ids = list(context["review_images"])
            if tier == "T1":
                return {"ranking": [{"id": item, "verdict": "PASS", "confidence": 0.95, "note": "Clear"}
                                    for item in ids]}
            return {"decisions": [{"id": item, "decision": "ADOPT", "note": "Visible",
                                   "ai_native": None, "craft": 0.9} for item in ids]}

        rows = [self.rows[0] | {"shot": "opening"}, *self.rows[1:]]
        with (patch.object(review_cascade, "technical_gate", return_value={"decoded": True}),
              patch.object(director_providers.Session, "perform", autospec=True, side_effect=call)):
            report = self.run_review(rows, top_k=3)
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual({row["id"]: row["shot"] for row in report["decisions"]},
                         {"first": "opening", "second": "second", "third": "third"})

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
        adopted = {"decisions": [{"id": "candidate_1", "decision": "ADOPT", "note": "Visible",
                                  "ai_native": 0.9, "craft": 0.9}]}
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


    def test_t2_quality_below_floor_cannot_adopt(self):
        def call(session, task, context, schema, *, tier, **kwargs):
            session.last_provider = {"name": director_providers.BASALT,
                                     "usage": {"prompt_tokens": 80, "completion_tokens": 20},
                                     "resources": {"elapsed_seconds": 5}}
            ids = list(context["review_images"])
            if tier == "T1":
                return {"ranking": [{"id": item, "verdict": "PASS", "confidence": 0.95, "note": "Clear"}
                                    for item in ids]}
            return {"decisions": [{"id": ids[0], "decision": "ADOPT", "note": "Looks fine",
                                   "ai_native": 0.1, "craft": 0.4, "element": "lighting"}]}

        with (patch.object(review_cascade, "technical_gate", return_value={"decoded": True}),
              patch.object(director_providers.Session, "perform", autospec=True, side_effect=call)):
            report = self.run_review(self.rows[:1], top_k=1)
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(report["decisions"][0]["decision"], "REVISE")
        self.assertIsNone(report["decisions"][0]["ai_native"])
        self.assertIn("lighting", report["decisions"][0]["note"])

    def test_ai_native_applies_only_to_the_bound_event_frame(self):
        moment = {"moment": "The light crosses the wall", "plot_turn": "The pilot sees a route",
                  "state_event": "beacon~5", "frame": 5}
        rows = [self.rows[0] | {"shot": "opening", "edit_frame": 5},
                self.rows[0] | {"id": "second", "shot": "opening", "edit_frame": 6}]

        def call(session, task, context, schema, *, tier, **kwargs):
            session.last_provider = {"name": director_providers.BASALT,
                                     "usage": {"prompt_tokens": 80, "completion_tokens": 20},
                                     "resources": {"elapsed_seconds": 5}}
            ids = list(context["review_images"])
            if tier == "T1":
                return {"ranking": [{"id": item, "verdict": "PASS", "confidence": 0.95, "note": "Clear"}
                                    for item in ids]}
            return {"decisions": [{"id": item, "decision": "ADOPT", "note": "The crossing is indistinct",
                                   "ai_native": 0.25, "craft": 0.9} for item in ids]}

        with (patch.object(review_cascade.art_direction, "quality_moments", return_value={"opening": [moment]}),
              patch.object(review_cascade, "technical_gate", return_value={"decoded": True}),
              patch.object(director_providers.Session, "perform", autospec=True, side_effect=call)):
            report = self.run_review(rows, top_k=2)
        decisions = {row["id"]: row for row in report["decisions"]}
        self.assertEqual(decisions["first"]["decision"], "REVISE")
        self.assertEqual(decisions["first"]["ai_native"], 0.25)
        self.assertIn("opening / impossible_moment", decisions["first"]["note"])
        self.assertEqual(decisions["second"]["decision"], "ADOPT")
        self.assertIsNone(decisions["second"]["ai_native"])


class QualityGateTests(TestCase):
    def test_video_samples_include_the_exact_bound_event_frame(self):
        row = {"metrics": {"frames": 12}, "quality_evidence": {"shot_start": 20},
               "impossible_moment": [{"frame": 24}, {"frame": 19}]}
        self.assertEqual(review_cascade._video_samples(row), [0, 4, 6, 11])

    def test_missing_quality_data_is_always_reported(self):
        measured = review_cascade._quality_gate({"kind": "image"}, {}, False)
        self.assertEqual(set(measured), {"foley_alignment", "loudness", "light_directions", "beat_alignment"})
        self.assertTrue(all(row["status"] == "UNMEASURED" and row["reason"] for row in measured.values()))

    def test_foley_frames_select_this_shot_only(self):
        plan = {
            "shots": [{"id": "shot_1", "start": 0, "end": 48},
                      {"id": "shot_2", "start": 48, "end": 96}],
            "audio_cues": [{"frame": 10, "kind": "foley"}, {"frame": 50, "kind": "foley"},
                           {"frame": 52, "kind": "beat"}, {"frame": 96, "kind": "foley"}]}
        evidence = review_cascade._quality_evidence({"shot": "shot_2"}, plan, None)
        self.assertEqual(evidence["foley_frames"], [2])
        self.assertEqual(evidence["beat_frames"], [4])
        with self.assertRaisesRegex(ValueError, "different theater"):
            review_cascade._quality_evidence({"shot": "shot_2", "scene_pins": {"shot_sha256": "old"}}, plan, None)

    def test_quality_gate_measures_foley_and_rejects_misalignment(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg runtime missing")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            clip = root / "clip.mp4"
            audio = "aevalsrc=if(between(t\\,0.416667\\,0.458333)\\,0.8*sin(2*PI*440*t)\\,0):s=48000:d=1"
            subprocess.run([str(produce.FFMPEG), "-v", "error", "-y", "-f", "lavfi",
                            "-i", "color=c=black:s=64x48:r=24:d=1", "-f", "lavfi", "-i", audio,
                            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                            str(clip)], check=True)
            row = {"path": str(clip), "kind": "video", "sha256": produce.sha256(clip)}
            with patch.object(review_cascade.audio_check, "measure", return_value={
                "source_sha256": row["sha256"],
                "integrated_lufs": -15.1, "true_peak_dbtp": -1.2, "warnings": [],
            }):
                measured = review_cascade._quality_gate(row, {"foley_frames": [10]}, True)
                self.assertEqual(measured["foley_alignment"]["beats"][0]["status"], "WITHIN_TOLERANCE")
                self.assertEqual(measured["loudness"]["status"], "PASS")
                with self.assertRaisesRegex(ValueError, "Foley misses action frame 2"):
                    review_cascade._quality_gate(row, {"foley_frames": [2]}, True)
            with patch.object(review_cascade.audio_check, "measure", return_value={
                "source_sha256": row["sha256"],
                "integrated_lufs": -22, "true_peak_dbtp": -1.2, "warnings": ["outside target"],
            }), self.assertRaisesRegex(ValueError, "loudness"):
                review_cascade._quality_gate(row, {}, True)

    def test_one_take_scan_localizes_cut_and_adds_review_frames(self):
        if not produce.FFMPEG.is_file() or not produce.FFPROBE.is_file():
            self.skipTest("FFmpeg runtime missing")
        with tempfile.TemporaryDirectory() as temp:
            clip = Path(temp) / "interrupted.mp4"
            subprocess.run([str(produce.FFMPEG), "-v", "error", "-f", "lavfi",
                            "-i", "color=gray:s=64x48:r=24:d=0.5",
                            "-f", "lavfi", "-i", "color=white:s=64x48:r=24:d=0.5",
                            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
                            "-threads", "1", "-c:v", "mpeg4", str(clip)], check=True, capture_output=True)
            row = {"path": str(clip), "kind": "video", "sha256": produce.sha256(clip)}
            self.assertNotIn("continuity", review_cascade.technical_gate(row, {}))
            metrics = review_cascade.technical_gate(row | {"expected": {"one_take": True}}, {})
            self.assertTrue(metrics["needs_review"])
            self.assertEqual([cut["frame"] for cut in metrics["continuity"]["possible_cuts"]], [12])
            self.assertEqual(review_cascade._video_samples({"metrics": metrics}), [0, 11, 12, 23])

    def test_light_directions_require_a_current_physical_source(self):
        from clapperboard import scene_state

        plan = {"lights": [{"id": "key", "kind": "AREA", "location": [0, 0, 0], "target": [0, -1, 0]}],
                "lighting_design": {"motivated_by": "window"},
                "shots": [{"id": "one", "start": 0, "end": 12}, {"id": "two", "start": 12, "end": 24}]}
        pins = {"world_state_sha256": scene_state.authority(plan)}
        one = review_cascade._quality_evidence({"shot": "one", "scene_pins": pins}, plan, None)
        two = review_cascade._quality_evidence({"shot": "two", "scene_pins": pins}, plan, None)
        self.assertEqual(one["lighting"]["sha256"], two["lighting"]["sha256"])
        self.assertEqual(one["lighting"]["sources"][0]["direction"], [0.0, -1.0, 0.0])
        plan["lights"][0]["target"] = [0, 0, 0]
        with self.assertRaisesRegex(ValueError, "different theater"):
            review_cascade._quality_evidence({"shot": "two", "scene_pins": pins}, plan, None)
        with self.assertRaisesRegex(ValueError, "no direction"):
            review_cascade._light_directions(plan)
    def test_detail_frames_are_within_one_verified_clip(self):
        row = {"kind": "video", "metrics": {"width": 640, "height": 360, "frames": 36},
               "detail_frames": [[18, 330, 55, 86, 86], [24, 329, 276, 92, 83]]}
        self.assertEqual(review_cascade._detail_frames(row), row["detail_frames"])
        row["detail_frames"].append([36, 330, 55, 86, 86])
        with self.assertRaisesRegex(ValueError, "outside"):
            review_cascade._detail_frames(row)
