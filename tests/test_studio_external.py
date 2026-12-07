import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from clapperboard import director_providers, external_budget, studio, work


class TestStudioExternal(unittest.TestCase):
    work_id = "night-lantern"

    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="studio-external-")
        self.addCleanup(root.cleanup)
        scope = patch.object(work, "ROOT", Path(root.name))
        scope.start()
        self.addCleanup(scope.stop)
        credentials = patch.dict(os.environ, {"DEEPSEEK_API_KEY": "studio-secret-needle", "COMFY_CLOUD_API_KEY": ""})
        credentials.start()
        self.addCleanup(credentials.stop)
        work.new(self.work_id, "Lantern at night", "0.5", "64x48", 24)
        self.server = studio.StudioServer(self.work_id, 0)
        self.addCleanup(self.server.server_close)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def request_json(self, path, payload=None, headers=None, expected=200):
        hdrs = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        request = Request(self.base + path, data=data, headers=hdrs)
        try:
            response = self.opener.open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected)
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    def work_external(self):
        return self.request_json(f"/api/works/{self.work_id}")["external"]

    def test_presence_status_does_not_expose_credential(self):
        raw_text = json.dumps(self.request_json(f"/api/works/{self.work_id}"), ensure_ascii=False)
        ext = json.loads(raw_text)["external"]
        deepseek = ext["providers"]["deepseek"]
        cloud = ext["providers"]["comfy-cloud"]
        self.assertTrue(deepseek["available"])
        self.assertFalse(deepseek["enabled"])
        self.assertFalse(cloud["available"])
        self.assertEqual(cloud["currency"], "credits")
        self.assertNotIn("studio-secret-needle", raw_text)

    def test_external_configuration_requires_origin_and_token(self):
        before = work.manifest_path(self.work_id).read_bytes()
        fields = {"provider": "deepseek", "enabled": True, "allow_transfer": True,
                  "work_limit": "3.5", "day_limit": "2"}
        self.request_json(f"/api/works/{self.work_id}/external/provider", fields, expected=403)
        self.request_json(
            f"/api/works/{self.work_id}/external/provider",
            fields | {"token": self.server.token},
            headers={"Origin": "https://cross-site.invalid"},
            expected=403,
        )
        self.assertEqual(work.manifest_path(self.work_id).read_bytes(), before)

    def test_authorizes_only_the_selected_provider_and_preserves_director(self):
        before = director_providers.selection(work.manifest(self.work_id))
        fields = {"provider": "deepseek", "enabled": True, "allow_transfer": True,
                  "work_limit": "3.5", "day_limit": "2"}
        self.request_json(
            f"/api/works/{self.work_id}/external/provider",
            fields,
            headers={"Origin": self.base, "X-Studio-Token": self.server.token},
        )
        ext = self.work_external()
        self.assertTrue(ext["providers"]["deepseek"]["allow_transfer"])
        self.assertFalse(ext["providers"]["comfy-cloud"]["allow_transfer"])
        self.assertEqual(float(ext["providers"]["deepseek"]["work_limit"]), 3.5)
        self.assertEqual(director_providers.selection(work.manifest(self.work_id)), before)

        self.request_json(
            f"/api/works/{self.work_id}/external/provider",
            fields | {"allow_transfer": False},
            headers={"X-Studio-Token": self.server.token},
        )
        self.assertFalse(self.work_external()["providers"]["deepseek"]["allow_transfer"])

    def test_backend_selection_requires_cloud_authorization(self):
        self.request_json(
            f"/api/works/{self.work_id}/external/backend",
            {"backend": "comfy-cloud"},
            headers={"X-Studio-Token": self.server.token},
            expected=400,
        )
        self.assertEqual(self.work_external()["backend"], "local")

        self.request_json(
            f"/api/works/{self.work_id}/external/provider",
            {"provider": "comfy-cloud", "enabled": True, "allow_transfer": True,
             "work_limit": "30", "day_limit": "20", "max_job_credits": "4"},
            headers={"X-Studio-Token": self.server.token},
        )
        self.request_json(
            f"/api/works/{self.work_id}/external/backend",
            {"backend": "comfy-cloud"},
            headers={"X-Studio-Token": self.server.token},
        )
        ext = self.work_external()
        self.assertEqual(ext["backend"], "comfy-cloud")
        self.assertEqual(float(ext["providers"]["comfy-cloud"]["max_job_credits"]), 4.0)

        self.request_json(
            f"/api/works/{self.work_id}/external/backend",
            {"backend": "local"},
            headers={"X-Studio-Token": self.server.token},
        )
        ext = self.work_external()
        self.assertEqual(ext["backend"], "local")
        self.assertTrue(ext["providers"]["comfy-cloud"]["allow_transfer"])

    def test_page_shows_settled_and_reserved_usage(self):
        external_budget.configure(self.work_id, "deepseek", enabled=True, allow_transfer=True,
                                  work_limit="10", day_limit="10")
        spec = work.manifest(self.work_id)
        settled = external_budget.reserve(spec, "deepseek", "2")
        external_budget.settle(spec, "deepseek", settled, "1.25")
        external_budget.reserve(spec, "deepseek", "3")

        deepseek = self.work_external()["providers"]["deepseek"]
        self.assertEqual(deepseek["work_used"], "1.25")
        self.assertEqual(deepseek["day_used"], "1.25")
        self.assertEqual(deepseek["work_reserved"], "3")
        self.assertEqual(deepseek["currency"], "USD")


if __name__ == "__main__":
    unittest.main()
