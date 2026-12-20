# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import copy
from time import sleep
from typing import Union

from module.atom.click import RuleClick
from module.atom.image import RuleImage
from module.atom.long_click import RuleLongClick
from module.atom.ocr import RuleOcr
from module.base.timer import Timer
from module.exception import GameStuckError
from module.logger import logger

from tasks.base_task import BaseTask
from tasks.GameUi.assets import GameUiAssets
from tasks.Component.SwitchSoul.assets import SwitchSoulAssets

# 分组/队伍资产名映射（只存名字不存规则对象，避免缓存共享规则实例）
_GROUP_ASSET_NAMES = {
    1: ('C_SOU_GROUP_1', 'I_SOU_CHECK_GROUP_1'),
    2: ('C_SOU_GROUP_2', 'I_SOU_CHECK_GROUP_2'),
    3: ('C_SOU_GROUP_3', 'I_SOU_CHECK_GROUP_3'),
    4: ('C_SOU_GROUP_4', 'I_SOU_CHECK_GROUP_4'),
    5: ('C_SOU_GROUP_5', 'I_SOU_CHECK_GROUP_5'),
    6: ('C_SOU_GROUP_6', 'I_SOU_CHECK_GROUP_6'),
    7: ('C_SOU_GROUP_7', 'I_SOU_CHECK_GROUP_7'),
}
_TEAM_ASSET_NAMES = {
    1: 'I_SOU_SWITCH_1',
    2: 'I_SOU_SWITCH_2',
    3: 'I_SOU_SWITCH_3',
    4: 'I_SOU_SWITCH_4',
}



def switch_parser(switch_str: str) -> tuple:
    switch_list = switch_str.split(',')
    if len(switch_list) != 2:
        raise ValueError('Switch_str must be 2 length')
    return int(switch_list[0]), int(switch_list[1])


