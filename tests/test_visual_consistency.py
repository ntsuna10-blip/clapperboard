import unittest

from clapperboard.visual_consistency import appearance, overlap


class AppearanceTests(unittest.TestCase):
    def test_hue_overlap_ignores_neutral_pixels_and_exposes_empty_regions(self):
        red = appearance(bytes([255, 0, 0, 125, 0, 0, 20, 20, 20]))
        red_again = appearance(bytes([255, 0, 0, 100, 100, 100]))
        blue = appearance(bytes([0, 0, 255]))
        neutral = appearance(bytes([0, 0, 0, 255, 255, 255]))
        self.assertEqual(red["chromatic_pixels"], 2)
        self.assertEqual(overlap(red, red_again), 1)
        self.assertEqual(overlap(red, blue), 0)
        self.assertIsNone(overlap(red, neutral))
