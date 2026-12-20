"""Offline contract tests for PR #1 S-13 TaskEnd success and S-28 antiban wake."""

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import script as script_mod
from module.exception import TaskEnd

ROOT = Path(__file__).resolve().parents[1]


def test_s13_task_end_success_semantics_and_script_return(monkeypatch):
    assert TaskEnd().success is True
    assert TaskEnd(success=False).success is False
    assert TaskEnd('failed', success=False).success is False

    monkeypatch.chdir(ROOT)

    for behavior, expected in (
        (lambda: (_ for _ in ()).throw(TaskEnd(success=False)), False),
        (lambda: (_ for _ in ()).throw(TaskEnd()), True),
        (lambda: None, True),
    ):
        script = object.__new__(script_mod.Script)
        script.config = SimpleNamespace()
        script.device = SimpleNamespace(screenshot=lambda: None)
        script._try_acquire_queue_token = lambda: True
        script.instance_guard = None

        class FakeTask:
            def __init__(self, config, device):
                pass

            def run(self):
                return behavior()

        monkeypatch.setattr(
            script_mod, 'load_module',
            lambda name, path, _cls=FakeTask: SimpleNamespace(ScriptTask=_cls),
        )
        assert script.run('HeroTest') is expected


def test_s28_get_next_task_does_not_write_back_antiban_wake():
    task = SimpleNamespace(command='HeroTest', next_run=datetime.now() + timedelta(minutes=5))
    original_next_run = task.next_run
    antiban_wake = original_next_run + timedelta(minutes=10)

    script = object.__new__(script_mod.Script)
    script._stop_event = SimpleNamespace(is_set=lambda: False)
    script.config = SimpleNamespace(
        get_next=lambda: task,
        script=SimpleNamespace(anti_ban=object()),
    )
    script.state_queue = None
    script.anti_ban_guard = SimpleNamespace(wake_time=lambda now, cfg: antiban_wake)
    script._try_acquire_queue_token = lambda: True
    seen = []

    class StopWait(Exception):
        pass

    def handle_wait(next_run):
        seen.append(next_run)
        raise StopWait()

    script._handle_wait_during_idle = handle_wait

    with pytest.raises(StopWait):
        script.get_next_task()

    assert task.next_run == original_next_run
    assert seen == [antiban_wake]

    # 任务本身已到期时直接返回任务名，同样不回写 next_run
    due_task = SimpleNamespace(command='AreaBoss', next_run=datetime.now() - timedelta(minutes=1))
    due_original = due_task.next_run
    script.config.get_next = lambda: due_task
    script.anti_ban_guard = SimpleNamespace(wake_time=lambda now, cfg: due_original)
    script._handle_wait_during_idle = lambda next_run: pytest.fail('should return due task directly')

    assert script.get_next_task() == 'AreaBoss'
    assert due_task.next_run == due_original
