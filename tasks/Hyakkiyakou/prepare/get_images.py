import cv2
import time
from datetime import timedelta, datetime
from cached_property import cached_property
from random import choice
from pathlib import Path

from module.exception import TaskEnd, GameStuckError
from module.logger import logger
from module.base.timer import Timer

from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_hyakkiyakou
from tasks.Hyakkiyakou.assets import HyakkiyakouAssets


class GenerateImages(GameUi, HyakkiyakouAssets):
    @cached_property
    def save_folder(self) -> Path:
        save_time = datetime.now().strftime('%Y%m%dT%H%M%S')
        save_folder = Path(f'./tasks/Hyakkiyakou/temp/{save_time}')
        save_folder.mkdir(parents=True, exist_ok=True)
        return save_folder

    def run(self):
        self.goto_page(page_hyakkiyakou)
        for i in range(1):
            self.save_one()

    def save_one(self):
        """
        生成一次票的截图
        @return:
        """
        self.screenshot()
        if not self.appear(self.I_HACCESS):
            # 起始页面不对时继续点击只会误操作，采集工具直接报错退出
            raise GameStuckError('GenerateImages: not on Hyakkiyakou access page')
        self.ui_click(self.I_HACCESS, self.I_HSTART, interval=2)
        # 随机选一个
        click_button = choice([self.C_HSELECT_1, self.C_HSELECT_2, self.C_HSELECT_3])
        enter_timer = Timer(120).start()
        while 1:
            self.screenshot()

            if self.appear(self.I_CHECK_RUN):
                break
            if enter_timer.reached():
                raise GameStuckError('GenerateImages: timeout entering Hyakkiyakou battle')
            if self.appear_then_click(self.I_HSTART, interval=2):
                continue
            if not self.appear(self.I_HSELECTED):
                self.click(click_button, interval=1)
        self.device.stuck_record_add('BATTLE_STATUS_S')
        # 保存图片
        save_img_timer = Timer(0.35)
        save_img_timer.start()
        battle_timer = Timer(600).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_HEND):
                logger.info('Generate a time Images Success')
                break
            if battle_timer.reached():
                raise GameStuckError('GenerateImages: battle did not end in 600s')
            if not self.appear(self.I_CHECK_RUN):
                continue
            # if self.appear(self.I_HFREEZE):
            #     continue
            if save_img_timer.reached():
                save_img_timer.reset()
                self.save_image()
        self.ui_click(self.I_HEND, self.I_HACCESS)

    def save_image(self, image=None):
        if image is None:
            image = self.device.image
        # 时间戳毫秒级别
        time_now1 = int(time.time() * 1000)
        image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        cv2.imwrite(str(self.save_folder / f'all{time_now1}.png'), image)


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = GenerateImages(c, d)
    t.screenshot()

    t.run()


