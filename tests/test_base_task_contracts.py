"""Offline contract tests for PR #1 base_task fixes (MF-1, MF-5, S-1)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from module.atom.click import RuleClick
from module.atom.image import RuleImage
from module.atom.long_click import RuleLongClick
from module.atom.ocr import RuleOcr
from module.exception import GameStuckError
from module.ocr.base_ocr import OcrMethod, OcrMode
from tasks.base_task import BaseTask


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class IntervalTask(BaseTask):
    def __init__(self):
        self.interval_timer = {}
        self.device = SimpleNamespace(image=None)


class FakeRule:
    name = 'FAKE_RULE'

    def __init__(self):
        self.calls = 0

    def match(self, image, threshold=None):
        self.calls += 1
        return True


def test_mf1_interval_gate_allows_first_pass_and_then_throttles():
    """_interval_ready 首次放行且不启动计时，命中 reset 后才开始节流。"""
    clock = FakeClock()
    with patch('module.base.timer.time', clock):
        task = IntervalTask()
        rule = FakeRule()

        assert task._interval_ready('FAKE_RULE', 1.0) is True
        assert task.interval_timer['FAKE_RULE'].started() is False
        assert task._interval_ready('ANY', None) is True

        assert task.appear(rule, interval=1.0) is True
        assert rule.calls == 1
        assert task.interval_timer['FAKE_RULE'].started() is True

        # 间隔内直接拦截，不再调用 matcher
        assert task.appear(rule, interval=1.0) is False
        assert rule.calls == 1

        clock.now += 2.0
        assert task.appear(rule, interval=1.0) is True
        assert rule.calls == 2


class OcrClickTask(BaseTask):
    def __init__(self):
        self.device = SimpleNamespace(clicks=[], long_clicks=[])

        def click(x=None, y=None, **kwargs):
            self.device.clicks.append((x, y, kwargs))

        def long_click(x=None, y=None, **kwargs):
            self.device.long_clicks.append((x, y, kwargs))

        self.device.click = click
        self.device.long_click = long_click

    def ocr_appear(self, target, interval=None, exact=False):
        return True


def test_mf5_ocr_appear_click_handles_four_action_types():
    """ocr_appear_click 对 RuleClick/RuleLongClick/RuleImage/RuleOcr 都执行真点击。"""
    task = OcrClickTask()
    target = SimpleNamespace(name='OCR_TARGET')

    click = RuleClick((10, 20, 4, 6), (0, 0, 20, 20), name='click_action')
    assert task.ocr_appear_click(target, action=click) is True
    assert len(task.device.clicks) == 1
    x, y, kwargs = task.device.clicks[-1]
    assert 10 <= x < 14 and 20 <= y < 26
    assert kwargs['control_name'] == 'click_action'

    long_click = RuleLongClick((30, 40, 4, 6), (0, 0, 20, 20), duration=1500, name='long_action')
    assert task.ocr_appear_click(target, action=long_click) is True
    assert len(task.device.long_clicks) == 1
    x, y, kwargs = task.device.long_clicks[-1]
    assert 30 <= x < 34 and 40 <= y < 46
    assert kwargs['duration'] == pytest.approx(1.5)
    assert kwargs['control_name'] == 'long_action'

    assert task.ocr_appear_click(target, action=long_click, duration=2000) is True
    assert task.device.long_clicks[-1][2]['duration'] == pytest.approx(2.0)

    image = RuleImage((50, 60, 10, 10), (0, 0, 30, 30), 'Template matching', 0.8, 'img.png')
    assert task.ocr_appear_click(target, action=image) is True
    x, y, kwargs = task.device.clicks[-1]
    assert 50 <= x < 60 and 60 <= y < 70
    assert kwargs['control_name'] == 'IMG'

    ocr = RuleOcr(
        name='ocr_action', mode=OcrMode.FULL, method=OcrMethod.DEFAULT,
        roi=(70, 80, 10, 10), area=(70, 80, 10, 10), keyword='k',
    )
    assert task.ocr_appear_click(target, action=ocr) is True
    x, y, kwargs = task.device.clicks[-1]
    assert 70 <= x < 80 and 80 <= y < 90
    assert kwargs['control_name'] == 'OCR_ACTION'

    # 未知类型不再误以为已点击：返回 False 且不产生点击
    clicks_before = len(task.device.clicks)
    assert task.ocr_appear_click(target, action=object()) is False
    assert len(task.device.clicks) == clicks_before


class WaitTask(BaseTask):
    def __init__(self, clock, step=10.0, visible_after=None, wait_result=True):
        self.interval_timer = {}
        self.device = SimpleNamespace(image=None, clicks=[])
        self.clock = clock
        self.step = step
        self.visible_after = visible_after
        self.frames = 0

    def screenshot(self):
        self.frames += 1
        self.clock.now += self.step
        return self.device.image

    def appear(self, target, **kwargs):
        return self.visible_after is not None and self.frames >= self.visible_after

    def ocr_appear(self, target, **kwargs):
        return self.appear(target, **kwargs)


def make_image_rule():
    return RuleImage((0, 0, 1, 1), (0, 0, 10, 10), 'Template matching', 0.8, 'fake.png')


def test_s1_wait_until_appear_timeout_semantics():
    """wait_time=None 抛 GameStuckError；正数超时返回 False；0 表示不超时。"""
    target = make_image_rule()

    clock = FakeClock()
    with patch('module.base.timer.time', clock):
        task = WaitTask(clock, step=100.0)
        with pytest.raises(GameStuckError, match='timeout'):
            task.wait_until_appear(target)
        assert task.frames == 1

    clock = FakeClock()
    with patch('module.base.timer.time', clock):
        task = WaitTask(clock, step=10.0)
        assert task.wait_until_appear(target, wait_time=5) is False
        assert task.frames == 1

    clock = FakeClock()
    with patch('module.base.timer.time', clock):
        task = WaitTask(clock, step=100000.0, visible_after=1)
        assert task.wait_until_appear(target, wait_time=0) is True
        assert task.frames == 1


class ForwardTask(BaseTask):
    def __init__(self, appear_result=True):
        self.interval_timer = {}
        self.device = SimpleNamespace(clicks=[])
        self.result = appear_result
        self.forwarded = []

        def click(x=None, y=None, **kwargs):
            self.device.clicks.append((x, y, kwargs))

        self.device.click = click

    def wait_until_appear(self, *args, **kwargs):
        self.forwarded.append((args, kwargs))
        return self.result


def test_s1_wait_until_appear_then_click_forwards_wait_time_keyword():
    """wait_until_appear_then_click 用关键字透传 wait_time，不再错位成 skip_first_screenshot。"""
    target = make_image_rule()

    task = ForwardTask(appear_result=True)
    assert task.wait_until_appear_then_click(target, wait_time=5) is True
    args, kwargs = task.forwarded[-1]
    assert args == (target,)
    assert kwargs == {'wait_time': 5}
    assert len(task.device.clicks) == 1
    x, y, kwargs = task.device.clicks[-1]
    assert kwargs['control_name'] == target.name

    task = ForwardTask(appear_result=True)
    assert task.wait_until_appear_then_click(target, wait_time=None) is True
    args, kwargs = task.forwarded[-1]
    assert args == (target,)
    assert kwargs == {'wait_time': None}

    task = ForwardTask(appear_result=False)
    assert task.wait_until_appear_then_click(target, wait_time=5) is False
    assert task.device.clicks == []
