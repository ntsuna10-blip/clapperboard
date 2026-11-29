from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from uuid import uuid4

from dispatch import COMFY_NAMESPACE, REUSE_NAMESPACE, DispatchWorker, Observation
from episode_dag import EpisodePlanning
from job_queue import EPISODE_SOURCE, JobAction, JobMove, JobQueue, JobRetry
from receipts import Receipts
from workflows import Edge, Node, SaveWorkflow, Workflow, Workflows


class FixtureAdapter:
    namespace = "fixture-v1"
    capabilities = frozenset({"script", "board", "video", "compose"})

    def __init__(self):
        self.sent = []
        self.lookups = []
        self.observations = {}
        self.authorized = False

    def authorize(self, job_id, snapshot, node):
        if self.authorized:
            return {"scope": "isolated", "source": snapshot["plan_sha256"]}

    def submit(self, intent):
        self.sent.append(intent)
        if intent["node"]["kind"] == "script":
            raise TimeoutError()
        return Observation(intent["provider_job_id"], "SUCCEEDED", "b" * 64)

    def lookup(self, provider_job_id):
        self.lookups.append(provider_job_id)
        return self.observations.get(provider_job_id)


class TestDispatcher(unittest.TestCase):
    def test_shared_provider_failure_only_settles_current_consumers(self):
        with tempfile.TemporaryDirectory(prefix="ls4-shared-failure-") as root:
            jobs = JobQueue(Receipts.open(Path(root)).db_uri)
            source, receiver, detached = [str(uuid4()) for _ in range(3)]
            original, other, short, cancelled = [str(uuid4()) for _ in range(4)]
            snapshot = json.dumps({"workflow": {"title": "fixture"}})
            rows = (
                (source, str(uuid4()), original, COMFY_NAMESPACE, "RUNNING", "{}"),
                (receiver, str(uuid4()), short, REUSE_NAMESPACE, "WAITING_SHARED",
                 json.dumps({"shared_request": {"provider_job_id": original}})),
                (detached, str(uuid4()), cancelled, REUSE_NAMESPACE, "CANCELLED",
                 json.dumps({"shared_request": {"provider_job_id": original}})),
                (detached, str(uuid4()), other, REUSE_NAMESPACE, "WAITING_SHARED",
                 json.dumps({"shared_request": {"provider_job_id": str(uuid4())}})),
            )
            with closing(jobs.connect()) as db, db:
                db.executemany("INSERT INTO production_queue_v1 VALUES (?, ?, ?, 'QUEUED', 0, ?)",
                               [(job, str(uuid4()), snapshot, "2026-11-19T00:00:00") for job in (source, receiver, detached)])
                db.executemany("""
                    INSERT INTO node_dispatch_v1 (job_id,node_id,provider_job_id,namespace,status,intent,attempt)
                    VALUES (?,?,?,?,?,?,1)
                """, rows)
            adapter = FixtureAdapter()
            adapter.namespace = COMFY_NAMESPACE
            worker = DispatchWorker(jobs, adapter)
            failure = Observation(original, "FAILED", "d" * 64, "COMFY_OOM")
            worker.settle(original, failure)
            worker.settle(original, failure)
            job = jobs.get(receiver)
            assert job["revision"] == 1
            attempt, = job["node_attempts"]
            assert (attempt["status"], attempt["issue_code"], attempt["evidence_sha256"]) == ("FAILED", "COMFY_OOM", "d" * 64)
            assert [attempt["status"] for attempt in jobs.get(detached)["node_attempts"]] == ["CANCELLED", "WAITING_SHARED"]

    def test_twelve_locked_episode_plans_interleave_and_commit_their_actual_artifacts(self):
        with tempfile.TemporaryDirectory(prefix="ls4-episode-dag-") as root:
            uri = Receipts.open(Path(root)).db_uri
            jobs = JobQueue(uri)
            nodes = [Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "video", "compose")]
            workflow = Workflow(version=1, title="Fixture", nodes=nodes, edges=[
                Edge(source=nodes[i].id, target=nodes[i+1].id, output=port, input=port)
                for i, port in enumerate(("script", "shots", "video"))
            ])
            templates = Workflows(uri)
            template_ids = [uuid4() for _ in range(12)]
            ids = [str(uuid4()) for _ in range(12)]
            for index, (operation, template) in enumerate(zip(ids, template_ids, strict=True)):
                variant = workflow.model_copy(update={"title": f"Fixture {index}"})
                templates.save(SaveWorkflow(operation_id=template, workflow=variant))
                self.assertEqual(jobs.admit(operation, str(template), source=EPISODE_SOURCE)["status"], "QUEUED")
            first_template = str(template_ids[0])
            self.assertEqual(jobs.admit(str(uuid4()), first_template, source=EPISODE_SOURCE)["status"], "CAPACITY")
            self.assertEqual(jobs.admit(ids[0], first_template)["status"], "CONFLICT")
            adapter = EpisodePlanning()
            reopened = JobQueue(uri)
            first = DispatchWorker(jobs, adapter)
            with closing(jobs.connect()) as db, db:
                db.execute("""CREATE TRIGGER fail_local_plan BEFORE INSERT ON local_plan_artifacts_v1
                              BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                first.claim(build_local=adapter.build)
            self.assertNotIn("node_attempts", jobs.get(ids[0]))
            with closing(jobs.connect()) as db, db:
                db.execute("DROP TRIGGER fail_local_plan")
            second = DispatchWorker(reopened, adapter)

            with ThreadPoolExecutor(2) as workers:
                list(workers.map(lambda index: (first, second)[index % 2].claim(build_local=adapter.build), range(24)))
            with closing(jobs.connect()) as db:
                order = [tuple(row) for row in db.execute("SELECT job_id,node_id FROM node_dispatch_v1 ORDER BY sequence")]
            self.assertEqual(order, [(operation, str(node.id)) for node in nodes[:2] for operation in ids])
            self.assertIsNone(first.claim(build_local=adapter.build))
            after_restart = JobQueue(Receipts.open(Path(root)).db_uri)
            plan_hashes = set()
            for index, operation in enumerate(ids):
                job = after_restart.get(operation)
                self.assertEqual(job["snapshot"]["workflow"]["title"], f"Fixture {index}")
                script_attempt, board_attempt = job["node_attempts"]
                self.assertEqual([script_attempt["status"], board_attempt["status"]], ["SUCCEEDED", "SUCCEEDED"])
                script_json = json.loads(after_restart.local_artifact(operation, script_attempt["provider_job_id"]))
                board_json = json.loads(after_restart.local_artifact(operation, board_attempt["provider_job_id"]))
                self.assertEqual(script_json["plan_sha256"], board_json["plan_sha256"])
                self.assertEqual(board_json["script_sha256"], script_attempt["evidence_sha256"])
                self.assertEqual([shot["number"] for shot in board_json["shots"]], list(range(1, 16)))
                plan_hashes.add(board_json["plan_sha256"])
            self.assertEqual(len(plan_hashes), 12)
            script, board = jobs.get(ids[0])["node_attempts"]
            data = jobs.local_artifact(ids[0], board["provider_job_id"])
            self.assertEqual(json.loads(data)["script_sha256"], script["evidence_sha256"])
            self.assertEqual(len(json.loads(data)["shots"]), 15)
            self.assertIsNone(jobs.local_artifact(ids[1], board["provider_job_id"]))
            downstream = FixtureAdapter()
            downstream.authorized = True
            verifier = DispatchWorker(jobs, downstream)
            snapshot = jobs.get(ids[0])["snapshot"]
            with closing(jobs.connect()) as db, db:
                self.assertEqual(verifier.next_intent(db, ids[0], snapshot)["inputs"],
                                 {"shots": board["evidence_sha256"]})
                db.execute("UPDATE local_plan_artifacts_v1 SET payload=? WHERE provider_job_id=?",
                           (b"{}", board["provider_job_id"]))
                self.assertIsNone(verifier.next_intent(db, ids[0], snapshot))
            self.assertIsNone(jobs.local_artifact(ids[0], board["provider_job_id"]))
            self.assertFalse(jobs.get(ids[0])["node_attempts"][-1]["local_plan_artifact"])

    def test_existing_queue_and_older_writers_keep_compatible_schema(self):
        with tempfile.TemporaryDirectory(prefix="ls4-queue-upgrade-") as root:
            receipts = Receipts.open(Path(root))
            first, second = (str(uuid4()) for _ in range(2))
            template = str(uuid4())
            snapshot = '{"workflow":{"title":"Fixture"}}'
            legacy_attempt = str(uuid4())
            with closing(sqlite3.connect(receipts.db_uri + "?mode=rw", uri=True)) as db, db:
                db.execute("""
                    CREATE TABLE production_queue_v1 (
                        operation_id TEXT PRIMARY KEY, template_id TEXT, snapshot TEXT,
                        status TEXT, revision INTEGER, created_at TEXT
                    )
                """)
                db.execute("INSERT INTO production_queue_v1 VALUES (?, ?, ?, 'QUEUED', 0, ?)",
                           (first, template, snapshot, "2026-11-19T00:00:00"))
                db.execute("""
                    CREATE TABLE node_dispatch_v1 (
                        sequence INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, node_id TEXT NOT NULL,
                        provider_job_id TEXT NOT NULL UNIQUE, namespace TEXT NOT NULL, status TEXT NOT NULL,
                        intent TEXT NOT NULL, evidence_sha256 TEXT, retry_requested INTEGER NOT NULL DEFAULT 0,
                        attempt INTEGER NOT NULL, UNIQUE(job_id, node_id, attempt)
                    )
                """)
                db.execute("""
                    INSERT INTO node_dispatch_v1 (job_id, node_id, provider_job_id, namespace, status, intent, attempt)
                    VALUES (?, ?, ?, 'fixture-v1', 'UNKNOWN', '{}', 1)
                """, (first, str(uuid4()), legacy_attempt))
            jobs = JobQueue(receipts.db_uri)
            with closing(jobs.connect()) as db, db:
                db.execute("INSERT INTO production_queue_v1 VALUES (?, ?, ?, 'QUEUED', 0, ?)",
                           (second, template, snapshot, "2026-11-19T00:00:01"))
            self.assertEqual([entry["operation_id"] for entry in jobs.list()["entries"]], [first, second])
            attempt = jobs.get(first)["node_attempts"][0]
            self.assertEqual((attempt["provider_job_id"], attempt["status"]), (legacy_attempt, "UNKNOWN"))
            self.assertNotIn("issue_code", attempt)
            moved = jobs.move(second, JobMove(
                direction="up", revision=0, neighbor_id=first, neighbor_revision=0,
            ))
            self.assertEqual(moved["snapshot"], json.loads(snapshot))
            self.assertEqual([entry["operation_id"] for entry in JobQueue(receipts.db_uri).list()["entries"]],
                             [second, first])

    def test_fair_claims_and_original_reconciliation_survive_restart(self):
        with tempfile.TemporaryDirectory(prefix="ls4-dispatch-") as root:
            uri = Receipts.open(Path(root)).db_uri
            jobs = JobQueue(uri)
            templates = Workflows(uri)
            template_id = uuid4()
            nodes = [Node(id=uuid4(), kind=kind, title=kind)
                     for kind in ("script", "board", "video", "compose")]
            template = Workflow(version=1, title="Fixture", nodes=nodes, edges=[
                Edge(source=nodes[i].id, target=nodes[i+1].id, output=port, input=port)
                for i, port in enumerate(("script", "shots", "video"))
            ])
            templates.save(SaveWorkflow(operation_id=template_id, workflow=template))
            ids = [str(uuid4()) for _ in range(12)]
            for key in ids:
                jobs.admit(key, str(template_id))

            adapter = FixtureAdapter()
            self.assertIsNone(DispatchWorker(jobs, adapter).tick())
            adapter.authorized = True
            ranked = jobs.list()["entries"]
            first, second = ranked[:2]
            moved = jobs.move(second["operation_id"], JobMove(
                direction="up", revision=0, neighbor_id=first["operation_id"], neighbor_revision=0,
            ))
            self.assertEqual(moved["queue_rank"], first["queue_rank"])
            DispatchWorker(jobs, adapter).tick()
            self.assertEqual(adapter.sent[0]["job_id"], second["operation_id"])
            with ThreadPoolExecutor(4) as threads:
                list(threads.map(lambda _: DispatchWorker(jobs, adapter).tick(), range(11)))
            self.assertCountEqual([row["job_id"] for row in adapter.sent], ids)
            self.assertTrue(all(row["node"]["kind"] == "script" for row in adapter.sent))

            sent = adapter.sent[0]
            reopened = DispatchWorker(JobQueue(uri), adapter)
            self.assertIsNone(reopened.tick())
            self.assertEqual(jobs.act(sent["job_id"], JobAction(action="cancel", revision=0))["status"],
                             "CONFLICT")
            self.assertEqual(reopened.reconcile(sent["provider_job_id"])["status"], "UNKNOWN")
            self.assertEqual(adapter.lookups, [sent["provider_job_id"]])
            wrong = str(uuid4())
            adapter.observations[sent["provider_job_id"]] = Observation(wrong, "SUCCEEDED", "a" * 64)
            self.assertEqual(reopened.reconcile(sent["provider_job_id"])["status"], "UNKNOWN")
            adapter.observations[sent["provider_job_id"]] = Observation(
                sent["provider_job_id"], "SUCCEEDED", "a" * 64,
            )
            self.assertEqual(reopened.reconcile(sent["provider_job_id"])["status"], "SUCCEEDED")
            ready = reopened.tick()
            self.assertEqual(ready["job_id"], sent["job_id"])
            self.assertEqual(ready["node"]["kind"], "board")
            self.assertEqual(ready["inputs"], {"script": "a" * 64})
            self.assertEqual(len(adapter.sent), 13)

            failed_job = adapter.sent[1]
            provider = failed_job["provider_job_id"]
            node = failed_job["node"]["id"]
            failed_id = failed_job["job_id"]
            revision = jobs.get(failed_id)["revision"]
            request = JobRetry(revision=revision, node_id=node, provider_job_id=provider)
            self.assertEqual(jobs.request_retry(failed_id, request)["status"], "CONFLICT")
            adapter.observations[provider] = Observation(provider, "FAILED", "c" * 64)
            self.assertEqual(reopened.reconcile(provider)["status"], "FAILED")
            wrong_id = JobRetry(revision=revision, node_id=node, provider_job_id=wrong)
            self.assertEqual(jobs.request_retry(failed_id, wrong_id)["status"], "CONFLICT")
            self.assertEqual(jobs.request_retry(failed_id, request)["retry"]["provider_job_id"], provider)
            self.assertEqual(jobs.request_retry(failed_id, request)["status"], "CONFLICT")
            paused = jobs.act(sent["job_id"], JobAction(action="pause", revision=1))
            self.assertEqual(paused["status"], "PAUSED")
            retried = reopened.tick()
            self.assertEqual(retried["job_id"], failed_job["job_id"])
            self.assertEqual(retried["node"]["id"], node)
            self.assertEqual(retried["attempt"], 2)
            self.assertNotEqual(retried["provider_job_id"], provider)
            receipt = jobs.get(failed_id)
            stale_attempt = JobRetry(revision=receipt["revision"], node_id=node, provider_job_id=provider)
            self.assertEqual(jobs.request_retry(failed_id, stale_attempt)["status"], "CONFLICT")
            self.assertEqual([entry["status"] for entry in jobs.get(failed_job["job_id"])["node_attempts"]],
                             ["FAILED", "UNKNOWN"])

            # A restart after committing intent but before the network call still queries the same ID.
            stranded = adapter.sent[2]
            provider = stranded["provider_job_id"]
            self.assertEqual(reopened.read(provider)["status"], "UNKNOWN")
            adapter.observations[provider] = Observation(provider, "SUCCEEDED", "d" * 64)
            reopened.reconcile(provider)
            claim = reopened.claim()
            self.assertEqual(claim["node"]["kind"], "board")
            sent_count = len(adapter.sent)
            again = DispatchWorker(JobQueue(uri), adapter)
            self.assertIsNone(again.tick())
            self.assertEqual(again.reconcile(claim["provider_job_id"])["status"], "UNKNOWN")
            self.assertEqual(len(adapter.sent), sent_count)

            child = """
import json
import sys
from dispatch import DispatchWorker
from job_queue import JobQueue

class RestartedAdapter:
    namespace = "fixture-v1"
    capabilities = frozenset({"script", "board", "video", "compose"})

    def submit(self, intent):
        raise AssertionError("unexpected resend")

    def lookup(self, provider_job_id):
        assert provider_job_id == sys.argv[2]
        return None

worker = DispatchWorker(JobQueue(sys.argv[1]), RestartedAdapter())
assert worker.tick() is None
print(json.dumps(worker.reconcile(sys.argv[2])))
"""
            process = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", child, uri,
                                      claim["provider_job_id"]],
                                     check=True, capture_output=True, text=True, encoding="utf-8", timeout=10)
            self.assertEqual(json.loads(process.stdout)["status"], "UNKNOWN")

            stopping = jobs.get(claim["job_id"])
            cancelled = jobs.act(claim["job_id"], JobAction(action="cancel", revision=stopping["revision"]))
            self.assertEqual(cancelled["status"], "CANCELLING")
            self.assertEqual(jobs.list()["active_count"], 12)
            replacement = str(uuid4())
            self.assertEqual(jobs.admit(replacement, str(template_id))["status"], "CAPACITY")
            with closing(jobs.connect()) as legacy, self.assertRaises(sqlite3.IntegrityError), legacy:
                legacy.execute("INSERT INTO production_queue_v1 VALUES (?, ?, ?, 'QUEUED', 0, ?)",
                               (replacement, str(template_id), '{}', '2026-11-19T00:00:00'))
            self.assertEqual(jobs.act(claim["job_id"], JobAction(
                action="archive", revision=cancelled["revision"],
            ))["status"], "CONFLICT")
            self.assertEqual(again.reconcile(claim["provider_job_id"])["status"], "UNKNOWN")
            self.assertIsNone(again.tick())
            self.assertEqual(len(adapter.sent), sent_count)
            other = jobs.get(sent["job_id"])
            adapter.observations[claim["provider_job_id"]] = Observation(
                claim["provider_job_id"], "SUCCEEDED", "e" * 64,
            )
            self.assertEqual(again.reconcile(claim["provider_job_id"])["status"], "SUCCEEDED")
            settled = JobQueue(uri).get(claim["job_id"])
            self.assertEqual((settled["status"], settled["revision"]), ("CANCELLED", cancelled["revision"] + 1))
            self.assertEqual(settled["node_attempts"][-1]["provider_job_id"], claim["provider_job_id"])
            self.assertEqual(jobs.get(sent["job_id"]), other)
            self.assertEqual(jobs.list()["active_count"], 11)
            self.assertIsNone(again.tick())

            self.assertEqual(jobs.act(sent["job_id"], JobAction(action="resume", revision=2))["status"],
                             "QUEUED")
            self.assertEqual(reopened.tick()["node"]["kind"], "video")
            self.assertEqual(reopened.tick()["node"]["kind"], "compose")
            completed = jobs.get(sent["job_id"])
            self.assertEqual(completed["status"], "COMPLETED")
            self.assertEqual(jobs.list()["active_count"], 10)
            self.assertEqual(jobs.act(sent["job_id"], JobAction(
                action="archive", revision=completed["revision"],
            ))["status"], "ARCHIVED")
            self.assertEqual(jobs.admit(replacement, str(template_id))["status"], "QUEUED")
