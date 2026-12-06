import tempfile
import unittest
from pathlib import Path

from clapperboard import produce, storyboard_renderer as renderer


class LeanProductionTests(unittest.TestCase):
    def test_verified_frame_is_reused_without_blender_but_corruption_fails_closed(self):
        shot = {"id": "test", "cache_key": "key", "start_frame": 1, "end_frame": 1}
        config = {"plugins": {"renderer": {"shots": [shot]}}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            frame = root / "cache" / "key" / "1.png"
            frame.parent.mkdir(parents=True)
            frame.write_bytes(b"verified frame")
            frame.with_suffix(".png.sha256").write_text(renderer.file_hash(frame), encoding="utf-8")
            self.assertTrue(renderer.full_cache("pilot", root, config, None))
            frame.write_bytes(b"changed frame")
            self.assertFalse(renderer.full_cache("pilot", root, config, None))

    def test_cost_receipt_tracks_scope_and_keeps_unknown_input_costs_unknown(self):
        result = produce.production_cost({"verify": 1, "encode": 3}, qualified_seconds=2,
                                         reused_stages=("encode",))
        self.assertEqual(result["delivery"]["elapsed_seconds"], 4)
        self.assertEqual(result["delivery_per_qualified_second"]["elapsed_seconds"], 2)
        self.assertIsNone(result["production_per_qualified_second"]["gpu_seconds"])
        self.assertTrue(result["stages"]["encode"]["reused"])
        self.assertIsNone(produce.production_cost({}, qualified_seconds=None)["delivery_per_qualified_second"])

    def test_state_only_revision_rerenders_only_frames_after_the_change(self):
        def config(changes, *, camera="cam", spec="spec", shared=None):
            contract = {"hero": {"asset_sha256": "asset",
                                 "base": {"location": [0, 0, 0], "visible": True}, "changes": changes}}
            shot = {"id": "s1", "start_frame": 0, "end_frame": 23, "cache_key": "key",
                    "lens_mm": camera, "object_continuity": contract, "cross_shot_state_sha256": "x"}
            renderer = {"shots": [shot], **(shared or {})}
            return {"spec_sha256": spec, "plugins": {"renderer": renderer}}

        hidden = lambda frame: {"id": f"hide{frame}", "frame": frame, "visible": False}
        self.assertIsNone(renderer.dirty_frame_span(config([]), config([])))
        self.assertEqual(renderer.dirty_frame_span(config([]), config([hidden(12)])), (12, 23))
        self.assertEqual(renderer.dirty_frame_span(config([hidden(18)]), config([hidden(12)])), (12, 17))
        self.assertEqual(renderer.dirty_frame_span(config([]), config([], camera="50")), (0, 23))
        self.assertEqual(renderer.dirty_frame_span(config([], shared={"device": {"a": 1}}),
                                                   config([], shared={"device": {"a": 2}})), (0, 23))
        self.assertIsNone(renderer.dirty_frame_span(config([], spec="other"), config([])))
        self.assertIsNone(renderer.dirty_frame_span(None, config([])))
