"""Exercise bounded island entry without a game or OCR service."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from module.exception import GameStuckError
from tasks.SixRealms.assets import SixRealmsAssets
from tasks.SixRealms.common import MoonSeaType
from tasks.SixRealms.moon_sea.map import MoonSeaMap
from tasks.SixRealms.moon_sea.moon_sea import MoonSea
from tasks.SixRealms.moon_sea.l103 import MoonSeaL103
from tasks.SixRealms.moon_sea.skills import MoonSeaSkills


class OfflineMoonSea(MoonSeaMap):
    def __init__(self, enter_after=None, cancel_visible=False):
        # Skip Config/Device initialization, retaining the production click method.
        self.device = SimpleNamespace(click=self.record_click)
        self.now = 100.0
        self.frames = 0
        self.interval_timer = {}
        self.events = []
        self.enter_after = enter_after
        self.cancel_visible = cancel_visible

    def record_click(self, x, y, control_name):
        self.events.append((self.now, control_name))

    def screenshot(self):
        self.now += 0.25
        self.frames += 1
        if self.frames > 80:
            raise AssertionError("Island entry exceeded its timeout")

    def in_main(self):
        return self.enter_after is None or len(self.events) < self.enter_after

    def appear(self, rule, **kwargs):
        if rule is self.I_BACK_EXIT:
            return not self.in_main()
        if rule is self.I_UI_CANCEL:
            return self.cancel_visible
        return False

    def appear_then_click(self, rule, **kwargs):
        if not self.appear(rule):
            return False
        self.click(rule)
        return True


class OfflineSkills(MoonSeaSkills):
    def __init__(self, insight_count=0):
        self.device = SimpleNamespace(image=None)
        self.cnt_skill101 = 1
        self.cnt_skill02 = insight_count
        self.clicked = []
        self.main = False

    def screenshot(self):
        pass

    def wait_until_stable(self, *args, **kwargs):
        pass

    def wait_animate_stable(self, *args, **kwargs):
        pass

    def in_main(self):
        return self.main

    def appear(self, rule, **kwargs):
        return rule in (self.I_SKILL105, self.I_SKILL_REFRESH, self.I_SELECT_3)

    def appear_then_click(self, rule, **kwargs):
        if rule not in (self.I_SELECT_0, self.I_SKILL_REFRESH):
            return False
        self.clicked.append(rule)
        self.main = True
        return True


class OfflineBoss(MoonSea):
    def __init__(self):
        self.device = SimpleNamespace(
            stuck_record_clear=lambda: None,
            stuck_record_add=lambda status: None,
        )
        self.giveup_visible = True
        self.clicked = []
        self.waits = []

    def screenshot(self):
        pass

    def appear(self, rule, **kwargs):
        if rule is self.I_BOSS_SHARE:
            return not self.giveup_visible
        return rule is self.I_BOSS_BATTLE_GIVEUP and self.giveup_visible

    def ui_click_until_disappear(self, rule, **kwargs):
        self.clicked.append(rule)
        if rule is self.I_BOSS_BATTLE_GIVEUP:
            self.giveup_visible = False

    def wait_until_appear(self, rule, wait_time):
        self.waits.append((rule, wait_time))
        return rule is self.I_BOSS_SHUTU2

    def ui_click(self, rule, stop):
        self.clicked.append(rule)


class IslandEntryTests(unittest.TestCase):
    def test_marker_map_covers_each_selectable_island(self):
        self.assertEqual(MoonSeaMap.island_markers, {
            MoonSeaType.island101: SixRealmsAssets.I_ISLAND_MARKER_101,
            MoonSeaType.island102: SixRealmsAssets.I_ISLAND_MARKER_102,
            MoonSeaType.island103: SixRealmsAssets.I_ISLAND_MARKER_103,
            MoonSeaType.island104: SixRealmsAssets.I_ISLAND_MARKER_104,
            MoonSeaType.island105: SixRealmsAssets.I_ISLAND_MARKER_105,
        })

    def enter_unknown(self, task):
        with patch("module.base.timer.time.time", side_effect=lambda: task.now):
            task.enter_island(MoonSeaType.island100, (0, 0, 0, 0))

    def test_entry_stops_without_clicking_when_already_inside(self):
        task = OfflineMoonSea(enter_after=0)
        self.enter_unknown(task)
        self.assertEqual(task.events, [])

    def test_known_island_tracks_height_without_switching_columns(self):
        task = OfflineMoonSea(enter_after=2)
        left = (288, 280, 20, 90)
        frames = [[(1040, 300, 20, 90), left],
                  [(288, 320, 20, 90), (1040, 340, 20, 90)]]
        with patch.object(task, "_marker_boxes", side_effect=frames), \
                patch.object(task, "click", wraps=task.click) as click, \
                patch("module.base.timer.time.time", side_effect=lambda: task.now):
            task.enter_island(MoonSeaType.island104, left)
        self.assertEqual([call.args[0].roi_front for call in click.call_args_list],
                         [(268, 340, 60, 60), (268, 380, 60, 60)])

    def test_decide_keeps_ocr_target_without_a_nearby_marker(self):
        task = OfflineMoonSea()
        roi = (288, 280, 22, 80)
        for target, marker, prefer_store in (
            (MoonSeaType.island104, MoonSeaType.island104, False),
            (MoonSeaType.island104, MoonSeaType.island103, False),
            (MoonSeaType.island101, MoonSeaType.island101, True),
        ):
            ocr = (target, 9, roi)
            boxes = {marker: [(1040, 300, 20, 90)]}
            with self.subTest(target=target, marker=marker, prefer_store=prefer_store), \
                    patch.object(task, "_read_map_ocr", return_value=ocr), \
                    patch.object(task, "_marker_boxes", side_effect=lambda kind: boxes.get(kind, [])):
                self.assertEqual(task.decide(prefer_store=prefer_store), ocr)

    def test_disappearing_marker_times_out_without_clicking_adjacent_island(self):
        task = OfflineMoonSea()
        adjacent = (290, 330, 20, 90)
        with patch.object(task, "_marker_boxes", return_value=[adjacent]), \
                patch.object(task, "_read_map_ocr", return_value=(MoonSeaType.island104, 9, adjacent)), \
                patch("module.base.timer.time.time", side_effect=lambda: task.now):
            with self.assertRaisesRegex(GameStuckError, "Enter island104 timeout"):
                task.enter_island(MoonSeaType.island104, (1040, 310, 20, 90))
        self.assertEqual(task.events, [])

    def test_entry_cycles_in_order_with_one_shared_interval(self):
        task = OfflineMoonSea(enter_after=8)
        self.enter_unknown(task)
        self.assertEqual(
            [name for _, name in task.events],
            [f"island_enter_{number}" for number in (1, 2, 3, 4, 5, 6, 1, 2)],
        )
        for earlier, later in zip(task.events, task.events[1:]):
            self.assertGreaterEqual(later[0] - earlier[0], 1)

    def test_unrecognized_page_times_out_instead_of_clicking_forever(self):
        task = OfflineMoonSea()
        with self.assertRaisesRegex(GameStuckError, "Enter unknown island timeout"):
            self.enter_unknown(task)
        self.assertGreater(task.now, 115)
        self.assertLessEqual(task.now, 115.25)
        self.assertLessEqual(len(task.events), 15)

    def test_cancel_popup_obeys_interval_and_does_not_reset_timeout(self):
        task = OfflineMoonSea(cancel_visible=True)
        with self.assertRaises(GameStuckError):
            self.enter_unknown(task)
        self.assertTrue(task.events)
        self.assertTrue(all(name == task.I_UI_CANCEL.name for _, name in task.events))
        self.assertLessEqual(task.now, 115.25)
        for earlier, later in zip(task.events, task.events[1:]):
            self.assertGreaterEqual(later[0] - earlier[0], 1)


class FollowUpPortTests(unittest.TestCase):
    def test_normal_island_does_not_trigger_store_fallback(self):
        task = OfflineMoonSea()
        battle = (700, 300, 20, 90)
        store = (1100, 300, 20, 90)
        boxes = {MoonSeaType.island101: [store], MoonSeaType.island104: [battle]}
        with patch.object(task, "_read_map_ocr",
                          return_value=(MoonSeaType.island100, 8, (0, 0, 0, 0))), \
                patch.object(task, "_marker_boxes", side_effect=lambda kind: boxes.get(kind, [])), \
                patch.object(task, "appear", side_effect=lambda rule, **kwargs: rule is task.I_M_STORE):
            self.assertEqual(task.decide(), (MoonSeaType.island104, 8, battle))

    def test_store_fallback_when_it_is_the_only_candidate(self):
        task = OfflineMoonSea()
        store = (649, 359, 20, 90)
        with patch.object(task, "_read_map_ocr",
                          return_value=(MoonSeaType.island100, 11, (0, 0, 0, 0))), \
                patch.object(task, "_marker_boxes",
                             side_effect=lambda kind: [store] if kind == MoonSeaType.island101 else []), \
                patch.object(task, "appear", side_effect=lambda rule, **kwargs: rule is task.I_M_STORE):
            self.assertEqual(task.decide(), (MoonSeaType.island101, 11, store))

    def test_mismatched_ocr_rereads_are_bounded(self):
        task = OfflineMoonSea()
        stale = (100, 300, 20, 90)
        fresh = (900, 300, 20, 90)
        with patch.object(task, "_read_map_ocr",
                          return_value=(MoonSeaType.island104, 9, stale)) as read, \
                patch.object(task, "_marker_boxes",
                             side_effect=lambda kind: [fresh] if kind == MoonSeaType.island104 else []):
            self.assertEqual(task.decide(), (MoonSeaType.island104, 9, stale))
        self.assertEqual(read.call_count, 3)
        self.assertEqual(task.frames, 3)

    def test_l103_box_exit_accepts_boss_map(self):
        task = MoonSeaL103.__new__(MoonSeaL103)
        with patch.object(task, "wait_until_appear"), \
                patch.object(task, "screenshot"), \
                patch.object(task, "appear",
                             side_effect=lambda rule, **kwargs: rule in (task.I_L103_EXIT, task.I_BOSS_FIRE)), \
                patch.object(task, "battle_l103") as battle:
            task.run_103()
        battle.assert_not_called()

    def test_boss_failure_clicks_giveup_and_uses_shutu2(self):
        task = OfflineBoss()
        self.assertTrue(task.boss_battle())
        self.assertEqual(task.clicked, [
            task.I_BOSS_FIRE,
            task.I_BOSS_BATTLE_GIVEUP,
            task.I_BOSS_SHUTU2,
        ])
        self.assertEqual(task.waits, [(task.I_BOSS_SHUTU, 6), (task.I_BOSS_SHUTU2, 6)])
        self.assertEqual(task.I_BOSS_BATTLE_GIVEUP.roi_front, [664, 409, 175, 59])
        self.assertEqual(task.I_BOSS_BATTLE_GIVEUP.roi_back, (649, 391, 219, 100))

    def test_first_insight_is_clicked_without_refresh_ocr_and_counted(self):
        task = OfflineSkills()
        with patch.object(task.O_COIN_NUM, "ocr",
                          side_effect=AssertionError("First insight must not require refresh OCR")):
            task.select_skill(refresh=True)
        self.assertEqual(task.clicked, [task.I_SELECT_0])
        self.assertEqual(task.cnt_skill02, 1)

    def test_repeat_insight_refreshes_when_possible(self):
        for can_refresh, expected, selected in (
            (True, 3, None),
            (False, 0, MoonSeaSkills.I_SKILL105),
        ):
            with self.subTest(can_refresh=can_refresh):
                task = OfflineSkills(insight_count=1)
                with patch.object(task, "_can_refresh_skill", return_value=can_refresh):
                    self.assertEqual(task._select_skill(), expected)
                self.assertIs(task._selected_skill, selected)

    def test_insight_count_resets_at_each_run(self):
        task = MoonSea.__new__(MoonSea)
        task.cnt_skill101 = 5
        task.cnt_skill02 = 3
        with patch.object(task, "_start", side_effect=RuntimeError("stop after reset")):
            with self.assertRaisesRegex(RuntimeError, "stop after reset"):
                task.one()
        self.assertEqual(task.cnt_skill101, 1)
        self.assertEqual(task.cnt_skill02, 0)


if __name__ == "__main__":
    unittest.main()
