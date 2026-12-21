"""Offline contract tests for PR #1 MF-2 battle progress timeouts."""

from types import SimpleNamespace

import numpy as np
import pytest

import module.base.timer as timer_mod
from module.exception import GameStuckError
from tasks.Component.GeneralBattle import battle_wait as bw_mod
from tasks.Component.GeneralBattle import general_battle as gb_mod
from tasks.Component.GeneralBattle.battle_wait import (
    BattleWait,
    BattleWaitPlan,
    HookSignal,
    runtime,
)
from tasks.Component.GeneralBattle.general_battle import GeneralBattle


class FakeClock:
    def __init__(self):
        # Timer.started() 以 _current 非零判定已启动，起点不能用 0.0
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def fake_runtime(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(timer_mod, 'time', clock)
    monkeypatch.setattr(runtime, '_battle_active', False)
    monkeypatch.setattr(runtime, 'task_owner', None)
    monkeypatch.setattr(runtime, 'pub_ctx', None)
    monkeypatch.setattr(runtime, 'pri_ctx', {})
    return clock


def enable_only(monkeypatch, events):
    def setup_hook(cls, handlers):
        all_events = [runtime.hook2event(handler.__name__) for handler in handlers]
        return runtime.hook_enabled_update(
            enable=tuple(events),
            disable=tuple(event for event in all_events if event not in events),
        )

    monkeypatch.setattr(BattleWait, 'setup_hook', classmethod(setup_hook))


def step_plan():
    return BattleWaitPlan('step_probe', setup='probe')


class OfflineBattleWait(BattleWait):
    def __init__(self, clock, outcomes, mutate_names=False, changing_frames=False):
        self.clock = clock
        self.outcomes = list(outcomes)
        self.screenshots = 0
        self.step_calls = 0
        self.mutate_names = mutate_names
        self.changing_frames = changing_frames
        self.device = SimpleNamespace()

    def screenshot(self):
        self.screenshots += 1
        self.clock.now += 1.0
        if self.changing_frames:
            # 每帧较参考帧平均差 > 8.0，持续产生参考帧进展，避免 600s 无进展超时
            value = (self.screenshots * 16) % 256
            self.device.image = np.full((32, 32, 3), value, dtype=np.uint8)

    def _bw_setup_probe(self, pub, pri):
        if self.mutate_names:
            self.C_REWARD_1.name = 'MUTATED_REWARD'
        return HookSignal.DONE

    def _bw_step_probe(self, pub, pri):
        self.step_calls += 1
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def test_mf2_battle_wait_busy_resets_progress_timeout(fake_runtime, monkeypatch):
    enable_only(monkeypatch, {'step'})
    # BUSY 连续上限 20 次：前 20 次 BUSY 仍重置无进展计时，之后不再重置。
    # BUSY 20 次后再持续 CONTINUE，无进展计时从第 20 次重置点起算 600s。
    task = OfflineBattleWait(fake_runtime, [HookSignal.BUSY] * 20 + [HookSignal.CONTINUE])

    with pytest.raises(GameStuckError, match='Battle wait timeout'):
        task.battle_wait_with_strategy(battle_wait_plan=step_plan())
    assert task.screenshots == 621
    assert task.step_calls == 620
    assert runtime._battle_active is False

    # 超出上限的 BUSY 不再重置无进展计时：700 次 BUSY 同样在 600s 处超时
    fake_runtime.now = 1000.0
    task = OfflineBattleWait(fake_runtime, [HookSignal.BUSY] * 700)

    with pytest.raises(GameStuckError, match='Battle wait timeout'):
        task.battle_wait_with_strategy(battle_wait_plan=step_plan())
    assert task.screenshots == 621
    assert task.step_calls == 620
    assert runtime._battle_active is False


def test_mf2_battle_wait_no_progress_raises(fake_runtime, monkeypatch):
    enable_only(monkeypatch, {'step'})
    task = OfflineBattleWait(fake_runtime, [HookSignal.CONTINUE])

    with pytest.raises(GameStuckError, match='Battle wait timeout'):
        task.battle_wait_with_strategy(battle_wait_plan=step_plan())
    assert task.screenshots == 601
    assert task.step_calls == 600
    assert runtime._battle_active is False


def test_mf2_battle_wait_hard_cap_1800_and_reentrancy(fake_runtime, monkeypatch):
    enable_only(monkeypatch, {'step'})
    # 画面持续变化使无进展计时不断重置，才能触达 1800s 硬上限
    task = OfflineBattleWait(fake_runtime, [HookSignal.BUSY], changing_frames=True)

    with pytest.raises(GameStuckError, match='Battle wait timeout'):
        task.battle_wait_with_strategy(battle_wait_plan=step_plan())
    assert task.screenshots == 1801
    assert task.step_calls == 1800
    assert runtime._battle_active is False

    runtime._battle_active = True
    try:
        with pytest.raises(RuntimeError, match='not reentrant'):
            task.battle_wait_with_strategy(battle_wait_plan=step_plan())
    finally:
        runtime._battle_active = False


def test_mf2_battle_wait_restores_assets_on_exception(fake_runtime, monkeypatch):
    enable_only(monkeypatch, {'step'})
    task = OfflineBattleWait(
        fake_runtime, [RuntimeError('step failed')], mutate_names=True)
    saved = (task.C_REWARD_1.name, task.C_REWARD_2.name, task.C_REWARD_3.name)

    with pytest.raises(RuntimeError, match='step failed'):
        task.battle_wait_with_strategy(battle_wait_plan=step_plan())

    assert (task.C_REWARD_1.name, task.C_REWARD_2.name, task.C_REWARD_3.name) == saved
    assert runtime._battle_active is False


def test_mf2_battle_frame_progress_detects_changed_frames_only():
    task = object.__new__(GeneralBattle)
    task.device = SimpleNamespace(image=None)
    thumb, changed = task._battle_frame_progress(None)
    assert thumb is None and changed is False

    task.device.image = np.zeros((32, 32, 3), dtype=np.uint8)
    thumb, changed = task._battle_frame_progress(None)
    assert thumb.shape == (2, 2, 3) and changed is False

    _, changed = task._battle_frame_progress(thumb)
    assert changed is False

    # 参考帧阈值 8.0：帧间小抖动 +5（> 旧阈值 2.0 但 <= 8.0）不算进展
    task.device.image = np.full((32, 32, 3), 5, dtype=np.uint8)
    _, changed = task._battle_frame_progress(thumb)
    assert changed is False

    # 平均差恰好 8.0 不严格大于阈值 8.0，不算进展
    task.device.image = np.full((32, 32, 3), 8, dtype=np.uint8)
    _, changed = task._battle_frame_progress(thumb)
    assert changed is False

    # 与参考帧平均差 9.0（单像素 36）> 8.0 算进展
    changed_frame = np.zeros((32, 32, 3), dtype=np.uint8)
    changed_frame[0, 0] = 36
    task.device.image = changed_frame
    _, changed = task._battle_frame_progress(thumb)
    assert changed is True

    # 形状变化重建参考帧，不沿用旧缩略图也不算进展
    task.device.image = np.zeros((48, 32, 3), dtype=np.uint8)
    new_thumb, changed = task._battle_frame_progress(thumb)
    assert new_thumb.shape == (3, 2, 3) and changed is False


class OfflineGeneralBattle(GeneralBattle):
    def __init__(self, clock, *, changing_frames=False, click_at=(), reward_at=None):
        self.clock = clock
        self.changing_frames = changing_frames
        self.click_at = set(click_at)
        self.reward_at = reward_at
        self.iterations = 0
        self.reward_visible = False
        self.win_clicks = 0
        self.device = SimpleNamespace(
            image=np.zeros((32, 32, 3), dtype=np.uint8),
            stuck_record_add=lambda *args, **kwargs: None,
            click_record_clear=lambda *args, **kwargs: None,
        )

    def screenshot(self):
        self.iterations += 1
        self.clock.now += 1.0
        if self.changing_frames:
            value = (self.iterations * 3) % 256
            self.device.image = np.full((32, 32, 3), value, dtype=np.uint8)
        else:
            self.device.image = np.zeros((32, 32, 3), dtype=np.uint8)
        if self.reward_at is not None and self.iterations == self.reward_at:
            self.reward_visible = True
        elif self.iterations > (self.reward_at or 0):
            self.reward_visible = False
        return self.device.image

    def appear(self, target, threshold=None):
        return target is self.I_REWARD and self.reward_visible

    def appear_then_click(self, target, **kwargs):
        if target is self.I_WIN and self.iterations in self.click_at:
            self.win_clicks += 1
            return True
        return False


def test_mf2_general_battle_click_resets_progress(fake_runtime):
    task = OfflineGeneralBattle(fake_runtime, click_at={590}, reward_at=1100)

    assert task.battle_wait_v2(False) is True
    assert task.win_clicks == 1
    assert task.iterations == 1101


def test_mf2_general_battle_changed_frames_reset_progress(fake_runtime):
    task = OfflineGeneralBattle(fake_runtime, changing_frames=True, reward_at=700)

    assert task.battle_wait_v2(False) is True
    assert task.iterations == 701


def test_mf2_general_battle_no_progress_and_hard_cap(fake_runtime):
    static = OfflineGeneralBattle(fake_runtime)
    with pytest.raises(GameStuckError, match='Battle wait v2 timeout'):
        static.battle_wait_v2(False)
    assert static.iterations == 601

    fake_runtime.now = 1000.0
    changing = OfflineGeneralBattle(fake_runtime, changing_frames=True)
    with pytest.raises(GameStuckError, match='Battle wait v2 timeout'):
        changing.battle_wait_v2(False)
    assert changing.iterations == 1801
