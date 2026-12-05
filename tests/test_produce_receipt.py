import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import produce, visual


class TestReceiptAcceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        job_path = root / "job.json"
        produce.write_json(job_path, {
            "schema": "clapperboard-job/1",
            "job_id": "receipt-test",
            "production_spec": {},
            "frames": {"start": 0, "end": 1},
            "outputs": {"video": "video.mp4", "cover": "cover.jpg"},
        })
        self.run = produce.Run(job_path, root / "run")
        self.video = self.run.dir / "video.mp4"
        self.cover = self.run.dir / "cover.jpg"
        self.video.write_bytes(b"video")
        self.cover.write_bytes(b"cover")
        self.path = self.run.dir / "receipt.json"
        self.acceptance = {
            "status": "ACCEPTED",
            "by": "reviewer",
            "at": "2026-12-05T00:00:00Z",
            "video_sha256": produce.sha256(self.video),
            "cover_sha256": produce.sha256(self.cover),
        }

    def write_receipt(self):
        with (
            patch.object(produce, "run", return_value="ffmpeg test version"),
            patch.object(produce.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="")),
        ):
            path = self.run.receipt({"frames": {}}, {}, {"pass": True, "checks": {}})
        return json.loads(path.read_text(encoding="utf-8"))

    def seed_receipt(self, **overrides):
        previous = {"job_id": "receipt-test", "user_acceptance": self.acceptance, **overrides}
        produce.write_json(self.path, previous)
        return self.path.read_bytes()

    def assert_superseded(self, original):
        receipt = self.write_receipt()
        self.assertEqual(receipt["user_acceptance"], "PENDING")
        archive = Path(receipt["supersedes"]["path"])
        self.assertEqual(archive.parent, self.path.parent)
        self.assertTrue(archive.name.startswith("receipt.superseded-"))
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(receipt["supersedes"]["sha256"], produce.sha256(archive))
        return archive

    def test_production_and_visual_receipts_keep_their_serialized_bytes(self):
        record = {"schema": 1, "purpose": "FORMAL_VISUAL"}
        expected = json.dumps(record, indent=2, ensure_ascii=False)
        produce.write_json(self.path, record)
        self.assertEqual(self.path.read_bytes(), expected.replace("\n", os.linesep).encode("utf-8"))
        visual.save(self.path, record)
        self.assertEqual(self.path.read_bytes(), (expected + "\n").encode("utf-8"))

    def test_first_write_and_matching_delivery(self):
        self.assertEqual(self.write_receipt()["user_acceptance"], "PENDING")
        self.seed_receipt()
        self.assertEqual(self.write_receipt()["user_acceptance"], self.acceptance)
        self.assertEqual(list(self.run.dir.glob("receipt.superseded-*.json")), [])

    def test_changed_or_missing_output_archives_receipt(self):
        for output in (self.video, self.cover):
            with self.subTest(output=output.name):
                contents = output.read_bytes()
                original = self.seed_receipt()
                output.write_bytes(b"new")
                changed_archive = self.assert_superseded(original)
                original = self.seed_receipt()
                output.unlink()
                self.assertNotEqual(changed_archive, self.assert_superseded(original))
                output.write_bytes(contents)

    def test_invalid_previous_receipt_is_archived(self):
        with self.subTest("unparseable"):
            self.path.write_bytes(b"broken UTF-8: \xff")
            self.assert_superseded(self.path.read_bytes())
        with self.subTest("wrong job"):
            self.assert_superseded(self.seed_receipt(job_id="other-job"))
        with self.subTest("missing hash"):
            incomplete = self.acceptance.copy()
            del incomplete["cover_sha256"]
            self.assert_superseded(self.seed_receipt(user_acceptance=incomplete))

    def test_unhashable_cover_is_archived(self):
        original = self.seed_receipt()
        real_sha256 = produce.sha256

        def sha256(path):
            if path == self.cover:
                raise PermissionError("cover unavailable")
            return real_sha256(path)

        with patch.object(produce, "sha256", side_effect=sha256):
            self.assert_superseded(original)
