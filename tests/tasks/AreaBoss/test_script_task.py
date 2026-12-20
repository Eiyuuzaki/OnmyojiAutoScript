import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from module.exception import TaskEnd
from tasks.AreaBoss.config_boss import AreaBossFloor
from tasks.AreaBoss.script_task import ScriptTask
from tasks.Component.GeneralBattle.battle_wait import battle_wait_options


class AreaBossScriptTaskTest(unittest.TestCase):
    def make_task(self):
        task = object.__new__(ScriptTask)
        task.config = SimpleNamespace(
            area_boss=SimpleNamespace(
                boss=SimpleNamespace(
                    boss_reward=False,
                    reward_floor=AreaBossFloor.DEFAULT,
                    use_collect=False,
                ),
                general_battle=SimpleNamespace(
                    lock_team_enable=True,
                    model_copy=Mock(return_value=SimpleNamespace(lock_team_enable=False)),
                ),
                switch_soul=SimpleNamespace(enable=False, enable_switch_by_name=False),
            )
        )
        return task

    def prepare_boss_fight(self, task, fight_result=True):
        task.open_boss_detail = Mock(return_value=True)
        task.ui_click_until_disappear = Mock()
        task.wait_until_appear = Mock()
        task.start_fight = Mock(return_value=fight_result)
        task.is_group_ranked = Mock(return_value=False)

    def test_fox_battle_uses_fire_and_filter_for_settlement(self):
        task = self.make_task()
        task.screenshot = Mock()
        task.appear_then_click = Mock(return_value=False)
        task.appear = Mock(return_value=False)
        completion = SimpleNamespace(check_imgs=None)
        task.loadout_from_config = Mock(return_value=({}, {'completion': completion}))
        task.loadout_show = Mock()
        previous_options = battle_wait_options.options
        observed = []

        def battle_wait():
            observed.append(battle_wait_options.options['completion'].check_imgs)
            return True

        task.battle_wait = battle_wait

        self.assertTrue(task.start_fight())
        self.assertEqual(observed, [[task.I_FIRE, task.I_FILTER]])
        self.assertIs(battle_wait_options.options, previous_options)

    def test_boss_name_rereads_ocr_and_normalizes_whitespace(self):
        task = self.make_task()
        task.device = SimpleNamespace(image=object())
        task.screenshot = Mock()
        task.O_AB_BOSS_NAME = SimpleNamespace(
            detect_and_ocr=Mock(side_effect=[[], [SimpleNamespace(ocr_text=' 妖 狐 ')]])
        )

        self.assertEqual(task.read_boss_name(), '妖狐')
        self.assertEqual(task.screenshot.call_count, 1)

    def test_reward_duplicate_is_skipped_without_starting_battle(self):
        task = self.make_task()
        self.prepare_boss_fight(task)
        task.read_boss_name = Mock(return_value='妖狐')
        defeated = {'妖狐'}

        result = task.boss_fight(task.I_BATTLE_1, fileter_open=False, defeated=defeated)

        self.assertFalse(result)
        task.start_fight.assert_not_called()
        task.ui_click_until_disappear.assert_called_once()

    def test_same_name_is_not_repeated_when_rank_state_changes(self):
        task = self.make_task()
        self.prepare_boss_fight(task)
        task.read_boss_name = Mock(return_value='妖狐')
        task.is_group_ranked = Mock(side_effect=[False, True])
        defeated = set()

        first = task.boss_fight(task.I_BATTLE_1, fileter_open=False, defeated=defeated)
        second = task.boss_fight(task.I_BATTLE_2, fileter_open=False, defeated=defeated)

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(defeated, {'妖狐'})
        self.assertEqual(task.start_fight.call_count, 1)
        task.is_group_ranked.assert_not_called()

    def test_non_reward_target_is_fought_even_when_already_ranked(self):
        task = self.make_task()
        self.prepare_boss_fight(task)
        task.is_group_ranked = Mock(return_value=True)

        result = task.boss_fight(task.I_BATTLE_1, fileter_open=False, defeated=None)

        self.assertTrue(result)
        task.start_fight.assert_called_once_with()
        task.is_group_ranked.assert_not_called()

    def test_failed_battle_is_not_added_to_defeated_names(self):
        task = self.make_task()
        self.prepare_boss_fight(task, fight_result=False)
        task.read_boss_name = Mock(return_value='妖狐')
        defeated = set()

        result = task.boss_fight(task.I_BATTLE_1, fileter_open=False, defeated=defeated)

        self.assertFalse(result)
        self.assertEqual(defeated, set())

    def test_run_sets_success_from_actual_completed_count(self):
        for outcomes, expected_success in [
            ([False, True, True], True),
            ([False, False, True], False),
        ]:
            with self.subTest(outcomes=outcomes):
                task = self.make_task()
                task.config.area_boss.boss.boss_reward = True
                task.goto_page = Mock()
                task.fight_reward_boss = Mock(return_value='妖狐')
                task.open_filter = Mock()
                task.switch_to_famous = Mock()
                task._get_dynamic_boss_count = Mock(return_value=3)
                task.boss_fight = Mock(side_effect=outcomes)
                task.go_back = Mock()
                task.set_next_run = Mock()

                with self.assertRaises(TaskEnd):
                    task.run()

                actual_count = 1 + sum(outcomes)
                self.assertEqual(task.boss_fight.call_count, len(outcomes))
                task.set_next_run.assert_called_once_with(
                    task='AreaBoss', success=actual_count == 3, finish=False
                )
                self.assertEqual(task.set_next_run.call_args.kwargs['success'], expected_success)

    def test_legacy_boss_entry_still_uses_run_general_battle(self):
        task = self.make_task()
        task.screenshot = Mock()
        task.appear = Mock(
            side_effect=lambda image, *args, **kwargs: image in (task.I_AB_FILTER_OPENED, task.I_BATTLE_1)
        )
        task.click = Mock()
        task.appear_then_click = Mock(return_value=False)
        task.ui_click = Mock()
        task.wait_until_appear = Mock()
        task.run_general_battle = Mock(return_value=True)
        task.start_fight = Mock()

        task.boss(task.I_BATTLE_1)

        task.run_general_battle.assert_called_once_with(task.config.area_boss.general_battle)
        task.start_fight.assert_not_called()


if __name__ == '__main__':
    unittest.main()
