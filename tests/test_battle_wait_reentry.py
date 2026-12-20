from types import SimpleNamespace

import numpy as np
import pytest

from tasks.Component.GeneralBattle.battle_wait import BattleWait, battle_wait_strategy, runtime
from tasks.Component.GeneralBattle.general_battle import GeneralBattle


@pytest.fixture(autouse=True)
def reset_battle_active():
    runtime.release_battle()
    try:
        yield
    finally:
        runtime.release_battle()


def test_runtime_battle_active_semantics():
    runtime.acquire_battle()
    with pytest.raises(RuntimeError):
        runtime.assert_battle_not_active()
    with pytest.raises(RuntimeError):
        runtime.acquire_battle()
    runtime.release_battle()
    runtime.release_battle()
    runtime.acquire_battle()
    runtime.release_battle()


def test_battle_frame_progress():
    battle = object.__new__(BattleWait)
    first = np.zeros((32, 32, 3), dtype=np.uint8)
    battle.device = SimpleNamespace(image=first)

    thumb, changed = battle._battle_frame_progress(None)
    assert not changed

    battle.device.image = first.copy()
    same_thumb, changed = battle._battle_frame_progress(thumb)
    assert not changed

    changed_image = first.copy()
    changed_image[:] = 255
    battle.device.image = changed_image
    new_thumb, changed = battle._battle_frame_progress(same_thumb)
    assert changed

    battle.device.image = None
    none_thumb, changed = battle._battle_frame_progress(new_thumb)
    assert none_thumb is new_thumb
    assert not changed

    battle.device.image = np.zeros((48, 32, 3), dtype=np.uint8)
    shape_thumb, changed = battle._battle_frame_progress(new_thumb)
    assert shape_thumb.shape != new_thumb.shape
    assert not changed


def test_nested_call_rejected_without_side_effects():
    runtime.acquire_battle()
    runtime._ensure_pub_default()
    task_owner = runtime.task_owner
    per_battle = runtime.pub_ctx.per_battle

    @battle_wait_strategy()
    def dummy():
        return "ok"

    try:
        with pytest.raises(RuntimeError):
            dummy(owner=object())
        assert runtime.task_owner is task_owner
        assert runtime.pub_ctx.per_battle is per_battle
        assert runtime._battle_active is True
    finally:
        runtime.release_battle()


def test_general_battle_frame_progress_contract():
    battle = object.__new__(GeneralBattle)
    first = np.zeros((32, 32, 3), dtype=np.uint8)
    battle.device = SimpleNamespace(image=first)

    thumb, changed = battle._battle_frame_progress(None)
    assert not changed

    battle.device.image = first.copy()
    same_thumb, changed = battle._battle_frame_progress(thumb)
    assert not changed

    changed_image = first.copy()
    changed_image[:] = 255
    battle.device.image = changed_image
    new_thumb, changed = battle._battle_frame_progress(same_thumb)
    assert changed

    battle.device.image = None
    none_thumb, changed = battle._battle_frame_progress(new_thumb)
    assert none_thumb is new_thumb
    assert not changed
