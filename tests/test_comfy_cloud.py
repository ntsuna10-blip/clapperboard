from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from clapperboard.comfy_cloud import ComfyCloudClient, ComfyCloudError, CloudSpendUnbounded


JOB = "7f3d2c1b-9a8e-4d6f-b012-3c4d5e6f7a8b"
ASSET = "9f8a1c0d-2b3e-4f56-9a01-3c4d5e6f7a8b"
KEY = "comfy-mock-secret-not-for-logs"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aY1sAAAAASUVORK5CYII="
)
GRAPH = {"1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}}}


@contextmanager
def mock_cloud():
    routes = {}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.respond()

        def do_POST(self):
            self.respond()

        def respond(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append((self.command, self.path, self.headers, body))
            response = routes.get((self.command, self.path), (404, {}))
            if callable(response):
                response = response(body)
            status, payload, *extra_headers = response
            self.send_response(status)
            for name, value in (extra_headers[0] if extra_headers else {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        yield ComfyCloudClient("COMFY_TEST_TOKEN", _base_url=url), url, routes, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class TestComfyCloud(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {"COMFY_TEST_TOKEN": KEY})
        environment.start()
        self.addCleanup(environment.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp_path = Path(temp.name)
        server = mock_cloud()
        self.cloud = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)

    def test_discovery_reports_unavailable_nodes(self):
        client, _, routes, calls = self.cloud
        routes["GET", "/api/features"] = (200, {"supports_preview_metadata": True})
        routes["GET", "/api/object_info"] = (200, {"LoadImage": {"input": {"required": {}}}})

        result = client.discover(("LoadImage", "MissingNode"))

        assert result["missing_nodes"] == ["MissingNode"]
        assert calls[0][2]["X-API-Key"] == KEY

    def test_object_info_queries_only_the_cloud_inventory_and_filters_classes(self):
        client, _, routes, calls = self.cloud
        routes["GET", "/api/object_info"] = (200, {"LoadImage": {}, "SaveImage": {}})
        self.assertEqual(client.object_info(["LoadImage", "Uninstalled"]), {"LoadImage": {}})
        self.assertEqual([(method, path) for method, path, _, _ in calls], [("GET", "/api/object_info")])

    def test_denied_cloud_account_does_not_fall_back_or_reveal_a_credential(self):
        client, _, routes, calls = self.cloud
        routes["GET", "/api/object_info"] = (403, {"error": {"message": KEY}})
        with self.assertRaisesRegex(ComfyCloudError, "HTTP 403") as raised:
            client.object_info(["LoadImage"])
        self.assertNotIn(KEY, str(raised.exception))
        self.assertEqual([(method, path) for method, path, _, _ in calls], [("GET", "/api/object_info")])

    def test_discovery_rejects_an_echoed_key(self):
        client, _, routes, _ = self.cloud
        echoed = b'{"details":{"unexpected":"\\u0063' + KEY[1:].encode() + b'"}}'
        routes["GET", "/api/features"] = (200, echoed)
        routes["GET", "/api/object_info"] = (200, {})
        with self.assertRaises(ComfyCloudError) as raised:
            client.discover()
        assert KEY not in str(raised.exception)

    def test_billing_converts_the_provider_units_without_attributing_jobs(self):
        client, _, routes, calls = self.cloud
        billing = "/api/billing/usage/timeseries?group_by=product&granularity=month&months=1"
        routes["GET", billing] = (200, {"starting_on": "2026-11-05T00:00:00Z", "ending_before": "2026-12-05T00:00:00Z",
                                       "summary": {"spend_micros": 2_975_000, "balance": {"amount_micros": 4250,
                                                    "prepaid_balance_micros": 2250, "cloud_credit_balance_micros": 2000,
                                                    "currency": "USD"}}})
        result = client.billing()
        self.assertEqual(result["billed_spend_usd"], "2.975")
        self.assertEqual(result["workspace_balance"]["available"], "42.5")
        self.assertEqual(result["workspace_balance"]["credit_equivalent_at_published_rate"], "8967.5")
        self.assertIsNone(result["per_job_actual_credits"])
        assert calls[0][2]["X-API-Key"] == KEY


    def test_production_submission_fails_closed_before_upload(self):
        client = ComfyCloudClient("COMFY_TEST_TOKEN")
        intent = self.tmp_path / "intent.json"

        with self.assertRaises(CloudSpendUnbounded):
            client.submit(GRAPH, intent_path=intent, max_job_credits="2")

        assert not intent.exists()


    def test_submit_persists_graph_and_asset_hashes_before_request(self):
        client, _, routes, calls = self.cloud
        intent = self.tmp_path / "intent.json"
        reference = self.tmp_path / "private filename.png"
        reference.write_bytes(PNG)
        seen_intents = []
        routes["POST", "/api/v2/assets"] = (201, {"id": ASSET, "hash": "blake3:abc"})

        def accept(body):
            seen_intents.append(json.loads(intent.read_text()))
            return 201, {"id": JOB, "status": "queued", "outputs": []}

        routes["POST", "/api/v2/jobs"] = accept
        result = client.submit(GRAPH, inputs={("1", "image"): reference}, intent_path=intent,
                               idempotency_key="reservation-1", max_job_credits="2")

        assert b"private filename" not in calls[0][3]
        assert b'name="file_path"' in calls[0][3]
        assert b'name="content_type"' in calls[0][3]
        assert PNG in calls[0][3]
        assert calls[1][2]["Authorization"] == f"Bearer {KEY}"
        assert calls[1][2]["Idempotency-Key"] == "reservation-1"
        assert json.loads(calls[1][3])["workflow"]["1"]["inputs"]["image"] == {
            "__type": "core/ASSET", "info": {"id": ASSET},
        }
        assert seen_intents[0]["status"] == "submitting"
        assert seen_intents[0]["inputs"][0]["sha256"] == hashlib.sha256(PNG).hexdigest()
        assert seen_intents[0]["submitted_graph_sha256"]
        assert result["job_id"] == JOB
        assert result["actual_credits"] is None
        assert KEY not in intent.read_text()

    def test_asset_must_match_the_hash_pinned_by_the_work_receipt(self):
        client, _, _, calls = self.cloud
        intent = self.tmp_path / "intent.json"
        reference = self.tmp_path / "reference.png"
        reference.write_bytes(PNG)
        with self.assertRaisesRegex(ComfyCloudError, "workflow receipt"):
            client.submit(GRAPH, inputs={("1", "image"): reference},
                          input_hashes={("1", "image"): "0" * 64}, intent_path=intent, max_job_credits="2")
        self.assertFalse(intent.exists())
        self.assertEqual(calls, [])

    def test_multiple_bindings_of_the_same_bytes_reuse_the_uploaded_asset(self):
        client, _, routes, calls = self.cloud
        reference = self.tmp_path / "ref.png"
        reference.write_bytes(PNG)
        routes["POST", "/api/v2/assets"] = (201, {"id": ASSET, "hash": "blake3:abc"})
        routes["POST", "/api/v2/jobs"] = (201, {"id": JOB, "status": "queued", "outputs": []})
        graph = GRAPH | {"2": GRAPH["1"]}
        result = client.submit(graph, intent_path=self.tmp_path / "intent.json", max_job_credits="2",
                               inputs={("1", "image"): reference, ("2", "image"): reference})

        assert len([call for call in calls if call[1] == "/api/v2/assets"]) == 1
        assert [record["asset_id"] for record in result["inputs"]] == [ASSET, ASSET]


    def test_ambiguous_submission_is_never_reposted_and_recovers_matching_job(self):
        client, _, routes, calls = self.cloud
        intent = self.tmp_path / "intent.json"
        routes["POST", "/api/v2/jobs"] = (500, {"error": {"message": KEY}})
        with self.assertRaises(ComfyCloudError) as first:
            client.submit(GRAPH, intent_path=intent, max_job_credits="2")
        assert KEY not in str(first.exception)
        with self.assertRaisesRegex(ComfyCloudError, "provider job ID"):
            client.submit(GRAPH, intent_path=intent, max_job_credits="2")
        assert len(calls) == 1

        routes["GET", f"/api/v2/jobs/{JOB}/workflow"] = (200, {"format": "api", "workflow": {}})
        with self.assertRaisesRegex(ComfyCloudError, "workflow"):
            client.status(intent, job_id=JOB)
        assert json.loads(intent.read_text())["job_id"] is None
        routes["GET", f"/api/v2/jobs/{JOB}/workflow"] = (200, {"format": "api", "workflow": GRAPH})
        routes["GET", f"/api/v2/jobs/{JOB}"] = (200, {"id": JOB, "status": "running", "outputs": []})
        assert client.status(intent, job_id=JOB)["job_id"] == JOB
        routes["POST", f"/api/v2/jobs/{JOB}/cancel"] = (200, {"id": JOB, "status": "canceling", "outputs": []})
        assert client.cancel(intent)["status"] == "canceling"

    def test_rejected_submission_records_zero_cost_without_retrying(self):
        client, _, routes, calls = self.cloud
        intent = self.tmp_path / "intent.json"
        routes["POST", "/api/v2/jobs"] = (402, {"error": {"code": "insufficient_credits"}})

        result = client.submit(GRAPH, intent_path=intent, max_job_credits="2")

        assert result["actual_credits"] == "0"
        assert result["submission_definitively_rejected"]
        assert client.submit(GRAPH, intent_path=intent, max_job_credits="2") == result
        assert len(calls) == 1

    def test_existing_submission_cannot_be_resumed_with_different_input_bytes(self):
        client, _, routes, calls = self.cloud
        intent = self.tmp_path / "intent.json"
        reference = self.tmp_path / "reference.png"
        reference.write_bytes(PNG)
        inputs = {("1", "image"): reference}
        routes["POST", "/api/v2/assets"] = (201, {"id": ASSET})
        routes["POST", "/api/v2/jobs"] = (201, {"id": JOB, "status": "queued", "outputs": []})
        routes["GET", f"/api/v2/jobs/{JOB}"] = (200, {"id": JOB, "status": "running", "outputs": []})
        client.submit(GRAPH, intent_path=intent, max_job_credits="2", inputs=inputs)
        reference.write_bytes(b"changed")

        with self.assertRaisesRegex(ComfyCloudError, "input pins"):
            client.submit(GRAPH, intent_path=intent, max_job_credits="2", inputs=inputs)

        assert len(calls) == 2


    def test_download_strips_redirect_auth_and_pins_output(self):
        client, url, routes, calls = self.cloud
        intent = self.tmp_path / "intent.json"
        output = {"id": ASSET, "node_id": "9", "name": "out.png", "type": "image", "size_bytes": len(PNG),
                  "content_type": "image/png", "url": "https://untrusted.invalid/credential", "job_id": JOB}
        routes["POST", "/api/v2/jobs"] = (201, {"id": JOB, "status": "succeeded", "outputs": [output]})
        routes["GET", f"/api/v2/assets/{ASSET}/content"] = (302, b"", {"Location": url + "/signed?opaque=secret"})
        routes["GET", "/signed?opaque=secret"] = (200, PNG, {"Content-Type": "image/png"})
        client.submit(GRAPH, intent_path=intent, max_job_credits="2")
        target = self.tmp_path / "out.png"

        with patch("clapperboard.comfy_cloud._decode_media") as decode:
            pinned = client.download(intent, target, kind="image", output_node="9", validate=lambda path: None)
        assert decode.call_count == 1

        assert target.read_bytes() == PNG
        assert pinned["sha256"] == hashlib.sha256(PNG).hexdigest()
        assert calls[-1][2].get("Authorization") is None
        assert "opaque=" not in intent.read_text()
        assert "untrusted.invalid" not in intent.read_text()
        target.write_bytes(b"changed")
        with self.assertRaisesRegex(ComfyCloudError, "pinned"):
            client.download(intent, target, kind="image", output_node="9", validate=lambda path: None)


    def test_download_refuses_corrupt_output(self):
        client, _, routes, _ = self.cloud
        intent = self.tmp_path / "intent.json"
        target = self.tmp_path / "out.png"
        output = {"id": ASSET, "node_id": "9", "name": "out.png", "type": "image", "size_bytes": 3,
                  "content_type": "image/png", "job_id": JOB}
        routes["POST", "/api/v2/jobs"] = (201, {"id": JOB, "status": "succeeded", "outputs": [output]})
        routes["GET", f"/api/v2/assets/{ASSET}/content"] = (200, b"bad", {"Content-Type": "image/png"})
        client.submit(GRAPH, intent_path=intent, max_job_credits="2")

        with self.assertRaisesRegex(ComfyCloudError, "media"):
            client.download(intent, target, kind="image", validate=lambda path: None)

        assert not target.exists()
