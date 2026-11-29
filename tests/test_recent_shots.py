from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from receipts import Receipts
from recent_shots import parse_limit

ROOT = Path(__file__).resolve().parents[1]


class RecentShotsHttpTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ls4-recent-")
        self.addCleanup(self._cleanup, directory)
        self.data_dir = Path(directory.name)
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-B", str(ROOT / "studio.py"),
             "--port", "0", "--data-dir", str(self.data_dir)],
            stdout=subprocess.PIPE, encoding="utf-8", cwd=ROOT,
        )
        self.addCleanup(process.stdout.close)
        self.addCleanup(self._stop, process)
        self.origin = process.stdout.readline().strip()
        self.assertRegex(self.origin, r"^http://127\.0\.0\.1:\d+$")
        self.db = self.data_dir / "receipts.sqlite3"

    @staticmethod
    def _cleanup(directory):
        # Windows 在程序結束後可能稍晚才釋放 SQLite 檔案控制代碼。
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

    def save(self, story, shot, prompt="雨夜\n巷口"):
        snapshot = {"story": story, "shot": shot,
                    "variant": {"language": "繁體中文", "aspect_ratio": "16:9"}}
        operation_id = str(uuid4())
        if prompt is None:  # 網頁保存必填提示詞；無提示詞的舊收據經 MCP 同一儲存層建立
            Receipts(self.db).prepare(operation_id, snapshot)
            return operation_id
        snapshot["prompt"] = prompt
        with urlopen(Request(self.origin + "/api/operations",
                             json.dumps({"operation_id": operation_id, "snapshot": snapshot}).encode("utf-8"),
                             {"Content-Type": "application/json", "Origin": self.origin}), timeout=10) as response:
            self.assertEqual(response.status, 200)
        return operation_id

    def get(self, query="", headers=None):
        with urlopen(Request(self.origin + "/api/operations" + query, headers=headers or {}), timeout=10) as response:
            return response.status, json.loads(response.read())

    def status_of(self, query, headers=None):
        with self.assertRaises(HTTPError) as caught:
            self.get(query, headers)
        caught.exception.close()
        return caught.exception.code

    def test_empty_store_lists_nothing(self):
        self.assertEqual(self.get("?recent=5"), (200, {"operations": [], "limit": 5}))

    def test_newest_first_with_story_grouping_and_excerpts(self):
        first = self.save("雨巷書店\n第一幕", "巷口遠景", prompt=None)
        second = self.save("燈塔郵差", "郵差踩上石階", prompt="清晨\n海風")
        third = self.save("雨巷書店\n第一幕", "小晴推門進店")
        status, body = self.get("?recent=2")
        self.assertEqual(status, 200)
        self.assertEqual([item["operation_id"] for item in body["operations"]], [third, second])
        newest = body["operations"][0]
        self.assertEqual(newest["status"], "BLOCKED")
        self.assertEqual(newest["reason_code"], "WORKFLOW_UNCONFIGURED")
        self.assertEqual(newest["story_excerpt"], "雨巷書店 第一幕")
        self.assertEqual(newest["shot_excerpt"], "小晴推門進店")
        self.assertEqual(newest["story_key"], hashlib.sha256("雨巷書店\n第一幕".encode()).hexdigest()[:16])
        self.assertTrue(newest["has_prompt"])
        self.assertFalse(newest["has_reference"])
        _, everything = self.get("")
        self.assertEqual(everything["limit"], 20)
        keys = {item["operation_id"]: item["story_key"] for item in everything["operations"]}
        self.assertFalse(next(i for i in everything["operations"] if i["operation_id"] == first)["has_prompt"])
        self.assertEqual(keys[first], keys[third])
        self.assertNotEqual(keys[first], keys[second])

    def test_listing_does_not_write(self):
        self.save("雨巷書店", "巷口遠景")
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        for _ in range(3):
            self.get("?recent=50")
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)

    def test_rejects_bad_limits_and_cross_site(self):
        for query in ("?recent=", "?foo=", "?recent=0", "?recent=51", "?recent=abc", "?recent=-1", "?recent=%EF%BC%91",
                      "?recent=1&recent=2", "?recent=1&q=x", "?other=1"):
            with self.subTest(query=query):
                self.assertEqual(self.status_of(query), 422)
        self.assertEqual(self.status_of("?recent=5", {"Sec-Fetch-Site": "cross-site"}), 403)

    def test_corrupt_receipt_is_storage_error(self):
        self.save("雨巷書店", "巷口遠景")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO shot_receipts (operation_id, receipt_json) VALUES (?, ?)",
                       (str(uuid4()), "{broken"))
        self.assertEqual(self.status_of("?recent=5"), 503)


class ParseLimitTests(unittest.TestCase):
    def test_bounds(self):
        self.assertEqual(parse_limit(None), 20)
        self.assertEqual(parse_limit("1"), 1)
        self.assertEqual(parse_limit("50"), 50)
        for raw in ("", "0", "51", "1000", " 5", "5.0", "٣"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_limit(raw)


if __name__ == "__main__":
    unittest.main()
