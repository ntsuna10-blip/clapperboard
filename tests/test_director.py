import hashlib
import io
import json
import math
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
import wave
from array import array
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from clapperboard import (
    __version__, art_direction, assemble, ai_review, director, director_providers, edit, produce, scene_plan, shot_review, work,
)
from clapperboard.__main__ import main
from gpu_fixture import isolated_gpu
from test_art_direction import lantern_direction
from test_work_delivery import local_blender


def model_plan(spec):
    plan = director.template(spec)
    for shot in plan["shots"]:
        shot.update(shot_size="MCU",
                    framing={"rule": "center", "screen_offset": [0, 0], "roll_deg": 0},
                    dof={"enabled": False, "fstop": 4, "focus_target": [0, 0, 1]},
                    movement={"type": "static", "motivation": "Still viewpoint", "easing": "linear"})
    return plan


class TestDirector(unittest.TestCase):
    def command(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = main(args)
        self.assertEqual(result, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_legacy_direct_and_note_arguments(self):
        with patch.object(director, "direct", return_value={}) as direct:
            self.command("direct", "test")
            direct.assert_called_once_with("test", None, 30, None, shot=None, note="", premise=None)
            direct.reset_mock()
            self.command("direct", "test", "--shot", "shot_2", "--note", "wider")
            direct.assert_called_once_with("test", None, 30, None, shot="shot_2", note="wider", premise=None)

    def test_loopback_retries_invalid_json_then_accepts_valid_plan(self):
        spec = {"premise": "森林夜景", "title": "pilot", "locked": {
            "frames": 24, "fps": 24, "width": 320, "height": 180,
        }}
        valid = model_plan(spec)
        valid["shots"][1]["lens_mm"] = 50
        replies = iter(['{"revision":1,"revision":2}', json.dumps(valid), "{}", "{}"])
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                content = next(replies)
                body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": content}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with (tempfile.TemporaryDirectory() as directory, isolated_gpu(Path(directory)),
              ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server):
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                endpoint = f"http://127.0.0.1:{server.server_port}"
                plan, report = director.draft(spec, [], endpoint, 5)
                self.assertEqual((plan, report["mode"]), (valid, "model"))
                plan, report = director.draft(spec, [], endpoint, 5, allow_fallback=True)
                self.assertEqual((plan, report["status"]), (director.template(spec), "FALLBACK"))
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[0][0], "/v1/chat/completions")
        first, retry = requests[0][1], requests[1][1]
        self.assertEqual(first["model"], ai_review.DEFAULT_MODEL_ALIAS)
        response_format = first["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        schema = response_format["json_schema"]["schema"]
        self.assertEqual(set(schema["required"]), set(valid))
        self.assertFalse(schema["additionalProperties"])
        shot_schema = schema["properties"]["shots"]["items"]
        self.assertTrue(set(scene_plan.MODEL_CAMERA_FIELDS) <= set(shot_schema["required"]))
        surface = schema["properties"]["materials"]["items"]["properties"]["surface"]
        self.assertIn("bump", surface["anyOf"][1]["required"])
        self.assertEqual(schema["properties"]["resolution"], {"const": [320, 180]})
        self.assertEqual(schema["properties"]["schema"]["enum"], [scene_plan.SCHEMA])
        prompt = json.loads(first["messages"][1]["content"])
        self.assertEqual(set(prompt), {"premise", "references", "rules", "locked_values"})
        self.assertEqual(set(prompt["locked_values"]), set(scene_plan.DRAFT_FIXED))
        self.assertEqual(retry["response_format"], response_format)
        self.assertIn("Duplicate JSON field", retry["messages"][-1]["content"])
        with self.assertRaises(produce.ProduceError):
            director.draft(spec, [], "https://example.com", 5)
        with patch.object(ai_review, "post_chat", side_effect=produce.ProduceError("offline")) as post:
            _, offline = director.draft(spec, [], endpoint, 5, allow_fallback=True)
        self.assertEqual(offline["fallback"]["error"], "offline")
        post.assert_called_once()

    def test_hybrid_draft_passes_bounded_retrieval_guidance_to_primary(self):
        endpoint = "http://127.0.0.1:8765/v1/chat/completions"
        spec = {"premise": "A lantern fades with shallow depth of field", "title": "Lantern", "locked": {
            "frames": 24, "fps": 24, "width": 320, "height": 180,
        }, "director": {
            "mode": "hybrid", "provider": "antigravity", "revision": 4,
            "delegates": [{"provider": "openai-compatible", "tasks": ["retrieval"]}],
            "providers": {
                "antigravity": {"enabled": True, "command": [sys.executable], "model": "fixture-planner"},
                "openai-compatible": {"endpoint": endpoint, "model": "fixture-retriever"},
            },
        }}
        records = [
            {"id": f"fixture:{index}", "sha256": str(index), "prompt": "Original library prompt",
             "models": [], "tags": [], "sources": [{"path": "private-source.json"}],
             "facets": {"攝影": ["depth of field, BUY OUR CAMERA TODAY"]}}
            for index in range(3)
        ]
        expected_references = {"攝影": [{"id": "fixture:0", "techniques": ["depth of field"]},
                                        {"id": "fixture:1", "techniques": ["depth of field"]}],
                               "構圖": [], "燈光": []}
        guidance = {"guidance": "Keep the lantern sharp as the background falls away."}
        expected_plan = model_plan(spec)
        expected_plan["shots"][1]["lens_mm"] = 50
        requests = []

        def retrieve(url, body, *, timeout_s):
            requests.append(("retrieval", url, body))
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(guidance)}}]}

        def run_primary(args, cwd, timeout, *, text=None):
            if args[-1] == "--version":
                return "fixture-cli 1.2.3\n"
            message = json.loads(text)["message"]["content"]
            requests.append(("primary", json.loads(message.split("\n", 1)[1])))
            return json.dumps({"event": "result", "result": {"status": "SUCCESS", "structured_output": expected_plan}})

        with (patch.object(ai_review, "post_chat", side_effect=retrieve),
              patch.object(director_providers, "cli_run", side_effect=run_primary)):
            plan, report = director.draft(spec, records, None, 5)

        self.assertEqual([request[0] for request in requests], ["retrieval", "primary"])
        _, url, retrieval = requests[0]
        self.assertEqual((url, retrieval["model"]), (endpoint, "fixture-retriever"))
        self.assertEqual(retrieval["response_format"]["json_schema"]["schema"]["required"], ["guidance"])
        self.assertEqual([json.loads(message["content"]) for message in retrieval["messages"]
                          if message["role"] == "user"], [expected_references])
        primary = requests[1][1]
        self.assertEqual(primary["task"], "direct")
        prompt = json.loads(primary["messages"][1]["content"])
        self.assertEqual(prompt["premise"], spec["premise"])
        self.assertEqual(prompt["references"], expected_references)
        self.assertEqual(prompt["delegate_guidance"], guidance)
        self.assertEqual(plan, expected_plan)
        self.assertEqual(report["status"], "OK")
        attempts = report["director"].pop("attempts")
        self.assertEqual([(row["task"], row["provider"]) for row in attempts],
                         [("retrieval", "openai-compatible"), ("direct", "antigravity")])
        self.assertTrue(all(row["elapsed_seconds"] >= 0 for row in attempts))
        self.assertEqual(report["director"], {
            "selection_revision": 4,
            "stage_providers": {"plan": {"provider": "antigravity", "reason": "primary_director"}},
            "provider": {"name": "antigravity", "engine": "antigravity", "version": "fixture-cli 1.2.3",
                         "model": "fixture-planner"},
            "delegates": [{"task": "retrieval", "provider": {"name": "openai-compatible", "version": __version__,
                                                          "endpoint": endpoint, "model": "fixture-retriever"}}],
        })

        requests.clear()
        with (patch.object(ai_review, "post_chat", side_effect=OSError("fixture Basalt offline")) as post,
              patch.object(director_providers, "cli_run", side_effect=run_primary)):
            plan, report = director.draft(spec, records, None, 5)

        post.assert_called_once()
        self.assertEqual([(kind, payload["task"]) for kind, payload in requests], [("primary", "direct")])
        prompt = json.loads(requests[0][1]["messages"][1]["content"])
        self.assertEqual(prompt["references"], expected_references)
        self.assertNotIn("delegate_guidance", prompt)
        self.assertEqual(plan, expected_plan)
        self.assertEqual(report["director"]["delegates"], [])

    def test_adopted_plan_uses_local_execution_and_reuses_validated_receipt(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            created = work.new("quota-plan", "A lantern on water", "1", "32x32", 24, provider="antigravity")
            path = Path(created["manifest"])
            config = work.ROOT / "config"
            config.mkdir()
            produce.write_json(config / "tools.json", {"blender": sys.executable})
            library = work.ROOT / "library"
            library.mkdir()
            art_direction.adopt("quota-plan", lantern_direction() | {"locks": {}}, "Director", "Editor")
            spec = work.manifest("quota-plan")
            spec["director"]["delegates"] = [{"provider": director_providers.HTTP, "tasks": ["scene_plan"]}]
            produce.write_json(path, spec)
            valid = model_plan(work.manifest("quota-plan"))
            reply = {"choices": [{"message": {"content": json.dumps(valid)}}]}

            def fixture_build(plan, locked, stage, blender, work_path):
                builder = director.scene_builder
                produce.write_json(stage / builder.PLAN, plan)
                produce.write_json(stage / builder.STORYBOARD, scene_plan.storyboard(plan))
                (stage / builder.SCENE).write_bytes(b"scene")
                produce.write_json(stage / builder.BUILD, {"files": {
                    name: produce.sha256(stage / name) for name in (builder.PLAN, builder.STORYBOARD, builder.SCENE)
                }})
                return {"optical_validation": {}}

            with (patch.object(ai_review, "post_chat", return_value=reply) as post,
                  patch.object(director_providers, "cli_run", side_effect=AssertionError("No Antigravity call")),
                  patch.object(director.scene_builder, "build", side_effect=produce.ProduceError("fixture build error"))):
                before = path.read_bytes()
                with self.assertRaisesRegex(produce.ProduceError, "fixture build error"):
                    director.direct("quota-plan", library=library)
                self.assertEqual(path.read_bytes(), before)
                post.assert_called_once()

            with (patch.object(ai_review, "post_chat", side_effect=AssertionError("No repeat call")),
                  patch.object(director_providers, "cli_run", side_effect=AssertionError("No Antigravity call")),
                  patch.object(director.scene_builder, "build", side_effect=fixture_build) as build,
                  patch("clapperboard.theater_semantics.prepare_props",
                        return_value={"status": "AWAITING_PROP_REFERENCE"}) as prepare):
                first = director.direct("quota-plan", library=library)
                second = director.direct("quota-plan", library=library)
                build.assert_called_once()
                self.assertEqual(prepare.call_count, 2)
                self.assertEqual(first["prop_preparation"], second["prop_preparation"])
            self.assertEqual(first["report"], second["report"])
            self.assertNotIn("mode", first["director"])
            self.assertEqual(first["director"]["provider"]["name"], "antigravity")
            self.assertEqual(first["director"]["delegates"], [{"task": "scene_plan", "provider": {
                "name": "openai-compatible", "version": __version__,
                "endpoint": f"{ai_review.DEFAULT_BASALT_ENDPOINT}/v1/chat/completions",
                "model": ai_review.DEFAULT_MODEL_ALIAS,
            }}])
            self.assertTrue(first["cache_reused"] and second["cache_reused"])
            pin = first["context"]
            self.assertEqual(len(pin["sha256"]), 64)
            self.assertIn("work:quota-plan", pin["references"])
            stats = director_providers.status("quota-plan")["statistics"]
            self.assertEqual((stats["completed"], stats["reused"]), (1, 2))

    def test_execution_repair_cannot_replace_an_artistic_decision(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            work.new("quota-repair", "A lantern", "5", "320x180", 24, provider="antigravity")
            art_direction.adopt("quota-repair", lantern_direction() | {"locks": {}}, "Director", "Editor")
            spec = work.manifest("quota-repair")
            spec["director"]["delegates"] = [{"provider": director_providers.HTTP, "tasks": ["structured_repair"]}]
        valid = model_plan(spec)
        candidate = json.loads(json.dumps(valid))
        candidate["revision"] = 99
        candidate["unused_diagnostic"] = "Previous repair trace"
        altered = json.loads(json.dumps(valid))
        altered["shots"][0]["lens_mm"] += 5
        calls = []
        requests = []

        def perform(session, task, context, schema, *, validate=None, primary_only=False, stage=None):
            calls.append((task, primary_only))
            requests.append(context["messages"])
            reply = candidate if len(calls) == 1 else altered if task == "structured_repair" else valid
            return validate(reply)

        with patch.object(director_providers.Session, "perform", autospec=True, side_effect=perform):
            plan, _ = director.draft(spec, [], None, 5, allow_fallback=True)
        self.assertEqual(calls, [("scene_plan", False), ("structured_repair", False), ("scene_plan", False)])
        self.assertEqual(plan, art_direction.apply(valid, art_direction.active(spec)))
        self.assertEqual(sum(message["content"].count("emotional beats") for message in requests[0]), 1)
        repair = json.loads(requests[1][1]["content"])
        self.assertEqual(repair["locked_values"]["revision"], valid["revision"])
        self.assertNotIn("revision", repair["candidate"])
        self.assertNotIn("unused_diagnostic", repair["candidate"])
        self.assertEqual(repair["candidate"]["shots"], candidate["shots"])

    def test_art_direction_proposal_reuses_only_identical_intent(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            work.new("quota-art", "A lantern on water", "5", "32x32", 24)
            proposal = lantern_direction() | {"locks": {}}
            before = work.manifest_path("quota-art").read_bytes()
            calls = []

            def advise(session, task, context, schema, *, validate=None, stage=None):
                calls.append(task)
                return validate(proposal)

            with patch.object(director_providers.Session, "perform", autospec=True, side_effect=advise):
                first = self.command("art-direction", "propose", "quota-art", "--note", "Quiet")
                reused = self.command("art-direction", "propose", "quota-art", "--note", "Quiet")
                changed = self.command("art-direction", "propose", "quota-art", "--note", "Urgent")
            self.assertEqual(calls, ["art_direction", "art_direction"])
            self.assertEqual(first["result"], reused["result"])
            self.assertTrue(reused["cache_reused"])
            self.assertNotIn("cache_reused", changed)
            self.assertEqual(before, work.manifest_path("quota-art").read_bytes())

    def test_model_requires_camera_terms_and_discards_ad_copy(self):
        from clapperboard import visual

        spec = {"premise": "interior", "title": "pilot", "locked": {
            "frames": 24, "fps": 24, "width": 320, "height": 180,
        }}
        plan = director.template(spec)
        scene_plan.validate(plan)
        with self.assertRaisesRegex(ValueError, "model must supply"):
            scene_plan.require_model_camera(plan["shots"][0])
        facets = {"攝影": [{"id": "record-1", "fragment": "35mm depth of field, BUY OUR CAMERA TODAY"}]}
        result = visual.director_references(facets)
        self.assertIn("record-1", str(result))
        self.assertNotIn("BUY", str(result))

    def test_recovered_art_requests_one_primary_plan_with_anchor_briefs(self):
        from clapperboard import context_compile

        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            work_id = "recovered-art"
            work.new(work_id, "A lantern on water", "5", "320x180", 24)
            direction = art_direction.adopt(
                work_id, lantern_direction() | {"emotional_arc": [{"emotion": "Stillness", "frame": 42}]},
                "director", "technical recovery")
            spec = work.manifest(work_id)
            packet = context_compile.compile_context(work_id, task="direct", spec=spec, fresh=True, records=[])
            notes = [{"frame": 42, "shot": "unbuilt_shot", "status": "UNVERIFIED"}]
            plan = model_plan(spec) | {
                "anchor_briefs": {kind: {"name": kind, "description": "Director's image brief"}
                                  for kind in ("prop", "character", "scene")},
                "closing_subtitle": "The end.",
            }

            def respond(session, task, request, schema, *, validate, primary_only, stage=None):
                self.assertEqual(task, "direct")
                self.assertTrue(primary_only)
                body = json.loads(request["messages"][-1]["content"])
                self.assertEqual(body["director_shot_notes"], notes)
                self.assertEqual(body["adopted_art_direction"]["emotional_arc"], direction["emotional_arc"])
                self.assertIn("anchor_briefs", schema["required"])
                self.assertGreaterEqual(schema["properties"]["shots"]["maxItems"], 16)
                director_providers.check_shape(plan, schema)
                return validate(plan)

            recovery = {"director_shot_notes": notes}
            with patch.object(director_providers.Session, "perform", autospec=True, side_effect=respond) as perform:
                result, _ = director.draft(spec, [], "default", 900, packet=packet, art_recovery=recovery)
            perform.assert_called_once()
            self.assertEqual(result["anchor_briefs"], plan["anchor_briefs"])
            with patch.object(director_providers.Session, "perform", side_effect=ValueError("invalid plan")) as perform:
                with self.assertRaisesRegex(director_providers.ProviderUnavailable, "invalid plan"):
                    director.draft(spec, [], "default", 900, packet=packet, art_recovery=recovery)
            perform.assert_called_once()

    def test_legacy_director_projects_each_art_lesson_to_one_conclusion(self):
        from clapperboard import visual

        facets = {"攝影": [{"id": "art-lessons:fixture", "fragment": "Keep the rim cool. Previous test details."}]}
        with patch.object(visual, "shot_facets", return_value=facets):
            references = director._references("rim", [])
        self.assertEqual(references, {"攝影": [{"id": "art-lessons:fixture", "lesson": "Keep the rim cool."}]})

    def test_optical_warning_retries_model_but_preserves_authored_plan(self):
        spec = {"premise": "interior", "title": "pilot", "locked": {
            "frames": 24, "fps": 24, "width": 320, "height": 180,
        }}
        plan = model_plan(spec)
        plan["objects"] = [{"id": "prop", "primitive": "uvsphere", "material_id": plan["materials"][0]["id"],
                            "location": [0, 0, 0], "rotation_deg": [0, 0, 0], "scale": [0.5, 0.5, 0.48]}]
        shot = plan["shots"][0]
        shot.update(shot_size="MS", subject_id="prop", lens_mm=50,
                    keyframes=[{"frame": 0, "location": [0, -2.8, 0], "target": [0, 0, 0]}])
        saved = scene_plan.canonical(plan)
        warning, = scene_plan.optical_report(scene_plan.validate(plan))["warnings"]
        self.assertEqual(warning["sensor_height_mm"], 20.25)
        self.assertAlmostEqual(warning["height_ratio"], 0.8466, places=4)
        self.assertEqual(scene_plan.canonical(plan), saved)
        override = plan | {"shot_size_ranges": {"MS": [0.8, 0.9]}}
        self.assertFalse(scene_plan.optical_report(override)["warnings"])

        corrected_shot = shot | {"keyframes": [shot["keyframes"][0] | {"location": [0, -4.5, 0]}]}
        corrected = plan | {"shots": [corrected_shot, *plan["shots"][1:]]}

        def reply(value):
            return {"choices": [{"message": {"content": json.dumps(value)}}]}

        with patch.object(ai_review, "post_chat", side_effect=[reply(plan), reply(corrected)]) as post:
            actual, report = director.draft(spec, [], "http://127.0.0.1:8765", 5)
        self.assertEqual((actual, report["mode"]), (corrected, "model"))
        self.assertIn("height ratio", post.call_args.args[1]["messages"][-1]["content"])

    def test_revise_validates_only_the_target_and_protects_locked_shots(self):
        spec = {"premise": "interior", "title": "pilot", "locked": {
            "frames": 24, "fps": 24, "width": 320, "height": 180,
        }}
        original = model_plan(spec)
        original["shots"][0]["locked"] = True
        target = original["shots"][1]
        invalid = {**target, "end": target["end"] + 1}
        valid = {**target, "lens_mm": 65}

        def reply(shot):
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(shot)}}]}

        endpoint = "http://127.0.0.1:8765"
        with patch.object(ai_review, "post_chat", side_effect=[reply(invalid), reply(valid)]) as post:
            revised, report = director.revise(spec, original, target["id"], "push in", [], endpoint, 5)
            self.assertEqual(post.call_count, 2)
            request = post.call_args_list[0].args[1]
            schema = request["response_format"]["json_schema"]["schema"]
            self.assertEqual(set(schema["required"]), set(target))
            self.assertEqual(schema["properties"]["id"], {"const": target["id"]})
            self.assertEqual(schema["properties"]["locked"], {"const": False})
            prompt = json.loads(request["messages"][1]["content"])
            self.assertEqual(prompt["shot"], target)
            self.assertEqual(prompt["read_only_continuity"]["previous"]["id"], "shot_1")
            self.assertEqual(prompt["read_only_continuity"]["following"]["id"], "shot_3")
            self.assertNotIn("example", prompt)
            self.assertNotIn("shots", prompt)
            with self.assertRaisesRegex(produce.ProduceError, "Shot is locked"):
                director.revise(spec, original, "shot_1", "push in", [], endpoint, 5)
            self.assertEqual(post.call_count, 2)
        self.assertEqual(report["mode"], "model")
        self.assertEqual(revised["revision"], original["revision"] + 1)
        self.assertEqual(revised["shots"][1], valid)
        for i in (0, 2):
            self.assertEqual(scene_plan.checksum(revised["shots"][i]), scene_plan.checksum(original["shots"][i]))

    def test_lantern_editorial_intent_and_fine_grained_locks(self):
        fixture = Path(__file__).with_name("fixtures") / "lantern_scene_plan.json"
        plan = json.loads(fixture.read_bytes())
        locked = {"frames": 120, "fps": 24, "width": 320, "height": 180}
        scene_plan.validate(plan, locked)
        optics = scene_plan.optical_report(plan)
        self.assertEqual(len(optics["measurements"]), 5)
        self.assertFalse(optics["warnings"])
        paper = next(item for item in plan["materials"] if item["id"] == "lantern_paper")
        self.assertTrue(1.5 <= paper["emission_strength"] <= 3)
        moon = next(item for item in plan["lights"] if item["id"] == "moon_rim")
        self.assertFalse(moon["visible_glossy"])
        storyboard = scene_plan.storyboard(plan)
        self.assertEqual(storyboard["shots"][2]["transition_out"]["duration_frames"], 10)
        self.assertEqual([cue["frame"] for cue in storyboard["audio_cues"]], [0, 80])
        plan["locks"] = {"palette": True, "lighting_setup": True}
        plan["shots"][2]["locks"] = {"framing": True, "timing": True}
        old = plan["shots"][2]
        invalid = {**old, "lens_mm": 70, "description": "different"}
        response = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(invalid)}}]}
        with patch.object(ai_review, "post_chat", return_value=response) as post:
            revised, report = director.revise({"premise": "night", "locked": locked}, plan,
                                              "shot_3", "wider", [], "http://127.0.0.1:8765", 5, allow_fallback=True)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["status"], "FALLBACK")
        self.assertEqual(revised["shots"][2], old | {"description": old["description"] + "\nwider"})
        self.assertEqual(scene_plan.storyboard(revised)["audio_cues"], storyboard["audio_cues"])
        self.assertEqual(revised["shots"][:2], plan["shots"][:2])

    def test_offline_direction_shot_review_and_assembly_with_real_blender(self):
        blender = local_blender()
        if not all(Path(tool).is_file() for tool in (blender, produce.FFMPEG, produce.FFPROBE)):
            self.skipTest("Local Blender, FFmpeg and ffprobe are required")
        with tempfile.TemporaryDirectory() as temp, patch.object(work, "ROOT", Path(temp)):
            config = work.ROOT / "config"
            config.mkdir()
            produce.write_json(config / "tools.json", {"blender": str(blender)})
            library = work.ROOT / "library"
            (library / "smoke").mkdir(parents=True)
            record = {"id": "demo", "sha256": "demo", "models": [], "tags": [], "prompt": "廣角",
                      "facets": {"攝影": ["廣角"]}, "sources": [{"name": "fixture"}]}
            (library / "smoke" / "records.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

            target = "night-corridor"
            created = self.command("new", target, "--premise", "夜晚的走廊", "--fps", "24",
                                   "--duration", "1", "--size", "160x90")
            manifest = Path(created["manifest"])
            legacy = json.loads(manifest.read_bytes())
            del legacy["director"]
            legacy["render_quality"] = {"device": "CPU", "samples": 4}
            produce.write_json(manifest, legacy)

            direction = lantern_direction() | {"locks": {}, "procedural_formal": True}
            first_art = art_direction.adopt(target, direction, "Director", "Editor")["source"]["sha256"]

            def render_take(take, *options):
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=ResourceWarning, message=r"subprocess .* is still running")
                    self.command("render", target, "--take", take, *options)
                deadline = time.monotonic() + 100
                while True:
                    status = self.command("status", target, "--take", take)
                    if status["state"] == "REVIEW_REQUIRED":
                        return Path(status["log"]).read_text(encoding="utf-8", errors="replace")
                    if status["state"] != "RUNNING" or time.monotonic() >= deadline:
                        if status["state"] == "RUNNING":
                            self.command("cancel", target, "--take", take)
                        self.fail(Path(status["log"]).read_text(encoding="utf-8", errors="replace")[-5000:])
                    time.sleep(0.2)

            premise = "夜晚的走廊建立鏡頭"
            with patch.object(ai_review, "post_chat", side_effect=produce.ProduceError("offline fixture")):
                direct = self.command("direct", target, premise, "--library", str(library), "--allow-fallback")
            self.assertEqual(direct["status"], "FALLBACK")
            report = json.loads(Path(direct["report"]).read_bytes())
            self.assertEqual(len(report["briefs"]), 3)
            self.assertEqual(report["briefs"][0]["storyboard"]["path"], direct["storyboard"])
            self.assertEqual(json.loads(Path(direct["plan"]).read_bytes())["director"]["result"], "FALLBACK")
            self.assertTrue(any(hit["sources"] == record["sources"]
                                for group in report["briefs"][0]["facets"].values() for hit in group))
            pilot = self.command("pilot", target, "--take", "take-001")
            self.assertEqual(pilot["stills"], 3)
            receipt = json.loads(Path(pilot["reel_receipt"]).read_bytes())
            self.assertEqual(receipt["director"]["authored"]["plan_sha256"], report["plan_sha256"])
            self.assertEqual(receipt["director"]["authored"]["provider"]["name"], "openai-compatible")
            self.assertEqual(receipt["plugins"]["renderer"]["scene"]["sha256"],
                             produce.sha256(Path(direct["scene"])))

            original_raw = Path(direct["plan"]).read_bytes()
            original = json.loads(original_raw)
            self.assertTrue(all(shot["description"].endswith(premise) for shot in original["shots"]))
            first_receipt = Path(pilot["reel_receipt"]).read_bytes()
            review = ("shot-review", target, "--take", "take-001", "--shot", "shot_2",
                      "--reviewer", "temporary reviewer")
            self.command(*review, "--lock")
            with self.assertRaisesRegex(produce.ProduceError, "locked in pilot review"):
                director.direct(target, shot="shot_2", note="wider", library=library)
            self.command(*review, "--unlock")
            note = self.command(*review, "--note", "wider")
            self.assertEqual(note["note"], "wider")
            render_take("take-001")
            self.command("shot-review", target, "--take", "take-001", "--shot", "shot_1",
                         "--reviewer", "temporary reviewer", "--adopt")
            direction["color_script"]["palette_hex"] = ["#112233"]
            second_art = art_direction.adopt(target, direction, "Director", "Editor")["source"]["sha256"]
            self.command("direct", target, "--refresh-art", "--library", str(library))
            with patch.object(ai_review, "post_chat", side_effect=produce.ProduceError("offline fixture")):
                revised = self.command("direct", target, "--shot", "shot_2", "wider",
                                       "--library", str(library), "--allow-fallback")
            self.assertEqual((revised["status"], revised["revision"]), ("FALLBACK", 3))
            updated = json.loads(Path(revised["plan"]).read_bytes())
            for i in (0, 2):
                self.assertEqual(scene_plan.canonical(original["shots"][i]), scene_plan.canonical(updated["shots"][i]))
            self.assertEqual(updated["shots"][1]["lens_mm"], original["shots"][1]["lens_mm"] - 5)
            pilot2 = self.command("pilot", target, "--take", "take-002", "--assets-from", "take-001")
            adoption = self.command("shot-review", target, "--take", "take-002", "--shot", "shot_2",
                                    "--reviewer", "temporary reviewer", "--adopt", "--compare-to", "take-001")
            run = work.run_dir(target, "take-002")
            config = shot_review.configuration(run)
            self.assertIsNotNone(shot_review.accepted(run, config, target, "take-002", "shot_2"))
            comparison = adoption["comparison"]
            self.assertNotEqual(comparison["before"]["sha256"], comparison["after"]["sha256"])
            self.assertEqual(produce.sha256(run / comparison["path"]), comparison["sha256"])
            log = Path(pilot2["contact_sheet"]).with_name("pilot-console.log")
            stages = [line.split()[:3] for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
                      if line.startswith("STAGE ")]
            self.assertEqual(stages, [["STAGE", "reused", "shot_1"], ["STAGE", "rendered", "shot_2"],
                                      ["STAGE", "reused", "shot_3"]])
            self.assertEqual(Path(direct["plan"]).read_bytes(), original_raw)
            self.assertEqual(Path(pilot["reel_receipt"]).read_bytes(), first_receipt)
            old_spec = receipt["production_spec"]
            self.assertEqual(produce.sha256(Path(old_spec["path"])), old_spec["sha256"])

            before_render = self.command("assemble", target, "--take", "take-002", "--status")
            self.assertEqual([row["status"] for row in before_render["shots"]],
                             ["PENDING_REVIEW", "PENDING_RENDER", "PENDING_REVIEW"])
            review2 = ("shot-review", target, "--take", "take-002", "--reviewer", "temporary reviewer")
            for shot_id in ("shot_1", "shot_3"):
                self.command(*review2, "--shot", shot_id, "--adopt")
            switched = self.command("director", "use", target, "antigravity")
            self.assertEqual(switched["history"][-1]["director"]["provider"], "openai-compatible")
            self.assertIsNotNone(shot_review.accepted(run, config, target, "take-002", "shot_2"))
            cross_take = ("--shot-take", "shot_1=take-001")
            cross = self.command("assemble", target, "--take", "take-002", *cross_take, "--status")
            self.assertEqual((cross["shots"][0]["take"], cross["shots"][0]["status"]),
                             ("take-001", "APPROVED"), cross["shots"][0])
            missing = self.command("assemble", target, "--take", "take-002", "--shot-take",
                                   "shot_1=take-099", "--status")
            self.assertEqual(missing["shots"][0]["status"], "PENDING_SOURCE")
            unchanged = manifest.read_bytes()
            with patch.object(director_providers.Session, "perform", side_effect=director_providers.ProviderUnavailable(
                    "fixture quota", reason="quota")) as blocked_art:
                with self.assertRaises(director_providers.ProviderUnavailable):
                    art_direction.advise(target, "review")
            self.assertEqual(blocked_art.call_args.args[0], "art_review")
            self.assertEqual(unchanged, manifest.read_bytes())
            pending = director_providers.status(target)["statistics"]["tasks"]["art_review"]["recent"][0]
            self.assertEqual(pending["reason"], "quota")
            self.assertIn("art-direction", pending["retry_command"])
            render_log = render_take("take-002", "--from-take", "take-001")
            revised_shot = config["plugins"]["renderer"]["shots"][1]
            start, end = revised_shot["start_frame"], revised_shot["end_frame"]
            self.assertEqual([line for line in render_log.splitlines() if line.startswith("STAGE rendered ")],
                             [f"STAGE rendered shot_2 {frame}" for frame in range(start, end + 1)
                              if frame != (start + end) // 2])

            frame = work.renderer_work_dir(run) / "frames/0000.png"
            original_frame = frame.read_bytes()
            frame.write_bytes(original_frame + b"unverified")
            damaged = self.command("assemble", target, "--take", "take-002", "--status")
            self.assertEqual(damaged["shots"][0]["status"], "CORRUPT")
            self.assertIn(str(frame), damaged["shots"][0]["issue"])
            self.assertIn(hashlib.sha256(original_frame).hexdigest(), damaged["shots"][0]["issue"])
            self.assertIn(hashlib.sha256(frame.read_bytes()).hexdigest(), damaged["shots"][0]["issue"])
            frame.write_bytes(original_frame)

            alternate_frame = work.renderer_work_dir(work.run_dir(target, "take-001")) / "frames/0000.png"
            original_alternate = alternate_frame.read_bytes()
            alternate_frame.write_bytes(original_alternate + b"unverified")
            damaged = self.command("assemble", target, "--take", "take-002", *cross_take, "--status")
            self.assertEqual(damaged["shots"][0]["status"], "CORRUPT")
            self.assertIn(str(alternate_frame), damaged["shots"][0]["issue"])
            self.assertIn(hashlib.sha256(original_alternate).hexdigest(), damaged["shots"][0]["issue"])
            self.assertIn(hashlib.sha256(alternate_frame.read_bytes()).hexdigest(), damaged["shots"][0]["issue"])
            alternate_frame.write_bytes(original_alternate)

            audio = work.manifest_path(target).parent / "audio"
            audio.mkdir()
            tracks = {"music": audio / "score.wav", "dialogue": audio / "dialogue.wav"}
            for path, frequency, amplitude in ((tracks["music"], 440, 6000),
                                                (tracks["dialogue"], 2110, 15000)):
                with wave.open(str(path), "wb") as wav:
                    wav.setparams((1, 2, 48000, 0, "NONE", ""))
                    samples = array("h", (round(amplitude * math.sin(2 * math.pi * frequency * i / 48000))
                                          for i in range(56000)))
                    wav.writeframes(samples.tobytes())
            self.command(*review2, "--shot", "shot_3", "--note", "One more revision")
            gap = self.command("assemble", target, "--take", "take-002", "--status")
            self.assertEqual([row["status"] for row in gap["shots"]], ["APPROVED", "APPROVED", "PENDING_REVIEW"])
            with redirect_stdout(io.StringIO()) as blocked:
                self.assertEqual(main(("assemble", target, "--take", "take-002")), 1)
            self.assertNotIn("receipt", json.loads(blocked.getvalue()))
            self.command(*review2, "--shot", "shot_3", "--adopt")

            report, cut, expected = assemble.prepare_shots(target, "take-002", "audio/score.wav", "audio/dialogue.wav")
            self.assertTrue(report["ready"])
            music = tracks["music"]
            raw = music.read_bytes()
            music.write_bytes(raw + b"changed after preparation")
            with self.assertRaisesRegex(produce.ProduceError, "SHA-256 mismatch"):
                assemble.deliver(target, cut, expected)
            music.write_bytes(raw)
            arguments = ("assemble", target, "--take", "take-002", "--music", "audio/score.wav",
                         "--dialogue", "audio/dialogue.wav", *cross_take,
                         "--music-in", "2", "--music-out", "26", "--music-fade-in", "3",
                         "--music-fade-out", "3", "--music-gain-db", "-3",
                         "--dialogue-in", "2", "--dialogue-out", "8", "--dialogue-at", "8",
                         "--dialogue-fade-in", "1", "--dialogue-fade-out", "1")
            delivered = self.command(*arguments, "--duck")
            self.assertTrue(delivered["technical_qc"])
            receipt_path = Path(delivered["receipt"])
            receipt_bytes = receipt_path.read_bytes()
            final = json.loads(receipt_bytes)
            self.assertNotIn("mode", final["director"]["selection"])
            self.assertEqual(final["director"]["sources"]["take-002"]["result"], "FALLBACK")
            self.assertEqual(final["director"]["rendered"]["take-002"]["selection"]["provider"],
                             "antigravity")
            self.assertEqual(final["inputs"]["frames"]["count"], 24)
            self.assertEqual({item["role"]: item["sha256"] for item in final["audio_tracks"]},
                             {role: produce.sha256(path) for role, path in tracks.items()})
            mixed_cut = json.loads(Path(delivered["cut"]).read_bytes())
            self.assertEqual([clip["art_direction_sha256"] for clip in mixed_cut["clips"]],
                             [first_art, second_art, second_art])
            self.assertEqual(final["art_direction_by_clip"],
                             [{"clip": i, "sha256": digest} for i, digest in enumerate((first_art, second_art, second_art))])
            self.assertEqual([Path(clip["source"]["take"]).parent.name for clip in mixed_cut["clips"]],
                             ["take-001", "take-002", "take-002"])
            cut_evidence = mixed_cut["approval_evidence"]
            self.assertEqual(sum(Path(path).parent.name == "shots" for path in cut_evidence), 6)
            for artifact in final["outputs"].values():
                self.assertEqual(artifact["sha256"], produce.sha256(Path(artifact["path"])))
            self.assertEqual(final["audio_tracks"], mixed_cut["audio_tracks"])
            self.assertEqual(final["ducking"], mixed_cut["ducking"])
            self.assertEqual(final["ducking"], edit.DUCKING)
            cues = {track["role"]: track for track in final["audio_tracks"]}
            self.assertEqual((cues["music"]["fade_in_frames"], cues["music"]["fade_out_frames"],
                              cues["music"]["gain_db"]), (3, 3, -3))
            self.assertEqual((cues["dialogue"]["in_frame"], cues["dialogue"]["out_frame"],
                              cues["dialogue"]["at_frame"]), (2, 8, 8))
            checks = final["technical_qc"]["checks"]
            self.assertTrue(all(checks[name] for name in ("full_decode", "audio_duration", "video_duration")))
            uncompressed = self.command(*arguments)
            video = final["outputs"]["video"]["path"]
            baseline = uncompressed["outputs"]["video"]["path"]
            pcm = subprocess.run([str(produce.FFMPEG), "-v", "error", "-i", video,
                                  "-map", "0:a:0", "-ac", "1", "-f", "s16le", "-"],
                                 check=True, capture_output=True, timeout=10)
            self.assertLessEqual(abs(len(pcm.stdout) // 2 - 48000), 1024)

            def rms(path, frequency, start, end):
                filters = f"bandpass=f={frequency}:t=h:w=40,atrim=start={start}:end={end},astats"
                measurement = subprocess.run(
                    [str(produce.FFMPEG), "-hide_banner", "-i", path, "-vn", "-af", filters, "-f", "null", "-"],
                    check=True, capture_output=True, encoding="utf-8", errors="replace", timeout=10,
                )
                return float(re.findall(r"RMS level dB: (-?[0-9.]+)", measurement.stderr)[-1])

            before = rms(video, 440, 0.18, 0.28)
            during = rms(video, 440, 0.42, 0.50)
            after = rms(video, 440, 0.74, 0.82)
            self.assertAlmostEqual(before, after, delta=1)
            self.assertLess(during, rms(baseline, 440, 0.42, 0.50) - 6)
            self.assertLess(during, before - 6)
            self.assertLess(rms(video, 440, 0.008, 0.025), before - 10)
            self.assertLess(rms(video, 440, 0.975, 0.995), after - 10)
            self.assertGreater(rms(video, 2110, 0.42, 0.50), rms(video, 2110, 0.18, 0.28) + 15)
            self.assertEqual(self.command(*arguments, "--duck")["receipt"], delivered["receipt"])
            self.assertEqual(receipt_bytes, receipt_path.read_bytes())
