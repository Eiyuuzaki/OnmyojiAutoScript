import unittest
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from module.exception import TaskEnd
from tasks.Dokan.dokan_scene import DokanScene
from tasks.Dokan.script_task import ScriptTask


class DokanRunTests(unittest.TestCase):
    def run_finding(self, now, find_results, try_start_dokan=True):
        dokan_config = SimpleNamespace(
            dokan_attack_priority=0,
            monday_to_thursday=False,
            try_start_dokan=try_start_dokan,
            find_dokan_score=4.6,
        )
        config = SimpleNamespace(
            dokan=SimpleNamespace(
                dokan_config=dokan_config,
                attack_count_config=SimpleNamespace(init_attack_count=Mock()),
            ),
            save=Mock(),
        )
        finding = (True, DokanScene.RYOU_DOKAN_SCENE_FINDING_DOKAN)
        task = SimpleNamespace(
            config=config,
            screenshot=Mock(),
            get_current_scene=Mock(side_effect=[finding] * (len(find_results) + 1)),
            update_remain_attack_count=Mock(return_value=1),
            creat_dokan=Mock(),
            find_dokan=Mock(side_effect=find_results),
            wait_until_appear=Mock(),
            I_RYOU_DOKAN_CENTER_TOP=object(),
            goto_main=Mock(),
            next_run=Mock(),
        )
        with patch('tasks.Dokan.script_task.datetime') as mocked_datetime:
            mocked_datetime.now.return_value = now
            with self.assertRaises(TaskEnd):
                ScriptTask.run(task)
        return task

    def test_non_monday_tries_to_create_when_enabled(self):
        task = self.run_finding(datetime(2026, 12, 8), [False])
        task.creat_dokan.assert_called_once_with()
        task.find_dokan.assert_called_once_with(4.6)

    def test_repeated_finding_does_not_repeat_create(self):
        task = self.run_finding(datetime(2026, 12, 7), [True, False])
        task.creat_dokan.assert_called_once_with()
        self.assertEqual(task.find_dokan.call_count, 2)

    def test_disabled_create_keeps_existing_exit_flow(self):
        task = self.run_finding(
            datetime(2026, 12, 8), [False], try_start_dokan=False,
        )
        task.creat_dokan.assert_not_called()
        task.find_dokan.assert_not_called()
        task.goto_main.assert_called_once_with()
        task.next_run.assert_called_once_with(skip_today=False, is_dokan_activated=False)


class DokanNextRunTests(unittest.TestCase):
    def test_first_master_failure_interval_disables_server_update(self):
        now = datetime(2026, 12, 8, 20, 0)
        interval = timedelta(minutes=3)
        task = SimpleNamespace(
            config=SimpleNamespace(
                dokan=SimpleNamespace(
                    scheduler=SimpleNamespace(
                        server_update=time(19, 0), failure_interval=interval,
                    ),
                    attack_count_config=SimpleNamespace(
                        remain_attack_count=1, daily_attack_count=2,
                    ),
                ),
            ),
            set_next_run=Mock(),
        )
        with patch('tasks.Dokan.script_task.datetime') as mocked_datetime:
            mocked_datetime.now.return_value = now
            mocked_datetime.combine.side_effect = datetime.combine
            ScriptTask.next_run(task, is_dokan_activated=True)
        task.set_next_run.assert_called_once_with(
            task='Dokan', target=now + interval, server=False,
        )


if __name__ == '__main__':
    unittest.main()
