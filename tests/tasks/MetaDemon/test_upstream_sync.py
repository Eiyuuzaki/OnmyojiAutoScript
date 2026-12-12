import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tasks.Component.GeneralBattle.battle_wait import BattleResult, HookSignal, PerTaskPreset
from tasks.MetaDemon.config import MetaDemonConfig
from tasks.MetaDemon.script_task import ScriptTask


class MetaDemonPolicyTests(unittest.TestCase):
    def test_shared_and_fatigue_options_default_on_and_can_be_disabled(self):
        config = MetaDemonConfig()
        self.assertTrue(config.auto_shared_boss)
        self.assertTrue(config.md_fatigue_summon_first)
        disabled = MetaDemonConfig(auto_shared_boss=False, md_fatigue_summon_first=False)
        self.assertFalse(disabled.auto_shared_boss)
        self.assertFalse(disabled.md_fatigue_summon_first)

    def test_own_boss_accepts_convene_or_public_but_not_empty_slot(self):
        empty, convene, public = object(), object(), object()
        for empty_seen, flags, expected in [
            (False, {convene}, True), (False, {public}, True),
            (True, {convene}, False), (False, set(), False),
        ]:
            with self.subTest(empty=empty_seen, public=public in flags):
                task = SimpleNamespace(
                    I_BOSS_EMPTY=empty, I_BOSS_CONVENE=convene, I_BOOS_PUBLIC=public,
                    appear=lambda rule, **kwargs: (rule is empty and empty_seen) or rule in flags,
                )
                self.assertEqual(ScriptTask._own_boss_available(task), expected)

    def test_fatigue_threshold_and_switch(self):
        for fatigue, expected in [(60, False), (61, True), (100, True), (101, False)]:
            with self.subTest(fatigue=fatigue):
                task = SimpleNamespace(
                    config=SimpleNamespace(meta_demon=SimpleNamespace(
                        meta_demon_config=SimpleNamespace(md_fatigue_summon_first=True))),
                    current_exhaustion=Mock(return_value=fatigue),
                    I_BOSS_EMPTY=object(), appear=Mock(return_value=True),
                )
                self.assertEqual(ScriptTask._should_summon_for_fatigue(task), expected)
        task = SimpleNamespace(
            config=SimpleNamespace(meta_demon=SimpleNamespace(
                meta_demon_config=SimpleNamespace(md_fatigue_summon_first=False))),
            current_exhaustion=Mock(), appear=Mock(),
        )
        self.assertFalse(ScriptTask._should_summon_for_fatigue(task))
        task.current_exhaustion.assert_not_called()


class MetaDemonBattleTests(unittest.TestCase):
    def make_battle_task(self):
        task = object.__new__(ScriptTask)
        task.ui_click = Mock()
        task.ui_click_until_disappear = Mock()
        task.loadout_from_config = Mock(return_value=(
            {'success': 'default', 'failure': 'default', 'idle': 'default'},
            {'completion': SimpleNamespace(check_imgs=[])},
        ))
        task.loadout_show = Mock()
        task.boss_mark_reset = Mock()
        task.battle_wait = Mock(return_value=True)
        return task

    def test_lock_and_preset_reset_only_for_recommended_team(self):
        for group, team, should_reset in [(2, 3, True), (None, None, False)]:
            with self.subTest(group=group):
                task = self.make_battle_task()
                context = SimpleNamespace(per_task=SimpleNamespace(count=2))
                with patch.object(PerTaskPreset, 'reset_preset_state') as reset, \
                        patch('tasks.MetaDemon.script_task.runtime.pub_ctx', context), \
                        patch('tasks.MetaDemon.script_task.battle_wait_strategy', side_effect=lambda **_: nullcontext()), \
                        patch('tasks.MetaDemon.script_task.battle_wait_options', side_effect=lambda **_: nullcontext()):
                    self.assertTrue(task.battle_boss(group, team))
                self.assertEqual(reset.call_count, int(should_reset))
                task.ui_click.assert_called_once_with(
                    task.I_TEAM_LOCK, task.I_TEAM_UNLOCK, interval=1.5, timeout=5,
                )
                strategies = task.loadout_from_config.return_value[0]
                self.assertEqual(strategies['success'], 'metademon')
                self.assertEqual(strategies['failure'], 'metademon')
                self.assertEqual(strategies['idle'], 'metademon')

    def test_success_hook_clicks_meta_demon_win_and_sets_success(self):
        task = object.__new__(ScriptTask)
        task.appear = Mock(side_effect=[True, True, False])
        task.screenshot = Mock()
        task.click = Mock()
        pub = SimpleNamespace(per_battle=SimpleNamespace(success=None))
        with patch('tasks.MetaDemon.script_task.runtime.hook_enabled_update', return_value=HookSignal.DONE) as update, \
                patch('tasks.MetaDemon.script_task.sleep'):
            result = ScriptTask._bw_success_metademon(task, pub, None)
        self.assertIs(result, HookSignal.DONE)
        self.assertIs(pub.per_battle.success, BattleResult.SUCCESS)
        task.click.assert_called_once_with(task.I_MD_WIN)
        update.assert_called_once()

    def test_failure_hook_sets_failure(self):
        task = object.__new__(ScriptTask)
        task.appear = Mock(return_value=True)
        task.ui_click_until_disappear = Mock()
        pub = SimpleNamespace(per_battle=SimpleNamespace(success=None))
        with patch('tasks.MetaDemon.script_task.runtime.hook_enabled_update', return_value=HookSignal.DONE):
            result = ScriptTask._bw_failure_metademon(task, pub, None)
        self.assertIs(result, HookSignal.DONE)
        self.assertIs(pub.per_battle.success, BattleResult.FAILURE)

    def test_idle_marks_boss_only_in_real_battle(self):
        task = object.__new__(ScriptTask)
        task.is_in_real_battle = Mock(return_value=True)
        task.boss_mark = Mock()
        self.assertIs(ScriptTask._bw_idle_metademon(task, None, None), HookSignal.CONTINUE)
        task.boss_mark.assert_called_once_with()


class MetaDemonAssetTests(unittest.TestCase):
    def test_public_boss_and_win_images_are_wired(self):
        for rule in (ScriptTask.I_BOOS_PUBLIC, ScriptTask.I_MD_WIN):
            self.assertTrue(Path(rule.file).is_file(), rule.file)
