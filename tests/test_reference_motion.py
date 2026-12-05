import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from clapperboard import reference_motion
from clapperboard.produce import ProduceError


class TestReferenceMotion(unittest.TestCase):
    def test_highlights_local_change_and_excludes_cut(self):
        gray = bytes(reference_motion.PIXELS)
        moving = bytes([200]) * 24 + gray[24:]
        cut = bytes([255]) * len(gray)
        heat, result = reference_motion.summarize(gray + moving + cut, 12)
        self.assertEqual(result["valid_pairs"], 1)
        self.assertEqual(result["possible_cuts_excluded"], [14])
        self.assertEqual(heat[:25], [1.] * 24 + [0.])
        self.assertEqual(result["regions"][0]["column"], 0)
        self.assertEqual(result["regions"][0]["row"], 0)

    def test_loopback_guard_is_enforced_before_sending_an_image(self):
        with self.assertRaises(ProduceError):
            reference_motion.vision(None, 0, 5, 24, "http://example.org:8089", 1)

    def test_damaged_advisory_receipt_is_ignored(self):
        with TemporaryDirectory() as folder:
            receipt = Path(folder) / "receipt.json"
            receipt.write_bytes(b'{"schema":')
            with patch.object(reference_motion, "path_for", return_value=receipt):
                self.assertIsNone(reference_motion.read(None, "shot_1", {}))
