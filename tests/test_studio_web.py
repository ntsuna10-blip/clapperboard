"""Frontend asset, CSP, packaging, and API wiring tests for Studio SPA P2."""
from __future__ import annotations

import fnmatch
import re
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from clapperboard import studio, work

REPO_ROOT = Path(__file__).resolve().parent.parent
STUDIO_WEB = REPO_ROOT / "clapperboard" / "studio_web"


class TestStudioWebFrontend(unittest.TestCase):
    def test_package_data_covers_all_studio_web_files(self):
        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = pyproject["tool"]["setuptools"]["package-data"]["clapperboard"]
        pkg_root = REPO_ROOT / "clapperboard"
        files = [p.relative_to(pkg_root).as_posix() for p in STUDIO_WEB.rglob("*") if p.is_file()]
        self.assertTrue(files)
        for rel in files:
            with self.subTest(file=rel):
                self.assertTrue(
                    any(fnmatch.fnmatch(rel, pat) for pat in patterns),
                    f"{rel} is not covered by pyproject.toml package-data: {patterns}",
                )

    def test_all_studio_web_files_are_clean_utf8_and_strict_csp_safe(self):
        html_doc = (STUDIO_WEB / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<style", html_doc.lower())
        self.assertNotIn("style=", html_doc.lower())
        self.assertNotRegex(html_doc, r"<script(?![^>]*\bsrc=)[^>]*>")

        forbidden_js = (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write(",
            "eval(",
            "new Function(",
        )
        for path in STUDIO_WEB.rglob("*"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.relative_to(STUDIO_WEB).as_posix()):
                self.assertNotIn("\ufffd", text)
                self.assertIsNone(re.search(r"[\u4e00-\u9fff]\?|\?[\u4e00-\u9fff]", text))
                if path.suffix == ".js":
                    for token in forbidden_js:
                        self.assertNotIn(token, text)

    def test_new_spa_views_are_served_over_http_with_strict_csp(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(work, "ROOT", Path(folder)):
            with studio.StudioServer(None, 0) as server:
                runner = threading.Thread(target=server.serve_forever, daemon=True)
                runner.start()
                client = build_opener(ProxyHandler({}))
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    for rel in (
                        "/assets/views/stage_theater.js",
                        "/assets/views/stage_workflow.js",
                        "/assets/views/stage_review.js",
                        "/assets/views/stage_direct.js",
                        "/assets/views/workspace.js",
                        "/assets/views/lobby.js",
                        "/assets/styles/studio.css",
                        "/assets/styles/tokens.css",
                    ):
                        with self.subTest(asset=rel):
                            with client.open(base + rel, timeout=5) as resp:
                                body = resp.read().decode("utf-8")
                                self.assertEqual(resp.status, 200)
                                self.assertEqual(resp.headers["Cache-Control"], "no-store")
                                csp = resp.headers["Content-Security-Policy"]
                                self.assertIn("script-src 'self'", csp)
                                self.assertIn("style-src 'self'", csp)
                                self.assertNotIn("unsafe-inline", csp)
                                self.assertGreater(len(body), 100)
                finally:
                    server.shutdown()
                    runner.join(3)

    def test_theater_view_contract_and_no_high_frequency_polling(self):
        src = (STUDIO_WEB / "assets" / "views" / "stage_theater.js").read_text(encoding="utf-8")
        for needle in (
            "/theater/snapshot",
            "/theater/diff",
            "STALE",
            "MISSING",
            "OK",
            'p.set("frame"',
            'p.set("q"',
            'p.set("kind"',
            'p.set("ref"',
        ):
            self.assertIn(needle, src)
        self.assertNotIn("setPoller", src)
        self.assertNotIn("setInterval", src)

    def test_workflow_view_contract_operations_json_parse_and_preview_gate(self):
        src = (STUDIO_WEB / "assets" / "views" / "stage_workflow.js").read_text(encoding="utf-8")
        for needle in (
            "/workflow/preview",
            "/workflow/save",
            'p.set("class"',
            'p.set("catalog", "1")',
            'p.set("classes"',
            "JSON.parse",
            "val.unsupported",
            "val.errors",
            '"import"',
            '"batch"',
            '"add"',
            '"delete"',
            '"replace"',
            '"set"',
            '"unset"',
            '"connect"',
        ):
            self.assertIn(needle, src)

    def test_assets_fallback_locked_recovery_and_lobby_contracts(self):
        review_src = (STUDIO_WEB / "assets" / "views" / "stage_review.js").read_text(encoding="utf-8")
        self.assertIn("source_preview_url", review_src)
        self.assertIn("state_label", review_src)
        self.assertIn("已鎖定", review_src)

        direct_src = (STUDIO_WEB / "assets" / "views" / "stage_direct.js").read_text(encoding="utf-8")
        workspace_src = (STUDIO_WEB / "assets" / "views" / "workspace.js").read_text(encoding="utf-8")
        for src in (direct_src, workspace_src):
            self.assertIn("FALLBACK", src)
            self.assertIn("fallback", src)
            self.assertIn("receipt", src)
        self.assertIn("clearTakeParamsFromUrl", workspace_src)
        self.assertIn("stage_theater.js", workspace_src)
        self.assertIn("stage_workflow.js", workspace_src)

        lobby_src = (STUDIO_WEB / "assets" / "views" / "lobby.js").read_text(encoding="utf-8")
        self.assertIn("/settings/deps", lobby_src)
        self.assertIn("模型／依賴", lobby_src)
        self.assertIn("buildNewWorkForm", lobby_src)

    def test_workflow_p2b_restore_toolbar_and_recipes_contract(self):
        src = (STUDIO_WEB / "assets" / "views" / "stage_workflow.js").read_text(encoding="utf-8")
        for needle in (
            "/workflow/restore",
            "body.head = currentHead",
            "目前版本已變更",
            "previewRestore",
            "diffWorkflowGraphs",
            "wf-version-toolbar",
            "/workflow/recipes",
            "/workflow/recipe/apply",
            "/workflow/recipe/save",
            'rec.integrity === "OK"',
            "is-failed",
            "不可套用",
            "RECIPE_NAME_RE",
            "already exists with different operations",
            "isCatalogUnavailableError",
        ):
            self.assertIn(needle, src)

        css = (STUDIO_WEB / "assets" / "styles" / "studio.css").read_text(encoding="utf-8")
        for selector in (".wf-version-toolbar", ".restore-preview-box", ".recipe-item.is-failed"):
            self.assertIn(selector, css)

    def test_theater_p2b_saved_snapshots_dropdown_replaces_session_storage(self):
        src = (STUDIO_WEB / "assets" / "views" / "stage_theater.js").read_text(encoding="utf-8")
        self.assertNotIn("sessionStorage", src)
        for needle in (
            "saved_snapshots",
            "theater-snap-select",
            "選擇基準快照 (before)",
            "選擇對照快照 (after)",
            "FAILED · 校驗失敗",
            "integrity: FAILED",
        ):
            self.assertIn(needle, src)


if __name__ == "__main__":
    unittest.main()
