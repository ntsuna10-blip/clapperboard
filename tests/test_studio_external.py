import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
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

    def request(self, path="/", fields=None, headers=None, expected=200):
        data = urlencode(fields).encode("ascii") if fields is not None else None
        request = Request(self.base + path, data=data, headers=headers or {})
        try:
            response = self.opener.open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected)
            return response.read().decode("utf-8")

    def provider_form(self, page, provider):
        return next((form for form in re.findall(r"<form\b.*?</form>", page, re.S)
                     if 'action="/external/provider"' in form and f'value="{provider}"' in form), "")

    def test_presence_status_does_not_expose_credential(self):
        page = self.request()
        deepseek = self.provider_form(page, "deepseek")
        cloud = self.provider_form(page, "comfy-cloud")
        self.assertIn("金鑰已設定", deepseek)
        self.assertIn("尚未啟用", deepseek)
        self.assertIn("額度", deepseek)
        self.assertIn("已用", deepseek)
        self.assertIn("尚未設定金鑰", cloud)
        self.assertIn("credits", cloud)
        self.assertNotIn("studio-secret-needle", page)

    def test_external_configuration_requires_origin_and_token(self):
        before = work.manifest_path(self.work_id).read_bytes()
        fields = {"provider": "deepseek", "enabled": "1", "allow_transfer": "1",
                  "work_limit": "3.5", "day_limit": "2"}
        self.request("/external/provider", fields, expected=403)
        fields["token"] = self.server.token
        self.request("/external/provider", fields, headers={"Origin": "https://cross-site.invalid"}, expected=403)
        self.assertEqual(work.manifest_path(self.work_id).read_bytes(), before)

    def test_authorizes_only_the_selected_provider_and_preserves_director(self):
        before = director_providers.selection(work.manifest(self.work_id))
        fields = {"token": self.server.token, "provider": "deepseek", "enabled": "1",
                  "allow_transfer": "1", "work_limit": "3.5", "day_limit": "2"}
        page = self.request("/external/provider", fields, headers={"Origin": self.base})
        deepseek = self.provider_form(page, "deepseek")
        cloud = self.provider_form(page, "comfy-cloud")
        self.assertIn('name="allow_transfer" value="1" checked', deepseek)
        self.assertNotIn('name="allow_transfer" value="1" checked', cloud)
        self.assertRegex(deepseek, r'name="work_limit"[^>]+value="3\.5(?:0*)"')
        self.assertEqual(director_providers.selection(work.manifest(self.work_id)), before)

        del fields["allow_transfer"]
        page = self.request("/external/provider", fields)
        self.assertNotIn('name="allow_transfer" value="1" checked', self.provider_form(page, "deepseek"))

    def test_backend_selection_requires_cloud_authorization(self):
        selection = {"token": self.server.token, "backend": "comfy-cloud"}
        self.request("/external/backend", selection, expected=400)
        self.assertIn('<option value="local" selected>', self.request())

        self.request("/external/provider", {"token": self.server.token, "provider": "comfy-cloud",
                                           "enabled": "1", "allow_transfer": "1", "work_limit": "30",
                                           "day_limit": "20", "max_job_credits": "4"})
        page = self.request("/external/backend", selection)
        self.assertIn('<option value="comfy-cloud" selected>', page)
        self.assertRegex(self.provider_form(page, "comfy-cloud"), r'name="max_job_credits"[^>]+value="4"')
        page = self.request("/external/backend", selection | {"backend": "local"})
        self.assertIn('<option value="local" selected>', page)
        self.assertIn('name="allow_transfer" value="1" checked', self.provider_form(page, "comfy-cloud"))

    def test_page_shows_settled_and_reserved_usage(self):
        external_budget.configure(self.work_id, "deepseek", enabled=True, allow_transfer=True,
                                  work_limit="10", day_limit="10")
        spec = work.manifest(self.work_id)
        settled = external_budget.reserve(spec, "deepseek", "2")
        external_budget.settle(spec, "deepseek", settled, "1.25")
        external_budget.reserve(spec, "deepseek", "3")

        deepseek = self.provider_form(self.request(), "deepseek")
        self.assertIn("本作品已用 1.25 USD", deepseek)
        self.assertIn("今日（UTC）已用 1.25 USD", deepseek)
        self.assertIn("本作品保留 3 USD", deepseek)
