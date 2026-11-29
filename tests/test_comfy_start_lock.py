from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest

from comfy_submit import start_image_write_locked
from development.hold_comfy_start_image import hold_until_settled, read_terminal


def test_input_remains_readable_and_protected_until_the_original_is_terminal(tmp_path):
    win32file = pytest.importorskip("win32file")
    win32con = pytest.importorskip("win32con")
    pywintypes = pytest.importorskip("pywintypes")
    original = (Path(__file__).resolve().parents[1] / "production/references/P01-v1.png").read_bytes()
    path = tmp_path / "input.png"
    path.write_bytes(original)
    assert not start_image_write_locked(path)
    for allowed in (win32con.FILE_SHARE_WRITE, win32con.FILE_SHARE_DELETE):
        partial = win32file.CreateFile(str(path), win32con.GENERIC_READ, win32con.FILE_SHARE_READ | allowed,
                                       None, win32con.OPEN_EXISTING, 0, None)
        try:
            assert not start_image_write_locked(path)
        finally:
            partial.Close()
    observed = iter([None, {"status": "UNKNOWN"}, {"status": "PROVIDER_COMPLETED"}])
    events = []

    def observe():
        assert path.read_bytes() == original
        assert start_image_write_locked(path)
        for access in (win32con.GENERIC_WRITE, win32con.DELETE):
            with pytest.raises(pywintypes.error) as refused:
                win32file.CreateFile(str(path), access, win32con.FILE_SHARE_READ, None,
                                     win32con.OPEN_EXISTING, 0, None)
            assert refused.value.winerror == 32
        item = next(observed)
        events.append(item)
        return item if item and item["status"] == "PROVIDER_COMPLETED" else None

    assert hold_until_settled(path, sha256(original).hexdigest(), observe, lambda: None, lambda: None) == events[-1]
    assert len(events) == 3
    assert not start_image_write_locked(path)
    path.unlink()


def test_receipt_must_match_the_registered_workflow_and_attempt(tmp_path):
    path = tmp_path / "test.sqlite3"
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE node_dispatch_v1 (job_id, node_id, attempt, namespace, provider_job_id, status, intent, evidence_sha256)")
            intent = json.dumps({"approval": {"graph_sha256": "a" * 64}, "provider_job_id": "provider"})
            db.execute("INSERT INTO node_dispatch_v1 VALUES ('original','video',1,'comfy-local-v1','provider','UNKNOWN',?,NULL)", (intent,))
        uri = path.as_uri() + "?mode=ro"
        assert read_terminal(uri, "original", "video", 1, "a" * 64) is None
        with db:
            db.execute("UPDATE node_dispatch_v1 SET status='PROVIDER_COMPLETED', evidence_sha256=?", ("b" * 64,))
        assert read_terminal(uri, "original", "video", 2, "a" * 64) is None
        assert read_terminal(uri, "original", "video", 1, "c" * 64) is None
        assert read_terminal(uri, "original", "video", 1, "a" * 64) == {
            "provider_job_id": "provider", "status": "PROVIDER_COMPLETED", "evidence_sha256": "b" * 64,
        }
    finally:
        db.close()
