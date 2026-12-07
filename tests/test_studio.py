import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from clapperboard import (
    art_direction,
    assemble,
    diagnose,
    director_providers,
    director_receipts,
    image_first,
    mesh,
    pilot_visibility,
    plan_fit,
    produce,
    scene_plan,
    shot_review,
    storyboard_renderer,
    strata_runtime,
    studio,
    studio_api,
    theater,
    visual,
    work,
)


def png(color: bytes) -> bytes:
    def chunk(kind, content):
        return (
            struct.pack(">I", len(content))
            + kind
            + content
            + struct.pack(">I", zlib.crc32(kind + content))
        )

    corners = (b"\0" + color * 2) * 2
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(corners))
        + chunk(b"IEND", b"")
    )


class TestStudioHome(unittest.TestCase):
    def test_shortcut_argv_starts_home_without_work(self):
        from clapperboard.__main__ import main

        with (
            patch.object(studio, "StudioServer") as constructor,
            patch("clapperboard.cli_output.ready") as ready,
            patch.object(studio.sys.stdout, "isatty", return_value=True),
            patch.object(studio.webbrowser, "open") as browser,
        ):
            server = constructor.return_value.__enter__.return_value
            server.server_port = 8090
            self.assertEqual(main(["studio"]), 0)
        constructor.assert_called_once_with(None, 8090)
        server.serve_forever.assert_called_once_with()
        ready.assert_called_once_with("http://127.0.0.1:8090/")
        browser.assert_called_once_with("http://127.0.0.1:8090/")

    def test_installer_shortcut_opens_the_browser_with_token(self):
        with (
            patch.object(studio, "StudioServer") as constructor,
            patch("clapperboard.cli_output.ready"),
            patch.object(studio.webbrowser, "open", return_value=True) as browser,
        ):
            server = constructor.return_value.__enter__.return_value
            server.server_port = 32109
            server.token = "fixture-token"
            self.assertEqual(studio.main(["--open", "--port", "0"]), 0)
        constructor.assert_called_once_with(None, 0)
        browser.assert_called_once_with("http://127.0.0.1:32109/?token=fixture-token")
        self.assertTrue(server.browser_bound)

    def test_spa_shell_and_assets_serve_without_unsafe_inline(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)):
            with studio.StudioServer(None, 0) as server:
                runner = threading.Thread(target=server.serve_forever, daemon=True)
                runner.start()
                client = build_opener(ProxyHandler({}))
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    with client.open(base + "/", timeout=5) as resp:
                        html_doc = resp.read().decode("utf-8")
                        csp = resp.headers["Content-Security-Policy"]
                        self.assertEqual(resp.headers["Cache-Control"], "no-store")
                    self.assertIn("script-src 'self'", csp)
                    self.assertIn("style-src 'self'", csp)
                    self.assertNotIn("unsafe-inline", csp)
                    self.assertIn("frame-ancestors 'none'", csp)
                    self.assertIn(server.token, html_doc)
                    self.assertIn("/assets/app.js", html_doc)
                    with client.open(base + "/assets/app.js", timeout=5) as resp:
                        self.assertIn("application/javascript", resp.headers["Content-Type"])
                    with client.open(base + "/assets/styles/studio.css", timeout=5) as resp:
                        self.assertIn("text/css", resp.headers["Content-Type"])
                    with self.assertRaises(HTTPError) as missing_asset:
                        client.open(base + "/assets/../studio.py", timeout=5)
                    self.assertEqual(missing_asset.exception.code, 404)
                    missing_asset.exception.close()
                finally:
                    server.shutdown()
                    runner.join(3)

    def test_lobby_discovers_both_tracked_and_local_works_and_creates_work_over_http(self):
        from clapperboard import dependencies

        pin = {
            "path": "weights/fixture.bin",
            "size": 1073741824,
            "license": "MIT",
            "license_url": "https://example.invalid/LICENSE",
        }
        model = {
            "id": "fixture-model",
            "status": "BLOCKED",
            "missing": {"model": pin["path"]},
            "setup_downloads": [pin],
            "blockers": [{"code": "runtime_missing"}],
        }
        setup = {
            "comfyui": {
                "available": False,
                "found": [{"usable": True, "comfyui": "C:/ComfyUI", "python": "C:/ComfyUI/python.exe"}],
            },
            "models_root": "C:/models",
            "model_folder_choices": ["C:/ComfyUI/models"],
            "capabilities": {"director_llm": model},
        }
        started, finished = threading.Event(), threading.Event()

        def fake_produce(work_id, take, stage, update, *, music=None):
            update("render", frames=[2, 4])
            started.set()
            if not finished.wait(5):
                raise ValueError("test timed out")
            path = work.local_manifest(work_id).with_name("receipt.json")
            produce.write_json(path, {"user_acceptance": "PENDING"})
            return {"receipt": str(path)}

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(work, "ROOT", Path(folder)),
            patch.object(dependencies, "status", return_value=setup),
            patch.object(studio, "produce_work", side_effect=fake_produce) as create,
            studio.StudioServer(None, 0) as server,
        ):
            work.new("tracked-film", "Tracked premise", "2", "640x360", 24, local=False)
            runner = threading.Thread(target=server.serve_forever, daemon=True)
            runner.start()
            client = build_opener(ProxyHandler({}))
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with client.open(base + "/api/setup", timeout=5) as resp:
                    setup_json = json.loads(resp.read())
                self.assertFalse(setup_json["ready_for_first_film"])
                self.assertEqual(setup_json["model_folder_choices"], ["C:/ComfyUI/models"])
                self.assertEqual(setup_json["capabilities"]["director_llm"]["setup_downloads"][0]["size_gib"], 1.0)

                payload = {
                    "title": "月球來信",
                    "premise": "一封來自月球的信。",
                    "size": "360x640",
                    "duration": "2",
                    "auto_produce": True,
                }
                with self.assertRaises(HTTPError) as denied:
                    client.open(
                        Request(
                            base + "/api/works",
                            data=json.dumps(payload).encode(),
                            headers={"Content-Type": "application/json"},
                        ),
                        timeout=5,
                    )
                self.assertEqual(denied.exception.code, 403)
                denied.exception.close()

                with client.open(
                    Request(
                        base + "/api/works",
                        data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json", "X-Studio-Token": server.token},
                    ),
                    timeout=5,
                ) as resp:
                    self.assertEqual(resp.status, 201)
                    created_resp = json.loads(resp.read())
                created_id = created_resp["work_id"]
                self.assertTrue(started.wait(5))
                spec = work.manifest(created_id)
                self.assertEqual((spec["title"], spec["premise"], spec["locked"]["height"]), (payload["title"], payload["premise"], 640))
                self.assertEqual(create.call_args.args[:3], (created_id, studio.PRODUCTION_TAKE, "direct"))

                with client.open(base + "/api/works", timeout=5) as resp:
                    works_resp = json.loads(resp.read())
                work_ids = [w["work_id"] for w in works_resp["works"]]
                self.assertIn("tracked-film", work_ids)
                self.assertIn(created_id, work_ids)
                created_card = next(w for w in works_resp["works"] if w["work_id"] == created_id)
                self.assertTrue(created_card["active"])
                self.assertEqual(created_card["job"]["frames"], [2, 4])

                finished.set()
                for _ in range(100):
                    if studio.production_state(created_id)["state"] == "done":
                        break
                    threading.Event().wait(0.01)
                self.assertEqual(studio.production_state(created_id)["state"], "done")
            finally:
                finished.set()
                server.shutdown()
                runner.join(3)

    def test_home_resumes_cli_take_and_preserves_explicit_audio_selection(self):
        from clapperboard import dependencies

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(work, "ROOT", Path(folder)),
            patch.object(dependencies, "status", return_value={}),
            studio.StudioServer(None, 0) as server,
        ):
            work.new("existing-film", "An existing film", "4", "640x360", 24, local=True)
            take = "take-004"
            run = work.run_dir("existing-film", take)
            run.mkdir(parents=True)
            timeline = run / "timeline.json"
            produce.write_json(timeline, {"count": 96})
            (run / "pilot_contact.jpg").write_bytes(b"preserved pilot fixture")
            source = work.local_manifest("existing-film").parent
            track = source / "audio" / "foley-master.wav"
            track.parent.mkdir()
            track.write_bytes(b"existing master fixture")
            progress = source / "studio-production.json"
            checksum = produce.sha256(timeline)
            self.assertFalse(progress.exists())

            runner = threading.Thread(target=server.serve_forever, daemon=True)
            runner.start()
            client = build_opener(ProxyHandler({}))
            base = f"http://127.0.0.1:{server.server_port}"
            calls = threading.Event()

            def prepare(work_id, selected_take, stage, update, *, music=None):
                calls.set()
                raise produce.ProduceError("Review still required")

            try:
                with client.open(base + "/api/works", timeout=5) as resp:
                    lobby = json.loads(resp.read())
                card = lobby["works"][0]
                self.assertEqual(card["resumable_takes"][0]["take"], "take-004")
                self.assertEqual(card["resumable_takes"][0]["stage_label"], "審查試拍")
                self.assertIn("audio/foley-master.wav", card["audio_tracks"])
                self.assertFalse(progress.exists())

                with patch.object(studio, "produce_work", side_effect=prepare) as produce_film:
                    with self.assertRaises(HTTPError) as denied:
                        client.open(
                            Request(
                                base + "/api/works/existing-film/production/start",
                                data=json.dumps({"take": take, "music": "../other.wav"}).encode(),
                                headers={"Content-Type": "application/json", "X-Studio-Token": server.token},
                            ),
                            timeout=5,
                        )
                    self.assertEqual(denied.exception.code, 400)
                    denied.exception.close()
                    produce_film.assert_not_called()

                    with client.open(
                        Request(
                            base + "/api/works/existing-film/production/start",
                            data=json.dumps({"take": take, "music": "audio/foley-master.wav"}).encode(),
                            headers={"Content-Type": "application/json", "X-Studio-Token": server.token},
                        ),
                        timeout=5,
                    ) as resp:
                        self.assertEqual(resp.status, 202)
                    self.assertTrue(calls.wait(5))
                    self.assertEqual(produce_film.call_args.args[:3], ("existing-film", take, "review"))
                    self.assertEqual(produce_film.call_args.kwargs, {"music": "audio/foley-master.wav"})
                    for _ in range(100):
                        state = studio.production_state("existing-film")
                        if state["state"] == "error":
                            break
                        threading.Event().wait(0.01)
                    self.assertEqual((state["take"], state["music"], state["state"]), (take, "audio/foley-master.wav", "error"))
                self.assertEqual(produce.sha256(timeline), checksum)
            finally:
                server.shutdown()
                runner.join(3)

    def test_browser_window_lifecycle_has_a_navigation_grace_period(self):
        with studio.StudioServer(None, 0) as server:
            server.browser_bound = True
            server.browser_until = 45
            with patch.object(studio.time, "monotonic", return_value=10), patch.object(studio.threading, "Thread") as thread:
                server.browser_event("open", "first")
                server.browser_event("close", "first")
                server.service_actions()
                thread.assert_not_called()
                server.browser_event("open", "second")
                server.service_actions()
                thread.assert_not_called()
                server.browser_event("close", "second")
            with patch.object(studio.time, "monotonic", return_value=15), patch.object(studio.threading, "Thread") as thread:
                server.service_actions()
                thread.assert_called_once_with(target=server.shutdown, daemon=True)

    def test_setup_uses_resolver_downloads_and_collapses_when_ready(self):
        from clapperboard import dependencies, tool_paths

        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "tool.exe"
            exe.touch()
            ready = {"status": "READY", "id": "fixture"}
            capabilities = dict.fromkeys(studio.FIRST_FILM_CAPABILITIES, ready)
            info = {"comfyui": {"available": True, "found": []}, "models_root": str(exe.parent), "capabilities": capabilities}
            with (
                patch.object(tool_paths, "blender_path", return_value=exe),
                patch("clapperboard.produce.FFMPEG", exe),
                patch("clapperboard.produce.FFPROBE", exe),
            ):
                self.assertTrue(studio_api.setup_payload(info)["ready_for_first_film"])
                video_missing = info | {"capabilities": capabilities | {"video_i2v": {"status": "BLOCKED"}}}
                self.assertFalse(studio_api.setup_payload(video_missing)["ready_for_first_film"])
        options = dependencies._basalt_slots()["model"]
        row = {
            "ready": False,
            "missing": {"model": options["path"]},
            "model_pins": {"model": [options]},
            "cost": {"paid": False},
            "license": {"commercial_gate": False},
            "blockers": [],
        }
        self.assertEqual(dependencies.setup_downloads(row), [options])
        setup = studio_api.setup_payload({
            "comfyui": {"available": True, "found": []},
            "models_root": "C:/models",
            "capabilities": {"director_llm": {"id": "basalt-qwen4-35b", "status": "BLOCKED", "setup_downloads": [options]}},
        })
        self.assertEqual(setup["capabilities"]["director_llm"]["setup_downloads"][0]["size_gib"], 42.26)

    def test_production_resume_waits_for_existing_gpu_queue_and_delivers(self):
        queued = {"state": "QUEUED", "pid": 12, "progress": {"frames": [0, 48]}}
        running = {"state": "RUNNING", "pid": 12, "progress": {"frames": [25, 48]}}
        done = {"state": "REVIEW_REQUIRED", "pid": None}
        with (
            patch.object(work, "status", side_effect=[queued, queued, running, done]),
            patch.object(work, "render") as render,
            patch.object(produce.time, "sleep"),
            patch.object(image_first, "review_production", return_value=None),
            patch.object(assemble, "prepare_shots", return_value=({"ready": True}, {"cut": 1}, {"pins": 2})) as prepare,
            patch.object(assemble, "deliver", return_value={"receipt": "fixture"}) as deliver,
        ):
            update = Mock()
            self.assertEqual(
                produce.produce_work("film", "studio-001", "render", update, music="audio/foley.wav"),
                {"receipt": "fixture"},
            )
        render.assert_not_called()
        update.assert_any_call("render", frames=[0, 48], queued=True)
        self.assertEqual(update.call_args.args, ("deliver",))
        prepare.assert_called_once_with("film", "studio-001", "audio/foley.wav", None)
        deliver.assert_called_once_with("film", {"cut": 1}, {"pins": 2})

    def test_missing_analysis_reports_exact_native_pilot_prerequisite(self):
        with (
            patch.object(work, "manifest", return_value={}),
            patch.object(work, "run_dir"),
            patch.object(work, "renderer_config", return_value={"plugins": {"renderer": {}}}),
            patch.object(image_first, "prepare_production", return_value=False),
            patch.object(pilot_visibility, "required", return_value=True),
            patch.object(diagnose, "probe_image_analysis", return_value={"available": False}),
            patch.object(pilot_visibility, "review") as review,
            patch.object(work, "render") as render,
        ):
            with self.assertRaisesRegex(produce.ProduceError, "NumPy.*Pillow"):
                produce.produce_work("film", "studio-001", "review", Mock())
        review.assert_not_called()
        render.assert_not_called()

    def test_generated_take_uses_existing_render_and_pins_motion_review(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)):
            work.new("film", "The test fixture film", "1", "320x180", 24)
            key = director_receipts.key("film", "candidate_review_t2", {"shot": "opening"})
            director_receipts.save("film", key, "candidate_review_t2", {"decision": "ADOPT"}, {"scope": "test"})
            path = director_receipts.attempt_directory("film", key) / "receipt.json"
            checksum = produce.sha256(path)
            with (
                patch.object(image_first, "prepare_production", return_value=True) as prepared,
                patch.object(image_first, "review_production", return_value={"opening": key}) as review,
                patch.object(work, "pilot") as pilot,
                patch.object(pilot_visibility, "review") as native_review,
                patch.object(work, "status", side_effect=[{"state": "PILOT_READY"}, {"state": "REVIEW_REQUIRED"}]),
                patch.object(work, "render") as render,
                patch.object(assemble, "prepare_shots", return_value=({"ready": True}, {}, {})),
                patch.object(assemble, "deliver") as deliver,
            ):
                produce.produce_work("film", "studio-001", "pilot", Mock())
            prepared.assert_called_once_with("film", "studio-001")
            pilot.assert_not_called()
            native_review.assert_not_called()
            render.assert_called_once_with("film", "studio-001")
            review.assert_called_once_with("film", "studio-001")
            deliver.assert_called_once_with(
                "film",
                {"director": {"motion_reviews": {"opening": {"key": key, "sha256": checksum}}}},
                {path: checksum},
            )


