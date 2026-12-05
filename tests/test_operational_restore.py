import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from clapperboard import operational_knowledge as knowledge, scene_plan, visual, work
from scripts import restore_operational_text as restorer


class OperationalRestoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.index, self.source, self.report = (root / name for name in ("records.jsonl", "source.json", "report.json"))
        self.provenance = {}
        self.damaged = []
        for identity in ("capability:a", "capability:b", "repair:c"):
            original = {"prompt": "鏡頭。", "configuration": {"basis": "未重算"}, "tags": ["動態"]}
            fields = [(["prompt"], original["prompt"]), (["configuration", "basis"], "未重算"),
                      (["tags", 0], "動態")]
            legacy = visual.prompt_pin_checksum(original["prompt"], "")
            row = {"id": identity, "prompt": "???", "negative": "", "configuration": {"basis": "???"},
                   "tags": ["??"], "prompt_fingerprint": knowledge.PROMPT_FINGERPRINT,
                   "legacy_prompt_pin": {"sha256": legacy}, "sha256": "old"}
            self.damaged.append(row)
            historical_sha = scene_plan.checksum(row | original | {"sha256": legacy})
            self.provenance[identity] = {"origin": "historical", "expected_prompt_sha256": legacy,
                                         "expected_record_sha256_text_only": historical_sha,
                                         "fields": [{"field": path, "original": [value]} for path, value in fields]}
        self.before = b"".join(visual.stable_json(row).encode("utf-8") + b"\n" for row in self.damaged)
        self.index.write_bytes(self.before)
        self.write_receipt(self.provenance)
        self.enterContext(patch.object(restorer, "PROVENANCE_SHA256", visual.digest(self.source.read_bytes())))
        self.enterContext(patch.object(knowledge, "commit_id", side_effect=lambda value: value))
        self.enterContext(patch.object(knowledge, "git", return_value=self.before))

    def write_receipt(self, provenance):
        self.source.write_text(json.dumps({"target": "historical", "provenance": provenance}, ensure_ascii=False),
                               encoding="utf-8")

    def test_each_ascii_equivalent_edit_is_rejected_before_publication(self):
        for identity, evidence in self.provenance.items():
            for field_index, field in enumerate(evidence["fields"]):
                with self.subTest(identity=identity, field=field["field"]):
                    edited = copy.deepcopy(self.provenance)
                    original = field["original"][0]
                    edited[identity]["fields"][field_index]["original"][0] = "改" + original[1:]
                    self.write_receipt(edited)
                    with self.assertRaisesRegex(ValueError, "trusted provenance"):
                        restorer.restore(self.index, self.source, self.report, "base")
                    self.assertEqual(self.index.read_bytes(), self.before)
                    self.assertFalse(self.report.exists())

    def test_tampering_cannot_overwrite_already_restored_text(self):
        restorer.restore(self.index, self.source, self.report, "base")
        expected = self.index.read_bytes(), self.report.read_bytes()
        edited = copy.deepcopy(self.provenance)
        edited["repair:c"]["fields"][1]["original"][0] = "已重算"
        self.write_receipt(edited)
        with self.assertRaisesRegex(ValueError, "trusted provenance"):
            restorer.restore(self.index, self.source, self.report)
        self.assertEqual((self.index.read_bytes(), self.report.read_bytes()), expected)

    def test_report_write_failure_leaves_index_unchanged_and_retryable(self):
        occupied = self.report.with_name("blocked")
        occupied.write_bytes(b"existing file")
        before = self.index.stat()
        with self.assertRaises(OSError):
            restorer.restore(self.index, self.source, occupied / "report.json", "base")
        self.assertEqual(self.index.read_bytes(), self.before)
        self.assertEqual((self.index.stat().st_ino, self.index.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        restorer.restore(self.index, self.source, self.report, "base")
        self.assertEqual(json.loads(self.report.read_bytes())["matching_fields"], 9)
        self.assertNotEqual(self.index.read_bytes(), self.before)

    def test_index_replace_failure_keeps_previous_report_or_removes_new_one(self):
        write = visual.write

        def fail_index(path, data):
            if path == self.index:
                raise PermissionError("index is locked by another process")
            write(path, data)

        with patch.object(visual, "write", side_effect=fail_index):
            for prior in (None, b"previous report"):
                with self.subTest(prior=prior):
                    if prior is not None:
                        self.report.write_bytes(prior)
                    with self.assertRaises(PermissionError):
                        restorer.restore(self.index, self.source, self.report, "base")
                    self.assertEqual(self.index.read_bytes(), self.before)
                    self.assertEqual(self.report.read_bytes() if self.report.exists() else None, prior)

    def test_historical_record_pin_checks_nested_fields_and_punctuation(self):
        for identity, evidence in self.provenance.items():
            for i, field in enumerate(evidence["fields"]):
                with self.subTest(identity=identity, field=field["field"]):
                    original = field["original"][0]
                    edited = copy.deepcopy(self.provenance)
                    replacement = original[:-1] + "！" if field["field"] == ["prompt"] else "改" + original[1:]
                    edited[identity]["fields"][i]["original"][0] = replacement
                    self.write_receipt(edited)
                    with patch.object(restorer, "PROVENANCE_SHA256", visual.digest(self.source.read_bytes())):
                        with self.assertRaisesRegex(ValueError, "historical text-only record pin"):
                            restorer.restore(self.index, self.source, self.report, "base")
                    self.assertEqual(self.index.read_bytes(), self.before)
                    self.assertFalse(self.report.exists())

    def test_original_anchor_can_be_replayed_after_success(self):
        restorer.restore(self.index, self.source, self.report, "base")
        before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in (self.index, self.report)]
        restorer.restore(self.index, self.source, self.report, "base")
        self.assertEqual([(path.read_bytes(), path.stat().st_mtime_ns) for path in (self.index, self.report)], before)
        self.index.write_bytes(self.index.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "declared Git blob"):
            restorer.restore(self.index, self.source, self.report, "base")

    def test_hard_stop_around_index_publication_is_recoverable(self):
        child = """
import os, sys
from pathlib import Path
from clapperboard import operational_knowledge as knowledge, visual
from scripts import restore_operational_text as restorer
index, source, report = map(Path, sys.argv[1:4])
original = index.read_bytes()
knowledge.git = lambda *args: original
knowledge.commit_id = lambda value: value
restorer.PROVENANCE_SHA256 = visual.digest(source.read_bytes())
write = visual.write
def interrupt(path, content):
    if path == index:
        if sys.argv[4] == 'after':
            write(path, content)
        os._exit(73)
    write(path, content)
visual.write = interrupt
restorer.restore(index, source, report, 'base')
"""
        for phase in ("before", "after"):
            for old_report in (False, True):
                with self.subTest(phase=phase, old_report=old_report):
                    self.index.write_bytes(self.before)
                    if old_report:
                        self.report.write_bytes(b"older receipt")
                    else:
                        self.report.unlink(missing_ok=True)
                    stopped = subprocess.run([sys.executable, "-B", "-c", child, str(self.index), str(self.source),
                                              str(self.report), phase], capture_output=True, timeout=15)
                    self.assertEqual(stopped.returncode, 73, stopped.stderr)
                    self.assertFalse(self.report.exists())
                    prior_owner = json.loads(self.index.with_name(".records.lock").read_bytes())
                    self.assertNotEqual(prior_owner["pid"], os.getpid())
                    self.assertGreater(prior_owner["started_epoch"], 0)
                    self.assertIsNone(work.process_started(prior_owner["pid"]))
                    self.assertEqual(self.index.read_bytes() == self.before, phase == "before")
                    restorer.restore(self.index, self.source, self.report, "base")
                    receipt = json.loads(self.report.read_bytes())
                    self.assertEqual(receipt["matching_fields"], 9)
                    self.assertEqual(receipt["restored_index_sha256"], visual.digest(self.index.read_bytes()))

    def test_legacy_abandoned_record_lock_does_not_block_replay(self):
        self.index.with_name(".records.lock").touch()
        restorer.restore(self.index, self.source, self.report, "base")
        self.assertEqual(json.loads(self.report.read_bytes())["matching_fields"], 9)
        lock_owner = json.loads(self.index.with_name(".records.lock").read_bytes())
        self.assertEqual(lock_owner, {"pid": os.getpid(), "started_epoch": work.process_started(os.getpid())})

    def test_active_index_guard_blocks_competing_publication(self):
        with knowledge.records_guard(self.index):
            with self.assertRaises(OSError):
                restorer.restore(self.index, self.source, self.report, "base")
        self.assertEqual(self.index.read_bytes(), self.before)
        self.assertFalse(self.report.exists())

    def test_report_rename_failure_rolls_back_to_original_index_and_receipt(self):
        self.report.write_bytes(b"older receipt")
        replace = Path.replace

        def fail_when_publishing(path, target):
            if path.name == "report.json" and target == self.report:
                raise PermissionError("report replacement failed")
            return replace(path, target)

        with patch.object(Path, "replace", fail_when_publishing):
            with self.assertRaises(PermissionError):
                restorer.restore(self.index, self.source, self.report, "base")
        self.assertEqual(self.index.read_bytes(), self.before)
        self.assertEqual(self.report.read_bytes(), b"older receipt")
        restorer.restore(self.index, self.source, self.report, "base")
        self.assertEqual(json.loads(self.report.read_bytes())["restored_index_sha256"], visual.digest(self.index.read_bytes()))
