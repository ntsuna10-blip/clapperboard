import json
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from clapperboard import director_receipts, work


class TestDirectorReceipts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        root_patch = patch.object(work, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.work_id = "a-work"
        self.task = "draft"
        self.key = director_receipts.key(self.work_id, self.task, {"premise": "night"})
        self.path = self.root / "runs" / "works" / self.work_id / "director" / self.key / "receipt.json"

    def test_key_is_canonical_and_tracks_its_inputs(self):
        inputs = {"shots": ["first", "second"], "config": {"model": "one", "revision": 2}}
        baseline = director_receipts.key(self.work_id, self.task, inputs)
        self.assertIsNotNone(re.fullmatch(r"[0-9a-f]{64}", baseline))
        self.assertEqual(baseline, director_receipts.key(self.work_id, self.task, {
            "config": {"revision": 2, "model": "one"}, "shots": ["first", "second"],
        }))
        self.assertNotEqual(baseline, director_receipts.key("other-work", self.task, inputs))
        self.assertNotEqual(baseline, director_receipts.key(self.work_id, "revision", inputs))
        self.assertNotEqual(baseline, director_receipts.key(self.work_id, self.task, {
            **inputs, "shots": ["second", "first"],
        }))

    def test_loading_completed_receipt_does_not_increment_reuse(self):
        plan, report = {"shots": []}, {"provider": "example"}
        director_receipts.save(self.work_id, self.key, self.task, plan, report)
        self.assertTrue(self.path.is_file())
        receipt = director_receipts.load(self.work_id, self.key)
        self.assertEqual((receipt["plan"], receipt["report"], receipt["reused"]), (plan, report, 0))
        director_receipts.reuse(self.work_id, self.key)
        self.assertEqual(director_receipts.load(self.work_id, self.key)["reused"], 1)
        stats = director_receipts.statistics(self.work_id)
        self.assertEqual((stats["completed"], stats["pending"], stats["reused"]), (1, 0, 1))
        self.assertEqual(stats["tasks"][self.task]["reused"], 1)
        recent = stats["tasks"][self.task]["recent"][0]
        self.assertNotIn("plan", recent)
        self.assertEqual(recent["called_at"], receipt["called_at"])

    def test_reuse_updates_are_serialized(self):
        director_receipts.save(self.work_id, self.key, self.task, {}, {})
        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(lambda _: director_receipts.reuse(self.work_id, self.key), range(24)))
        self.assertEqual(director_receipts.load(self.work_id, self.key)["reused"], 24)

    def test_transient_read_lock_keeps_a_valid_receipt_reusable(self):
        director_receipts.save(self.work_id, self.key, self.task, {"shots": []}, {"provider": "example"})
        original = Path.read_bytes
        attempts = []

        def flaky(path):
            if path == self.path and not attempts:
                attempts.append(path)
                raise PermissionError(13, "file is locked")
            return original(path)

        with patch.object(Path, "read_bytes", flaky):
            self.assertIsNotNone(director_receipts.reuse(self.work_id, self.key))
        self.assertEqual(director_receipts.load(self.work_id, self.key)["reused"], 1)

    def test_pending_can_be_completed_and_hides_raw_provider_error(self):
        command = ["python", "-m", "clapperboard", "direct", self.work_id]
        director_receipts.pending(self.work_id, self.key, self.task, command, "quota")
        self.assertIsNone(director_receipts.load(self.work_id, self.key))
        self.assertIsNone(director_receipts.reuse(self.work_id, self.key))
        pending = director_receipts.statistics(self.work_id)["tasks"][self.task]["recent"][0]
        self.assertEqual((pending["retry_command"], pending["reason"]), (command, "quota"))

        director_receipts.pending(self.work_id, self.key, self.task, command, "connection has private details")
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("private details", raw)
        self.assertEqual(json.loads(raw)["reason"], "unavailable")
        director_receipts.save(self.work_id, self.key, self.task, {}, {})
        stats = director_receipts.statistics(self.work_id)
        self.assertEqual((stats["completed"], stats["pending"], stats["reused"]), (1, 0, 0))

    def test_statistics_omit_retry_metadata_from_completed_receipts(self):
        director_receipts.save(self.work_id, self.key, self.task, {}, {})
        receipt = json.loads(self.path.read_bytes())
        receipt["retry_command"] = ["stale-command"]
        self.path.write_text(json.dumps(receipt), encoding="utf-8")
        recent = director_receipts.statistics(self.work_id)["tasks"][self.task]["recent"]
        self.assertNotIn("retry_command", recent[0])

    def test_statistics_include_delegated_tasks_without_inflating_global_counts(self):
        report = {"director": {
            "provider": {"name": "codex", "model": "primary"},
            "delegates": [
                {"task": self.task, "provider": {"name": "local"}},
                {"task": "retrieval", "provider": {"name": "local", "endpoint": "private-url"}},
                {"task": "structured_repair", "provider": {"name": "local", "model": "repair"}},
                {"task": "structured_repair", "provider": {"name": "local", "model": "repair"}},
                None,
            ],
        }}
        director_receipts.save(self.work_id, self.key, self.task, {}, report)
        director_receipts.reuse(self.work_id, self.key)

        stats = director_receipts.statistics(self.work_id)
        self.assertEqual((stats["completed"], stats["pending"], stats["reused"]), (1, 0, 1))
        tasks = stats["tasks"]
        self.assertEqual(tasks[self.task]["completed"], 1)
        self.assertEqual(tasks[self.task]["recent"][0]["provider"], {"name": "local"})
        self.assertEqual(tasks["retrieval"]["completed"], 1)
        self.assertEqual(tasks["retrieval"]["recent"][0]["provider"], {"name": "local"})
        self.assertEqual(tasks["retrieval"]["recent"][0]["key"], self.key)
        self.assertEqual(tasks["structured_repair"]["completed"], 2)
        self.assertEqual(tasks["structured_repair"]["reused"], 2)
        self.assertEqual(tasks["structured_repair"]["recent"][0]["provider"], {
            "name": "local", "model": "repair",
        })

    def test_pending_omits_an_oversized_retry_command(self):
        command = ["python", "-m", "clapperboard", "direct", self.work_id, "--note", "x" * 20_000]
        receipt = director_receipts.pending(self.work_id, self.key, self.task, command, "unavailable")
        self.assertEqual(receipt["retry_command"], [])
        self.assertEqual(director_receipts.statistics(self.work_id)["pending"], 1)

    def test_load_and_statistics_ignore_corrupt_receipts(self):
        director_receipts.save(self.work_id, self.key, self.task, {}, {})
        self.path.write_text("not json", encoding="utf-8")
        self.assertIsNone(director_receipts.load(self.work_id, self.key))
        self.assertEqual(director_receipts.statistics(self.work_id)["tasks"], {})

        director_receipts.save(self.work_id, self.key, self.task, {}, {})
        receipt = json.loads(self.path.read_bytes())
        receipt["plan"]["edited"] = True
        self.path.write_text(json.dumps(receipt), encoding="utf-8")
        self.assertIsNone(director_receipts.load(self.work_id, self.key))
        self.assertEqual(director_receipts.statistics(self.work_id)["completed"], 0)
