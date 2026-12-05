import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import art_direction, director, visual, work
from test_art_direction import lantern_direction


class AdoptedPlanTests(unittest.TestCase):
    def test_local_work_rerenders_adopted_plan_with_no_provider_call(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            created = work.new("lantern", "Lantern at night", "5", "640x360", 24, local=True)
            self.assertEqual(work.manifest_path("lantern"), Path(created["manifest"]))
            payload = lantern_direction()
            art_direction.adopt("lantern", payload, "director", "reviewer")
            spec = work.manifest("lantern")
            source = Path(directory) / "plan.json"
            original = director.template(spec)
            visual.save(source, original | {"resolution": [320, 180]})
            with patch.object(director, "_publish") as publish, patch.object(director, "draft") as draft:
                director.direct("lantern", adopted_plan=source)
            draft.assert_not_called()
            plan, receipt = publish.call_args.args[3:5]
            self.assertEqual(plan["resolution"], [640, 360])
            self.assertEqual(plan["shots"], original["shots"])
            self.assertEqual(receipt["mode"], "adopted_scene_plan")
