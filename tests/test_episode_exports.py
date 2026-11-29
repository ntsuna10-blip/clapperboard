from contextlib import closing
from hashlib import sha256
import json
import subprocess
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

from content_index import digest_json
from episode_exports import EXPORT_PATH, EpisodeExports, export_lock
from episode_review import MANIFEST, SOURCES_NAME, EpisodeReview
from receipts import Receipts
from studio import StudioServer


SNAPSHOT = {"voice_receipt_sha256": "a" * 64, "renderers": {"fixture": "b" * 64}, "engine": {}}


def seed(jobs, operation, status):
    with closing(jobs.connect()) as db, db:
        db.execute("INSERT INTO episode_exports_v1 (operation_id,status,snapshot,created_at) VALUES (?,?,?,?)",
                   (operation, status, json.dumps(SNAPSHOT), "2026-11-19T00:00:00+00:00"))


def test_retired_export_preserves_receipt_and_blocks_new_operations(tmp_path):
    receipts = Receipts.open(tmp_path)
    original = str(uuid4())
    seed(EpisodeExports(receipts), original, "QUEUED")
    with StudioServer(0, receipts) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = server.origin + EXPORT_PATH
            with urlopen(endpoint + "/" + original, timeout=5) as response:
                canceled = json.load(response)
            assert (canceled["operation_id"], canceled["status"], canceled["reason"]) == (original, "CANCELED", "COMFY_ONLY")
            def submit(operation):
                return urlopen(Request(endpoint, json.dumps({"operation_id": operation, "defer_to_daylight": True}).encode(),
                                       {"Origin": server.origin, "Content-Type": "application/json"}), timeout=5)
            with submit(original) as response:
                assert json.load(response) == canceled
            new = str(uuid4())
            with pytest.raises(HTTPError) as rejected:
                submit(new)
            with rejected.value as response:
                assert response.code == 409
                assert json.load(response) == {"operation_id": new, "status": "BLOCKED", "reason": "COMFY_ONLY"}
            with urlopen(endpoint + "/" + new, timeout=5) as response:
                assert json.load(response)["status"] == "NOT_FOUND"
        finally:
            server.shutdown()
            thread.join(5)
    assert EpisodeExports(Receipts.open(tmp_path)).get(original) == canceled


@pytest.mark.parametrize("published", [True, False])
def test_running_legacy_receipt_is_reconciled_without_resubmission(tmp_path, monkeypatch, published):
    jobs = EpisodeExports(Receipts.open(tmp_path))
    operation = str(uuid4())
    seed(jobs, operation, "RUNNING")
    monkeypatch.setattr(EpisodeReview, "verified_manifest", lambda self: json.loads((self.directory / MANIFEST).read_bytes()))
    with export_lock(tmp_path) as held:
        assert held
        assert jobs.get(operation)["status"] == "RUNNING"
        if published:
            directory = EpisodeReview(tmp_path).directory
            directory.mkdir()
            inventory = json.dumps({"dialogue": {"source_receipt_sha256": SNAPSHOT["voice_receipt_sha256"]},
                                    "renderer_sources_sha256": SNAPSHOT["renderers"]}).encode()
            (directory / SOURCES_NAME).write_bytes(inventory)
            (directory / MANIFEST).write_text(json.dumps({"export_operation_id": operation,
                "export_snapshot_sha256": digest_json(SNAPSHOT), "files": {SOURCES_NAME: sha256(inventory).hexdigest()}}), encoding="utf-8")
    recovered = jobs.get(operation)
    assert recovered["status"] == ("SUCCEEDED" if published else "UNKNOWN")
    assert jobs.submit(operation) == recovered


def test_legacy_render_command_refuses_before_launch(tmp_path):
    output = tmp_path / "output"
    for flags in ([], ["--smoke"]):
        proc = subprocess.run([sys.executable, "-m", "production.export_animatic", str(tmp_path), str(output), *flags],
                              text=True, encoding="utf-8", capture_output=True, timeout=10)
        assert proc.returncode != 0 and "COMFY_ONLY" in proc.stderr
        assert not output.exists()
