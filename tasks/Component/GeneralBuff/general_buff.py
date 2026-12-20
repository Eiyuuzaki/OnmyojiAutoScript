# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import time

from tasks.Component.GeneralBuff.assets import GeneralBuffAssets
from module.atom.ocr import RuleOcr
from module.atom.image import RuleImage
from module.base.timer import Timer
from module.exception import GameStuckError
from tasks.base_task import BaseTask
from module.logger import logger


class GeneralBuff(BaseTask, GeneralBuffAssets):

    def open_buff(self):
        """
        打开buff的总界面
        :return:
        """
        logger.info('Open buff')
        open_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_CLOUD):
                break
            if open_timer.reached():
                raise GameStuckError('Open buff timeout')
            if self.appear_then_click(self.I_BUFF_1, interval=2):
                continue

        check_image = self.I_AWAKE
        check_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if self.appear(check_image):
                break
            if check_timer.reached():
                raise GameStuckError('Open buff: wait awake buff timeout')

            self.swipe(self.S_BUFF_UP, interval=2)

    def close_buff(self):
        """
        关闭buff的总界面, 但是要确保buff界面已经打开了
        :return:
        """
        logger.info('Close buff')
        close_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not self.appear(self.I_CLOUD):
                break
            if close_timer.reached():
                raise GameStuckError('Close buff timeout')
            if self.appear_then_click(self.I_BUFF_1, interval=2):
                continue

    def get_area(self, buff: RuleOcr) -> tuple:
        """
        获取要点击的开关buff的区域
        :param cls:
        :param image:
        :param buff:
        :return:  如果没有就返回None
        """
        # 防止邀请框挡住BUFF框架
        self.reject_invite()
        self.screenshot()
        area = buff.ocr(self.device.image)
        # RuleOcr Full 模式无结果时返回 (0, 0, 0, 0)
        if area is None or tuple(area) == (0, 0, 0, 0):
            logger.info(f'No {buff.name} buff')
            return None

        # 开始的x坐标就是文字的右边
        start_x = area[0] + area[2] + 10  # 10是文字和开关之间的间隔
        start_y = area[1] - 10
        width = 80  # 开关的宽度 80够了
        height = area[3] + 20
        return int(start_x), int(start_y), int(width), int(height)

    def set_switch_area(self, area):
        """
        设置开关的区域
        :param area:
        :return:
        """
        self.I_OPEN_YELLOW.roi_back = list(area)  # 动态设置roi
        self.I_CLOSE_RED.roi_back = list(area)

    def save_switch_area(self) -> tuple:
        """
        保存开关规则的原始 roi_back。I_OPEN_YELLOW/I_CLOSE_RED 是共享资产对象，
        动态改写后必须在操作结束时恢复，避免后续任务继续用旧区域匹配。
        """
        return list(self.I_OPEN_YELLOW.roi_back), list(self.I_CLOSE_RED.roi_back)

    def restore_switch_area(self, saved: tuple):
        open_roi, close_roi = saved
        self.I_OPEN_YELLOW.roi_back = list(open_roi)
        self.I_CLOSE_RED.roi_back = list(close_roi)

    def gold_50(self, is_open: bool = True):
        """
        金币50buff
        :param is_open: 是否打开
        :return:
        """
        logger.info(f'{"Open" if is_open else "Close"} gold 50 buff')
        self.screenshot()
        area = self.get_area(self.O_GOLD_50)
        if not area:
            logger.warning('No gold 50 buff')
            return None
        saved = self.save_switch_area()
        try:
            self.set_switch_area(area)
            if is_open:
                if not self.ui_click(click=self.I_CLOSE_RED, stop=self.I_OPEN_YELLOW, interval=1, timeout=10):
                    logger.warning('Open gold 50 buff failed')
            else:
                if not self.ui_click(click=self.I_OPEN_YELLOW, stop=self.I_CLOSE_RED, interval=1, timeout=10):
                    logger.warning('Close gold 50 buff failed')
        finally:
            self.restore_switch_area(saved)

    def gold_100(self, is_open: bool = True):
        """
        金币100buff
        :param is_open: 是否打开
        :return:
        """
        logger.info(f'{"Open" if is_open else "Close"} gold 100 buff')
        self.screenshot()
        area = self.get_area(self.O_GOLD_100)
        if not area:
            logger.warning('No gold 100 buff')
            return None
        saved = self.save_switch_area()
        try:
            self.set_switch_area(area)
            if is_open:
                if not self.ui_click(click=self.I_CLOSE_RED, stop=self.I_OPEN_YELLOW, interval=1, timeout=10):
                    logger.warning('Open gold 100 buff failed')
            else:
                if not self.ui_click(click=self.I_OPEN_YELLOW, stop=self.I_CLOSE_RED, interval=1, timeout=10):
                    logger.warning('Close gold 100 buff failed')
        finally:
            self.restore_switch_area(saved)

    def _buff_conflict_toast(self) -> bool:
        """新手超绝加成等冲突提示：暂无法启动同类型加成。"""
        try:
            results = self.O_EXP_50.model.detect_and_ocr(self.device.image)
            texts = ''.join([r.ocr_text for r in results])
        except Exception:
            return False
        conflict_keys = ('暂无法启动同类型加成', '新手阴阳师超绝加成', '同类型加成')
        if any(k in texts for k in conflict_keys):
            logger.warning(f'Buff conflict toast detected: {texts[:80]}')
            return True
        return False

    def _locate_exp_switch(self, buff_ocr: RuleOcr, name: str, max_try: int = 8) -> bool:
        """
        定位经验加成开关；找不到或冲突时返回 False，避免无限滑动卡住。
        """
        miss = 0
        for _ in range(max_try):
            self.screenshot()
            if self._buff_conflict_toast():
                return False
            area = self.get_area(buff_ocr)
            if not area:
                miss += 1
                logger.warning(f'No {name} buff ({miss}/{max_try})')
                if miss >= max_try:
                    return False
                self.device.swipe(p2=(530, 240), p1=(580, 320))
                time.sleep(0.8)
                continue
            self.set_switch_area(area)
            if self.appear(self.I_OPEN_YELLOW) or self.appear(self.I_CLOSE_RED):
                return True
            self.device.swipe(p2=(530, 240), p1=(580, 320))
            time.sleep(0.8)
        logger.warning(f'Locate {name} switch failed after {max_try} tries')
        return False

    def exp_50(self, is_open: bool = True):
        """
        经验50buff
        :param is_open: 是否打开
        :return:
        """
        logger.info(f'{"Open" if is_open else "Close"} exp 50 buff')
        saved = self.save_switch_area()
        try:
            if not self._locate_exp_switch(self.O_EXP_50, 'exp 50'):
                logger.warning('Skip exp 50 buff (not found or conflict)')
                return None
            if is_open:
                if not self.ui_click(click=self.I_CLOSE_RED, stop=self.I_OPEN_YELLOW, interval=1, timeout=6):
                    logger.warning('Open exp 50 buff failed')
                    if self._buff_conflict_toast():
                        logger.warning('Skip exp 50 due to newbie super buff conflict')
            else:
                if not self.ui_click(click=self.I_OPEN_YELLOW, stop=self.I_CLOSE_RED, interval=1, timeout=6):
                    logger.warning('Close exp 50 buff failed')
        finally:
            self.restore_switch_area(saved)

    def exp_100(self, is_open: bool = True):
        """
        经验100buff
        :param is_open: 是否打开
        :return:
        """
        logger.info(f'{"Open" if is_open else "Close"} exp 100 buff')
        saved = self.save_switch_area()
        try:
            if not self._locate_exp_switch(self.O_EXP_100, 'exp 100'):
                logger.warning('Skip exp 100 buff (not found or conflict)')
                return None
            if is_open:
                if not self.ui_click(click=self.I_CLOSE_RED, stop=self.I_OPEN_YELLOW, interval=1, timeout=6):
                    logger.warning('Open exp 100 buff failed')
                    if self._buff_conflict_toast():
                        logger.warning('Skip exp 100 due to newbie super buff conflict')
            else:
                if not self.ui_click(click=self.I_OPEN_YELLOW, stop=self.I_CLOSE_RED, interval=1, timeout=6):
                    logger.warning('Close exp 100 buff failed')
        finally:
            self.restore_switch_area(saved)


    def get_area_image(self, target: RuleImage) -> list:
        """
        获取觉醒加成或者是御魂加成所要点击的区域
        因为实在的图片比ocr快
        :param image:
        :param target:
        :return:
        """
        self.reject_invite()
        self.screenshot()

        if not target.match(self.device.image):
            logger.warning(f'No {target.name} buff')
            return None
            # logger.info(f'front area: {target.roi_front}')
            # logger.info(f'front center: {target.front_center()}')
        start_x = int(target.front_center()[0] + 364)
        start_y = int(target.roi_front[1])
        width = 80
        height = int(target.roi_front[3])
        return [start_x, start_y, width, height]

    def awake(self, is_open: bool = True):
        """
        觉醒buff
        :param is_open: 是否打开
        :return:
        """
        logger.info(f'{"Open" if is_open else "Close"} awake buff')
        self.screenshot()
        area = self.get_area_image(self.I_AWAKE)
        if not area:
            logger.warning('No awake buff')
            return None
        saved = self.save_switch_area()
        try:
            self.set_switch_area(area)
            if is_open:
                if not self.ui_click(click=self.I_CLOSE_RED, stop=self.I_OPEN_YELLOW, interval=1, timeout=10):
                    logger.warning('Open awake buff failed')
            else:
                if not self.ui_click(click=self.I_OPEN_YELLOW, stop=self.I_CLOSE_RED, interval=1, timeout=10):
                    logger.warning('Close awake buff failed')
        finally:
            self.restore_switch_area(saved)

    def soul(self, is_open: bool = True):
        """
        御魂buff
        :param is_open: 是否打开
        :return:
        """
        logger.info(f'{"Open" if is_open else "Close"} soul buff')
        self.screenshot()
        area = self.get_area_image(self.I_SOUL)
        if not area:
            logger.warning('No soul buff')
            return None
        saved = self.save_switch_area()
        try:
            self.set_switch_area(area)
            if is_open:
                if not self.ui_click(click=self.I_CLOSE_RED, stop=self.I_OPEN_YELLOW, interval=1, timeout=10):
                    logger.warning('Open soul buff failed')
            else:
                if not self.ui_click(click=self.I_OPEN_YELLOW, stop=self.I_CLOSE_RED, interval=1, timeout=10):
                    logger.warning('Close soul buff failed')
        finally:
            self.restore_switch_area(saved)

    def reject_invite(self):
        from tasks.Component.GeneralInvite.assets import GeneralInviteAssets as gia
        reject_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not (self.appear(gia.I_I_REJECT_1) or self.appear(gia.I_I_REJECT_2) or self.appear(gia.I_I_REJECT_3)):
                break
            if reject_timer.reached():
                logger.warning('Reject invite timeout, continue')
                break
            if self.appear(gia.I_I_REJECT_3):
                self.click(gia.I_I_REJECT_3, 6)
                continue
            if self.appear(gia.I_I_REJECT_2):
                self.click(gia.I_I_REJECT_2, 6)
                continue
            if self.appear(gia.I_I_REJECT_1):
                self.click(gia.I_I_REJECT_1, 6)
                continue


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = GeneralBuff(c, d)

    t.open_buff()
    # t.screenshot()
    #
    t.awake(is_open=True)
    t.soul(is_open=True)
    t.gold_50(is_open=False)
    t.gold_100(is_open=False)
    t.exp_50(is_open=True)
    t.exp_100(is_open=True)
