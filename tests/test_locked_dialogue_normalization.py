from importlib.util import find_spec
import sys
from types import SimpleNamespace
from unittest import TestCase, skipUnless

from production.locked_dialogue_review import transcribe


@skipUnless(sys.platform == "win32" and find_spec("faster_whisper"), "requires the Windows voice runtime")
class LockedDialogueNormalizationTests(TestCase):
    def review(self, expected, heard, start, end, confidence):
        span = SimpleNamespace(text=heard, start=start, end=end)
        info = SimpleNamespace(language="zh", language_probability=confidence)
        model = SimpleNamespace(transcribe=lambda *_args, **_kwargs: ([span], info))
        return transcribe(model, None, [expected])

    def test_formal_what_receipts_match_the_frozen_script(self):
        expected = "阿凱，我們家什麼時候訂了\n一箱會喊歡迎光臨的洋芋片？"
        receipts = (
            ("阿凯,我们家什么时候订了一箱,会喊欢迎光临的洋芋片。", 4.70, 0.997),
            ("阿凯,我们家什么时候订了一箱会喊欢迎光临的洋芋片?", 4.34, 0.996),
        )
        for heard, end, confidence in receipts:
            with self.subTest(end=end):
                report = self.review(expected, heard, 0.0, end, confidence)
                self.assertEqual(report["text_similarity"], 1.0)
                self.assertEqual(report["flags"], [])

    def test_formal_missing_opening_words_still_need_listening(self):
        report = self.review("沒有人！是我跟招財貓\n在比賽誰先眨眼睛！",
                             "是我跟招財貓在比賽誰先眨眼睛", 1.1, 3.58, 0.997)
        self.assertEqual(report["text_similarity"], 0.903)
        self.assertEqual(report["flags"], ["words_need_listening"])

    def test_formal_semantic_mismatch_still_flags(self):
        report = self.review("裝備齊全、毛毛歸零，\n這波截稿我一定準時衝線！",
                             "我装备材权,毛毛归零,这波结稿,我一定准时冲陷", 0.0, 3.90, 0.991)
        self.assertEqual(report["text_similarity"], 0.769)
        self.assertEqual(report["flags"], ["script_mismatch"])

    def test_single_semantic_change_still_needs_listening(self):
        report = self.review("這波截稿我一定準時衝線！", "这波结稿我一定准时冲线", 0.0, 2.6, 0.99)
        self.assertEqual(report["flags"], ["words_need_listening"])
