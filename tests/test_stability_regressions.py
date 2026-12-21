import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tasks.CollectiveMissions.script_task import ScriptTask as CollectiveTask
from tasks.Component.Buy.buy import Buy
from tasks.DailyTrifles.script_task import ScriptTask as DailyTask


class DailyStoreTests(unittest.TestCase):
    def make_task(self, sign_after=None):
        clicks = []
        def appear(rule, **kwargs):
            return rule is DailyTask.I_GIFT_SIGN and sign_after is not None and len(clicks) >= sign_after

        def recommend(rule, **kwargs):
            if rule is DailyTask.I_GIFT_RECOMMEND:
                clicks.append(rule)
                return True
            return False

        return SimpleNamespace(
            goto_page=Mock(), screenshot=Mock(), appear=appear,
            appear_then_click=recommend, ui_get_reward=Mock(return_value=True),
            I_GIFT_SIGN=DailyTask.I_GIFT_SIGN, I_GIFT_RECOMMEND=DailyTask.I_GIFT_RECOMMEND,
        ), clicks

    def test_recommend_is_retried_at_most_four_times(self):
        task, clicks = self.make_task()
        with patch('tasks.DailyTrifles.script_task.sleep'):
            DailyTask.run_store_sign(task)
        self.assertEqual(len(clicks), 4)
        task.ui_get_reward.assert_not_called()

    def test_unclickable_recommend_is_still_bounded(self):
        task, clicks = self.make_task()
        task.appear_then_click = Mock(return_value=False)
        with patch('tasks.DailyTrifles.script_task.sleep'):
            DailyTask.run_store_sign(task)
        self.assertEqual(task.screenshot.call_count, 5)
        self.assertEqual(task.appear_then_click.call_count, 4)
        self.assertEqual(clicks, [])

    def test_recommend_stops_when_sign_is_available(self):
        task, clicks = self.make_task(sign_after=2)
        with patch('tasks.DailyTrifles.script_task.sleep'):
            DailyTask.run_store_sign(task)
        self.assertEqual(len(clicks), 2)
        task.ui_get_reward.assert_called_once()


class FakeTimer:
    instances = []

    def __init__(self, *_):
        self.reached_result = False
        self.resets = 0
        self.started = False
        self.__class__.instances.append(self)

    def start(self):
        self.started = True

    def reached(self):
        return self.reached_result

    def reset(self):
        self.resets += 1
        self.reached_result = False


class CollectiveMissionTests(unittest.TestCase):
    def setUp(self):
        FakeTimer.instances = []

    @staticmethod
    def make_donation_task(reward):
        present, matter = object(), object()
        ocr = SimpleNamespace(ocr=Mock(return_value=(0, 0, 100)))
        task = SimpleNamespace(
            screenshot=Mock(), ui_reward_appear_click=reward,
            appear_then_click=Mock(return_value=False),
            appear=lambda rule, **kwargs: rule in (present, matter),
            click=Mock(return_value=False), swipe=Mock(),
            I_CM_PRESENT=present, I_CM_MATTER=matter, I_CM_REWARDS=object(),
            config=SimpleNamespace(script=SimpleNamespace(device=SimpleNamespace(control_method='adb'))),
            device=SimpleNamespace(image=None),
            O_CM_1_MATTER=ocr, O_CM_2_MATTER=ocr, O_CM_3_MATTER=ocr, O_CM_4_MATTER=ocr,
        )
        for prefix, names in [('C_CM_', range(1, 4)), ('S_CM_MATTER_', range(1, 5)), ('I_CM_ADD_', range(1, 5))]:
            for index in names:
                setattr(task, prefix + str(index), object())
        return task

    def test_donate_timeout_does_not_loop_forever(self):
        task = self.make_donation_task(Mock(return_value=False))
        task.appear_then_click = Mock(side_effect=[False, False, AssertionError('donation did not time out')])
        def immediate_timeout(*_):
            instance = FakeTimer(*_)
            instance.reached_result = True
            return instance
        with patch('tasks.CollectiveMissions.script_task.Timer', immediate_timeout):
            self.assertTrue(CollectiveTask._donate(task, 0))
        task.appear_then_click.assert_not_called()

    def test_two_rewards_are_collected_and_timer_reset(self):
        task = self.make_donation_task(Mock(return_value=True))
        with patch('tasks.CollectiveMissions.script_task.Timer', FakeTimer):
            self.assertTrue(CollectiveTask._donate(task, 0))
        timer = FakeTimer.instances[0]
        self.assertTrue(timer.started)
        self.assertGreaterEqual(timer.resets, 2)
        self.assertEqual(task.ui_reward_appear_click.call_count, 3)

    def test_eighth_mission_switch_clears_click_record(self):
        switch = SimpleNamespace(
            match_brightness=Mock(return_value=True),
            match_mean_color=Mock(side_effect=[True] * 8 + [False]),
        )
        device = SimpleNamespace(click_record_clear=Mock())
        task = SimpleNamespace(
            screenshot=Mock(), detect_one=Mock(return_value='other'),
            I_CM_SWITCH=switch, device=device,
            O_CM_1=object(), O_CM_2=object(),
            appear_then_click=Mock(return_value=True),
        )
        device.image = None
        self.assertFalse(CollectiveTask.select_mission(task, 'target'))
        device.click_record_clear.assert_called_once_with()


class BuyClickProtectionTests(unittest.TestCase):
    def run_buy(self, number):
        add_clicks = []
        device = SimpleNamespace(click_record_remove=Mock(), image=None)

        # 区分短周期 OCR 节流计时器（已到达）与 60s 兜底超时计时器（未到达）；
        # 生产代码用 Timer(...).start() 链式取超时对象，start 需返回计时器自身
        def make_timer(interval=0.1, **kwargs):
            t = SimpleNamespace(reached=Mock(return_value=float(interval) < 1), reset=Mock())
            t.start = Mock(return_value=t)
            return t
        task = SimpleNamespace(
            screenshot=Mock(), device=device,
            # 新契约：先 OCR 再决定加/减，且数量决策由 Buy 静态方法提供
            O_BUY_NUMBER=SimpleNamespace(
                ocr=Mock(side_effect=lambda _: number if len(add_clicks) >= 8 else len(add_clicks) + 1)
            ),
            ui_reward_appear_click=Mock(return_value=True),
            click=Mock(return_value=False),
            I_BUY_PLUS=Buy.I_BUY_PLUS, I_BUY_ADD=Buy.I_BUY_ADD,
            I_UI_REWARD=object(), C_BUY_MORE=object(),
            _quantity_action=Buy._quantity_action,
            _settle_decision=Buy._settle_decision,
        )
        task.appear = lambda rule, **kwargs: rule is Buy.I_BUY_PLUS
        def add(rule, **kwargs):
            if rule is Buy.I_BUY_ADD:
                add_clicks.append(rule)
                return len(add_clicks) <= 8
            return False
        task.appear_then_click = add
        with patch('tasks.Component.Buy.buy.Timer', side_effect=make_timer), \
                patch('tasks.Component.Buy.buy.time.sleep'):
            self.assertTrue(Buy.buy_more(task, start_click=object(), number=number))
        return device, add_clicks

    def test_large_purchase_clears_every_seven_add_clicks(self):
        device, clicks = self.run_buy(12)
        self.assertEqual(len(clicks), 8)
        device.click_record_remove.assert_called_once_with(Buy.I_BUY_ADD)

    def test_small_purchase_does_not_clear_click_record(self):
        device, _ = self.run_buy(8)
        device.click_record_remove.assert_not_called()
