import inspect
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tasks.Component.GeneralBattle.assets import GeneralBattleAssets
from tasks.Component.GeneralBattle.battle import Battle
from tasks.Component.GeneralBattle.battle_wait import (
    BattleResult,
    BattleWait,
    BattleWaitPlan,
    HookSignal,
    OptionGreenDefault,
    OptionPrepareDefault,
    OptionSuccessDefault,
    PerBattleGreen,
    PerBattlePrepare,
    PerBattleSuccess,
    PerTaskPreset,
    PrivateContext,
    PublicContext,
    runtime,
)
from tasks.Component.GeneralBattle.general_battle import GeneralBattle


def original_hook(name):
    descriptor = inspect.getattr_static(BattleWait, name)
    return getattr(descriptor, 'func', descriptor)


class DeviceProbe:
    def __init__(self):
        self.stuck_records = []
        self.click_clear_count = 0
        self.clicks = []

    def stuck_record_add(self, name):
        self.stuck_records.append(name)

    def click_record_clear(self):
        self.click_clear_count += 1

    def click(self, x, y, control_name=None):
        self.clicks.append((x, y, control_name))


class StrategyProbe(BattleWait):
    def __init__(self):
        self.device = DeviceProbe()
        self.in_real_battle = False

    def screenshot(self):
        pass

    def appear_then_click(self, *args, **kwargs):
        return False

    def appear(self, *args, **kwargs):
        return False

    def is_in_real_battle(self, is_screenshot=True):
        return self.in_real_battle


class OverflowProbe(StrategyProbe):
    def __init__(self):
        super().__init__()
        self.reward_pending = True
        self.overflow_pending = True
        self.clicked = []

    def appear(self, image, *args, **kwargs):
        if image is self.I_OVER_GHOST and self.overflow_pending:
            self.overflow_pending = False
            return True
        if image is self.I_REWARD and self.reward_pending:
            self.reward_pending = False
            return True
        return False

    def click(self, target, *args, **kwargs):
        self.clicked.append(target)
        return True


class LegacyOverflowProbe(GeneralBattle):
    def __init__(self):
        self.device = DeviceProbe()
        self.reward_pending = True
        self.overflow_pending = True
        self.clicked = []

    def screenshot(self):
        pass

    def appear_then_click(self, *args, **kwargs):
        return False

    def appear(self, image, *args, **kwargs):
        if image is self.I_OVER_GHOST and self.overflow_pending:
            self.overflow_pending = False
            return True
        if image is self.I_REWARD and self.reward_pending:
            self.reward_pending = False
            return True
        return False

    def wait_until_appear(self, *args, **kwargs):
        return True

    def click(self, target, *args, **kwargs):
        self.clicked.append(target)
        return True


