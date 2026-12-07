"""Tests for F1 (FFmpeg install path), F2 (Git demotion fallback, Blender one-click) and the Studio retry forms."""
from __future__ import annotations

import io
import os
import subprocess
import threading
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from clapperboard import diagnose, operational_knowledge as knowledge
from urllib.request import Request
from clapperboard.produce import sha256


class FFmpegInstallTests(unittest.TestCase):
    def test_install_unpacks_ffmpeg_and_probe_from_the_pinned_host(self):
        from clapperboard import dependencies, ffmpeg_tool

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "ffmpeg.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                for name, payload in (("ffmpeg.exe", b"ff"), ("ffprobe.exe", b"fp")):
                    bundle.writestr(f"ffmpeg-n8.1-latest-win64-gpl-8.1/bin/{name}", payload)
            dest = root / "runtime" / "ffmpeg"

            class Response(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            with patch.object(dependencies.urllib.request, "urlopen", return_value=Response(archive.read_bytes())):
                result = ffmpeg_tool.install(dest)
            self.assertTrue(result["installed"])
            self.assertFalse(result["reused"])
            self.assertTrue(ffmpeg_tool.installed(dest))
            source = (dest / "SOURCE.txt").read_text(encoding="utf-8")
            self.assertIn("BtbN/FFmpeg-Builds", source)
            self.assertIn("SHA-256", source)
            with patch.object(dependencies.urllib.request, "urlopen",
                              side_effect=AssertionError("must not download twice")):
                self.assertTrue(ffmpeg_tool.install(dest)["reused"])

    @unittest.skipUnless(os.name == "nt", "Windows SChannel fallback")
    def test_install_retries_certificate_failure_with_system_curl(self):
        import ssl
        from urllib.error import URLError
        from clapperboard import dependencies, ffmpeg_tool

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "runtime" / "ffmpeg"

            def curl(command, **kwargs):
                self.assertEqual(Path(command[0]), Path(os.environ["SystemRoot"]) / "System32/curl.exe")
                self.assertIn("--fail", command)
                self.assertNotIn("--insecure", command)
                part = Path(command[command.index("--output") + 1])
                self.assertEqual(part.name, "ffmpeg.zip.part")
                with zipfile.ZipFile(part, "w") as archive:
                    archive.writestr("ffmpeg/bin/ffmpeg.exe", b"ff")
                    archive.writestr("ffmpeg/bin/ffprobe.exe", b"fp")
                return subprocess.CompletedProcess(command, 0)

            problem = URLError(ssl.SSLCertVerificationError(1, "CERTIFICATE_VERIFY_FAILED"))
            with (patch.object(dependencies.urllib.request, "urlopen", side_effect=problem) as request,
                  patch.object(dependencies.subprocess, "run", side_effect=curl) as transfer,
                  patch.object(dependencies.time, "sleep", return_value=None) as sleep):
                result = ffmpeg_tool.install(dest)
            self.assertTrue(result["installed"])
            self.assertEqual(len(result["archive_sha256"]), 64)
            request.assert_called_once()
            transfer.assert_called_once()
            sleep.assert_not_called()

    def test_cli_reports_the_reason_instead_of_a_traceback(self):
        from clapperboard import ffmpeg_command

        with patch("clapperboard.ffmpeg_tool.install", side_effect=OSError("offline")), \
                patch("builtins.print") as printed:
            self.assertEqual(ffmpeg_command.main(["install"]), 1)
        self.assertIn("offline", printed.call_args.args[0])


class KnowledgeWithoutGitTests(unittest.TestCase):
    ROW = {"kind": "commit", "commit": "deadbeefcafe", "path": "knowledge/INDEX.md"}

    def test_commit_evidence_falls_back_to_the_recorded_file_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / "knowledge" / "INDEX.md"
            index.parent.mkdir()
            index.write_text("fixture\n", encoding="utf-8")
            source = self.ROW | {"sha256": sha256(index)}
            with patch.object(knowledge, "commit_id", side_effect=subprocess.SubprocessError("no git")):
                self.assertTrue(knowledge._verify_source(source, [root]))
                self.assertFalse(knowledge._verify_source(source | {"sha256": "0" * 64}, [root]))
                self.assertFalse(knowledge._verify_source(self.ROW, [root]))

    def test_git_file_evidence_falls_back_to_the_recorded_file_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / "knowledge" / "INDEX.md"
            index.parent.mkdir()
            index.write_text("fixture\n", encoding="utf-8")
            source = {"kind": "git-file", "commit": "deadbeefcafe", "path": "knowledge/INDEX.md",
                      "sha256": sha256(index)}
            with patch.object(knowledge, "commit_id", side_effect=subprocess.SubprocessError("no git")):
                self.assertTrue(knowledge._verify_source(source, [root]))


class DoctorRequiredTests(unittest.TestCase):
    def test_git_is_optional_and_ffmpeg_and_blender_stay_required(self):
        self.assertNotIn("git", diagnose.DOCTOR_REQUIRED)
        self.assertIn("ffmpeg", diagnose.DOCTOR_REQUIRED)
        self.assertIn("blender", diagnose.DOCTOR_REQUIRED)
        checks = {"ffmpeg": {"available": False}, "blender": {"available": True},
                  "git": {"available": False}, "runs": {"available": True},
                  "knowledge": {"available": True}, "comfyui": {"available": True},
                  "models": {"available": True}, "observed": {"available": True},
                  "sound": {"available": True}, "image_analysis": {"available": True},
                  "model_endpoint": {"available": False, "endpoint": "http://127.0.0.1:9"}}
        hints = diagnose.doctor_repairs(checks)
        self.assertTrue(any("ffmpeg install" in hint for hint in hints))
        self.assertTrue(any("不是必要元件" in hint for hint in hints))


class StudioRetryFormTests(unittest.TestCase):
    def setUp(self):
        from clapperboard import studio, studio_api, work

        self.studio, self.studio_api, self.work = studio, studio_api, work
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work_patch = patch.object(work, "ROOT", self.root)
        self.work_patch.start()
        self.addCleanup(self.work_patch.stop)
        work.new("sandbox", "Sandbox", "1", "320x192", 24)
        build_opener = __import__("urllib.request", fromlist=["build_opener"]).build_opener
        ProxyHandler = __import__("urllib.request", fromlist=["ProxyHandler"]).ProxyHandler
        self.server = studio.StudioServer(None, 0)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.opener = build_opener(ProxyHandler({}))
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def post(self, data):
        from urllib.error import HTTPError
        from urllib.parse import urlencode

        body = urlencode({"token": self.server.token} | data).encode()
        request = Request(self.base + "/api/dependencies", data=body,
                          headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            response = self.opener.open(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.read()

    def test_ffmpeg_and_blender_posts_start_the_shared_jobs(self):
        from clapperboard import dependencies

        with patch.object(dependencies, "start") as start:
            status, body = self.post({"action": "install-ffmpeg"})
            self.assertEqual(status, 200)
            self.assertIn("FFmpeg".encode(), body)
            start.assert_called_once_with(dependencies.install_ffmpeg)
            start.reset_mock()
            status, _ = self.post({"action": "install-blender"})
            self.assertEqual(status, 400)
            start.assert_not_called()
            status, _ = self.post({"action": "install-blender", "consent": "yes"})
            self.assertEqual(status, 200)
            start.assert_called_once_with(dependencies.install_blender)

    def test_setup_panel_offers_ffmpeg_retry_and_blender_one_click(self):
        info = {"comfyui": {"available": False, "found": [], "install": {}}, "capabilities": {},
                "models_root": "C:/models", "model_folder_choices": [],
                "image_analysis": {"available": True}, "ffmpeg_job": {"state": "failed", "error": "offline"}}
        with patch.object(self.studio_api, "SETUP_CAPABILITIES", {}), \
                patch.object(self.studio_api, "FIRST_FILM_CAPABILITIES", ()), \
                patch("clapperboard.produce.FFMPEG", self.root / "absent" / "ffmpeg.exe"), \
                patch("clapperboard.produce.FFPROBE", self.root / "absent" / "ffprobe.exe"), \
                patch("clapperboard.tool_paths.blender_path", return_value=Path("missing-blender.exe")):
            payload = self.studio_api.setup_payload(info)
        self.assertFalse(payload["tools"]["ffmpeg"]["available"])
        self.assertFalse(payload["tools"]["blender"]["available"])
        self.assertEqual(payload["jobs"]["ffmpeg"]["error"], "offline")


if __name__ == "__main__":
    unittest.main()
