"""Reconcile an existing LS4 ComfyUI intent through read-only loopback HTTP."""
import argparse
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import sqlite3
from time import time
from uuid import UUID

from comfy_h3 import CLASSES as H3_CLASSES
from dispatch import COMFY_NAMESPACE, DispatchWorker, Observation
from gpu_guard import GPUResourceGuard, quiet_hours
from job_queue import CAPACITY, PROVIDER_UNRESOLVED, UNRESOLVED_PLACEHOLDERS, JobQueue
from receipts import DEFAULT_DATA_DIR


NAMESPACE = COMFY_NAMESPACE
MAX_RESPONSE = 2 * 1024 * 1024
OOM_TYPES = ("torch.OutOfMemoryError", "torch.cuda.OutOfMemoryError")
POLL_INTERVAL = 5


def json_sha256(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def oom_confirmed(execution_status, provider_job_id, prompt):
    messages = execution_status.get("messages")
    if not isinstance(messages, list):
        return False
    for message in messages:
        if (not isinstance(message, list) or len(message) != 2 or message[0] != "execution_error"
                or not isinstance(message[1], dict)):
            continue
        payload = message[1]
        node = payload.get("node_id")
        if (payload.get("prompt_id") == provider_job_id and isinstance(node, str) and node in prompt
                and payload.get("exception_type") in OOM_TYPES):
            return True
    return False


class ComfyReadback:
    namespace = NAMESPACE
    capabilities = frozenset()

    def __init__(self, approval=None, *, registered_graph=None):
        self.approval = approval
        self.registered_graph = registered_graph

    def authorize(self, job_id, snapshot, node):
        return None

    def submit(self, intent):
        raise RuntimeError("The reconciliation adapter cannot submit")

    @staticmethod
    def get(connection, path):
        connection.request("GET", path, headers={"Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                return {}
            body = response.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            return {}
        result = json.loads(body)
        return result if isinstance(result, dict) else {}

    def graph_matches(self, prompt):
        if not isinstance(prompt, dict):
            return False
        digest = self.approval["graph_sha256"]
        if json_sha256(prompt) == digest:
            return True
        original = self.registered_graph
        if not isinstance(original, dict) or json_sha256(original) != digest:
            return False
        corrected = deepcopy(prompt)
        h3_probe = any(node.get("class_type") in H3_CLASSES.values() for node in original.values())
        for key, node in original.items():
            kind = node.get("class_type")
            if kind == "LTXVImgToVideoInplace":
                field, expected = "strength", 1
            elif h3_probe and kind == "CreateVideo":
                field, expected = "fps", 24
            else:
                continue
            approved_input = node.get("inputs", {}).get(field)
            observed = corrected.get(key)
            if type(approved_input) is not int or approved_input != expected or not isinstance(observed, dict):
                continue
            if observed.get("class_type") != kind or not isinstance(observed.get("inputs"), dict):
                continue
            provider_input = observed["inputs"].get(field)
            if type(provider_input) is float and provider_input == float(expected):
                observed["inputs"][field] = expected
        return json_sha256(corrected) == digest

    def active_observation(self, connection, provider_job_id):
        # The ID endpoint omits the prompt for pending/running jobs.
        # Confirm the graph in the later queue snapshot without retaining other jobs.
        queue = self.get(connection, "/queue")
        matches = [
            (state, entry[2])
            for key, state in (("queue_pending", "PROVIDER_QUEUED"), ("queue_running", "RUNNING"))
            for entry in queue[key]
            if isinstance(entry, list) and len(entry) >= 3 and entry[1] == provider_job_id
        ]
        if len(matches) != 1:
            return None
        state, prompt = matches[0]
        if not self.graph_matches(prompt):
            return None
        return Observation(provider_job_id, state)

    def lookup(self, provider_job_id):
        approval = self.approval
        port = approval["port"]
        version = approval["comfyui_version"]
        with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as connection:
            try:
                stats = self.get(connection, "/system_stats")
                if stats["system"]["comfyui_version"] != version:
                    return None
                job = self.get(connection, f"/api/jobs/{provider_job_id}")
                if job.get("id") != provider_job_id:
                    return None
                state = job["status"]
                if state in ("pending", "in_progress"):
                    return self.active_observation(connection, provider_job_id)
                if state not in ("completed", "failed", "cancelled"):
                    return None
                prompt = job["workflow"]["prompt"]
                if not self.graph_matches(prompt):
                    return None
                execution_status = job["execution_status"]
                provider_status = execution_status["status_str"]
                terminal = {
                    ("completed", "success"): "PROVIDER_COMPLETED",
                    ("failed", "error"): "FAILED",
                    ("cancelled", "error"): "CANCELLED",
                }.get((state, provider_status))
                if terminal is not None:
                    issue = "COMFY_OOM" if terminal == "FAILED" and oom_confirmed(execution_status, provider_job_id, prompt) else None
                    return Observation(provider_job_id, terminal, json_sha256(job), issue)
            except (OSError, HTTPException, KeyError, TypeError, ValueError, RecursionError):
                return None
        return None


def reconcile(jobs, operation_id, provider_job_id, *, gpu_guard=None):
    observer = ComfyReadback()
    worker = DispatchWorker(jobs, observer)
    current = worker.read(provider_job_id)
    if current is None or (current.get("job_id"), current.get("adapter")) != (operation_id, NAMESPACE):
        return {"operation_id": operation_id, "provider_job_id": provider_job_id, "status": "UNKNOWN"}
    approval = current.get("approval")
    if (not isinstance(approval, dict) or type(approval.get("port")) is not int
            or not 0 < approval["port"] <= 65535
            or not isinstance(approval.get("comfyui_version"), str)
            or not re.fullmatch(r"\d{1,4}\.\d{1,4}\.\d{1,4}", approval["comfyui_version"])
            or not isinstance(approval.get("graph_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", approval["graph_sha256"])):
        return {"operation_id": operation_id, "provider_job_id": provider_job_id,
                "status": "BLOCKED", "reason": "ORIGINAL_PROVIDER_BINDING_MISSING"}
    observer.approval = approval
    with closing(jobs.connect()) as db:
        registered = db.execute("SELECT graph FROM comfy_browser_approvals_v1 WHERE job_id=? AND node_id=?",
                                (operation_id, current["node"]["id"])).fetchone()
    if registered:
        try:
            observer.registered_graph = json.loads(registered[0])
        except (TypeError, ValueError, RecursionError):
            pass
    worker = DispatchWorker(jobs, observer, gpu_guard=gpu_guard or GPUResourceGuard(jobs.db_uri))
    result = worker.reconcile(provider_job_id)
    receipt = {"operation_id": operation_id, "provider_job_id": provider_job_id,
               "status": result["status"], "evidence_sha256": result["evidence_sha256"],
               "observed_at": result["observed_at"]}
    if "issue_code" in result:
        receipt["issue_code"] = result["issue_code"]
    return receipt


def pending_originals(jobs, cursor):
    with closing(jobs.connect()) as db:
        return db.execute(f"""
            SELECT attempt.sequence, attempt.job_id, attempt.provider_job_id
            FROM node_dispatch_v1 AS attempt
            JOIN gpu_operations_v1 AS lease ON attempt.provider_job_id=lease.provider_job_id
            JOIN gpu_reservation_parents_v1 AS parent ON parent.operation_id=lease.operation_id
            WHERE attempt.sequence>? AND attempt.namespace=? AND lease.is_active=1
              AND lease.operation_id=attempt.provider_job_id AND parent.parent_operation_id=attempt.job_id
              AND attempt.status IN ({UNRESOLVED_PLACEHOLDERS})
            ORDER BY attempt.sequence LIMIT ?
        """, (cursor, NAMESPACE, *PROVIDER_UNRESOLVED, CAPACITY)).fetchall()


def run_reconciliation(jobs, guard, stop, *, clock=time, interval=POLL_INTERVAL):
    cursor = 0
    while not stop.is_set():
        try:
            now = clock()
            jobs.expire_shared(datetime.fromtimestamp(now, UTC))
            if not quiet_hours(now, 15):
                originals = pending_originals(jobs, cursor)
                if not originals and cursor:
                    cursor = 0
                    originals = pending_originals(jobs, cursor)
                for sequence, operation_id, provider_id in originals:
                    if stop.is_set() or quiet_hours(clock(), 15):
                        break
                    cursor = sequence
                    try:
                        reconcile(jobs, operation_id, provider_id, gpu_guard=guard)
                    except (ValueError, RecursionError):
                        # Leave malformed local evidence untouched for manual review.
                        continue
        except sqlite3.Error:
            # A transient store failure must not produce a provider mutation or a new ID.
            pass
        stop.wait(interval)


def canonical_id(value):
    parsed = UUID(value)
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError("Expected a canonical UUID4")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("operation_id", type=canonical_id)
    parser.add_argument("provider_job_id", type=canonical_id)
    args = parser.parse_args()
    path = args.data_dir.resolve() / "receipts.sqlite3"
    if not path.is_file():
        parser.error("The existing LS4 receipts.sqlite3 is missing")
    result = reconcile(JobQueue(path.as_uri()), args.operation_id, args.provider_job_id)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
