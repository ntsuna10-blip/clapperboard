from contextlib import closing, contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from urllib.request import urlopen
from uuid import uuid4

from comfy_reconcile import ComfyReadback, json_sha256, oom_confirmed, run_reconciliation
from dispatch import DispatchWorker, Observation
from gpu_guard import GPUReading, GPUResourceGuard, TAIWAN
from job_queue import JobAction, JobQueue
from receipts import Receipts
from workflows import Edge, Node, SaveWorkflow, Workflow, Workflows


def test_readback_allows_only_verified_native_ltx_strength_conversion():
    from copy import deepcopy

    graph = {"22": {"class_type": "LTXVImgToVideoInplace", "inputs": {"strength": 1, "bypass": False}}}
    observed = deepcopy(graph)
    observed["22"]["inputs"]["strength"] = 1.0
    reader = ComfyReadback({"graph_sha256": json_sha256(graph)}, registered_graph=graph)
    assert reader.graph_matches(observed)
    assert not ComfyReadback(reader.approval).graph_matches(observed)
    observed["22"]["inputs"]["bypass"] = True
    assert not reader.graph_matches(observed)
    observed["22"]["inputs"] = {"strength": 0.99, "bypass": False}
    assert not reader.graph_matches(observed)


def test_restart_queries_original_only_and_waits_for_verified_artifact(tmp_path):
    requests = []
    version = ["0.45.0"]
    remote = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            requests.append(("GET", self.path))
            if self.path == "/system_stats":
                status, value = 200, {"system": {"comfyui_version": version[0]}}
            else:
                value = remote.get(self.path)
                status = 200 if value is not None else 404
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            requests.append(("POST", self.path))
            self.send_error(405)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as service:
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            verify_restarts(tmp_path, service.server_port, version, remote, requests)
        finally:
            service.shutdown()
            thread.join(5)


