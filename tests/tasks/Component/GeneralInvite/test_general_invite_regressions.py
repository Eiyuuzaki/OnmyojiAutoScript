import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from module.atom.image import RuleImage
from tasks.Component.GeneralInvite.assets import GeneralInviteAssets
from tasks.Component.GeneralInvite.config_invite import FindMode
from tasks.Component.GeneralInvite.general_invite import GeneralInvite, RoomType


class LoopGuard(AssertionError):
    pass


class ReachedFriendList(AssertionError):
    pass


def make_task():
    return object.__new__(GeneralInvite)


class FullRoomTests(unittest.TestCase):
    def prepare_task(self, add_1_present):
        task = make_task()
        task.room_type = RoomType.NORMAL_3
        task.device = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8))
        task.is_in_room = Mock(return_value=True)
        task.appear_then_click = Mock(return_value=False)
        screenshots = 0

        def screenshot():
            nonlocal screenshots
            screenshots += 1
            if screenshots > 2:
                raise LoopGuard('invitation did not leave the preparation loop')

        def appear(rule, **kwargs):
            if rule is task.I_ADD_1:
                return add_1_present
            return False

        task.screenshot = screenshot
        task.appear = appear
        return task

    def test_full_three_person_room_returns_before_another_invitation(self):
        task = self.prepare_task(add_1_present=False)

        self.assertTrue(GeneralInvite.invite_friend(task, 'friend'))
        clicked_rules = [call.args[0] for call in task.appear_then_click.call_args_list]
        self.assertNotIn(task.I_ADD_1, clicked_rules)

    def test_available_three_person_room_clicks_middle_add_and_continues(self):
        task = self.prepare_task(add_1_present=True)
        clicked_middle = False

        def click(rule, **kwargs):
            nonlocal clicked_middle
            if rule is task.I_ADD_1:
                clicked_middle = True
                return True
            return False

        original_appear = task.appear

        def appear(rule, **kwargs):
            if clicked_middle and rule is task.I_LOAD_FRIEND:
                raise ReachedFriendList
            return original_appear(rule, **kwargs)

        task.appear_then_click.side_effect = click
        task.appear = appear

        with self.assertRaises(ReachedFriendList):
            GeneralInvite.invite_friend(task, 'friend')


class FriendTabTests(unittest.TestCase):
    def test_first_tab_uses_mean_color_and_direct_coordinate_click(self):
        task = make_task()
        task.device = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8))
        task.screenshot = Mock()
        task.O_F_LIST_1 = SimpleNamespace(ocr=Mock(return_value='好友'))
        task.O_F_LIST_2 = SimpleNamespace(ocr=Mock(return_value=''))
        task.O_F_LIST_3 = SimpleNamespace(ocr=Mock(return_value=''))
        task.O_F_LIST_4 = SimpleNamespace(ocr=Mock(return_value=''))
        task.detect_select = Mock(return_value=True)
        task.click = Mock(return_value=True)
        task.appear_then_click = Mock(return_value=False)
        confirm_calls = 0

        def appear(rule, **kwargs):
            nonlocal confirm_calls
            if rule is task.I_LOAD_FRIEND or rule is task.I_FLAG_1_ON:
                return True
            if rule is task.I_INVITE_ENSURE:
                confirm_calls += 1
                return confirm_calls == 1
            return False

        task.appear = appear
        with patch.object(task.I_FLAG_1_ON, 'match_mean_color', side_effect=[False, True]) as mean_color, \
                patch('tasks.Component.GeneralInvite.general_invite.sleep'):
            self.assertTrue(GeneralInvite.invite_friend(task, 'friend', FindMode.AUTO_FIND))

        self.assertEqual(mean_color.call_count, 2)
        # PR 起第一页改用模板自身平均色（与历史常量 227/193/153 在 bias 10 内等价）
        mean_color.assert_called_with(task.device.image, task.I_FLAG_1_ON.mean_color, 10)
        for actual, legacy in zip(task.I_FLAG_1_ON.mean_color, (227, 193, 153)):
            self.assertLessEqual(abs(actual - legacy), 10)
        task.click.assert_called_once_with(task.I_FLAG_1_OFF, interval=1)


class ImageRegressionTests(unittest.TestCase):
    @staticmethod
    def color_rule():
        return RuleImage(
            roi_front=(1, 1, 2, 2), roi_back=(1, 1, 2, 2),
            method='Template matching', threshold=0.8, file='unused.png',
        )

    def test_mean_color_accepts_positive_and_rejects_negative_sample(self):
        rule = self.color_rule()
        image = np.zeros((4, 4, 3), dtype=np.uint8)
        image[1:3, 1:3] = (227, 193, 153)
        self.assertTrue(rule.match_mean_color(image, (227, 193, 153), bias=10))

        image[1:3, 1:3] = (217, 193, 153)
        self.assertTrue(rule.match_mean_color(image, (227, 193, 153), bias=10))
        image[1:3, 1:3] = (216, 193, 153)
        self.assertFalse(rule.match_mean_color(image, (227, 193, 153), bias=10))

    def test_zero_variance_and_nonfinite_template_results_stay_rejected(self):
        flat = np.full((4, 4, 3), 127, dtype=np.uint8)
        textured = flat.copy()
        textured[0, 0] = (0, 127, 255)
        self.assertTrue(RuleImage._template_is_degenerate(flat))
        self.assertFalse(RuleImage._template_is_degenerate(textured))

        sanitized = RuleImage._sanitize_match_result(
            np.array([[np.nan, np.inf, -np.inf, 0.25]], dtype=np.float32)
        )
        np.testing.assert_array_equal(sanitized, [[-1.0, -1.0, -1.0, 0.25]])
        self.assertTrue(np.isfinite(sanitized).all())

    def test_selected_tab_and_invite_confirmation_use_upstream_rois(self):
        selected = GeneralInviteAssets.I_FLAG_1_ON
        ensure = GeneralInviteAssets.I_INVITE_ENSURE
        self.assertEqual(tuple(selected.roi_front), (358, 129, 56, 15))
        self.assertEqual(tuple(selected.roi_back), (358, 129, 56, 15))
        self.assertEqual(tuple(ensure.roi_front), (517, 553, 132, 60))
        self.assertEqual(tuple(ensure.roi_back), (473, 505, 409, 121))

        image = cv2.imdecode(np.fromfile(selected.file, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        self.assertIsNotNone(image)
        self.assertEqual(image.shape[:2], (15, 56))


class InviteAgainTests(unittest.TestCase):
    def test_existing_three_second_throttle_is_preserved(self):
        task = make_task()
        task.screenshot = Mock()
        confirm_appearances = iter((True, True, False))
        check_appearances = iter((False, False, True))

        def appear(rule, **kwargs):
            if rule is task.I_UI_CONFIRM:
                return next(confirm_appearances)
            if rule is task.I_UI_CHECK:
                return next(check_appearances)
            if rule is task.I_UI_UNCHECK:
                return True
            return False

        task.appear = appear
        task.appear_then_click = Mock(return_value=True)

        self.assertTrue(GeneralInvite.check_and_invite(task, default_invite=True))
        self.assertEqual(
            [call.kwargs['interval'] for call in task.appear_then_click.call_args_list],
            [3, 3],
        )


if __name__ == '__main__':
    unittest.main()
