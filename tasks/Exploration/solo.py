# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from time import sleep
from copy import deepcopy
from cached_property import cached_property

from module.logger import logger
from module.base.timer import Timer

from tasks.Component.GeneralInvite.config_invite import InviteConfig, InviteNumber, FindMode
from tasks.Exploration.base import BaseExploration, UpType, Scene
from tasks.Exploration.config import AutoRotate, UserStatus


class SoloExploration(BaseExploration):
    INVITE_FLAG_OFF = (157, 109, 83)
    INVITE_FLAG_ON = (227, 193, 153)
    INVITE_TIMEOUT = 20
    FRIEND_LEAVE_TIMEOUT = 3
    SEARCH_SWIPE_INTERVAL = 1.5
    MAX_SWIPE_COUNT = 2
    explore_init = False
    swipe_cnt: int = 0
    search_fail_timer: Timer = None

    @cached_property
    def _invite_config(self) -> InviteConfig:
        return InviteConfig(
            invite_number=InviteNumber.ONE,
            friend_1=self._config.invite_config.friend_1,
            friend_2='',
            find_mode=self._config.invite_config.find_mode,
            wait_time=self._config.invite_config.wait_time,
            default_invite=False
        )

    def _handle_treasure_box(self) -> bool:
        if self.appear(self.I_TREASURE_BOX_CLICK):
            logger.info('Treasure box appear, get it.')
            self.ui_click_until_disappear(self.I_TREASURE_BOX_CLICK)
            return True
        return False

    def _check_mate_leave(self, friend_leave_timer: Timer) -> bool:

        if self.appear(self.I_TEAM_EMOJI) or self.appear(self.I_TEAM_EMOJI_FIGHT):
            # 再次出现则重新计时，进入对局标志消失
            if friend_leave_timer.started():
                logger.warning('Team emoji appear again, clear friend_leave_timer')
                friend_leave_timer.clear()
            return False

        logger.warning('Team emoji not appear')
        if not friend_leave_timer.started():
            logger.warning('Mate leave, start timer')
            friend_leave_timer.start()
            return False
        if not friend_leave_timer.reached():
            return False

        logger.warning('Mate leave timer reached')
        logger.warning('Exit team')
        self.quit_explore()
        return True

    def _reset_search_state(self, reset_swipe_cnt: bool = False) -> None:
        if reset_swipe_cnt:
            if self.swipe_cnt > 0:
                logger.info(f"Exploration search reset (cleared count: {self.swipe_cnt})")
            self.swipe_cnt = 0
        self.search_fail_timer.clear()

    def _search_next_area(self) -> None:
        if not self.search_fail_timer.started():
            self.search_fail_timer.start()
            return
        if not self.search_fail_timer.reached():
            return

        # 若选择特定 UP（如经验怪），达到最大滑屏次数（默认2次，覆盖前3屏高密度区）超时仍无目标直接早退重开；
        # 若选择“全部”，则不限次数滑动直到最右边界，以保证清完全图小怪并击杀 BOSS。
        is_specific_up = self._config.exploration_config.up_type != UpType.ALL
        if is_specific_up and self.swipe_cnt >= self.MAX_SWIPE_COUNT:
            logger.info(f"Max search swipe count ({self.MAX_SWIPE_COUNT}) reached for specific UP target. Quitting exploration early.")
            self._reset_search_state(reset_swipe_cnt=True)
            self.quit_explore()
            return

        before_image = self.device.image
        self.swipe(self.S_SWIPE_BACKGROUND_RIGHT)
        sleep(0.3)
        self.screenshot()
        unchanged = self.is_swipe_unchanged(before_image, self.device.image)
        if unchanged:
            sleep(0.3)
            self.screenshot()
            unchanged = self.is_swipe_unchanged(before_image, self.device.image)

        if (self.get_current_scene() != Scene.MAIN
                or self.appear(self.I_UI_CONFIRM)
                or self.appear(self.I_UI_CONFIRM_SAMLL)):
            self.search_fail_timer.reset()
            return

        # 若未产生位移，原地做快速二次复核保底
        if unchanged:
            sleep(0.3)
            before_retry = self.device.image
            self.swipe(self.S_SWIPE_BACKGROUND_RIGHT)
            sleep(0.3)
            self.screenshot()
            if self.is_swipe_unchanged(before_retry, self.device.image):
                logger.info("Reached rightmost boundary (confirmed twice). Quitting exploration.")
                self._reset_search_state(reset_swipe_cnt=True)
                self.quit_explore()
                return

        self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
        self.swipe_cnt += 1
        self.search_fail_timer.reset()

    def run_solo(self):
        logger.hr('solo')
        self.search_fail_timer = Timer(self.SEARCH_SWIPE_INTERVAL)
        last_scene = None

        while 1:
            self.screenshot()
            scene = self.get_current_scene()
            if scene != last_scene:
                logger.info(f'[run_solo] Current scene: {scene.name}')
                last_scene = scene
            #
            if scene == Scene.WORLD:
                self.explore_init = False
                self._reset_search_state(reset_swipe_cnt=True)
                self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                # 打开右边箭头
                if not self.wait_world_stable():
                    continue
                if self.check_exit():
                    break
                self.open_expect_level()
                continue
            #
            elif scene == Scene.ENTRANCE:
                self.explore_init = False
                self._reset_search_state(reset_swipe_cnt=True)
                self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                if self.check_exit():
                    break
                # 限时点击：连点 10 次会触发 GameTooManyClickError 并重启游戏，
                # 加 timeout 提前退出；失败则退回选关重进（章节界面偶发无响应）
                ok = self.ui_click(
                    self.I_E_EXPLORATION_CLICK,
                    stop=self.I_E_SETTINGS_BUTTON,
                    timeout=8)
                if not ok:
                    self.recover_exploration_entrance('solo')
                continue
            #
            elif scene == Scene.MAIN:
                if not self.explore_init:
                    if self._config.exploration_config.auto_rotate == AutoRotate.yes:
                        self.enter_settings_and_do_operations()
                    self.ui_click(self.I_E_AUTO_ROTATE_OFF, stop=self.I_E_AUTO_ROTATE_ON, timeout=5)
                    self.explore_init = True
                    self._reset_search_state(reset_swipe_cnt=True)
                    continue
                if self._handle_treasure_box():
                    self._reset_search_state()
                    continue
                if (self.appear_then_click(self.I_UI_CONFIRM, interval=1)
                        or self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=1)):
                    self._reset_search_state()
                    continue
                # 小纸人
                if self.appear(self.I_BATTLE_REWARD):
                    if self.ui_get_reward(self.I_BATTLE_REWARD):
                        self._reset_search_state()
                        continue
                # boss
                if self.appear(self.I_BOSS_BATTLE_BUTTON):
                    self._reset_search_state()
                    self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                    if self.fire(self.I_BOSS_BATTLE_BUTTON):
                        logger.info(f'Boss battle, minions cnt {self.minions_cnt}')
                    continue
                # 小怪
                fight_button = self.search_up_fight()
                if fight_button is not None:
                    self._reset_search_state()
                    self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                    if self.fire(fight_button):
                        logger.info(f'Fight, minions cnt {self.minions_cnt}')
                    continue
                # 向后拉,寻找怪
                self._search_next_area()
                continue
            #
            elif scene == Scene.BATTLE_PREPARE or scene == Scene.BATTLE_FIGHTING:
                self.check_take_over_battle(is_screenshot=False, config=self._config.general_battle_config)
            elif scene == Scene.UNKNOWN:
                self.handle_unknown_scene('solo')
                continue

    def run_leader(self):
        logger.hr('leader')
        self.search_fail_timer = Timer(self.SEARCH_SWIPE_INTERVAL)
        friend_leave_timer = Timer(self.FRIEND_LEAVE_TIMEOUT)

        while 1:
            self.screenshot()
            scene = self.get_current_scene()
            # 探索大世界
            if scene == Scene.WORLD:
                self.explore_init = False
                self._reset_search_state(reset_swipe_cnt=True)
                self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                # 打开右边箭头
                if not self.wait_world_stable():
                    continue
                if self.check_exit():
                    self.wait_until_stable(self.I_UI_CANCEL, timer=Timer(0.6, 2))
                    if self.appear(self.I_UI_CANCEL):
                        self.ui_click_until_disappear(self.I_UI_CANCEL)
                    break
                if self.appear(self.I_UI_CONFIRM):
                    self.ui_click_until_disappear(self.I_UI_CONFIRM)
                    # 可以加一下，清空第一次 explore_init
                    continue
                self.open_expect_level()
                # explore_init = False
                continue

            # 邀请好友, 非常有可能是后面邀请好友，然后直接跳到组队了
            elif scene == Scene.ENTRANCE:
                self.explore_init = False
                self._reset_search_state(reset_swipe_cnt=True)
                self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                while 1:
                    self.screenshot()
                    if self.is_in_room():
                        break
                    if self.appear_then_click(self.I_ENSURE_PRIVATE_FALSE, interval=0.5):
                        continue
                    if self.appear_then_click(self.I_ENSURE_PRIVATE_FALSE_2, interval=0.5):
                        continue
                    # 创建在组队前，组队蒙层后概率会被误识别
                    if self.appear_then_click(self.I_EXP_CREATE_ENSURE, interval=2):
                        continue
                    if self.appear_then_click(self.I_EXP_CREATE_TEAM, interval=1):
                        continue
            #
            elif scene == Scene.TEAM:
                self.explore_init = False
                self._reset_search_state(reset_swipe_cnt=True)
                self.wait_until_stable(self.I_ADD_2, timer=Timer(0.8, 1))
                if self.appear(self.I_FIRE, threshold=0.8) and not self.appear(self.I_ADD_2):
                    self.ui_click_until_disappear(self.I_FIRE, interval=1)
                    continue
                if self.appear(self.I_ADD_2) and self.run_invite(config=self._invite_config, is_first=True):
                    continue
                else:
                    logger.warning('Invite failed, quit')
                    while 1:
                        self.screenshot()
                        if self.appear(self.I_CHECK_EXPLORATION):
                            break
                        if self.appear_then_click(self.I_UI_CONFIRM, interval=0.5):
                            continue
                        if self.appear_then_click(self.I_UI_BACK_RED, interval=0.7):
                            continue
                        if self.appear_then_click(self.I_UI_BACK_YELLOW, interval=1):
                            continue
                    break
            ##
            elif scene == Scene.MAIN:
                if not self.explore_init:
                    if self._config.exploration_config.auto_rotate == AutoRotate.yes:
                        self.enter_settings_and_do_operations()
                    self.ui_click(self.I_E_AUTO_ROTATE_OFF, stop=self.I_E_AUTO_ROTATE_ON)
                    self.explore_init = True
                    self._reset_search_state(reset_swipe_cnt=True)
                    continue
                if self._handle_treasure_box():
                    self._reset_search_state()
                    continue
                if (self.appear_then_click(self.I_UI_CONFIRM, interval=1)
                        or self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=1)):
                    self._reset_search_state()
                    continue
                # 小纸人
                if self.appear(self.I_BATTLE_REWARD):
                    if self.ui_get_reward(self.I_BATTLE_REWARD):
                        self._reset_search_state()
                        continue
                # 中途有人跑路
                if self._check_mate_leave(friend_leave_timer):
                    self._reset_search_state()
                    continue
                # boss
                if self.appear(self.I_BOSS_BATTLE_BUTTON):
                    self._reset_search_state()
                    self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                    if self.fire(self.I_BOSS_BATTLE_BUTTON):
                        logger.info(f'Boss battle, minions cnt {self.minions_cnt}')
                    continue
                # 小怪
                fight_button = self.search_up_fight()
                if fight_button is not None:
                    self._reset_search_state()
                    self.device.click_record_remove(self.S_SWIPE_BACKGROUND_RIGHT.name)
                    if self.fire(fight_button):
                        logger.info(f'Fight, minions cnt {self.minions_cnt}')
                    continue
                # 向后拉,寻找怪
                self._search_next_area()
                continue
            #
            elif scene == Scene.BATTLE_PREPARE or scene == Scene.BATTLE_FIGHTING:
                self.check_take_over_battle(is_screenshot=False, config=self._config.general_battle_config)
            elif scene == Scene.UNKNOWN:
                self.handle_unknown_scene('leader')
                continue

    def run_member(self):
        logger.hr('member')
        # 必须显式启动，否则 started() 恒假、50 秒等待退出永不触发
        wait_timer = Timer(50).start()
        friend_leave_timer = Timer(self.FRIEND_LEAVE_TIMEOUT)

        last_scene = None
        while 1:
            self.screenshot()
            scene = self.get_current_scene()
            if scene != last_scene:
                logger.info(f'[run_member] Current scene: {scene.name}')
                last_scene = scene
            #
            if scene == Scene.WORLD:
                # 打开右边箭头
                if not self.wait_world_stable():
                    continue
                if self.check_exit():
                    break
                if self.check_then_accept():
                    # 接受邀请后清掉计时器
                    wait_timer.clear()
                    continue
                if wait_timer.started() and wait_timer.reached():
                    logger.warning('Wait timer reached')
                    break

                continue
            #
            elif scene == Scene.ENTRANCE:
                self.ui_click(self.I_UI_BACK_YELLOW,stop=self.I_CHECK_EXPLORATION)
            #
            elif scene == Scene.TEAM:
                continue
            #
            elif scene == Scene.MAIN:
                if not self.explore_init:
                    if self._config.exploration_config.auto_rotate == AutoRotate.yes:
                        self.enter_settings_and_do_operations()
                    self.ui_click(self.I_E_AUTO_ROTATE_OFF, stop=self.I_E_AUTO_ROTATE_ON)
                    self.explore_init = True
                    continue
                if self._handle_treasure_box():
                    continue
                # 小纸人
                if self.appear(self.I_BATTLE_REWARD):
                    if self.ui_get_reward(self.I_BATTLE_REWARD):
                        continue
                #
                if self._check_mate_leave(friend_leave_timer):
                    wait_timer.reset()
                    continue
            #
            elif scene == Scene.BATTLE_PREPARE or scene == Scene.BATTLE_FIGHTING:
                logger.info('[run_member] Handling scene: BATTLE')
                self.check_take_over_battle(is_screenshot=False, config=self._config.general_battle_config)
            elif scene == Scene.UNKNOWN:
                self.handle_unknown_scene('member')
                continue

    def _poll_detect_select(self, name: str = None, timeout: float = 3) -> bool:
        # 好友列表加载完成即继续，不再固定等待两次
        timer = Timer(timeout).start()
        while not timer.reached():
            if self.detect_select(name):
                return True
            sleep(0.3)
        return self.detect_select(name)

    def invite_friend(self, name: str = None, find_mode: FindMode = FindMode.AUTO_FIND) -> bool:
        logger.info('Click add to invite friend')
        # 点击＋号
        while 1:
            self.screenshot()
            if self.appear(self.I_LOAD_FRIEND):
                break
            if self.appear(self.I_INVITE_ENSURE):
                break
            if self.appear_then_click(self.I_ADD_2, interval=1):
                continue
            if self.appear_then_click(self.I_ADD_5_4, interval=1):
                continue
            # 避免中途队友进来邀请死循环
            if not self.appear(self.I_ADD_2) or not self.appear(self.I_ADD_5_4):
                # 可能刚好点到人，点一下空地方
                self.device.click(x=370, y=480, control_name='exploration_invite_friend_prevent')
                return True

        # 四个分类槽位统一清洗，并保留原始 UI 位置：
        # 中间分类未识别时不能用压缩后的下标选标签按钮
        raw_lists = [(rule.ocr(self.device.image) or '').replace(' ', '').replace('、', '')
                     for rule in (self.O_F_LIST_1, self.O_F_LIST_2, self.O_F_LIST_3, self.O_F_LIST_4)]
        normalize = {'蔡友': '寮友', '路区': '跨区', '察友': '寮友', '区': '跨区'}
        friend_tabs = [(tab_index, normalize.get(text, text))
                       for tab_index, text in enumerate(raw_lists)
                       if text and text in self.friend_class]
        logger.info(f'Friend class: {[name for _, name in friend_tabs]}')

        # 76e2a874(#1509) 把 I_FLAG_2_ON 的 roi 改到了 tab 标签栏上方的空白区
        # (472,82,32,11) / (454,74,56,26)，导致第 2 个 tab 的选中态永远匹配不上，
        # while index == 1 死循环点满 10 次触发 GameTooManyClickError。
        # 这里深拷贝一份并还原成 439be142(#1443) 的 roi，不改动原资源。
        # https://github.com/runhey/OnmyojiAutoScript/issues/1844
        flag_2_on = deepcopy(self.I_FLAG_2_ON)
        flag_2_on.roi_front = [471, 128, 54, 18]
        flag_2_on.roi_back = (471, 128, 54, 18)

        def select_friend_tab(tab_index: int) -> None:
            # 切换到指定位置的分类标签，index 0 同样需要显式点击确认
            tab_rules = [
                (self.I_FLAG_1_ON, self.I_FLAG_1_OFF),
                (flag_2_on, self.I_FLAG_2_OFF),
                (self.I_FLAG_3_ON, self.I_FLAG_3_OFF),
                (self.I_FLAG_4_ON, self.I_FLAG_4_OFF),
            ]
            on_rule, off_rule = tab_rules[tab_index]
            while True:
                self.screenshot()
                if on_rule.match_mean_color(self.device.image, self.INVITE_FLAG_ON, 10):
                    break
                if self.click(off_rule, interval=1):
                    continue

        is_select: bool = False  # 是否选中了好友
        if find_mode == FindMode.RECENT_FRIEND:
            logger.info('Find recent friend')
            # 获取’最近‘所在的原始标签位置（0 也是合法位置）
            recent_index = next((tab_index for tab_index, tab_name in friend_tabs
                                 if tab_name == '最近'), None)
            if recent_index is None:
                logger.warning('No recent friend')
                return False
            select_friend_tab(recent_index)

            logger.info(f'Now find friend in ”最近“')
            if not is_select:
                is_select = self._poll_detect_select(name)

        for tab_index, tab_name in friend_tabs:
            # 如果不是自动寻找，就跳过
            if find_mode != FindMode.AUTO_FIND:
                continue
            # 如果已经选中了好友，就不需要再选中了
            if is_select:
                continue
            # 首先切换到不同的好友列表
            select_friend_tab(tab_index)

            # 选中好友， 在这里游戏获取在线的好友并不是很快，根据不同的设备会有不同的时间，而且没有什么元素提供我们来判断
            # 所以这里就直接等待一段时间
            logger.info(f'Now find friend in {tab_name}')
            if not is_select:
                is_select = self._poll_detect_select(name)

        # 点击确定
        logger.info('Click invite ensure')
        if not self.appear(self.I_INVITE_ENSURE):
            logger.warning('No appear invite ensure while invite friend')
        while 1:
            self.screenshot()
            if not self.appear(self.I_INVITE_ENSURE):
                break
            if self.appear_then_click(self.I_INVITE_ENSURE):
                continue
        # 哪怕没有找到好友也有点击 确认 以退出好友列表
        if not is_select:
            logger.warning('No find friend')
            # 这个时候任务运行失败
            logger.info('Task failed')
            return False

        return True


class ScriptTask(SoloExploration):
    def run(self):
        logger.hr('exploration')
        random_click_cnt = 0
        while 1:
            self.screenshot()
            scene = self.get_current_scene()
            if random_click_cnt >= 2:
                break
            if scene == Scene.UNKNOWN:
                logger.warning('Unknown scene, random click')
                if self.click(self.C_SAFE_RANDOM, interval=1.5):
                    random_click_cnt += 1
                continue
            else:
                break

        if scene == Scene.UNKNOWN:
            self.pre_process()

        match self._config.exploration_config.user_status:
            case UserStatus.ALONE:
                self.run_solo()
            case UserStatus.LEADER:
                self.run_leader()
            case UserStatus.MEMBER:
                self.run_member()
            case _:
                self.run_solo()

        self.post_process()


if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    config = Config('oas1')
    device = Device(config)
    t = ScriptTask(config, device)
    t.run()
