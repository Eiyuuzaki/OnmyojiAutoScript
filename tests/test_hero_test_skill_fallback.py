"""Exercise HeroTest selection loops without a Config, Device or running game."""

import itertools
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from module.atom.click import RuleClick
from module.base.timer import Timer
from tasks.HeroTest.config import SkillMode
from tasks.HeroTest.script_task import ScriptTask


class ScriptedHeroTest(ScriptTask):
    def __init__(self, *, mode=SkillMode.PVE, panel_visible=True, close_on_frame=None):
        # Skip BaseTask.__init__, which requires a real Config and Device.
        self.conf = SimpleNamespace(herotest=SimpleNamespace(skill_mode=mode))
        self.panel_visible = panel_visible
        self.close_on_frame = close_on_frame
        self.frames = 0
        self.visible_skills = []
        self.attempted_skills = []
        self.events = []

    def screenshot(self):
        self.frames += 1
        if self.frames > 3:
            raise AssertionError('Skill selection kept retrying after the timeout')
        if self.frames == self.close_on_frame:
            self.panel_visible = False

    def wait_until_appear(self, button, **kwargs):
        return self.appear(button)

    def appear(self, button, **kwargs):
        return button is self.I_BCMJ_SKILL_ADD_CONFIRM and self.panel_visible

    def appear_then_click(self, button, **kwargs):
        if button is self.I_BCMJ_SKILL_ADD_CONFIRM:
            if not self.panel_visible:
                return False
            self.events.append(('confirm', button))
            self.panel_visible = False
            return True
        self.attempted_skills.append(button)
        if any(button is skill for skill in self.visible_skills):
            self.events.append(('preferred', button))
            return True
        return False

    def click(self, button, **kwargs):
        self.events.append(('fallback', button))
        return True

    def ui_click_until_disappear(self, button, **kwargs):
        self.appear_then_click(button)


class HeroTestSkillFallbackTests(unittest.TestCase):
    def setUp(self):
        timer_patch = patch('tasks.HeroTest.script_task.Timer')
        timer = timer_patch.start()
        self.addCleanup(timer_patch.stop)
        # Allow one normal recognition attempt, then keep reporting a timeout.
        self.expired = timer.return_value.start.return_value.reached_and_reset

    def run_selection(self, task, method):
        self.expired.side_effect = itertools.chain([False], itertools.repeat(True))
        return getattr(task, method)()

    def assert_fallback_then_confirm(self, task, method):
        self.assertTrue(self.run_selection(task, method))
        self.assertEqual([event for event, _ in task.events], ['fallback', 'confirm'])
        self.assertIsInstance(task.events[0][1], RuleClick)
        self.assertEqual(task.frames, 2)

    def test_hero1_unrecognized_skills_fall_back_then_confirm(self):
        self.assert_fallback_then_confirm(ScriptedHeroTest(), 'hero1_skill_wait')

    def test_hero2_unrecognized_skills_fall_back_then_confirm(self):
        self.assert_fallback_then_confirm(ScriptedHeroTest(), 'hero2_skill_wait')

    def test_empty_hero2_pvp_priority_list_does_not_retry_forever(self):
        task = ScriptedHeroTest(mode=SkillMode.PVP)
        # 生产代码对空技能表直接走随机兜底，不进入 10s 重试循环：
        # 不截图重试（frames=0），仍须先点随机 buff 再确认关闭面板。
        self.assertTrue(task.hero2_skill_wait())
        self.assertEqual([event for event, _ in task.events], ['fallback', 'confirm'])
        self.assertIsInstance(task.events[0][1], RuleClick)
        self.assertEqual(task.frames, 0)

    def test_hero1_recognized_skills_keep_their_priority(self):
        task = ScriptedHeroTest()
        task.visible_skills = [task.I_BCMJ_SKILL_ADD2, task.I_BCMJ_BLESS]
        self.assertTrue(self.run_selection(task, 'hero1_skill_wait'))
        self.assertEqual([event for event, _ in task.events], ['preferred', 'confirm'])
        self.assertIs(task.events[0][1], task.I_BCMJ_SKILL_ADD2)
        self.assertEqual(len(task.attempted_skills), 2)
        self.assertEqual(task.frames, 1)

    def test_hero2_recognized_skills_keep_their_priority(self):
        task = ScriptedHeroTest()
        task.visible_skills = [task.I_HERO2_SKILL2, task.I_HERO2_SKILL3]
        self.assertTrue(self.run_selection(task, 'hero2_skill_wait'))
        self.assertEqual([event for event, _ in task.events], ['preferred', 'confirm'])
        self.assertIs(task.events[0][1], task.I_HERO2_SKILL2)
        self.assertEqual(len(task.attempted_skills), 2)
        self.assertEqual(task.frames, 1)

    def test_no_panel_does_not_click(self):
        for method in ('hero1_skill_wait', 'hero2_skill_wait'):
            with self.subTest(method=method):
                task = ScriptedHeroTest(panel_visible=False)
                self.assertFalse(self.run_selection(task, method))
                self.assertEqual(task.events, [])
                self.assertEqual(task.frames, 0)

    def test_panel_closed_at_timeout_does_not_click_randomly(self):
        for method in ('hero1_skill_wait', 'hero2_skill_wait'):
            with self.subTest(method=method):
                task = ScriptedHeroTest(close_on_frame=2)
                self.run_selection(task, method)
                self.assertEqual(task.events, [])
                self.assertEqual(task.frames, 2)


class TimerContractTests(unittest.TestCase):
    """Real Timer semantics under a controlled clock.

    The skill-fallback tests above replace Timer wholesale, so they can
    only verify pre-scripted timeout branches. These pin the real
    start/reached/reached_and_reset contract (including the count
    confirmation semantics) without real waiting.
    """

    def setUp(self):
        self.now = [1000.0]
        fake_time = SimpleNamespace(
            time=lambda: self.now[0],
            sleep=lambda seconds: self.now.__setitem__(0, self.now[0] + seconds),
        )
        patcher = patch('module.base.timer.time', fake_time)
        patcher.start()
        self.addCleanup(patcher.stop)

    def advance(self, seconds):
        self.now[0] += seconds

    def test_reached_only_after_limit(self):
        timer = Timer(10).start()
        self.assertFalse(timer.reached())
        self.advance(9)
        self.assertFalse(timer.reached())
        self.advance(2)
        self.assertTrue(timer.reached())

    def test_start_is_idempotent_and_reset_restarts(self):
        timer = Timer(10).start()
        self.advance(5)
        timer.start()  # already started: must not restart the clock
        self.advance(6)
        self.assertTrue(timer.reached())
        timer.reset()
        self.assertFalse(timer.reached())
        self.advance(11)
        self.assertTrue(timer.reached())

    def test_reached_and_reset(self):
        timer = Timer(10).start()
        self.assertFalse(timer.reached_and_reset())
        self.advance(11)
        self.assertTrue(timer.reached_and_reset())
        self.assertFalse(timer.reached())

    def test_count_requires_confirmations_after_expiry(self):
        timer = Timer(10, count=2).start()
        self.advance(11)
        self.assertFalse(timer.reached())
        self.assertFalse(timer.reached())
        self.assertTrue(timer.reached())


if __name__ == '__main__':
    unittest.main()
