import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tasks.RichMan.assets import RichManAssets
from tasks.RichMan.guild import Guild
from tasks.RichMan.mall.scales import Scales
from tasks.RichMan.mall.special import Special


class StopGuildStore(Exception):
    pass


class GuildStoreTests(unittest.TestCase):
    def test_failed_swipes_do_not_consume_no_progress_limit(self):
        task = Guild.__new__(Guild)
        task.I_GUILD_CLOSE_RED = object()
        task.I_GUILD_SHRINE = object()
        task.S_GUILD_STORE = object()
        task.I_GUILD_BLUE = object()
        task.goto_page = Mock()
        task.screenshot = Mock()
        task.appear = Mock(side_effect=lambda rule: rule in (task.I_GUILD_CLOSE_RED, task.I_GUILD_SHRINE))
        task.appear_then_click = Mock(return_value=False)
        task.swipe = Mock(side_effect=[False] * 7 + [True, StopGuildStore()])
        con = SimpleNamespace(
            enable=True,
            mystery_amulet=True,
            black_daruma_scrap=False,
            skin_ticket=False,
        )

        with patch('tasks.RichMan.guild.time.sleep'), self.assertRaises(StopGuildStore):
            task.execute_guild(con)

        self.assertEqual(task.swipe.call_count, 9)


class SpecialStoreTests(unittest.TestCase):
    def test_sold_out_stops_before_swiping(self):
        task = Special.__new__(Special)
        task.I_SP_BUY_TOTEM = object()
        task.I_SP_BUY_MEDIUM = object()
        task.I_SP_BUY_LOW = object()
        task.I_SP_SWIPE_CHECK = object()
        task.I_SOLD_OUT = object()
        task._enter_special = Mock()
        task.screenshot = Mock()
        task.appear = Mock(side_effect=lambda rule: rule is task.I_SOLD_OUT)
        task.swipe = Mock(side_effect=AssertionError('sold-out store must not swipe'))

        task.execute_special(SimpleNamespace(enable=True))

        task.swipe.assert_not_called()


class ScalesTests(unittest.TestCase):
    def make_sea_task(self, auto, money, buy_number=2, remain=None):
        task = Scales.__new__(Scales)
        task.config = SimpleNamespace(
            rich_man=SimpleNamespace(scales=SimpleNamespace(enable_book_auto=auto))
        )
        task.device = SimpleNamespace(image=object())
        task.I_SCA_PICTURE_BOOK = object()
        task.O_SCA_NUMBER_SEA = SimpleNamespace(
            ocr=Mock(return_value=buy_number if remain is None else remain)
        )
        task.O_SCA_RES_SEA = SimpleNamespace(ocr=Mock(return_value=money))
        task.screenshot = Mock()
        task.appear = Mock(return_value=True)
        task._scales_buy_more = Mock()
        task._scales_buy_sea_more = Mock()
        return task

    def test_single_big_six_star_is_collected(self):
        task = Scales.__new__(Scales)
        task.I_SCA_SIX_STAR = object()
        task.I_SCA_REWARD = object()
        task.I_SCA_SIX_STAR_BIG = object()
        task.C_SCA_SOULS_BACK = object()
        task.C_BUY_MORE = object()
        task._scales_buy_confirm = Mock()
        task.screenshot = Mock()
        big_results = iter((True, True, False))
        task.appear = Mock(
            side_effect=lambda rule: next(big_results) if rule is task.I_SCA_SIX_STAR_BIG else False
        )

        def click(rule, **kwargs):
            if rule is not task.C_SCA_SOULS_BACK:
                raise AssertionError('purchase retried instead of collecting big six-star reward')
            return True

        task.click = Mock(side_effect=click)
        with patch('tasks.RichMan.mall.scales.time.sleep'):
            task._scales_buy_more(object())

        task.click.assert_called_once_with(task.C_SCA_SOULS_BACK, interval=1)

    def test_sea_auto_selection_buys_once_with_sufficient_balance(self):
        task = self.make_sea_task(auto=True, money=400, buy_number=20)
        with patch('tasks.RichMan.mall.scales.time.sleep'):
            task._scales_sea(20)

        # 余额 400 按单价 200 最多可买 2 个，与配置数量 20 取小
        task._scales_buy_more.assert_called_once_with(task.I_SCA_PICTURE_BOOK, 2)
        task._scales_buy_sea_more.assert_not_called()

    def test_sea_auto_selection_stops_with_insufficient_balance(self):
        task = self.make_sea_task(auto=True, money=199, buy_number=20)
        task._scales_sea(20)

        task._scales_buy_more.assert_not_called()
        task._scales_buy_sea_more.assert_not_called()

    def test_sea_manual_selection_preserves_quantity_purchase(self):
        task = self.make_sea_task(auto=False, money=400)
        with patch('tasks.RichMan.mall.scales.time.sleep'):
            task._scales_sea(2)

        task._scales_buy_sea_more.assert_called_once_with(task.I_SCA_PICTURE_BOOK, 2)
        task._scales_buy_more.assert_not_called()

    def test_sea_manual_selection_stops_with_insufficient_balance(self):
        task = self.make_sea_task(auto=False, money=199)
        task._scales_sea(2)

        task._scales_buy_sea_more.assert_not_called()
        task._scales_buy_more.assert_not_called()


class BondlingsAssetTests(unittest.TestCase):
    def test_money_ocr_uses_expanded_roi(self):
        expected = (1120, 12, 142, 33)
        self.assertEqual(tuple(RichManAssets.O_BL_CHECK_MONEY.roi), expected)
        self.assertEqual(tuple(RichManAssets.O_BL_CHECK_MONEY.area), expected)


if __name__ == '__main__':
    unittest.main()
