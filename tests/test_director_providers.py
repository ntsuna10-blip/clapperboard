import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from importlib.metadata import EntryPoint, EntryPoints
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from clapperboard import (ai_review, director, director_providers as providers, director_receipts,
                          plan_fit, plugins, produce, scene_plan, work)
from clapperboard.__main__ import main
from test_director import model_plan


DEFAULT_DELEGATES = [{"provider": providers.HTTP, "tasks": [
    "formatting", "non_art_edit", "prompt_conversion", "retrieval", "scene_plan", "structured_repair",
]}]


class TestDirectorProviders(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = patch.object(work, "ROOT", Path(folder.name))
        root.start()
        self.addCleanup(root.stop)

    def command(self, *args):
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(args), 0)
        return json.loads(stdout.getvalue())

    def create(self, *args, default=False):
        if not default and "--director" not in args:
            args = (*args, "--director", "antigravity")
        return self.command("new", "lantern", "--premise", "A lantern floats", "--duration", "1",
                            "--size", "64x48", "--fps", "24", *args)

    def test_new_defaults_and_versioned_switch_preserve_existing_work(self):
        created = self.create(default=True)
        self.assertNotIn("mode", created["director"])
        self.assertEqual(created["director"]["provider"], providers.BASALT)
        self.assertEqual(created["director"]["revision"], 1)
        self.assertFalse(created["director"].get("delegates"))
        self.assertIn("openai-compatible", created["director_choices"])
        path = Path(created["manifest"])
        spec = work.manifest("lantern")
        previous = self.command("director", "status", "lantern")
        self.assertEqual(set(previous["task_providers"].values()), {providers.BASALT})
        spec["art_direction"] = {"palette": "navy", "locked": True}
        spec["production"]["scene_plan"] = "locked.json"
        produce.write_json(path, spec)
        before = path.read_bytes()
        with providers.active("lantern"), self.assertRaises(produce.ProduceError):
            providers.use("lantern", "codex")
        self.assertEqual(path.read_bytes(), before)
        changed = providers.use("lantern", "codex")
        self.assertEqual(changed["director"]["revision"], 2)
        self.assertEqual(changed["director"]["provider"], "codex")
        self.assertEqual(changed["director"]["delegates"], DEFAULT_DELEGATES)
        self.assertEqual(changed["history"][0]["director"], created["director"])
        self.assertEqual(work.render_spec(work.manifest("lantern")), work.render_spec(spec))
        self.assertEqual(providers.use("lantern", "codex"), changed)

    def test_basalt_routes_delegated_production_tasks_without_switching_primary(self):
        from clapperboard import local_art_review

        self.create()
        for task in ("revise", "vision", "edit_advice"):
            state = self.command("director", "delegate", "lantern", task, providers.BASALT)
            self.assertEqual(state["task_providers"][task], providers.BASALT)
            self.assertEqual(state["director"]["provider"], "antigravity")
        self.assertEqual(state["task_providers"]["direct"], "antigravity")
        image = work.ROOT / "shot.png"
        image.write_bytes(b"mock image transport")
        with patch.object(local_art_review, "plan", return_value={"answer": "Observe the subject."}) as plan:
            for task in ("vision", "edit_advice"):
                report = providers.consult("lantern", task, "Review this shot", images=[image])
                self.assertEqual(plan.call_args.args[0], task)
                self.assertEqual(report["provenance"]["name"], providers.BASALT)
                self.assertEqual(report["director"]["delegates"][0]["task"], task)
        session = providers.Session(work.manifest("lantern"))
        with (patch.object(local_art_review, "plan", side_effect=providers.ProviderUnavailable("GPU busy")),
              patch.object(providers, "agent_command") as primary):
            with self.assertRaisesRegex(providers.ProviderUnavailable, "GPU busy"):
                session.perform("revise", {"messages": []}, {})
            primary.assert_not_called()
        state = providers.set_delegate("lantern", "vision")
        self.assertEqual(state["task_providers"]["vision"], "antigravity")

    def test_new_supports_explicit_providers_without_mode(self):
        for provider in (providers.BASALT, providers.HTTP, "codex", "claude", "antigravity"):
            with self.subTest(provider=provider):
                selected = providers.initial(provider)
                self.assertEqual(selected["provider"], provider)
                self.assertNotIn("mode", selected)
                expected = [] if provider in (providers.BASALT, providers.HTTP) else DEFAULT_DELEGATES
                self.assertEqual(selected.get("delegates", []), expected)

    def test_explicit_art_advisor_uses_compiled_rubric_and_preserves_primary(self):
        from clapperboard import context_compile

        path = Path(self.create(default=True)["manifest"])
        before = path.read_bytes()
        rubric = {"ref": "lesson:fixture", "status": "VERIFIED_RUBRIC", "conclusion": "Compare silhouettes."}
        with (
            patch.object(context_compile, "compile_context", return_value={"context": {"evidence": [rubric]}}),
            patch.object(providers, "agent_command", return_value=["fake-agy"]),
            patch.object(providers, "cli_run", return_value="fake version"),
            patch.object(providers, "agent_plan", return_value={"answer": "Compare the silhouettes."}) as plan,
        ):
            report = providers.consult("lantern", "art_brief_answer", "How should the silhouettes read?",
                                       advisor="antigravity")
        self.assertEqual(json.loads(plan.call_args.args[1]["messages"][1]["content"])["verified_rubric"], [rubric])
        self.assertTrue(report["advisory_only"])
        self.assertEqual(report["director"]["provider"]["name"], providers.BASALT)
        self.assertEqual(report["provenance"]["name"], "antigravity")
        self.assertEqual(path.read_bytes(), before)

    def test_use_explicitly_enables_the_selected_director_without_starting_it(self):
        self.create("--director", "antigravity")
        with patch.object(providers, "cli_run") as launch:
            result = self.command("director", "use", "lantern", "antigravity", "--enable")
            self.assertEqual(result["director"]["revision"], 2)
            self.assertEqual(result["task_providers"]["scene_plan"], providers.HTTP)
            self.assertTrue(work.manifest("lantern")["director"]["providers"]["antigravity"]["enabled"])
            self.assertEqual(self.command("director", "use", "lantern", "antigravity", "--enable"), result)
        launch.assert_not_called()

    def test_art_advisory_has_a_separate_configurable_deadline(self):
        from clapperboard import art_direction
        from clapperboard import director_receipts

        self.create()
        for args, expected in (([], 900), (["--timeout", "960"], 960)):
            with (patch.object(providers.Session, "perform",
                               side_effect=providers.ProviderUnavailable("fixture")) as perform,
                  patch.object(providers.Session, "__init__", autospec=True, return_value=None) as init,
                  redirect_stdout(io.StringIO())):
                self.assertEqual(main(("art-direction", "propose", "lantern", *args)), 1)
            perform.assert_called_once()
            self.assertEqual(init.call_args.kwargs["timeout"], expected)
        pending = director_receipts.statistics("lantern")["tasks"]["art_direction"]["recent"][0]
        with (patch.object(providers.Session, "perform",
                           side_effect=providers.ProviderUnavailable("fixture", reason="timeout")) as perform,
              redirect_stdout(io.StringIO())):
            self.assertEqual(main(("art-direction", "propose", "lantern", "--resume", pending["key"])), 1)
        perform.assert_called_once()
        saved = director_receipts.retry_receipt("lantern", pending["key"], "art_direction")
        self.assertEqual((saved["reason"], saved["resumed_from"]), ("timeout", pending["key"]))
        self.assertEqual(providers.Session(work.manifest("lantern")).timeout, 30)

    def test_tracked_cli_preserves_stream_transcript_and_explicit_token_usage(self):
        with tempfile.TemporaryDirectory() as stage:
            folder = Path(stage)
            input_text = '{"event":"user"}\n'
            source = (
                "import sys; assert sys.stdin.readline().strip(); "
                "print('{\"event\":\"init\"}'); "
                "print('{\"event\":\"result\",\"result\":{\"usage\":{\"input_tokens\":7,\"output_tokens\":3}}}')"
            )
            providers.cli_run([sys.executable, "-B", "-c", source], folder, 5, text=input_text,
                              progress_dir=folder)
            attempt, = folder.glob("agy-*")
            self.assertTrue((attempt / "stdout.ndjson").is_file())
            terminal = json.loads((attempt / "progress.jsonl").read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(terminal["state"], "completed")
            self.assertEqual(terminal["usage"], {"input_tokens": 7, "output_tokens": 3})
            self.assertEqual(terminal["stream_events"], 2)

    def test_switch_bootstraps_only_local_default_delegate(self):
        path = Path(self.create()["manifest"])
        spec = work.manifest("lantern")
        settings = {providers.HTTP: {"endpoint": "http://127.0.0.1:9090/v1", "model": "custom"}}
        spec["director"]["providers"] = settings
        produce.write_json(path, spec)
        changed = providers.use("lantern", "codex")
        self.assertEqual(changed["director"]["delegates"], DEFAULT_DELEGATES)
        self.assertEqual(work.manifest("lantern")["director"]["providers"], settings)

    def test_switch_preserves_explicitly_empty_delegates(self):
        path = Path(self.create()["manifest"])
        spec = work.manifest("lantern")
        spec["director"]["delegates"] = []
        produce.write_json(path, spec)
        self.assertEqual(providers.use("lantern", "claude")["director"]["delegates"], [])

    def test_provider_switch_does_not_bootstrap_disabled_or_remote_http(self):
        path = Path(self.create("--director", providers.BASALT)["manifest"])
        spec = work.manifest("lantern")
        for options in ({"enabled": False}, {"endpoint": "https://remote.invalid/v1", "allow_remote": True}):
            with self.subTest(options=options):
                spec["director"]["providers"] = {providers.HTTP: options}
                produce.write_json(path, spec)
                changed = self.command("director", "use", "lantern", "claude")
                self.assertEqual(changed["task_providers"]["scene_plan"], "claude")
                self.assertEqual(work.manifest("lantern")["director"]["providers"], spec["director"]["providers"])

    def test_cloud_permissions_are_checked_before_transport_or_agent_launch(self):
        path = Path(self.create("--director", "antigravity")["manifest"])
        before = path.read_bytes()
        with patch.object(providers, "cli_run") as launch:
            with self.assertRaisesRegex(providers.ProviderPolicyError, "enabled=true"):
                director.direct("lantern", allow_fallback=True)
        launch.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        spec = {"director": {"mode": "cinematic", "provider": providers.HTTP, "providers": {
            providers.HTTP: {"endpoint": "https://models.invalid/v1", "api_key_env": "TEST_DIRECTOR_KEY"},
        }}}
        with patch.object(ai_review, "post_chat") as transport:
            with self.assertRaisesRegex(providers.ProviderPolicyError, "allow_remote"):
                providers.Session(spec).configured()
            transport.assert_not_called()
        spec["director"]["providers"][providers.HTTP]["allow_remote"] = True
        with patch.dict("os.environ", {"TEST_DIRECTOR_KEY": "fixture-token"}):
            with self.assertRaises(providers.ProviderPolicyError):
                providers.Session(spec, "https://other.invalid").configured()
            adapter = providers.Session(spec).configured()
        self.assertEqual(adapter[1]["api_key"], "fixture-token")
        self.assertNotIn("fixture-token", json.dumps(adapter[2]))

    def test_local_model_failure_stops_unless_fallback_is_explicit(self):
        self.create("--director", providers.HTTP)
        spec = work.manifest("lantern")
        with patch.object(ai_review, "post_chat", side_effect=produce.ProduceError("offline")) as call:
            with self.assertRaisesRegex(produce.ProduceError, "director use"):
                director.draft(spec, [], None, 1)
            plan, report = director.draft(spec, [], None, 1, allow_fallback=True)
        self.assertEqual(call.call_count, 2)
        self.assertEqual((plan, report["status"]), (director.template(spec), "FALLBACK"))
        self.assertEqual(report["director"]["provider"]["name"], providers.HTTP)

    def test_kv_exhaustion_does_not_change_provider(self):
        self.create("--director", "antigravity")
        spec = work.manifest("lantern")
        with patch.object(ai_review, "post_chat", side_effect=ai_review.BasaltKVCapacity("retry exhausted")) as api, \
                patch.object(providers, "cli_run") as external:
            with self.assertRaises(providers.ProviderUnavailable) as raised:
                providers.Session(spec).perform("scene_plan", {"messages": []}, {"type": "object"})
        self.assertEqual(raised.exception.reason, "kv_capacity")
        api.assert_called_once()
        external.assert_not_called()

    def test_hybrid_rejects_full_planning_as_delegate_and_logs_auxiliary(self):
        spec = {"director": {"mode": "hybrid", "provider": "antigravity",
                             "delegates": [{"provider": providers.HTTP, "tasks": ["direct"]}]}}
        with self.assertRaisesRegex(providers.ProviderPolicyError, "只可委派"):
            providers.Session(spec)
        spec["director"]["delegates"][0]["tasks"] = ["retrieval"]
        session = providers.Session(spec)
        adapter = session.configured(auxiliary="retrieval")
        reply = {"choices": [{"message": {"content": '{"guidance":"side lighting"}'}}]}
        schema = {"type": "object", "properties": {"guidance": {"type": "string"}},
                  "required": ["guidance"], "additionalProperties": False}
        with patch.object(ai_review, "post_chat", return_value=reply) as call:
            with self.assertRaises(providers.ProviderPolicyError):
                session.invoke(adapter, "revise", {"messages": []}, schema, delegated=True)
            result = session.invoke(adapter, "retrieval", {"messages": []}, schema, delegated=True)
        call.assert_called_once()
        self.assertEqual(result["guidance"], "side lighting")
        self.assertEqual(session.receipt()["delegates"][0]["task"], "retrieval")

    def test_delegate_command_versions_one_task_and_preserves_other_work_settings(self):
        created = self.create("--director", "antigravity")
        path = Path(created["manifest"])
        before = work.manifest("lantern")
        before["director"]["delegates"] = [{"provider": providers.HTTP, "tasks": ["vision", "formatting"]}]
        before["director"]["providers"] = {
            providers.HTTP: {"endpoint": "http://127.0.0.1:8089/v1"}, "codex": {"enabled": True},
        }
        before["art_direction"] = {"locked": True}
        produce.write_json(path, before)
        previous = self.command("director", "status", "lantern")["director"]

        assigned = self.command("director", "delegate", "lantern", "retrieval", providers.HTTP)
        self.assertEqual(assigned["director"]["delegates"], [
            {"provider": providers.HTTP, "tasks": ["vision", "formatting", "retrieval"]},
        ])
        self.assertEqual(assigned["director"]["revision"], 2)
        self.assertEqual(assigned["director"]["supersedes"], {"revision": 1, "sha256": produce.digest(previous)})
        self.assertEqual(assigned["history"][0]["director"], previous)
        self.assertEqual(providers.set_delegate("lantern", "retrieval", providers.HTTP), assigned)

        with patch.object(providers, "cli_run", side_effect=AssertionError("assignment launched a CLI")):
            changed = providers.set_delegate("lantern", "formatting", "codex")
        self.assertEqual(changed["director"]["delegates"], [
            {"provider": providers.HTTP, "tasks": ["vision", "retrieval"]},
            {"provider": "codex", "tasks": ["formatting"]},
        ])
        self.assertEqual(changed["director"]["revision"], 3)
        with providers.active("lantern"), self.assertRaisesRegex(produce.ProduceError, "正在工作"):
            providers.set_delegate("lantern", "vision")

        removed = self.command("director", "delegate", "lantern", "vision")
        self.assertEqual(removed["director"]["delegates"], [
            {"provider": providers.HTTP, "tasks": ["retrieval"]},
            {"provider": "codex", "tasks": ["formatting"]},
        ])
        self.assertEqual(removed["director"]["revision"], 4)
        self.assertEqual(removed, self.command("director", "status", "lantern"))
        self.assertEqual(providers.set_delegate("lantern", "vision"), removed)
        after = work.manifest("lantern")
        self.assertEqual(after["director"]["provider"], "antigravity")
        self.assertEqual(after["director"]["providers"], before["director"]["providers"])
        self.assertEqual(work.render_spec(after), work.render_spec(before))

    def test_delegate_rejects_invalid_scope_and_unapproved_provider_without_writing(self):
        path = Path(self.create()["manifest"])
        spec = work.manifest("lantern")
        spec["director"]["providers"] = {providers.HTTP: {"endpoint": "https://models.invalid/v1"}}
        produce.write_json(path, spec)
        initial = path.read_bytes()
        for task, provider in [("direct", providers.HTTP), ("retrieval", "antigravity"), ("vision", "codex"),
                               ("formatting", "unknown-provider"), ("vision", providers.HTTP)]:
            with self.subTest(task=task, provider=provider), self.assertRaises(providers.ProviderPolicyError):
                providers.set_delegate("lantern", task, provider)
        self.assertEqual(path.read_bytes(), initial)

    def test_legacy_modes_read_without_changing_manifest_or_delegate_policy(self):
        path = Path(self.create("--director", "claude")["manifest"])
        spec = work.manifest("lantern")
        for mode in ("cinematic", "local", "hybrid"):
            with self.subTest(mode=mode):
                spec["director"]["mode"] = mode
                spec["director"]["history"] = [{"director": {"provider": "claude", "mode": mode}}]
                produce.write_json(path, spec)
                raw = path.read_bytes()
                status = providers.status("lantern")
                self.assertNotIn("mode", status["director"])
                self.assertNotIn("mode", status["history"][0]["director"])
                self.assertEqual(providers.receipt_selection(spec)["mode"], mode)
                expected = "claude" if mode == "cinematic" else providers.HTTP
                self.assertEqual(status["task_providers"]["scene_plan"], expected)
                self.assertEqual(status["task_providers"]["direct"], "claude")
                self.assertEqual(raw, path.read_bytes())

    def test_delegate_failure_does_not_call_hosted_primary(self):
        spec = {"director": {"provider": "claude", "providers": {"claude": {"enabled": True}},
                             "delegates": [{"provider": providers.HTTP, "tasks": ["scene_plan"]}]}}
        with patch.object(providers, "agent_command") as cli, \
                patch.object(providers, "openai_plan", side_effect=providers.ProviderUnavailable("offline")):
            with self.assertRaises(providers.ProviderUnavailable):
                providers.Session(spec).perform("scene_plan", {"messages": []}, {"type": "object"})
        cli.assert_not_called()

    def test_hybrid_manifest_without_delegates_does_not_implicitly_route_http(self):
        for options in ({}, {"enabled": False}, {"endpoint": "https://remote.invalid", "allow_remote": True}):
            spec = {"director": {"mode": "hybrid", "provider": "claude", "providers": {
                "claude": {"enabled": True}, providers.HTTP: options,
            }}}
            with (self.subTest(options=options), patch.object(ai_review, "post_chat") as local,
                  patch.object(providers, "agent_command", return_value=["claude"]),
                  patch.object(providers, "cli_run", side_effect=["fixture 1", '{"structured_output":{"answer":"main"}}'])):
                session = providers.Session(spec)
                self.assertEqual(session.perform("prompt_conversion", {"messages": []}, {"type": "object"}),
                                 {"answer": "main"})
                local.assert_not_called()

    def test_antigravity_cannot_be_an_execution_delegate_even_through_agent_cli(self):
        for name in ("antigravity", "agent-cli"):
            spec = {"director": {"mode": "hybrid", "provider": providers.HTTP, "providers": {
                name: {"enabled": True, "engine": "antigravity"},
            }, "delegates": [{"provider": name, "tasks": ["non_art_edit"]}]}}
            with self.subTest(name=name), self.assertRaisesRegex(providers.ProviderPolicyError, "Antigravity"):
                providers.Session(spec).perform("non_art_edit", {"messages": []}, {"type": "object"})

    def test_legacy_local_does_not_grant_a_previously_blocked_remote_endpoint(self):
        spec = {"director": {"mode": "local", "provider": providers.HTTP, "providers": {
            providers.HTTP: {"endpoint": "https://fixture.invalid", "allow_remote": True}}}}
        with self.assertRaises(providers.RemoteEndpointForbidden):
            providers.Session(spec).configured()
        self.assertEqual(spec["director"]["mode"], "local")
        self.assertTrue(spec["director"]["providers"][providers.HTTP]["allow_remote"])

    def test_switching_an_old_local_work_keeps_dormant_deepseek_disabled(self):
        path = Path(self.create()["manifest"])
        spec = work.manifest("lantern")
        spec["director"]["mode"] = "local"
        spec["external_providers"] = {"deepseek": {"enabled": True, "allow_transfer": True,
                                                   "work_limit": "1", "day_limit": "1"}}
        produce.write_json(path, spec)
        providers.use("lantern", "codex")
        spec = work.manifest("lantern")
        self.assertNotIn("mode", spec["director"])
        self.assertFalse(spec["external_providers"]["deepseek"]["enabled"])

    def test_builtin_name_cannot_be_shadowed(self):
        duplicate = EntryPoint(name=providers.HTTP, value="unused:plan", group=plugins.DIRECTOR_GROUP)
        with patch.object(plugins.metadata, "entry_points", return_value=EntryPoints([duplicate])):
            with self.assertRaisesRegex(providers.ProviderPolicyError, "Multiple director"):
                providers.initial(providers.HTTP)

    def test_named_plugin_loads_only_after_consent_and_receives_copied_inputs(self):
        class Plugin:
            name = "fixture"
            group = plugins.DIRECTOR_GROUP
            value = "fixture:plan"
            dist = SimpleNamespace(name="fixture-director", version="2.3")

        schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
        context = {"messages": []}
        calls = []

        def planner(task, data, contract, options):
            calls.append(task)
            data["messages"].append("changed")
            contract.clear()
            options.clear()
            return {"answer": "wide angle"}

        spec = {"director": {"mode": "cinematic", "provider": "fixture", "providers": {"fixture": {}}}}
        with (patch.object(providers, "entry", return_value=Plugin()),
              patch.object(plugins, "load", return_value=(planner, {"dist_version": "2.3"})) as load):
            with self.assertRaises(providers.ProviderPolicyError):
                providers.Session(spec).configured()
            load.assert_not_called()
            spec["director"]["providers"]["fixture"]["enabled"] = True
            session = providers.Session(spec)
            self.assertEqual(session.invoke(session.configured(), "art_brief_answer", context, schema),
                             {"answer": "wide angle"})
        self.assertEqual(calls, ["art_brief_answer"])
        self.assertEqual(context, {"messages": []})
        self.assertIn("required", schema)
        self.assertEqual(session.receipt()["provider"]["version"], "2.3")

    def test_antigravity_stream_uses_schema_and_scene_validator(self):
        created = self.create("--director", "antigravity")
        path = Path(created["manifest"])
        spec = work.manifest("lantern")
        plan = model_plan(spec)
        # The answer satisfies field rules but the shot gap must be caught by scene_plan.validate.
        invalid = json.loads(json.dumps(plan))
        invalid["shots"][1]["start"] += 1
        script = path.with_name("fake_agent.py")
        script.write_text(
            "import json, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "if args == ['--version']:\n"
            "    print('fake-agy 9.8.7'); raise SystemExit(0)\n"
            "assert '--sandbox' in args and '--disable-slash-commands' in args\n"
            "assert '--print' not in args\n"
            "assert args[args.index('--input-format') + 1] == 'stream-json'\n"
            "assert args[args.index('--output-format') + 1] == 'stream-json'\n"
            "policy = json.loads(args[args.index('--settings') + 1])\n"
            "assert set(policy) == {'toolPermission', 'useG1Credits', 'permissions', 'allowNonWorkspaceAccess'}\n"
            "assert policy['useG1Credits'] is False and 'write_file(*)' in policy['permissions']['deny']\n"
            "assert policy['allowNonWorkspaceAccess'] is False\n"
            "assert not any(pathlib.Path.cwd().iterdir())\n"
            "schema = json.loads(pathlib.Path(args[args.index('--json-schema') + 1]).read_text(encoding='utf-8'))\n"
            "assert schema['properties']['title']['const'] == 'lantern'\n"
            "event = json.loads(sys.stdin.buffer.readline().decode('utf-8'))\n"
            "content = event['message']['content']\n"
            "assert event['event'] == 'user' and 'locked_values' in content\n"
            f"plan = json.loads({json.dumps(plan, ensure_ascii=True)!r}) if 'continuous' in content else "
            f"json.loads({json.dumps(invalid, ensure_ascii=True)!r})\n"
            "print(json.dumps({'event':'result','result':{'status':'SUCCESS','structured_output': plan}}))\n",
            encoding="utf-8",
        )
        spec["director"]["providers"] = {
            "antigravity": {"enabled": True, "command": [sys.executable, str(script)]},
            providers.HTTP: {"enabled": False},
        }
        spec["director"]["delegates"] = []
        produce.write_json(path, spec)
        before = path.read_bytes()
        actual, report = director.draft(spec, [], None, 5)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(scene_plan.validate(actual, spec["locked"]), plan)
        self.assertNotIn("mode", report["director"])
        self.assertEqual(report["director"]["provider"]["version"], "fake-agy 9.8.7")

    def test_antigravity_review_requires_successful_reads_of_staged_images(self):
        self.create("--local")
        self.command("director", "use", "lantern", "antigravity", "--enable")
        grant = providers.authorize_review_read("lantern", "User authorized work resources")
        self.assertEqual(grant["scope"], "WORK_RESOURCES")
        self.assertEqual(grant["work"], "lantern")
        root = work.local_manifest("lantern").parent.parent
        source = root / "anchor.png"
        source.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        with patch.object(providers, "agent_command", return_value=["fake-agy"]), \
                patch.object(providers, "cli_run", return_value="fake-agy 1.0"):
            _, options, _ = providers.Session(work.manifest("lantern")).configured()

        with self.subTest("exact staged paths"):
            request = {"messages": [], "review_images": {"anchor": {
                "path": str(source), "sha256": produce.sha256(source)}}}
            decision = {"fit": "ADOPT"}

            def stream(state, *, outside=False, after_failure=False):
                def run(args, cwd, timeout, **kwargs):
                    target = cwd / "anchor.png"
                    self.assertEqual(target.read_bytes(), source.read_bytes())
                    policy = json.loads(args[args.index("--settings") + 1])
                    # agy evaluates Windows file rules without the drive prefix.
                    permission_path = target.as_posix().removeprefix(target.drive)
                    self.assertEqual(policy["permissions"]["allow"], [f"read_file({permission_path})"])
                    self.assertEqual(list(cwd.iterdir()), [target])
                    self.assertTrue({"write_file(*)", "command(*)", "mcp(*)", "read_url(*)",
                                     "execute_url(*)", "download_url(*)"} <= set(policy["permissions"]["deny"]))
                    self.assertIn("--print", args)
                    prompt = args[args.index("--print") + 1]
                    self.assertIn("retry read_file on that exact same path once", prompt)
                    self.assertIn("If any image remains unread, do not give a decision.", prompt)
                    self.assertNotIn("--input-format", args)
                    self.assertFalse(policy["useG1Credits"])
                    self.assertFalse(policy["allowNonWorkspaceAccess"])
                    events = [{"event": "step_update", "step_update": {"step_type": "tool", "state": state,
                               "tool_name": "read_file", "tool_info": {"parameters": {
                                   "Path": str(source if outside else target)}}}},
                              {"event": "result", "result": {"status": "SUCCESS", "structured_output": decision}}]
                    if after_failure:
                        events.insert(0, events[0] | {"step_update": events[0]["step_update"] | {"state": "ERROR"}})
                    return "\n".join(map(json.dumps, events))
                return run

            with patch.object(providers, "cli_run", side_effect=stream("ERROR")):
                with self.assertRaisesRegex(ValueError, "evidence was not read: anchor"):
                    providers.agent_plan("art_review", request, {}, options)
            with patch.object(providers, "cli_run", side_effect=stream("DONE", after_failure=True)):
                self.assertEqual(providers.agent_plan("art_review", request, {}, options), decision)
            with patch.object(providers, "cli_run", side_effect=stream("DONE", outside=True)):
                with self.assertRaisesRegex(providers.ProviderPolicyError, "outside the staged review resources"):
                    providers.agent_plan("art_review", request, {}, options)

        protected = (root / ".ENV.png", root / ".env" / "art.png", root / "private.key",
                     root / "cert.PEM", root / "Credentials-art.png", root / "Token-old.png",
                     root / "config" / "art.png", root / "api-config.json", root / "private.settings.png")
        outside = (root.parent / "another-work" / "anchor.png",
                   root / ".." / "another-work" / "anchor.png", Path.home() / "private.png")
        disguised = root / "renamed-secret.png"
        disguised.write_text("api_key=private", encoding="utf-8")
        for forbidden, detail in [*((path, "protected path") for path in protected),
                                  *((path, "outside the allowed image scope") for path in outside),
                                  (disguised, "invalid format")]:
            with self.subTest(forbidden=forbidden.name), patch.object(providers, "cli_run") as run:
                request["review_images"]["anchor"] = {
                    "path": str(forbidden),
                    "sha256": produce.sha256(disguised) if forbidden == disguised else "0" * 64,
                }
                with self.assertRaisesRegex(produce.ProduceError, detail):
                    providers.agent_plan("art_review", request, {}, options)
                run.assert_not_called()

    def test_session_rejects_legacy_and_cross_work_review_grants(self):
        self.create("--local")
        self.command("director", "use", "lantern", "antigravity", "--enable")
        grant = providers.authorize_review_read("lantern", "User authorized work resources")
        spec = work.manifest("lantern")
        for invalid in ({**grant, "scope": "ALL_FILES"}, {**grant, "work": "another-work"}):
            spec["director"]["providers"]["antigravity"]["review_read_authorization"] = invalid
            with patch.object(providers, "agent_command"), patch.object(providers, "cli_run") as run:
                with self.assertRaisesRegex(providers.ProviderPolicyError, "WORK_RESOURCES"):
                    providers.Session(spec).perform("art_review", {"messages": [], "review_images": {"pilot": {}}}, {})
                run.assert_not_called()

    def test_fit_review_failures_only_write_pending_receipts(self):
        self.create("--local")
        self.command("director", "use", "lantern", "antigravity", "--enable")
        providers.authorize_review_read("lantern", "User authorized work resources")
        source = work.local_manifest("lantern").parent
        spec = work.manifest("lantern")
        fit = source / "fit.json"
        produce.write_json(fit, {"adjustments": []})
        plan = {"intent_fit": {"receipt": str(fit), "sha256": produce.sha256(fit)}, "shots": [],
                "anchor_briefs": {"character": {}}}
        anchor_dir = source.parent / "anchor-candidates" / "character"
        anchor_dir.mkdir(parents=True)
        anchor = anchor_dir / "image.png"
        anchor.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        produce.write_json(anchor_dir / "receipt.json", {
            "purpose": "FORMAL_VISUAL", "decision": {"state": "PENDING"},
            "outputs": [{"path": anchor.name, "sha256": produce.sha256(anchor)}],
        })
        produce.write_json(source / "scene-plan.json", plan)
        spec["production"]["scene_plan"] = "scene-plan.json"
        produce.write_json(source / "work.json", spec)
        pilot = work.run_dir("lantern", "fit-control") / "pilot_contact.jpg"
        pilot.parent.mkdir(parents=True)
        pilot.write_bytes(b"\xff\xd8\xfffixture")
        spec_before = (source / "work.json").read_bytes()

        for failure, reason, detail in (
            ("unread", "invalid_response", "visual evidence was not read: pilot"),
            ("timeout", "timeout", "fixture timeout"),
            ("missing_output", "invalid_response", "structured_output"),
            ("bad_schema", "invalid_response", "director output"),
        ):
            def run(args, cwd, timeout, **kwargs):
                if args[-1] == "--version":
                    return "fake-agy 1.0"
                if failure == "timeout":
                    raise providers.ProviderUnavailable("fixture timeout", reason="timeout")
                result = {"status": "SUCCESS"}
                if failure != "missing_output":
                    result["structured_output"] = ({"fit": "ADOPT"} if failure == "bad_schema"
                                                   else {label: {"decision": "ADOPT", "reason": "Fixture"}
                                                         for label in ("fit", "character")})
                return "\n".join(map(json.dumps, [
                    {"event": "step_update", "step_update": {
                        "step_type": "tool", "state": "ERROR" if failure == "unread" else "DONE",
                        "tool_name": "read_file", "tool_info": {"parameters": {"Path": str(cwd / "pilot.jpg")}}}},
                    {"event": "step_update", "step_update": {
                        "step_type": "tool", "state": "DONE", "tool_name": "read_file",
                        "tool_info": {"parameters": {"Path": str(cwd / "character.png")}}}},
                    {"event": "result", "result": result},
                ]))

            with self.subTest(failure=failure), patch.object(providers, "agent_command", return_value=["fake-agy"]), \
                    patch.object(providers, "cli_run", side_effect=run), \
                    patch.object(scene_plan, "validate", return_value=plan), \
                    patch.object(plan_fit, "_review_sheet", return_value=pilot):
                with self.assertRaises((produce.ProduceError, ValueError)):
                    plan_fit.review("lantern", "fit-control")
                receipts = list((source.parent / "director").glob("*/receipt.json"))
                self.assertEqual(len(receipts), 1)
                receipt = director_receipts.retry_receipt("lantern", receipts[0].parent.name, "art_review")
                self.assertEqual(receipt["reason"], reason)
                self.assertIn(detail, receipt["context"]["failure"])
                self.assertNotIn("plan", receipt)
                self.assertNotIn("report", receipt)
                self.assertEqual((source / "work.json").read_bytes(), spec_before)


if __name__ == "__main__":
    unittest.main()