def verify_restarts(tmp_path, port, version, remote, requests):
    receipts = Receipts.open(tmp_path)
    jobs = JobQueue(receipts.db_uri)
    template_id = uuid4()
    job_id = str(uuid4())
    nodes = [Node(id=uuid4(), kind=kind, title=kind) for kind in ("script", "board", "video", "compose")]
    plan = Workflow(version=1, title="Fixture", nodes=nodes, edges=[
        Edge(source=nodes[i].id, target=nodes[i+1].id, output=port_name, input=port_name)
        for i, port_name in enumerate(("script", "shots", "video"))
    ])
    Workflows(receipts.db_uri).save(SaveWorkflow(operation_id=template_id, workflow=plan))
    jobs.admit(job_id, str(template_id))
    graph = {"1": {"class_type": "FixtureOnly", "inputs": {"text": "月台"}}}

    class Fixture(ComfyReadback):
        capabilities = frozenset({"script"})

        def authorize(self, job_id, snapshot, node):
            return {"port": port, "comfyui_version": "0.45.0", "graph_sha256": json_sha256(graph),
                    "input_sha256s": {}, "timeout_seconds": 20, "requested_mib": 100}

    worker = DispatchWorker(jobs, Fixture())
    intent = worker.claim()
    provider_id = intent["provider_job_id"]
    url = f"/api/jobs/{provider_id}"
    root = Path(__file__).resolve().parents[1]

    def restart(operation=job_id, original=provider_id):
        process = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-m", "comfy_reconcile",
             "--data-dir", str(tmp_path), operation, original],
            cwd=root, capture_output=True, check=True, timeout=12,
        )
        return json.loads(process.stdout)

    assert restart(str(uuid4()))["status"] == "UNKNOWN" and requests == []
    assert restart()["status"] == "UNKNOWN"
    assert requests == [("GET", "/system_stats"), ("GET", url)]

    version[0] = "0.45.1"
    assert restart()["status"] == "UNKNOWN"
    assert requests[-1] == ("GET", "/system_stats")
    assert requests.count(("GET", url)) == 1
    version[0] = "0.45.0"

    terminal = {
        "id": provider_id, "status": "completed", "execution_status": {"status_str": "success"},
        "workflow": {"prompt": graph}, "outputs": {"1": {"video": [{"filename": "never-opened.mp4"}]}},
    }
    remote[url] = {**terminal, "id": str(uuid4())}
    assert restart()["status"] == "UNKNOWN"
    remote[url] = {**terminal, "workflow": {"prompt": {}}}
    assert restart()["status"] == "UNKNOWN"
    remote[url] = {"id": provider_id, "status": "pending"}
    remote["/queue"] = {"queue_pending": [[0, provider_id, {}, {}, []]], "queue_running": []}
    assert restart()["status"] == "UNKNOWN"
    remote["/queue"]["queue_pending"][0][2] = graph
    assert restart()["status"] == "PROVIDER_QUEUED"
    del remote[url]
    assert restart()["status"] == "PROVIDER_QUEUED"
    remote[url] = {"id": provider_id, "status": "in_progress"}
    remote["/queue"] = {"queue_pending": [], "queue_running": [[0, provider_id, graph, {}, []]]}
    assert restart()["status"] == "RUNNING"
    remote[url]["status"] = "pending"
    remote["/queue"] = {"queue_pending": [[0, provider_id, graph, {}, []]], "queue_running": []}
    assert restart()["status"] == "RUNNING"
    remote[url] = terminal
    result = restart()
    assert result["status"] == "PROVIDER_COMPLETED" and result["evidence_sha256"] == json_sha256(terminal)
    assert result["observed_at"].endswith("+00:00")
    job = jobs.get(job_id)
    assert job["status"] == "QUEUED"
    assert job["node_attempts"][0]["status"] == "PROVIDER_COMPLETED"
    assert worker.claim() is None
    assert worker.settle(provider_id, None)["status"] == "PROVIDER_COMPLETED"
    previously_seen = len(requests)
    assert restart() == result and len(requests) == previously_seen
    assert all(method == "GET" and path in {"/system_stats", "/queue", url} for method, path in requests)

    # A digest by itself cannot promote a ComfyUI job.
    assert worker.settle(provider_id, Observation(provider_id, "SUCCEEDED", "a" * 64))["status"] == "PROVIDER_COMPLETED"

    operation = str(uuid4())
    jobs.admit(operation, str(template_id))
    clock = [datetime(2026, 11, 19, 13, tzinfo=TAIWAN).timestamp()]
    guard = GPUResourceGuard(jobs.db_uri, lambda: GPUReading(12_288, 8000), lambda: clock[0])
    failed_id = DispatchWorker(jobs, Fixture(), gpu_guard=guard).claim()["provider_job_id"]
    clock[0] += 21
    assert restart(operation, failed_id)["status"] == "UNKNOWN"
    assert guard.active() == {"operation_id": operation, "provider_job_id": failed_id, "state": "UNKNOWN"}
    message = {"prompt_id": failed_id, "node_id": "1", "exception_type": "torch.OutOfMemoryError",
               "traceback": ["private debugging fixture"], "exception_message": "private fixture"}
    status = {"status_str": "error", "messages": [["execution_error", message]]}
    assert not oom_confirmed(status, provider_id, graph)
    assert not oom_confirmed(status, failed_id, {"other": {}})
    failed_job = {"id": failed_id, "status": "failed", "execution_status": status, "workflow": {"prompt": graph}}
    remote[f"/api/jobs/{failed_id}"] = failed_job
    observed = restart(operation, failed_id)
    assert (observed["status"], observed["issue_code"], observed["evidence_sha256"]) == (
        "FAILED", "COMFY_OOM", json_sha256(failed_job),
    )
    assert guard.active() is None
    attempt = JobQueue(jobs.db_uri).get(operation)["node_attempts"][0]
    assert (attempt["provider_job_id"], attempt["status"], attempt["issue_code"]) == (failed_id, "FAILED", "COMFY_OOM")
    assert "private" not in json.dumps(attempt)
    count = len(requests)
    assert restart(operation, failed_id) == observed and len(requests) == count
    assert all(method == "GET" for method, _ in requests)

    verify_background(tmp_path, jobs, template_id, Fixture(), guard, remote, requests, graph)


