# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from module.base.timer import Timer
from module.exception import GameStuckError, TaskEnd

from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_shikigami_records, page_six_gates
from tasks.SixRealms.moon_sea.moon_sea import MoonSea


class ScriptTask(GameUi, SwitchSoul, MoonSea):

    @property
    def _config(self):
        return self.config.model.six_realms

    def run(self):
        if self._config.switch_soul_config.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(self._config.switch_soul_config.switch_group_team)
        if self._config.switch_soul_config.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(self._config.switch_soul_config.group_name, self._config.switch_soul_config.team_name)
        self.goto_page(page_six_gates)

        self.run_moon_sea()

        # 退出六道
        exit_timeout = Timer(60).start()
        while 1:
            if exit_timeout.reached():
                raise GameStuckError('SixRealms: timed out exiting')
            self.screenshot()
            if self.appear(self.I_CHECK_EXPLORATION) or self.appear(self.I_CHECK_MAIN):
                break
            if self.appear_then_click(self.I_BACK_EXIT, interval=2):
                continue

        self.set_next_run('SixRealms', success=True, finish=True)
        raise TaskEnd

    def run_moon_sea(self):
        self._run_moon_sea()
        self.ui_click(self.I_BACK_EXIT, self.I_CHECK_SIX_GATES)






if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device
    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)
    t.screenshot()

    t.run()
