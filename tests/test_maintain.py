import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import maintain, operational_knowledge


class WhitelistTests(unittest.TestCase):
    def test_plan_accepts_only_the_named_safe_commands(self):
        plan = maintain.validate_plan({
            "summary": "檢查端點", "diagnosis": "模型未啟動",
            "steps": [{"command": "doctor", "args": [], "reason": "確認整體狀態"}],
            "verify": [{"command": "capability-show", "args": ["qwen4-art-review"], "reason": "核對能力"}]})
        self.assertEqual(plan["steps"][0]["argv"], ["doctor"])
        self.assertEqual(plan["verify"][0]["argv"], ["capability", "show", "qwen4-art-review"])

    def test_plan_rejects_shell_downloads_and_relative_paths(self):
        base = {"summary": "x", "diagnosis": "y", "verify": []}
        for step in (
            {"command": "shell", "args": ["rm", "-rf", "/"], "reason": "bad"},
            {"command": "dependencies-set-models", "args": ["relative/path"], "reason": "bad"},
            {"command": "dependencies-set-models", "args": ["D:/LS5"], "reason": "readonly"},
            {"command": "status", "args": ["../escape"], "reason": "bad id"},
            {"command": "repair-find", "args": ["--url"], "reason": "flag injection"},
        ):
            with self.subTest(step=step), self.assertRaises(ValueError):
                maintain.validate_plan(base | {"steps": [step]})

    def test_comfyui_path_requires_main_py(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                maintain._argv_dependencies_comfyui([temp])
            (Path(temp) / "main.py").write_text("", encoding="utf-8")
            self.assertEqual(maintain._argv_dependencies_comfyui([temp])[:2],
                             ["dependencies", "use-comfyui"])
            self.assertEqual(maintain._argv_dependencies_models([temp])[:2],
                             ["dependencies", "set-models"])


class PlanAndApprovalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.root = root
        self.patch = patch.multiple(maintain, ROOT=root, RUNS=root / "runs" / "maintain")
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def session(self, layer="A", state="planned"):
        session = maintain.create_session(layer, "測試問題")
        session["plan"] = maintain.validate_plan({
            "summary": "修復", "diagnosis": "設定錯誤",
            "steps": [{"command": "doctor", "args": [], "reason": "檢查"}],
            "verify": [{"command": "doctor", "args": [], "reason": "複查"}]})
        session["state"] = state
        session["updated_at"] = maintain._now()
        maintain._write_json(maintain._session_path(session["id"]) / "session.json", session)
        return session

    def test_layer_a_executes_only_after_approval(self):
        session = self.session()
        self.assertEqual(maintain.load_session(session["id"])["state"], "planned")
        self.assertFalse((maintain._session_path(session["id"]) / "steps").exists())
        calls = []

        def fake_run(argv, *, cwd, timeout=600):
            calls.append(argv)
            return {"argv": argv, "returncode": 0, "seconds": 0.1, "stdout": "ok", "stderr": ""}

        with patch.object(maintain, "_run_cli", side_effect=fake_run):
            approved = maintain.approve(session["id"], actor="tester")
        self.assertEqual(calls, [["doctor"], ["doctor"]])
        self.assertEqual(approved["state"], "done")
        receipt = json.loads((maintain._session_path(session["id"]) / "receipt.json").read_bytes())
        self.assertEqual(receipt["schema"], maintain.RECEIPT_SCHEMA)
        self.assertEqual(receipt["session"]["approved_by"], "tester")
        self.assertEqual(len(receipt["steps"]), 2)

    def test_layer_a_stops_on_the_first_failed_step(self):
        session = self.session()
        calls = []

        def fake_run(argv, *, cwd, timeout=600):
            calls.append(argv)
            return {"argv": argv, "returncode": 1, "seconds": 0.1, "stdout": "", "stderr": "boom"}

        with patch.object(maintain, "_run_cli", side_effect=fake_run):
            failed = maintain.approve(session["id"], actor="tester")
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(calls, [["doctor"]])
        self.assertIn("步驟失敗", failed["error"])

    def test_plan_request_uses_the_strata_json_schema(self):
        info = {"endpoint": "http://127.0.0.1:18089/v1/chat/completions",
                "token": "secret", "model": maintain.strata_runtime.MODEL}
        content = json.dumps({"summary": "s", "diagnosis": "d",
                              "steps": [{"command": "doctor", "args": [], "reason": "r"}],
                              "verify": []}, ensure_ascii=False)
        reply = {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 12}}
        with patch.object(maintain.ai_review, "post_chat", return_value=reply) as post:
            plan, usage = maintain._request_plan("問題", {"doctor": {}}, info)
        self.assertEqual(plan["steps"][0]["command"], "doctor")
        self.assertEqual(usage["total_tokens"], 12)
        body = post.call_args.args[1]
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual(post.call_args.kwargs["api_key"], "secret")

    def test_plan_request_rejects_an_unknown_command(self):
        info = {"endpoint": "http://127.0.0.1:18089/v1/chat/completions",
                "token": "secret", "model": maintain.strata_runtime.MODEL}
        content = json.dumps({"summary": "s", "diagnosis": "d",
                              "steps": [{"command": "shell", "args": ["x"], "reason": "r"}],
                              "verify": []})
        with patch.object(maintain.ai_review, "post_chat",
                          return_value={"choices": [{"message": {"content": content}}]}):
            with self.assertRaises(ValueError):
                maintain._request_plan("問題", {}, info)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.root = root
        self.patch = patch.multiple(maintain, ROOT=root, RUNS=root / "runs" / "maintain")
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_reuses_a_healthy_owned_endpoint_without_a_new_lease(self):
        maintain._write_server({"port": 18089, "endpoint": "http://127.0.0.1:18089/v1/chat/completions",
                                "token": "tok", "model": maintain.strata_runtime.MODEL,
                                "max_context": 32768, "owner": "x"})
        with (patch.object(maintain, "_health", return_value={"reachable": True, "loaded": True}),
              patch.object(maintain.strata_runtime, "server") as server):
            with maintain.model_server(self.root) as info:
                self.assertFalse(info["started"])
                self.assertEqual(info["token"], "tok")
        server.assert_not_called()

    def test_refuses_a_port_owned_by_another_program(self):
        with patch.object(maintain, "_server_state", return_value=None), \
                patch.object(maintain, "_port_busy", return_value=True):
            with self.assertRaises(maintain.MaintainError):
                with maintain.model_server(self.root):
                    pass

    def test_qwen_environment_uses_the_v1_base_url(self):
        env = maintain.qwen_environment({
            "endpoint": "http://127.0.0.1:18089/v1/chat/completions",
            "token": "secret", "model": "m"})
        self.assertEqual(env["OPENAI_BASE_URL"], "http://127.0.0.1:18089/v1")
        self.assertEqual(env["OPENAI_API_KEY"], "secret")
        self.assertEqual(env["OPENAI_MODEL"], "m")

    def test_qwen_prompt_is_delivered_on_stdin_without_truncation(self):
        import subprocess

        prompt = "# task\n\nline two\nline three"
        with (patch.object(maintain.shutil, "which", return_value="qwen"),
              patch.object(maintain.subprocess, "run",
                           return_value=subprocess.CompletedProcess([], 0)) as run):
            maintain.run_qwen(self.root, prompt, {
                "endpoint": "http://127.0.0.1:18089/v1/chat/completions",
                "token": "t", "model": "m"}, self.root / "qwen.log")
        argv = run.call_args.args[0]
        self.assertNotIn("-p", argv)
        self.assertEqual(run.call_args.kwargs["input"], prompt.encode("utf-8"))