def verify_background(tmp_path, jobs, template_id, adapter, guard, remote, requests, graph):
    operation = str(uuid4())
    jobs.admit(operation, str(template_id))
    worker = DispatchWorker(jobs, adapter, gpu_guard=guard)
    leased = worker.claim()
    original = leased["provider_job_id"]
    assert leased["job_id"] == operation
    other = str(uuid4())
    jobs.admit(other, str(template_id))
    unleased = DispatchWorker(jobs, adapter).claim()
    assert unleased["job_id"] == other

    class OnePass:
        done = False

        def is_set(self):
            return self.done

        def wait(self, seconds):
            self.done = True

    count = len(requests)
    run_reconciliation(jobs, guard, OnePass(), clock=lambda: datetime(2026, 11, 19, 2, tzinfo=TAIWAN).timestamp())
    assert len(requests) == count
    with closing(jobs.connect()) as db:
        sql = "UPDATE node_dispatch_v1 SET intent=? WHERE provider_job_id=?"
        for malformed in ("[]", "{}"):
            with db:
                db.execute(sql, (malformed, original))
            run_reconciliation(jobs, guard, OnePass(), clock=lambda: datetime(2026, 11, 19, 13, tzinfo=TAIWAN).timestamp())
            assert len(requests) == count
        with db:
            db.execute(sql, (json.dumps(leased), original))

    @contextmanager
    def studio_process():
        # Start the actual studio main path, with a daylight clock and short cadence for this fixture.
        launch = """
from datetime import datetime
from functools import partial
from gpu_guard import TAIWAN
import studio
studio.run_reconciliation = partial(studio.run_reconciliation, interval=.05,
    clock=lambda: datetime(2026, 11, 19, 13, tzinfo=TAIWAN).timestamp())
studio.main()
"""
        command = [sys.executable, "-X", "utf8", "-B", "-c", launch, "--data-dir", str(tmp_path), "--port", "0"]
        with subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                              encoding="utf-8") as service:
            try:
                origin = service.stdout.readline().strip()
                assert origin.startswith("http://127.0.0.1:")
                yield origin
            finally:
                if service.poll() is None:
                    service.terminate()
                service.wait(timeout=10)

    def wait_for(expected):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            attempt = worker.read(original)
            if attempt["status"] == expected:
                return attempt
            sleep(.04)
        raise AssertionError(f"Original did not reach {expected}: {attempt['status']}")

    with studio_process():
        wait_for("UNKNOWN")
        assert guard.active()["provider_job_id"] == original
    revision = jobs.get(operation)["revision"]
    assert jobs.act(operation, JobAction(action="cancel", revision=revision))["status"] == "CANCELLING"
    url = f"/api/jobs/{original}"
    remote[url] = {
        "id": original, "status": "completed", "execution_status": {"status_str": "success"},
        "workflow": {"prompt": graph},
    }
    with studio_process() as origin:
        finished = wait_for("PROVIDER_COMPLETED")
        assert finished["evidence_sha256"] == json_sha256(remote[url])
        with urlopen(f"{origin}/api/jobs/{operation}", timeout=5) as response:
            record = json.load(response)
        [published] = record["node_attempts"]
        assert record["status"] == "CANCELLED"
        assert (published["provider_job_id"], published["status"]) == (original, "PROVIDER_COMPLETED")
    assert guard.active() is None
    assert requests[count:] and all(method == "GET" and path in {"/system_stats", url} for method, path in requests[count:])
    assert worker.read(unleased["provider_job_id"])["status"] == "DISPATCHING"
