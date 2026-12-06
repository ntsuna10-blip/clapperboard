import hashlib
from html import unescape
import json
import os
import re
import struct
import subprocess
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from unittest.mock import Mock, patch

import clapperboard

from clapperboard import art_direction, assemble, diagnose, director_receipts, image_first, pilot_visibility, plan_fit, produce, scene_plan, shot_review, storyboard_renderer, strata_runtime, studio, theater, visual, work


def png(color: bytes) -> bytes:
    def chunk(kind, content):
        return (struct.pack(">I", len(content)) + kind + content
                + struct.pack(">I", zlib.crc32(kind + content)))

    corners = (b"\0" + color * 2) * 2
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(corners)) + chunk(b"IEND", b""))


class TestStudioHome(unittest.TestCase):
    def test_shortcut_argv_starts_home_without_work(self):
        from clapperboard.__main__ import main

        with (patch.object(studio, "StudioServer") as constructor,
              patch("clapperboard.cli_output.ready") as ready,
              patch.object(studio.sys.stdout, "isatty", return_value=True),
              patch.object(studio.webbrowser, "open") as browser):
            server = constructor.return_value.__enter__.return_value
            server.server_port = 8090
            self.assertEqual(main(["studio"]), 0)
        constructor.assert_called_once_with(None, 8090)
        server.serve_forever.assert_called_once_with()
        ready.assert_called_once_with("http://127.0.0.1:8090/")
        browser.assert_called_once_with("http://127.0.0.1:8090/")

    def test_installer_shortcut_opens_the_browser_with_token(self):
        with (patch.object(studio, "StudioServer") as constructor,
              patch("clapperboard.cli_output.ready"), patch.object(studio.webbrowser, "open", return_value=True) as browser):
            server = constructor.return_value.__enter__.return_value
            server.server_port = 32109
            server.token = "fixture-token"
            self.assertEqual(studio.main(["--open", "--port", "0"]), 0)
        constructor.assert_called_once_with(None, 0)
        browser.assert_called_once_with("http://127.0.0.1:32109/?token=fixture-token")
        self.assertTrue(server.browser_bound)

    def test_empty_home_has_a_new_work_form_and_models_link(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)):
            page = studio.home_page()
        self.assertIn('action="/production" method="post"', page)
        self.assertIn('name="premise"', page)
        self.assertIn('href="/dependencies"', page)

    def test_first_start_and_new_work_over_http(self):
        from clapperboard import dependencies

        pin = {"path": "weights/fixture.bin", "size": 1073741824, "license": "MIT",
               "license_url": "https://example.invalid/LICENSE"}
        model = {"id": "fixture-model", "status": "BLOCKED", "missing": {"model": pin["path"]},
                 "setup_downloads": [pin], "blockers": [{"code": "runtime_missing"}]}
        setup = {"comfyui": {"available": False, "found": [{"usable": True, "comfyui": "C:/ComfyUI",
                                                           "python": "C:/ComfyUI/python.exe"}]},
                 "models_root": "C:/models", "model_folder_choices": ["C:/ComfyUI/models"],
                 "capabilities": {"director_llm": model}}
        started, finished = threading.Event(), threading.Event()

        def fake_produce(work_id, take, stage, update, *, music=None):
            update("render", frames=[2, 4])
            started.set()
            if not finished.wait(5):
                raise ValueError("test timed out")
            path = work.local_manifest(work_id).with_name("receipt.json")
            produce.write_json(path, {"user_acceptance": "PENDING"})
            return {"receipt": str(path)}

        with (tempfile.TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)),
              patch.object(dependencies, "status", return_value=setup),
              patch.object(studio, "produce_work", side_effect=fake_produce) as create,
              studio.StudioServer(None, 0) as server):
            runner = threading.Thread(target=server.serve_forever, daemon=True)
            runner.start()
            client = build_opener(ProxyHandler({}))
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with client.open(base + "/?token=" + server.token, timeout=5) as response:
                    page = response.read().decode()
                for text in ("首次啟動", "使用既有 ComfyUI", "設定模型資料夾", "1.00 GiB", "MIT", "下載缺少的權重"):
                    self.assertIn(text, page)
                self.assertIn('value="C:/ComfyUI/models"', page)
                form = {"action": "new", "title": "月球來信", "premise": "一封來自月球的信。",
                        "size": "360x640", "duration": "2"}
                with self.assertRaises(HTTPError) as denied:
                    client.open(Request(base + "/production", data=urlencode(form).encode()), timeout=5)
                self.assertEqual(denied.exception.code, 403)
                denied.exception.close()
                with client.open(Request(base + "/production", data=urlencode(form | {"token": server.token}).encode()),
                                 timeout=5) as response:
                    self.assertEqual(response.url, base + "/works")
                self.assertTrue(started.wait(5))
                created, = (Path(folder) / "runs/works").iterdir()
                spec = work.manifest(created.name)
                self.assertEqual((spec["title"], spec["premise"], spec["locked"]["height"]), (form["title"], form["premise"], 640))
                self.assertEqual(create.call_args.args[:3], (created.name, studio.PRODUCTION_TAKE, "direct"))
                with client.open(base + "/works", timeout=5) as response:
                    self.assertIn("2 / 4 幀", response.read().decode())
                finished.set()
                for _ in range(100):
                    if studio.production_state(created.name)["state"] == "done":
                        break
                    threading.Event().wait(.01)
                with client.open(base + "/works", timeout=5) as response:
                    result = response.read().decode()
                for text in ("待使用者驗收", "審閱", "開啟成片資料夾", "/delivery?"):
                    self.assertIn(text, result)
            finally:
                finished.set()
                server.shutdown()
                runner.join(3)

    def test_home_resumes_cli_take_and_preserves_explicit_audio_selection(self):
        from clapperboard import dependencies

        with (tempfile.TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)),
              patch.object(dependencies, "status", return_value={}), studio.StudioServer(None, 0) as server):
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
                with client.open(base + "/?token=" + server.token, timeout=5) as response:
                    page = response.read().decode()
                self.assertIn("take-004 · 審查試拍", page)
                self.assertIn("audio/foley-master.wav", page)
                self.assertFalse(progress.exists())
                form = {"action": "resume", "work": "existing-film", "take": take, "token": server.token}
                with patch.object(studio, "produce_work", side_effect=prepare) as produce_film:
                    with self.assertRaises(HTTPError) as denied:
                        client.open(Request(base + "/production", data=urlencode(form | {"music": "../other.wav"}).encode()), timeout=5)
                    self.assertEqual(denied.exception.code, 400)
                    denied.exception.close()
                    produce_film.assert_not_called()
                    request = Request(base + "/production", data=urlencode(form | {"music": "audio/foley-master.wav"}).encode())
                    with client.open(request, timeout=5) as response:
                        self.assertEqual(response.url, base + "/works")
                    self.assertTrue(calls.wait(5))
                    self.assertEqual(produce_film.call_args.args[:3], ("existing-film", take, "review"))
                    self.assertEqual(produce_film.call_args.kwargs, {"music": "audio/foley-master.wav"})
                    for _ in range(100):
                        state = studio.production_state("existing-film")
                        if state["state"] == "error":
                            break
                        threading.Event().wait(.01)
                    self.assertEqual((state["take"], state["music"], state["state"]),
                                     (take, "audio/foley-master.wav", "error"))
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
            info = {"comfyui": {"available": True, "found": []}, "models_root": str(exe.parent),
                    "capabilities": capabilities}
            with (patch.object(tool_paths, "blender_path", return_value=exe),
                  patch("clapperboard.produce.FFMPEG", exe), patch("clapperboard.produce.FFPROBE", exe)):
                self.assertNotIn('id="first-start" open', studio.setup_panel("token", info))
                self.assertIn("可開始製片", studio.setup_panel("token", info))
                video_missing = info | {"capabilities": capabilities | {"video_i2v": {"status": "BLOCKED"}}}
                self.assertIn('id="first-start" open', studio.setup_panel("token", video_missing))
        options = dependencies._basalt_slots()["model"]
        row = {"ready": False, "missing": {"model": options["path"]}, "model_pins": {"model": [options]},
               "cost": {"paid": False}, "license": {"commercial_gate": False}, "blockers": []}
        self.assertEqual(dependencies.setup_downloads(row), [options])
        self.assertIn("42.26 GiB", studio.setup_download_form("token", "director_llm", {
            "id": "basalt-qwen4-35b", "setup_downloads": [options]}))

    def test_production_resume_waits_for_existing_gpu_queue_and_delivers(self):
        queued = {"state": "QUEUED", "pid": 12, "progress": {"frames": [0, 48]}}
        running = {"state": "RUNNING", "pid": 12, "progress": {"frames": [25, 48]}}
        done = {"state": "REVIEW_REQUIRED", "pid": None}
        with (patch.object(work, "status", side_effect=[queued, queued, running, done]),
              patch.object(work, "render") as render, patch.object(produce.time, "sleep"),
              patch.object(image_first, "review_production", return_value=None),
              patch.object(assemble, "prepare_shots", return_value=({"ready": True}, {"cut": 1}, {"pins": 2})) as prepare,
              patch.object(assemble, "deliver", return_value={"receipt": "fixture"}) as deliver):
            update = Mock()
            self.assertEqual(produce.produce_work("film", "studio-001", "render", update,
                                                  music="audio/foley.wav"), {"receipt": "fixture"})
        render.assert_not_called()
        update.assert_any_call("render", frames=[0, 48], queued=True)
        self.assertEqual(update.call_args.args, ("deliver",))
        prepare.assert_called_once_with("film", "studio-001", "audio/foley.wav", None)
        deliver.assert_called_once_with("film", {"cut": 1}, {"pins": 2})

    def test_missing_analysis_reports_exact_native_pilot_prerequisite(self):
        with (patch.object(work, "manifest", return_value={}), patch.object(work, "run_dir"),
              patch.object(work, "renderer_config", return_value={"plugins": {"renderer": {}}}),
              patch.object(image_first, "prepare_production", return_value=False),
              patch.object(pilot_visibility, "required", return_value=True),
              patch.object(diagnose, "probe_image_analysis", return_value={"available": False}),
              patch.object(pilot_visibility, "review") as review,
              patch.object(work, "render") as render):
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
            with (patch.object(image_first, "prepare_production", return_value=True) as prepared,
                  patch.object(image_first, "review_production", return_value={"opening": key}) as review,
                  patch.object(work, "pilot") as pilot, patch.object(pilot_visibility, "review") as native_review,
                  patch.object(work, "status", side_effect=[{"state": "PILOT_READY"}, {"state": "REVIEW_REQUIRED"}]),
                  patch.object(work, "render") as render,
                  patch.object(assemble, "prepare_shots", return_value=({"ready": True}, {}, {})),
                  patch.object(assemble, "deliver") as deliver):
                produce.produce_work("film", "studio-001", "pilot", Mock())
            prepared.assert_called_once_with("film", "studio-001")
            pilot.assert_not_called()
            native_review.assert_not_called()
            render.assert_called_once_with("film", "studio-001")
            review.assert_called_once_with("film", "studio-001")
            deliver.assert_called_once_with("film", {"director": {"motion_reviews": {"opening": {
                "key": key, "sha256": checksum}}}}, {path: checksum})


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
        produce.write_json(self.storyboard, {"shots": [{"id": self.shot, "description": "Water at night",
                                                        "marker": self.shot, "start_frame": 0, "end_frame": 11}]})
        (self.directory / "scene.blend").write_bytes(b"fixture")
        (self.directory / "reference.png").write_bytes(png(b"\xff\x00\x00"))
        (self.root / "outside.png").write_bytes(png(b"\x00\xff\x00"))
        spec = work.manifest(self.work_id)
        spec["production"] = {"renderer": "blender-storyboard", "scene": "scene.blend"}
        produce.write_json(work.manifest_path(self.work_id), spec)
        direction = {
            "theme": "Lantern", "visual_language": "Procedural", "camera_style": "Still",
            "lighting_motivation": "Lantern", "color_script": {"look": "AgX - Punchy", "exposure_ev": 0, "palette_hex": ["#ABCDEF"]},
            "emotional_arc": [{"frame": 0, "emotion": "Quiet"}], "locks": {},
            "procedural_formal": True,
        }
        art_direction.adopt(self.work_id, direction, "fixture", "fixture")
        spec = work.manifest(self.work_id)
        self.take(self.previous, png(b"\x11\x22\x33"), spec)
        self.run = self.take(self.current, png(b"\xcc\xbb\xaa"), spec)
        self.server = studio.StudioServer(self.work_id, 0)
        self.addCleanup(self.server.server_close)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def stop(self):
        self.server.shutdown()
        self.worker.join(timeout=3)

    def take(self, name, still, spec):
        run = work.run_dir(self.work_id, name)
        identity = {"name": "blender-storyboard", "module_sha256": "fixture-module"}
        config = storyboard_renderer.configuration(spec, self.directory, self.version["path"], identity)
        shot = config["plugins"]["renderer"]["shots"][0]
        shot["plan_sha256"] = "fixture-plan"
        work.initialize_external(run, spec, config)
        rendered = work.renderer_work_dir(run)
        cache = rendered / "cache" / shot["cache_key"] / "5.png"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(still)
        cache.with_suffix(".png.sha256").write_text(produce.sha256(cache), encoding="ascii")
        (rendered / "pilot" / "shot_0000.png").write_bytes(still)
        return run

    def get(self, path, expected=200, headers=None):
        return self.request(path, expected, headers=headers)

    def test_home_links_each_work_to_its_own_review_and_preserves_token(self):
        work.new("second-film", "Second film", "0.5", "64x48", 24, local=True)
        (self.root / "runs/works" / self.work_id).mkdir(parents=True, exist_ok=True)
        (self.root / "runs/works/orphan").mkdir()
        with studio.StudioServer(None, 0) as home:
            worker = threading.Thread(target=home.serve_forever, daemon=True)
            worker.start()
            original = self.base
            self.base = f"http://127.0.0.1:{home.server_port}"
            try:
                page, _ = self.get("/")
                self.assertIn(b'href="/work/night-lantern/"', page)
                self.assertIn(b'href="/work/second-film/"', page)
                self.assertIn(b'href="/dependencies"', page)
                self.assertNotIn(b"orphan", page)
                with patch.object(studio, "dependencies_page", return_value="engines") as dependencies:
                    self.assertEqual(self.get("/dependencies")[0], b"engines")
                    dependencies.assert_called_once_with(home.token)
                page, _ = self.get("/work/night-lantern/")
                self.assertIn(b'action="/work/night-lantern/review"', page)
                self.assertIn(b'src="/work/night-lantern/image?', page)
                scoped_images = re.findall(rb'src="(/work/night-lantern/image\?[^\"]+)"', page)
                self.assertTrue(scoped_images)
                self.assertTrue(self.get(unescape(scoped_images[0].decode()))[0].startswith(b"\x89PNG"))
                self.assertIn(b"second film", self.get("/work/second-film/")[0])
                self.get("/work/orphan/", expected=404)
                form = {"take": self.current, "shot": self.shot, "action": "note", "note": "Scope stays on this work",
                        "reviewer": "Fixture reviewer"}
                path = "/work/night-lantern/review"
                self.request(path, 403, data=urlencode(form).encode())
                body, _ = self.request(path, 200, data=urlencode(form | {"token": home.token}).encode())
                self.assertIn(b"Scope stays on this work", body)
                self.assertNotIn(b"Scope stays on this work", self.get("/work/second-film/")[0])
            finally:
                self.base = original
                home.shutdown()
                worker.join(timeout=3)

    def test_qwen4_panel_reports_pending_storyboard_stage(self):
        from clapperboard import director_providers

        spec = work.manifest(self.work_id)
        spec["director"] = director_providers.initial()
        produce.write_json(work.manifest_path(self.work_id), spec)
        key = director_receipts.key(self.work_id, "direct", {"attempt": 1})
        director_receipts.pending(self.work_id, key, "direct", [], "invalid_response", context={
            "provider": {"name": director_providers.BASALT},
            "stage": "camera_2", "failure": "invalid coverage <45%",
        })

        with patch.object(strata_runtime, "selected_provider", return_value=director_providers.BASALT):
            page = studio.page(self.work_id, {}, "fixture-token")
        self.assertIn("分鏡待續", page)
        self.assertIn("camera_2", page)
        self.assertIn("invalid coverage &lt;45%", page)
        self.assertIn(key[:12], page)

    def request(self, path, expected, *, data=None, headers=None):
        request = Request(self.base + path, data=data, headers=headers or {})
        try:
            response = self.opener.open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected)
            return response.read(), response.headers

    def test_delivery_playback_and_user_acceptance_preserve_receipt_and_media(self):
        from clapperboard import delivery

        folder = self.root / "runs" / "works" / self.work_id / "take-010" / "delivery"
        folder.mkdir(parents=True)
        film, cover, receipt = (folder / name for name in ("film.mp4", "cover.png", "receipt.json"))
        film.write_bytes(b"fixture-video")
        cover.write_bytes(png(b"\xff\x00\x10"))
        outputs = {kind: {"path": str(path), "sha256": produce.sha256(path)}
                   for kind, path in (("video", film), ("cover", cover))}
        produce.write_json(receipt, {"schema": "clapperboard-receipt/1",
                                    "work": self.work_id, "job_id": "fixture-delivery",
                                    "created_at": "2026-12-05T00:00:00Z", "outputs": outputs,
                                    "technical_qc": {"pass": True}, "user_acceptance": "PENDING"})
        initial = {path: produce.sha256(path) for path in (receipt, film, cover)}
        key = initial[receipt]
        body, _ = self.get("/delivery?" + urlencode({"id": key}))
        self.assertIn(b"<video", body)
        self.assertIn(b"PENDING", body)
        self.assertIn(key.encode(), body)
        route = "/delivery/media?" + urlencode({"id": key, "kind": "video"})
        content, headers = self.get(route, 206, headers={"Range": "bytes=0-6"})
        self.assertEqual(content, b"fixture")
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(headers["Content-Range"], "bytes 0-6/13")
        form = {"id": key, "decision": "ACCEPT", "reviewer": "Fixture viewer", "note": "Fine"}
        self.request("/delivery", 403, data=urlencode(form).encode())
        form["token"] = self.server.token
        self.request("/delivery", 403, data=urlencode(form).encode(), headers={"Origin": "https://example.com"})
        self.request("/delivery", 200, data=urlencode(form).encode())
        result = delivery.find(key)
        self.assertEqual(result["acceptance"]["status"], "ACCEPTED")
        self.assertEqual(result["acceptance"]["actor"], "USER")
        self.request("/delivery", 200, data=urlencode(form | {"decision": "REJECT", "note": "<redo>"}).encode())
        result = delivery.find(key)
        self.assertEqual([row["status"] for row in result["history"]], ["ACCEPTED", "REJECTED"])
        page, _ = self.get("/delivery?" + urlencode({"id": key}))
        self.assertIn(b"&lt;redo&gt;", page)
        image, headers = self.get("/delivery/media?" + urlencode({"id": key, "kind": "cover"}))
        self.assertEqual(image, cover.read_bytes())
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual({path: produce.sha256(path) for path in initial}, initial)
        film.write_bytes(b"changed")
        page, _ = self.get("/delivery?" + urlencode({"id": key}))
        self.assertIn(b"CORRUPT", page)
        self.assertIn(produce.sha256(film).encode(), page)
        self.assertNotIn(b"<video", page)
        self.get(route, expected=404)
        self.request("/delivery", 400, data=urlencode(form | {"decision": "REJECT"}).encode())

    def test_delivery_audio_sidecar_requires_the_current_video_pin(self):
        from contextlib import redirect_stdout
        from io import StringIO

        from clapperboard import delivery

        folder = self.root / "runs" / "works" / self.work_id / "take-010" / "delivery"
        folder.mkdir(parents=True)
        film, cover, receipt, sidecar = (folder / name for name in
                                        ("film.mp4", "cover.png", "receipt.json", "audio-check.json"))
        cover.write_bytes(png(b"\xff\x00\x10"))

        def publish(contents):
            film.write_bytes(contents)
            outputs = {kind: {"path": str(path), "sha256": produce.sha256(path)}
                       for kind, path in (("video", film), ("cover", cover))}
            produce.write_json(receipt, {"schema": "clapperboard-receipt/1", "work": self.work_id,
                                        "job_id": "fixture-delivery", "created_at": "2026-12-05T00:00:00Z",
                                        "outputs": outputs, "technical_qc": {"pass": True}})
            return produce.sha256(receipt)

        def displayed(key, **options):
            return self.get("/delivery?" + urlencode({"id": key} | options))[0]

        def shown(key, *options):
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(delivery.main(["show", key, *options]), 0)
            return json.loads(output.getvalue())

        key = publish(b"original video")
        metrics = {"integrated_lufs": -23.69, "true_peak_dbtp": -15.48, "warnings": []}
        report = metrics | {"schema": "clapperboard-audio-check/1", "basis": "decoded_delivery",
                            "source": str(film)}
        produce.write_json(sidecar, report)
        legacy_bytes = sidecar.read_bytes()
        measured = report | {"integrated_lufs": -43.71, "source_sha256": produce.sha256(film)}
        with patch.object(delivery, "measure", return_value=measured) as remeasure:
            raw = delivery.find(key)
            self.assertEqual(raw["audio_check_status"], "UNVERIFIED")
            self.assertIsNone(raw["audio_check"])
            remeasure.assert_not_called()
            result = shown(key)
            self.assertEqual(result["audio_check_status"], "MEASURED")
            self.assertEqual(result["audio_check"]["integrated_lufs"], -43.71)
            page = displayed(key)
            self.assertIn(b"-43.71 LUFS", page)
            self.assertNotIn(b"-23.69 LUFS", page)
            self.assertEqual(remeasure.call_count, 2)
        self.assertEqual(sidecar.read_bytes(), legacy_bytes)
        with patch.object(delivery, "measure", side_effect=produce.ProduceError("No audio fixture")):
            result = shown(key)
            self.assertEqual(result["audio_check_status"], "UNVERIFIED")
            self.assertIn("No audio fixture", result["audio_check_error"])
            self.assertIn(b"<video", displayed(key))

        produce.write_json(sidecar, report | {"source_sha256": produce.sha256(film)})
        self.assertEqual(delivery.find(key)["audio_check"], metrics)
        self.assertIn(b"-23.69 LUFS", displayed(key))
        pinned_sidecar = sidecar.read_bytes()
        film.write_bytes(b"video corrupt under old receipt")
        self.assertIsNone(delivery.find(key)["audio_check"])

        key = publish(b"new mix at the same path")
        with patch.object(delivery, "measure", return_value=measured) as remeasure:
            result = shown(key)
            self.assertEqual(result["audio_check_status"], "STALE")
            self.assertIsNone(result["audio_check"])
            page = displayed(key)
            self.assertIn(b"STALE", page)
            self.assertNotIn(b"-23.69 LUFS", page)
            self.assertIn(b"measure=1", page)
            remeasure.assert_not_called()
            self.assertEqual(shown(key, "--measure")["audio_check_status"], "MEASURED")
            self.assertIn(b"-43.71 LUFS", displayed(key, measure="1"))
        self.assertEqual(sidecar.read_bytes(), pinned_sidecar)

    def test_theater_get_uses_current_index_without_writes(self):
        original = work.manifest_path(self.work_id).read_bytes()
        home, _ = self.get("/")
        self.assertIn(b'href="/theater"', home)
        body, _ = self.get("/theater")
        for label in ("故事時間", "剪輯時間", "製片時間", "導演決策", "使用者鎖定"):
            self.assertIn(label.encode(), body)
        self.assertIn(theater.snapshot(self.work_id)["sha256"].encode(), body)
        self.assertIn(b"shot%3Anight-lantern%2Fwide", body)
        self.request("/theater", 400, data=urlencode({"token": self.server.token}).encode())
        self.assertEqual(work.manifest_path(self.work_id).read_bytes(), original)

    def test_dependencies_page_requires_token_and_consent(self):
        from clapperboard import dependencies, tela

        home, _ = self.get("/")
        self.assertIn(b'href="/dependencies"', home)
        body, _ = self.get("/dependencies")
        for label in ("ComfyUI", "Tela", "手動指定", "模型"):
            self.assertIn(label.encode(), body)
        self.request("/dependencies", 403, data=urlencode({"token": "bad", "action": "install", "consent": "yes"}).encode())
        with patch.object(dependencies, "start") as start:
            self.request("/dependencies", 400, data=urlencode({"token": self.server.token, "action": "install"}).encode())
            start.assert_not_called()
            self.request("/dependencies", 200,
                         data=urlencode({"token": self.server.token, "action": "install", "consent": "yes"}).encode())
            start.assert_called_once_with(dependencies.install_comfyui)
        missing = {"installed": False, "version": "v0.4.11", "binary": "tela.exe",
                   "license": "Tela License", "license_url": "https://example.invalid/LICENSE",
                   "modes": {"flf": {"available": False, "missing": ["<weights>"]}}}
        with patch.object(tela, "status", return_value=missing):
            body, _ = self.get("/dependencies")
            self.assertIn(b'name="action" value="install-tela"', body)
            self.assertIn(b'name="consent" value="yes" required', body)
            self.assertIn(b"&lt;weights&gt;", body)
        installed = missing | {"installed": True, "modes": {"flf": {"available": True, "missing": []}}}
        with patch.object(tela, "status", return_value=installed):
            body, _ = self.get("/dependencies")
            self.assertNotIn(b'name="action" value="install-tela"', body)
            self.assertIn("flf · 可用".encode(), body)
        tela_form = {"token": self.server.token, "action": "install-tela"}
        with patch.object(dependencies, "start") as start:
            self.request("/dependencies", 403, data=urlencode(tela_form | {"token": "bad", "consent": "yes"}).encode())
            self.request("/dependencies", 400, data=urlencode(tela_form).encode())
            start.assert_not_called()
            body, _ = self.request("/dependencies", 200, data=urlencode(tela_form | {"consent": "yes"}).encode())
            start.assert_called_once_with(tela.install)
            self.assertIn("已開始安裝 Tela。".encode(), body)
        with tempfile.TemporaryDirectory() as tmp:
            self.request("/dependencies", 400,
                         data=urlencode({"token": self.server.token, "action": "use", "path": tmp}).encode())

    def test_theater_writes_are_token_guarded_and_use_the_whole_snapshot(self):
        base = theater.snapshot(self.work_id)["sha256"]
        frame = theater.snapshot(self.work_id, 3)["sha256"]
        self.assertNotEqual(frame, base)
        body, _ = self.get("/theater?frame=3")
        self.assertIn(f'name="base" value="{base}"'.encode(), body)
        self.assertNotIn(f'name="base" value="{frame}"'.encode(), body)

        token = self.server.token
        proposed, committed, restored, target = (value * 64 for value in "abcd")
        candidate = {"action": "propose", "bundle": "scene-builds/candidate", "base": base, "take": "take-002"}

        def post(form, expected=200, **headers):
            return self.request("/theater", expected, data=urlencode(form).encode(), headers=headers)[0]

        with (patch.object(theater, "propose", return_value={"receipt": proposed}) as propose,
              patch.object(theater, "commit", return_value={"receipt": committed, "status": "COMMITTED"}) as commit,
              patch.object(theater, "restore", return_value={"receipt": restored, "status": "COMMITTED"}) as restore):
            post(candidate, 403)
            post(candidate | {"token": token}, 403, Origin="http://example.invalid")
            post(candidate | {"token": token, "work": "other"}, 400)
            post(candidate | {"token": token, "base": "broken"}, 400)
            propose.assert_not_called()
            result = post(candidate | {"token": token})
            self.assertIn(f'name="receipt" value="{proposed}"'.encode(), result)
            propose.assert_called_once_with(self.work_id, candidate["bundle"], base, "take-002")

            result = post({"token": token, "action": "commit", "receipt": proposed})
            self.assertIn(committed.encode(), result)
            commit.assert_called_once_with(self.work_id, proposed)
            result = post({"token": token, "action": "restore", "target": target, "base": base, "take": "take-001"})
            self.assertIn(restored.encode(), result)
            restore.assert_called_once_with(self.work_id, target, base, "take-001")
            commit.side_effect = produce.ProduceError("The exact candidate needs adopted and user-accepted evidence")
            result = post({"token": token, "action": "commit", "receipt": proposed}, 400)
            self.assertIn(b"user-accepted evidence", result)

    def test_theater_detail_scopes_refs_and_renders_stale_status(self):
        with patch.object(theater, "read", wraps=theater.read) as read:
            self.get("/theater?" + urlencode({"ref": "object:other/actor"}), expected=400)
        self.assertFalse(any(call.args[0] == "object:other/actor" for call in read.call_args_list))
        ref = f"shot:{self.work_id}/{self.shot}@{'0' * 64}"
        page, _ = self.get("/theater?" + urlencode({"ref": ref}))
        self.assertIn(b"STALE", page)
        self.get("/theater?frame=-1", expected=400)

    def test_theater_saved_difference_without_saving_snapshot(self):
        old = theater.snapshot(self.work_id, save=True)
        storyboard = json.loads(self.storyboard.read_bytes())
        storyboard["shots"][0]["description"] = "<changed>"
        produce.write_json(self.storyboard, storyboard)
        page, _ = self.get("/theater?" + urlencode({"before": old["sha256"], "q": "changed"}))
        self.assertIn(b"shot:night-lantern/wide", page)
        self.assertIn(old["sha256"].encode(), page)
        self.assertNotIn(b"<changed>", page)

    def delivery_fixture(self, *, with_cover=False):
        folder = self.root / "runs" / "works" / self.work_id / "take-010" / "delivery"
        folder.mkdir(parents=True)
        film = folder / "film.mp4"
        film.write_bytes(b"fixture-video")
        outputs = {"video": {"path": str(film), "sha256": produce.sha256(film)}}
        if with_cover:
            cover = folder / "cover.png"
            cover.write_bytes(png(b"\xff\x00\x10"))
            outputs["cover"] = {"path": str(cover), "sha256": produce.sha256(cover)}
        row = {"schema": "clapperboard-receipt/1", "work": self.work_id,
               "job_id": "fixture-delivery", "created_at": "2026-12-05T00:00:00Z",
               "stages": {"encode": "done", "cover": "done" if with_cover else "not_requested"},
               "outputs": outputs, "technical_qc": {"pass": True}, "user_acceptance": "PENDING"}
        receipt = folder / "receipt.json"
        produce.write_json(receipt, row)
        return receipt, row

    def test_delivery_distinguishes_optional_and_missing_required_cover(self):
        from clapperboard import delivery

        receipt, row = self.delivery_fixture()
        key = produce.sha256(receipt)
        detail = "/delivery?" + urlencode({"id": key})
        page, _ = self.get("/delivery")
        self.assertIn(key.encode(), page)
        page, _ = self.get(detail)
        self.assertIn(b"<video", page)
        self.assertNotIn(b" poster=", page)
        self.assertIn(b'name="decision" value="ACCEPT"', page)
        self.assertEqual(delivery.find(key)["progress"]["outputs"], [1, 1])
        self.get("/delivery/media?" + urlencode({"id": key, "kind": "cover"}), expected=404)

        row["stages"]["cover"] = "done"
        produce.write_json(receipt, row)
        key = produce.sha256(receipt)
        page, _ = self.get("/delivery?" + urlencode({"id": key}))
        self.assertIn(b"Delivery receipt lacks required output: cover", page)
        self.assertNotIn(b'name="decision" value="ACCEPT"', page)
        self.assertEqual(delivery.find(key)["progress"]["outputs"], [1, 2])
        self.assertEqual(delivery.find(key)["state"], "FAILED")

    def test_delivery_shows_latest_attempt_failed_and_preserves_verified_receipt(self):
        from clapperboard import delivery

        receipt, row = self.delivery_fixture(with_cover=True)
        protected = [receipt, *(Path(item["path"]) for item in row["outputs"].values())]
        before = {path: produce.sha256(path) for path in protected}
        produce.write_json(receipt.with_name("technical_qc.json"),
                           {"pass": False, "checks": {"locked_frames": False}})
        key = before[receipt]
        status = work.run_status(receipt.parent)
        opened = delivery.find(key)
        self.assertEqual(opened["state"], "COMPLETED")
        self.assertEqual(opened["latest_attempt"]["state"], status["state"])
        self.assertEqual(opened["latest_attempt"]["first_error"], status["first_error"])
        page, _ = self.get("/delivery")
        self.assertIn(b"FAILED", page)
        page, _ = self.get("/delivery?" + urlencode({"id": key}))
        for marker in (b"COMPLETED", b"FAILED", b"locked_frames", b"<video", b'name="decision" value="ACCEPT"'):
            self.assertIn(marker, page)
        produce.check_existing_delivery(receipt.parent)
        self.assertEqual({path: produce.sha256(path) for path in protected}, before)

    def test_workflow_editor_and_post_keep_studio_guards(self):
        page, _ = self.get("/")
        self.assertIn(b'href="/workflow"', page)
        self.request("/workflow", 403, data=b"action=save&target=local")
        self.get("/workflow?target=elsewhere", expected=400)

    def test_workflow_preview_validates_without_writing_until_save(self):
        workflow = Mock()
        workflow.current.return_value = None
        workflow.history.return_value = []
        workflow.diff.return_value = [{"node": "1"}]
        workflow.validate.return_value = {"valid": True, "unsupported": [], "errors": []}
        graph = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "studio"}}}
        catalog = {"SaveImage": {"input": {"required": {"filename_prefix": ["STRING", {}]}}}}
        version = "a" * 64
        workflow.save.return_value = {"sha256": version}

        def post(action):
            data = urlencode({"token": self.server.token, "target": "local", "operation": "import",
                              "graph": json.dumps(graph), "action": action}).encode("ascii")
            return self.request("/workflow", 200, data=data)

        with (patch.object(clapperboard, "workflow", workflow, create=True),
              patch.object(studio, "workflow_catalog", return_value=catalog) as read_catalog):
            body, _ = self.get("/workflow")
            self.assertIn("目前沒有節點".encode(), body)
            read_catalog.assert_not_called()
            body, _ = post("preview")
            self.assertIn("目標相容性驗證通過".encode(), body)
            self.assertIn(b"SaveImage", body)
            read_catalog.assert_called_once_with(self.work_id, "local", {"SaveImage"})
            workflow.save.assert_not_called()
            workflow.current.side_effect = [None, version]
            workflow.load.return_value = graph
            body, _ = post("save")
            self.assertIn("已儲存工作流版本".encode(), body)
            workflow.save.assert_called_once_with(self.work_id, graph, object_info=catalog, parent=None,
                                                  operations=None, expected_head=None)

    def test_workflow_catalog_lookup_and_unsupported_preview_are_read_only(self):
        workflow = Mock()
        workflow.current.return_value = None
        workflow.history.return_value = []
        workflow.diff.return_value = []
        workflow.validate.return_value = {"valid": False, "unsupported": ["CloudMissing"], "errors": []}
        graph = {"1": {"class_type": "CloudMissing", "inputs": {}}}
        with (patch.object(clapperboard, "workflow", workflow, create=True),
              patch.object(studio, "workflow_catalog", return_value={}) as read_catalog):
            body, _ = self.get("/workflow?target=comfy-cloud")
            self.assertIn("尚未允許素材外傳".encode(), body)
            read_catalog.assert_not_called()
            fields = {"token": self.server.token, "target": "comfy-cloud", "action": "inspect"}
            read_catalog.return_value = {"AvailableNode": {}}
            body, _ = self.request("/workflow", 200, data=urlencode(fields).encode("ascii"))
            self.assertIn(b'<option value="AvailableNode">', body)
            read_catalog.assert_called_once_with(self.work_id, "comfy-cloud")
            read_catalog.return_value = {}
            fields |= {"catalog_class": "CloudMissing"}
            body, _ = self.request("/workflow", 200, data=urlencode(fields | {"action": "inspect"}).encode("ascii"))
            self.assertIn(b"unsupported", body)
            fields |= {"action": "save", "operation": "import", "graph": json.dumps(graph)}
            body, _ = self.request("/workflow", 200, data=urlencode(fields).encode("ascii"))
            self.assertIn("工作流未通過目標相容性驗證".encode(), body)
            workflow.save.assert_not_called()

    def review(self, action, expected=200, *, token=None, note="", compare="", headers=None):
        form = {"take": self.current, "shot": self.shot, "reviewer": "fixture reviewer",
                "action": action, "note": note, "compare": compare}
        if token is not None:
            form["token"] = token
        return self.request("/review", expected, data=urlencode(form).encode("ascii"), headers=headers)

    def page(self):
        query = urlencode({"take": self.current, "compare": self.previous})
        body, headers = self.get("/?" + query)
        return body.decode("utf-8"), headers

    def test_user_fitted_review_preserves_pending_receipt_and_binds_each_decision_to_evidence(self):
        work_dir = self.directory.parent
        spec = work.manifest(self.work_id)
        spec["production"]["scene_plan"] = "scene_plan.json"
        produce.write_json(work.manifest_path(self.work_id), spec)
        fit = work_dir / "intent-fit.json"
        produce.write_json(fit, {"work": self.work_id, "status": plan_fit.STATUS, "adjustments": []})
        produce.write_json(self.directory / "scene_plan.json", {
            "intent_fit": {"receipt": str(fit), "sha256": produce.sha256(fit), "status": plan_fit.STATUS},
            "anchor_briefs": {"prop": {"name": "Lantern anchor", "description": "Warm metal"}},
            "shots": [{"id": self.shot}],
        })
        (self.run / "pilot_contact.jpg").write_bytes(b"\xff\xd8\xfftest")
        root = work_dir / "anchor-candidates" / "prop"
        root.mkdir(parents=True)
        image = root / "image.png"
        image.write_bytes(png(b"\x00\x00\xff"))
        produce.write_json(root / "receipt.json", {
            "purpose": visual.FORMAL_VISUAL, "decision": {"state": "PENDING"},
            "outputs": [{"path": "image.png", "sha256": produce.sha256(image)}],
        })
        pending = director_receipts.key(self.work_id, "art_review", {"test": "fitted"})
        director_receipts.pending(self.work_id, pending, "art_review",
                                  ["python", "-m", "clapperboard", "art-direction", "review-fit",
                                   self.work_id, "--take", self.current], "invalid_response",
                                  context={"failure": "Evidence unread: pilot"})
        pending_file = director_receipts.attempt_directory(self.work_id, pending) / "receipt.json"
        trace = pending_file.parent / "agy-fixture" / "stdout.ndjson"
        trace.parent.mkdir()
        trace.write_text('{"event":"started"}', encoding="utf-8")
        untouched = pending_file.read_bytes()
        anchor = (root / "receipt.json").read_bytes()
        with (patch.object(scene_plan, "validate", side_effect=lambda plan, locked: plan),
              patch.object(plan_fit.director_providers.Session, "perform", side_effect=AssertionError("provider called"))):
            page, _ = self.page()
            self.assertIn("Evidence unread: pilot", page)
            self.assertIn("Lantern anchor", page)
            media = re.search(r'href="(/art-review-image[^"]+)"', page)[1].replace("&amp;", "&")
            self.assertEqual(self.get(media)[0], (self.run / "pilot_contact.jpg").read_bytes())
            self.get(media + "&file=outside.png", expected=404)
            packet = plan_fit.user_review(self.work_id, self.current)
            data = {"review_take": self.current, "evidence": packet["evidence_sha256"], "item": "fit",
                    "decision": "ADOPT", "reason": "Fit holds", "reviewer": "Human fixture"}
            def submit(expected):
                return self.request("/art-review", expected, data=urlencode(data).encode("ascii"))

            submit(403)
            data["token"] = self.server.token
            body, _ = submit(200)
            self.assertIn("Fit holds", body.decode("utf-8"))
            # A retry may repeat the same decision, but cannot replace it.
            submit(200)
            data["reason"] = "Conflicting rationale"
            submit(400)
            with self.assertRaisesRegex(ValueError, "修改"):
                plan_fit.user_decision(self.work_id, self.current, packet["evidence_sha256"], "prop",
                                       "REVISE", "Human fixture", "Wrong material")
            with self.assertRaisesRegex(ValueError, "證據"):
                plan_fit.user_decision(self.work_id, self.current, "0" * 64, "prop", "ADOPT",
                                       "Human fixture", "Looks good")
            cli = ["review-fit-user", self.work_id, "--take", self.current, "--evidence",
                   packet["evidence_sha256"], "--item", "prop", "--decision", "REVISE",
                   "--reviewer", "Human fixture", "--reason", "Wrong material", "--change", "Use matte steel"]
            with patch("sys.stdout"):
                self.assertEqual(art_direction.main("art-direction", cli), 0)
            result = plan_fit.user_review(self.work_id, self.current)
            self.assertEqual(result["decisions"]["prop"]["provenance"]["actor"], "user")
            self.assertEqual(result["decisions"]["prop"]["decision"]["change"], "Use matte steel")
            source = {
                "fit_sha256": packet["fit_sha256"], "take": self.current,
                "director": {"provider": {"name": "antigravity"}},
            }
            agy_key = director_receipts.key(self.work_id, "art_review", {"provider": "antigravity"})
            director_receipts.save(self.work_id, agy_key, "art_review",
                                   {"fit": {"decision": "ADOPT", "reason": "Antigravity fixture"}}, source)
            qwen_key = director_receipts.key(self.work_id, "art_review", {"provider": "local-qwen4-basalt"})
            director_receipts.save(self.work_id, qwen_key, "art_review",
                                   {"fit": {"decision": "REVISE", "reason": "Qwen fixture", "change": "Adjust edge"}},
                                   source | {"provenance": {"name": "local-qwen4-basalt", "model": "qwen4-35b"}})
            page, _ = self.page()
            self.assertIn('class="user-art-review"><summary>使用者自主介入', page)
            self.assertIn("Antigravity fixture", page)
            self.assertIn("本機 Qwen4", page)
            self.assertIn("Qwen fixture", page)
            self.assertIn("使用者（user） Human fixture", page)
            reviews = plan_fit.user_review(self.work_id, self.current)["director_reviews"]
            by_key = {entry["key"]: entry for entry in reviews}
            self.assertEqual(by_key[qwen_key]["source"], "local-qwen4-basalt")
            self.assertEqual(by_key[agy_key]["source"], "antigravity")
            self.assertEqual(by_key[pending]["source"], "antigravity")
            # A completed review can anchor manual intervention even without a pending attempt.
            pending_file.unlink()
            try:
                completed = plan_fit.user_review(self.work_id, self.current)
                self.assertIsNone(completed["pending"])
                self.assertEqual(completed["evidence_sha256"], packet["evidence_sha256"])
            finally:
                pending_file.write_bytes(untouched)
            spec["director"] = {"mode": "hybrid", "provider": "antigravity",
                                "delegates": [{"provider": "codex", "tasks": ["art_review"]}]}
            produce.write_json(work.manifest_path(self.work_id), spec)
            page, _ = self.page()
            self.assertIn("導演設定目前無法編輯", page)
            self.assertIn("Lantern anchor", page)
            (self.directory / "scene_plan.json").write_text("{", encoding="utf-8")
            page, _ = self.page()
            self.assertIn("Qwen fixture", page)
            self.assertIn("人工覆審證據無法驗證", page)
            self.assertIn("使用者（user） Human fixture", page)
            self.assertNotIn('class="user-art-review">', page)
            image.write_bytes(png(b"\xff\xff\xff"))
            self.get(media, expected=404)
        self.assertEqual(pending_file.read_bytes(), untouched)
        self.assertEqual((root / "receipt.json").read_bytes(), anchor)

    def test_page_and_scoped_images(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        page, headers = self.page()
        for text in ("拍板 Studio", "Water at night", "前版 · take-001", "目前 · take-002", "組片缺口", "待採納"):
            self.assertIn(text, page)
        self.assertNotIn("3D 資產", page)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        filmstrip, review = page.split('</nav><section id="review"', 1)
        self.assertIn(f'href="#shot-{self.shot}"', filmstrip)
        self.assertIn('aria-label="分鏡列"', filmstrip)
        image_urls = re.findall(r'<img src="([^"]+)"', review)
        self.assertEqual(len(image_urls), 2)
        before, after = (self.get(url.replace("&amp;", "&")) for url in image_urls)
        self.assertEqual(before[0], png(b"\x11\x22\x33"))
        self.assertEqual(after[0], png(b"\xcc\xbb\xaa"))
        self.assertEqual(after[1]["Content-Type"], "image/png")
        self.assertEqual(self.get("/image?path=reference.png")[0], png(b"\xff\x00\x00"))
        (work.renderer_work_dir(self.run) / "pilot" / "shot_0000.png").write_bytes(png(b"\x55\x55\x55"))
        self.get(image_urls[1].replace("&amp;", "&"), expected=404)
        self.get("/", expected=403, headers={"Host": "rebinding.invalid"})

    def test_traversal_and_non_images_are_rejected(self):
        (self.directory / "fake.png").write_bytes(b"not an image")
        self.get("/image?path=fake.png", expected=404)
        for take, relative in (("", "../../outside.png"), ("", "..\\..\\outside.png"),
                               ("", os.fspath(self.root / "outside.png")), ("", "work.json"),
                               ("../take-001", "renderer-work/pilot/shot_0000.png"),
                               (self.current, "../other.png")):
            with self.subTest(take=take, relative=relative):
                query = urlencode({"take": take, "path": relative})
                self.get("/image?" + query, expected=404)
        alias = self.directory / "alias.png"
        try:
            alias.symlink_to(self.root / "outside.png")
        except OSError:
            pass  # Windows may reserve symlink creation for developer mode.
        else:
            self.get("/image?path=alias.png", expected=404)

    def test_page_lists_asset_states_and_only_links_available_previews(self):
        root = self.root / "runs" / "works" / self.work_id / "mesh"
        data = png(b"\x11\x22\x33")
        preview = root / "hero-prop" / "preview.png"
        for asset_id, state in (("hero-prop", "CANDIDATE"), ("set-dressing", "DIRECTOR_ADOPTED"),
                                ("costume", "USER_ACCEPTED")):
            run = root / asset_id
            run.mkdir(parents=True)
            receipt = {"schema": "clapperboard-mesh-receipt/1", "purpose": "ASSET_3D",
                       "work": self.work_id, "id": asset_id, "state": state}
            if run == preview.parent:
                preview.write_bytes(data)
                receipt["preview_sha256"] = hashlib.sha256(data).hexdigest()
            produce.write_json(run / "receipt.json", receipt)
        page, _ = self.page()
        for label in ("3D 資產", "hero-prop", "候選", "set-dressing", "導演已採納", "costume", "使用者已驗收"):
            self.assertIn(label, page)
        self.assertEqual(re.findall(r'<img src="(/asset-preview\?[^\"]+)"', page),
                         ["/asset-preview?id=hero-prop"])
        self.assertNotIn(str(preview), page)
        self.assertEqual(self.get("/asset-preview?id=hero-prop")[0], data)

    def test_page_compares_derived_mesh_with_its_verified_source_preview(self):
        root = self.root / "runs" / "works" / self.work_id / "mesh"
        original, processed = png(b"\x11\x22\x33"), png(b"\x44\x55\x66")
        for asset_id, data in (("hero-prop", original), ("hero-prop-clean", processed)):
            run = root / asset_id
            run.mkdir(parents=True)
            (run / "preview.png").write_bytes(data)
            receipt = {"schema": "clapperboard-mesh-receipt/1", "purpose": "ASSET_3D",
                       "work": self.work_id, "id": asset_id, "state": "CANDIDATE",
                       "preview_sha256": hashlib.sha256(data).hexdigest()}
            if asset_id == "hero-prop-clean":
                receipt["source_id"] = "hero-prop"
            produce.write_json(run / "receipt.json", receipt)
        derived_receipt = root / "hero-prop-clean" / "receipt.json"
        before = derived_receipt.read_bytes()

        page, _ = self.page()
        comparison = re.search(r'<div class="frames asset-comparison">(.*?)</div>', page)
        self.assertIsNotNone(comparison)
        images = re.findall(r'<img src="([^"]+)"[^>]+alt="([^"]+)"', comparison.group(1))
        self.assertEqual([url for url, _ in images],
                         ["/asset-preview?id=hero-prop", "/asset-preview?id=hero-prop-clean"])
        self.assertIn("處理前", images[0][1])
        self.assertIn("處理後", images[1][1])
        self.assertIn("候選", images[1][1])
        self.assertEqual([self.get(url)[0] for url, _ in images], [original, processed])
        self.assertEqual(derived_receipt.read_bytes(), before)

        (root / "hero-prop" / "preview.png").write_bytes(processed)
        page, _ = self.page()
        self.assertNotIn('<div class="frames asset-comparison">', page)
        self.assertEqual(re.findall(r'<img src="(/asset-preview\?[^"]+)"', page),
                         ["/asset-preview?id=hero-prop-clean"])
        self.get("/asset-preview?id=hero-prop", expected=404)

        (root / "hero-prop" / "preview.png").write_bytes(original)
        produce.write_json(derived_receipt, {**json.loads(before), "source_id": ["hero-prop"]})
        page, _ = self.page()
        self.assertEqual(re.findall(r'<img src="(/asset-preview\?[^"]+)"', page),
                         ["/asset-preview?id=hero-prop", "/asset-preview?id=hero-prop-clean"])

    def test_asset_preview_only_serves_catalogued_images_for_this_work(self):
        data = png(b"\x11\x22\x33")
        preview = self.root / "runs" / "candidate.png"
        preview.write_bytes(data)
        invalid = preview.with_name("invalid.png")
        invalid.write_bytes(b"<html>")
        records = [
            {"id": "hero-prop", "state": "CANDIDATE", "preview": preview,
             "preview_sha256": hashlib.sha256(data).hexdigest()},
            {"id": "pending", "state": "CANDIDATE", "preview": None},
            {"id": "invalid", "state": "CANDIDATE", "preview": invalid,
             "preview_sha256": hashlib.sha256(invalid.read_bytes()).hexdigest()},
        ]
        url = "/asset-preview?id=hero-prop"
        with patch.object(studio.mesh, "assets", side_effect=lambda wid: records if wid == self.work_id else []):
            body, headers = self.get(url)
            self.assertEqual(body, data)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.get(url, expected=403, headers={"Host": "rebinding.invalid"})
            self.get(url, expected=403, headers={"Origin": "https://other.invalid"})
            self.get(url, expected=403, headers={"Sec-Fetch-Site": "cross-site"})
            self.get(url, expected=403, headers={"Sec-Fetch-Site": "same-site"})
            self.get(url + "&work=other", expected=404)
            self.get("/asset-preview?id=pending", expected=404)
            self.get("/asset-preview?id=missing", expected=404)
            self.get("/asset-preview?id=invalid", expected=404)
            self.get("/asset-preview?" + urlencode({"id": "../outside.png"}), expected=404)
            preview.write_bytes(png(b"\x55\x55\x55"))
            self.get(url, expected=404)

    def test_review_requires_per_server_token_and_same_origin(self):
        page, _ = self.page()
        token = re.search(r'name="token" value="([^"]+)"', page).group(1)
        self.assertEqual(token, self.server.token)
        with studio.StudioServer(self.work_id, 0) as other:
            self.assertNotEqual(other.token, token)
            self.review("adopt", expected=403, token=other.token)
        self.review("adopt", expected=403)
        self.review("adopt", expected=403, token=token, headers={"Origin": "https://other.invalid"})
        self.assertFalse(shot_review.record_path(self.run, self.shot).exists())

    def test_actions_and_assembly_status_use_existing_workflow(self):
        config = shot_review.configuration(self.run)
        before, _, _ = assemble.prepare_shots(self.work_id, self.current, None, None)
        self.assertEqual(before["shots"][0]["status"], "PENDING_REVIEW")
        token = self.server.token
        page, _ = self.review("lock", token=token)
        self.assertIn("已鎖定", page.decode("utf-8"))
        self.assertIn("已鎖定鏡頭。", page.decode("utf-8"))
        forged, _ = self.get("/?saved=lock%7Ctoday&receipt=" + "0" * 64)
        self.assertNotIn("已鎖定鏡頭。", forged.decode("utf-8").split("<script>", 1)[0])
        with self.assertRaisesRegex(produce.ProduceError, "locked"):
            shot_review.assert_unlocked(self.work_id, self.shot, "fixture-plan")
        self.review("unlock", token=token)
        shot_review.assert_unlocked(self.work_id, self.shot, "fixture-plan")

        page, _ = self.review("note", token=token, note="Closer </textarea>")
        self.assertIn("Closer &lt;/textarea&gt;", page.decode("utf-8"))
        self.assertNotRegex(page.decode("utf-8"), r'<textarea[^>]*>[^<]+</textarea>')
        self.assertIn("退回待修", page.decode("utf-8"))
        comparison = self.previous if produce.FFMPEG.is_file() else ""
        page, _ = self.review("adopt", token=token, compare=comparison)
        self.assertIn("已採納", page.decode("utf-8"))
        self.assertIn("更新採納", page.decode("utf-8"))
        self.assertIn("待渲染", page.decode("utf-8"))
        approval = shot_review.accepted(self.run, config, self.work_id, self.current, self.shot)
        self.assertEqual(approval["decision"]["by"], "fixture reviewer")
        if comparison:
            stored = approval["decision"]["comparison"]
            self.assertEqual(stored["before_take"], self.previous)
            self.get("/image?" + urlencode({"take": self.current, "path": stored["path"]}))
        outcome, _, _ = assemble.prepare_shots(self.work_id, self.current, None, None)
        self.assertEqual(outcome["shots"][0]["status"], "PENDING_RENDER")
        self.assertFalse(outcome["ready"])
        self.assertFalse((self.run / "render.launch.json").exists())
        self.review("note", token=token, note="Return for revision")
        self.assertIsNone(shot_review.accepted(self.run, config, self.work_id, self.current, self.shot))

    def test_locked_shot_rejects_stale_studio_adoption_and_revision(self):
        token = self.server.token
        self.review("lock", token=token)
        self.review("adopt", expected=400, token=token)
        self.review("note", expected=400, token=token, note="Stale form")
        self.assertIsNone(shot_review.accepted(
            self.run, shot_review.configuration(self.run), self.work_id, self.current, self.shot))
        self.review("unlock", token=token)
        self.review("adopt", token=token)

    def test_local_director_consultation_uses_the_selected_take_still(self):
        providers = studio.director_providers
        path = work.manifest_path(self.work_id)
        spec = work.manifest(self.work_id)
        spec["director"] = providers.initial(providers.BASALT)
        produce.write_json(path, spec)
        self.assertIn('action="/director/consult"', self.page()[0])
        key = director_receipts.key(self.work_id, "vision", {"fixture": True})
        director_receipts.save(self.work_id, key, "vision", {"answer": "Red <lantern>"},
                               {"provenance": {"name": providers.BASALT}})
        form = {"task": "vision", "take": self.current, "still": self.shot, "prompt": "What is visible?"}
        with patch.object(providers, "consult", return_value={"key": key}) as consult:
            self.request("/director/consult", 403, data=urlencode(form).encode("ascii"))
            consult.assert_not_called()
            form["token"] = self.server.token
            body, _ = self.request("/director/consult", 200, data=urlencode(form).encode("ascii"))
            self.assertIn("Red &lt;lantern&gt;", body.decode("utf-8"))
            run = work.run_dir(self.work_id, self.current)
            _, frame = shot_review.evidence(run, shot_review.configuration(run), self.shot)
            self.assertEqual(consult.call_args.kwargs["images"], [frame])

    def test_director_switch_uses_versioned_work_settings_and_requires_token(self):
        from clapperboard import director_providers

        config = (self.run / "render_config.json").read_bytes()
        form = {"provider": "codex", "take": self.current}
        self.request("/director", 403, data=urlencode(form).encode("ascii"))
        form["token"] = self.server.token
        body, _ = self.request("/director", 200, data=urlencode(form).encode("ascii"))
        self.assertIn('<option value="codex" selected>', body.decode("utf-8"))
        result = director_providers.status(self.work_id)
        self.assertNotIn("mode", result["director"])
        self.assertEqual(result["history"][0]["director"]["provider"], "antigravity")
        self.assertEqual((self.run / "render_config.json").read_bytes(), config)

    def test_displays_provider_without_production_mode(self):
        from clapperboard import director_providers

        for task in director_providers.BASALT_DELEGATABLE:
            director_providers.set_delegate(self.work_id, task, director_providers.BASALT)
        with patch.object(strata_runtime, "selected_provider", return_value=director_providers.BASALT):
            body, _ = self.get("/")
        self.assertIn(b'<option value="antigravity" selected>', body)
        self.assertNotIn(b'name="mode"', body)
        self.assertRegex(body, rb'<label>scene_plan<select name="provider">'
                         rb'(?:(?!</select>).)*<option value="openai-compatible" selected>')
        for task in director_providers.BASALT_DELEGATABLE:
            self.assertRegex(body, rb'<label>' + task.encode("ascii") + rb'<select name="provider">'
                             rb'(?:(?!</select>).)*<option value="local-qwen4-basalt" selected>')

    def test_hybrid_delegate_settings_use_existing_token_and_versioned_api(self):
        from clapperboard import director_providers

        director_providers.use(self.work_id, "antigravity")
        route = "/director/delegate"
        form = {"task": "formatting", "provider": "openai-compatible", "take": self.current}
        self.request(route, 403, data=urlencode(form).encode("ascii"))
        form["token"] = self.server.token
        self.request(route, 400, data=urlencode({**form, "task": "vision"}).encode("ascii"))

        before = director_providers.set_delegate(self.work_id, "formatting")["director"]
        config = (self.run / "render_config.json").read_bytes()
        body, _ = self.request(route, 200, data=urlencode(form).encode("ascii"))
        self.assertIn(b'action="/director/delegate"', body)
        self.assertRegex(body, rb'<label>formatting<select name="provider">'
                         rb'(?:(?!</select>).)*<option value="openai-compatible" selected>')
        result = director_providers.status(self.work_id)
        self.assertEqual(result["task_providers"]["formatting"], "openai-compatible")
        self.assertEqual(result["history"][-1]["director"], before)
        self.assertEqual((self.run / "render_config.json").read_bytes(), config)

        form["provider"] = ""
        self.request(route, 200, data=urlencode(form).encode("ascii"))
        self.assertEqual(director_providers.status(self.work_id)["task_providers"]["formatting"], "antigravity")

    def test_mixed_cut_take_choice_uses_assembly_status_and_only_shows_command(self):
        shot_review.review(self.work_id, self.previous, self.shot, "fixture reviewer", "adopt")
        query = urlencode({"take": self.current, f"shot.{self.shot}": self.previous})
        with (patch.object(assemble, "prepare_shots", wraps=assemble.prepare_shots) as prepare,
              patch.object(assemble, "deliver", side_effect=AssertionError("Studio must not assemble"))):
            body, _ = self.get("/?" + query)
        prepare.assert_called_once_with(self.work_id, self.current, None, None,
                                         shot_takes={self.shot: self.previous})
        page = body.decode("utf-8")
        self.assertIn(f'<select name="shot.{self.shot}">', page)
        self.assertIn(f'<option value="{self.previous}" selected>{self.previous}</option>', page)
        self.assertIn(f"--shot-take {self.shot}={self.previous}", page)
        self.assertIn("待渲染", page)
        self.assertIn("<summary>查看組片命令</summary>", page)

    def test_studio_art_only_serves_receipted_fixed_filenames(self):
        name = "studio-mark.png"
        route = f"/studio-art/{name}"
        data = png(b"\x11\x22\x33")
        fixture = self.root / name
        fixture.write_bytes(data)
        with patch.dict(os.environ, {"CLAPPERBOARD_STUDIO_ART_DIR": ""}):
            self.get(route, expected=404)
            self.assertNotIn("/studio-art/", studio.studio_style())
        with (
            patch.dict(os.environ, {"CLAPPERBOARD_STUDIO_ART_DIR": str(self.root)}),
            patch.dict(studio.STUDIO_ART, {name: hashlib.sha256(data).hexdigest()}),
        ):
            body, headers = self.get(route)
            self.assertEqual(body, data)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertIn(route, studio.studio_style())
            self.get("/studio-art/missing.png", expected=404)
            self.get("/studio-art/../studio.py", expected=404)
            fixture.write_bytes(png(b"\x33\x22\x11"))
            self.get(route, expected=404)

    def test_invalid_take_and_unknown_page_offer_recovery(self):
        for path, code in (("/?take=missing-take", 400), ("/missing-page", 404)):
            with self.subTest(path=path):
                body, headers = self.get(path, expected=code)
                page = body.decode("utf-8")
                self.assertIn("text/html", headers["Content-Type"])
                self.assertIn("返回最新有效 take", page)
                self.assertIn(f'href="/?take={self.current}"', page)
        body, _ = self.get("/image?path=missing.png", expected=404)
        self.assertEqual(body, b"")

    def test_assembly_timeline_uses_exclusive_integer_frame_bounds(self):
        report = {"shots": [
            {"id": "short", "status": "APPROVED", "range": {"in": 0, "out": 12}},
            {"id": "long", "status": "PENDING_REVIEW", "range": {"in": 12, "out": 48}},
        ]}
        timeline = studio.assembly_timeline(report)
        self.assertIn("left:0.00000000%;width:25.00000000%", timeline)
        self.assertIn("left:25.00000000%;width:75.00000000%", timeline)
        self.assertIn('href="#shot-long"', timeline)
        self.assertIn("未掛載音軌", timeline)
        configured = report | {"motion_graphic": {"status": "CONFIGURED", "start": 2, "end": 7}}
        self.assertIn("已設定 · [2, 7) 幀", studio.assembly_timeline(configured))
        pending = report | {"motion_graphic": {"status": "PENDING_SOURCE"}}
        self.assertIn("等待可核對的圖版", studio.assembly_timeline(pending))

    def test_scoped_note_preserves_adoption_and_binds_to_take(self):
        args = (self.work_id, self.current, self.shot, "Tester")
        before = shot_review.review(*args, "adopt")
        with self.assertRaisesRegex(ValueError, "locked shot"):
            shot_review.review(*args, "note", "Outside cut", frame_range=(1, 13))
        with self.assertRaisesRegex(ValueError, "fit inside"):
            shot_review.review(*args, "note", "Outside picture", frame_range=(1, 6), region=".8,.2,.4,.4")
        event = shot_review.review(*args, "note", "Paper detail", frame_range=(1, 6), region=".2,.1,.5,.4")
        self.assertEqual(event["action"], "annotation")
        self.assertEqual(event["representative"], before["representative"])
        self.assertEqual(event["scope"], {"in": 1, "out": 6, "region": [.2, .1, .5, .4]})
        config = shot_review.configuration(self.run)
        accepted = shot_review.accepted(self.run, config, self.work_id, self.current, self.shot)
        self.assertEqual(accepted["decision"]["at"], before["at"])
        page, _ = self.page()
        self.assertIn("局部註記", page)
        self.assertIn("幀 [1, 6)", page)

    def test_assembly_graphic_uses_the_pinned_take_storyboard_and_artwork(self):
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
        report, cut, expected = assemble.prepare_shots(self.work_id, "graphic", None, None)
        self.assertEqual(report["motion_graphic"], cue | {"status": "CONFIGURED"})
        self.assertEqual(cut["motion_graphic"]["artwork"]["source"], str(artwork))
        self.assertEqual(expected[self.storyboard], produce.sha256(self.storyboard))

        artwork.write_bytes(png(b"\x00\xff\x00"))
        report, cut, _ = assemble.prepare_shots(self.work_id, "graphic", None, None)
        self.assertEqual(report["motion_graphic"]["status"], "PENDING_SOURCE")
        self.assertNotIn("motion_graphic", cut)
        self.assertFalse(report["ready"])

    def test_subtitle_panel_reads_real_cues_and_reports_empty_state(self):
        page, _ = self.page()
        self.assertIn("尚未偵測到 SRT 或 WebVTT 字幕", page)
        self.assertNotIn('class="cue-table"', page)
        subtitle = self.directory / "subtitles.srt"
        subtitle.write_text("1\n00:00:00,000 --> 00:00:00,040\nLantern <glow>\n", encoding="utf-8")
        page, _ = self.page()
        self.assertIn('class="cue-table"', page)
        self.assertIn("Lantern &lt;glow&gt;", page)

    def test_audio_panel_measures_existing_cut_and_streams_preview(self):
        if not produce.FFMPEG.is_file():
            self.skipTest("FFmpeg runtime missing")
        preview = self.directory / "preview.wav"
        subprocess.run([str(produce.FFMPEG), "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000:duration=2", str(preview)],
                       check=True, capture_output=True)
        produce.write_json(self.directory / "cut.json", {
            "schema": "clapperboard-cut/1", "fps": 24,
            "clips": [{"source": {"take": "unused-picture"}, "range": {"in": 0, "out": 48}}],
            "audio_tracks": [{"role": "music", "path": "preview.wav", "sha256": produce.sha256(preview)}],
        })
        query = urlencode({"take": self.current, "audio": "work/cut", "lufs_min": -30, "lufs_max": -20})
        body, headers = self.get("/?" + query)
        page = body.decode("utf-8")
        self.assertIn("編碼前 cut 混音", page)
        self.assertIn("LUFS", page)
        self.assertIn("dBTP", page)
        self.assertIn('<audio controls preload="none" src="/audio?audio=work%2Fcut"', page)
        self.assertIn("media-src 'self'", headers["Content-Security-Policy"])
        data, headers = self.get("/audio?audio=work%2Fcut", expected=206, headers={"Range": "bytes=0-11"})
        self.assertEqual(data, preview.read_bytes()[:12])
        self.assertEqual(headers["Content-Type"], "audio/wav")
        self.assertEqual(headers["Content-Range"], f"bytes 0-11/{preview.stat().st_size}")
        self.get("/audio?audio=..%2Foutside", expected=404)
        self.get("/audio?audio=work%2Fcut", expected=416, headers={"Range": "bytes=99999999-"})


if __name__ == "__main__":
    unittest.main()