class TestStudio(unittest.TestCase):
    work_id = "night-lantern"
    shot = "wide"
    current = "take-002"
    previous = "take-001"
    version = {"path": "fixture-blender", "version": "Blender fixture", "build_hash": "test"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="clapperboard-studio-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        scope = patch.object(work, "ROOT", self.root)
        scope.start()
        self.addCleanup(scope.stop)
        binary = patch.object(storyboard_renderer, "version", return_value=self.version)
        binary.start()
        self.addCleanup(binary.stop)
        created = work.new(self.work_id, "Lantern at night", "0.5", "64x48", 24, provider="antigravity")
        self.directory = Path(created["manifest"]).parent
        self.storyboard = Path(created["storyboard"])
        produce.write_json(self.storyboard, {"shots": [{
            "id": self.shot,
            "description": "Water at night",
            "marker": self.shot,
            "start_frame": 0,
            "end_frame": 11,
        }]})
        (self.directory / "scene.blend").write_bytes(b"fixture")
        (self.directory / "reference.png").write_bytes(png(b"\xff\x00\x00"))
        (self.root / "outside.png").write_bytes(png(b"\x00\xff\x00"))
        spec = work.manifest(self.work_id)
        spec["production"] = {"renderer": "blender-storyboard", "scene": "scene.blend"}
        produce.write_json(work.manifest_path(self.work_id), spec)
        direction = {
            "theme": "Lantern",
            "visual_language": "Procedural",
            "camera_style": "Still",
            "lighting_motivation": "Lantern",
            "color_script": {"look": "AgX - Punchy", "exposure_ev": 0, "palette_hex": ["#ABCDEF"]},
            "emotional_arc": [{"frame": 0, "emotion": "Quiet"}],
            "locks": {},
            "procedural_formal": True,
        }
        art_direction.adopt(self.work_id, direction, "fixture", "fixture")
        spec = work.manifest(self.work_id)
        self.take(self.previous, png(b"\x11\x22\x33"), spec)
        self.run = self.take(self.current, png(b"\xcc\xbb\xaa"), spec)
        self.server = studio.StudioServer(self.work_id, 0)
        self.addCleanup(self.server.server_close)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def take(self, name, still_bytes, spec):
        run = work.run_dir(self.work_id, name)
        identity = {"name": "blender-storyboard", "module_sha256": "fixture-module"}
        config = storyboard_renderer.configuration(spec, self.directory, self.version["path"], identity)
        shot = config["plugins"]["renderer"]["shots"][0]
        shot["plan_sha256"] = "fixture-plan"
        work.initialize_external(run, spec, config)
        rendered = work.renderer_work_dir(run)
        cache = rendered / "cache" / shot["cache_key"] / "5.png"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(still_bytes)
        cache.with_suffix(".png.sha256").write_text(produce.sha256(cache), encoding="ascii")
        (rendered / "pilot" / "shot_0000.png").write_bytes(still_bytes)
        return run

    def delivery_fixture(self, *, with_cover=False, cover_stage=None):
        folder = (
            self.root / "runs" / "works" / self.work_id / "assembly"
            / ("1" * 64) / "cut.edit" / ("2" * 64)
        )
        folder.mkdir(parents=True, exist_ok=True)
        video = folder / "video.mp4"
        video.write_bytes(b"fixture-video")
        outputs = {"video": {"path": str(video), "sha256": produce.sha256(video)}}
        if with_cover:
            cover = folder / "cover.png"
            cover.write_bytes(png(b"\xff\x00\x10"))
            outputs["cover"] = {"path": str(cover), "sha256": produce.sha256(cover)}
        row = {
            "schema": "clapperboard-receipt/1",
            "work": self.work_id,
            "job_id": "fixture-delivery",
            "created_at": "2026-12-06T00:00:00Z",
            "stages": {"encode": "done", "cover": cover_stage or ("done" if with_cover else "not_requested")},
            "outputs": outputs,
            "technical_qc": {"pass": True},
            "user_acceptance": "PENDING",
        }
        receipt = folder / "receipt.json"
        produce.write_json(receipt, row)
        return receipt, row

    def request(self, path="/", expected=200, data=None, headers=None, json_body=None):
        hdrs = dict(headers or {})
        body_bytes = data
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = Request(self.base + path, data=body_bytes, headers=hdrs)
        try:
            resp = self.opener.open(req, timeout=10)
        except HTTPError as exc:
            resp = exc
        with resp:
            self.assertEqual(resp.status, expected)
            return resp.read(), resp.headers

    def get(self, path="/", expected=200, headers=None):
        return self.request(path, expected, headers=headers)

    def get_json(self, path, expected=200, headers=None):
        body, hdrs = self.get(path, expected=expected, headers=headers)
        return json.loads(body.decode("utf-8")), hdrs

    def post_json(self, path, payload, expected=200, headers=None, token=None):
        hdrs = dict(headers or {})
        if token is not None:
            hdrs["X-Studio-Token"] = token
        body, hdrs_out = self.request(path, expected=expected, json_body=payload, headers=hdrs)
        return (json.loads(body.decode("utf-8")) if body else {}), hdrs_out

    def review(self, action, expected=200, token=None, headers=None, **extra):
        payload = {"take": self.current, "compare": self.previous, "reviewer": "fixture reviewer", "action": action, **extra}
        return self.post_json(f"/api/works/{self.work_id}/shots/{self.shot}/review", payload, expected=expected, token=token, headers=headers)

    def test_single_work_server_scopes_api_and_routes(self):
        work.new("other-work", "Other", "1", "64x48", 24)
        self.get("/work/other-work", expected=404)
        self.get("/api/works/other-work", expected=404)
        self.post_json("/api/works", {"title": "New", "premise": "P", "duration": "2", "size": "64x48"}, expected=404, token=self.server.token)
        works_resp, _ = self.get_json("/api/works")
        self.assertEqual([w["work_id"] for w in works_resp["works"]], [self.work_id])
        self.assertEqual(works_resp["scoped_work_id"], self.work_id)

    def test_qwen4_panel_reports_pending_storyboard_stage(self):
        spec = work.manifest(self.work_id)
        spec["director"] = studio_api.director_providers.initial(studio_api.director_providers.BASALT)
        produce.write_json(work.manifest_path(self.work_id), spec)
        key = director_receipts.key(self.work_id, "scene_plan", {"fixture": True})
        director_receipts.pending(self.work_id, key, "scene_plan", ["python", "-m", "clapperboard", "direct", self.work_id], "invalid_response", context={"stage": "opening", "failure": "bounds", "provider": {"name": studio_api.director_providers.BASALT}})
        payload = studio_api.work_payload(self.work_id)
        self.assertEqual(payload["director"]["basalt_status"]["state"], "pending")
        self.assertIn("opening · bounds", payload["director"]["basalt_status"]["label"])

    def test_delivery_playback_and_user_acceptance_preserve_receipt_and_media(self):
        delivered = self.root / "runs" / "works" / self.work_id / "assembly" / ("1" * 64) / "cut.edit" / ("2" * 64)
        delivered.mkdir(parents=True)
        video = delivered / "video.mp4"
        cover = delivered / "cover.jpg"
        video.write_bytes(b"0123456789abcdef")
        cover.write_bytes(b"\xff\xd8\xff\xe0fixture")
        receipt = delivered / "receipt.json"
        produce.write_json(receipt, {
            "schema": "clapperboard-receipt/1",
            "job_id": "cut-001",
            "work": self.work_id,
            "created_at": "2026-12-06T00:00:00Z",
            "outputs": {
                "video": {"path": str(video), "sha256": produce.sha256(video)},
                "cover": {"path": str(cover), "sha256": produce.sha256(cover)},
            },
            "technical_qc": {"pass": True, "checks": {"full_decode": True}},
            "user_acceptance": "PENDING",
        })
        key = produce.sha256(receipt)
        anchor = receipt.read_bytes()

        detail, _ = self.get_json(f"/api/deliveries/{key}")
        self.assertEqual(detail["acceptance"]["status"], "PENDING")
        self.assertTrue(detail["can_review"])

        data, headers = self.get(detail["video_url"], expected=206, headers={"Range": "bytes=2-5"})
        self.assertEqual(data, b"2345")
        self.assertEqual(headers["Content-Type"], "video/mp4")
        dl_data, dl_headers = self.get(detail["download_url"])
        self.assertEqual(dl_data, b"0123456789abcdef")
        self.assertIn("attachment; filename=", dl_headers["Content-Disposition"])

        form = {"decision": "ACCEPT", "reviewer": "林宏達", "note": "畫面清晰流暢"}
        self.post_json(f"/api/deliveries/{key}/review", form, expected=403)
        self.post_json(f"/api/deliveries/{key}/review", form, expected=403, token=self.server.token, headers={"Origin": "https://other.invalid"})
        res, _ = self.post_json(f"/api/deliveries/{key}/review", form, expected=200, token=self.server.token)
        self.assertEqual(res["acceptance"]["status"], "ACCEPTED")
        self.post_json(f"/api/deliveries/{key}/review", form | {"decision": "REJECT", "note": "再看一次"}, expected=200, token=self.server.token)
        detail_after, _ = self.get_json(f"/api/deliveries/{key}")
        self.assertEqual(detail_after["acceptance"]["status"], "REJECTED")
        self.assertEqual(len(detail_after["history"]), 2)
        self.assertEqual(receipt.read_bytes(), anchor)
        self.assertEqual(self.get(detail["cover_url"])[0], b"\xff\xd8\xff\xe0fixture")

    def test_delivery_audio_sidecar_requires_the_current_video_pin(self):
        delivered = self.root / "runs" / "works" / self.work_id / "assembly" / ("1" * 64) / "cut.edit" / ("2" * 64)
        delivered.mkdir(parents=True)
        video = delivered / "video.mp4"
        video.write_bytes(b"fixture-video")
        receipt = delivered / "receipt.json"
        produce.write_json(receipt, {
            "schema": "clapperboard-receipt/1",
            "job_id": "cut-002",
            "work": self.work_id,
            "created_at": "2026-12-06T00:00:00Z",
            "outputs": {"video": {"path": str(video), "sha256": produce.sha256(video)}},
            "technical_qc": {"pass": True, "checks": {"full_decode": True}},
            "user_acceptance": "PENDING",
        })
        key = produce.sha256(receipt)
        report = {
            "source_sha256": produce.sha256(video),
            "integrated_lufs": -15.2,
            "true_peak_dbtp": -1.5,
            "warnings": [],
            "ducking": {"status": "insufficient"},
        }
        with patch("clapperboard.audio_check.measure", return_value=report):
            res, _ = self.post_json(f"/api/deliveries/{key}/measure", {}, expected=200, token=self.server.token)
        self.assertEqual(res["audio_check_status"], "MEASURED")
        self.assertEqual(res["audio_check"]["integrated_lufs"], -15.2)

    def test_delivery_distinguishes_optional_and_missing_required_cover(self):
        receipt, row = self.delivery_fixture()
        key = produce.sha256(receipt)
        listings, _ = self.get_json("/api/deliveries")
        self.assertIn(key, [entry["id"] for entry in listings["deliveries"]])
        detail, _ = self.get_json(f"/api/deliveries/{key}")
        self.assertEqual(detail["state"], "COMPLETED")
        self.assertNotIn("cover", detail["outputs"])
        self.assertIsNone(detail["cover_url"])
        self.assertTrue(detail["can_review"])
        chunk, headers = self.get(detail["video_url"], expected=206, headers={"Range": "bytes=0-5"})
        self.assertEqual(chunk, b"fixture-video"[:6])
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.get(f"/media/delivery/{key}/cover", expected=404)

        row["stages"]["cover"] = "done"
        produce.write_json(receipt, row)
        key = produce.sha256(receipt)
        detail, _ = self.get_json(f"/api/deliveries/{key}")
        self.assertEqual(detail["state"], "FAILED")
        self.assertIn("cover", detail["first_error"])
        self.assertFalse(detail["can_review"])
        self.assertIsNone(detail["cover_url"])

    def test_delivery_shows_latest_attempt_failed_and_preserves_verified_receipt(self):
        receipt, row = self.delivery_fixture(with_cover=True)
        protected = {path: produce.sha256(path) for path in
                     [receipt, *(Path(item["path"]) for item in row["outputs"].values())]}
        produce.write_json(receipt.with_name("technical_qc.json"),
                           {"pass": False, "checks": {"locked_frames": False}})
        key = protected[receipt]
        detail, _ = self.get_json(f"/api/deliveries/{key}")
        self.assertEqual(detail["state"], "COMPLETED")
        self.assertEqual(detail["latest_attempt"]["state"], "FAILED")
        self.assertIn("locked_frames", detail["latest_attempt"]["first_error"])
        self.assertTrue(detail["can_review"])
        listings, _ = self.get_json("/api/deliveries")
        listed = next(entry for entry in listings["deliveries"] if entry["id"] == key)
        self.assertEqual(listed["latest_attempt"]["state"], "FAILED")
        self.get(detail["video_url"], expected=206, headers={"Range": "bytes=0-3"})
        self.get(detail["cover_url"])
        self.assertEqual({path: produce.sha256(path) for path in protected}, protected)

    def test_theater_get_scopes_refs_and_reports_stale_status_without_writes(self):
        original = work.manifest_path(self.work_id).read_bytes()
        route = f"/api/works/{self.work_id}/theater"
        payload, headers = self.get_json(route)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(payload["base"], theater.snapshot(self.work_id)["sha256"])
        self.assertEqual(payload["snapshot"]["sha256"], payload["base"])
        self.assertIn(f"shot:{self.work_id}/{self.shot}", {row["ref"] for row in payload["entries"]})
        self.assertEqual(payload["kinds"]["shot"], "鏡頭")
        stale = f"shot:{self.work_id}/{self.shot}@" + "0" * 64
        detail, _ = self.get_json(route + "?" + urlencode({"ref": stale}))
        self.assertEqual(detail["detail"]["status"], "STALE")
        self.get_json(route + "?" + urlencode({"ref": "object:other/actor"}), expected=400)
        self.get_json(route + "?frame=-1", expected=400)
        self.get_json(route + "?" + urlencode({"q": "x" * 161}), expected=400)
        self.assertEqual(work.manifest_path(self.work_id).read_bytes(), original)

    def test_theater_snapshot_is_token_guarded_and_saves_the_whole_snapshot(self):
        whole = theater.snapshot(self.work_id)
        frame = theater.snapshot(self.work_id, 3)
        self.assertNotEqual(frame["sha256"], whole["sha256"])
        route = f"/api/works/{self.work_id}/theater/snapshot"
        self.post_json(route, {}, expected=403)
        self.post_json(route, {}, expected=403, token=self.server.token,
                       headers={"Origin": "https://other.invalid"})
        self.post_json(route, {"frame": 3}, expected=400, token=self.server.token)
        result, _ = self.post_json(route, {}, expected=201, token=self.server.token)
        self.assertEqual(result["snapshot"]["sha256"], whole["sha256"])
        self.assertIsNone(result["snapshot"]["frame"])
        receipt = director_receipts.load(self.work_id, result["receipt"])
        self.assertEqual(receipt["task"], theater.SNAPSHOT)
        self.assertEqual(receipt["plan"]["sha256"], whole["sha256"])

    def test_theater_payload_lists_saved_snapshots_and_flags_bad_checksums(self):
        original = work.manifest_path(self.work_id).read_bytes()
        route = f"/api/works/{self.work_id}/theater"
        initial, _ = self.get_json(route)
        self.assertEqual(initial["saved_snapshots"], [])
        saved, _ = self.post_json(route + "/snapshot", {}, expected=201, token=self.server.token)
        director_receipts.save(self.work_id, "c" * 64, theater.SNAPSHOT,
                               {"sha256": "0" * 64, "entries": {}}, {"scope": "fixture"})
        payload, _ = self.get_json(route)
        rows = {row["sha256"]: row for row in payload["saved_snapshots"]}
        real = rows[saved["snapshot"]["sha256"]]
        self.assertEqual(real["receipt"], saved["receipt"])
        self.assertEqual(real["source_fingerprint"], saved["snapshot"]["source_fingerprint"])
        self.assertEqual(real["integrity"], "OK")
        self.assertIsNone(real["frame"])
        self.assertEqual(rows["0" * 64]["integrity"], "FAILED")
        self.assertEqual(rows["0" * 64]["receipt"], "c" * 64)
        self.assertEqual(len(director_receipts.for_tasks(self.work_id, theater.SNAPSHOT)), 2)
        self.assertEqual(work.manifest_path(self.work_id).read_bytes(), original)

    def test_theater_diff_compares_saved_snapshots_without_saving_another(self):
        old = theater.snapshot(self.work_id, save=True)
        count = len(director_receipts.for_tasks(self.work_id, theater.SNAPSHOT))
        storyboard = json.loads(self.storyboard.read_bytes())
        storyboard["shots"][0]["description"] = "<changed>"
        produce.write_json(self.storyboard, storyboard)
        route = f"/api/works/{self.work_id}/theater/diff"
        self.post_json(route, {"before": old["sha256"]}, expected=403)
        self.post_json(route, {"before": "broken"}, expected=400, token=self.server.token)
        result, _ = self.post_json(route, {"before": old["sha256"]}, token=self.server.token)
        self.assertEqual(result["diff"]["from"], old["sha256"])
        self.assertEqual(result["diff"]["to"], theater.snapshot(self.work_id)["sha256"])
        self.assertIn(f"shot:{self.work_id}/{self.shot}", result["diff"]["changed"])
        self.assertEqual(len(director_receipts.for_tasks(self.work_id, theater.SNAPSHOT)), count)
        searched, _ = self.get_json(
            f"/api/works/{self.work_id}/theater?" + urlencode({"q": "changed", "before": old["sha256"]})
        )
        self.assertTrue(any(row["ref"] == f"shot:{self.work_id}/{self.shot}" for row in searched["search"]))
        self.assertEqual(searched["diff"], result["diff"])
        self.assertEqual(len(director_receipts.for_tasks(self.work_id, theater.SNAPSHOT)), count)

    def test_workflow_catalog_lookup_and_unsupported_preview_are_read_only(self):
        workflow = Mock()
        workflow.current.return_value = None
        workflow.history.return_value = []
        workflow.diff.return_value = []
        workflow.validate.return_value = {"valid": False, "unsupported": ["CloudMissing"], "errors": []}
        graph = {"1": {"class_type": "CloudMissing", "inputs": {}}}
        route = f"/api/works/{self.work_id}/workflow"
        with (patch("clapperboard.workflow", workflow, create=True),
              patch.object(studio_api, "workflow_catalog", return_value={}) as read_catalog):
            payload, _ = self.get_json(route)
            self.assertEqual(payload["graph"], {})
            self.get_json(route + "?target=elsewhere", expected=400)
            payload, _ = self.get_json(route + "?target=comfy-cloud")
            self.assertEqual(payload["graph"], {})
            read_catalog.assert_not_called()
            read_catalog.return_value = {"AvailableNode": {}}
            payload, _ = self.get_json(route + "?" + urlencode({"target": "comfy-cloud", "class": "AvailableNode"}))
            self.assertEqual(payload["catalog"], {})
            self.assertEqual(payload["catalog_class"], "AvailableNode")
            read_catalog.assert_called_once_with(self.work_id, "comfy-cloud", ["AvailableNode"])
            result, _ = self.post_json(
                route + "/preview",
                {"target": "comfy-cloud", "operation": "import", "graph": graph},
                token=self.server.token,
            )
            self.assertEqual(result["validation"]["unsupported"], ["CloudMissing"])
            self.assertFalse(result["validation"]["valid"])
            workflow.save.assert_not_called()

    def test_workflow_preview_validates_without_writing_until_save(self):
        workflow = Mock()
        workflow.current.return_value = None
        workflow.diff.return_value = [{"node": "1"}]
        workflow.validate.return_value = {"valid": True, "unsupported": [], "errors": []}
        graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}}}
        catalog = {"SaveImage": {"input": {"required": {"filename_prefix": ["STRING", {}]}}}}
        version = "a" * 64
        workflow.save.return_value = {"sha256": version}
        route = f"/api/works/{self.work_id}/workflow"
        payload = {"target": "local", "operation": "import", "graph": graph}
        with (patch("clapperboard.workflow", workflow, create=True),
              patch.object(studio_api, "workflow_catalog", return_value=catalog) as read_catalog):
            preview, _ = self.post_json(route + "/preview", payload, token=self.server.token)
            self.assertEqual(preview["workflow"], graph)
            self.assertTrue(preview["validation"]["valid"])
            self.assertEqual(preview["diff"], [{"node": "1"}])
            read_catalog.assert_called_once_with(self.work_id, "local", {"SaveImage"})
            workflow.save.assert_not_called()
            saved, _ = self.post_json(route + "/save", payload, token=self.server.token)
            workflow.save.assert_called_once_with(
                self.work_id, graph, object_info=catalog, parent=None,
                operations=None, expected_head=None,
            )
            self.assertEqual(saved["sha256"], version)

    def test_workflow_node_operation_accepts_typed_json_values(self):
        workflow = Mock()
        workflow.current.return_value = "b" * 64
        workflow.history.return_value = []
        workflow.diff.return_value = []
        workflow.validate.return_value = {"valid": True, "unsupported": [], "errors": []}
        graph = {"1": {"class_type": "SaveImage", "inputs": {}}}
        workflow.load.return_value = graph
        applied = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}}}
        workflow.apply.return_value = applied
        route = f"/api/works/{self.work_id}/workflow/preview"
        with (patch("clapperboard.workflow", workflow, create=True),
              patch.object(studio_api, "workflow_catalog", return_value={"SaveImage": {}})):
            result, _ = self.post_json(route, {
                "target": "local", "operation": "set",
                "node_id": "1", "input": "filename_prefix", "value": "studio",
            }, token=self.server.token)
        self.assertEqual(workflow.apply.call_args.args[1], [
            {"op": "set", "id": "1", "input": "filename_prefix", "value": "studio"},
        ])
        self.assertEqual(result["workflow"], applied)

    def test_workflow_restore_requires_the_current_head_and_keeps_history(self):
        from clapperboard import workflow as workflow_module

        graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}}}
        changed = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "revised"}}}
        catalog = {"SaveImage": {
            "input": {"required": {"filename_prefix": ["STRING", {}]}},
            "output": [], "output_node": True,
        }}
        first = workflow_module.save(self.work_id, graph, object_info=catalog)
        second = workflow_module.save(self.work_id, changed, object_info=catalog)
        route = f"/api/works/{self.work_id}/workflow/restore"
        body = {"target": "local", "version": first["sha256"], "head": second["sha256"]}
        with patch.object(studio_api, "workflow_catalog", return_value=catalog) as read_catalog:
            self.post_json(route, body, expected=403)
            self.post_json(route, body, expected=403, token=self.server.token,
                           headers={"Origin": "https://other.invalid"})
            stale, _ = self.post_json(route, body | {"head": first["sha256"]}, expected=400, token=self.server.token)
            self.assertIn("重新載入", stale["error"])
            restored, _ = self.post_json(route, body, token=self.server.token)
        self.assertEqual(workflow_module.current(self.work_id), first["sha256"])
        self.assertEqual(restored["head"], first["sha256"])
        self.assertEqual(restored["current"], first["sha256"])
        self.assertEqual(restored["version"], first["sha256"])
        self.assertEqual(restored["parent"], second["sha256"])
        self.assertEqual(restored["workflow"], graph)
        self.assertEqual(restored["receipt"]["sha256"], first["sha256"])
        self.assertEqual(restored["diff"], first["diff"])
        self.assertEqual({row["sha256"] for row in workflow_module.history(self.work_id)},
                         {first["sha256"], second["sha256"]})
        self.assertEqual(workflow_module.load(self.work_id, second["sha256"]), changed)
        read_catalog.assert_called_once_with(self.work_id, "local", {"SaveImage"})

    def test_workflow_recipe_save_validates_and_refuses_different_content(self):
        from clapperboard.integrity import digest

        operations = [{"op": "set", "id": "1", "input": "filename_prefix", "value": "studio"}]
        route = f"/api/works/{self.work_id}/workflow/recipe/save"
        self.post_json(route, {"name": "replace-image", "operations": operations}, expected=403)
        self.post_json(route, {"name": "replace-image", "operations": operations}, expected=403,
                       token=self.server.token, headers={"Origin": "https://other.invalid"})
        saved, _ = self.post_json(route, {"name": "replace-image", "operations": operations},
                                  token=self.server.token)
        self.assertEqual(saved["recipe"]["sha256"], digest(operations))
        path = self.root / "runs" / "works" / self.work_id / "workflows" / "recipes" / "replace-image.json"
        anchor = path.read_bytes()
        for invalid in (
            {"name": "", "operations": operations},
            {"name": "Bad Name", "operations": operations},
            {"name": "replace-image", "operations": []},
            {"name": "replace-image", "operations": "nope"},
            {"name": "replace-image", "operations": operations, "extra": 1},
        ):
            with self.subTest(invalid=invalid):
                self.post_json(route, invalid, expected=400, token=self.server.token)
        different = operations + [{"op": "unset", "id": "1", "input": "filename_prefix"}]
        body, _ = self.post_json(route, {"name": "replace-image", "operations": different},
                                 expected=400, token=self.server.token)
        self.assertIn("different", body["error"])
        self.assertEqual(path.read_bytes(), anchor)
        same, _ = self.post_json(route, {"name": "replace-image", "operations": operations},
                                 token=self.server.token)
        self.assertEqual(same["recipe"]["sha256"], digest(operations))
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5) as conn:
            conn.sendall((
                f"POST {route} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.server.server_port}\r\n"
                "Content-Type: application/json\r\n"
                f"X-Studio-Token: {self.server.token}\r\n"
                "Content-Length: 524289\r\n\r\n"
            ).encode("ascii"))
            status = conn.recv(64).split(b"\r\n", 1)[0]
        self.assertIn(b"413", status)

    def test_workflow_recipe_apply_previews_without_writing(self):
        workflow = Mock()
        workflow.current.return_value = "b" * 64
        operations = [{"op": "set", "id": "1", "input": "filename_prefix", "value": "studio"}]
        applied = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}}}
        workflow.load.return_value = {"1": {"class_type": "SaveImage", "inputs": {}}}
        workflow.load_recipe.return_value = operations
        workflow.apply.return_value = applied
        workflow.diff.return_value = [{"id": "1"}]
        workflow.validate.return_value = {"valid": True, "unsupported": [], "errors": []}
        route = f"/api/works/{self.work_id}/workflow/recipe/apply"
        payload = {"target": "local", "name": "replace-image"}
        with (patch("clapperboard.workflow", workflow, create=True),
              patch.object(studio_api, "workflow_catalog", return_value={"SaveImage": {}})):
            self.post_json(route, payload, expected=403)
            result, _ = self.post_json(route, payload, token=self.server.token)
            workflow.load_recipe.assert_called_once_with(self.work_id, "replace-image")
            workflow.save.assert_not_called()
            self.post_json(route, {"target": "local", "name": "replace-image", "extra": 1},
                           expected=400, token=self.server.token)
            workflow.load_recipe.side_effect = ValueError("Workflow recipe integrity check failed")
            body, _ = self.post_json(route, payload, expected=400, token=self.server.token)
            self.assertIn("integrity", body["error"])
        self.assertEqual(result["recipe"], "replace-image")
        self.assertEqual(result["workflow"], applied)
        self.assertEqual(result["operations"], operations)
        self.assertEqual(result["diff"], [{"id": "1"}])
        self.assertTrue(result["validation"]["valid"])
        self.assertEqual(result["current"], "b" * 64)

    def test_workflow_recipe_apply_reads_the_recipe_without_moving_head(self):
        from clapperboard import workflow as workflow_module

        graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}}}
        catalog = {"SaveImage": {
            "input": {"required": {"filename_prefix": ["STRING", {}]}},
            "output": [], "output_node": True,
        }}
        version = workflow_module.save(self.work_id, graph, object_info=catalog)
        operations = [{"op": "set", "id": "1", "input": "filename_prefix", "value": "revised"}]
        workflow_module.save_recipe(self.work_id, "replace-image", operations)
        workflows = self.root / "runs" / "works" / self.work_id / "workflows"
        anchor = {path.relative_to(workflows).as_posix(): path.read_bytes()
                  for path in workflows.rglob("*") if path.is_file()}
        route = f"/api/works/{self.work_id}/workflow/recipe/apply"
        with patch.object(studio_api, "workflow_catalog", return_value=catalog):
            result, _ = self.post_json(route, {
                "target": "local", "version": version["sha256"], "name": "replace-image",
            }, token=self.server.token)
        self.assertEqual(workflow_module.current(self.work_id), version["sha256"])
        self.assertEqual(result["workflow"]["1"]["inputs"]["filename_prefix"], "revised")
        self.assertTrue(result["validation"]["valid"])
        self.assertEqual(result["operations"], operations)
        self.assertEqual(result["recipe"], "replace-image")
        self.assertTrue(any(row.get("id") == "1" for row in result["diff"]))
        self.assertEqual({path.relative_to(workflows).as_posix(): path.read_bytes()
                          for path in workflows.rglob("*") if path.is_file()}, anchor)

    def test_workflow_recipe_listing_reports_integrity_failures(self):
        from clapperboard import workflow as workflow_module
        from clapperboard.integrity import digest

        operations = [{"op": "set", "id": "1", "input": "filename_prefix", "value": "studio"}]
        workflow_module.save_recipe(self.work_id, "replace-image", operations)
        folder = self.root / "runs" / "works" / self.work_id / "workflows" / "recipes"
        (folder / "broken-recipe.json").write_text(json.dumps({
            "schema": workflow_module.RECIPE_SCHEMA, "name": "broken-recipe",
            "sha256": "0" * 64, "operations": operations,
        }), encoding="utf-8")
        payload, _ = self.get_json(f"/api/works/{self.work_id}/workflow/recipes")
        rows = {row["name"]: row for row in payload["recipes"]}
        self.assertEqual(rows["replace-image"], {
            "name": "replace-image", "sha256": digest(operations),
            "operations": 1, "integrity": "OK",
        })
        self.assertEqual(rows["broken-recipe"], {
            "name": "broken-recipe", "sha256": "0" * 64,
            "operations": 1, "integrity": "FAILED",
        })

    def test_workflow_writes_keep_the_token_guard_and_the_524288_byte_limit(self):
        workflow = Mock()
        workflow.current.return_value = None
        workflow.history.return_value = []
        workflow.diff.return_value = []
        workflow.validate.return_value = {"valid": True, "unsupported": [], "errors": []}
        route = f"/api/works/{self.work_id}/workflow/preview"
        small = {"target": "local", "operation": "import", "graph": {
            "1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}},
        }}
        large = {"target": "local", "operation": "import", "graph": {
            "1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x" * 300000}},
        }}
        with (patch("clapperboard.workflow", workflow, create=True),
              patch.object(studio_api, "workflow_catalog", return_value={})):
            self.post_json(route, small, expected=403)
            self.post_json(route, small, expected=403, token=self.server.token,
                           headers={"Origin": "https://other.invalid"})
            result, _ = self.post_json(route, large, token=self.server.token)
            self.assertIn("workflow", result)

    def test_dependencies_api_requires_token_and_consent(self):
        from clapperboard import ace_step, comfy_locate, dependencies, tela

        comfy_root = self.root / "comfy"
        comfy_root.mkdir(parents=True, exist_ok=True)
        models_root = self.root / "models"
        models_root.mkdir(parents=True, exist_ok=True)
        runtime_root = self.root / "runtime"
        runtime_root.mkdir(parents=True, exist_ok=True)
        with (
            patch.dict(os.environ, {"CLAPPERBOARD_MODELS": str(models_root)}),
            patch.object(comfy_locate, "configured", return_value=(comfy_root, comfy_root / "python.exe")),
            patch.object(visual, "RUNTIME", runtime_root),
            patch.object(ace_step, "RUNTIME", runtime_root / "ace"),
            patch.object(dependencies, "observed_runtime", return_value=(runtime_root / "python.exe", runtime_root / "observed-models")),
        ):
            setup, _ = self.get_json("/api/setup")
            self.assertIn("comfyui", setup)
            self.assertIn("tela", setup)
            self.post_json("/api/dependencies", {"action": "install", "consent": "yes"}, expected=403)
            with patch.object(dependencies, "start") as start:
                self.post_json("/api/dependencies", {"action": "install"}, expected=400, token=self.server.token)
                start.assert_not_called()
                self.post_json("/api/dependencies", {"action": "install", "consent": "yes"}, expected=200, token=self.server.token)
                start.assert_called_once_with(dependencies.install_comfyui)
            missing = {"installed": False, "version": "v0.4.11", "binary": "tela.exe", "license": "Tela", "license_url": "https://example.invalid", "modes": {"flf": {"available": False, "missing": ["weights"]}}}
            with patch.object(tela, "status", return_value=missing):
                setup_tela, _ = self.get_json("/api/setup")
                self.assertFalse(setup_tela["tela"]["installed"])
            with patch.object(dependencies, "start") as start:
                self.post_json("/api/dependencies", {"action": "install-tela", "consent": "yes"}, expected=200, token=self.server.token)
                start.assert_called_once_with(tela.install)

    def test_user_fitted_review_preserves_pending_receipt_and_binds_each_decision_to_evidence(self):
        spec = work.manifest(self.work_id)
        direction = art_direction.active(spec)
        plan = {
            "schema": "clapperboard-scene-plan/1",
            "work": self.work_id,
            "total_frames": 12,
            "shots": [{"id": self.shot, "start_frame": 0, "end_frame": 11, "description": "Water at night"}],
            "intent_fit": {
                "status": plan_fit.STATUS,
                "receipt": str(self.root / "runs" / "works" / self.work_id / "fit.receipt.json"),
                "sha256": "",
            },
        }
        fit_receipt = plan["intent_fit"]["receipt"]
        Path(fit_receipt).parent.mkdir(parents=True, exist_ok=True)
        produce.write_json(Path(fit_receipt), {"art_direction_sha256": art_direction.version_hash(direction), "adjustments": []})
        plan["intent_fit"]["sha256"] = produce.sha256(Path(fit_receipt))
        plan_path = self.directory / "scene_plan.json"
        produce.write_json(plan_path, plan)
        spec["production"]["scene_plan"] = "scene_plan.json"
        produce.write_json(work.manifest_path(self.work_id), spec)

        image = self.directory / "fit.png"
        image.write_bytes(png(b"\x12\x34\x56"))
        anchor = self.directory / "anchor.png"
        anchor.write_bytes(png(b"\x65\x43\x21"))
        packet_stub = {
            "take": self.current,
            "evidence_sha256": "a" * 64,
            "fit_sha256": plan["intent_fit"]["sha256"],
            "plan_sha256": "b" * 64,
            "shots": [self.shot],
            "adjustments": [],
            "anchors": {"character": {"name": "Lantern anchor", "description": "Warm paper lantern"}},
            "images": {
                "fit": {"path": str(image), "sha256": produce.sha256(image)},
                "character": {"path": str(anchor), "sha256": produce.sha256(anchor)},
            },
            "decisions": {},
            "director_reviews": [{"status": "pending", "key": "c" * 64}],
        }
        with patch.object(plan_fit, "user_review", return_value=packet_stub):
            data, _ = self.get_json(f"/api/works/{self.work_id}")
            pkt = data["art_review"]["packet"]
            self.assertIsNotNone(pkt)
            media = pkt["images"]["fit"]["url"]
            self.assertEqual(self.get(media)[0], png(b"\x12\x34\x56"))
            image.write_bytes(png(b"\xff\xff\xff"))
            self.get(media, expected=404)

    def test_page_and_scoped_images(self):
        data, headers = self.get_json(f"/api/works/{self.work_id}")
        self.assertEqual(data["spec"]["title"], "night lantern")
        self.assertEqual(data["spec"]["premise"], "Lantern at night")
        self.assertEqual(data["shots"][0]["description"], "Water at night")
        self.assertEqual(data["active_take"], self.current)
        self.assertEqual(data["compare_take"], self.previous)
        self.assertEqual(headers["Cache-Control"], "no-store")
        shot = data["shots"][0]
        self.assertIsNotNone(shot["current_still"])
        self.assertIsNotNone(shot["compare_still"])
        self.assertEqual(self.get(shot["compare_still"]["url"])[0], png(b"\x11\x22\x33"))
        self.assertEqual(self.get(shot["current_still"]["url"])[0], png(b"\xcc\xbb\xaa"))
        self.assertEqual(self.get(f"/media/work/{self.work_id}/image?path=reference.png")[0], png(b"\xff\x00\x00"))
        (work.renderer_work_dir(self.run) / "pilot" / "shot_0000.png").write_bytes(png(b"\x55\x55\x55"))
        self.get(shot["current_still"]["url"], expected=404)
        self.get(f"/api/works/{self.work_id}", expected=403, headers={"Host": "rebinding.invalid"})

    def test_traversal_and_non_images_are_rejected(self):
        (self.directory / "fake.png").write_bytes(b"not an image")
        self.get(f"/media/work/{self.work_id}/image?path=fake.png", expected=404)
        for take, relative in (
            ("", "../../outside.png"),
            ("", "..\\..\\outside.png"),
            ("", os.fspath(self.root / "outside.png")),
            ("", "work.json"),
            ("../take-001", "renderer-work/pilot/shot_0000.png"),
            (self.current, "../other.png"),
        ):
            with self.subTest(take=take, relative=relative):
                query = urlencode({"take": take, "path": relative})
                self.get(f"/media/work/{self.work_id}/image?" + query, expected=404)

    def test_page_lists_asset_states_and_compares_derived_mesh(self):
        root = self.root / "runs" / "works" / self.work_id / "mesh"
        original, processed = png(b"\x11\x22\x33"), png(b"\x44\x55\x66")
        for asset_id, data_bytes in (("hero-prop", original), ("hero-prop-clean", processed)):
            run = root / asset_id
            run.mkdir(parents=True)
            (run / "preview.png").write_bytes(data_bytes)
            receipt = {
                "schema": "clapperboard-mesh-receipt/1",
                "purpose": "ASSET_3D",
                "work": self.work_id,
                "id": asset_id,
                "state": "CANDIDATE",
                "preview_sha256": hashlib.sha256(data_bytes).hexdigest(),
            }
            if asset_id == "hero-prop-clean":
                receipt["source_id"] = "hero-prop"
            produce.write_json(run / "receipt.json", receipt)
        data, _ = self.get_json(f"/api/works/{self.work_id}")
        by_id = {a["id"]: a for a in data["assets"]}
        self.assertEqual(by_id["hero-prop-clean"]["source_id"], "hero-prop")
        self.assertEqual(self.get(by_id["hero-prop"]["preview_url"])[0], original)
        self.assertEqual(self.get(by_id["hero-prop-clean"]["preview_url"])[0], processed)
        self.get(by_id["hero-prop"]["preview_url"], expected=403, headers={"Sec-Fetch-Site": "cross-site"})
        self.get(by_id["hero-prop"]["preview_url"], expected=403, headers={"Origin": "https://other.invalid"})

        # The derived preview is only comparable while its source preview still verifies.
        (root / "hero-prop" / "preview.png").write_bytes(png(b"\xff\xff\xff"))
        self.get(by_id["hero-prop"]["preview_url"], expected=404)
        self.get(by_id["hero-prop-clean"]["preview_url"])

    def test_asset_preview_only_serves_catalogued_images_for_this_work(self):
        data = png(b"\x11\x22\x33")
        preview = self.root / "runs" / "candidate.png"
        preview.write_bytes(data)
        invalid = preview.with_name("invalid.png")
        invalid.write_bytes(b"<html>")
        records = [
            {"id": "hero-prop", "state": "CANDIDATE", "preview": preview,
             "preview_sha256": hashlib.sha256(data).hexdigest()},
            {"id": "pending", "state": "CANDIDATE", "preview": None, "preview_sha256": None},
            {"id": "invalid", "state": "CANDIDATE", "preview": invalid,
             "preview_sha256": hashlib.sha256(invalid.read_bytes()).hexdigest()},
        ]
        url = f"/media/work/{self.work_id}/asset?id=hero-prop"
        with patch.object(mesh, "assets", side_effect=lambda wid: records if wid == self.work_id else []):
            body, headers = self.get(url)
            self.assertEqual(body, data)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.get(url, expected=403, headers={"Host": "rebinding.invalid"})
            self.get(url, expected=403, headers={"Origin": "https://other.invalid"})
            self.get(url, expected=403, headers={"Sec-Fetch-Site": "cross-site"})
            self.get(url, expected=403, headers={"Sec-Fetch-Site": "same-site"})
            self.get(url + "&work=other", expected=404)
            self.get(f"/media/work/{self.work_id}/asset?id=pending", expected=404)
            self.get(f"/media/work/{self.work_id}/asset?id=missing", expected=404)
            self.get(f"/media/work/{self.work_id}/asset?id=invalid", expected=404)
            self.get(f"/media/work/{self.work_id}/asset?" + urlencode({"id": "../outside.png"}), expected=404)
            preview.write_bytes(png(b"\x55\x55\x55"))
            self.get(url, expected=404)

    def test_asset_payload_lists_states_and_only_links_available_previews(self):
        data = png(b"\x11\x22\x33")
        preview = self.root / "runs" / "assets" / "hero-prop.png"
        preview.parent.mkdir(parents=True, exist_ok=True)
        preview.write_bytes(data)
        records = [
            {"id": "hero-prop", "state": "CANDIDATE", "preview": preview,
             "preview_sha256": hashlib.sha256(data).hexdigest()},
            {"id": "set-dressing", "state": "DIRECTOR_ADOPTED", "preview": None, "preview_sha256": None},
            {"id": "costume", "state": "USER_ACCEPTED", "preview": None, "preview_sha256": None},
        ]
        with patch.object(mesh, "assets", side_effect=lambda wid: records if wid == self.work_id else []):
            payload, _ = self.get_json(f"/api/works/{self.work_id}")
            by_id = {asset["id"]: asset for asset in payload["assets"]}
            self.assertEqual(by_id["hero-prop"]["state_label"], "候選")
            self.assertEqual(by_id["set-dressing"]["state_label"], "導演已採納")
            self.assertEqual(by_id["costume"]["state_label"], "使用者已驗收")
            self.assertTrue(by_id["hero-prop"]["preview_url"].startswith(f"/media/work/{self.work_id}/asset?"))
            self.assertIsNone(by_id["set-dressing"]["preview_url"])
            self.assertIsNone(by_id["costume"]["preview_url"])
            self.assertEqual(self.get(by_id["hero-prop"]["preview_url"])[0], data)

    def test_review_actions_lock_scoped_annotation_and_assembly(self):
        before, _, _ = assemble.prepare_shots(self.work_id, self.current, None, None)
        self.assertEqual(before["shots"][0]["status"], "PENDING_REVIEW")
        token = self.server.token
        self.review("adopt", expected=403)
        self.review("adopt", expected=403, token=token, headers={"Origin": "https://other.invalid"})

        self.review("lock", token=token)
        self.review("adopt", expected=400, token=token)
        self.review("unlock", token=token)
        self.review("adopt", token=token)
        self.review("note", token=token, note="Paper detail", note_in="1", note_out="6", note_region="0.2,0.1,0.5,0.4")
        config = shot_review.configuration(self.run)
        self.assertIsNotNone(shot_review.accepted(self.run, config, self.work_id, self.current, self.shot))
        data, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertEqual(data["shots"][0]["events"][-1]["action"], "annotation")

    def test_review_requires_per_server_token_and_same_origin(self):
        token = self.server.token
        with studio.StudioServer(self.work_id, 0) as other:
            self.assertNotEqual(other.token, token)
            self.review("adopt", expected=403, token=other.token)
        self.review("adopt", expected=403)
        self.review("adopt", expected=403, token=token, headers={"Origin": "https://other.invalid"})
        self.assertFalse(shot_review.record_path(self.run, self.shot).exists())

    def test_locked_shot_rejects_stale_studio_adoption_and_revision(self):
        token = self.server.token
        self.review("lock", token=token)
        self.review("adopt", expected=400, token=token)
        self.review("note", expected=400, token=token, note="Stale form")
        self.assertIsNone(shot_review.accepted(
            self.run, shot_review.configuration(self.run), self.work_id, self.current, self.shot))
        self.review("unlock", token=token)
        self.review("adopt", token=token)

    def test_scoped_note_preserves_adoption_and_binds_to_take(self):
        token = self.server.token
        before, _ = self.review("adopt", token=token)
        self.review("note", expected=400, token=token, note="Outside cut", note_in="1", note_out="13")
        self.review("note", expected=400, token=token, note="Outside picture", note_in="1", note_out="6",
                    note_region=".8,.2,.4,.4")
        event, _ = self.review("note", token=token, note="Paper detail", note_in="1", note_out="6",
                               note_region=".2,.1,.5,.4")
        saved = event["saved"]
        self.assertEqual(saved["action"], "annotation")
        self.assertEqual(saved["scope"], {"in": 1, "out": 6, "region": [.2, .1, .5, .4]})
        self.assertEqual(saved["representative"], before["saved"]["representative"])
        accepted = shot_review.accepted(
            self.run, shot_review.configuration(self.run), self.work_id, self.current, self.shot)
        self.assertEqual(accepted["decision"]["at"], before["saved"]["at"])
        payload, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertEqual(payload["shots"][0]["events"][-1]["scope"], saved["scope"])

    def test_director_switch_and_delegation_require_token_and_keep_settings_versioned(self):
        token = self.server.token
        config = (self.run / "render_config.json").read_bytes()
        route = f"/api/works/{self.work_id}/director"
        self.post_json(route, {"provider": "codex", "take": self.current}, expected=403)
        self.post_json(route, {"provider": "codex", "take": self.current}, token=token)
        status = director_providers.status(self.work_id)
        self.assertNotIn("mode", status["director"])
        self.assertEqual(status["history"][0]["director"]["provider"], "antigravity")
        self.assertEqual((self.run / "render_config.json").read_bytes(), config)
        payload, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertNotIn("mode", payload["director"])
        self.assertEqual(payload["director"]["provider"], "codex")

        director_providers.use(self.work_id, "antigravity")
        delegate = f"/api/works/{self.work_id}/director/delegate"
        self.post_json(delegate, {"task": "formatting", "provider": "openai-compatible"}, expected=403)
        self.post_json(delegate, {"task": "vision", "provider": "openai-compatible"}, expected=400, token=token)
        before = director_providers.set_delegate(self.work_id, "formatting")["director"]
        self.post_json(delegate, {"task": "formatting", "provider": "openai-compatible"}, token=token)
        status = director_providers.status(self.work_id)
        self.assertEqual(status["task_providers"]["formatting"], "openai-compatible")
        self.assertEqual(status["history"][-1]["director"], before)
        self.post_json(delegate, {"task": "formatting", "provider": ""}, token=token)
        self.assertEqual(director_providers.status(self.work_id)["task_providers"]["formatting"], "antigravity")
        self.assertEqual((self.run / "render_config.json").read_bytes(), config)

    def test_local_director_consultation_uses_the_selected_take_still(self):
        token = self.server.token
        spec = work.manifest(self.work_id)
        spec["director"] = director_providers.initial(director_providers.BASALT)
        produce.write_json(work.manifest_path(self.work_id), spec)
        key = director_receipts.key(self.work_id, "vision", {"fixture": True})
        director_receipts.save(self.work_id, key, "vision", {"answer": "Red <lantern>"},
                               {"provenance": {"name": director_providers.BASALT}})
        form = {"task": "vision", "take": self.current, "still": self.shot, "prompt": "What is visible?"}
        route = f"/api/works/{self.work_id}/director/consult"
        self.post_json(route, form, expected=403)
        with patch.object(director_providers, "consult", return_value={"key": key}) as consult:
            result, _ = self.post_json(route, form, token=token)
            self.assertEqual(result["answer"], "Red <lantern>")
            _, frame = shot_review.evidence(self.run, shot_review.configuration(self.run), self.shot)
            self.assertEqual(consult.call_args.kwargs["images"], [frame])

    def test_mixed_cut_take_choice_uses_assembly_payload_and_only_reports_the_command(self):
        shot_review.review(self.work_id, self.previous, self.shot, "fixture reviewer", "adopt")
        query = urlencode({"take": self.current, f"shot.{self.shot}": self.previous})
        with (patch.object(assemble, "prepare_shots", wraps=assemble.prepare_shots) as prepare,
              patch.object(assemble, "deliver", side_effect=AssertionError("Studio must not assemble"))):
            payload, _ = self.get_json(f"/api/works/{self.work_id}?" + query)
        prepare.assert_called_once_with(
            self.work_id, self.current, None, None,
            shot_takes={self.shot: self.previous},
            duck=False, sound_run=None, subtitles=None, subtitle_soft=False, subtitle_burn=False,
        )
        assembly = payload["assembly"]
        self.assertEqual(assembly["selected_takes"], {self.shot: self.previous})
        self.assertIn(f"--shot-take {self.shot}={self.previous}", assembly["cli_command"])
        self.assertIsNone(assembly["error"])
        self.assertIsNotNone(assembly["shots"][0]["range"])

    def test_assembly_payload_uses_exclusive_integer_frame_bounds(self):
        payload, _ = self.get_json(f"/api/works/{self.work_id}")
        assembly = payload["assembly"]
        self.assertEqual(assembly["shots"][0]["range"], {"in": 0, "out": 12})
        self.assertEqual(assembly["total_frames"], 12)

    def test_assembly_payload_pins_storyboard_artwork_for_motion_graphic(self):
        spec = work.manifest(self.work_id)
        artwork = self.directory / "reference.png"
        spec["production"]["motion_artwork"] = {
            "source": artwork.name, "sha256": produce.sha256(artwork), "license": "test fixture",
        }
        produce.write_json(work.manifest_path(self.work_id), spec)
        cue = {"start": 2, "end": 10, "fade_frames": 2}
        storyboard = json.loads(self.storyboard.read_bytes()) | {"motion_graphic": cue}
        produce.write_json(self.storyboard, storyboard)
        self.take("graphic", png(b"\x11\x22\x33"), spec)
        payload, _ = self.get_json(f"/api/works/{self.work_id}?take=graphic")
        self.assertEqual(payload["assembly"]["motion_graphic"], cue | {"status": "CONFIGURED"})
        artwork.write_bytes(png(b"\x00\xff\x00"))
        payload, _ = self.get_json(f"/api/works/{self.work_id}?take=graphic")
        self.assertEqual(payload["assembly"]["motion_graphic"]["status"], "PENDING_SOURCE")
        self.assertFalse(payload["assembly"]["ready"])

    def test_invalid_take_and_unknown_page_offer_recovery(self):
        body, _ = self.get(f"/api/works/{self.work_id}?take=missing-take", expected=400)
        self.assertIn("take", json.loads(body)["error"])
        payload, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertEqual(payload["active_take"], self.current)
        for path in (f"/work/{self.work_id}/missing-stage", "/missing-page"):
            with self.subTest(path=path):
                body, headers = self.get(path, expected=404)
                self.assertIn("text/html", headers["Content-Type"])
                self.assertIn(self.server.token.encode(), body)
        body, _ = self.get("/api/unknown", expected=404)
        self.assertIn("error", json.loads(body))
        body, _ = self.get(f"/media/work/{self.work_id}/image?path=missing.png", expected=404)
        self.assertEqual(body, b"")

    def test_reloadable_work_stage_routes_serve_the_spa_shell(self):
        for stage in studio.SPA_WORK_STAGES:
            with self.subTest(stage=stage):
                body, headers = self.get(f"/work/{self.work_id}/{stage}", expected=200)
                self.assertIn("text/html", headers["Content-Type"])
                self.assertIn(self.server.token.encode(), body)
        self.get(f"/work/{self.work_id}/missing-stage", expected=404)

    def test_stage_actions_direct_pilot_render_and_deliver_mp4_e2e(self):
        # 1. Stage 01 Direct trigger
        with patch("clapperboard.director.direct", return_value={"ok": True}) as mock_direct:
            res, _ = self.post_json(f"/api/works/{self.work_id}/stage/direct", {"premise": "Updated", "allow_fallback": True}, expected=202, token=self.server.token)
            self.assertEqual(res["job"]["kind"], "direct")
            for _ in range(100):
                if (self.server.current_job(self.work_id) or {}).get("state") == "done":
                    break
                threading.Event().wait(0.01)
            mock_direct.assert_called_once()

        # 2. Stage 02 Pilot trigger
        with patch("clapperboard.work.pilot", return_value={"take": "take-003"}) as mock_pilot:
            self.post_json(f"/api/works/{self.work_id}/stage/pilot", {"take": "take-003"}, expected=202, token=self.server.token)
            for _ in range(100):
                if (self.server.current_job(self.work_id) or {}).get("state") == "done":
                    break
                threading.Event().wait(0.01)
            mock_pilot.assert_called_once_with(self.work_id, "take-003", assets_from=None)

        # 3. Stage 03 Render & Cancel
        with patch("clapperboard.work.render", return_value={"state": "RUNNING"}) as mock_render:
            self.post_json(f"/api/works/{self.work_id}/stage/render", {"take": self.current}, expected=202, token=self.server.token)
            for _ in range(100):
                if (self.server.current_job(self.work_id) or {}).get("state") == "done":
                    break
                threading.Event().wait(0.01)
            mock_render.assert_called_once_with(self.work_id, self.current, None, None)

        # 4. Stage 04 Assemble Deliver -> Real MP4 via FFmpeg (when available)
        if not produce.FFMPEG.is_file():
            self.skipTest("FFmpeg runtime missing for real MP4 delivery")
        self.review("adopt", token=self.server.token)
        config = shot_review.configuration(self.run)
        shot_cfg = config["plugins"]["renderer"]["shots"][0]
        output_dir = work.renderer_work_dir(self.run)
        frames_dir = output_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        cache_dir = output_dir / "cache" / shot_cfg["cache_key"]
        cache_dir.mkdir(parents=True, exist_ok=True)
        frame_bytes = png(b"\xcc\xbb\xaa")
        for i in range(12):
            fp = frames_dir / f"{i:04d}.png"
            fp.write_bytes(frame_bytes)
            frame_sha = produce.sha256(fp)
            cp = cache_dir / f"{i}.png"
            cp.write_bytes(frame_bytes)
            cp.with_suffix(".png.sha256").write_text(frame_sha, encoding="ascii")
        spec_cur = work.manifest(self.work_id)
        cover = work.cover_name(spec_cur)
        (output_dir / "review").mkdir(parents=True, exist_ok=True)
        (output_dir / "review" / "film.jpg").write_bytes(b"\xff\xd8\xff\xe0review")
        (output_dir / "delivery").mkdir(parents=True, exist_ok=True)
        (output_dir / "delivery" / cover).write_bytes(b"\xff\xd8\xff\xe0cover")
        produce.write_json(self.run / "render.result.json", {"exit_code": 0})
        produce.write_json(self.run / "render.launch.json", {
            "pid": 999999,
            "started_epoch": 1.0,
            "input_digest": produce.digest(config),
            "result": "render.result.json",
        })

        preview, _ = self.post_json(f"/api/works/{self.work_id}/assemble/preview", {"take": self.current}, expected=200, token=self.server.token)
        self.assertTrue(preview["ready"], preview)
        self.post_json(f"/api/works/{self.work_id}/assemble/deliver", {"take": self.current}, expected=202, token=self.server.token)
        for _ in range(300):
            job = self.server.current_job(self.work_id)
            if job and job["state"] in ("done", "error"):
                break
            threading.Event().wait(0.05)
        job = self.server.current_job(self.work_id)
        self.assertEqual(job["state"], "done", job.get("error"))
        self.assertIsNotNone(job["receipt_id"])
        delivery_detail, _ = self.get_json(f"/api/deliveries/{job['receipt_id']}")
        self.assertTrue(delivery_detail["technical_qc"]["pass"])
        self.assertTrue(delivery_detail["outputs"]["video"]["available"])
        self.assertTrue(delivery_detail["outputs"]["cover"]["available"])
        mp4_head, mp4_hdrs = self.get(delivery_detail["video_url"], expected=206, headers={"Range": "bytes=0-15"})
        self.assertEqual(mp4_hdrs["Content-Type"], "video/mp4")
        self.assertIn(b"ftyp", mp4_head)

    def test_stage_jobs_use_existing_workers_and_return_continuation_evidence(self):
        import inspect

        token = self.server.token
        route = f"/api/works/{self.work_id}/stage"

        def run_job(path, payload):
            _, _ = self.post_json(path, payload, expected=202, token=token)
            for _ in range(200):
                job = self.server.current_job(self.work_id)
                if job and job["state"] in ("done", "error"):
                    break
                threading.Event().wait(0.01)
            job = self.server.current_job(self.work_id)
            self.assertEqual(job["state"], "done", job.get("error"))
            return job

        with patch("clapperboard.director.direct", return_value={"status": "OK", "mode": "model"}) as direct:
            job = run_job(route + "/direct", {"premise": "Updated", "allow_fallback": False})
            direct.assert_called_once_with(
                self.work_id, timeout=180, shot=None, note="", premise="Updated", allow_fallback=False,
            )
            self.assertEqual(job["result"], {"status": "OK", "mode": "model"})

        with patch("clapperboard.work.pilot", return_value={
            "run": "fixture-run", "stills": 1, "resources": {"gpu_seconds": 0},
        }) as pilot:
            job = run_job(route + "/pilot", {"take": self.current})
            pilot.assert_called_once_with(self.work_id, self.current, assets_from=None)
            self.assertEqual(job["result"]["resources"], {"gpu_seconds": 0})

        launch = {"pid": 123, "log": str(self.run / "render-console.log"), "result": "render.result-fixture.json"}
        with patch("clapperboard.work.render", return_value=launch) as render:
            job = run_job(route + "/render", {"take": self.current})
            render.assert_called_once_with(self.work_id, self.current, None, None)
            self.assertEqual(job["result"], launch)
            self.assertIn("render-console.log", job["result"]["log"])

        cancelled = {"pid": 123, "stopped": True,
                     "resume": f"python -m clapperboard render {self.work_id} --take {self.current}"}
        with patch("clapperboard.work.cancel", return_value=cancelled) as cancel:
            result, _ = self.post_json(route + "/cancel", {"take": self.current}, token=token)
            cancel.assert_called_once_with(self.work_id, self.current)
            self.assertTrue(result["stopped"])
            self.assertIn("resume", result)

        # The Studio still delegates to the workers that own the GPU arbitration.
        self.assertIn("gpu_lease", inspect.getsource(work.pilot))
        self.assertIn("gpu=", inspect.getsource(work.render))

    def test_production_start_persists_progress_and_resume_evidence(self):
        token = self.server.token
        started, finished = threading.Event(), threading.Event()

        def fake_produce(work_id, take, stage, update, *, music=None):
            update("render", frames=[2, 4], queued=True)
            started.set()
            if not finished.wait(5):
                raise ValueError("test timed out")
            path = work.local_manifest(work_id).with_name("receipt.json")
            produce.write_json(path, {"user_acceptance": "PENDING"})
            return {"receipt": str(path)}

        route = f"/api/works/{self.work_id}/production/start"
        with patch.object(studio, "produce_work", side_effect=fake_produce) as start:
            response, _ = self.post_json(route, {"take": self.current}, token=token, expected=202)
            self.assertTrue(started.wait(5))
            progress = json.loads(
                work.local_manifest(self.work_id).with_name("studio-production.json").read_bytes()
            )
            self.assertEqual(
                (progress["take"], progress["stage"], progress["frames"], progress["queued"]),
                (self.current, "render", [2, 4], True),
            )
            self.assertEqual(start.call_args.args[:2], (self.work_id, self.current))
            self.assertEqual(response["job"]["take"], self.current)
            finished.set()
            for _ in range(200):
                if studio.production_state(self.work_id)["state"] == "done":
                    break
                threading.Event().wait(0.01)
            self.assertEqual(studio.production_state(self.work_id)["state"], "done")
            self.assertIsNotNone(studio.production_state(self.work_id)["receipt_id"])

    def test_allow_fallback_is_explicit_in_job_result_and_work_payload(self):
        token = self.server.token
        fallback = {
            "status": "FALLBACK",
            "mode": "template",
            "fallback": {"endpoint": "http://127.0.0.1:9", "error": "backend down"},
        }
        with patch("clapperboard.director.direct", return_value=fallback) as direct:
            self.post_json(f"/api/works/{self.work_id}/stage/direct",
                           {"premise": "Updated", "allow_fallback": True},
                           expected=202, token=token)
            for _ in range(200):
                job = self.server.current_job(self.work_id)
                if job and job["state"] in ("done", "error"):
                    break
                threading.Event().wait(0.01)
            direct.assert_called_once_with(
                self.work_id, timeout=180, shot=None, note="", premise="Updated", allow_fallback=True,
            )
            job = self.server.current_job(self.work_id)
            self.assertEqual(job["state"], "done", job.get("error"))
            self.assertEqual(job["result"]["status"], "FALLBACK")
            self.assertEqual(job["result"]["fallback"]["error"], "backend down")

        bundle = self.directory / "scene-builds" / "fallback-bundle"
        bundle.mkdir(parents=True)
        report = bundle / "director.json"
        produce.write_json(report, fallback | {"work": self.work_id})
        spec = work.manifest(self.work_id)
        spec["director_provenance"] = {
            "result": "FALLBACK",
            "provider": {"name": director_providers.BASALT},
            "receipt": {"path": str(report), "sha256": produce.sha256(report)},
        }
        produce.write_json(work.manifest_path(self.work_id), spec)
        payload, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertEqual(payload["director"]["result"], "FALLBACK")
        self.assertEqual(payload["director"]["fallback"]["error"], "backend down")
        self.assertEqual(payload["director"]["receipt"]["sha256"], produce.sha256(report))

        produce.write_json(report, {"status": "OK"})
        payload, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertIsNone(payload["director"]["fallback"])

    def test_subtitle_and_audio_measure_endpoints(self):
        data, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertFalse(data["subtitles"]["detected"])
        (self.directory / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:00,040\nLantern <glow>\n", encoding="utf-8")
        data, _ = self.get_json(f"/api/works/{self.work_id}")
        self.assertTrue(data["subtitles"]["detected"])
        self.assertEqual(data["subtitles"]["cues"][0]["text"], "Lantern <glow>")

        if not produce.FFMPEG.is_file():
            self.skipTest("FFmpeg runtime missing")
        preview = self.directory / "preview.wav"
        subprocess.run([str(produce.FFMPEG), "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2", str(preview)], check=True, capture_output=True)
        produce.write_json(self.directory / "cut.json", {
            "schema": "clapperboard-cut/1",
            "fps": 24,
            "clips": [{"source": {"take": "unused-picture"}, "range": {"in": 0, "out": 48}}],
            "audio_tracks": [{"role": "music", "path": "preview.wav", "sha256": produce.sha256(preview)}],
        })
        measured, _ = self.post_json(
            f"/api/works/{self.work_id}/audio/measure",
            {"audio": "work/cut", "lufs_min": -30, "lufs_max": -20},
            expected=200,
            token=self.server.token,
        )
        self.assertEqual(measured["report"]["basis"], "cut_mix_before_encoding")
        chunk, hdrs = self.get(measured["preview_url"], expected=206, headers={"Range": "bytes=0-11"})
        self.assertEqual(chunk, preview.read_bytes()[:12])
        self.assertEqual(hdrs["Content-Type"], "audio/wav")
        self.get(measured["preview_url"], expected=416, headers={"Range": "bytes=99999999-"})

    def test_studio_art_only_serves_receipted_fixed_filenames(self):
        name = "studio-mark.png"
        route = f"/studio-art/{name}"
        data = png(b"\x11\x22\x33")
        fixture = self.root / name
        fixture.write_bytes(data)
        with patch.dict(os.environ, {"CLAPPERBOARD_STUDIO_ART_DIR": ""}):
            self.get(route, expected=404)
        with (
            patch.dict(os.environ, {"CLAPPERBOARD_STUDIO_ART_DIR": str(self.root)}),
            patch.dict(studio.STUDIO_ART, {name: hashlib.sha256(data).hexdigest()}),
        ):
            body, headers = self.get(route)
            self.assertEqual(body, data)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.get("/studio-art/missing.png", expected=404)
            self.get("/studio-art/../studio.py", expected=404)
            fixture.write_bytes(png(b"\x33\x22\x11"))
            self.get(route, expected=404)


if __name__ == "__main__":
    unittest.main()
