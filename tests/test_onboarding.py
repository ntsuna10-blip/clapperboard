"""W10 首次啟動與 W11 離線教學的驗收：狀態、路由、確認前零下載、離線教學與既有入口不變。"""
from __future__ import annotations

from contextlib import closing
import json
import pathlib
import re
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = pathlib.Path(__file__).resolve().parents[1]
TUTORIAL_DIR = ROOT / "web" / "tutorial"
TUTORIAL_LOCALES = ("en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
DYNAMIC_KEYS = {
    # 由後端回傳、前端以 t(key) 顯示的鍵（notice_keys 與 suggestion.reason_key）。
    "onboarding.notice.engine_unavailable",
    "onboarding.notice.no_download_before_confirm",
    "onboarding.notice.download_source_required",
    "onboarding.notice.download_engine_missing",
    "onboarding.notice.download_refused",
    "onboarding.notice.download_started",
    "onboarding.suggest.start",
    "onboarding.suggest.confirm",
    "onboarding.suggest.first_shot",
    "onboarding.suggest.workflow",
    "onboarding.suggest.advanced",
    "onboarding.suggest.default",
}


def _http(origin: str, path: str, *, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
        headers["Origin"] = origin
    request = Request(origin + path, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def _onboarding(tmp_path):
    from onboarding import Onboarding
    from receipts import Receipts

    receipts = Receipts.open(tmp_path / "data")
    return receipts, Onboarding(receipts.db_uri, receipts.data_dir)


class FakeEngine:
    """假 W12 引擎：記錄每個 action，讓測試能斷言確認前沒有任何下載動作。"""

    def __init__(self, downloads=None):
        self.downloads = downloads or []
        self.actions: list[dict] = []

    def recommend_payload(self, mode, *, quality_need="standard", db_path=None):
        return {
            "schema": "ls5-adaptive-recommendation-v1",
            "mode": mode,
            "quality_need": quality_need,
            "status": "download_required" if self.downloads else "ready",
            "minimal_effective_config": [{"stage": "video", "capability_id": "cap.video", "provider": "local"}],
            "downloads_required": self.downloads,
            "download_total_gib": 1.5,
            "setup_steps": [],
            "warnings": [],
        }

    def action_payload(self, data_dir, body):
        self.actions.append({"data_dir": str(data_dir), **body})
        if body.get("action") == "apply":
            return {"ok": True, "state": {"config": {"mode": body.get("mode")}}}
        if body.get("action") == "consent":
            return {"ok": True, "consent": {"items": [item["capability_id"] for item in body["items"]]}}
        if body.get("action") == "download":
            return {"ok": True, "items": [{"capability_id": capability_id, "status": "IN_PROGRESS"}
                                          for capability_id in body["capability_ids"]]}
        raise AssertionError(f"unexpected engine action: {body.get('action')}")


class OnboardingStateTests(unittest.TestCase):
    def test_first_run_state_persists_across_instances(self):
        import tempfile

        from onboarding import Onboarding, OnboardingConfirm

        with tempfile.TemporaryDirectory() as tmp:
            receipts, door = _onboarding(pathlib.Path(tmp))
            payload = door.payload()
            self.assertTrue(payload["first_run"])
            self.assertEqual(payload["progress"]["shot_count"], 0)
            self.assertEqual(payload["suggestion"]["action"], "welcome")
            self.assertEqual(payload["suggestion"]["hints"], ["shot_form", "services", "workflow"])
            door.confirm(OnboardingConfirm(mode="cloud", choice="tutorial"))
            reopened = Onboarding(receipts.db_uri, receipts.data_dir)
            state = reopened.payload()["state"]
            self.assertEqual(state["welcome"], "done")
            self.assertEqual(state["mode"], "cloud")
            self.assertEqual(state["choice"], "tutorial")
            self.assertTrue(state["confirmed_at"])
            self.assertFalse(reopened.payload()["first_run"])
            self.assertEqual(reopened.payload()["suggestion"]["action"], "tutorial")

    def test_validation_rejects_unknown_mode_and_bad_payloads(self):
        import tempfile

        from pydantic import ValidationError

        from onboarding import OnboardingConfirm

        with tempfile.TemporaryDirectory() as tmp:
            _, door = _onboarding(pathlib.Path(tmp))
            with self.assertRaises(ValidationError):
                OnboardingConfirm(mode="mainframe", choice="tutorial")
            with self.assertRaises(ValidationError):
                OnboardingConfirm(mode="cloud", choice="tutorial", download_requested="yes")
            with self.assertRaises(ValueError):
                door.recommendation("mainframe")
            with self.assertRaises(ValueError):
                door.recommendation("cloud", "ultra")

    def test_tutorial_and_guidance_progress(self):
        import tempfile

        from onboarding import GUIDANCE_HINTS, OnboardingProgress

        with tempfile.TemporaryDirectory() as tmp:
            _, door = _onboarding(pathlib.Path(tmp))
            state = door.update(OnboardingProgress(action="tutorial_open", depth="standard"))["state"]
            self.assertEqual(state["tutorial"]["depth"], "standard")
            state = door.update(OnboardingProgress(action="tutorial_step", depth="standard", step=2))["state"]
            self.assertEqual(state["tutorial"]["step"], 2)
            state = door.update(OnboardingProgress(action="tutorial_complete", depth="standard"))["state"]
            self.assertIn("standard", state["tutorial"]["completed"])
            for hint in GUIDANCE_HINTS:
                if hint == "shot_form":
                    continue
                state = door.update(OnboardingProgress(action="guidance_dismiss", hint=hint))["state"]
            self.assertNotIn("shot_form", state["guidance"]["dismissed"])
            with self.assertRaises(ValueError):
                door.update(OnboardingProgress(action="guidance_dismiss", hint="unknown"))
            state = door.update(OnboardingProgress(action="guidance_reset"))["state"]
            self.assertEqual(state["guidance"]["dismissed"], [])
            self.assertEqual(state["guidance"]["reset_count"], 1)

    def test_tutorial_step_requires_depth_and_step(self):
        import tempfile

        from onboarding import OnboardingProgress

        with tempfile.TemporaryDirectory() as tmp:
            _, door = _onboarding(pathlib.Path(tmp))
            with self.assertRaises(ValueError):
                door.update(OnboardingProgress(action="tutorial_step", depth="quick"))


class ZeroDownloadTests(unittest.TestCase):
    def test_engine_recommendation_never_acts_before_confirmation(self):
        import tempfile

        from onboarding import Onboarding, OnboardingConfirm, OnboardingProgress

        with tempfile.TemporaryDirectory() as tmp:
            receipts, _ = _onboarding(pathlib.Path(tmp))
            engine = FakeEngine()
            door = Onboarding(receipts.db_uri, receipts.data_dir, engine_loader=lambda: engine)
            recommendation = door.recommendation("local")
            self.assertEqual(recommendation["engine"], "adaptive_deploy")
            self.assertFalse(recommendation["downloads_started"])
            self.assertTrue(recommendation["requires_confirmation"])
            door.update(OnboardingProgress(action="welcome_started"))
            door.update(OnboardingProgress(action="tutorial_open", depth="quick"))
            self.assertEqual(engine.actions, [])
            result = door.confirm(OnboardingConfirm(mode="local", choice="tutorial"))
            self.assertEqual([action["action"] for action in engine.actions], ["apply"])
            self.assertEqual(result["downloads"]["status"], "not_requested")

    def test_downloads_require_confirmation_and_source_url(self):
        import tempfile

        from onboarding import Onboarding, OnboardingConfirm

        with tempfile.TemporaryDirectory() as tmp:
            receipts, _ = _onboarding(pathlib.Path(tmp))
            engine = FakeEngine(downloads=[{"capability_id": "cap.video", "name": "video model",
                                            "size_gib": 1.5}])
            door = Onboarding(receipts.db_uri, receipts.data_dir, engine_loader=lambda: engine)
            recommendation = door.recommendation("local")
            self.assertEqual(len(recommendation["downloads_required"]), 1)
            self.assertEqual(engine.actions, [])
            result = door.confirm(OnboardingConfirm(mode="local", choice="tutorial", download_requested=True))
            self.assertEqual(result["downloads"]["status"], "source_required")
            self.assertEqual([action["action"] for action in engine.actions], ["apply"])

    def test_consented_url_items_start_downloads_only_after_confirmation(self):
        import tempfile

        from onboarding import Onboarding, OnboardingConfirm

        with tempfile.TemporaryDirectory() as tmp:
            receipts, _ = _onboarding(pathlib.Path(tmp))
            engine = FakeEngine(downloads=[{
                "capability_id": "cap.video", "name": "video model", "size_gib": 1.5,
                "url": "https://huggingface.co/example/model.safetensors",
                "dest_relpath": "video/model.safetensors",
            }])
            door = Onboarding(receipts.db_uri, receipts.data_dir, engine_loader=lambda: engine)
            door.recommendation("local")
            self.assertEqual(engine.actions, [])
            result = door.confirm(OnboardingConfirm(mode="local", choice="tutorial", download_requested=True))
            self.assertEqual(result["downloads"]["status"], "started")
            self.assertEqual([action["action"] for action in engine.actions], ["apply", "consent", "download"])

    def test_missing_engine_reports_unavailable_and_creates_no_downloads(self):
        import tempfile

        from onboarding import Onboarding, OnboardingConfirm

        with tempfile.TemporaryDirectory() as tmp:
            receipts, _ = _onboarding(pathlib.Path(tmp))
            door = Onboarding(receipts.db_uri, receipts.data_dir, engine_loader=lambda: None)
            recommendation = door.recommendation("local")
            self.assertEqual(recommendation["engine"], "unavailable")
            self.assertEqual(recommendation["downloads_required"], [])
            self.assertFalse(recommendation["downloads_started"])
            self.assertIn("onboarding.notice.engine_unavailable", recommendation["notice_keys"])
            result = door.confirm(OnboardingConfirm(mode="local", choice="skip", download_requested=True))
            self.assertEqual(result["downloads"]["status"], "unavailable")
            self.assertEqual(result["downloads"]["items"], [])
            self.assertEqual(result["next"], "services")
            leftovers = sorted(path.name for path in receipts.data_dir.iterdir()
                               if not path.name.startswith("receipts.sqlite3"))
            self.assertEqual(leftovers, [])
            self.assertFalse((receipts.data_dir / "adaptive-deployment").exists())


class TutorialAssetTests(unittest.TestCase):
    def load(self, name):
        return json.loads((TUTORIAL_DIR / name).read_text(encoding="utf-8"))

    def test_three_offline_depths_with_steps_and_flows(self):
        tutorial = self.load("tutorials.json")
        self.assertEqual(tutorial["schema"], "ls5-tutorial-v1")
        self.assertEqual(tutorial["locale"], "zh-Hant-TW")
        self.assertTrue(tutorial["offline"])
        depths = tutorial["depths"]
        self.assertEqual(sorted(depths), ["advanced", "quick", "standard"])
        for name, depth in depths.items():
            self.assertGreaterEqual(len(depth["steps"]), 4, name)
            for step in depth["steps"]:
                self.assertTrue(step["title"] and step["body"], name)
                self.assertGreaterEqual(len(step["flow"]), 3, name)
        self.assertTrue(any(step.get("fill") for step in depths["quick"]["steps"]))

    def test_tutorial_assets_stay_offline_and_use_product_name(self):
        for name in ("tutorials.json", "strings.zh-Hant-TW.json"):
            text = (TUTORIAL_DIR / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"https?://", name)
            self.assertNotIn("Clapperboard", text, name)
        for name in ("onboarding.js", "onboarding.css"):
            self.assertNotIn("Clapperboard", (ROOT / "web" / name).read_text(encoding="utf-8"), name)
        strings = self.load("strings.zh-Hant-TW.json")
        self.assertEqual(strings["locale"], "zh-Hant-TW")
        self.assertTrue(strings["source_locale"])
        self.assertTrue(any("拍板" in value for value in strings["entries"].values()))

    def test_tutorial_strings_cover_the_ten_locales(self):
        source = self.load("strings.zh-Hant-TW.json")
        keys = sorted(source["entries"])
        placeholders = re.compile(r"\{([A-Za-z0-9_]+)\}")
        han = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
        self.assertTrue(source["source_locale"])
        for locale in TUTORIAL_LOCALES:
            payload = self.load(f"strings.{locale}.json")
            self.assertEqual(payload["schema"], "ls5-tutorial-strings-v1", locale)
            self.assertEqual(payload["locale"], locale)
            self.assertFalse(payload["source_locale"], locale)
            self.assertEqual(sorted(payload["entries"]), keys, locale)
            for key, value in payload["entries"].items():
                self.assertEqual(sorted(placeholders.findall(value)),
                                 sorted(placeholders.findall(source["entries"][key])), (locale, key))
            if locale in {"en", "id", "ko"}:
                for key, value in payload["entries"].items():
                    self.assertIsNone(han.search(value.replace("拍板", "")), (locale, key))
        japanese = "".join(self.load("strings.ja.json")["entries"].values())
        self.assertTrue(any("\u3041" <= ch <= "\u30ff" for ch in japanese))

    def test_localised_tutorial_content_mirrors_the_source(self):
        source = self.load("tutorials.json")
        han = re.compile(r"[\u3400-\u9fff]")
        for path in sorted(TUTORIAL_DIR.glob("tutorials.*.json")):
            locale = path.stem.split(".", 1)[1]
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["locale"], locale)
            self.assertEqual(sorted(payload["depths"]), sorted(source["depths"]), locale)
            for depth, block in source["depths"].items():
                localised = payload["depths"][depth]
                self.assertEqual([s["id"] for s in localised["steps"]],
                                 [s["id"] for s in block["steps"]], (locale, depth))
                for src_step, tr_step in zip(block["steps"], localised["steps"]):
                    self.assertEqual(len(tr_step["body"]), len(src_step["body"]), (locale, src_step["id"]))
                    self.assertEqual(len(tr_step["flow"]), len(src_step["flow"]), (locale, src_step["id"]))
                    self.assertEqual(tr_step.get("mock"), src_step.get("mock"), (locale, src_step["id"]))
                    if "fill" in src_step:
                        self.assertEqual(sorted(tr_step["fill"]), sorted(src_step["fill"]), (locale, src_step["id"]))
                    if locale in {"en", "id", "ko"}:
                        line = " ".join([tr_step["title"], *tr_step["body"], *tr_step["flow"]])
                        self.assertIsNone(han.search(line.replace("拍板", "")), (locale, src_step["id"]))

    def test_new_ui_strings_are_centralised_and_complete(self):
        strings = self.load("strings.zh-Hant-TW.json")["entries"]
        frontend = (ROOT / "web" / "onboarding.js").read_text(encoding="utf-8")
        used = set(re.findall(r"t\('([^']+)'", frontend))
        used |= set(re.findall(r"'((?:onboarding|tutorial|guide)\.[a-z0-9_.]+)'", frontend))
        used |= DYNAMIC_KEYS
        for mode in ("local", "cloud", "hybrid"):
            used |= {f"onboarding.mode.{mode}", f"onboarding.mode.{mode}.desc"}
        for hint in ("shot_form", "services", "workflow", "episode", "queue"):
            used.add(f"guide.{hint}")
        self.assertEqual(sorted(used - set(strings)), [])
        self.assertEqual(sorted(set(strings) - used), [])
        for key, value in strings.items():
            self.assertEqual(value.strip(), value, key)
            self.assertNotIn("拍板（Clapperboard）", value, key)

    def test_no_display_name_regression_in_touched_files(self):
        for name in ("web/index.html", "web/home.js", "studio.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("拍板（Clapperboard）", text, name)
        index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/onboarding.js", index)
        self.assertIn("/onboarding.css", index)


class OnboardingHttpTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        from receipts import Receipts
        from studio import StudioServer

        # Windows 上 sqlite 檔可能仍被失敗測試的 traceback 持有；與本檔其他隔離實例一致放寬清理。
        self.directory = tempfile.TemporaryDirectory(prefix="ls5-onboarding-http-", ignore_cleanup_errors=True)
        self.addCleanup(self._cleanup_directory, self.directory)
        self.receipts = Receipts.open(pathlib.Path(self.directory.name) / "data")
        self.server = StudioServer(0, self.receipts)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.origin = self.server.origin

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=5)

    @staticmethod
    def _cleanup_directory(directory):
        for attempt in range(50):
            try:
                directory.cleanup()
                return
            except PermissionError:
                if attempt == 49:
                    raise
                time.sleep(0.1)

    def test_route_renders_and_serves_offline_assets(self):
        with urlopen(self.origin + "/", timeout=5) as response:
            self.assertEqual(response.status, 200)
            page = response.read().decode("utf-8")
        self.assertIn("/onboarding.js", page)
        self.assertIn("/onboarding.css", page)
        for path in ("/onboarding.js", "/onboarding.css", "/tutorial/tutorials.json",
                     "/tutorial/strings.zh-Hant-TW.json"):
            with urlopen(self.origin + path, timeout=5) as response:
                self.assertEqual(response.status, 200, path)
        code, payload = _http(self.origin, "/api/onboarding")
        self.assertEqual(code, 200)
        self.assertTrue(payload["first_run"])

    def test_skip_path_completes_and_starts_no_download(self):
        code, recommendation = _http(self.origin, "/api/onboarding/recommendation?mode=cloud")
        self.assertEqual(code, 200)
        self.assertEqual(recommendation["downloads_required"], [])
        self.assertFalse(recommendation["downloads_started"])
        deployment = self.receipts.data_dir / "adaptive-deployment"
        # 確認前零寫入：推薦只讀清冊與硬體，不建立部署狀態、不產生下載檔。
        self.assertFalse(deployment.exists())
        self.assertEqual(sorted(self.receipts.data_dir.rglob("*.part")), [])
        code, started = _http(self.origin, "/api/onboarding/progress", method="POST",
                              payload={"action": "welcome_started"})
        self.assertEqual(code, 200)
        self.assertEqual(started["state"]["welcome"], "started")
        code, _ = _http(self.origin, "/api/onboarding/confirm", method="POST", payload={})
        self.assertEqual(code, 422)
        code, result = _http(self.origin, "/api/onboarding/confirm", method="POST",
                             payload={"mode": "cloud", "choice": "skip", "download_requested": False})
        self.assertEqual(code, 200)
        self.assertEqual(result["next"], "services")
        self.assertEqual(result["downloads"]["status"], "not_requested")
        code, payload = _http(self.origin, "/api/onboarding")
        self.assertEqual(payload["state"]["welcome"], "done")
        self.assertEqual(payload["state"]["mode"], "cloud")
        self.assertFalse(payload["first_run"])
        # 確認後才由 W12 寫入所選模式的部署設定；仍不得有下載項目或續傳檔。
        config = json.loads((deployment / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["mode"], "cloud")
        self.assertEqual(sorted(path.name for path in deployment.rglob("*") if path.is_file()),
                         ["config.json", "deploy-state.json"])
        state = json.loads((deployment / "deploy-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["items"], {})
        self.assertEqual(state["consent"]["items"], [])
        self.assertEqual(sorted(self.receipts.data_dir.rglob("*.part")), [])
        with closing(sqlite3.connect(f"{self.receipts.db_uri}?mode=ro", uri=True)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("onboarding_state_v1", tables)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM onboarding_state_v1").fetchone()[0], 1)
            if "production_queue_v1" in tables:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM production_queue_v1").fetchone()[0], 0)
        # 既有 provider_settings_v1 的欄位與 revision CAS 不受首次設定影響。
        from provider_settings import ProviderSettings, ProviderUpdate
        settings = ProviderSettings(self.receipts.db_uri)
        before = settings.get()
        after = settings.update(ProviderUpdate(
            revision=before["revision"],
            providers={"comfy": {"enabled": True, "max_cost": 0}}))
        self.assertEqual(after["revision"], before["revision"] + 1)

    def test_invalid_recommendation_mode_is_rejected(self):
        code, _ = _http(self.origin, "/api/onboarding/recommendation?mode=mainframe")
        self.assertEqual(code, 422)

    def test_w12_engine_plan_is_used_and_downloads_stay_gated(self):
        import types

        from unittest.mock import patch

        downloads = [{
            "capability_id": "cap.video", "name": "video model", "size_gib": 1.5,
            "url": "https://huggingface.co/example/model.safetensors",
            "dest_relpath": "video/model.safetensors",
        }]
        engine = FakeEngine(downloads=downloads)
        module = types.ModuleType("production.adaptive_deploy")
        module.recommend_payload = engine.recommend_payload
        module.action_payload = engine.action_payload
        # W12 整合後真實模組已載入，sys.modules 置換不再生效；改替換伺服器持有的引擎載入器，
        # 才能驗到「確認前零下載、確認後才 apply/consent/download」。
        with patch.object(self.server.onboarding, "_engine_loader", lambda: module):
            code, recommendation = _http(self.origin, "/api/onboarding/recommendation?mode=local")
            self.assertEqual(code, 200)
            self.assertEqual(recommendation["engine"], "adaptive_deploy")
            self.assertEqual(len(recommendation["downloads_required"]), 1)
            self.assertFalse(recommendation["downloads_started"])
            self.assertEqual(engine.actions, [])
            code, result = _http(self.origin, "/api/onboarding/confirm", method="POST",
                                 payload={"mode": "local", "choice": "tutorial", "download_requested": True})
            self.assertEqual(code, 200)
            self.assertEqual(result["downloads"]["status"], "started")
            self.assertEqual([action["action"] for action in engine.actions], ["apply", "consent", "download"])


class IsolatedInstanceSmokeTests(unittest.TestCase):
    def test_loopback_smoke_with_port_zero_and_isolated_data_root(self):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="ls5-onboarding-smoke-", ignore_cleanup_errors=True) as tmp:
            process = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "studio.py"),
                 "--port", "0", "--data-dir", tmp],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", cwd=ROOT, text=True)
            try:
                origin = process.stdout.readline().strip()
                self.assertRegex(origin, r"^http://127\.0\.0\.1:\d+$")
                code, payload = _http(origin, "/api/onboarding")
                self.assertEqual(code, 200)
                self.assertTrue(payload["first_run"])
                deployment = pathlib.Path(tmp) / "adaptive-deployment"
                self.assertFalse(deployment.exists())
                code, result = _http(origin, "/api/onboarding/confirm", method="POST",
                                     payload={"mode": "hybrid", "choice": "tutorial"})
                self.assertEqual(code, 200)
                self.assertEqual(result["state"]["mode"], "hybrid")
                config = json.loads((deployment / "config.json").read_text(encoding="utf-8"))
                self.assertEqual(config["mode"], "hybrid")
                self.assertEqual(sorted(path.name for path in deployment.rglob("*") if path.is_file()),
                                 ["config.json", "deploy-state.json"])
                self.assertEqual(json.loads((deployment / "deploy-state.json").read_text(encoding="utf-8"))["items"], {})
                for path in ("/tutorial/tutorials.json", "/onboarding.js"):
                    with urlopen(origin + path, timeout=5) as response:
                        self.assertEqual(response.status, 200, path)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()


class BrowserRenderTests(unittest.TestCase):
    def test_first_run_panel_tutorial_and_offline_requests(self):
        import tempfile

        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:  # pragma: no cover - 由環境決定
            self.skipTest("playwright 未安裝")
            return

        with tempfile.TemporaryDirectory(prefix="ls5-onboarding-browser-", ignore_cleanup_errors=True) as tmp:
            process = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "studio.py"),
                 "--port", "0", "--data-dir", tmp],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", cwd=ROOT, text=True)
            try:
                origin = process.stdout.readline().strip()
                self.assertRegex(origin, r"^http://127\.0\.0\.1:\d+$")
                with sync_playwright() as playwright:
                    try:
                        browser = playwright.chromium.launch(channel="chrome")
                    except Exception as error:  # pragma: no cover - 由環境決定
                        self.skipTest(f"Chrome 無法啟動：{type(error).__name__}")
                        return
                    with browser:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        external = []
                        posts = []

                        def watch(request):
                            if not request.url.startswith(origin):
                                external.append(request.url)
                            if request.method == "POST":
                                posts.append(request.url)

                        page.on("request", watch)
                        page.goto(origin)
                        panel = page.locator("#onboarding-panel")
                        expect(panel).to_be_visible()
                        expect(panel).to_have_attribute("data-state", "welcome")
                        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
                        panel.get_by_role("button", name="開始教學", exact=True).click()
                        expect(panel).to_have_attribute("data-state", "mode")
                        page.locator("#onboarding-mode-cloud").check()
                        panel.get_by_role("button", name="查看建議", exact=True).click()
                        expect(panel).to_have_attribute("data-state", "recommend")
                        expect(panel).to_contain_text("確認前不會下載")
                        self.assertEqual([url for url in posts if not url.endswith("/api/onboarding/progress")], [])
                        panel.get_by_role("button", name="確認並開始", exact=True).click()
                        expect(panel).to_have_attribute("data-state", "done")
                        self.assertEqual(sum("/api/onboarding/confirm" in url for url in posts), 1)
                        dialog = page.locator("#tutorial-dialog")
                        expect(dialog).to_be_visible()
                        expect(dialog).to_contain_text("離線教學")
                        expect(dialog).to_contain_text("第 1／5 步")
                        dialog.get_by_role("button", name="下一步", exact=True).click()
                        expect(dialog).to_contain_text("第 2／5 步")
                        dialog.get_by_role("button", name="關閉", exact=True).click()
                        expect(dialog).not_to_be_visible()
                        hints = page.locator("[data-onboarding-hint]")
                        self.assertGreaterEqual(hints.count(), 2)
                        page.locator("#open-services").click()
                        services_dialog = page.locator("#services-dialog")
                        expect(services_dialog).to_be_visible()
                        services_hint = services_dialog.locator('[data-onboarding-hint="services"]')
                        expect(services_hint).to_have_count(1)
                        services_hint.get_by_role("button", name="略過", exact=True).click()
                        expect(services_hint).to_have_count(0)
                        services_dialog.get_by_role("button", name="關閉", exact=True).click()
                        page.locator("#open-onboarding").click()
                        expect(dialog).to_be_visible()
                        dialog.get_by_role("button", name="重開功能提示", exact=True).click()
                        dialog.get_by_role("button", name="關閉", exact=True).click()
                        page.locator("#open-services").click()
                        expect(page.locator('[data-onboarding-hint="services"]')).to_have_count(1)
                        self.assertEqual(external, [])
                        page.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()

    def test_skip_path_completes_and_opens_existing_configuration(self):
        import tempfile

        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:  # pragma: no cover - 由環境決定
            self.skipTest("playwright 未安裝")
            return

        with tempfile.TemporaryDirectory(prefix="ls5-onboarding-skip-", ignore_cleanup_errors=True) as tmp:
            process = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "studio.py"),
                 "--port", "0", "--data-dir", tmp],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", cwd=ROOT, text=True)
            try:
                origin = process.stdout.readline().strip()
                self.assertRegex(origin, r"^http://127\.0\.0\.1:\d+$")
                with sync_playwright() as playwright:
                    try:
                        browser = playwright.chromium.launch(channel="chrome")
                    except Exception as error:  # pragma: no cover - 由環境決定
                        self.skipTest(f"Chrome 無法啟動：{type(error).__name__}")
                        return
                    with browser:
                        page = browser.new_page(viewport={"width": 1280, "height": 900})
                        external = []
                        page.on("request", lambda request: external.append(request.url)
                                if not request.url.startswith(origin) else None)
                        page.goto(origin)
                        panel = page.locator("#onboarding-panel")
                        expect(panel).to_have_attribute("data-state", "welcome")
                        panel.get_by_role("button", name="跳過，直接設定", exact=True).click()
                        expect(panel).to_have_attribute("data-state", "mode")
                        page.locator("#onboarding-mode-local").check()
                        panel.get_by_role("button", name="查看建議", exact=True).click()
                        expect(panel).to_have_attribute("data-state", "recommend")
                        expect(panel).to_contain_text("確認前不會下載")
                        panel.get_by_role("button", name="確認並開始", exact=True).click()
                        expect(panel).to_have_attribute("data-state", "done")
                        expect(page.locator("#services-dialog")).to_be_visible()
                        page.locator("#services-dialog").get_by_role("button", name="關閉", exact=True).click()
                        expect(panel).to_contain_text("設定已保存")
                        self.assertEqual(external, [])
                        page.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()


if __name__ == "__main__":
    unittest.main()
