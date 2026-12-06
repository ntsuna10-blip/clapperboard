import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from clapperboard import delivery, edit, produce, work


class TestDeliveryArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="clapperboard-archive-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.sources = self.project / "sources"
        self.archive = self.root / "archive"
        self.gpu_guard = self.root / "gpu.guard"
        from clapperboard import mesh

        for context in (patch.object(work, "ROOT", self.project),
                        patch.object(mesh, "system_guard", side_effect=lambda: self.gpu_guard.open("a+b")),
                        patch.dict(os.environ, {"CLAPPERBOARD_ARCHIVE_ROOT": str(self.archive),
                                                "CLAPPERBOARD_AUTO_ARCHIVE": "1"})):
            context.start()
            self.addCleanup(context.stop)

    def file(self, path, data=None):
        path = self.sources / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if data is not None else path.name.encode("utf-8"))
        return path

    def plan(self, **kwargs):
        return delivery.plan_archive([self.sources], **kwargs)

    def by_source(self, result):
        return {Path(row["source"]): row for row in result["entries"]}

    def test_roots_and_dry_run_create_nothing(self):
        home = self.root / "fake-home"
        self.file(self.project / "config/tools.json", b'{"archive_roots": {"videos": "movies"}}')
        self.file(self.project / "config/tools.local.json", b'{"archive_roots": {"videos": "private-movies"}}')
        with patch.dict(os.environ, {"CLAPPERBOARD_ARCHIVE_ROOT": ""}), patch.object(Path, "home", return_value=home):
            self.assertEqual(delivery.archive_roots()["videos"], self.project / "private-movies")
            self.assertEqual(delivery.archive_roots()["music"], home / "Music/拍板")
            self.assertFalse(home.exists())
        self.assertEqual(delivery.archive_roots()["videos"], self.archive / "Videos/拍板")
        self.file("lantern-v2-cli/take-004/pilot.mp4")
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(delivery.main(["archive", "--source", str(self.sources)]), 0)
        self.assertTrue(json.loads(stdout.getvalue())["dry_run"])
        self.assertFalse(self.archive.exists())
        self.assertFalse(delivery.execute_archive(delivery.plan_archive([]))["entries"])
        self.assertFalse(self.archive.exists())

    def test_module_archive_cli_executes_with_bom_binding(self):
        source = self.file("ComfyUI/output/lamp.png", b"archive fixture")
        self.file(self.project / "runs/binding.json", json.dumps({"asset": str(source)}).encode("utf-8-sig"))
        package = Path(delivery.__file__).parent
        shutil.copytree(package, self.project / "clapperboard", ignore=shutil.ignore_patterns("__pycache__"))
        argv = [sys.executable, "-m", "clapperboard", "delivery", "archive", "--source", str(self.sources)]
        env = dict(os.environ, PYTHONPATH=str(self.project))

        preview = subprocess.run(argv, cwd=self.project, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        plan = json.loads(preview.stdout)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(self.by_source(plan)[source]["reason"], "referenced by a production authority")
        self.assertFalse(self.archive.exists())

        result = subprocess.run([*argv, "--execute"], cwd=self.project, env=env, capture_output=True,
                                text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertFalse(receipt["dry_run"])
        self.assertEqual(receipt["summary"]["copy"], 1)
        self.assertTrue(Path(receipt["manifest"]).is_file())
        target = Path(self.by_source(receipt)[source]["destination"])
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_bom_multiline_authority_keeps_all_referenced_media_copy_only(self):
        first = self.file("ComfyUI/output/first.png")
        second = self.file("ComfyUI/output/second.png")
        unrelated = self.file("ComfyUI/output/unrelated.png")
        records = [json.dumps({"asset": str(first)}), json.dumps({"sha256": produce.sha256(second)})]
        self.file(self.project / "runs/director/curated.jsonl", "\n\n".join(records).encode("utf-8-sig"))
        rows = self.by_source(self.plan())
        self.assertEqual({path: rows[path]["op"] for path in (first, second)}, {first: "copy", second: "copy"})
        self.assertEqual(rows[unrelated]["op"], "move")

    def test_classify_libraries_aliases_and_local_title(self):
        self.file("custom/work.json", '{"title":"月光長廊"}'.encode())
        cases = {
            "return-journey/take-004/cover.jpg": ("Pictures", "返航", "封面"),
            "lantern-v2-long-test/pilot_contact.jpg": ("Pictures", "紅燈籠", "分鏡"),
            "vending-machine-test/character-card.png": ("Pictures", "最後的自動販賣機", "角色"),
            "last-vending-machine/scenes/ground.png": ("Pictures", "最後的自動販賣機", "場景"),
            "last-vending-machine/prop-01.png": ("Pictures", "最後的自動販賣機", "道具"),
            "dimension_zero/final-delivery/v.mp4": ("Videos", "降維", "正式成片"),
            "lantern-qwen4-proof/pilot.mp4": ("Videos", "紅燈籠", "試拍"),
            "lantern-v2-hd-long-test/assembly/version.mp4": ("Videos", "紅燈籠", "剪輯版本"),
            "lantern-v2-hd-long-test/wan/segment-01/clip.webm": ("Videos", "紅燈籠", "原始片段"),
            "stable-audio3-native/vending-machine-voice/voice.wav": ("Music", "最後的自動販賣機", "配音"),
            "lantern-v2-cli/audio/ambient.wav": ("Music", "紅燈籠", "環境音"),
            "lantern-v2-cli/audio/score.wav": ("Music", "紅燈籠", "音樂"),
            "lantern-v2-cli/audio/foley.wav": ("Music", "紅燈籠", "音效"),
            "lantern-v2-cli/audio/mix-master.wav": ("Music", "紅燈籠", "混音母帶"),
            "DimensionZero/receipt.json": ("Documents", "降維", "驗收收據"),
            "custom/storyboard.json": ("Documents", "月光長廊", "導演計畫"),
            "custom/parts/script.txt": ("Documents", "月光長廊", "劇本"),
            "custom/parts/index.jsonl": ("Documents", "月光長廊", "素材索引"),
        }
        for name in cases:
            self.file(name)
        for name in ("still.png", "video.mp4", "audio.wav", "script.txt"):
            self.file("hybrid-scope-verification/" + name, f"unclassified {name}".encode())
        rows = self.by_source(self.plan())
        for name, (library, owner, category) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(Path(rows[self.sources / name]["destination"]).relative_to(self.archive).parts[:-1],
                                 (library, "拍板", owner, category))
        for row in rows.values():
            if row["work"] == "待分類":
                self.assertEqual(Path(row["destination"]).relative_to(self.archive).parts[2], "待分類")

    def test_document_whitelist_and_spaced_work_names(self):
        owners = {"Last Vending Machine": "最後的自動販賣機", "lantern qwen4 proof": "紅燈籠",
                  "cinema-lantern": "紅燈籠", "custom": "最後的自動販賣機"}
        self.file("custom/work.json", b'{"title":" Last vending_machine "}')
        expected = {}
        for index, (owner, title) in enumerate(owners.items()):
            expected[self.file(f"{owner}/image.png", f"still {index}".encode())] = title
        docs = {"approval.json": "驗收收據", "audio_qc.json": "驗收收據", "review-shot.json": "驗收收據",
                "work.json": "劇本", "subtitle.srt": "劇本", "scene_plan.json": "導演計畫",
                "director.json": "導演計畫", "production-spec.json": "製片紀錄", "report.json": "製片紀錄",
                "index.jsonl": "素材索引"}
        for name in docs:
            self.file(f"cinema-lantern/{name}")
        rejected = ("metrics.json", "state.json", "frames.json", "model-release-intent.json", "command.stdout.txt",
                    "model-seconds.txt", "payload.json", "scratch.txt", "api-stub.md", "random.csv")
        for name in rejected:
            self.file(f"cinema-lantern/{name}")
        for folder in ("eval-v3.2.0", "install-validation", "astra-storyboard", "asset-archive"):
            self.file(f"{folder}/receipt.json")
        rows = self.by_source(self.plan())
        for path, title in expected.items():
            self.assertEqual(rows[path]["work"], title)
        for name, category in docs.items():
            self.assertEqual(rows[self.sources / "cinema-lantern" / name]["category"], category)
        self.assertFalse({Path(row["source"]).name for row in rows.values()}.intersection(rejected))
        self.assertTrue(all(len(Path(row["source"]).relative_to(self.sources).parts) == 2 for row in rows.values()))
        self.assertEqual(len(rows), len(expected) + len(docs) + 1)

    def test_exclude_runtime_code_and_intermediate_frames(self):
        for name in ("a.safetensors", "a.pth", "a.pt", "a.ckpt", "a.gguf", "a.bin", "a.onnx", "a.basalt",
                     "a.py", "a.exe", "a.dll", "a.zip", "a.log", "a.part", "a.lock", "a.guard", "a.blend",
                     "a.blend1", "config/tools.json", "observed-models/test.png", "runtime/basalt-win/test.png",
                     "runtime/python-3/test.png", "renderer-work/frames/0001.png", "wan/segment-001/image-23.png",
                     "release-3/final.mp4", "agent-state/work.json", "frames/0000.png"):
            self.file(name)
        allowed = {self.file(name) for name in ("renderer-work/frames/pilot.png", "wan/segment-001/pilot.mp4",
                                                "wan/segment-001/klein-ref.png", "anchor.png", "control-1.png")}
        self.assertEqual(set(self.by_source(self.plan())), allowed)

    def test_inventory_rules_keep_history_separate_and_filter_bare_frames(self):
        history = {
            "LS4-ep01-part/cover.jpg": "EP01（LS5）", "VOAI-ep01-cut/cover.png": "EP01（LS5）",
            "EP01-compositions/pilot.mp4": "EP01（LS5）", "star-lantern-revision/cover.jpg": "星燈籠（LS5）",
            "LS4-lantern-alpha/cover.jpg": "星燈籠（LS5）", "LS4-last-day-v2/cover.jpg": "最後營業日（LS5）",
            "last-day-standalone-comedy-final/cover.png": "最後營業日（LS5）",
            "fortune-teller-n1/cover.jpg": "算命WiFi（LS5）", "egg-tarts-alarm/cover.jpg": "蛋塔鬧鐘（LS5）",
            "LS4-yoko-x/cover.jpg": "蛋塔鬧鐘（LS5）", "ls5-next-film-yoko/x.png": "蛋塔鬧鐘（LS5）",
            "jazz-cub-night/x.png": "爵士小熊（LS5）", "balcony-mint-tea/x.png": "陽台薄荷茶（LS5）",
            "LS4-xciwgz-test/x.png": "XCIWGZ（LS5）", "ls5-gua-bao-short/x.png": "刈包（LS5）",
            "scheduled-production/day-1/x.png": "每日排程製片（LS5）",
        }
        for i, name in enumerate(history):
            self.file(name, str(i).encode())
        allowed = {self.file(name) for name in ("image-first-validation/preview.png", "shot_06.png", "cutout.png",
                                                "segment-2/compare-v2.png", "retake-candidate.png")}
        excluded = ["000040.png", "frame_3.png", "realESRGAN-x4/image-1.png", "hd-long-v2/image-23.png",
                    "long-v1/image-002.png", "segment-2/image-4.png", "unrelated.sqlite3-wal", "data.npy"]
        excluded += [folder + "/asset.png" for folder in ("inputs", "plates", "motion-0360-x", "transition-0360-x",
                                                          "provider", "plugins", ".playwright-mcp", ".codex-test")]
        for name in excluded:
            self.file(name)
        generated = self.file("ComfyUI/output/lantern-native/mesh.glb")
        unknown = self.file("ComfyUI/output/unlabeled/another.glb")
        self.file("ComfyUI/output/source/mesh.glb")
        rows = self.by_source(self.plan())
        self.assertEqual(set(rows), {self.sources / name for name in history} | allowed | {generated, unknown})
        for name, title in history.items():
            self.assertEqual(rows[self.sources / name]["work"], title)
        for path, title in ((generated, "紅燈籠"), (unknown, "待分類")):
            self.assertEqual(rows[path]["op"], "copy")
            self.assertEqual(Path(rows[path]["destination"]).relative_to(self.archive).parts[:3],
                             ("Documents", "拍板", title))

    def test_collision_dedup_and_restore_round_trip(self):
        first = self.file("lantern-v2/take-001/cover.png", b"first")
        second = self.file("lantern-v2/take-004/cover.png", b"second")
        duplicate = self.file("lantern-v2/take-005/copy.png", b"first")
        moved = self.file("ComfyUI/output/native-clip.mp4", b"standalone")
        for i, source in enumerate((first, second, duplicate, moved), 1):
            stamp = 1_700_000_000_000_000_000 + i * 10_000_000
            os.utime(source, ns=(stamp, stamp))
        original_times = {p: p.stat().st_mtime_ns for p in (first, second, duplicate, moved)}
        result = delivery.execute_archive(self.plan())
        rows = self.by_source(result)
        self.assertEqual(result["summary"], {"copy": 2, "move": 1, "deduped": 1, "failed": 0, "restored": 0})
        self.assertEqual(rows[duplicate]["destination"], rows[first]["destination"])
        self.assertIn(f'--take-004--{rows[second]["sha256"][:8]}', rows[second]["destination"])
        for source in (first, second, moved):
            target = Path(rows[source]["destination"])
            self.assertEqual(produce.sha256(target), rows[source]["sha256"])
            self.assertEqual(target.stat().st_mtime_ns, original_times[source])
        self.assertFalse(moved.exists())
        fourth = self.file("lantern-v2/take-008/another.png", b"second")
        added = delivery.execute_archive(delivery.plan_archive([fourth]))
        self.assertEqual(self.by_source(added)[fourth]["destination"], rows[second]["destination"])
        ledger = Path(result["manifest"])
        self.assertEqual(len(json.loads(ledger.read_bytes())["entries"]), 5)
        self.assertEqual(len(Path(result["journal"]).read_text(encoding="utf-8").splitlines()), 5)
        self.assertIn("紅燈籠", ledger.read_text(encoding="utf-8"))
        restored = delivery.restore_archive(ledger, dry_run=True)
        self.assertEqual(restored["summary"]["restored"], 3)
        self.assertFalse(moved.exists())
        restored = delivery.restore_archive(ledger)
        self.assertEqual(restored["summary"]["restored"], 3)
        self.assertEqual(moved.stat().st_mtime_ns, original_times[moved])
        self.assertEqual(moved.read_bytes(), b"standalone")
        self.assertFalse((self.archive / "Pictures").exists())
        self.assertFalse((self.archive / "Videos").exists())
        self.assertFalse((self.archive / "Music").exists())

    def test_read_only_active_and_referenced_outputs_are_copied(self):
        active = self.file("ComfyUI/output/return-journey/earth.png")
        protected = self.file("ComfyUI/output/legacy/old.mp4")
        by_path = self.file("ComfyUI/output/referenced.png")
        by_hash = self.file("ComfyUI/output/aliased.png")
        free = self.file("ComfyUI/output/unreferenced.png")
        self.file(self.project / "runs/works/custom/take-001/binding.json",
                  json.dumps({"asset": str(by_path).replace("\\", "/")}).encode())
        self.file(self.project / "knowledge/research/operational/records.jsonl",
                  json.dumps({"sha256": produce.sha256(by_hash)}).encode())
        result = delivery.execute_archive(self.plan(read_only_sources=[protected.parent]))
        rows = self.by_source(result)
        for path in (active, protected, by_path, by_hash):
            self.assertEqual(rows[path]["op"], "copy")
            self.assertTrue(path.exists())
        self.assertEqual(rows[free]["op"], "move")
        self.assertFalse(free.exists())

    def test_late_authority_and_hash_failure_keep_source(self):
        source = self.file("ComfyUI/output/offline.mp4")
        plan = self.plan()
        self.assertEqual(plan["entries"][0]["op"], "move")
        self.file("receipt.json", json.dumps({"output": str(source)}).encode())
        result = delivery.execute_archive(plan)
        self.assertEqual(result["entries"][0]["op"], "copy")
        self.assertTrue(source.exists())
        changed = self.file("ComfyUI/output/changed.mp4")
        plan = delivery.plan_archive([changed])
        with patch.object(delivery.shutil, "copyfileobj", side_effect=lambda src, dst: dst.write(b"bad")):
            failed = delivery.execute_archive(plan)
        self.assertEqual(failed["summary"]["failed"], 1)
        self.assertEqual(changed.read_bytes(), b"changed.mp4")
        self.assertFalse(Path(failed["entries"][0]["destination"]).exists())

    def test_restore_refuses_to_overwrite_or_remove_changed_files(self):
        moved = self.file("ComfyUI/output/lost.mp4")
        protected = self.file("lantern-v2/cover.png")
        result = delivery.execute_archive(self.plan())
        rows = self.by_source(result)
        moved.write_bytes(b"new at the original path")
        copy_target = Path(rows[protected]["destination"])
        copy_target.write_bytes(b"changed at the destination")
        restored = delivery.restore_archive(result["manifest"])
        self.assertEqual(restored["summary"]["failed"], 2)
        self.assertTrue(Path(rows[moved]["destination"]).exists())
        self.assertEqual(copy_target.read_bytes(), b"changed at the destination")

    def test_run_receipt_archives_pinned_outputs_and_inputs(self):
        audio = self.file("return-journey/audio/score.wav")
        job = self.file("return-journey/job.json", json.dumps({
            "schema": "clapperboard-job/1", "work": "return-journey", "job_id": "archive-test",
            "production_spec": {}, "frames": {"start": 0, "end": 1}, "audio": {"path": str(audio)},
            "outputs": {"video": "video.mp4", "cover": "cover.jpg"},
        }).encode())
        run = produce.Run(job, job.parent / "delivery")
        (run.dir / "video.mp4").write_bytes(b"video")
        (run.dir / "cover.jpg").write_bytes(b"cover")
        with (patch.object(produce, "run", return_value="ffmpeg fixture"),
              patch.object(produce.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=""))):
            receipt = run.receipt({"frames": {}}, {}, {"pass": True, "checks": {}})
        ledger = delivery.archive_roots()["documents"] / "素材索引/archive-manifest.json"
        data = json.loads(ledger.read_bytes())
        self.assertEqual({Path(row["source"]).name for row in data["entries"]},
                         {"video.mp4", "cover.jpg", "score.wav", "receipt.json"})
        self.assertTrue(all(row["op"] == "copy" for row in data["entries"]))
        self.assertTrue(receipt.is_file())
        again = delivery.archive_receipt(receipt)
        self.assertEqual(again["summary"]["deduped"], 4)
        self.assertEqual(len(list((self.archive / "Videos").rglob("*.mp4"))), 1)

    def test_auto_archive_off_and_temporary_receipt_safety(self):
        receipt = self.file(self.project / "runs/works/example/delivery/receipt.json", b"{}")
        with patch.dict(os.environ, {"CLAPPERBOARD_AUTO_ARCHIVE": "0"}):
            self.assertIsNone(delivery.archive_receipt(receipt))
        with patch.dict(os.environ, {"CLAPPERBOARD_ARCHIVE_ROOT": ""}), \
                patch.object(delivery, "archive_roots", side_effect=AssertionError("must never look up the user libraries")):
            self.assertIsNone(delivery.archive_receipt(receipt))
        self.assertFalse(self.archive.exists())

    def test_pinned_edit_archives_only_after_successful_publication(self):
        media = self.file("return-journey/clip.mp4", b"source")
        cut = self.file("return-journey/cut.json", json.dumps({
            "schema": edit.SCHEMA, "fps": 24, "width": 64, "height": 48,
            "clips": [{"source": {"mp4": media.name, "sha256": produce.sha256(media)},
                       "range": {"in": 0, "out": 6}}],
        }).encode())

        def staged_producer(run):
            video = run.dir / "video.mp4"
            video.write_bytes(b"assembled")
            published = run.publish_dir / video.name
            path = run.dir / "receipt.json"
            produce.write_json(path, {"schema": "clapperboard-receipt/1", "work": "return-journey",
                                      "outputs": {"video": {"path": str(published), "sha256": produce.sha256(video)}}})
            self.assertFalse(published.exists())
            self.assertFalse(self.archive.exists())
            return path

        with (patch.object(edit, "verify_timelines"),
              patch.object(edit.EditRun, "produce", autospec=True, side_effect=staged_producer)):
            receipt = edit.assemble(cut)
        ledger = delivery.archive_roots()["documents"] / "素材索引/archive-manifest.json"
        entries = json.loads(ledger.read_bytes())["entries"]
        self.assertEqual({row["source"] for row in entries}, {str(receipt), str(receipt.with_name("video.mp4"))})
        self.assertEqual({row["op"] for row in entries}, {"copy"})
        self.assertTrue(all(produce.sha256(Path(row["destination"])) == row["sha256"] for row in entries))

    def test_ls5_isolation_webview_exclusion_and_extended_authority(self):
        ls5_mixed = self.file("OTHER/LS5/data/LS4-yoko-pilot-v1/lantern-v3-handoff/receipt.json", b"{}")
        ls5_screen = self.file("OTHER/LS5/data/LS4-yoko-pilot-v1/lantern-v3-workspace/screenplay-v001.md", b"script")
        ls5_img = self.file("OTHER/LS5/data/LS4-yoko-pilot-v1/lantern-v3-handoff-with-approved-assets/import/media/C01.png", b"png")
        ls5_lantern_only = self.file("OTHER/LS5/data/lantern-v3/cover.png", b"ls5-lantern")
        self.file("OTHER/LS5/data/jazz-cub-v2/yoko-native/EBWebView/hyphen-data/manifest.json")
        self.file("OTHER/LS5/data/jazz-cub-v2/yoko-native/EBWebView/hyphen-data/verified_contents.json")
        self.file("theater-signoff/independent-theater/local-x/runs/works/stage/delivery/cut.mp4")
        self.file("theater-signoff/gate-bd9f576/cli-replay/local-y/runs/works/stage/delivery/cut.mp4")
        self.file("runs/works/character-consistency-test/source/work.json")
        self.file("works/blender-fixture/first_work/storyboard.json")
        rows = self.by_source(self.plan())
        self.assertEqual(rows[ls5_mixed]["work"], "蛋塔鬧鐘（LS5）")
        self.assertEqual(rows[ls5_screen]["work"], "蛋塔鬧鐘（LS5）")
        self.assertEqual(rows[ls5_img]["work"], "蛋塔鬧鐘（LS5）")
        self.assertEqual(rows[ls5_lantern_only]["work"], "星燈籠（LS5）")
        self.assertFalse(any("EBWebView" in row["source"] or "verified_contents" in row["source"] for row in rows.values()))
        self.assertFalse(any("independent-theater" in row["source"] or "cli-replay" in row["source"]
                             or "gate-bd9f576" in row["source"] or "character-consistency-test" in row["source"]
                             or "blender-fixture" in row["source"] for row in rows.values()))

        # Extended authority files prevent move on referenced standalone outputs
        referenced_job = self.file("ComfyUI/output/job-output.mp4", b"from-job")
        referenced_daily = self.file("ComfyUI/output/daily-output.png", b"from-daily")
        self.file("runs/works/custom/pilot-reel.job.json", json.dumps({"out": str(referenced_job)}).encode())
        self.file("runs/works/custom/daily-receipt.json", json.dumps({"out": str(referenced_daily)}).encode())
        auth_rows = self.by_source(delivery.plan_archive([self.sources]))
        self.assertEqual(auth_rows[referenced_job]["op"], "copy")
        self.assertEqual(auth_rows[referenced_daily]["op"], "copy")

    def test_mid_crash_journal_restore_and_idempotent_rerun(self):
        first = self.file("lantern-v2/shot_1.png", b"first-frame")
        second = self.file("lantern-v2/shot_2.png", b"second-frame")
        plan = self.plan()
        real_copy = delivery._verified_copy
        calls = 0

        def crash_second(source, target, row, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("simulated crash")
            return real_copy(source, target, row, **kwargs)

        with patch.object(delivery, "_verified_copy", side_effect=crash_second):
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                delivery.execute_archive(plan)

        ledger = delivery.archive_roots()["documents"] / "素材索引/archive-manifest.json"
        journal = ledger.with_suffix(".jsonl")
        self.assertFalse(ledger.exists())
        self.assertTrue(journal.is_file())
        journal_rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([row["status"] for row in journal_rows], ["copy_pending", "archived"])
        copied_target = Path(journal_rows[0]["destination"])
        self.assertTrue(copied_target.is_file())

        restored = delivery.restore_archive(ledger)
        self.assertEqual(restored["summary"]["restored"], 1)
        self.assertFalse(copied_target.exists())
        self.assertFalse((self.archive / "Pictures").exists())
        persisted = json.loads(ledger.read_bytes())["entries"]
        self.assertEqual([row["status"] for row in persisted], ["restored"])
        self.assertEqual(delivery.restore_archive(ledger)["entries"], [])

        # Rerun execute twice with the exact same sources: no duplicate deduped manifest bloat
        first_run = delivery.execute_archive(self.plan())
        self.assertEqual(first_run["summary"]["copy"], 2)
        count_after_first = len(json.loads(ledger.read_bytes())["entries"])
        second_run = delivery.execute_archive(self.plan())
        self.assertEqual(second_run["summary"]["copy"], 0)
        self.assertEqual(second_run["summary"]["deduped"], 2)
        self.assertEqual(len(json.loads(ledger.read_bytes())["entries"]), count_after_first)
        self.assertEqual(len(journal.read_text(encoding="utf-8").splitlines()), count_after_first)

    def test_release_rechecks_authority_and_resumes_after_unlink(self):
        source = self.file("ComfyUI/output/orphan.mp4", b"orphan")
        active = self.file("ComfyUI/output/late.png", b"late")
        with patch.object(delivery, "_standalone", return_value=False):
            archived = delivery.execute_archive(self.plan())
        ledger = Path(archived["manifest"])
        preview = delivery.release_originals(ledger, dry_run=True)
        self.assertEqual(preview["summary"]["eligible"], 2)
        self.assertTrue(source.exists())
        self.file(self.project / "runs/assets.index.jsonl", json.dumps({"asset": str(active)}).encode())
        remove = Path.unlink

        def interrupted(path, *args, **kwargs):
            remove(path, *args, **kwargs)
            if path == source:
                raise RuntimeError("interrupted after unlink")

        with patch.object(Path, "unlink", interrupted), self.assertRaisesRegex(RuntimeError, "interrupted"):
            delivery.release_originals(ledger, preview=preview)
        with ledger.with_suffix(".jsonl").open("ab") as journal:
            journal.write(b'{"source":')  # Torn journal completion after the unlink.
        completed = delivery.release_originals(ledger)
        self.assertEqual(completed["summary"]["recovered"], 1)
        self.assertEqual(completed["summary"]["kept_by_reason"], {"referenced": 1})
        self.assertTrue(active.exists())
        self.assertFalse(source.exists())
        state = self.by_source(json.loads(ledger.read_bytes()))[source]
        self.assertEqual(state["status"], "moved")
        self.assertEqual(state["sha256"], produce.sha256(Path(state["destination"])))
        self.assertIn("moved_at", state)

    def test_restore_only_removes_archive_after_restored_bytes_recheck(self):
        source = self.file("ComfyUI/output/move.mp4", b"original")
        archived = delivery.execute_archive(self.plan())
        target = Path(self.by_source(archived)[source]["destination"])
        self.assertFalse(source.exists())
        real_copy = delivery._verified_copy

        def corrupt_after_copy(src, dst, row):
            created = real_copy(src, dst, row)
            dst.write_bytes(b"changed during restore")
            return created

        with patch.object(delivery, "_verified_copy", side_effect=corrupt_after_copy):
            restored = delivery.restore_archive(archived["manifest"])
        self.assertEqual(restored["summary"]["failed"], 1)
        self.assertEqual(target.read_bytes(), b"original")

    def test_future_archive_copies_outside_main_even_when_standalone(self):
        external = self.file(self.root / "other/ComfyUI/output/outside.mp4", b"outside")
        inside = self.file("ComfyUI/output/inside.mp4", b"inside")
        result = self.by_source(delivery.execute_archive(delivery.plan_archive([external, inside])))
        self.assertEqual(result[external]["op"], "copy")
        self.assertTrue(external.exists())
        self.assertEqual(result[inside]["status"], "moved")
        self.assertFalse(inside.exists())

    def test_release_preview_excludes_new_candidates_and_pins_manifest(self):
        source = self.file("ComfyUI/output/later.mp4")
        authority = self.file(self.project / "knowledge/INDEX.md", f"[asset]({source.as_posix()})\n".encode())
        archived = delivery.execute_archive(self.plan())
        ledger = Path(archived["manifest"])
        preview = delivery.release_originals(ledger, dry_run=True)
        self.assertEqual(preview["summary"]["kept_by_reason"], {"referenced": 1})
        authority.write_text("# Index\n", encoding="utf-8")
        result = delivery.release_originals(ledger, preview=preview)
        self.assertEqual(result["summary"]["kept_by_reason"], {"not_in_preview": 1})
        self.assertTrue(source.exists())
        ledger.write_bytes(ledger.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "preview does not match"):
            delivery.release_originals(ledger, preview=preview)
        self.assertTrue(source.exists())

    def test_release_rechecks_gpu_and_production_leases_after_journaling(self):
        source = self.file("ComfyUI/output/leased.mp4")
        with patch.object(delivery, "_standalone", return_value=False):
            ledger = delivery.execute_archive(self.plan())["manifest"]
        preview = delivery.release_originals(ledger, dry_run=True)
        self.assertEqual(preview["summary"]["eligible"], 1)
        with self.gpu_guard.open("a+b") as guard:
            produce._lock_guard(guard)
            result = delivery.release_originals(ledger, preview=preview)
            self.assertEqual(result["summary"]["kept_by_reason"], {"gpu_lease_active": 1})
            self.assertTrue(source.exists())
        production = self.file(self.project / "runs/works/example/take-1/.lock.guard", b"")
        with production.open("a+b") as guard:
            append = delivery._append_journal

            def acquire_at_intent(journal, row):
                append(journal, row)
                if row["status"] == "release_pending":
                    produce._lock_guard(guard)

            with patch.object(delivery, "_append_journal", side_effect=acquire_at_intent):
                result = delivery.release_originals(ledger, preview=preview)
            self.assertEqual(result["summary"]["kept_by_reason"], {"production_lease_active": 1})
            self.assertTrue(source.exists())

    def test_archive_replays_journal_after_publish_without_duplicate(self):
        source = self.file("lantern-v2/cover.png", b"journaled bytes")
        plan = self.plan()
        code = """import os, sys
from pathlib import Path
from clapperboard import delivery, work
work.ROOT = Path(sys.argv[1])
link = os.link
def interrupted(staging, target):
    link(staging, target)
    os._exit(97)
os.link = interrupted
delivery.execute_archive(delivery.plan_archive([Path(sys.argv[2])]))
"""
        env = dict(os.environ, PYTHONPATH=str(Path(delivery.__file__).parents[1]))
        child = subprocess.run([sys.executable, "-c", code, str(self.project), str(source)], env=env,
                               capture_output=True, timeout=30)
        self.assertEqual(child.returncode, 97, child.stderr)
        ledger = Path(plan["ledger_path"])
        self.assertFalse(ledger.exists())
        self.assertTrue(ledger.with_suffix(".jsonl").exists())
        self.assertTrue(list(self.archive.rglob("*.archive-part")))
        result = delivery.execute_archive(self.plan())
        self.assertFalse(list(self.archive.rglob("*.archive-part")))
        entries = json.loads(ledger.read_bytes())["entries"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(Path(entries[0]["source"]), source)
        self.assertEqual(Path(entries[0]["destination"]).read_bytes(), source.read_bytes())
        self.assertEqual(result["summary"]["failed"], 0)
        self.assertEqual(delivery.restore_archive(ledger)["summary"]["restored"], 1)

    def test_future_archive_replays_unlink_if_planned_source_disappeared(self):
        source = self.file("ComfyUI/output/interrupted.mp4", b"verify me")
        plan = delivery.plan_archive([source])
        unlink = Path.unlink

        def interrupted(path, *args, **kwargs):
            unlink(path, *args, **kwargs)
            if path == source:
                raise RuntimeError("interrupted after unlink")

        with patch.object(Path, "unlink", interrupted), self.assertRaisesRegex(RuntimeError, "interrupted"):
            delivery.execute_archive(plan)
        replay = delivery.execute_archive(delivery.plan_archive([source]))
        self.assertEqual(replay["summary"]["move"], 1)
        self.assertEqual(len(json.loads(Path(replay["manifest"]).read_bytes())["entries"]), 1)
        self.assertFalse(source.exists())
        self.assertEqual(delivery.restore_archive(replay["manifest"])["summary"]["restored"], 1)
        self.assertEqual(source.read_bytes(), b"verify me")

    def test_release_rejects_a_runtime_redirect_added_after_preview(self):
        runtime = self.project / "runtime"
        source = self.file(runtime / "ComfyUI/output/redirected.mp4", b"identical bytes")
        with patch.object(delivery, "_standalone", return_value=False):
            ledger = delivery.execute_archive(delivery.plan_archive([source]))["manifest"]
        preview = delivery.release_originals(ledger, dry_run=True)
        self.assertEqual(preview["summary"]["eligible"], 1)
        outside = self.root / "outside-runtime"
        runtime.rename(outside)
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(runtime), str(outside)],
                           check=True, capture_output=True)
            self.addCleanup(os.rmdir, runtime)
        else:
            runtime.symlink_to(outside, target_is_directory=True)
            self.addCleanup(runtime.unlink)
        result = delivery.release_originals(ledger, preview=preview)
        self.assertEqual(result["summary"]["kept_by_reason"], {"linked_path": 1})
        self.assertEqual((outside / "ComfyUI/output/redirected.mp4").read_bytes(), b"identical bytes")


if __name__ == "__main__":
    unittest.main()
