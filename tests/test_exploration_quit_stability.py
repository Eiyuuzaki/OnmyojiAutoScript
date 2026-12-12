import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from tasks.Exploration.base import BaseExploration


class ExplorationQuitTests(unittest.TestCase):
    asset_names = (
        'I_UI_BACK_YELLOW', 'I_E_EXPLORATION_CLICK', 'I_CHECK_EXPLORATION',
        'I_E_SETTINGS_BUTTON', 'I_BATTLE_REWARD', 'I_E_EXIT_CONFIRM',
        'I_BACK_YOLLOW', 'I_E_AUTO_ROTATE_ON', 'I_E_AUTO_ROTATE_OFF',
        'I_EXPLORATION_TITLE', 'I_BACK_BLUE',
    )

    def setUp(self):
        assets = {name: name for name in self.asset_names}
        self.back = assets['I_BACK_YOLLOW']
        self.world = assets['I_CHECK_EXPLORATION']
        self.settings = assets['I_E_SETTINGS_BUTTON']

    def run_quit(self, frames):
        remaining_frames = list(frames)
        state = {'frame': set(), 'screenshots': 0, 'clicks': []}
        task = SimpleNamespace(
            **{name: name for name in self.asset_names},
            S_SWIPE_BACKGROUND_RIGHT=SimpleNamespace(name='swipe'),
            device=SimpleNamespace(click_record_remove=Mock()),
        )

        def screenshot():
            if not remaining_frames:
                raise AssertionError('quit_explore requested an unexpected screenshot')
            state['frame'] = set(remaining_frames.pop(0))
            state['screenshots'] += 1

        def appear(rule, **kwargs):
            return rule in state['frame']

        def click(rule, **kwargs):
            if rule not in state['frame']:
                return False
            state['clicks'].append(rule)
            return True

        task.screenshot = screenshot
        task.appear = appear
        task.appear_then_click = click
        task.click = click
        BaseExploration.quit_explore(task)
        return state

    def test_vanishing_back_button_is_not_clicked(self):
        state = self.run_quit([{self.back}, set(), {self.world}])
        self.assertNotIn(self.back, state['clicks'])

    def test_back_button_without_main_scene_flags_is_not_clicked(self):
        state = self.run_quit([{self.back}, {self.back}, {self.world}])
        self.assertNotIn(self.back, state['clicks'])

    def test_main_scene_flags_allow_back_click(self):
        for flag in ('I_E_SETTINGS_BUTTON', 'I_E_AUTO_ROTATE_ON', 'I_E_AUTO_ROTATE_OFF'):
            with self.subTest(flag=flag):
                state = self.run_quit([{self.back}, {self.back, flag}, {self.world}])
                self.assertEqual(state['clicks'], [self.back])

    def test_already_exited_scenes_finish_without_back_click(self):
        chapter_assets = {'I_UI_BACK_YELLOW', 'I_E_EXPLORATION_CLICK'}
        for frame in ({self.world}, chapter_assets):
            with self.subTest(frame=frame):
                state = self.run_quit([frame])
                self.assertEqual(state['screenshots'], 1)
                self.assertEqual(state['clicks'], [])


if __name__ == '__main__':
    unittest.main()
