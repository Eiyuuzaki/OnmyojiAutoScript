from datetime import datetime, timedelta

from module.config.anti_ban import pending_due


def test_pending_due_without_wake():
    """无 antiban 推迟时，按任务原定时间判断是否到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    assert pending_due([now - timedelta(seconds=1)], None, now) is True
    assert pending_due([now + timedelta(seconds=1)], None, now) is False


def test_pending_due_future_wake_delays_overdue_task():
    """任务虽已过期，但未来的 antiban wake 应阻止提前唤醒。"""
    now = datetime(2024, 1, 1, 12, 0)
    assert pending_due([now - timedelta(seconds=1)], now + timedelta(seconds=1), now) is False


def test_pending_due_past_wake_and_overdue_task():
    """antiban wake 与任务原定时间都已过时，任务应到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    assert pending_due([now - timedelta(seconds=1)], now - timedelta(seconds=2), now) is True


def test_pending_due_wake_before_future_task():
    """wake 早于尚未到期的任务时间时，任务仍未到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    assert pending_due([now + timedelta(seconds=2)], now + timedelta(seconds=1), now) is False


def test_pending_due_wake_applies_to_all_tasks():
    """全局 wake 推迟所有任务；无 wake 时任一已过期任务到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    next_runs = [now - timedelta(seconds=1), now + timedelta(seconds=1)]
    assert pending_due(next_runs, now + timedelta(seconds=2), now) is False
    assert pending_due(next_runs, None, now) is True


def test_pending_due_empty_sequence():
    """没有 pending 任务时不应报告到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    assert pending_due([], None, now) is False


def test_pending_due_effective_time_equal_now():
    """effective 时间恰好等于 now 时应判定为到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    assert pending_due([now - timedelta(seconds=1)], now, now) is True


def test_pending_due_wake_equal_future_task():
    """wake 与未来任务时间相等时，任务仍未到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    next_run = now + timedelta(seconds=1)
    assert pending_due([next_run], next_run, now) is False


def test_pending_due_wake_equal_past_task():
    """wake 与过去任务时间相等时，任务应到期。"""
    now = datetime(2024, 1, 1, 12, 0)
    next_run = now - timedelta(seconds=1)
    assert pending_due([next_run], next_run, now) is True
