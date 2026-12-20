import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tasks.HeroTest.script_task import ScriptTask


class ArtWarCardRetryTests(unittest.TestCase):
    @staticmethod
    def make_task(card_results, plus_results):
        task = object.__new__(ScriptTask)
        task.device = SimpleNamespace(image=object())
        task.screenshot = Mock()
        task.O_ART_WAR_CARD = SimpleNamespace(ocr=Mock(side_effect=card_results))
        task.O_ART_WAR_CARD_PLUS = SimpleNamespace(ocr=Mock(side_effect=plus_results))
        return task

    def test_first_good_frame_succeeds_without_retry(self):
        task = self.make_task(card_results=[(4, 50)], plus_results=[])

        with patch('module.base.retry.time.sleep') as sleep:
            result = task.check_art_war_card()

        self.assertTrue(result)
        self.assertEqual(task.screenshot.call_count, 1)
        self.assertEqual(task.O_ART_WAR_CARD.ocr.call_count, 1)
        task.O_ART_WAR_CARD_PLUS.ocr.assert_not_called()
        sleep.assert_not_called()

    def test_two_misread_frames_then_third_good_frame_succeeds(self):
        task = self.make_task(
            card_results=[(0, 0), (0, 0), (3, 50)],
            plus_results=[0, 0],
        )

        with patch('module.base.retry.time.sleep') as sleep:
            result = task.check_art_war_card()

        self.assertTrue(result)
        self.assertEqual(task.screenshot.call_count, 3)
        self.assertEqual(task.O_ART_WAR_CARD.ocr.call_count, 3)
        self.assertEqual(task.O_ART_WAR_CARD_PLUS.ocr.call_count, 2)
        # retry() 默认 backoff=1.5（PR #1 有限退避）：1s -> 1.5s
        self.assertEqual(sleep.call_args_list, [call(1), call(1.5)])

    def test_continuous_misreads_stop_after_three_frames(self):
        task = self.make_task(
            card_results=[(0, 0), (0, 0), (0, 0)],
            plus_results=[0, 0, 0],
        )

        with patch('module.base.retry.time.sleep') as sleep:
            result = task.check_art_war_card()

        self.assertFalse(result)
        self.assertEqual(task.screenshot.call_count, 3)
        self.assertEqual(task.O_ART_WAR_CARD.ocr.call_count, 3)
        self.assertEqual(task.O_ART_WAR_CARD_PLUS.ocr.call_count, 3)
        # retry() 默认 backoff=1.5（PR #1 有限退避）：1s -> 1.5s
        self.assertEqual(sleep.call_args_list, [call(1), call(1.5)])


if __name__ == '__main__':
    unittest.main()
