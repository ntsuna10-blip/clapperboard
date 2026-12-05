import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from clapperboard import depth_control


class DepthControlAuditTests(unittest.TestCase):
    def test_receipt_requires_verified_weight_and_license(self):
        weight = b"test checkpoint"
        license_text = b"test license"
        model = depth_control.MODELS["da3-small"] | {
            "sha256": hashlib.sha256(weight).hexdigest(),
            "license_sha256": hashlib.sha256(license_text).hexdigest(),
        }
        with TemporaryDirectory() as temp, patch.dict(depth_control.MODELS, {"da3-small": model}, clear=True):
            root = Path(temp)
            file = root / model["path"]
            file.parent.mkdir()
            file.write_bytes(weight)
            terms = file.with_name(file.name + ".LICENSE.txt")
            with self.assertRaisesRegex(ValueError, "license"):
                depth_control.verify_installation(root)
            terms.write_bytes(license_text)
            receipt = depth_control.verify_installation(root)
            record = receipt["models"]["da3-small"]
            self.assertEqual(record["sha256"], model["sha256"])
            self.assertEqual(record["license_sha256"], model["license_sha256"])
            self.assertEqual(record["revision"], model["revision"])
            self.assertEqual(record["bytes"], len(weight))
            file.write_bytes(b"changed checkpoint")
            with self.assertRaisesRegex(ValueError, "weight"):
                depth_control.verify_installation(root)
            file.write_bytes(weight)
            terms.write_bytes(b"changed license")
            with self.assertRaisesRegex(ValueError, "license"):
                depth_control.verify_installation(root)
