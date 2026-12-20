from tasks.AbyssShadows.script_task import (
    _select_boss_should_click,
    _select_boss_should_give_up,
)
import tasks.AbyssShadows.script_task as st
from types import SimpleNamespace
from unittest.mock import patch


def test_select_boss_give_up_requires_minimum_click_span():
    assert _select_boss_should_give_up(3, 100.0, 110.0) is False
    assert _select_boss_should_give_up(3, 100.0, 131.0) is True
    assert _select_boss_should_give_up(2, 100.0, 200.0) is False
    assert _select_boss_should_give_up(5, 100.0, 130.0) is True


def test_select_boss_click_interval_and_limit():
    # 首次点击允许
    assert _select_boss_should_click(0, None, None, 100.0) is True
    # 距上次点击不足 5 秒不允许，满 5 秒允许
    assert _select_boss_should_click(1, 100.0, 100.0, 104.9) is False
    assert _select_boss_should_click(1, 100.0, 100.0, 105.0) is True
    # 已点 6 次且跨度未满 30 秒：节流等待，不再多点
    assert _select_boss_should_click(6, 100.0, 120.0, 125.0) is False
    # 满 30 秒后点击门控放行，但放弃条件优先（循环先判放弃）
    assert _select_boss_should_click(6, 100.0, 120.0, 130.0) is True
    assert _select_boss_should_give_up(6, 100.0, 130.0) is True


def _make_select_boss_obj(clock, clicks, navigation_after=None):
    """构造 select_boss 循环级测试对象：点击零耗时，时钟只由 sleep 推进。

    零耗时点击使门控时序确定：点击落在 0,5,10,15,20,25 秒，点满 6 次后
    节流等待，30 秒门控放行第 7 次并触发放弃收口。真实点击带 interval
    耗时时实际为 6 次（docstring 已写明 6-7 次口径）。
    """
    obj = st.ScriptTask.__new__(st.ScriptTask)
    obj.screenshot = lambda: None

    def appear(asset, **kw):
        if asset is obj.I_ABYSS_DRAGON:
            return True
        return (navigation_after is not None
                and clicks['n'] >= navigation_after)

    obj.appear = appear
    obj.click = lambda area, interval=0: (
        clicks.__setitem__('n', clicks['n'] + 1), True)[1]
    obj.device = SimpleNamespace(
        sleep=lambda s: clock.__setitem__('now', clock['now'] + s))

    class FakeTimer:
        def __init__(self, limit):
            self.limit = limit

        def start(self):
            self.start_time = clock['now']
            return self

        def reached(self):
            return clock['now'] - self.start_time >= self.limit

    return obj, FakeTimer


def test_select_boss_loop_gives_up_after_seventh_click():
    clock = {'now': 0.0}
    clicks = {'n': 0}
    obj, FakeTimer = _make_select_boss_obj(clock, clicks)
    with patch.object(st, 'Timer', FakeTimer), \
            patch.object(st.time, 'monotonic', lambda: clock['now']):
        assert obj.select_boss(st.AreaType.DRAGON) is False
    assert clicks['n'] == 7


def test_select_boss_loop_returns_true_when_navigation_appears():
    clock = {'now': 0.0}
    clicks = {'n': 0}
    obj, FakeTimer = _make_select_boss_obj(
        clock, clicks, navigation_after=2)
    with patch.object(st, 'Timer', FakeTimer), \
            patch.object(st.time, 'monotonic', lambda: clock['now']):
        assert obj.select_boss(st.AreaType.DRAGON) is True
    assert clicks['n'] == 2
