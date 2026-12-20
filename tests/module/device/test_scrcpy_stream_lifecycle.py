"""Offline contract tests for PR #1 S-26 scrcpy stream thread death recovery."""

import threading
from types import SimpleNamespace

import numpy as np
import pytest

import module.device.method.scrcpy.scrcpy as scrcpy_mod
from module.device.method.scrcpy.core import ScrcpyCore
from module.device.method.scrcpy.scrcpy import Scrcpy


def test_s26_stream_loop_clears_alive_only_for_registered_thread():
    core = object.__new__(ScrcpyCore)
    core._scrcpy_alive = True
    core._scrcpy_stream_loop_thread = threading.current_thread()

    def boom():
        raise RuntimeError('decode died')

    core._scrcpy_stream_loop_impl = boom
    with pytest.raises(RuntimeError, match='decode died'):
        core._scrcpy_stream_loop()
    assert core._scrcpy_alive is False

    # 旧线程被替换后延迟退出，不得覆盖新一轮已置 True 的 alive 标志
    core2 = object.__new__(ScrcpyCore)
    core2._scrcpy_alive = True
    core2._scrcpy_stream_loop_thread = object()
    core2._scrcpy_stream_loop_impl = lambda: None
    core2._scrcpy_stream_loop()
    assert core2._scrcpy_alive is True


def test_s26_screenshot_scrcpy_restarts_dead_thread_once_and_returns_frame(monkeypatch):
    fake_time = SimpleNamespace(
        time=lambda: 100.0,
        monotonic=lambda: 0.5,
        sleep=lambda seconds: None,
    )
    monkeypatch.setattr(scrcpy_mod, 'time', fake_time)

    task = object.__new__(Scrcpy)
    task._scrcpy_alive = True
    task._scrcpy_control_socket_lock = threading.RLock()
    task._scrcpy_resolution_check = lambda: None
    task._scrcpy_stream_loop_thread = SimpleNamespace(is_alive=lambda: False)
    task._scrcpy_last_frame = None
    task._scrcpy_last_frame_time = 0.0
    frame = np.arange(2 * 2 * 3, dtype=np.uint8).reshape(2, 2, 3)
    ensured = []

    def ensure_running():
        ensured.append(True)
        # 首次进入前的 ensure_running 未修复旧线程（alive 标志陈旧），
        # 循环内检测到线程死亡后第二次调用才恢复新线程与新帧
        if len(ensured) >= 2:
            task._scrcpy_stream_loop_thread = SimpleNamespace(is_alive=lambda: True)
            task._scrcpy_last_frame = frame
            task._scrcpy_last_frame_time = 200.0

    task.scrcpy_ensure_running = ensure_running

    screenshot = task.screenshot_scrcpy()

    assert ensured == [True, True]
    assert np.array_equal(screenshot, frame)
    assert task._scrcpy_alive is False
