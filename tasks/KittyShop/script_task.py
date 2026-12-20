# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from cached_property import cached_property
import numpy as np

from module.exception import TaskEnd, GameStuckError
from module.logger import logger
from module.base.timer import Timer
from module.atom.image import RuleImage

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main
from tasks.ActivityShikigami.assets import ActivityShikigamiAssets
from tasks.KittyShop.assets import KittyShopAssets

class SelectFailed(Exception):
    pass

class ScriptTask(GameUi, ActivityShikigamiAssets, KittyShopAssets):

    MAIN_BUSY: list = [KittyShopAssets.I_MAIN_BUSY_1,
                       KittyShopAssets.I_MAIN_BUSY_2,
                       KittyShopAssets.I_MAIN_BUSY_3,
                       KittyShopAssets.I_MAIN_BUSY_4,
                       KittyShopAssets.I_MAIN_BUSY_5]

    def run(self) -> None:
        self.goto_page(page_main)
        enter_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_START_FARMING):
                break
            if enter_timer.reached():
                raise GameStuckError('KittyShop: timeout waiting for start farming entry')
            if self.appear_then_click(self.I_GO1, interval=2):
                continue
            if self.appear_then_click(self.I_SHI, interval=2):
                continue
        logger.hr('Start Kitty Shop')
        attempts = int(self.config.model.kitty_shop.kitty_shop_config.kitty_attempts)
        if attempts == 0:
            # 0 = 跳过本任务（优雅跳过，记成功）
            logger.info('KittyShop: kitty_attempts is 0, task skipped')
            self.set_next_run(task="KittyShop", success=True)
            raise TaskEnd
        if attempts < 0:
            logger.error(f'KittyShop: invalid kitty_attempts {attempts}, task not executed')
            self.set_next_run(task="KittyShop", success=False)
            raise TaskEnd(success=False)
        for _ in range(attempts):
            self._run()

        self.ui_click(self.I_UI_BACK_YELLOW, stop=self.I_CHECK_MAIN, interval=2.4)
        self.set_next_run(task="KittyShop", success=True)
        raise TaskEnd

    def _run(self):
        logger.hr('Kitty Shop', level=1)
        selected = False
        for trial in range(3):
            try:
                self._select_kitty()
                selected = True
                break
            except SelectFailed:
                self.ui_click(self.I_UI_BACK_YELLOW, stop=self.I_START_FARMING, interval=2.2)
                logger.error('Select kitty failed')
        if not selected:
            logger.error('Select kitty failed 3 times, abort this run')
            self.set_next_run(task="KittyShop", success=False)
            raise TaskEnd(success=False)

        self.ui_click(self.I_START_ENSURE, stop=self.I_MAIN_FLAG)
        logger.info('Start farming')
        # Farming 本身可能持续较久，用无进展超时而不是总时长超时；
        # 进展信号 = 成功点击 / 画面变化 / 主旗标出现状态翻转，
        # 猫全忙等正常等待期间画面仍在动，不会被误杀
        # 硬上限仅防动画型卡死无限重置无进展计时
        farming_hard_cap_seconds = (
            self.config.model.kitty_shop.kitty_shop_config
            .farming_hard_cap_seconds
        )
        no_progress_timer = Timer(300).start()
        hard_timer = Timer(farming_hard_cap_seconds).start()
        previous_thumb = None
        previous_main_flag = None
        while 1:
            # 哪里亮了点哪里
            self.screenshot()
            image = self.device.image
            if image is not None:
                thumb = image[::16, ::16].astype(np.int16)
                if previous_thumb is not None and previous_thumb.shape == thumb.shape:
                    if np.abs(thumb - previous_thumb).mean() > 2.0:
                        no_progress_timer.reset()
                previous_thumb = thumb
            main_flag = self.appear(self.I_MAIN_FLAG)
            if previous_main_flag is not None and main_flag != previous_main_flag:
                no_progress_timer.reset()
            previous_main_flag = main_flag
            if self.appear(self.I_MAIN_SHARE):
                break
            if no_progress_timer.reached():
                raise GameStuckError('KittyShop: farming made no progress for 300s')
            if hard_timer.reached():
                raise GameStuckError(
                    f'KittyShop: farming exceeded {farming_hard_cap_seconds}s hard cap')
            if self.config.model.kitty_shop.kitty_shop_config.kitty_quit_when_finished:
                if self.appear_then_click(self.I_UI_CONFIRM, interval=0.7):
                    no_progress_timer.reset()
                    continue
                if self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=0.7):
                    no_progress_timer.reset()
                    continue
                if self.appear_then_click(self.I_MAIN_FINSH, interval=1):
                    no_progress_timer.reset()
                    continue

            if not main_flag:
                continue
            if self.appear_then_click(self.I_MAIN_GIFT, interval=0.7):
                no_progress_timer.reset()
                continue
            if self.appear_then_click(self.I_MAIN_ADD, interval=0.6):
                no_progress_timer.reset()
                continue
            if self.appear(self.I_MAIN_FLAG1):
                if self._main_select_kitty():
                    no_progress_timer.reset()
                continue

        logger.info('Farming done')
        finish_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_START_FARMING):
                break
            if finish_timer.reached():
                raise GameStuckError('KittyShop: timeout returning to start farming entry')
            self.click(self.I_MAIN_FLAG1, interval=2)

    def _select_kitty(self):
        self.ui_click(self.I_START_FARMING, stop=self.I_START_ENSURE)

        index_timer = Timer(1.2).start()
        index_cnt = 0
        while 1:
            self.screenshot()
            if index_timer.reached():
                index_cnt += 1
                index_timer.reset()

            if not self.appear(self.I_UNSELECTED):
                break
            match index_cnt:
                case 0:
                    self.click(self.C_SELECT_1, interval=1.2)
                case 1:
                    self.click(self.C_SELECT_2, interval=1.2)
                case 2:
                    self.click(self.C_SELECT_3, interval=1.2)
                case 3 | 7 | 11:
                    self.click(self.C_SELECT_4, interval=1.2)
                case 5 | 10:
                    self.swipe(self.S_SELECTION, interval=1.5)
                case 12:
                    raise SelectFailed('Select failed')
        logger.info('Select all kitties done')

    def _main_select_kitty(self) -> bool:
        for busy in self.MAIN_BUSY:
            if self.appear(busy):
                continue
            self.click(busy, interval=1.3)
            return True
        return False






if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.run()
