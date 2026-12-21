import ast
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock


class RuleImage:
    def __init__(self, name="image"):
        self.name = name
        self.roi_front = (604, 537, 42, 52)


class RuleOcr:
    def __init__(self, name="ocr"):
        self.name = name


class RuleClick:
    def __init__(self, name="click"):
        self.name = name


class FakeTimer:
    def __init__(self, seconds):
        self.seconds = seconds
        self.checks = 0

    def start(self):
        return self

    def reached(self):
        self.checks += 1
        return self.checks > self.seconds

    def reset(self):
        self.checks = 0


class FakeLogger:
    def __getattr__(self, name):
        return Mock()


class BaseTask:
    pass


class BuyAssets:
    pass


class Special:
    pass


class FriendshipPointsConfig:
    pass


def module(name, **attributes):
    result = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(result, key, value)
    return result


def load_source(name, path, stubs):
    previous = {key: sys.modules.get(key) for key in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        return loaded
    finally:
        for key, value in previous.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


class BuyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        logger = FakeLogger()
        stubs = {
            "tasks.GameUi.page": module("tasks.GameUi.page", random_click=lambda: None),
            "module.atom.image": module("module.atom.image", RuleImage=RuleImage),
            "module.atom.ocr": module("module.atom.ocr", RuleOcr=RuleOcr),
            "module.atom.click": module("module.atom.click", RuleClick=RuleClick),
            "module.logger": module("module.logger", logger=logger),
            "module.base.timer": module("module.base.timer", Timer=FakeTimer),
            "tasks.base_task": module("tasks.base_task", BaseTask=BaseTask),
            "tasks.Component.Buy.assets": module("tasks.Component.Buy.assets", BuyAssets=BuyAssets),
            "tasks.RichMan.mall.special": module("tasks.RichMan.mall.special", Special=Special),
            "tasks.RichMan.config": module(
                "tasks.RichMan.config", FriendshipPoints=FriendshipPointsConfig
            ),
        }
        root = Path(__file__).parents[4]
        cls.buy_source = load_source(
            "buy_under_test", root / "tasks/Component/Buy/buy.py", stubs
        )
        cls.friendship_source = load_source(
            "friendship_under_test", root / "tasks/RichMan/mall/friendship_points.py", stubs
        )

    def make_buy(self):
        buy = self.buy_source.Buy()
        buy.device = types.SimpleNamespace(image=object(), click_record_remove=Mock())
        buy.I_BUY_PLUS = RuleImage("plus")
        buy.I_BUY_ADD = RuleImage("add")
        buy.I_BUY_JADE = RuleImage("jade")
        buy.I_UI_REWARD = RuleImage("reward")
        buy.I_UI_CONFIRM_SAMLL = RuleImage("limit")
        buy.C_BUY_CANCEL = RuleClick("cancel")
        buy.C_BUY_MORE = RuleClick("confirm")
        buy.O_BUY_NUMBER = Mock()
        buy.O_BUY_PRICE = Mock()
        buy.screenshot = Mock()
        buy.appear = Mock(return_value=False)
        buy.appear_then_click = Mock(return_value=False)
        buy.ocr_appear_click = Mock(return_value=False)
        buy.click = Mock(return_value=False)
        buy.ui_reward_appear_click = Mock(return_value=False)
        buy.ui_click_until_disappear = Mock()
        buy.check_image = RuleImage("check")
        buy.start_click = RuleImage("start")
        return buy

    def test_single_window_price_threshold(self):
        for price, should_buy in ((50, True), (85, True), (90, False)):
            with self.subTest(price=price):
                buy = self.make_buy()
                buy._buy_read_price = Mock(return_value=price)
                buy._buy_cancel = Mock(return_value=True)
                buy.buy_one = Mock(return_value=True)
                result = buy._buy_with_price(
                    buy.start_click, buy.check_image, False, 85, 1000, 10
                )
                self.assertEqual(result, should_buy)
                self.assertEqual(buy.buy_one.call_count, int(should_buy))
                self.assertEqual(buy._buy_cancel.call_count, int(not should_buy))

    def test_balance_enough_buys_all_remaining(self):
        buy = self.make_buy()
        buy._buy_read_price = Mock(return_value=50)
        buy.buy_more = Mock(return_value=True)
        self.assertTrue(
            buy._buy_with_price(buy.start_click, buy.check_image, True, 85, 500, 10)
        )
        buy.buy_more.assert_called_once_with(buy.start_click, None)

    def test_balance_insufficient_buys_one_by_one(self):
        buy = self.make_buy()
        buy._buy_read_price = Mock(return_value=50)
        buy._buy_more_default = Mock(return_value=True)
        buy.buy_more = Mock()
        self.assertTrue(
            buy._buy_with_price(buy.start_click, buy.check_image, True, 85, 120, 10)
        )
        buy._buy_more_default.assert_called_once_with(buy.start_click)
        buy.buy_more.assert_not_called()

    def test_balance_below_one_cancels(self):
        buy = self.make_buy()
        buy._buy_read_price = Mock(return_value=50)
        buy._buy_cancel = Mock(return_value=True)
        buy._buy_more_default = Mock()
        self.assertFalse(
            buy._buy_with_price(buy.start_click, buy.check_image, True, 85, 49, 10)
        )
        buy._buy_cancel.assert_called_once_with(buy.check_image)
        buy._buy_more_default.assert_not_called()

    def test_buy_window_selection(self):
        buy = self.make_buy()
        buy.appear.side_effect = lambda target: target is buy.I_BUY_PLUS
        buy.buy_more = Mock(return_value=True)
        self.assertTrue(buy.buy_one_or_more(buy.start_click, buy.check_image, 3))
        buy.buy_more.assert_called_once_with(buy.start_click, 3)

        buy = self.make_buy()
        buy.appear.side_effect = lambda target: target is buy.check_image
        buy.buy_one = Mock(return_value=True)
        self.assertTrue(buy.buy_one_or_more(buy.start_click, buy.check_image, 3))
        buy.buy_one.assert_called_once_with(buy.start_click, buy.check_image)

    def test_multi_window_number_one_uses_default(self):
        buy = self.make_buy()
        buy.appear.side_effect = lambda target: target is buy.I_BUY_PLUS
        buy._buy_more_default = Mock(return_value=True)
        self.assertTrue(buy.buy_one_or_more(buy.start_click, buy.check_image, 1))
        buy._buy_more_default.assert_called_once_with(buy.start_click)

    def test_cancel_is_bounded(self):
        buy = self.make_buy()
        buy.appear.side_effect = lambda target: target in (buy.I_BUY_PLUS, buy.check_image)
        buy.click = Mock(return_value=True)
        self.assertFalse(buy._buy_cancel(buy.check_image))
        self.assertLessEqual(buy.screenshot.call_count, 12)
        self.assertEqual(buy.click.call_count, 10)

    def test_number_over_ten_clears_click_record_every_seven(self):
        buy = self.make_buy()
        buy.appear.side_effect = lambda target, **kwargs: target is buy.I_BUY_PLUS
        buy.appear_then_click.side_effect = lambda target, **kwargs: target is buy.I_BUY_ADD
        # 新契约：先 OCR 再点击加号，目标数量 20 需连续两次读数确认
        buy.O_BUY_NUMBER.ocr.side_effect = [1, 2, 3, 4, 5, 6, 7, 20, 20]
        buy.ui_reward_appear_click.return_value = True
        self.assertTrue(buy.buy_more(buy.start_click, 20))
        self.assertEqual(buy.appear_then_click.call_count, 7)
        buy.device.click_record_remove.assert_called_once_with(buy.I_BUY_ADD)

    def test_friendship_forwards_price_balance_and_remain(self):
        friendship = self.friendship_source.FriendshipPoints()
        friendship.device = types.SimpleNamespace(image=object())
        friendship.screenshot = Mock()
        friendship.appear = Mock(return_value=True)
        friendship._special_check_remain = Mock(return_value=7)
        friendship.buy_one_or_more = Mock(return_value=True)
        money_ocr = Mock()
        money_ocr.ocr.return_value = 500
        button = RuleImage("blue")
        check = RuleImage("check")
        self.assertTrue(
            friendship.buy_mall_one(button, check, money_ocr, 85, more_window=True, max_price=85)
        )
        friendship.buy_one_or_more.assert_called_once_with(
            button, check, max_price=85, money=500, remain=7
        )

    def test_dynamic_price_allows_balance_below_fixed_threshold(self):
        friendship = self.friendship_source.FriendshipPoints()
        friendship.device = types.SimpleNamespace(image=object())
        friendship.screenshot = Mock()
        friendship.appear = Mock(return_value=True)
        friendship._special_check_remain = Mock(return_value=7)
        friendship.buy_one_or_more = Mock(return_value=True)
        money_ocr = Mock()
        money_ocr.ocr.return_value = 60
        button = RuleImage("blue")
        check = RuleImage("check")
        self.assertTrue(friendship.buy_mall_one(
            button, check, money_ocr, 85, more_window=True, max_price=85,
        ))
        friendship.buy_one_or_more.assert_called_once_with(
            button, check, max_price=85, money=60, remain=7,
        )

    def test_fixed_price_keeps_original_balance_guard(self):
        friendship = self.friendship_source.FriendshipPoints()
        friendship.device = types.SimpleNamespace(image=object())
        friendship.screenshot = Mock()
        friendship.appear = Mock(return_value=True)
        friendship._special_check_remain = Mock(return_value=7)
        friendship.buy_one = Mock()
        money_ocr = Mock()
        money_ocr.ocr.return_value = 60
        self.assertFalse(friendship.buy_mall_one(
            RuleImage("blue"), RuleImage("check"), money_ocr, 85,
        ))
        friendship.buy_one.assert_not_called()

    def test_mystery_amulet_enables_price_and_window_options(self):
        path = Path(__file__).parents[4] / "tasks/MysteryShop/script_task.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "dict"
            and any(
                keyword.arg == "buy_money"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value == 85
                for keyword in node.keywords
            )
        ]
        self.assertEqual(len(calls), 1)
        keywords = {keyword.arg: keyword.value.value for keyword in calls[0].keywords}
        self.assertIs(keywords["more_window"], True)
        self.assertEqual(keywords["max_price"], 85)


if __name__ == "__main__":
    unittest.main()
