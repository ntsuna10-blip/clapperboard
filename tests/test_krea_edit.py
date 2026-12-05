from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from clapperboard import image_first, krea_edit, visual


class KreaEditTests(unittest.TestCase):
    def test_grounding_and_patch_share_both_references_and_target(self):
        graph, _ = krea_edit.identity_workflow(["composition.png", "character.png"], "", 512, 352, 1701)
        by_type = {node["class_type"]: node["inputs"] for node in graph.values()}
        model = by_type["Krea2EditModelPatch"]
        sampler = by_type["KSampler"]
        self.assertEqual(model["target_latent"], sampler["latent_image"])
        positive = graph[sampler["positive"][0]]["inputs"]
        self.assertEqual(positive["image"], model["source_image"])
        self.assertEqual(positive["image_b"], model["source_image_b"])
        self.assertEqual((sampler["steps"], sampler["cfg"]), (8, 1.0))

    def test_only_whitelisted_custom_node_is_enabled(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            node = root / "custom_nodes" / krea_edit.NODE
            models = {"lora": str(root / "models" / "loras" / "krea.safetensors")}
            command = visual.comfy_command(Path("python"), root, root, 12345, models, custom_node=node)
            self.assertIn("--disable-all-custom-nodes", command)
            self.assertIn("--offline", command)
            self.assertEqual(command[command.index("--whitelist-custom-nodes") + 1:], [node.name])
            paths = visual.load(root / "models.yaml")["clapperboard"]
            self.assertEqual(paths["custom_nodes"], str(node.parent))
            self.assertEqual(paths["loras"], str(root / "models" / "loras"))
            self.assertTrue((root / "custom_nodes").is_dir())

    def test_release_license_blocks_formal_generation_before_workflow(self):
        with patch.object(image_first.work, "manifest", return_value={"production": {}}):
            with self.assertRaisesRegex(ValueError, "noncommercial TEST_ONLY"):
                image_first.generate_shot_image(Namespace(work="film", provider="krea2edit"))
