from copy import deepcopy
import unittest

from clapperboard import focus_fit, plan_fit


class MeasuredFocusTests(unittest.TestCase):
    def setUp(self):
        self.plan = {"objects": [], "resolution": [1920, 1080]}
        self.shot = {"id": "detail", "start": 0, "end": 24, "lens_mm": 100, "locked": False,
                     "dof": {"enabled": True, "focus_target": [0, 0, 4], "fstop": 2},
                     "keyframes": [{"frame": 0, "location": [0, 0, 0], "target": [0, 0, 8]}]}
        self.rows = [({"id": "hero", "min_contrast": 0.1},
                      {"contrast": 0.03, "area_fraction": 0.2,
                       "bbox_world": [[-1, -1, 7], [1, 1, 9]], "center_world": [0, 0, 8]})]

    def fit(self):
        return focus_fit.fit_focus(self.plan, self.shot, self.rows, camera=plan_fit._pilot_camera)

    def test_rack_and_authored_focus_survive_aperture_fit(self):
        self.shot["dof"]["rack_to"] = [0, 0, 5]
        before = deepcopy(self.shot)
        change, = self.fit()
        self.assertGreater(self.shot["dof"]["fstop"], 2)
        self.assertLessEqual(self.shot["dof"]["fstop"], 22)
        self.assertGreater(change["subjects"][0]["blur_diameter_px"], change["contrast_span_px"])
        self.shot["dof"]["fstop"] = 2
        self.assertEqual(self.shot, before)

    def test_supports_named_static_focus_and_skips_valid_or_unproven_blur(self):
        self.plan["objects"] = [{"id": "anchor", "location": [0, 0, 4]}]
        self.shot["dof"]["focus_target"] = "anchor"
        self.assertTrue(self.fit())
        for settings, data, locked in [
                ({"focus_target": [0,0,8]}, {}, False),
                ({"rack_to": [0,0,10]}, {}, False),
                ({"enabled": False}, {}, False),
                ({}, {"area_fraction": 0}, False),
                ({}, {"contrast": 0.12}, False),
                ({}, {"bbox_world": None}, False),
                ({}, {}, True)]:
            with self.subTest(settings=settings, data=data, locked=locked):
                self.shot["dof"] = {"enabled": True, "focus_target": [0,0,4], "fstop": 2, **settings}
                self.shot["locked"] = locked
                original = self.rows[0][1]
                self.rows[0] = self.rows[0][0], {**original, **data}
                self.assertEqual(self.fit(), [])
                self.assertEqual(self.shot["dof"]["fstop"], 2)
                self.rows[0] = self.rows[0][0], original
