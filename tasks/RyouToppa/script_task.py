# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time
from datetime import datetime, timedelta, time as dt_time
import random

import cv2

from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.RyouToppa.assets import RyouToppaAssets
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.config_base import Time
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_kekkai_toppa, page_shikigami_records
from tasks.RealmRaid.assets import RealmRaidAssets
from tasks.Component.GeneralBattle.battle_wait import battle_wait_strategy

from module.logger import logger
from module.exception import GameStuckError, TaskEnd
from module.atom.image_grid import ImageGrid
from module.base.utils import point2str
from module.base.timer import Timer



area_map = (
    {
        "fail_sign": (RyouToppaAssets.I_AREA_1_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_1_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_1,
        "finished_sign": (RyouToppaAssets.I_AREA_1_FINISHED, RyouToppaAssets.I_AREA_1_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_2_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_2_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_2,
        "finished_sign": (RyouToppaAssets.I_AREA_2_FINISHED, RyouToppaAssets.I_AREA_2_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_3_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_3_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_3,
        "finished_sign": (RyouToppaAssets.I_AREA_3_FINISHED, RyouToppaAssets.I_AREA_3_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_4_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_4_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_4,
        "finished_sign": (RyouToppaAssets.I_AREA_4_FINISHED, RyouToppaAssets.I_AREA_4_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_5_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_5_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_5,
        "finished_sign": (RyouToppaAssets.I_AREA_5_FINISHED, RyouToppaAssets.I_AREA_5_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_6_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_6_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_6,
        "finished_sign": (RyouToppaAssets.I_AREA_6_FINISHED, RyouToppaAssets.I_AREA_6_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_7_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_7_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_7,
        "finished_sign": (RyouToppaAssets.I_AREA_7_FINISHED, RyouToppaAssets.I_AREA_7_FINISHED_NEW)
    },
    {
        "fail_sign": (RyouToppaAssets.I_AREA_8_IS_FAILURE_NEW, RyouToppaAssets.I_AREA_8_IS_FAILURE),
        "rule_click": RyouToppaAssets.C_AREA_8,
        "finished_sign": (RyouToppaAssets.I_AREA_8_FINISHED, RyouToppaAssets.I_AREA_8_FINISHED_NEW)
    }
)


def random_delay(min_value: float = 1.0, max_value: float = 2.0, decimal: int = 1):
    """
    生成一个指定范围内的随机小数
    """
    random_float_in_range = random.uniform(min_value, max_value)
    return (round(random_float_in_range, decimal))

class ScriptTask(GeneralBattle, GameUi, SwitchSoul, RyouToppaAssets):
    medal_grid: ImageGrid = None

    def run(self):
        """
        执行
        :return:
        """
        ryou_config = self.config.ryou_toppa
        time_limit: Time = ryou_config.raid_config.limit_time
        time_delta = timedelta(hours=time_limit.hour, minutes=time_limit.minute, seconds=time_limit.second)
        self.medal_grid = ImageGrid([RealmRaidAssets.I_MEDAL_5, RealmRaidAssets.I_MEDAL_4, RealmRaidAssets.I_MEDAL_3,
                                     RealmRaidAssets.I_MEDAL_2, RealmRaidAssets.I_MEDAL_1, RealmRaidAssets.I_MEDAL_0])

        if ryou_config.switch_soul_config.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(ryou_config.switch_soul_config.switch_group_team)

        if ryou_config.switch_soul_config.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(ryou_config.switch_soul_config.group_name, ryou_config.switch_soul_config.team_name)

        self.goto_page(page_kekkai_toppa)
        ryou_toppa_start_flag = True
        ryou_toppa_success_penetration = False
        ryou_toppa_admin_flag = False
        # 点击突破
        enter_state_timeout = Timer(60).start()
        while 1:
            if enter_state_timeout.reached():
                raise GameStuckError('Timed out detecting the RyouToppa entry state')
            self.screenshot()
            if self.appear_then_click(RealmRaidAssets.I_REALM_RAID, interval=1):
                continue
            if self.appear(self.I_REAL_RAID_REFRESH, threshold=0.8):
                if self.appear_then_click(self.I_RYOU_TOPPA, interval=1):
                    continue
            # 攻破阴阳寮，说明寮突已开，则退出
            elif self.appear(self.I_SUCCESS_PENETRATION, threshold=0.8):
                ryou_toppa_start_flag = True
                ryou_toppa_success_penetration = True
                break
            # 出现选择寮突说明寮突未开
            elif self.appear(self.I_SELECT_RYOU_BUTTON, threshold=0.8):
                ryou_toppa_start_flag = False
                ryou_toppa_admin_flag = True
                break
            # 出现晴明说明寮突未开
            elif self.appear(self.I_NO_SELECT_RYOU, threshold=0.8):
                ryou_toppa_start_flag = False
                break
            # 出现寮奖励， 说明寮突已开
            elif self.appear(self.I_RYOU_REWARD, threshold=0.8) or self.appear(self.I_RYOU_REWARD_90, threshold=0.8):
                ryou_toppa_start_flag = True
                break

        logger.attr('ryou_toppa_start_flag', ryou_toppa_start_flag)
        logger.attr('ryou_toppa_success_penetration', ryou_toppa_success_penetration)
        # 寮突未开 并且有权限， 开开寮突，没有权限则标记失败
        if not ryou_toppa_start_flag:
            if ryou_config.raid_config.ryou_access and ryou_toppa_admin_flag:
                # 作为寮管理，开启今天的寮突
                logger.info("As the manager of the ryou, try to start ryou toppa.")
                self.start_ryou_toppa()
            else:
                logger.info("The ryou toppa is not open and you are a ryou member.")
                self.set_next_run(task='RyouToppa', finish=True, server=True, success=False)
                raise TaskEnd(success=False)

        # 100% 攻破, 第二天再执行
        if ryou_toppa_success_penetration:
            logger.info('RyouToppa is 100%')
            self.plan_tomorrow_ryoutoppa()
            raise TaskEnd
        if self.config.ryou_toppa.general_battle_config.lock_team_enable:
            logger.info("Lock team.")
            self.ui_click(self.I_TOPPA_UNLOCK_TEAM, self.I_TOPPA_LOCK_TEAM)
        else:
            logger.info("Unlock team.")
            self.ui_click(self.I_TOPPA_LOCK_TEAM, self.I_TOPPA_UNLOCK_TEAM)
        # --------------------------------------------------------------------------------------------------------------
        # 开始突破
        # --------------------------------------------------------------------------------------------------------------
        area_index = 0
        success = True
        # 列表加载自愈：网络抖动时页面框架进来了但目标列表空白（I_TOPPA_RECORD
        # 一直不出现），干等会被 60s 卡死计时器判死、重启游戏。这里列表 8s 不
        # 出现就主动切 tab 强制重载，最多 3 次；仍不行才放行给外层 GameStuckError。
        refresh_timer = Timer(8).start()
        refresh_count = 0
        # 主循环总时长由 limit_time 控制，这里用无进展超时拦截记录图标缺失等卡死
        attack_progress_timeout = Timer(300).start()
        # 全部区域持续失败时的 flush 周期计数：连续 3 个周期无成功进攻判卡死
        failed_flush_cycles = 0
        while 1:
            if attack_progress_timeout.reached():
                raise GameStuckError('Timed out without progress in the RyouToppa attack loop')
            self.screenshot()
            if not self.appear(self.I_TOPPA_RECORD, threshold=0.6):
                if refresh_timer.reached() and refresh_count < 3:
                    refresh_count += 1
                    logger.warning(
                        f'Toppa list not loaded for 8s, switching tab to refresh '
                        f'({refresh_count}/3)')
                    self._refresh_toppa_tab()
                    refresh_timer.reset()
                continue
            # 设置长任务标志,用来寻找寮突可进攻的目标
            self.device.stuck_record_add('PREPARE_BEFORE_BATTLE')
            if not self.has_ticket():
                logger.info("We have no chance to attack. Try again after 1 hour.")
                success = False
                break
            if self.current_count >= ryou_config.raid_config.limit_count:
                logger.warning("We have attacked the limit count.")
                break
            if datetime.now() >= self.start_time + time_delta:
                logger.warning("We have attacked the limit time.")
                break
            # 进攻
            res = self.attack_area(area_index)
            if res:
                # 有进展才重置无进展超时并清零失败 flush 周期计数；
                # 全部区域持续失败时靠计数拦截，避免 flush 循环永不超时
                attack_progress_timeout.reset()
                failed_flush_cycles = 0
            # 如果战斗失败或区域不可用，则弹出当前区域索引，开始进攻下一个
            if not res:
                area_index += 1
                if area_index >= len(area_map):
                    failed_flush_cycles += 1
                    if failed_flush_cycles >= 3:
                        raise GameStuckError(
                            'RyouToppa: all areas unavailable for 3 consecutive flush cycles')
                    logger.warning('All areas are not available, it will flush the area cache')
                    area_index = 0
                    self.flush_area_cache()
                continue


        # 回 page_main
        self.goto_page(page_main)
        if success:
            self.set_next_run(task='RyouToppa', finish=True, server=True, success=True)
        else:
            self.set_next_run(task='RyouToppa', finish=True, server=True, success=False)
        raise TaskEnd(success=success)

    def plan_tomorrow_ryoutoppa(self):
        # 安排下次寮突破，便于复用
        now = datetime.now()
        # 如果时间在00:00-5:00之间则设定时间为当天的自定义时间
        if now.time() < dt_time(5, 0):  # 不确定 time 的使用范围，重命名 datetime 中的 time
            self.custom_next_run(task='RyouToppa', custom_time=self.config.ryou_toppa.raid_config.next_ryoutoppa_time, time_delta=0)
        # 如果时间在05:00-23:59之间则设定时间为明天的自定义时间
        else:
            self.custom_next_run(task='RyouToppa', custom_time=self.config.ryou_toppa.raid_config.next_ryoutoppa_time, time_delta=1)

    def start_ryou_toppa(self):
        """
        开启寮突破
        :return:
        """
        # 点击寮突
        select_ryou_timeout = Timer(60).start()
        while 1:
            if select_ryou_timeout.reached():
                raise GameStuckError('Timed out waiting for the ryou selection button')
            self.screenshot()
            if self.appear_then_click(self.I_SELECT_RYOU_BUTTON, interval=1):
                break
        logger.info(f'Click {self.I_SELECT_RYOU_BUTTON.name}')

        # 选择第一个寮
        select_first_timeout = Timer(60).start()
        while 1:
            if select_first_timeout.reached():
                raise GameStuckError('Timed out waiting to select the first ryou')
            self.screenshot()
            if self.appear_then_click(self.I_GUILD_ORDERS_REWARDS, action=self.C_SELECT_FIRST_RYOU, interval=1):
                break
        logger.info(f'Click {self.C_SELECT_FIRST_RYOU.name}')

        # 点击开始突入
        start_toppa_timeout = Timer(60).start()
        while 1:
            if start_toppa_timeout.reached():
                raise GameStuckError('Timed out waiting for ryou toppa to start')
            self.screenshot()
            if self.appear_then_click(self.I_START_TOPPA_BUTTON, interval=1):
                continue
            # 出现寮奖励， 说明寮突已开
            if self.appear(self.I_RYOU_REWARD, threshold=0.8):
                break
        logger.info(f'Click {self.I_START_TOPPA_BUTTON.name}')

    def has_ticket(self) -> bool:
        """
        如果没有票了，那么就返回False
        :return:
        """
        # 21点后、次日5点前无限进攻机会
        if datetime.now().hour >= 21 or datetime.now().hour <= 5:
            return True
        self.wait_until_appear(self.I_TOPPA_RECORD)
        self.screenshot()
        cu, res, total = self.O_NUMBER.ocr(self.device.image)
        if cu == 0 and cu + res == total:
            logger.warning(f'Execute round failed, no ticket')
            return False
        return True

    def check_area(self, index: int) -> bool:
        """
        检查该区域是否攻略失败
        :return:
        """
        f1, f2 = area_map[index].get("fail_sign")
        f3, f4 = area_map[index].get("finished_sign")
        self.screenshot()
        # 如果该区域已经被攻破则退出
        # Ps: 这时候能打过的都打过了，没有能攻打的结界了, 代表任务已经完成，set_next_run time=1d
        if self.appear(f3, threshold=0.8) or self.appear(f4, threshold=0.8):
            logger.info('RyouToppa has tried to attack')
            self.plan_tomorrow_ryoutoppa()
            raise TaskEnd
        # 如果该区域攻略失败返回 False
        if self.appear(f1, threshold=0.8) or self.appear(f2, threshold=0.8):
            logger.info('Area [%s] is futile attack, skip.' % str(index + 1))
            return False
        return True

    # tab 亮度采样区（紧贴木框，判断选中/未选中）与匹配搜索区（略大留余量）分开：
    # 采样区混入左侧亮背景会误判选中态，搜索区太小则模板没有匹配余量。
    _TAB_PERSONAL_BRIGHT = (1163, 240, 1272, 385)
    _TAB_PERSONAL_SEARCH = (1150, 225, 1285, 400)
    _TAB_GUILD_BRIGHT = (1163, 380, 1272, 520)
    _TAB_GUILD_SEARCH = (1150, 365, 1285, 535)

    def _locate_tab(self, on_asset, off_asset, bright_region, search_region):
        """定位右侧 tab 按钮，返回点击中心坐标；找不到返回 None。

        tab 选中态有白色发光边框、未选中态是暗色，亮度差异大（实测
        选中 ~81、未选中 ~65），先用紧贴木框的采样区亮度选对应模板，
        再用该模板在搜索区内匹配给出坐标——坐标始终来自模板匹配，不
        依赖亮度，UI 微移也能跟上。亮/暗各一张模板，无论当前哪个态
        总有一张高匹配。
        """
        bx0, by0, bx1, by1 = bright_region
        bright = cv2.cvtColor(self.device.image[by0:by1, bx0:bx1], cv2.COLOR_BGR2GRAY).mean() > 75
        asset = on_asset if bright else off_asset
        # 把搜索区设为 roi_back，match() 在其中搜索并把 roi_front 更新到命中位置
        asset.roi_back = list(search_region)
        if not asset.match(self.device.image):
            return None
        return asset.front_center()

    def _refresh_toppa_tab(self) -> bool:
        """寮突目标列表加载空白时，切「个人」再切回「阴阳寮」强制重载。

        网络抖动时页面框架能进来（I_KEKKAI_TOPPA 匹配 ~0.99）但列表数据
        拉不下来（I_TOPPA_RECORD ~0.1），主循环干等到 60s 卡死计时器抛
        GameStuckError 重启游戏。手动切 tab 可强制重载列表，这里把该动作
        自动化：点个人 tab -> 点回阴阳寮 tab。返回是否成功定位并点击。
        """
        personal = self._locate_tab(
            self.I_TOPPA_TAB_PERSONAL_ON, self.I_TOPPA_TAB_PERSONAL_OFF,
            self._TAB_PERSONAL_BRIGHT, self._TAB_PERSONAL_SEARCH,
        )
        if personal is None:
            logger.warning('Refresh toppa: personal tab not found')
            return False
        logger.info(f'Click personal tab to refresh list: {point2str(*personal)}')
        self.device.click(*personal, control_name='toppa_tab_personal')
        time.sleep(1.5)

        self.screenshot()
        guild = self._locate_tab(
            self.I_TOPPA_TAB_GUILD_ON, self.I_TOPPA_TAB_GUILD_OFF,
            self._TAB_GUILD_BRIGHT, self._TAB_GUILD_SEARCH,
        )
        if guild is None:
            logger.warning('Refresh toppa: guild tab not found')
            return False
        logger.info(f'Click guild tab back: {point2str(*guild)}')
        self.device.click(*guild, control_name='toppa_tab_guild')
        time.sleep(1.5)
        return True

    def flush_area_cache(self):
        time.sleep(2)
        duration = 0.352
        count = random.randint(1, 3)
        for i in range(count):
            # 测试过很多次 win32api, win32gui 的 MOUSEEVENTF_WHEEL, WM_MOUSEWHEEL
            # 都出现过很多次离奇的事件，索性放弃了使用以下方法，参数是精心调试的
            # 每次执行刚好刷新一组（2个）设定随机刷新 1 - 3 次
            safe_pos_x = random.randint(540, 1000)
            safe_pos_y = random.randint(320, 540)
            p1 = (safe_pos_x, safe_pos_y)
            p2 = (safe_pos_x, safe_pos_y - 101)
            logger.info('Swipe %s -> %s, %s ' % (point2str(*p1), point2str(*p2), duration))
            self.device.swipe_adb(p1, p2, duration=duration)
            time.sleep(2)

    def attack_area(self, index: int):
        """
        :return: 战斗成功(True) or 战斗失败(False) or 区域不可用（False） or 没有进攻机会（设定下次运行并退出）
        """
        # 每次进攻前检查区域可用性
        if not self.check_area(index):
            return False

        # 正式进攻会设定 2s - 10s 的随机延迟，避免攻击间隔及其相近被检测为脚本。
        if self.config.ryou_toppa.raid_config.random_delay:
            delay = random_delay()
            time.sleep(delay)


        rcl = area_map[index].get("rule_click")
        # # 点击攻击区域，等待攻击按钮出现。
        # self.ui_click(rcl, stop=RealmRaidAssets.I_FIRE, interval=2)
        # 塔塔开！
        click_failure_count = 0
        # click_failure_count 只统计实际点击（interval 未到返回 False 属等待而非失败），
        # 另加总超时兜底两种点击都无进展的情况
        attack_timeout = Timer(60).start()
        while True:
            if attack_timeout.reached():
                logger.warning('Timed out while attacking area [%s]', index + 1)
                return False
            self.screenshot()
            if click_failure_count >= 5:
                logger.warning("Click failure, check your click position")
                return False
            if not self.appear(self.I_TOPPA_RECORD, threshold=0.85):
                time.sleep(1)
                self.screenshot()
                if self.appear(self.I_TOPPA_RECORD, threshold=0.85):
                    continue
                logger.info("Start attach area [%s]" % str(index + 1))
                return self.run_general_battle(config=self.config.ryou_toppa.general_battle_config)

            if self.appear_then_click(RealmRaidAssets.I_FIRE, interval=2, threshold=0.8):
                click_failure_count += 1
                continue
            if self.click(rcl, interval=5):
                # https://github.com/runhey/OnmyojiAutoScript/issues/1748
                time.sleep(random.uniform(0, 0.3))
                click_failure_count += 1
                continue

    @battle_wait_strategy()
    def battle_wait(self, *args, **kwargs):
        return self.battle_wait_with_strategy(*args, **kwargs)


if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    config = Config('oas1')
    device = Device(config)
    t = ScriptTask(config, device)
    t.run()
