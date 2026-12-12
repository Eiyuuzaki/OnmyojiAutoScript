import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from module.config.config import Function
from module.config.config_model import ConfigModel
from module.config.scheduler import TaskScheduler
from tasks.GuildActivityMonitor.config import GuildActivityMonitor
from tasks.GuildActivityMonitor.script_task import ScriptTask


class GuildActivityScheduleTests(unittest.TestCase):
    def test_run_days_always_have_a_future_candidate(self):
        class Friday(datetime):
            @classmethod
            def now(cls):
                return cls(2026, 12, 11, 15, 0, 0)

        for days, active, expected in [('5', True, datetime(2026, 12, 18, 15)),
                                       ('5,6', True, datetime(2026, 12, 12, 15)),
                                       ('1', False, datetime(2026, 12, 14, 15))]:
            with self.subTest(days=days), patch('tasks.GuildActivityMonitor.script_task.datetime', Friday):
                monitor = GuildActivityMonitor()
                monitor.guild_activity_monitor_combat_time.run_days = days
                task = SimpleNamespace(
                    config=SimpleNamespace(guild_activity_monitor=monitor),
                    set_next_run=Mock(),
                )
                self.assertEqual(ScriptTask.check_run_days(task), active)
                self.assertEqual(task.set_next_run.call_args.kwargs['target'], expected)


class ConfigurationConsistencyTests(unittest.TestCase):
    def test_all_registered_tasks_survive_the_default_filter(self):
        model = ConfigModel()
        registered = []
        for name in ConfigModel.model_fields:
            task = getattr(model, name, None)
            if getattr(task, 'scheduler', None) is not None:
                registered.append(Function(name, task.model_dump()))
        kept = TaskScheduler.filter.apply(registered)
        self.assertEqual([task.command for task in registered if task not in kept], [])
        self.assertIn('FindJade', [task.command for task in kept])
        self.assertIn('Chess', [task.command for task in kept])

    def test_exploration_default_thresholds_are_numeric(self):
        from tasks.Exploration.config import ExplorationConfig, Scrolls

        exploration = ExplorationConfig()
        scrolls = Scrolls()
        self.assertIs(type(exploration.minions_cnt), int)
        self.assertIs(type(scrolls.scrolls_threshold), int)
        self.assertFalse(0 >= exploration.minions_cnt)
        self.assertTrue(19 < scrolls.scrolls_threshold)
        self.assertIs(type(exploration.model_dump()['minions_cnt']), int)
        self.assertIs(type(scrolls.model_dump()['scrolls_threshold']), int)

    def test_reset_updates_enabled_tasks_and_saves_once(self):
        model = ConfigModel()
        old = datetime(2026, 12, 12, 8, 0, 0)
        target = datetime(2026, 12, 20, 9, 0, 0)
        model.find_jade.scheduler.enable = True
        model.find_jade.scheduler.next_run = old
        model.orochi.scheduler.enable = False
        model.orochi.scheduler.next_run = old
        model.restart.tasks_config_reset.reset_task_datetime = target
        with patch.object(ConfigModel, 'write_json') as saved:
            result = model.script_set_arg(
                'Restart', 'tasks_config_reset', 'reset_task_datetime_enable', True,
            )
        self.assertTrue(result)
        self.assertEqual(saved.call_count, 1)
        self.assertEqual(model.find_jade.scheduler.next_run, target)
        self.assertEqual(model.orochi.scheduler.next_run, old)
        self.assertTrue(model.restart.tasks_config_reset.reset_task_datetime_enable)
        payload = saved.call_args.args[1]
        self.assertEqual(payload['find_jade']['scheduler']['next_run'], target.strftime('%Y-%m-%d %H:%M:%S'))
        self.assertEqual(payload['orochi']['scheduler']['next_run'], old.strftime('%Y-%m-%d %H:%M:%S'))

    def test_reset_persists_and_reloads_from_an_isolated_config(self):
        target = datetime(2026, 12, 20, 9, 0, 0)
        with TemporaryDirectory() as directory:
            with patch.object(Path, 'cwd', return_value=Path(directory)):
                initial = ConfigModel()
                ConfigModel.write_json('reset-test', initial.model_dump())
                model = ConfigModel('reset-test')
                model.find_jade.scheduler.enable = True
                model.orochi.scheduler.enable = False
                model.restart.tasks_config_reset.reset_task_datetime = target
                self.assertTrue(model.script_set_arg(
                    'Restart', 'tasks_config_reset', 'reset_task_datetime_enable', True,
                ))
                saved = ConfigModel.read_json('reset-test')
                restored = ConfigModel('reset-test')
        self.assertEqual(saved['find_jade']['scheduler']['next_run'], '2026-12-20 09:00:00')
        self.assertEqual(saved['orochi']['scheduler']['next_run'], '2023-01-01 00:00:00')
        self.assertEqual(restored.find_jade.scheduler.next_run, target)
        self.assertTrue(restored.restart.tasks_config_reset.reset_task_datetime_enable)
