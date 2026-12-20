from tasks.AbyssShadows.script_task import (
    _select_boss_should_click,
    _select_boss_should_give_up,
)
import tasks.AbyssShadows.script_task as st
from types import SimpleNamespace
from unittest.mock import patch
import time as _time


class _TimeProxy:
    """time 模块代理：覆盖 monotonic 与 sleep，其余成员委托真实模块。

    select_boss 路径当前实际只用 monotonic（script_task.py:448、:469）
    与 device.sleep（:459、:480，测试中为推进假时钟的 fake）。sleep(3)
    （:630）在 click_enemy_area，不在该路径内。覆盖 sleep 是防御性写法：
    路径将来改用 time.sleep 时仍推进假时钟、不真实等待。代理保留真实模块
    其余成员，避免 SimpleNamespace 替换整个引用名后其他成员 AttributeError。
    """

    def __init__(self, monotonic, sleep):
        self._monotonic = monotonic
        self._sleep = sleep

    def __getattr__(self, name):
        if name == 'monotonic':
            return self._monotonic
        if name == 'sleep':
            return self._sleep
        return getattr(_time, name)


def test_select_boss_give_up_requires_minimum_click_span():
    assert _select_boss_should_give_up(3, 100.0, 110.0) is False
    assert _select_boss_should_give_up(3, 100.0, 131.0) is True
    assert _select_boss_should_give_up(2, 100.0, 200.0) is False
    assert _select_boss_should_give_up(5, 100.0, 130.0) is True


def test_select_boss_click_interval_and_limit():
    # 首次点击允许
    assert _select_boss_should_click(0, None, 100.0) is True
    # 距上次点击不足 5 秒不允许，满 5 秒允许
    assert _select_boss_should_click(1, 100.0, 104.9) is False
    assert _select_boss_should_click(1, 100.0, 105.0) is True
    # 已点 6 次后点击门控恒为 False，包括满 30 秒时；
    # 放弃由循环内点击前的前置判定收口，不再出现第 7 次点击
    assert _select_boss_should_click(6, 120.0, 125.0) is False
    assert _select_boss_should_click(6, 120.0, 130.0) is False
    assert _select_boss_should_give_up(6, 100.0, 130.0) is True


def _make_select_boss_obj(clock, clicks, navigation_after=None):
    """构造 select_boss 循环级测试对象：点击零耗时，时钟只由 sleep 推进。

    零耗时点击使门控时序确定：点击落在 0,5,10,15,20,25 秒共 6 次，
    30 秒放弃前置判定收口。真实点击带耗时时可能在第 6 次前因跨度
    达标放弃（5-6 次）。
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


def test_select_boss_loop_gives_up_after_six_clicks():
    clock = {'now': 0.0}
    clicks = {'n': 0}
    obj, FakeTimer = _make_select_boss_obj(clock, clicks)
    with patch.object(st, 'Timer', FakeTimer), \
            patch.object(
                st, 'time',
                _TimeProxy(
                    monotonic=lambda: clock['now'],
                    sleep=lambda s: clock.__setitem__(
                        'now', clock['now'] + s))):
        assert obj.select_boss(st.AreaType.DRAGON) is False
    assert clicks['n'] == 6


def test_select_boss_loop_returns_true_when_navigation_appears():
    clock = {'now': 0.0}
    clicks = {'n': 0}
    obj, FakeTimer = _make_select_boss_obj(
        clock, clicks, navigation_after=2)
    with patch.object(st, 'Timer', FakeTimer), \
            patch.object(
                st, 'time',
                _TimeProxy(
                    monotonic=lambda: clock['now'],
                    sleep=lambda s: clock.__setitem__(
                        'now', clock['now'] + s))):
        assert obj.select_boss(st.AreaType.DRAGON) is True
    assert clicks['n'] == 2
