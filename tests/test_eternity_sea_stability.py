import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from tasks.EternitySea.script_task import ScriptTask
from tasks.GameUi.page import page_soul_zones


class StopAfterPreparation(Exception):
    pass


class EternitySeaPreparationTests(unittest.TestCase):
    def run_until_battle_loop(self, method):
        task = SimpleNamespace(
            _task_config=SimpleNamespace(
                eternity_sea_config=SimpleNamespace(layer='三层'),
                general_battle_config=SimpleNamespace(lock_team_enable=True),
            ),
            goto_page=Mock(),
            _enter_eternity_sea=Mock(),
            check_layer=Mock(),
            check_lock=Mock(),
            screenshot=Mock(side_effect=StopAfterPreparation),
            device=SimpleNamespace(stuck_record_add=Mock()),
        )
        task._prepare_eternity_sea = lambda: ScriptTask._prepare_eternity_sea(task)

        with self.assertRaises(StopAfterPreparation):
            method(task)

        task.goto_page.assert_called_once_with(page_soul_zones)
        task._enter_eternity_sea.assert_called_once_with()
        task.check_layer.assert_called_once_with('三层')
        task.check_lock.assert_called_once_with(True)

    def test_leader_prepares_layer_and_locked_team(self):
        self.run_until_battle_loop(ScriptTask.run_leader)

    def test_member_prepares_layer_and_locked_team(self):
        self.run_until_battle_loop(ScriptTask.run_member)


if __name__ == '__main__':
    unittest.main()
