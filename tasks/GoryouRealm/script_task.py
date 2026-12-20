# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from datetime import datetime, timedelta
from module.exception import TaskEnd, GameStuckError
from module.base.timer import Timer
from module.logger import logger
from random import choice
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_shikigami_records, page_goryou_realm
from tasks.GoryouRealm.assets import GoryouRealmAssets
from tasks.GoryouRealm.config import GoryouClass


class ScriptTask(GeneralBattle, GameUi, SwitchSoul, GoryouRealmAssets):

    def run(self):
        con = self.config.goryou_realm
        limit_time = con.goryou_config.limit_time
        self.limit_time: timedelta = timedelta(hours=limit_time.hour, minutes=limit_time.minute,
                                               seconds=limit_time.second)
        if con.switch_soul_config.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(con.switch_soul_config.switch_group_team)
        self.goto_page(page_goryou_realm)

        match_click = {
            GoryouClass.Dark_Divine_Dragon: self.C_GR_C_1,
            GoryouClass.Dark_Hakuzousu: self.C_GR_C_2,
            GoryouClass.Dark_Black_Panther: self.C_GR_C_3,
            GoryouClass.Dark_Peacock: self.C_GR_C_4,
        }
        goryou_class = con.goryou_config.goryou_class
        if goryou_class == GoryouClass.RANDOM:
            goryou_class = choice(list(match_click.keys()))
        enter_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_GR_FIRE):
                logger.info('Enter GoryouRealm')
                break
            if enter_timer.reached():
                raise GameStuckError('GoryouRealm: timeout entering realm page')
            if self.click(match_click[goryou_class], interval=1):
                continue
        self.check_lock(con.general_battle_config.lock_team_enable, self.I_GR_LOCK, self.I_GR_UNLOCK)

        # 开始循环
        while 1:
            self.screenshot()
            if not self.appear(self.I_GR_FIRE):
                continue

            if self.current_count >= con.goryou_config.limit_count:
                logger.info('GoryouRealm count limit out')
                break
            if datetime.now() - self.start_time >= self.limit_time:
                logger.info('GoryouRealm time limit out')
                break
            # 门票 OCR 失败也返回 0（Digit 契约），连续 3 次读到 0 才认定门票耗尽
            ticket = self.O_GR_TICKET.ocr(self.device.image)
            if ticket == 0:
                zero_count = 1
                while zero_count < 3:
                    self.screenshot()
                    if self.O_GR_TICKET.ocr(self.device.image) != 0:
                        break
                    zero_count += 1
                if zero_count >= 3:
                    logger.info('GoryouRealm ticket exhausted')
                    break
                logger.warning('GoryouRealm ticket OCR read 0 once, treat as OCR failure and continue')
                continue

            # 点击挑战：按钮连续 3 帧消失才认定已进入战斗，避免单帧漏检/弹窗误判
            challenge_timer = Timer(60).start()
            disappear_count = 0
            clicked = False
            while 1:
                self.screenshot()
                if challenge_timer.reached():
                    raise GameStuckError('GoryouRealm: timeout clicking challenge button')
                if self.appear_then_click(self.I_GR_FIRE, interval=1):
                    clicked = True
                    disappear_count = 0
                    continue
                if clicked and not self.appear(self.I_GR_FIRE):
                    disappear_count += 1
                    if disappear_count >= 3:
                        self.run_general_battle(config=con.general_battle_config)
                        break
                else:
                    disappear_count = 0


        self.ui_click(self.I_UI_BACK_YELLOW, self.I_CHECK_EXPLORATION)
        logger.info('Back to exploration')
        self.set_next_run(task='GoryouRealm', success=True, finish=True)
        raise TaskEnd




if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()