class CapabilityReadinessTests(unittest.TestCase):
    def row(self, status="OK", resolver=None, stale=None):
        return {"id": "capability:x", "status": status, "stale_sources": stale or [],
                "resolver": resolver or {}}

    def test_ready_requires_verified_sources_and_one_ready_resolver(self):
        self.assertTrue(operational_knowledge.capability_readiness(self.row())["ready"])
        self.assertFalse(operational_knowledge.capability_readiness(
            self.row(status="STALE"))["ready"])
        blocked = {"a": {"status": "BLOCKED", "ready": False, "blockers": []}}
        self.assertFalse(operational_knowledge.capability_readiness(
            self.row(resolver=blocked))["ready"])
        ready = {"a": {"status": "READY", "ready": True}}
        self.assertTrue(operational_knowledge.capability_readiness(self.row(resolver=ready))["ready"])


class AgentRecordTests(unittest.TestCase):
    def test_qwen_usage_reads_the_json_event_array(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "qwen.log"
            log.write_text(json.dumps([
                {"type": "system", "subtype": "init"},
                {"type": "result", "subtype": "success",
                 "usage": {"input_tokens": 20, "output_tokens": 3, "total_tokens": 23}}]),
                encoding="utf-8")
            self.assertEqual(maintain._qwen_usage(log)["total_tokens"], 23)

    def test_agent_receipt_is_written_even_when_qwen_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cwd = root / "work"
            cwd.mkdir()
            with patch.multiple(maintain, ROOT=root, RUNS=root / "runs" / "maintain"), \
                    patch.object(maintain, "model_server") as server, \
                    patch.object(maintain, "run_qwen",
                                 return_value={"returncode": 1, "seconds": 0.1,
                                               "usage": {}, "log": root / "x.log"}):
                server.return_value.__enter__.return_value = {
                    "endpoint": "http://127.0.0.1:18089/v1/chat/completions", "token": "t",
                    "model": "m", "max_context": 32768, "started": True}
                with patch.object(maintain, "record_agent_run") as record:
                    receipt = maintain.agent(cwd, "do it")
        self.assertFalse(receipt["success"])
        record.assert_called_once()


class StudioMaintainApiTests(unittest.TestCase):
    def setUp(self):
        from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler
        from clapperboard import studio
        import threading

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        self.studio = studio
        self.info = {"available": False, "detail": "本地模型未啟動", "model": "m",
                     "endpoint": "http://127.0.0.1:18089/v1/chat/completions",
                     "context": {"max_context": None, "prefill": 4096},
                     "gpu": {"state": "free"}, "queue": {"active_sessions": 0, "active": []},
                     "start_command": "python -m clapperboard maintain serve", "sessions": []}
        self.server = studio.StudioServer(None, 0)
        self.addCleanup(self.server.server_close)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.client = build_opener(ProxyHandler({}), NoRedirect())

    def post(self, path, form, headers=None):
        from urllib.parse import urlencode
        from urllib.request import Request

        request = Request(self.base + path, data=urlencode(form).encode(), method="POST",
                          headers={"Content-Type": "application/x-www-form-urlencoded",
                                   **(headers or {})})
        try:
            with self.client.open(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except Exception as exc:
            return getattr(exc, "code", None), getattr(exc, "headers", {}), b""

    def test_status_api_and_panel_name_the_missing_local_model(self):
        with patch.object(maintain, "status", return_value=self.info):
            with self.client.open(self.base + "/api/maintain/status", timeout=5) as response:
                payload = json.loads(response.read())
            with self.client.open(self.base + "/", timeout=5) as response:
                page = response.read().decode("utf-8")
        self.assertFalse(payload["available"])
        self.assertEqual(payload["start_command"], "python -m clapperboard maintain serve")
        self.assertIn("本地模型未啟動", page)
        self.assertIn("python -m clapperboard maintain serve", page)
        self.assertIn("/api/maintain/sessions", page)

    def test_session_creation_and_actions_require_the_studio_token(self):
        fake = {"id": "20261206-120000-abcdef", "layer": "A", "state": "created"}
        with patch.object(maintain, "status", return_value=self.info), \
                patch.object(maintain, "start_session", return_value=fake) as start, \
                patch.object(maintain, "approve_async") as approve, \
                patch.object(maintain, "reject_async") as reject:
            status, _, _ = self.post("/api/maintain/sessions",
                                     {"token": "bad", "layer": "A", "problem": "x"})
            self.assertEqual(status, 403)
            start.assert_not_called()
            status, headers, _ = self.post("/api/maintain/sessions",
                                           {"token": self.server.token, "layer": "A", "problem": "x"})
            self.assertEqual(status, 303)
            self.assertIn("maintain=" + fake["id"], headers["Location"])
            status, _, _ = self.post(
                f"/api/maintain/sessions/{fake['id']}/approve", {"token": self.server.token})
            self.assertEqual(status, 303)
            approve.assert_called_once_with(fake["id"], actor="studio")
            status, _, _ = self.post(
                f"/api/maintain/sessions/{fake['id']}/reject", {"token": self.server.token})
            self.assertEqual(status, 303)
            reject.assert_called_once_with(fake["id"], actor="studio")

    def test_session_api_reports_plan_diff_tests_and_receipt(self):
        fake = {"id": "20261206-120000-abcdef", "layer": "B", "state": "awaiting_approval",
                "problem": "修補", "plan": None, "diff": {"files": ["a.py"], "sha256": "x"},
                "tests": {"passed": True, "tests": 3, "seconds": 1, "output_tail": "OK"},
                "step_receipts": [], "receipt": {"sha256": "y"}}
        with patch.object(maintain, "public_session", return_value=fake):
            with self.client.open(
                    self.base + "/api/maintain/sessions/20261206-120000-abcdef", timeout=5) as response:
                payload = json.loads(response.read())
        self.assertEqual(payload["tests"]["passed"], True)
        self.assertEqual(payload["diff"]["files"], ["a.py"])


    def test_panel_renders_plan_diff_tests_and_decisions(self):
        fake = {"id": "20261206-120000-abcdef", "layer": "B", "state": "awaiting_approval",
                "problem": "修補", "error": None,
                "plan": {"summary": "s", "diagnosis": "d",
                         "steps": [{"command": "doctor", "args": [], "reason": "r"}], "verify": []},
                "step_receipts": [], "diff": {"files": ["a.py"], "sha256": "x"},
                "tests": {"passed": True, "tests": 687, "seconds": 338, "output_tail": "OK"},
                "commit": None, "receipt": {"sha256": "y"}}
        with (patch.object(maintain, "status", return_value=self.info),
              patch.object(maintain, "public_session", return_value=fake),
              patch.object(maintain, "artifact", return_value=b"diff --git a/a.py")):
            page = self.studio.home_page("fixture-token", (), fake["id"])
        for needle in ("本地維護", "程式差異", "全套測試", "核准", "拒絕", "收據 JSON"):
            self.assertIn(needle, page)


if __name__ == "__main__":
    unittest.main()
