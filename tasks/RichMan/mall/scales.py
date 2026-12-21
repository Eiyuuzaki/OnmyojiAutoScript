# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time

from module.logger import logger
from module.base.timer import Timer

from tasks.Component.Buy.buy import Buy
from tasks.RichMan.mall.navbar import MallNavbar
from tasks.RichMan.config import Scales as ScalesConfig
from tasks.Utils.config_enum import DemonClass


class Scales(Buy, MallNavbar):

    def execute_scales(self, con: ScalesConfig=None):
        if not con:
            con = self.config.rich_man.scales
        if not con.enable:
            logger.info('Scales is not enable')
            return
        self._enter_scales()

        # 朴素的御魂
        self._scales_orochi_new(con.orochi_scales)
        # 首领御魂
        self._scales_demon(con.demon_souls, con.demon_class, con.demon_position)
        # 海国御魂
        self._scales_sea(con.picture_book_scrap, con.picture_book_rule)


    def _scales_buy_confirm(self, start_click, number: int = None) -> bool:
        if number is not None and number < 1:
            logger.warning(f'Invalid scales buy quantity: {number}')
            return False
        open_timeout = Timer(120).start()
        while 1:
            if open_timeout.reached():
                logger.warning('Open scales buy window timeout')
                return False
            self.screenshot()
            if self.appear(self.I_BUY_PLUS):
                break
            if self.appear(self.I_SCA_SELECT_1) and self.appear(self.I_SCA_SELECT_2):
                return True
            if self.appear_then_click(start_click, interval=1):
                continue
        # 设置购买的数量
        if number is None:
            self.appear_then_click(self.I_BUY_PLUS, interval=0.4)
            time.sleep(0.5)
            self.appear_then_click(self.I_BUY_PLUS, interval=0.4)
        else:
            # 目标数量需连续确认两次，加量时四次读数不变则按当前数量购买
            number_record = []
            ocr_failures = 0
            sub_click_failures = 0
            sub_gated_count = 0
            sub_click_count = 0
            settling = False
            stable_value = None
            verify_count = 0
            quantity_timeout = Timer(120).start()
            while 1:
                if quantity_timeout.reached():
                    logger.warning('Set scales buy quantity timeout')
                    return False
                self.screenshot()
                current = self.O_BUY_NUMBER.ocr(self.device.image)
                action = self._quantity_action(current, number)
                if action == 'retry':
                    ocr_failures += 1
                    number_record.clear()
                    logger.warning('Scales buy quantity OCR failed: %s', current)
                    if ocr_failures >= 4:
                        logger.warning('Scales buy quantity OCR failed repeatedly')
                        return False
                    continue
                ocr_failures = 0
                if settling:
                    decision = self._settle_decision(current, stable_value, verify_count, number)
                    if decision == 'break':
                        break
                    if decision == 'wait':
                        verify_count += 1
                        continue
                    settling = False
                    if decision == 'done':
                        number_record = [current]
                        continue
                    if decision == 'resume':
                        number_record = [current]
                    else:
                        number_record.clear()
                if number_record and current != number_record[-1]:
                    number_record.clear()
                number_record.append(current)
                if action == 'done':
                    if len(number_record) >= 2:
                        break
                elif action == 'add':
                    if len(number_record) >= 4:
                        settling = True
                        stable_value = current
                        verify_count = 0
                        number_record.clear()
                        continue
                    self.appear_then_click(self.I_BUY_ADD, interval=0.6)
                elif action == 'sub':
                    number_record.clear()
                    if self.appear_then_click(self.I_BUY_SUB, interval=0.6):
                        sub_click_failures = 0
                        sub_gated_count = 0
                        sub_click_count += 1
                        if sub_click_count >= 7:
                            self.device.click_record_remove(self.I_BUY_SUB)
                            sub_click_count = 0
                    else:
                        if self.appear(self.I_BUY_SUB):
                            sub_gated_count += 1
                            if sub_gated_count >= 8:
                                logger.warning('Scales buy quantity decrease button click repeatedly gated; abort purchase')
                                return False
                        else:
                            sub_click_failures += 1
                            if sub_click_failures >= 4:
                                logger.warning('Scales buy quantity decrease button unavailable; abort purchase')
                                return False
        return True

    def _scales_buy_more(self, start_click, number: int = None) -> bool:
        # 重写
        if not self._scales_buy_confirm(start_click, number):
            return False

        # 购买确认
        purchase_timeout = Timer(180).start()
        while 1:
            if purchase_timeout.reached():
                logger.warning('Scales buy confirmation timeout')
                return False
            self.screenshot()
            if self.appear(self.I_SCA_SIX_STAR) or self.appear(self.I_SCA_REWARD) or self.appear(self.I_SCA_SIX_STAR_BIG):
                logger.info('Scales buy success')
                time.sleep(1)
                dismiss_timeout = Timer(120).start()
                while 1:
                    if dismiss_timeout.reached():
                        logger.warning('Dismiss scales reward timeout')
                        return False
                    self.screenshot()
                    # 奖励界面也必须关掉，否则后续购买会卡在遮挡界面上
                    if (not self.appear(self.I_SCA_SIX_STAR) and not self.appear(self.I_SCA_SIX_STAR_BIG)
                            and not self.appear(self.I_SCA_REWARD)):
                        break
                    if self.click(self.C_SCA_SOULS_BACK, interval=1):
                        continue
                # 收获购买的东西
                logger.info('Scales get success')
                return True

            if self.click(self.C_BUY_MORE, interval=5):
                continue

    def _scales_buy_sea_more(self, start_click, number: int = None) -> bool:
        if not self._scales_buy_confirm(start_click, number):
            return False
        select_timeout = Timer(180).start()
        while 1:
            if select_timeout.reached():
                logger.warning('Scales sea select timeout')
                return False
            self.screenshot()
            if self.appear(self.I_SCA_SELECT_1):
                break
            if self.click(self.C_BUY_MORE, interval=3):
                continue
        logger.info('Scales start select souls')
        # 选择魂
        while 1:
            if select_timeout.reached():
                logger.warning('Scales sea select souls timeout')
                return False
            self.screenshot()
            if self.appear(self.I_SCA_SIX_STAR):
                logger.info('Scales buy success')
                time.sleep(1.8)
                dismiss_timeout = Timer(120).start()
                while 1:
                    if dismiss_timeout.reached():
                        logger.warning('Dismiss scales sea reward timeout; purchase succeeded')
                        return True
                    self.screenshot()
                    if not self.appear(self.I_SCA_SIX_STAR):
                        break
                    if self.click(self.C_SCA_SOULS_GET, interval=1.6):
                        continue
                # 收获购买的东西
                logger.info('Scales get success')
                return True

            if self.appear_then_click(self.I_SCA_SELECT_1, interval=1.6):
                continue

    def _scales_orochi_new(self, buy_number: int):
        """
        要求必须是在御魂礼盒界面
        :param buy_number:
        :return:
        """
        logger.hr('Scales orochi', 3)
        if buy_number <= 0:
            logger.info(f'The purchase quantity of Scales orochi is {buy_number}')
            return
        self.screenshot()
        # 检查是否出现了购买按钮
        if not self.appear(self.I_SCA_OROCHI_SCALES):
            logger.warning('Scales orochi is not appear')
            return
        # 按配置数量购买：每轮购买量不超过剩余目标、剩余库存与余额可购数量
        target = buy_number
        ocr_failures = 0
        for _ in range(50):
            if target <= 0:
                return
            self.screenshot()
            # 检查剩余数量
            remain_number = self.O_SCA_NUMBER_OROCHI.ocr(self.device.image)
            if not isinstance(remain_number, int) or remain_number <= 0:
                logger.warning(f'朴素御魂可购买数量: {remain_number}')
                return
            # 检查钱是否够（DigitCounter 失败返回 (0,0,0)）
            cu, res, total = self.O_SCA_RES_OROCHI.ocr(self.device.image)
            if total == 0:
                ocr_failures += 1
                if ocr_failures >= 3:
                    logger.warning('Scales orochi money OCR failed repeatedly')
                    return
                continue
            ocr_failures = 0
            if cu < 50:
                logger.warning(f'紫色蛇皮不足,数量:{cu}')
                return
            buy_now = min(target, remain_number, cu // 50)
            # 购买
            if not self._scales_buy_more(self.I_SCA_OROCHI_SCALES, buy_now):
                logger.warning('Scales orochi buy failed, stop')
                return
            target -= buy_now
            time.sleep(0.5)
        logger.warning('Scales orochi buy loop exceeded max iterations')


    def _scales_demon(self, buy_number: int, buy_class: DemonClass=DemonClass.ODOKURO, buy_position: int=1):
        """
        要求必须是在御魂礼盒界面
        :param buy_number:
        :param buy_class:
        :param buy_position:
        :return:
        """
        logger.hr('Scales demon', 3)
        if buy_number <= 0:
            logger.info(f'The purchase quantity of Scales demon is {buy_number}')
            return
        self.screenshot()
        # 检查是否出现了购买按钮
        if not self.appear(self.I_SCA_DEMON_SOULS):
            logger.warning('Scales demon is not appear')
            return
        # 检查剩余数量
        remain_number = self.O_SCA_NUMBER_DEMON.ocr(self.device.image)
        if not isinstance(remain_number, int) or remain_number <= 0:
            logger.warning(f'The remaining purchase quantity of xx is {remain_number}')
            return
        if remain_number < buy_number:
            buy_number = remain_number
            logger.warning(f'Remaining purchase quantity is {remain_number}, buy_number is {buy_number}')
        # 检查钱是否够
        current_money = self.O_SCA_RES_DEMON.ocr(self.device.image)
        if not isinstance(current_money, int):
            logger.warning('OCR error')
            return
        money_enough = current_money >= 50*buy_number
        if not money_enough:
            logger.warning('Scales demon money is not enough')
            # 判断够不够买1个
            if current_money < 50:
                logger.warning('Scales demon money can not buy one')
                return
            buy_number = current_money // 50
        # 选择购买的御魂和位置
        logger.info(f'Scales demon buy {buy_number} {buy_class} in {buy_position} position')
        match_class = {
            DemonClass.TSUCHIGUMO: self.I_SCA_DEMON_BOSS_1,  # 土蜘蛛
            DemonClass.OBOROGURUMA: self.I_SCA_DEMON_BOSS_2,  # 胧车
            DemonClass.ODOKURO: self.I_SCA_DEMON_BOSS_3,  #
            DemonClass.NAMAZU: self.I_SCA_DEMON_BOSS_4,  # 鲶鱼
            DemonClass.SHINKIRO: self.I_SCA_DEMON_BOSS_5,  # 神木鸟
            DemonClass.GHOSTLY_SONGSTRESS: self.I_SCA_DEMON_BOSS_6,  # 歌姬
            DemonClass.BOSS_7: self.I_SCA_DEMON_BOSS_7,  # 夜荒魂
        }
        match_position = {
            1: self.C_SCA_DEMON_1,
            2: self.C_SCA_DEMON_2,
            3: self.C_SCA_DEMON_3,
            4: self.C_SCA_DEMON_4,
            5: self.C_SCA_DEMON_5,
            6: self.C_SCA_DEMON_6,
        }
        match_number = {
            1: '一',
            2: '二',
            3: '三',
            4: '四',
            5: '五',
            6: '六',
        }
        target_class = match_class.get(buy_class)
        target_position = match_position.get(buy_position)
        target_number = match_number.get(buy_position)
        if target_class is None or target_position is None or target_number is None:
            logger.warning(f'Invalid demon class/position: {buy_class}, {buy_position}')
            return
        self.ui_click(self.I_SCA_DEMON_SOULS, target_class)
        self.ui_click(target_class, self.I_SCA_DEMON_BUY)
        position_timeout = Timer(120).start()
        while 1:
            if position_timeout.reached():
                logger.warning('Select demon position timeout')
                return
            self.screenshot()
            result = self.O_SCA_DEMON_POSTION.ocr(self.device.image)
            if target_number in result:
                break
            if self.click(target_position, interval=0.7):
                continue
        # 购买
        # 一次最多可以买20个所以要分开来
        if buy_number >= 20:
            buy_cycles_number = buy_number // 20
            buy_res_number = buy_number % 20
        else:
            buy_cycles_number = None
            buy_res_number = buy_number
        if buy_cycles_number:
            for i in range(buy_cycles_number):
                self._scales_buy_more(self.I_SCA_DEMON_BUY, 20)
                time.sleep(0.5)
        if buy_res_number:
            self._scales_buy_more(self.I_SCA_DEMON_BUY, buy_res_number)
            time.sleep(0.5)

        # 回到御魂礼盒界面
        back_timeout = Timer(120).start()
        while 1:
            if back_timeout.reached():
                logger.warning('Back to scales demon page timeout')
                return
            self.screenshot()
            if self.appear(self.I_SCA_DEMON_SOULS):
                break
            if self.appear_then_click(self.I_UI_BACK_RED, interval=1):
                continue
            if self.click(self.C_SCA_SOULS_BACK, interval=1):
                continue

    def _scales_sea(self, buy_number: int, buy_rule: str='auto'):
        """

        :param buy_number:
        :param buy_rule:
        :return:
        """
        logger.hr('Scales sea', 3)
        if buy_number <= 0:
            logger.info(f'The purchase quantity of Scales sea is {buy_number}')
            return
        self.screenshot()
        # 检查是否出现了购买按钮
        if not self.appear(self.I_SCA_PICTURE_BOOK):
            logger.warning('Scales sea is not appear')
            return
        # 检查剩余数量
        remain_number = self.O_SCA_NUMBER_SEA.ocr(self.device.image)
        if not isinstance(remain_number, int) or remain_number <= 0:
            logger.warning(f'The remaining purchase quantity of xx is {remain_number}')
            return
        # 游戏内开启自动选择御魂时，一次可以买完（仍受配置数量与余额约束）
        if self.config.rich_man.scales.enable_book_auto:
            # 检查钱是否够买一个
            current_money = self.O_SCA_RES_SEA.ocr(self.device.image)
            if not isinstance(current_money, int):
                logger.warning('OCR error')
                return
            if current_money < 200:
                logger.warning('Scales sea money is not enough')
                return
            buy_now = min(buy_number, remain_number, current_money // 200)
            self._scales_buy_more(self.I_SCA_PICTURE_BOOK, buy_now)
            time.sleep(0.5)
            return
        if remain_number < buy_number:
            buy_number = remain_number
            logger.warning(f'Remaining purchase quantity is {remain_number}, buy_number is {buy_number}')
        # 检查钱是否够
        current_money = self.O_SCA_RES_SEA.ocr(self.device.image)
        if not isinstance(current_money, int):
            logger.warning('OCR error')
            return
        money_enough = current_money >= 200*buy_number
        if not money_enough:
            logger.warning('Scales sea money is not enough')
            # 判断够不够买1个
            if current_money < 200:
                logger.warning('Scales sea money can not buy one')
                return
            buy_number = current_money // 200
        # 购买# 一次最多可以买10个所以要分开来
        logger.info(f'Scales sea buy {buy_number}')
        if buy_number >= 10:
            buy_cycles_number = buy_number // 10
            buy_res_number = buy_number % 10
        else:
            buy_cycles_number = None
            buy_res_number = buy_number
        if buy_cycles_number:
            for i in range(buy_cycles_number):
                self._scales_buy_sea_more(self.I_SCA_PICTURE_BOOK, 10)
                time.sleep(0.5)
        if buy_res_number:
            self._scales_buy_sea_more(self.I_SCA_PICTURE_BOOK, buy_res_number)
            time.sleep(0.5)








if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = Scales(c, d)

    t.execute_scales()