class GeneralBattleUpstreamSyncTest(unittest.TestCase):
    def setUp(self):
        runtime.task_owner = None
        runtime.pub_ctx = None
        runtime.pri_ctx = {}

    def tearDown(self):
        runtime.task_owner = None
        runtime.pub_ctx = None
        runtime.pri_ctx = {}

    def test_success_handles_overflow_without_leaving_reward_loop(self):
        probe = OverflowProbe()
        pub = PublicContext()
        runtime.pub_ctx = pub
        pri = PrivateContext(
            per_battle=PerBattleSuccess(click_stage_1=object(), click_stage_2=object()),
            options=OptionSuccessDefault(),
        )

        result = original_hook('_bw_success_default')(probe, pub=pub, pri=pri)

        self.assertEqual(result, HookSignal.CONTINUE)
        self.assertEqual(probe.clicked, [probe.I_OVER_GHOST])
        self.assertEqual(pub.per_battle.success, BattleResult.SUCCESS)
        self.assertIn('completion', pub.per_battle.hook_enabled)
        self.assertNotIn('success', pub.per_battle.hook_enabled)

    def test_legacy_battle_wait_clicks_overflow_before_finishing(self):
        probe = LegacyOverflowProbe()

        self.assertTrue(probe.battle_wait(random_click_swipt_enable=False))
        self.assertEqual(probe.clicked, [probe.I_OVER_GHOST])

    def test_long_battle_timer_refreshes_only_on_real_progress(self):
        probe = StrategyProbe()
        pub = PublicContext()
        runtime.pub_ctx = pub

        original_hook('_bw_setup_default')(probe, pub=pub, pri=PrivateContext())
        self.assertEqual(probe.device.stuck_records, ['BATTLE_STATUS_S'])
        self.assertEqual(probe.device.click_clear_count, 1)

        prepare = PerBattlePrepare()
        waiting_pri = PrivateContext(per_battle=prepare, options=OptionPrepareDefault(lock_team=False))
        original_hook('_bw_prepare_default')(probe, pub=pub, pri=waiting_pri)
        self.assertEqual(probe.device.click_clear_count, 1)

        waiting_pri.options = OptionPrepareDefault(lock_team=True)
        original_hook('_bw_prepare_default')(probe, pub=pub, pri=waiting_pri)
        self.assertTrue(prepare.done)
        self.assertEqual(probe.device.stuck_records, ['BATTLE_STATUS_S', 'BATTLE_STATUS_S'])
        self.assertEqual(probe.device.click_clear_count, 2)

        original_hook('_bw_prepare_default')(probe, pub=pub, pri=waiting_pri)
        self.assertEqual(probe.device.click_clear_count, 2)

        green_pri = PrivateContext(per_battle=PerBattleGreen(), options=OptionGreenDefault(green_enable=True))
        with patch('tasks.Component.GeneralBattle.battle_wait.time.sleep', return_value=None):
            original_hook('_bw_green_default')(probe, pub=pub, pri=green_pri)
        self.assertEqual(probe.device.click_clear_count, 3)

        green_pri.per_battle = PerBattleGreen(done=True)
        with patch('tasks.Component.GeneralBattle.battle_wait.time.sleep', return_value=None):
            original_hook('_bw_green_default')(probe, pub=pub, pri=green_pri)
        self.assertEqual(probe.device.click_clear_count, 3)

    def test_activity_exclude_is_a_zero_argument_cached_property(self):
        descriptor = inspect.getattr_static(BattleWait, 'exclude_click_activity')
        function = getattr(descriptor, 'func', descriptor)
        self.assertEqual(list(inspect.signature(function).parameters), ['self'])

        probe = StrategyProbe()
        rule = probe.exclude_click_activity
        self.assertEqual(rule.strategy, 'rejection')
        self.assertEqual(rule.distribution, 'uniform')
        self.assertEqual(
            [click.name for click in rule.clicks],
            ['end_message_right_top', 'end_activity_reward'],
        )
        x, y = rule.coord_in_excluded(['C_END_ACTIVITY_REWARD'])
        left, top, width, height = probe.C_END_ACTIVITY_REWARD.roi_front
        self.assertTrue(left <= x <= left + width)
        self.assertTrue(top <= y <= top + height)

    def test_reset_preset_state_only_resets_preset_for_bound_owner(self):
        owner = object()
        other_owner = object()
        other_state = object()
        runtime.task_owner = other_owner
        runtime.pub_ctx = PublicContext()
        runtime.pri_ctx = {
            '_bw_preset_default': PrivateContext(per_task=PerTaskPreset(done=True)),
            '_bw_preset_custom': PrivateContext(per_task=PerTaskPreset(done=True)),
            '_bw_prepare_default': PrivateContext(per_task=other_state),
        }

        PerTaskPreset.reset_preset_state(owner)
        self.assertTrue(runtime.pri_ctx['_bw_preset_default'].per_task.done)

        runtime.task_owner = owner
        PerTaskPreset.reset_preset_state(owner)
        self.assertFalse(runtime.pri_ctx['_bw_preset_default'].per_task.done)
        self.assertFalse(runtime.pri_ctx['_bw_preset_custom'].per_task.done)
        self.assertIs(runtime.pri_ctx['_bw_prepare_default'].per_task, other_state)

    def test_default_strategy_and_local_exit_confirmation_are_preserved(self):
        plan = BattleWaitPlan()
        self.assertEqual(
            plan.sequence,
            'completion>interrupt>prepare>preset>green>red>echo>success>failure>idle',
        )
        self.assertTrue(callable(GeneralBattle.exit_battle))
        self.assertTrue(Path(GeneralBattleAssets.I_EXIT_ENSURE.file).is_file())

    def test_battle_loadout_interface_preserves_config_mapping(self):
        battle = object.__new__(Battle)
        config = SimpleNamespace(
            lock_team_enable=True,
            preset_enable=True,
            preset_group=2,
            preset_team=3,
            green_enable=False,
            random_click_swipt_enable=True,
        )

        strategies, options = battle.loadout_from_config(config)

        self.assertTrue(options['prepare'].lock_team)
        self.assertEqual(options['preset'].preset_group, 2)
        self.assertEqual(options['preset'].preset_team, 3)
        self.assertEqual(strategies['randomclick'], 'default')
        self.assertTrue(callable(battle.battle_wait))

    def test_overflow_click_source_and_exclusions_are_preserved(self):
        data = json.loads(Path('tasks/Component/GeneralBattle/gw/click.json').read_text(encoding='utf-8'))
        overflow = next(item for item in data if item['itemName'] == 'overflow_ghost')
        self.assertEqual(overflow['roiFront'], '456,381,160,82')
        self.assertIn('C_OVERFLOW_GHOST', OptionSuccessDefault().excludes_2)
        self.assertEqual(GeneralBattleAssets.C_OVERFLOW_GHOST.roi_front, (456, 381, 160, 82))

    def test_lock_and_unlock_assets_are_generated(self):
        source = Path('tasks/Component/GeneralBattle/lock/image.json')
        self.assertTrue(source.is_file())
        data = json.loads(source.read_text(encoding='utf-8'))
        self.assertEqual([item['itemName'] for item in data], ['team_lock', 'team_unlock'])
        for item in data:
            self.assertTrue((source.parent / item['imageName']).is_file())
        self.assertEqual(GeneralBattleAssets.I_TEAM_LOCK.roi_front, [1135, 379, 26, 31])
        self.assertEqual(GeneralBattleAssets.I_TEAM_UNLOCK.roi_front, [1136, 379, 25, 27])


if __name__ == '__main__':
    unittest.main()
