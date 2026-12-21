import io
import logging
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from rich.console import Console
from rich.logging import RichHandler

import module.logger as logger_module
from module.device.method.minitouch import Minitouch
from script import Script
from tasks.Component.SwitchAccount.login_account import LoginAccount
from tasks.GameUi.default_pages import page_login
from tasks.Restart.assets import RestartAssets
from tasks.WantedQuests.script_task import ScriptTask as WantedQuestsTask


class WaitUntilTests(unittest.TestCase):
    def make_script(self):
        config = SimpleNamespace(
            start_watching=Mock(), update_scheduler=Mock(), should_reload=Mock(return_value=False),
            pending_task=[], waiting_task=[],
            script=SimpleNamespace(anti_ban=None),
        )
        return SimpleNamespace(
            config=config,
            instance_guard=None,
            anti_ban_guard=SimpleNamespace(wake_time=Mock(return_value=None)),
        )

    def test_due_task_interrupts_wait_without_mtime_change(self):
        script = self.make_script()
        script.config.update_scheduler.side_effect = lambda: script.config.pending_task.append(
            SimpleNamespace(next_run=datetime.now() - timedelta(seconds=1))
        )
        with patch('script.time.sleep', side_effect=[None, AssertionError('due task did not interrupt')]):
            self.assertFalse(Script.wait_until(script, datetime.now() + timedelta(hours=1)))
        script.config.update_scheduler.assert_called_once_with()

    def test_normal_deadline_still_returns_true(self):
        script = self.make_script()
        self.assertTrue(Script.wait_until(script, datetime.now() - timedelta(seconds=2)))
        script.config.update_scheduler.assert_not_called()

    def test_scheduler_errors_are_not_silently_ignored(self):
        script = self.make_script()
        script.config.update_scheduler.side_effect = ValueError('invalid schedule')
        with patch('script.time.sleep', side_effect=[None, AssertionError('due task did not interrupt')]):
            with self.assertRaisesRegex(ValueError, 'invalid schedule'):
                Script.wait_until(script, datetime.now() + timedelta(hours=1))

    def test_pending_task_respects_antiban_wake_time(self):
        script = self.make_script()
        clock = {'mono': 1000.0, 'current': datetime(2026, 1, 1, 12, 0, 0)}
        wake = clock['current'] + timedelta(minutes=30)

        class _FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock['current']

        def wait(seconds):
            clock['mono'] += seconds
            clock['current'] += timedelta(seconds=seconds)
            return False

        script._stop_event = SimpleNamespace(is_set=Mock(return_value=False), wait=wait)
        script.anti_ban_guard = SimpleNamespace(wake_time=Mock(return_value=wake))
        script.config.update_scheduler.side_effect = lambda: script.config.pending_task.append(
            SimpleNamespace(next_run=clock['current'] - timedelta(seconds=1))
        )

        with patch('script.datetime', _FakeDatetime), \
                patch('script.time', SimpleNamespace(monotonic=lambda: clock['mono'])):
            self.assertTrue(Script.wait_until(script, clock['current'] + timedelta(seconds=10)))

        self.assertEqual(script.config.update_scheduler.call_count, 3)
        script.anti_ban_guard.wake_time.assert_called_with(clock['current'], None)


class ConsoleFailureTests(unittest.TestCase):
    class BrokenStream:
        def write(self, _):
            raise OSError('stream closed')

        def flush(self):
            raise OSError('stream closed')

    def test_logging_handler_does_not_raise_when_stdout_and_stderr_fail(self):
        record = logging.LogRecord('test', logging.INFO, __file__, 1, 'test', (), None)
        with patch.object(logger_module.console_hdlr.console, '_file', self.BrokenStream(), create=True), \
                patch.object(sys, 'stderr', self.BrokenStream()):
            logger_module.console_hdlr.handle(record)

    def test_rich_print_warns_once_without_interrupting_business_code(self):
        handler = RichHandler(console=Console(file=io.StringIO()))
        with patch.object(logger_module.logger, 'handlers', [handler]), \
                patch.object(logger_module.logger, 'warning') as warning, \
                patch.object(logger_module.logger, 'console_error', False, create=True), \
                patch.object(handler.console, 'print', side_effect=OSError('closed')):
            logger_module.print('first')
            logger_module.print('second')
            self.assertTrue(logger_module.logger.console_error)
        self.assertEqual(warning.call_count, 1)


class MinitouchPressureTests(unittest.TestCase):
    def test_pressure_range_is_valid_for_small_and_normal_limits(self):
        for top in (1, 19, 20, 100):
            with self.subTest(top=top):
                pressure = Minitouch._humanized_pressure(SimpleNamespace(max_pressure=top))
                self.assertGreaterEqual(pressure, max(1, top // 2))
                self.assertLessEqual(pressure, top)


class LoginAssetTests(unittest.TestCase):
    def test_current_login_page_and_update_controls_use_shared_assets(self):
        self.assertIs(page_login.recognizer.target, RestartAssets.I_LOGIN_16)
        for rule in (RestartAssets.I_LOGIN_16, RestartAssets.I_UPDATE_BACKGROUND,
                     RestartAssets.I_UPDATE_LATER):
            self.assertTrue(Path(rule.file).is_file(), rule.file)
        from tasks.Component.SwitchAccount.assets import SwitchAccountAssets
        self.assertFalse(hasattr(SwitchAccountAssets, 'I_CHECK_LOGIN_FORM'))

    def test_switch_account_accepts_the_current_login_badge(self):
        class StopAfterGate(Exception):
            pass

        account = SimpleNamespace(character='character', svr='server', account='account')
        calls = 0

        def screenshot():
            nonlocal calls
            calls += 1
            if calls > 1:
                raise StopAfterGate

        task = SimpleNamespace(
            screenshot=screenshot,
            appear=lambda rule, **kwargs: rule is RestartAssets.I_LOGIN_16,
            O_SA_ACCOUNT_ACCOUNT_SELECTED=SimpleNamespace(keyword=''),
            O_SA_LOGIN_FORM_USER_CENTER_ACCOUNT=SimpleNamespace(keyword=''),
        )
        with self.assertRaises(StopAfterGate):
            LoginAccount.login(task, account)


class MysteryWantedQuestTests(unittest.TestCase):
    @staticmethod
    def result(text):
        return SimpleNamespace(
            ocr_text=text,
            box=np.array([[10, 20], [60, 20], [10, 50]]),
        )

    def find(self, texts):
        results = [self.result(text) for text in texts]
        ocr = SimpleNamespace(
            detect_and_ocr=Mock(return_value=results), roi=(0, 0, 0, 0), area=None,
        )
        return WantedQuestsTask.find_wq(SimpleNamespace(O_WQ_TEXT_ALL=ocr), None)

    def test_mystery_only_quests_finish_without_execution(self):
        self.assertEqual(self.find(['悬赏封印', '？？', '0/3'])[:3], (-2, -2, -2))

    def test_normal_quest_is_still_returned_when_mystery_is_also_present(self):
        result = self.find(['悬赏封印', '？', '0/3', '悬赏封印', '1/4', '跳跳妹妹'])
        self.assertEqual(result[:3], (1, 1, 4))
        self.assertNotEqual(result[3], [0, 0, 0, 0])

    def test_completed_only_behavior_is_preserved(self):
        self.assertEqual(self.find(['悬赏封印', '3/3'])[:3], (-2, -2, -2))
