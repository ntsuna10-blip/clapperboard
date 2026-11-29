import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("opentimelineio"), "Run with the LS4 OTIO environment")
class YokoTimelineHandoffTests(unittest.TestCase):
    def test_windows_file_uri_is_localized_and_remote_reference_refused(self):
        import opentimelineio as otio

        from development.yoko_timeline_handoff import export_timeline

        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "episode"
            source.mkdir()
            media = source / "clip space.mp4"
            media.write_bytes(b"local fixture")
            srt = source / "input.srt"
            srt.write_bytes(b"1\n00:00:00,250 --> 00:00:01,000\ncaption\n")
            asset = otio.schema.ExternalReference(target_url=media.as_uri())
            clip = otio.schema.Clip(
                name="First shot",
                media_reference=asset,
                source_range=otio.opentime.TimeRange(
                    otio.opentime.RationalTime(6, 24), otio.opentime.RationalTime(18, 24)
                ),
            )
            timeline = otio.schema.Timeline(tracks=[otio.schema.Track(children=[clip])])
            original = source / "original.otio"
            otio.adapters.write_to_file(timeline, str(original))
            output = root / "export"

            export_timeline(original, source, srt, output)
            exported = otio.adapters.read_from_file(str(output / "timeline.otio"))
            result = exported.find_clips()[0]
            ref = result.media_reference.target_url
            self.assertEqual(result.source_range, clip.source_range)
            self.assertTrue(ref.startswith("media/"))
            self.assertEqual((output / ref).read_bytes(), media.read_bytes())
            self.assertEqual((output / "subtitles.srt").read_bytes(), srt.read_bytes())
            with self.assertRaises(FileExistsError):
                export_timeline(original, source, srt, output)

            clip.media_reference.target_url = "https://example.invalid/clip.mp4"
            otio.adapters.write_to_file(timeline, str(original))
            refused = root / "refused"
            with self.assertRaisesRegex(ValueError, "local"):
                export_timeline(original, source, srt, refused)
            self.assertFalse(refused.exists())
