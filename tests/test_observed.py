import json
from pathlib import Path
import tempfile
import unittest

from clapperboard import observed
from clapperboard.produce import ProduceError, sha256


class ObservedReceiptTest(unittest.TestCase):
    def test_verify_rejects_substitution_and_missing_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory).resolve()
            mask = run / "mask.png"
            mask.write_bytes(b"pinned mask")
            frame = {"shot": "a", "frame": 8, "path": "source.png", "sha256": "a" * 64}
            manifest = run / "frames.json"
            manifest.write_text(json.dumps([frame]))
            spec = {"frames": str(manifest), "frames_sha256": sha256(manifest), "track_seeds": {"subject": [1, 2, 3, 4]}}
            req = run / "request.json"
            req.write_text(json.dumps(spec))
            track = {"seed_id": "subject", "mask": mask.name, "mask_sha256": sha256(mask)}
            result = {"request_sha256": sha256(req), "schema": "clapperboard-observed-tracks/1",
                      "frames": [frame | {"tracks": [track]}]}
            output = run / "detections.json"
            output.write_text(json.dumps(result))
            observed.verify(run, spec)
            track["seed_id"] = "other"
            output.write_text(json.dumps(result))
            with self.assertRaises(ProduceError):
                observed.verify(run, spec)
            track["seed_id"] = "subject"
            output.write_text(json.dumps(result))
            mask.write_bytes(b"changed")
            with self.assertRaises(ProduceError):
                observed.verify(run, spec)
            result["frames"] = []
            output.write_text(json.dumps(result))
            with self.assertRaises(ValueError):
                observed.verify(run, spec)
