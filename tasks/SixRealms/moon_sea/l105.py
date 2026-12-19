from module.base.timer import Timer
from module.exception import GameStuckError
from module.logger import logger
from tasks.SixRealms.moon_sea.skills import MoonSeaSkills


class MoonSeaL105(MoonSeaSkills):

    def run_l105(self):
        """
        打最普通的小怪是没有任何技能的
        @return:
        """
        logger.hr('Start Island battle')
        logger.info('Island 105')
        self.locate_npc(self.C_NPC_FIRE_LEFT)
        self.battle_lock_team()
        self.island_battle()
        logger.info('Island battle finished')
        reward_timeout = Timer(60).start()
        while 1:
            if reward_timeout.reached():
                raise GameStuckError('Island 105 reward exit timed out')
            self.screenshot()
            if self.in_main():
                break
            if self.appear_then_click(self.I_COIN, action=self.C_UI_REWARD, interval=0.8):
                continue


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = MoonSeaL105(c, d)
    t.screenshot()

    t.run_l105()
