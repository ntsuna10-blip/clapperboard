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

class TemporalUpscaleTests(unittest.TestCase):
    def test_clip_receipt_records_gpu_lease_and_wall_seconds(self):
        from contextlib import contextmanager
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        peak = {"peak_vram_mib": 6976, "peak_ram_mib": 18553}

        @contextmanager
        def server(*args, metrics=None, **kwargs):
            yield "comfy"
            if metrics is not None:
                metrics.update(peak)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.mp4"
            source.write_bytes(b"fixture")
            run = root / "output"
            candidate = {"id": upscale.RELAYVSR, "files": {"unet": "u", "vae": "v"},
                         "runtime_flags": {"ram_mib": None}}
            probe = {"nb_read_frames": "1", "width": 640, "height": 384,
                     "codec_name": "h264", "pix_fmt": "yuv420p"}

            def workflow(*args, **kwargs):
                (run / "result.png").write_bytes(b"decoded")
                return [{"path": "result.png"}]

            with (
                patch("clapperboard.dependencies.require", return_value=candidate),
                patch.object(upscale, "_ffmpeg", side_effect=lambda *args, **kwargs: Path(args[-1]).write_bytes(b"file")),
                patch.object(upscale, "_video_probe", return_value=probe),
                patch.object(upscale, "_flicker", return_value=(1, 0.0)),
                patch.object(upscale.visual, "comfy_server", side_effect=server),
                patch.object(upscale.visual, "run_workflow", side_effect=workflow),
            ):
                receipt = upscale.upscale_clip(source, run, width=640, height=384)
            self.assertEqual(receipt["metrics"]["peak_vram_mib"], peak["peak_vram_mib"])
            self.assertEqual(receipt["metrics"]["peak_ram_mib"], peak["peak_ram_mib"])
            self.assertGreaterEqual(receipt["metrics"]["wall_seconds"], 0)
            self.assertEqual(upscale.visual.load(run / "receipt.json"), receipt)

    def test_seedvr_and_relay_wire_image_batches_and_sampler_ports(self):
        from clapperboard import upscale

        weights = {"unet": "video-upscaler.safetensors", "vae": "decoder.safetensors"}
        seed, out = upscale.seedvr2_video_workflow("input.mp4", weights, 640, 384, 42)
        nodes = {node["class_type"]: node["inputs"] for node in seed.values()}
        self.assertEqual(nodes["SeedVR2TemporalChunk"]["chunking_mode"], "auto")
        self.assertEqual(nodes["KSampler"]["steps"], 1)
        self.assertEqual(nodes["KSampler"]["negative"][1], 1)
        self.assertEqual(nodes["SeedVR2PostProcessing"]["color_correction_method"], "none")
        self.assertEqual(seed[out]["class_type"], "SaveImage")
        relay, out = upscale.relayvsr_video_workflow("input.mp4", weights, 640, 384, 42, detail=0.75)
        nodes = {node["class_type"]: node["inputs"] for node in relay.values()}
        self.assertEqual(nodes["VSRDecode"]["detail"], 0.75)
        self.assertEqual(nodes["KSampler"]["latent_image"][1], 1)
        self.assertEqual(nodes["ImageScale"]["width"], 640)
        self.assertEqual(relay[out]["class_type"], "SaveImage")

    def test_clip_validates_dimensions_and_entire_decode_before_receipt(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from clapperboard import upscale

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "frames"
            source.mkdir()
            (source / "a.png").write_bytes(b"one")
            (source / "b.png").write_bytes(b"two")
            size = {"width": 640, "height": 384, "codec_name": "h264", "pix_fmt": "yuv420p"}

            def ffmpeg(*args, **options):
                Path(args[-1]).write_bytes(b"encoded")

            with (
                patch("clapperboard.dependencies.require", return_value={"id": "lanczos"}),
                patch.object(upscale, "_ffmpeg", side_effect=ffmpeg),
                patch.object(upscale, "_video_probe", return_value=size),
                patch.object(upscale, "_flicker", side_effect=[(2, 0.02), (2, 0.01), (1, 0.01)]),
            ):
                receipt = upscale.upscale_clip(source, root / "output", width=640, height=384)
                self.assertEqual(receipt["frames"], 2)
                self.assertEqual(receipt["mean_adjacent_luma_delta"], 0.02)
                self.assertTrue((root / "output/receipt.json").is_file())
                with self.assertRaisesRegex(ValueError, "frame count"):
                    upscale.upscale_clip(source, root / "bad", width=640, height=384)
                self.assertFalse((root / "bad/receipt.json").exists())
