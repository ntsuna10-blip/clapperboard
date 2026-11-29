"""工作室首頁（方向 A）的真瀏覽器驗收：續作、原 ID、空白、首集草稿、精簡版、窄版。"""
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import Request, urlopen
from uuid import uuid4

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class HomeEntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ls4-home-")
        self.addCleanup(self._cleanup, directory)
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-B", str(ROOT / "studio.py"),
             "--port", "0", "--data-dir", directory.name],
            stdout=subprocess.PIPE, encoding="utf-8", cwd=ROOT,
        )
        self.addCleanup(process.stdout.close)
        self.addCleanup(self._stop, process)
        self.origin = process.stdout.readline().strip()
        self.assertRegex(self.origin, r"^http://127\.0\.0\.1:\d+$")

    @staticmethod
    def _cleanup(directory):
        for attempt in range(50):
            try:
                directory.cleanup()
                return
            except PermissionError:
                if attempt == 49:
                    raise
                time.sleep(0.1)

    @staticmethod
    def _stop(process):
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)

    def save(self, story, shot, prompt):
        operation_id = str(uuid4())
        payload = {"operation_id": operation_id, "snapshot": {
            "story": story, "shot": shot, "prompt": prompt,
            "variant": {"language": "繁體中文", "aspect_ratio": "16:9"}}}
        with urlopen(Request(self.origin + "/api/operations", json.dumps(payload).encode("utf-8"),
                             {"Content-Type": "application/json", "Origin": self.origin}), timeout=10) as response:
            self.assertEqual(response.status, 200)
        return operation_id

    def browse(self, check, viewport=None):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
            page = browser.new_page(viewport=viewport or {"width": 1280, "height": 900})
            writes = []
            page.on("request", lambda request: writes.append(request.url) if request.method != "GET" else None)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            check(page, writes)
            self.assertEqual(errors, [])

    def test_continue_last_shot_and_original_id_without_writes(self):
        from playwright.sync_api import expect

        self.save("測試故事：雨巷書店", "巷口遠景", "雨夜\n霓虹")
        latest = self.save("測試故事：雨巷書店", "兩人隔著書架對望", "暖光\n書架縫隙")

        def check(page, writes):
            page.goto(self.origin)
            home = page.locator("#home-view")
            expect(home).to_be_visible()
            expect(page.locator("#studio-window")).to_be_hidden()
            resume = page.locator("#home-resume")
            expect(resume).to_contain_text("兩人隔著書架對望")
            expect(page.locator("#home-stories")).to_contain_text("單鏡草稿 · 2 筆")
            resume.get_by_role("button", name="繼續編輯").click()
            expect(page.locator("#studio-window")).to_be_visible()
            expect(page.locator("#story")).to_have_value("測試故事：雨巷書店")
            expect(page.locator("#prompt")).to_have_value("暖光\n書架縫隙")
            expect(page.locator("#saved-operation")).to_have_text(latest)
            expect(page.locator("#story")).to_be_focused()
            self.assertIn("operation=" + latest, page.url)

            page.get_by_role("link", name="首頁", exact=True).click()
            expect(home).to_be_visible()
            search = page.get_by_label("搜尋故事、鏡頭或原操作 ID")
            search.fill(latest)
            search.press("Enter")
            expect(page.locator("#home-results")).to_contain_text("單鏡收據")
            unknown = "11111111-2222-4333-8444-555555555555"
            search.fill(unknown)
            search.press("Enter")
            expect(page.locator("#home-results")).to_contain_text("單鏡收據與製作佇列中查無")
            expect(page.locator("#home-results")).to_contain_text("不會重新送出")
            page.get_by_role("button", name="開新單鏡草稿").first.click()
            expect(page.locator("#studio-window")).to_be_visible()
            page.reload()
            expect(page.locator("#home-view")).to_be_visible()
            expect(page.locator("#home-resume")).to_contain_text("你上次開啟的鏡頭")
            self.assertEqual(writes, [])

        self.browse(check)

    def test_unsaved_draft_is_kept_unless_replaced(self):
        from playwright.sync_api import expect

        self.save("測試故事：燈塔郵差", "清晨燈塔", "清晨\n海風")

        def check(page, writes):
            page.goto(self.origin + "/#workspace-title")
            page.locator("#story").fill("我的未保存草稿")
            page.get_by_role("link", name="首頁", exact=True).click()
            page.locator("#home-stories").get_by_role("button", name="清晨燈塔").click()
            dialog = page.locator("#home-overwrite")
            expect(dialog).to_be_visible()
            dialog.get_by_role("button", name="保留目前草稿").click()
            expect(page.locator("#story")).to_have_value("我的未保存草稿")
            page.get_by_role("link", name="首頁", exact=True).click()
            page.locator("#home-stories").get_by_role("button", name="清晨燈塔").click()
            page.locator("#home-overwrite").get_by_role("button", name="改用這一鏡").click()
            expect(page.locator("#story")).to_have_value("測試故事：燈塔郵差")

            # 內容未改但選了參考圖：仍須確認，改用後清除，避免舊圖跟著保存到這一鏡。
            image = BytesIO()
            Image.new("RGB", (2, 2), "teal").save(image, "PNG")
            page.locator("#reference").set_input_files(
                files=[{"name": "ref.png", "mimeType": "image/png", "buffer": image.getvalue()}])
            page.get_by_role("link", name="首頁", exact=True).click()
            page.locator("#home-stories").get_by_role("button", name="清晨燈塔").click()
            expect(page.locator("#home-overwrite")).to_contain_text("清除已選的參考圖")
            page.locator("#home-overwrite").get_by_role("button", name="改用這一鏡").click()
            self.assertEqual(page.locator("#reference").evaluate("(input) => input.files.length"), 0)
            self.assertEqual(writes, [])

        self.browse(check)

    def test_empty_store_episode_draft_classic_and_narrow(self):
        from playwright.sync_api import expect

        def check(page, writes):
            page.goto(self.origin)
            expect(page.locator("#home-resume")).to_contain_text("還沒有保存的單鏡")
            expect(page.locator("#home-recent")).to_contain_text("還沒有保存過單鏡")
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            page.locator("#home-stories .home-shot").nth(8).click()
            expect(page.locator("#studio-window")).to_be_visible()
            self.assertTrue(page.locator("#shot").input_value().startswith("第 9 鏡"))
            expect(page.locator("#aspect")).to_have_value("9:16")
            expect(page.locator("#prompt")).to_have_value("")
            expect(page.locator("#home-loaded-note")).to_contain_text("尚未保存")

            page.goto(self.origin + "/?layout=classic")
            expect(page.locator("#studio-window")).to_be_visible()
            self.assertEqual(page.locator("#home-view").count(), 0)
            self.assertEqual(writes, [])

        self.browse(check, viewport={"width": 390, "height": 844})


if __name__ == "__main__":
    unittest.main()
