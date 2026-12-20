# MF-K 回归测试：参考帧进展判定（帧间粒子抖动不算进展）。
# 纯函数测试，只写不跑——待 Rin/NAS 在 OAS 运行环境执行。
from types import SimpleNamespace

import numpy as np

from tasks.Component.GeneralBattle.battle_wait import (
    BattleWait,
    _frame_progress_decision,
)


def test_frame_progress_decision_none_reference():
    thumb = np.zeros((2, 2), dtype=np.int16)
    changed, new_ref = _frame_progress_decision(None, thumb)
    assert changed is False
    assert new_ref is thumb


def test_frame_progress_decision_reference_frame_table():
    ref = np.zeros((2, 2), dtype=np.int16)

    thumb = np.full((2, 2), 5, dtype=np.int16)
    changed, new_ref = _frame_progress_decision(ref, thumb)
    assert changed is False
    assert new_ref is ref

    # 边界：平均差恰好 8.0 不算进展
    thumb = np.full((2, 2), 8, dtype=np.int16)
    changed, new_ref = _frame_progress_decision(ref, thumb)
    assert changed is False
    assert new_ref is ref

    thumb = np.full((2, 2), 20, dtype=np.int16)
    changed, new_ref = _frame_progress_decision(ref, thumb)
    assert changed is True
    assert new_ref is thumb

    # 平均差 9.0（单像素 36）算进展
    thumb = np.array([[0, 0], [0, 36]], dtype=np.int16)
    changed, new_ref = _frame_progress_decision(ref, thumb)
    assert changed is True
    assert new_ref is thumb


def test_frame_progress_decision_shape_mismatch_rebuilds_reference():
    ref = np.zeros((2, 2), dtype=np.int16)
    thumb = np.zeros((3, 2), dtype=np.int16)
    changed, new_ref = _frame_progress_decision(ref, thumb)
    assert changed is False
    assert new_ref is thumb


def test_frame_progress_decision_particle_frames_do_not_progress():
    # 结算粒子：帧间差 5 > 旧阈值 2.0，但与参考帧差 <= 8，不得算进展
    ref = np.zeros((2, 2), dtype=np.int16)
    frame_a = np.full((2, 2), 5, dtype=np.int16)
    frame_b = np.zeros((2, 2), dtype=np.int16)

    changed_a, _ = _frame_progress_decision(ref, frame_a)
    changed_b, _ = _frame_progress_decision(ref, frame_b)

    assert changed_a is False
    assert changed_b is False


def test_frame_progress_decision_slow_drift():
    ref = np.zeros((2, 2), dtype=np.int16)
    frame_3 = np.full((2, 2), 3, dtype=np.int16)
    frame_6 = np.full((2, 2), 6, dtype=np.int16)
    frame_9 = np.full((2, 2), 9, dtype=np.int16)

    changed, new_ref = _frame_progress_decision(ref, frame_3)
    assert changed is False
    assert new_ref is ref
    changed, new_ref = _frame_progress_decision(ref, frame_6)
    assert changed is False
    assert new_ref is ref
    changed, new_ref = _frame_progress_decision(ref, frame_9)
    assert changed is True
    assert new_ref is frame_9
    changed, new_ref = _frame_progress_decision(frame_9, frame_9.copy())
    assert changed is False
    assert new_ref is frame_9


def test_battle_wait_frame_progress_reference_semantics():
    battle = object.__new__(BattleWait)
    first = np.zeros((32, 32, 3), dtype=np.uint8)
    battle.device = SimpleNamespace(image=first)

    thumb, changed = battle._battle_frame_progress(None)
    assert not changed

    # 粒子抖动：+5 后回零，旧帧间逻辑会判进展，参考帧逻辑不得判进展
    battle.device.image = np.full((32, 32, 3), 5, dtype=np.uint8)
    thumb, changed = battle._battle_frame_progress(thumb)
    assert not changed

    battle.device.image = first.copy()
    thumb, changed = battle._battle_frame_progress(thumb)
    assert not changed

    image = np.full((32, 32, 3), 20, dtype=np.uint8)
    battle.device.image = image
    thumb, changed = battle._battle_frame_progress(thumb)
    assert changed

    battle.device.image = image.copy()
    thumb, changed = battle._battle_frame_progress(thumb)
    assert not changed

    battle.device.image = None
    none_thumb, changed = battle._battle_frame_progress(thumb)
    assert none_thumb is thumb
    assert not changed
