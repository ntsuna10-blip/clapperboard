import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import context_refs, headless, mesh, theater, work
from clapperboard.produce import ProduceError, sha256
from test_work_delivery import local_blender


class MeshLifecycleTest(unittest.TestCase):
    def test_authored_checkpoint_rig_weights_accept_and_rollback(self):
        blender = local_blender()
        if not blender.is_file():
            self.skipTest("Local Blender is required")
        with tempfile.TemporaryDirectory() as temporary, patch.object(work, "ROOT", Path(temporary)):
            root = Path(temporary)
            work.new("stage-fixture", "A character at a table.", "1", "64x64", 24, local=True)
            source = root / "character.blend"
            script = root / "create.py"
            script.write_text(
                "import bpy, sys\n"
                "obj = bpy.data.objects['Cube']\n"
                "obj.users_collection[0].name = 'Character'\n"
                "obj.shape_key_add(name='Basis')\n"
                "obj.shape_key_add(name='Smile')\n"
                "bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])\n", encoding="utf-8")
            subprocess.run([str(blender), "--background", "--factory-startup", "--disable-autoexec",
                            "--python-exit-code", "1", "--python", str(script), "--", str(source)],
                           env=headless.environment(), capture_output=True, check=True, timeout=45, **headless.options())
            original = sha256(source)
            bones = root / "bones.json"
            bones.write_text(json.dumps([{"name": "body", "head": [0, 0, -0.75], "tail": [0, 0, 0.75]}]),
                             encoding="utf-8")
            with patch.object(work, "configured_tools", return_value={"blender": str(blender)}):
                base = mesh.checkpoint("stage-fixture", "base", "blockout", source=source, collection="Character",
                                       license_id="project-owned")
                rig = mesh.checkpoint("stage-fixture", "rig", "rig", source_id="base", operation="rig", rig_file=bones)
                skin = mesh.checkpoint("stage-fixture", "skin", "weights", source_id="rig", operation="weights")
                face = mesh.checkpoint("stage-fixture", "face", "expressions", source_id="skin")
                with self.assertRaisesRegex(ProduceError, "Director adoption"):
                    mesh.decide("stage-fixture", "face", "accept", "user", "character")
                mesh.decide("stage-fixture", "face", "adopt", "director")
                accepted = mesh.decide("stage-fixture", "face", "accept", "user", "character")
                rolled = mesh.rollback("stage-fixture", "base", "rollback")
            self.assertEqual(sha256(source), original)
            self.assertEqual(rig["worker_metrics"]["bones"], 1)
            self.assertGreater(skin["worker_metrics"]["weighted_vertices"], 0)
            self.assertEqual(face["worker_metrics"]["shape_keys"], ["Smile"])
            self.assertEqual(accepted["asset"]["collection"], "Character")
            folder = work.manifest_path("stage-fixture").parent
            self.assertEqual(sha256(folder / accepted["asset"]["path"]), face["sha256"])
            self.assertEqual(json.loads((folder / "scene-assets.json").read_bytes())["character"], accepted["asset"])
            self.assertEqual(rolled["sha256"], base["sha256"])
            self.assertEqual(rolled["state"], "CANDIDATE")
            self.assertEqual(context_refs.resolve("asset:" + face["sha256"])["status"], "OK")
            target = "asset-version:stage-fixture/face"
            self.assertEqual(theater.read(target)["status"], "OK")
            self.assertIn(target, {item["ref"] for item in theater.search("stage-fixture", kind="asset-version")})
            output = mesh.artifact(mesh.asset_run("stage-fixture", "face"), face)
            output.write_bytes(b"broken")
            self.assertEqual(theater.read(target)["status"], "MISSING")
            with self.assertRaisesRegex(ProduceError, "differs"):
                mesh.rollback("stage-fixture", "face", "bad-rollback")