class SwitchSoul(BaseTask, SwitchSoulAssets):

    def goto_shikigami_records(self, button):
        """
        进入式神录
        """
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if self.appear(GameUiAssets.I_CHECK_RECORDS):
                break
            if timeout_timer.reached():
                raise GameStuckError('Goto shikigami records timeout')
            if self.appear_then_click(button, interval=1.5):
                continue
        logger.info('Entry shikigami records')

    def exit_shikigami_records(self) -> None:
        """
        退出式神录的界面
        :return:
        """
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if not self.appear(self.I_SOU_CHECK_IN):
                break
            if timeout_timer.reached():
                raise GameStuckError('Exit shikigami records timeout')
            if self.appear_then_click(self.I_RECORD_SOUL_BACK, interval=3.5):
                continue
        logger.info('Exit shikigami records')


    def run_switch_soul(self, target: tuple | list[tuple] | str):
        """
        保证在式神录的界面
        :return:
        """
        if isinstance(target, str):
            try:
                target = switch_parser(target)
            except ValueError:
                logger.error('Switch soul config error')
                return
        self.click_preset()
        self.switch_souls(target)

    def click_preset(self) -> None:
        """
        点击预设
        :return:
        """
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_SOU_SWITCH_1):
                break
            if self.appear(self.I_SOU_SWITCH_2):
                break
            if self.appear(self.I_SOU_SWITCH_3):
                break
            if self.appear(self.I_SOU_SWITCH_4):
                break
            if self.appear(self.I_SOU_TEAM_PRESENT):
                break
            if timeout_timer.reached():
                raise GameStuckError('Click preset in switch soul timeout')
            if self.appear(self.I_SOUL_PRESET):
                self.click(self.I_SOUL_PRESET, interval=3)
                continue
        logger.info('Click preset in switch soul')

    def switch_soul_one(self, group: int, team: int) -> None:
        """
        设置一个队伍的预设御魂
        :param group: 只能是[1-7]
        :param team: 只能是[1-4]
        :return:
        """

        def get_group_assets(group: int) -> tuple:
            click_name, check_name = _GROUP_ASSET_NAMES[group]
            return getattr(self, click_name), getattr(self, check_name)

        def get_team_asset(team: int):
            return getattr(self, _TEAM_ASSET_NAMES[team])

        # 滑动至分组最上层(分組過多, 导致第一个分组显示不全)
        # 后续按固定坐标点分组，依赖已到顶：超时无法证明到顶时抛错，不带病继续
        cur_text = None
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError('Swipe group list to top timeout')
            compare1 = self.O_SS_GROUP_NAME.detect_and_ocr(self.device.image)
            ocr_texts = [result.ocr_text for result in compare1]
            if not ocr_texts:
                # 空 OCR 不是到顶证据，等待后重试（受总超时约束）
                sleep(0.5)
                continue
            ocr_text = str(ocr_texts)
            # 相等时 滑动到最上层
            if cur_text == ocr_text:
                break
            cur_text = ocr_text
            # 向上滑动
            self.swipe(self.S_SS_GROUP_SWIPE_UP, 1.5)
            # 等待滑动动画
            sleep(0.5)

        if group < 1 or group > 7:
            raise ValueError('Switch soul_one group must be in [1-7]')
        if team < 1 or team > 4:
            raise ValueError('Switch soul_one team must be in [1-4]')
        # 这一步是选择组
        target_click, target_check = get_group_assets(group)
        # while 1:
        #     self.screenshot()
        #     if self.click(target_click, interval=1):
        #         continue
        #     if self.appear(target_check):
        #         break
        # 2023.8.5 修改为无反馈的点击切换
        for i in range(2):
            self.click(target_click)
            sleep(0.5)
        # 点击队伍
        target_team = get_team_asset(team)
        for i in range(3):
            sleep(0.8)
            self.screenshot()
            if self.appear(self.I_UI_CONFIRM):
                confirm_timer = Timer(60).start()
                while 1:
                    if confirm_timer.reached():
                        raise GameStuckError('Switch soul confirm timeout')
                    self.click(self.I_UI_CONFIRM, interval=3)
                    self.screenshot()
                    if self.appear_then_click(self.I_CHECK_BLOCK, interval=3):
                        continue
                    if not self.appear(self.I_UI_CONFIRM):
                        break
                continue
            if not self.appear_then_click(target_team, interval=3):
                logger.warning(f'Click team {team} failed in group {group}')
        # 兜底若还出现确认按钮则点击
        self.ui_click_until_disappear(self.I_UI_CONFIRM)
        logger.info(f'Switch soul_one group {group} team {team}')

    def switch_souls(self, target: tuple or list[tuple]) -> None:
        """
        切换御魂
        :param target: [(1, 1), (2, 2), (3, 3), (4, 4)]  或者是单独的一个元组(4, 4) 第一个是组, 第二个是队伍
        :return:
        """
        if isinstance(target, tuple):
            target = [target]
        for group, team in target:
            group = int(group)
            team = int(team)
            self.switch_soul_one(group, team)

    def run_switch_soul_by_name(self, groupName, teamName):
        """
        保证在式神录的界面
        :return:
        """
        if isinstance(groupName, str) and isinstance(teamName, str):
            self.click_preset()
            self.switch_soul_by_name(groupName, teamName)

    def switch_soul_by_name(self, groupName, teamName):
        """
        保证在式神录的界面
        :return:
        """
        logger.hr('Switch soul by name')
        # keyword 只写局部副本，不污染共享 OCR 规则
        group_rule = copy.copy(self.O_SS_GROUP_NAME)
        group_rule.keyword = groupName
        team_rule = copy.copy(self.O_SS_TEAM_NAME)
        team_rule.keyword = teamName

        # 滑动至分组最上层（后续只向下搜索，未到顶会漏掉上方分组，超时抛错）
        last_group_text = None
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError('Swipe group list to top timeout')
            compare1 = self.O_SS_GROUP_NAME.detect_and_ocr(self.device.image)
            texts = [result.ocr_text for result in compare1]
            if not texts:
                sleep(1)
                continue
            now_group_text = str(texts)
            if now_group_text == last_group_text:
                break
            self.swipe(self.S_SS_GROUP_SWIPE_UP, 2)
            sleep(2.5)
            last_group_text = now_group_text
        logger.info('Swipe to top of group')

        # 判断有无目标分组（连续 3 次有效识别文本不变才判到底，空 OCR 不算证据）
        timeout_timer = Timer(180).start()
        last_texts = None
        unchanged_count = 0
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError(f'Target group {groupName} not found (timeout)')
            # 获取当前分组名
            results = self.O_SS_GROUP_NAME.detect_and_ocr(self.device.image)
            text1 = [result.ocr_text for result in results]
            # 判断当前分组有无目标分组
            result = set(text1).intersection({groupName})
            # 有则跳出检测
            if result and len(result) > 0:
                break
            if text1:
                if text1 == last_texts:
                    unchanged_count += 1
                    if unchanged_count >= 3:
                        raise GameStuckError(f'Target group {groupName} not found')
                else:
                    unchanged_count = 0
                last_texts = text1
            self.swipe(self.S_SS_GROUP_SWIPE_DOWN)
            sleep(1.5)
        logger.info('Swipe down to find target group')

        # 选中分组
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError(f'Select group {groupName} timeout')
            if self.ocr_appear_click(group_rule):
                break
        logger.info(f'Select group {groupName}')

        # 滑动至阵容最上层
        last_team_text = None
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError('Swipe team list to top timeout')
            compare1 = self.O_SS_TEAM_NAME.detect_and_ocr(self.device.image)
            texts = [result.ocr_text for result in compare1]
            if not texts:
                sleep(1)
                continue
            now_team_text = str(texts)
            # 向上滑动
            if now_team_text == last_team_text:
                break
            self.swipe(self.S_SS_TEAM_SWIPE_DOWN, 1.5)
            sleep(2)
            last_team_text = now_team_text
        logger.info('Swipe to top of team')

        # 判断当前分组有无目标阵容（连续 3 次有效识别文本不变才判到底）
        timeout_timer = Timer(180).start()
        last_texts = None
        unchanged_count = 0
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError(f'Target team {teamName} not found (timeout)')
            # 获取当前阵容名
            results = self.O_SS_TEAM_NAME.detect_and_ocr(self.device.image)
            text1 = [result.ocr_text for result in results]
            # 判断当前分组有无目标阵容
            result = set(text1).intersection({teamName})
            # 有则跳出检测
            if result and len(result) > 0:
                break
            if text1:
                if text1 == last_texts:
                    unchanged_count += 1
                    if unchanged_count >= 3:
                        raise GameStuckError(f'Target team {teamName} not found')
                else:
                    unchanged_count = 0
                last_texts = text1
            self.swipe(self.S_SS_TEAM_SWIPE_UP, 0.3)
        logger.info('Swipe up to find target team')

        # 选中阵容
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                raise GameStuckError(f'Select team {teamName} timeout')
            if self.ocr_appear_click(team_rule):
                break
        logger.info(f'Select team {teamName}')
        # 切换御魂（点满 4 次为原流程的完成条件；确认按钮反复出现不计数，靠总超时兜底）
        cnt_click: int = 0
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if cnt_click >= 4:
                break
            if timeout_timer.reached():
                raise GameStuckError(f'Switch soul by name {groupName}/{teamName} timeout')
            if self.appear_then_click(self.I_UI_CONFIRM, interval=0.8):
                continue
            if self.ocr_appear_click_by_rule(team_rule, self.I_SOU_CLICK_PRESENT, interval=1.5):
                cnt_click += 1
                continue
        logger.info(f'Switch soul_one group {groupName} team {teamName}')

    def ocr_appear_click_by_rule(self,
                                 target: RuleOcr,
                                 action: Union[RuleClick, RuleLongClick, RuleImage] = None,
                                 interval: float = None,
                                 duration: float = None) -> bool:
        """
        ocr识别目标，如果目标存在，则触发动作
        :param target:
        :param action: 点击动作；为 None 时点击 OCR 目标自身坐标
        :param interval:
        :param duration: 可选，毫秒，仅覆盖 RuleLongClick 的默认长按时长
        :return:
        """
        appear = self.ocr_appear(target, interval)

        if not appear:
            return False

        x1, y1, w1, h1 = target.area
        if action is None:
            x, y = target.coord()
            self.device.click(x=x, y=y, control_name=target.name)
            return True
        # 显式动作：保留原语义，x 取动作坐标、y 取识别目标 area 的上边
        # RuleLongClick 是 RuleClick 的子类，必须先判
        if isinstance(action, RuleLongClick):
            x, _ = action.coord()
            duration_ms = action.duration if duration is None else duration
            self.device.long_click(x=x, y=y1, duration=duration_ms / 1000,
                                   control_name=target.name)
            return True
        # RuleImage 动作（如 I_SOU_CLICK_PRESENT）同样用自身 coord() 的 x 坐标点击
        if isinstance(action, (RuleClick, RuleImage)):
            x, _ = action.coord()
            self.device.click(x=x, y=y1, control_name=target.name)
            return True
        logger.error(f'Unsupported action type: {type(action)}')
        return False


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    s = SwitchSoul(c, d)

    s.click_preset()
    # s.switch_soul_one(4, 1)
    # s.switch_soul_by_name('契灵', '茨球')
    s.switch_soul_by_name('默认分组', '队伍5')
