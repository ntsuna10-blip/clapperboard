import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clapperboard import work, workflow
from clapperboard.integrity import digest


CATALOG = {
    "ImageLoader": {
        "input": {"required": {"image": ["COMBO", {"options": ["frame.png", "revised.png"]}]}},
        "output": ["IMAGE"],
    },
    "CheckpointLoader": {
        "input": {"required": {"name": [["A.safetensors", "B.safetensors"], {}]}},
        "output": ["MODEL"],
    },
    "Output": {
        "input": {
            "required": {"image": ["IMAGE", {}], "amount": ["FLOAT", {"min": 0, "max": 1}]},
            "optional": {"name": ["STRING", {}]},
        },
        "output": [],
        "output_node": True,
    },
}
GRAPH = {
    "1": {"class_type": "ImageLoader", "inputs": {"image": "frame.png"}, "_meta": {"title": "Source"}},
    "2": {"class_type": "Output", "inputs": {"image": ["1", 0], "amount": 0.8}},
}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        patcher = patch.object(work, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        manifest = work.manifest_path("film")
        manifest.parent.mkdir(parents=True)
        manifest.write_text("{}", encoding="utf-8")

    def test_target_catalog_rejects_unsupported_classes_and_invalid_ports(self):
        self.assertTrue(workflow.validate(GRAPH, CATALOG, require_output=True)["valid"])
        self.assertTrue(workflow.validate({}, CATALOG)["valid"])
        self.assertFalse(workflow.validate({}, CATALOG, require_output=True)["valid"])
        cloud = {key: value for key, value in CATALOG.items() if key != "ImageLoader"}
        report = workflow.validate(GRAPH, cloud)
        self.assertFalse(report["valid"])
        self.assertEqual(report["unsupported"], ["ImageLoader"])
        modified = workflow.apply(GRAPH, [{"op": "add", "id": "3", "class_type": "CheckpointLoader",
                                            "inputs": {"name": "A.safetensors"}}], CATALOG)
        with self.assertRaisesRegex(ValueError, "IMAGE"):
            workflow.apply(modified, [{"op": "connect", "id": "2", "input": "image",
                                       "source": "3", "output": 0}], CATALOG)
        self.assertEqual(modified["2"]["inputs"]["image"], ["1", 0])

    def test_edit_operations_are_one_transaction(self):
        changed = workflow.apply(GRAPH, [
            {"op": "add", "id": "3", "class_type": "ImageLoader", "inputs": {"image": "frame.png"}},
            {"op": "replace", "id": "3", "class_type": "ImageLoader", "inputs": {"image": "revised.png"}},
            {"op": "connect", "id": "2", "input": "image", "source": "3", "output": 0},
            {"op": "set", "id": "2", "input": "name", "value": "clip"},
            {"op": "unset", "id": "2", "input": "name"},
            {"op": "delete", "id": "1"},
        ], CATALOG)
        self.assertEqual(changed["2"]["inputs"]["image"], ["3", 0])
        self.assertEqual(changed["3"]["inputs"]["image"], "revised.png")
        self.assertNotIn("1", changed)
        self.assertNotIn("name", changed["2"]["inputs"])
        for operations in (
            [{"op": "delete", "id": "1"}],
            [{"op": "set", "id": "2", "input": "amount", "value": 1.1}],
            [{"op": "set", "id": "1", "input": "image", "value": "missing.png"}],
            [{"op": "set", "id": "2", "input": "amount", "value": float("nan")}],
            [{"op": "connect", "id": "2", "input": "image", "source": "1", "output": True}],
            [{"op": "replace", "id": "1", "class_type": "Missing"}],
        ):
            with self.subTest(operations=operations), self.assertRaises(ValueError):
                workflow.apply(GRAPH, operations, CATALOG)
        self.assertEqual(GRAPH["2"]["inputs"]["image"], ["1", 0])

    def test_cycle_and_ui_json_are_rejected(self):
        self.assertFalse(workflow.validate({"nodes": []}, CATALOG)["valid"])
        catalog = {"Pass": {"input": {"required": {"in": ["IMAGE", {}]}}, "output": ["IMAGE"]}}
        graph = {"a": {"class_type": "Pass", "inputs": {"in": ["b", 0]}},
                 "b": {"class_type": "Pass", "inputs": {"in": ["a", 0]}}}
        report = workflow.validate(graph, catalog)
        self.assertFalse(report["valid"])
        self.assertTrue(any("cycle" in reason for reason in report["errors"]))

    def test_receipts_recipes_and_restore_are_content_addressed(self):
        first = workflow.save("film", GRAPH, object_info=CATALOG)
        operations = [{"op": "set", "id": "1", "input": "image", "value": "revised.png"}]
        changed = workflow.apply(GRAPH, operations, CATALOG)
        second = workflow.save("film", changed, object_info=CATALOG, parent=first["sha256"], operations=operations)
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual(second["parent"], first["sha256"])
        self.assertEqual(second["diff"][0]["id"], "1")
        self.assertEqual(second["operations"], operations)
        self.assertEqual(workflow.load("film", first["sha256"]), GRAPH)
        self.assertEqual(workflow.current("film"), second["sha256"])
        workflow.save_recipe("film", "replace-image", operations)
        self.assertEqual(workflow.load_recipe("film", "replace-image"), operations)
        restored = workflow.restore("film", first["sha256"], object_info=CATALOG)
        self.assertEqual(restored["sha256"], first["sha256"])
        self.assertEqual(workflow.current("film"), first["sha256"])
        self.assertEqual({r["sha256"] for r in workflow.history("film")}, {first["sha256"], second["sha256"]})
        with self.assertRaises(ValueError):
            workflow.load("film", "../work.json")

    def test_recipe_listing_verifies_every_stored_file(self):
        operations = [{"op": "set", "id": "1", "input": "image", "value": "revised.png"}]
        workflow.save_recipe("film", "replace-image", operations)
        self.assertEqual(workflow.recipes("film"), [{
            "name": "replace-image", "sha256": digest(operations),
            "operations": 1, "integrity": "OK",
        }])
        folder = self.root / "runs" / "works" / "film" / "workflows" / "recipes"
        (folder / "broken-recipe.json").write_text(json.dumps({
            "schema": workflow.RECIPE_SCHEMA, "name": "broken-recipe",
            "sha256": "0" * 64, "operations": operations,
        }), encoding="utf-8")
        (folder / "unreadable-recipe.json").write_text("{", encoding="utf-8")
        listed = {row["name"]: row for row in workflow.recipes("film")}
        self.assertEqual(listed["broken-recipe"], {
            "name": "broken-recipe", "sha256": "0" * 64, "operations": 1, "integrity": "FAILED",
        })
        self.assertEqual(listed["unreadable-recipe"], {
            "name": "unreadable-recipe", "sha256": None, "operations": None, "integrity": "FAILED",
        })

    def test_uploaded_filename_must_match_an_explicit_file_widget(self):
        catalog = CATALOG | {"ImageLoader": {
            "input": {"required": {"image": [[], {"image_upload": True}]}},
            "output": ["IMAGE"],
        }}
        staged = workflow.apply(GRAPH, [{"op": "set", "id": "2", "input": "amount", "value": 0.5}], CATALOG)
        staged["1"]["inputs"]["image"] = "job-scoped/source.png"
        self.assertFalse(workflow.validate(staged, catalog)["valid"])
        self.assertTrue(workflow.validate(staged, catalog, uploads=["job-scoped/source.png"])["valid"])
        self.assertFalse(workflow.validate(staged, catalog, uploads=["other.png"])["valid"])
        staged["1"]["inputs"]["image"] = "../source.png"
        self.assertFalse(workflow.validate(staged, catalog, uploads=["../source.png"])["valid"])

    def test_native_crop_widget_accepts_only_pixel_rectangles(self):
        catalog = CATALOG | {"ImageCropV2": {
            "input": {"required": {"image": ["IMAGE", {}],
                                   "crop_region": ["BOUNDING_BOX", {"component": "ImageCrop"}]}},
            "output": ["IMAGE"],
        }}
        crop = {"x": 675, "y": 590, "width": 156, "height": 116}
        graph = {"1": GRAPH["1"], "2": {
            "class_type": "ImageCropV2", "inputs": {"image": ["1", 0], "crop_region": crop},
        }}
        self.assertTrue(workflow.validate(graph, catalog)["valid"])
        for invalid in (crop | {"width": 0}, crop | {"x": -1}, crop | {"y": True},
                        crop | {"width": 1.5}, crop | {"units": "px"}, {"x": 0}):
            with self.subTest(invalid=invalid):
                graph["2"]["inputs"]["crop_region"] = invalid
                self.assertFalse(workflow.validate(graph, catalog)["valid"])

    def test_dynamic_output_format_accepts_only_the_selected_codec_schema(self):
        dynamic = "COMFY_DYNAMICCOMBO_V3"
        catalog = CATALOG | {"SaveVideo": {
            "input": {"required": {"format": [dynamic, {"options": [
                {"key": "mp4", "inputs": {"required": {"codec": [["h264", "av1"], {}]}}},
                {"key": "webm", "inputs": {"required": {"codec": [["av1"], {}]}}},
            ]}]}},
            "output": [],
            "output_node": True,
        }}
        graph = {"video": {"class_type": "SaveVideo", "inputs": {"format": "mp4", "format.codec": "h264"}}}
        self.assertTrue(workflow.validate(graph, catalog, require_output=True)["valid"])
        with self.assertRaisesRegex(ValueError, "format.codec"):
            workflow.apply(graph, [{"op": "set", "id": "video", "input": "format", "value": "webm"}], catalog)
        edited = workflow.apply(graph, [
            {"op": "set", "id": "video", "input": "format", "value": "webm"},
            {"op": "set", "id": "video", "input": "format.codec", "value": "av1"},
        ], catalog)
        self.assertTrue(workflow.validate(edited, catalog)["valid"])

    def test_autogrow_accepts_only_declared_reference_names_and_types(self):
        template = {"input": {"required": {"ref_image": ["IMAGE", {}]}},
                    "prefix": "ref_image_", "min": 1, "max": 2}
        catalog = CATALOG | {"Reference": {"input": {"optional": {
            "ref_images": ["COMFY_AUTOGROW_V3", {"template": template}],
        }}, "output": ["IMAGE"]}}
        graph = {"1": GRAPH["1"], "2": {"class_type": "Reference", "inputs": {
            "ref_images.ref_image_0": ["1", 0]}}}
        self.assertTrue(workflow.validate(graph, catalog)["valid"])
        graph["2"]["inputs"]["ref_images.ref_image_2"] = ["1", 0]
        self.assertFalse(workflow.validate(graph, catalog)["valid"])
        graph["2"]["inputs"] = {"ref_images.ref_image_1": ["1", 0]}
        self.assertFalse(workflow.validate(graph, catalog)["valid"])

    def test_stale_editor_cannot_move_the_active_head(self):
        base = workflow.save("film", GRAPH, object_info=CATALOG, expected_head=None)
        changed = workflow.apply(GRAPH, [{"op": "set", "id": "2", "input": "amount", "value": 0.5}], CATALOG)
        advanced = workflow.save("film", changed, object_info=CATALOG, expected_head=base["sha256"])
        with self.assertRaisesRegex(ValueError, "Current workflow version changed"):
            workflow.save("film", GRAPH, object_info=CATALOG, expected_head=base["sha256"])
        with self.assertRaisesRegex(ValueError, "Current workflow version changed"):
            workflow.restore("film", base["sha256"], object_info=CATALOG, expected_head=None)
        self.assertEqual(workflow.current("film"), advanced["sha256"])
        self.assertEqual(workflow.save("film", changed, object_info=CATALOG,
                                       expected_head=base["sha256"])["sha256"], advanced["sha256"])

    def test_detects_tampering_and_does_not_store_credentials(self):
        saved = workflow.save("film", GRAPH, object_info=CATALOG)
        path = self.root / saved["workflow_path"]
        corrupt = json.loads(path.read_bytes())
        corrupt["2"]["inputs"]["amount"] = 0.1
        path.write_text(json.dumps(corrupt), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            workflow.load("film", saved["sha256"])
        with patch.dict(os.environ, {"COMFY_CLOUD_API_KEY": "my-credential-fixture"}):
            with self.assertRaisesRegex(ValueError, "credential"):
                workflow.save_recipe("film", "unsafe", [
                    {"op": "set", "id": "2", "input": "name", "value": "my-credential-fixture"}
                ])
