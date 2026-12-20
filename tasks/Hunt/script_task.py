# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from time import sleep
from datetime import datetime, time

from module.exception import TaskEnd
from module.logger import logger
from module.base.timer import Timer

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_hunt, page_hunt_kirin, page_shikigami_records
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.GeneralInvite.general_invite import GeneralInvite
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.Hunt.assets import HuntAssets


class ScriptTask(GameUi, GeneralBattle, GeneralInvite, SwitchSoul, HuntAssets):
    kirin_day = True  # 不是麒麟就是阴界之门
    tomorrow_kirin_day = True  # 明天是麒麟还是阴界之门

    def run(self):
        self.con_time = self.config.hunt.hunt_time
        if not self.check_datetime():
            # 设置下次运行时间 为今天的晚上七点钟
            raise TaskEnd('Hunt')
        con = self.config.hunt.hunt_config
        # 只按当天活动实际使用的配置决定是否切换御魂，避免无效页面切换
        group_team = con.kirin_group_team if self.kirin_day else con.netherworld_group_team
        if group_team != '-1,-1':
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(group_team)
        self._rescheduled = False
        if self.kirin_day:
            self.goto_page(page_hunt_kirin)
            self.kirin()
        else:
            self.goto_page(page_hunt)
            self.netherworld()
        sleep(1)

        if not self._rescheduled:
            self.plan_tomorrow_hunt()
        raise TaskEnd('Hunt')

    def check_datetime(self) -> bool:
        """
        检查日期和时间, 会设置是麒麟还是阴界之门
        游戏内挑战窗口为麒麟19:00-21:00、阴界19:00-23:00，调度默认在19:00拉起；
        这里的 6:00/17:00 只是“过早不执行”的下限守卫，窗口未开时由 kirin()/netherworld()
        的入口超时兜底改期，避免挑战按钮未出现时无限等待。
        :return: 达到可执行下限且未超过23:00返回True, 否则改期并抛出TaskEnd
        """
        now = datetime.now()
        day_of_week = now.weekday()
        if 0 <= day_of_week <= 3:
            self.kirin_day = True
        elif 4 <= day_of_week <= 6:
            self.kirin_day = False
        
        if 3 <= day_of_week <= 5:
            self.tomorrow_kirin_day = False
        else:
            self.tomorrow_kirin_day = True

        now = datetime.now()
        # 如果时间在可执行时间(麒麟日6:00、阴界日19:00)之前则设定时间为当天的自定义时间，返回False
        # 如果是在可执行时间则返回True
        if self.kirin_day:
            logger.info('Today is the Kirin day')
            if now.time() < time(6, 0):
                self.custom_next_run(task='Hunt', custom_time=self.con_time.kirin_time, time_delta=0)
                raise TaskEnd('Hunt')
            # 如果是麒麟日在23:00-23:59之间则设定时间为明天的自定义时间，返回False
            elif now.time() > time(23, 0):
                self.plan_tomorrow_hunt()
                raise TaskEnd('Hunt')
            else:
                return True
        else:
            logger.info('Today is the Netherworld day')
            if now.time() < time(17, 0):
                self.custom_next_run(task='Hunt', custom_time=self.con_time.netherworld_time, time_delta=0)
                raise TaskEnd('Hunt')
            # 如果是阴界日在23:00-23:59之间则设定时间为明天的自定义时间，返回False
            elif now.time() > time(23, 0):
                self.plan_tomorrow_hunt()
                raise TaskEnd('Hunt')
            else:
                return True

    def plan_tomorrow_hunt(self):
        # 安排次日狩猎战，便于复用
        if self.tomorrow_kirin_day:
            logger.info('Tomorrow is the Kirin day')
            self.custom_next_run(task='Hunt', custom_time=self.con_time.kirin_time, time_delta=1)
        else:
            logger.info('Tomorrow is the Netherworld day')
            self.custom_next_run(task='Hunt', custom_time=self.con_time.netherworld_time, time_delta=1)

    def kirin(self):
        logger.hr('kirin', 2)
        enter_timer = Timer(180).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_PREPARE_HIGHLIGHT):
                break
            if enter_timer.reached():
                # 挑战窗口未开或入口识别失败：改期到今天的自定义时间（已过则明天），不再无限等待
                logger.warning('Kirin challenge entry not found in 180s, reschedule')
                if datetime.now().time() < self.con_time.kirin_time:
                    self.custom_next_run(task='Hunt', custom_time=self.con_time.kirin_time, time_delta=0)
                else:
                    self.plan_tomorrow_hunt()
                self._rescheduled = True
                return
            if self.appear_then_click(self.I_UI_CONFIRM, interval=0.9)\
                    or self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=0.9):
                continue
            if self.appear_then_click(self.I_KIRIN_CHALLAGE, interval=1.5):
                continue
            if self.appear_then_click(self.I_KIRIN_START_CHALLAGE, interval=2.5):
                continue
            if self.appear(self.I_KIRIN_END):
                # 今日已挑战
                logger.warning('Today have already challenged the Kirin')
                self.ui_click_until_disappear(self.I_UI_BACK_YELLOW)
                return
        logger.info('Start battle')
        self.run_general_battle(self.config.hunt.kirin_battle_config)

    def netherworld(self):
        logger.hr('netherworld', 2)
        enter_timer = Timer(180).start()
        while 1:
            self.screenshot()
            if enter_timer.reached():
                logger.warning('Netherworld entry not found in 180s, reschedule')
                if datetime.now().time() < self.con_time.netherworld_time:
                    self.custom_next_run(task='Hunt', custom_time=self.con_time.netherworld_time, time_delta=0)
                else:
                    self.plan_tomorrow_hunt()
                self._rescheduled = True
                return
            if self.is_in_room(False):
                self.screenshot()
                if not self.appear(self.I_FIRE):
                    continue
                self.click_fire()
                break

            if self.appear_then_click(self.I_NW, interval=0.9):
                continue
            if self.appear_then_click(self.I_UI_CONFIRM, interval=0.9):
                continue
            if self.appear_then_click(self.I_NW_CHALLAGE, interval=1.5):
                continue
            if self.appear(self.I_NW_DONE):
                # 今日已挑战
                logger.warning('Today have already challenged the Netherworld')
                self.ui_click_until_disappear(self.I_UI_BACK_RED)
                return
        logger.info('Start battle')
        self.run_general_battle(self.config.hunt.netherworld_battle_config)

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        """
        重写，
        阴界之门： 胜利后回到狩猎战的主界面
        麒麟： 胜利后回到麒麟的主界面
        :param random_click_swipt_enable:
        :return:
        """
        # if self.kirin_day:
        #     return super().battle_wait(random_click_swipt_enable)

        # 阴界之门
        self.device.stuck_record_add('BATTLE_STATUS_S')
        self.device.click_record_clear()
        # 战斗过程 随机点击和滑动 防封
        logger.info("Start battle process")
        stuck_timer = Timer(180)
        stuck_timer.start()
        while 1:
            self.screenshot()
            if self.appear(self.I_WIN):
                logger.info('Battle win')
                self.ui_click_until_disappear(self.I_WIN)
                return True
            # 如果出现失败 就点击，返回False
            if self.appear(self.I_FALSE, threshold=0.8):
                logger.info("Battle result is false")
                self.ui_click_until_disappear(self.I_FALSE)
                return False
            if self.appear_then_click(self.I_PREPARE_HIGHLIGHT, interval=1.5):
                logger.info('Netherworld click prepare after maybe failed')
                self.device.stuck_record_add('BATTLE_STATUS_S')
                continue
            # 如果三分钟还没打完，再延长五分钟
            if stuck_timer and stuck_timer.reached():
                stuck_timer = None
                self.device.stuck_record_clear()
                self.device.stuck_record_add('BATTLE_STATUS_S')


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()

