import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import director, director_providers, local_art_review, scene_plan, staged_direction, work
from test_scene_plan import sample_plan


class TestStagedDirection(unittest.TestCase):
    def test_stable_stage_prefix_keeps_locks_and_deduplicates_only_exact_experience(self):
        first = {"ref": "lesson:first", "status": "VERIFIED_RUBRIC", "conclusion": "Keep the rim."}
        second = first | {"ref": "lesson:second"}
        original = {"locked": {"frames": 96}, "open_questions": ["Where is the horizon?"],
                    "adopted_art_direction": {"questions": ["Where is the horizon?"]},
                    "evidence": [first, second]}
        provenance = {"references": [first["ref"], second["ref"]]}
        requests = []
        for shot in ("s01", "s02"):
            fields = {"shot": shot}
            legacy = {"messages": [{"role": "system", "content": "Direct a shot."},
                                   {"role": "user", "content": json.dumps(original | fields)}],
                      "context_provenance": provenance}
            packed = staged_direction.stage_request(legacy)
            body = json.loads(packed["messages"][1]["content"])
            self.assertEqual(body["locked"], original["locked"])
            self.assertEqual(body["adopted_art_direction"]["questions"], original["open_questions"])
            self.assertEqual(body["evidence"], [first])
            self.assertEqual(packed["context_provenance"]["references"], provenance["references"])
            self.assertEqual(body.pop("shot"), shot)
            requests.append((packed["messages"][0], body))
        self.assertEqual(*requests)

    def test_resume_failed_geometry_and_fit_only_the_authored_camera(self):
        source = sample_plan()
        spec = {"work_id": "fresh", "title": "test", "premise": "A triangle in shadow",
                "production": {"entry": "production.py"}, "director": director_providers.initial(),
                "locked": {"width": 320, "height": 180, "frames": 24, "fps": 24}}
        packet = {"context": {"premise": spec["premise"], "evidence": []}, "references": [],
                  "required_evidence": [], "sha256": "a" * 64, "budget": {"requested_tokens": 2500}}
        calls = []
        def answer(task, context, schema, options):
            self.assertEqual(context["gpu_wait_seconds"], 30)
            stage = context["schema_name"]
            calls.append(stage)
            if stage == "storyboard_timeline":
                return {"shots": [{"id": "look", "description": "The triangle fills the doorway.",
                                   "shot_size": "CU", "end": 24}]}
            if stage == "storyboard_set":
                self.assertNotIn("objects", schema["properties"])
                return {k: source[k] for k in ("world", "lights", "materials", "engine")}
            if stage == "storyboard_subjects":
                return {"subjects": [{"id": "hero", "description": "The triangle at the doorway."}]}
            if stage == "storyboard_geometry":
                self.assertEqual(set(schema["properties"]), {"objects"})
                setting = {"objects": [source["objects"][0] | {"scale": ["1", "1", "1"]}]}
                if calls.count(stage) == 1:
                    setting["objects"] = [source["objects"][0] | {"scale": [1, 1, 0]}]
                elif calls.count(stage) == 2:
                    setting["objects"][0]["id"] = "scenery"
                return setting
            self.assertEqual(stage, "storyboard_camera_1")
            controls = schema["properties"]
            self.assertEqual(controls["subject_id"]["enum"], ["hero"])
            self.assertEqual(controls["dof"]["properties"]["focus_target"]["anyOf"][0]["enum"], ["hero"])
            frames = controls["keyframes"]["items"]["properties"]["frame"]
            self.assertEqual((frames["minimum"], frames["maximum"]), (0, 23))
            transitions = controls["transition_out"]["anyOf"]
            self.assertEqual([rule["properties"]["type"]["enum"] for rule in transitions], [["cut"], ["fade_black"]])
            self.assertEqual(transitions[0]["properties"]["duration_frames"], {"const": 0})
            camera = {"keyframes": [{"frame": 0, "location": [0, -20, 0], "target": [0, 0, 0]}],
                    "lens_mm": 24, "subject_id": "hero", "dof": {"enabled": False, "focus_target": "hero", "fstop": 4},
                    "framing": {"rule": "center", "screen_offset": [0, 0], "roll_deg": 0},
                    "movement": {"type": "static", "easing": "linear", "motivation": "Hold the reveal"}}
            if calls.count(stage) == 1:
                return camera | {"production_strategy": {"mode": "hybrid", "allow": []}}
            self.assertIn("a generative strategy requires an explicit edit scope", context["messages"][-1]["content"])
            self.assertIn('mode "deterministic-first" with allow []', context["messages"][-1]["content"])
            deterministic, generated = controls["production_strategy"]["anyOf"]
            self.assertEqual(deterministic["properties"]["allow"]["maxItems"], 0)
            self.assertEqual(generated["properties"]["allow"]["minItems"], 1)
            return camera

        with tempfile.TemporaryDirectory() as tmp, patch.object(work, "ROOT", Path(tmp)), \
                patch.object(local_art_review, "plan", side_effect=answer):
            with self.assertRaisesRegex(director_providers.ProviderUnavailable, "Missing essential subject geometry: hero") as error:
                director.draft(spec, [], None, 30, packet=packet)
            self.assertEqual(error.exception.reason, "invalid_response")
            self.assertEqual(error.exception.context_provenance["stage"], "geometry")
            self.assertIn("hero", error.exception.context_provenance["failure"])
            plan, report = director.draft(spec, [], None, 30, packet=packet)
            self.assertEqual(calls, ["storyboard_timeline", "storyboard_set", "storyboard_subjects", "storyboard_geometry",
                                     "storyboard_geometry", "storyboard_geometry", "storyboard_camera_1", "storyboard_camera_1"])
            self.assertTrue(all(stage["reused"] for stage in report["stages"][:3]))
            self.assertEqual(plan["shots"][0]["shot_size"], "CU")
            self.assertEqual(plan["shots"][0]["description"], "The triangle fills the doorway.")
            self.assertEqual(len(report["optical_adjustments"]), 1)
            self.assertFalse(scene_plan.optical_report(plan)["warnings"])
            replay, trace = director.draft(spec, [], None, 30, packet=packet)
            self.assertEqual(plan, replay)
            self.assertTrue(all(stage["reused"] for stage in trace["stages"]))
            with self.assertRaises(director_providers.ProviderPolicyError):
                director.draft(spec, [], "https://invalid.example", 30, packet=packet)
