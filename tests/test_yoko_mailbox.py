import json
from hashlib import sha256
from uuid import uuid4

from job_queue import JobQueue
from production.story_finish import StoryFinishes
from production.yoko_mailbox import YokoMailbox
from receipts import Receipts
from story_cut import CutReceipts


def test_registered_yoko_handoff_launches_once_and_survives_reopen(tmp_path):
    workspace = tmp_path / "workspace"
    mailbox = workspace / "ls5"
    mailbox.mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    jobs = JobQueue(Receipts.open(data).db_uri)
    finishes = StoryFinishes(data, jobs, CutReceipts(jobs), None)
    launch, cut = (str(uuid4()) for _ in range(2))
    plan = mailbox / "finish.json"
    plan.write_text(json.dumps({
        "operation_id": launch, "cut_operation_id": cut, "audio_dir": "sound",
        "audio_receipt_sha256": "0" * 64,
        "checks": [{"frame": 3, "check": "Is the center blue?", "expect": "yes"}],
    }), encoding="utf-8")
    watcher = YokoMailbox(workspace, finishes)
    watcher.poll()
    assert finishes.get(launch)["status"] == "UNKNOWN"
    intent = mailbox / "begin.json"
    intent.write_text(json.dumps({"operation_id": str(uuid4())}), encoding="utf-8")
    watcher.poll()
    assert finishes.get(launch)["status"] == "UNKNOWN"
    previous = plan.read_bytes()
    fingerprint = sha256(previous).hexdigest()
    intent.write_text(json.dumps({"operation_id": launch, "plan_sha256": fingerprint}), encoding="utf-8")
    plan.write_bytes(previous.replace(b'"sound"', b'"edited"'))
    watcher.poll()
    YokoMailbox(workspace, finishes).poll()
    assert finishes.get(launch)["status"] == "UNKNOWN"
    plan.write_bytes(previous)
    watcher.poll()
    original = json.loads((mailbox / "status.json").read_bytes())
    assert original["receipt"]["status"] == "QUEUED"
    assert original["receipt"]["operation_id"] == launch
    assert original["requested_operation_id"] == launch
    assert original["plan_sha256"] == fingerprint
    (mailbox / "status.json").write_text("{}", encoding="utf-8")
    watcher.poll()
    assert json.loads((mailbox / "status.json").read_bytes()) == original
    YokoMailbox(workspace, finishes).poll()
    assert json.loads((mailbox / "status.json").read_bytes()) == original
