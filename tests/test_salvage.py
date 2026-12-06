import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from clapperboard import salvage
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, sha256

HAS_FAILURE_CODES = importlib.util.find_spec("clapperboard.failure_codes") is not None
HAS_MEDIA = FFMPEG.is_file() and FFPROBE.is_file() and importlib.util.find_spec("numpy") is not None


def light_failure(**overrides):
    return {"code": "light", "action": "change_light_reference", "element": "orange_clay_sphere",
            "shot": "s1", "frame": 6, "input": "adjacent adopted shot" } | overrides


def _frame_count(path):
    import json as _json
    import subprocess as _subprocess
    data = _json.loads(_subprocess.run(
        [str(FFPROBE), "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout)
    return int(data["streams"][0]["nb_read_frames"])


@unittest.skipUnless(HAS_FAILURE_CODES, "D4 failure_codes not merged yet")
class RoutingTests(unittest.TestCase):
    def test_route_is_cheap_first_and_action_is_checked(self):
        routes = salvage.route(light_failure())
        self.assertEqual([row["layer"] for row in routes], [1, 3, 4])
        self.assertIn("color_match", routes[0]["operations"])
        with self.assertRaises(ProduceError):
            salvage.route(light_failure(action="rewrite_prompt"))

    def test_plan_reads_structured_t2_failures(self):
        receipt = {"work": "g4-first-film",
                   "plan": {"fit": {"decision": "REVISE", "failures": [light_failure()]}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text(json.dumps(receipt), encoding="utf-8")
            plan = salvage.plan(path)
        self.assertEqual(plan["kind"], "salvage-plan")
        self.assertEqual(plan["failures"][0]["failure"]["code"], "light")
        self.assertEqual([row["layer"] for row in plan["failures"][0]["routes"]], [1, 3, 4])

    def test_plan_refuses_a_receipt_without_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text(json.dumps({"work": "w", "plan": {"decisions": [{"decision": "REVISE"}]}}),
                            encoding="utf-8")
            with self.assertRaisesRegex(ProduceError, "D4"):
                salvage.plan(path)


class PinnedDependencyTests(unittest.TestCase):
    def test_every_ai_pin_records_revision_hash_and_license(self):
        for name, pin in salvage.PINS.items():
            with self.subTest(name=name):
                self.assertRegex(pin["revision"], r"^[0-9a-f]{7,40}$")
                self.assertRegex(pin["sha256"], r"^([0-9a-f]{64}|UNVERIFIED)$")
                self.assertTrue(pin["license"])
                self.assertTrue(pin["source"].startswith("https://"))

    def test_missing_weight_names_the_exact_pin(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(salvage, "_model_root", return_value=Path(tmp)):
            with self.assertRaises(ProduceError) as raised:
                salvage._require_pin("rife_v4.25_heavy")
            message = str(raised.exception)
            self.assertIn("40aa1838b91531f829caaac026f40d9d2e2f1eb12b65d1d6029a58ae4c703191", message)
            self.assertIn("aa7009be4d1471ea0bac91d6fe4d7e4b637cbbfc", message)
            self.assertIn("MIT", message)

    def test_rife_workflow_uses_native_nodes(self):
        graph, output = salvage.frame_interpolation_workflow("pair.mp4", "rife.safetensors", 8)
        kinds = [node["class_type"] for node in graph.values()]
        self.assertIn("FrameInterpolationModelLoader", kinds)
        self.assertIn("FrameInterpolate", kinds)
        interpolate = next(node for node in graph.values() if node["class_type"] == "FrameInterpolate")
        self.assertEqual(interpolate["inputs"]["multiplier"], 8)
        self.assertEqual(graph[output]["class_type"], "SaveImage")

    def test_interpolation_plan_targets_the_gap_monotonically(self):
        multiplier, picks = salvage.interpolation_plan(18, 24)
        self.assertEqual(multiplier, 8)
        self.assertEqual(len(picks), 6)
        self.assertEqual(picks, sorted(set(picks)))
        self.assertTrue(all(1 <= value < multiplier for value in picks))
        multiplier, picks = salvage.interpolation_plan(18, 19)
        self.assertEqual((multiplier, picks), (2, [1]))

    def test_vace_workflow_carries_video_and_mask(self):
        models = {"unet": "vace.safetensors", "clip": "clip.safetensors", "vae": "vae.safetensors"}
        graph, output = salvage.inpaint_workflow("source.mp4", "mask.png", 13, models,
                                                 "clean", "artifacts", 64, 48, 7, 20, 6.0)
        nodes = {node["class_type"]: node["inputs"] for node in graph.values()}
        vace = nodes["WanVaceToVideo"]
        self.assertEqual((vace["width"], vace["height"], vace["length"]), (64, 48, 13))
        self.assertIn("control_video", vace)
        self.assertIn("control_masks", vace)
        self.assertEqual(nodes["RepeatImageBatch"]["amount"], 13)
        self.assertEqual(graph[output]["class_type"], "SaveImage")


@unittest.skipUnless(HAS_MEDIA and HAS_FAILURE_CODES, "FFmpeg, numpy and D4 failure_codes required")
class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.source = self.root / "source.mp4"
        command = [str(FFMPEG), "-hide_banner", "-v", "error", "-y",
                   "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=24:duration=1",
                   "-f", "lavfi", "-i", "sine=duration=1:sample_rate=48000",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", self.source]
        subprocess.run(command, check=True, capture_output=True)
        self.source_hash = sha256(self.source)
        self.failure = {"code": "temporal", "action": "retime_frames", "element": "hand",
                        "shot": "s1", "frame": 12, "input": "bad frame range"}

    def tearDown(self):
        self.directory.cleanup()

    def repair(self, operation, **parameters):
        with patch.dict(os.environ, {"CLAPPERBOARD_AUTO_KNOWLEDGE": "0"}):
            return salvage.repair(work="g4-first-film", shot="s1", source=self.source,
                                  out=self.root / operation, layer_number=0, operation=operation,
                                  failure=self.failure, parameters=parameters)

    def test_trim_and_hold_change_only_the_named_range(self):
        trimmed = self.repair("trim", start=8, end=16)
        self.assertEqual(trimmed["output"]["frames"], 16)
        self.assertEqual(sha256(self.source), self.source_hash)
        self.assertTrue(trimmed["verification"]["source_unchanged"])
        self.assertEqual(trimmed["seam"]["output"]["frame_count"], 16)
        held = self.repair("hold", start=8, end=16)
        self.assertEqual(held["output"]["frames"], 24)
        self.assertEqual(held["repair_span"], [8, 16])
        self.assertTrue(held["verification"]["frame_count"])

    def test_reframe_keeps_the_timeline_and_audio(self):
        spatial = {"code": "spatial", "action": "reblock_camera", "element": "orange_clay_sphere",
                   "shot": "s1", "frame": 6, "input": "reblocked frame"}
        with patch.dict(os.environ, {"CLAPPERBOARD_AUTO_KNOWLEDGE": "0"}):
            result = salvage.repair(work="g4-first-film", shot="s1", source=self.source,
                                    out=self.root / "reframe", layer_number=0, operation="reframe",
                                    failure=spatial, parameters={"zoom": 1.25})
        self.assertEqual(result["output"]["frames"], 24)
        self.assertEqual(result["output"]["width"], 64)
        self.assertEqual(result["output"]["height"], 48)
        self.assertEqual(result["verification"]["source_unchanged"], True)

    def test_wrong_operation_for_code_is_refused(self):
        with self.assertRaisesRegex(ProduceError, "不處理"):
            self.repair("reframe", zoom=1.25)  # temporal code has no reblock action

    def test_repeat_call_reuses_the_pinned_receipt(self):
        first = self.repair("hold", start=8, end=12)
        second = self.repair("hold", start=8, end=12)
        self.assertEqual(first["output"]["sha256"], second["output"]["sha256"])

    def test_review_rechecks_only_the_repaired_span(self):
        result = self.repair("hold", start=8, end=12)
        row = {"status": "COMPLETE", "key": "review-key", "T1": {}, "T2": {"key": "t2"},
               "decisions": [{"id": f"salvage-L{result['layer']}", "decision": "ADOPT", "note": "usable"}]}
        with patch("clapperboard.work.manifest", return_value={}), \
                patch("clapperboard.review_cascade.review", return_value=row) as review, \
                patch.dict(os.environ, {"CLAPPERBOARD_AUTO_KNOWLEDGE": "0"}):
            record = salvage.review("g4-first-film", self.root / "hold")
        self.assertEqual(record["report"]["status"], "COMPLETE")
        media = Path(review.call_args.args[2][0]["path"])
        self.assertEqual(media.name, "review-segment.mp4")
        self.assertLess(_frame_count(media), result["output"]["frames"])
        self.assertEqual(json.loads((self.root / "hold" / "receipt.json").read_text(encoding="utf-8"))["decision"],
                         {"state": "ADOPT", "t2": "review-key"})


@unittest.skipUnless(HAS_MEDIA and HAS_FAILURE_CODES, "FFmpeg, numpy and D4 failure_codes required")
class SignalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def make(self, name, colour, count=24):
        target = self.root / name
        subprocess.run([str(FFMPEG), "-hide_banner", "-v", "error", "-y", "-f", "lavfi",
                        "-i", f"color={colour}:size=64x48:rate=24:duration=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", target], check=True,
                       capture_output=True)
        return target

    def test_colour_match_moves_the_grade_toward_the_reference(self):
        source, reference = self.make("source.mp4", "red"), self.make("reference.mp4", "blue")
        args = {"code": "light", "action": "change_light_reference", "element": "sphere",
                "shot": "s1", "frame": 6, "input": "reference grade"}
        with patch.dict(os.environ, {"CLAPPERBOARD_AUTO_KNOWLEDGE": "0"}):
            result = salvage.repair(work="g4-first-film", shot="s1", source=source,
                                    out=self.root / "run", layer_number=1, operation="color_match",
                                    failure=args, reference=reference)
        before = result["metrics"]["before"]["delta_e_reference"]
        after = result["metrics"]["after"]["delta_e_reference"]
        self.assertLess(after, before)
        self.assertEqual(result["output"]["frames"], 24)

    def test_deflicker_reduces_adjacent_luma_change(self):
        from PIL import Image
        import numpy as np
        frames = self.root / "frames"
        frames.mkdir()
        rng = np.random.default_rng(11)
        base = rng.integers(60, 190, size=(48, 48, 3), dtype=np.uint8)
        for index in range(24):
            scale = 0.55 if index % 2 == 0 else 1.0
            Image.fromarray(np.clip(base * scale, 0, 255).astype(np.uint8)).save(frames / f"{index:04d}.png")
        source = self.root / "flicker.mp4"
        subprocess.run([str(FFMPEG), "-hide_banner", "-v", "error", "-y", "-framerate", "24",
                        "-i", str(frames / "%04d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p", source],
                       check=True, capture_output=True)
        failure = {"code": "light", "action": "change_light_setup", "element": "wall",
                   "shot": "s1", "frame": 6, "input": "temporal light"}
        with patch.dict(os.environ, {"CLAPPERBOARD_AUTO_KNOWLEDGE": "0"}):
            result = salvage.repair(work="g4-first-film", shot="s1", source=source,
                                    out=self.root / "run", layer_number=1, operation="deflicker",
                                    failure=failure)
        self.assertLess(result["metrics"]["after"]["flicker"], result["metrics"]["before"]["flicker"] * 0.5)


@unittest.skipUnless(HAS_FAILURE_CODES, "D4 failure_codes not merged yet")
class ReceiptAndLimitTests(unittest.TestCase):
    def test_verify_detects_a_tampered_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.mp4"
            source.write_bytes(b"not really video")
            output = root / "video.mp4"
            output.write_bytes(b"repaired")
            difference = root / "difference.png"
            difference.write_bytes(b"png")
            receipt = {"source": {"path": str(source), "sha256": sha256(source)},
                       "output": {"path": str(output), "sha256": sha256(output), "frames": 1},
                       "evidence": {"difference": {"path": str(difference),
                                                   "sha256": sha256(difference)}}}
            (root / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
            with patch.object(salvage, "_probe", return_value={"frames": 1}):
                self.assertTrue(salvage.verify(root)["pass"])
                output.write_bytes(b"changed")
                self.assertFalse(salvage.verify(root)["pass"])

    def test_l4_over_budget_hands_the_decision_back(self):
        with patch("clapperboard.failure_codes.require_redo_budget",
                   side_effect=ProduceError("3 次重做已達上限 3")):
            with self.assertRaisesRegex(ProduceError, "上限"):
                salvage.escalate("g4-first-film", "s1", light_failure())

    def test_l4_within_budget_records_the_input_change(self):
        with patch("clapperboard.failure_codes.require_redo_budget", return_value=1):
            result = salvage.escalate("g4-first-film", "s1", light_failure())
        self.assertEqual(result["remaining_redo"], 2)
        self.assertEqual(result["input_change"], "adjacent adopted shot")
        self.assertEqual(result["details"], {"ladder": "L4", "repair": "regenerate", "attempt": 2})

    def test_experience_details_and_w1_cost_keys(self):
        receipt = {"work": "g4-first-film", "engine": "ffmpeg", "layer": 1, "operation": "stabilize",
                   "shot_type": "close-up", "run_key": "k",
                   "failure": light_failure(action="change_light_setup"),
                   "source": {"sha256": "a"}, "output": {"sha256": "b"},
                   "metrics": {"before": {"flicker": 0.3}, "after": {"flicker": 0.1}},
                   "seam": {"output": {"ssim_min": 0.9}}}
        with patch("clapperboard.operational_knowledge.record_experience") as record:
            salvage._remember(receipt, "REPAIRED", {"wall_seconds": 2.5, "gpu_seconds": 0})
        kwargs = record.call_args.kwargs
        self.assertEqual(kwargs["mode"], "salvage")
        self.assertEqual(kwargs["fix_actions"], ["change_light_setup"])
        self.assertEqual(kwargs["cost"], {"elapsed_seconds": 2.5, "gpu_seconds": 0,
                                          "tokens": 0, "peak_vram_mib": 0, "retries": 0})
        self.assertEqual(kwargs["details"]["ladder"], "L1")
        self.assertEqual(kwargs["details"]["repair"], "vidstab")
        self.assertEqual(kwargs["details"]["metrics"],
                         {"ssim": 0.9, "flicker": 0.1, "flicker_before": 0.3})

    def test_identity_and_prop_only_route_to_their_layers(self):
        identity = light_failure(code="identity", action="scoped_visual", element="face")
        self.assertEqual([row["layer"] for row in salvage.route(identity)], [2, 3, 4])
        prop = light_failure(code="prop", action="bind_prop_id", element="knife")
        self.assertEqual([row["layer"] for row in salvage.route(prop)], [3, 4])


if __name__ == "__main__":
    unittest.main()
