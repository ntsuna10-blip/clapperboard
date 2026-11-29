from concurrent.futures import ThreadPoolExecutor
import copy
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from job_queue import JobAction, JobQueue
from receipts import Receipts
from styles import PRESETS, freeze_workflow_style, image_style_prompt
from workflows import Node, SaveWorkflow, Workflow, Workflows


class JobQueueTests(unittest.TestCase):
    def test_atomic_admission_original_replay_and_revision(self):
        with tempfile.TemporaryDirectory() as root:
            uri = Receipts.open(Path(root)).db_uri
            templates = Workflows(uri)
            template_id, other_id = uuid4(), uuid4()
            nodes = [(uuid4(), kind) for kind in ("script", "board", "video", "compose")]
            ports = ("script", "shots", "video")
            for identity, title in ((template_id, "首集"), (other_id, "另存版本")):
                workflow = Workflow.model_validate_json(json.dumps({
                    "version": 1, "title": title,
                    "nodes": [{"id": str(key), "kind": kind, "title": kind} for key, kind in nodes],
                    "edges": [{"source": str(nodes[i][0]), "target": str(nodes[i+1][0]),
                               "output": port, "input": port} for i, port in enumerate(ports)],
                }, ensure_ascii=False))
                templates.save(SaveWorkflow(operation_id=identity, workflow=workflow))
            queue = JobQueue(uri)
            ids = [str(uuid4()) for _ in range(13)]
            with ThreadPoolExecutor(max_workers=13) as pool:
                records = list(pool.map(lambda key: queue.admit(key, str(template_id)), ids))
            self.assertCountEqual([row["status"] for row in records], ["QUEUED"] * 12 + ["CAPACITY"])
            admitted = next(record for record in records if record["status"] == "QUEUED")
            rejected = next(record for record in records if record["status"] == "CAPACITY")
            operation = admitted["operation_id"]
            reopened = JobQueue(uri)
            self.assertEqual(reopened.get(operation, verify_artifacts=False), admitted)
            self.assertEqual(reopened.admit(operation, str(template_id)), admitted)
            self.assertEqual(reopened.admit(operation, str(other_id))["status"], "CONFLICT")
            self.assertEqual(reopened.get(rejected["operation_id"])["status"], "UNKNOWN")
            self.assertFalse(admitted["execution_available"])
            self.assertEqual(admitted["snapshot"]["workflow"]["title"], "首集")

            def change(action, revision):
                return reopened.act(operation, JobAction(action=action, revision=revision))

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(lambda action: change(action, 0), ["pause", "cancel"]))
            self.assertIn("CONFLICT", [row["status"] for row in outcomes])
            latest = reopened.get(operation)
            if latest["status"] == "PAUSED":
                self.assertEqual(reopened.admit(rejected["operation_id"], str(template_id))["status"], "CAPACITY")
                latest = change("cancel", latest["revision"])
            self.assertEqual(latest["status"], "CANCELLED")
            self.assertEqual(change("archive", latest["revision"])["status"], "ARCHIVED")
            self.assertEqual(reopened.admit(rejected["operation_id"], str(template_id))["status"], "QUEUED")

    def test_corrupted_persisted_order_is_a_typed_failure(self):
        from dispatch import DispatchWorker

        with tempfile.TemporaryDirectory() as root:
            uri = Receipts.open(Path(root)).db_uri
            templates = Workflows(uri)
            template_id, operation = uuid4(), str(uuid4())
            nodes = [(uuid4(), kind) for kind in ("script", "board", "video", "compose")]
            ports = ("script", "shots", "video")
            workflow = Workflow.model_validate_json(json.dumps({
                "version": 1, "title": "順序檢查",
                "nodes": [{"id": str(key), "kind": kind, "title": kind} for key, kind in nodes],
                "edges": [{"source": str(nodes[i][0]), "target": str(nodes[i + 1][0]),
                           "output": port, "input": port} for i, port in enumerate(ports)],
            }, ensure_ascii=False))
            templates.save(SaveWorkflow(operation_id=template_id, workflow=workflow))
            queue = JobQueue(uri)
            admitted = queue.admit(operation, str(template_id))
            self.assertEqual(admitted["status"], "QUEUED")
            expected = admitted["snapshot"]["order"]
            self.assertEqual(len(expected), 4)
            database = Path.from_uri(uri)

            def store(order):
                snapshot = copy.deepcopy(admitted["snapshot"])
                snapshot["order"] = order
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("UPDATE production_queue_v1 SET snapshot=? WHERE operation_id=?",
                               (json.dumps(snapshot, ensure_ascii=False), operation))
                return snapshot

            class Adapter:
                namespace = "order-fixture"
                capabilities = frozenset({"script"})

                def authorize(self, *_args):
                    return None

            for corrupt in (list(reversed(expected)), expected[:-1],
                            expected[:-1] + [str(uuid4())]):
                snapshot = store(corrupt)
                record = queue.get(operation)
                self.assertEqual(record["execution_failure"]["failure"], "INVALID_PLAN")
                self.assertEqual(record["execution_failure"]["reason"], "PERSISTED_ORDER_INVALID")
                self.assertTrue(record["plan_problems"])
                self.assertEqual({entry["state"] for entry in record["execution_nodes"].values()},
                                 {"BLOCKED"})
                for entry in record["execution_nodes"].values():
                    self.assertEqual(entry["reasons"], ["PERSISTED_ORDER_INVALID"])
                    self.assertNotIn("WAITING_FOR_INPUTS", entry["reasons"])
                worker = DispatchWorker(queue, Adapter())
                with closing(queue.connect()) as db:
                    self.assertIsNone(worker.next_intent(db, operation, snapshot))
                self.assertEqual(worker.block_reason, "PERSISTED_ORDER_INVALID")

            store(expected)
            restored = queue.get(operation)
            self.assertNotIn("execution_failure", restored)
            self.assertNotIn("plan_problems", restored)

    def test_image_style_only_changes_explicit_new_candidate(self):
        profile = PRESETS["2D 喜劇"]
        original = Node(id=uuid4(), kind="image", title="原圖", prompt="同樣的構圖。")
        candidate = Node(id=uuid4(), kind="edit", title="候選", prompt="同樣的構圖。", apply_image_style=True)
        self.assertNotIn("apply_image_style", original.model_dump())
        snapshot = {"style_plan": freeze_workflow_style(profile, [original, candidate], locked_source=True)}
        self.assertEqual(image_style_prompt(snapshot, original.id), "")
        self.assertTrue(image_style_prompt(snapshot, candidate.id).startswith(candidate.prompt + "\n\n"))
        self.assertIn(profile.medium, image_style_prompt(snapshot, candidate.id))
        with self.assertRaises(ValueError):
            Node(id=uuid4(), kind="edit", title="已保存原圖", prompt="原構圖。",
                 apply_image_style=True, comfy_image_operation_id=uuid4())
