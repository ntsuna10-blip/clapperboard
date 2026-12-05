import unittest

from clapperboard import image_first, upscale


class DeliveryUpscaleTests(unittest.TestCase):
    def test_opt_in_preserves_output_size_and_frame_selection(self):
        params = {"output_size": (1920, 1080)}
        default, _ = image_first.wan_workflow("start.png", "", 1280, 720, 32, 42, **params)
        self.assertNotIn("UpscaleModelLoader", [node["class_type"] for node in default.values()])
        graph, output = image_first.wan_workflow("start.png", "", 1280, 720, 32, 42,
                                                 output_scale=upscale.REALESRGAN, **params)
        resize = graph[graph[output]["inputs"]["images"][0]]
        self.assertEqual(resize["class_type"], "ImageScale")
        self.assertEqual((resize["inputs"]["width"], resize["inputs"]["height"]), (1920, 1080))
        enhancement = graph[resize["inputs"]["image"][0]]
        self.assertEqual(enhancement["class_type"], "ImageUpscaleWithModel")
        selected = graph[enhancement["inputs"]["image"][0]]
        self.assertEqual(selected["inputs"]["length"], 32)
        loader = graph[enhancement["inputs"]["upscale_model"][0]]
        self.assertEqual(loader["inputs"]["model_name"], "RealESRGAN_x2plus.pth")

    def test_configured_model_is_skipped_for_downscale(self):
        self.assertEqual(upscale.setting({"production": {}}), "lanczos")
        self.assertEqual(upscale.setting({"production": {"delivery_upscale": upscale.REALESRGAN}}),
                         upscale.REALESRGAN)
        with self.assertRaisesRegex(ValueError, "delivery_upscale"):
            upscale.setting({"production": {"delivery_upscale": "other"}})
        graph, _ = image_first.wan_workflow("start.png", "", 640, 384, 32, 42,
                                           output_size=(320, 180), output_scale=upscale.REALESRGAN)
        self.assertNotIn("UpscaleModelLoader", [node["class_type"] for node in graph.values()])
