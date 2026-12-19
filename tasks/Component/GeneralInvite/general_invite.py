# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import copy
from time import sleep
import numpy as np

from enum import Enum
from cached_property import cached_property
from datetime import timedelta, time
from typing import Optional

from module.base.timer import Timer
from tasks.base_task import BaseTask
from tasks.Component.GeneralInvite.assets import GeneralInviteAssets
from tasks.Component.GeneralInvite.config_invite import InviteConfig, InviteNumber, FindMode
from tasks.Component.GeneralBattle.assets import GeneralBattleAssets
from module.logger import logger


class FriendList(str, Enum):
    RECENT_FRIEND = 'recent_friend'
    GUILD_FRIEND = 'guild_friend'
    FRIEND = 'friend'
    OTHER_FRIEND = 'other_friend'


class RoomType(str, Enum):
    # 房间只可以两个人的： 探索
    NORMAL_2 = 'normal_2'
    # 房间可以两三个人的： 觉醒、御魂、日轮、石距（石距是单次没有锁定阵容）
    NORMAL_3 = 'normal_3'
    # 永生之海不一样
    ETERNITY_SEA = 'eternity_sea'
    # 经验妖怪和金币妖怪
    NORMAL_5 = 'normal_5'


class GeneralInvite(BaseTask, GeneralInviteAssets):
    timer_invite = None
    timer_wait = None
    timer_emoji = None  # 等待期间如果没有操作的话，可能会导致长时间无响应报错

    """

    """

    @staticmethod
    def _get_wait_seconds(wait_time: time) -> int:
        """time 配置转等待秒数（含小时字段）；零等待钳制为 10 秒避免立即超时。"""
        seconds = wait_time.hour * 3600 + wait_time.minute * 60 + wait_time.second
        if seconds <= 0:
            logger.warning('Invite wait_time is zero, use 10 seconds instead')
            return 10
        return seconds

    def run_invite(self, config: InviteConfig, is_first: bool = False) -> bool:
        """
        队长！！身份。。。在组队界面邀请好友（ 如果开启is_first） 等待队员进入开启挑战
        请注意，返回的时候成功时是进入战斗了！！！
        如果是失败，那就是没有队友进入，然后会退出房间的界面
        :param config:
        :param is_first: 如果是第一次开房间的那就要邀请队员，其他情况等待队员进入
        :return:
        """
        logger.hr('Invite friend', 2)
        if not self.ensure_enter():
            logger.warning('Not enter invite page')
            return False
        if is_first:
            _ = self.room_type
            self.timer_invite = Timer(20)
            self.timer_invite.start()
            if not self.ensure_room_type(config.invite_number):
                logger.error('Invite number does not fit this room, abort invite')
                return False
            if not self.invite_friends(config):
                logger.warning('Inviting friends did not fully succeed, will retry on timer')
        else:
            self.timer_invite = Timer(30)
            self.timer_invite.start()
            self.timer_emoji = Timer(20)
            self.timer_emoji.start()
        wait_second = self._get_wait_seconds(config.wait_time)
        self.timer_wait = Timer(wait_second)
        self.timer_wait.start()
        while 1:
            self.screenshot()
            if self.timer_wait.reached():
                logger.warning('Wait timeout')
                return False
            if self.appear(self.I_MATCHING):
                logger.warning('Timeout, now is no room')
                return False

            if not self.is_in_room(is_screenshot=False):
                continue

            if self.timer_emoji and self.timer_emoji.reached():
                self.timer_emoji.reset()
                self.appear_then_click(self.I_GI_EMOJI_1)
                self.appear_then_click(self.I_GI_EMOJI_2)

            fire = False  # 是否开启挑战
            # 如果这个房间最多只容纳两个人（意思是只可以邀请一个人），且已经邀请一个人了，那就开启挑战
            if self.room_type == RoomType.NORMAL_2 and not self.appear(self.I_ADD_2):
                logger.info('Start challenge and this room can only invite one friend')
                fire = True
            # 如果这个房间最多容纳三个人（意思是可以邀请两个人），且设定邀请一个就开启挑战，那就开启挑战
            elif self.room_type == RoomType.NORMAL_3 and config.invite_number == InviteNumber.ONE and not self.appear(self.I_ADD_1):
                logger.info('Start challenge and user only invite one friend')
                fire = True
            # 如果这个房间最多容纳三个人（意思是可以邀请两个人），且设定邀请两个就开启挑战，那就开启挑战
            elif self.room_type == RoomType.NORMAL_3 \
                    and config.invite_number == InviteNumber.TWO and not self.appear(self.I_ADD_2):
                logger.info('Start challenge and user invite two friends')
                fire = True
            # 如果这个房间是五人的，且设定邀请一个就开启挑战，那就开启挑战
            elif self.room_type == RoomType.NORMAL_5 \
                    and config.invite_number == InviteNumber.ONE and not self.appear(self.I_ADD_5_1):
                logger.info('Start challenge and user only invite one friend')
                fire = True
            # 如果这个房间是五人的，且设定邀请两个就开启挑战，那就开启挑战
            elif self.room_type == RoomType.NORMAL_5 \
                    and config.invite_number == InviteNumber.TWO and not self.appear(self.I_ADD_5_2):
                logger.info('Start challenge and user invite two friends')
                fire = True
            # 如果是永生之海
            elif self.room_type == RoomType.ETERNITY_SEA and not self.appear(self.I_ADD_SEA):
                logger.info('Start challenge and this is lock sea')
                fire = True

            # 点击挑战
            if fire:
                return self.click_fire()

            if self.timer_invite and self.timer_invite.reached():
                if is_first:
                    logger.info('Invitation is triggered every 20s')
                    self.timer_invite.reset()
                else:
                    logger.info('Wait for 30s and invite again')
                    self.timer_invite = None
                if not self.invite_friends(config):
                    logger.warning('Inviting friends did not fully succeed, will retry on timer')

    def ensure_enter(self) -> bool:
        """
        确认是否进入了组队界面
        :return:
        """
        logger.info('Ensure enter invite page')
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_ADD_2):
                return True
            if self.appear(self.I_ADD_5_4):
                return True
            if self.appear(self.I_LOCK_SEA):
                return True
            if self.appear(self.I_UNLOCK_SEA):
                return True
            # 修复三人组队卡住bug，#78
            # 增加左上角协战房间判断，存在就说明在组队界面
            if self.appear(self.I_GI_IN_ROOM):
                return True
            if self.appear(self.I_MATCHING):
                return False
            if timeout_timer.reached():
                logger.warning('Ensure enter invite page timeout')
                return False

    # 判断是否在房间里面
    def is_in_room(self, is_screenshot: bool = True) -> bool:
        """
        判断是否在房间里面
        :return:
        """
        if is_screenshot:
            self.screenshot()
        if self.appear(self.I_GI_EMOJI_1):
            return True
        if self.appear(self.I_GI_EMOJI_2):
            return True
        # 永生之海房间没有表情按钮, 用左下角发言按钮识别
        if self.appear(self.I_GI_SPEAK):
            return True
        # if self.appear(self.I_MATCHING):
        #     return False
        return False

    def exit_room(self) -> bool:
        """
        退出房间
        :return:
        """
        if not self.is_in_room():
            return False
        logger.info('Exit room')
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not self.is_in_room() and \
                    not self.appear_then_click(self.I_UI_CONFIRM, interval=0.8) and \
                    not self.appear(self.I_BACK_YELLOW):
                break
            if timeout_timer.reached():
                logger.warning('Exit room timeout')
                return False
            if self.appear_then_click(self.I_UI_CONFIRM, interval=0.5):
                continue
            if not self.appear(self.I_UI_CONFIRM) and self.appear_then_click(self.I_BACK_YELLOW, interval=0.8):
                self.wait_until_appear(self.I_UI_CONFIRM, wait_time=0.8)
                continue
            if not self.appear(self.I_UI_CONFIRM) and self.appear_then_click(self.I_BACK_YELLOW_SEA, interval=0.8):
                self.wait_until_appear(self.I_UI_CONFIRM, wait_time=0.8)
                continue
        return True

    def click_fire(self) -> bool:
        """
        点击挑战直到离开房间。
        :return: 已离开房间（原流程的开战后置条件）返回 True，超时返回 False
        """
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not self.is_in_room(False):
                return True
            if timeout_timer.reached():
                logger.warning('Click fire timeout, still in room')
                return False
            if self.appear_then_click(self.I_FIRE, interval=1, threshold=0.7):
                continue
            if self.appear_then_click(self.I_FIRE_SEA, interval=1, threshold=0.7):
                continue

    @property
    def room_type(self) -> Optional[RoomType]:
        """
        只需要在队长进入的时候判断一次就可以了，任务后面之间使用

        仅缓存识别成功的结果：首次截图处于加载/识别失败时返回 None 但不缓存，
        后续访问会重新识别（原 cached_property 会把 None 永久缓存）。
        :return:
        """
        room_type = self.__dict__.get('room_type')
        if room_type is None:
            room_type = self.check_room_type()
            logger.info(f'Room type: {room_type}')
            if room_type is not None:
                self.__dict__['room_type'] = room_type
        return room_type

    @room_type.setter
    def room_type(self, value: Optional[RoomType]) -> None:
        if value is None:
            self.__dict__.pop('room_type', None)
        else:
            self.__dict__['room_type'] = value

    @room_type.deleter
    def room_type(self) -> None:
        self.__dict__.pop('room_type', None)

    def check_room_type(self, image: np.array = None, pre_type: RoomType = None) -> Optional[RoomType]:
        """
        检查房间类型
        :param image:
        :param pre_type: 可以先指定这个类型，如果不指定，就自动检查
        :return:
        """

        def check_3(img) -> bool:
            return bool(self.I_ADD_1.match(img) and self.I_ADD_2.match(img))

        def check_2(img) -> bool:
            return bool(not self.I_ADD_1.match(img) and self.I_ADD_2.match(img))

        def check_5(img) -> bool:
            return bool(self.I_ADD_5_1.match(img) and self.I_ADD_5_2.match(img)
                        and self.I_ADD_5_3.match(img) and self.I_ADD_5_4.match(img))

        def check_eternity_sea(img) -> bool:
            return bool(self.I_LOCK_SEA.match(img) or self.I_UNLOCK_SEA.match(img))

        if image is None:
            self.screenshot()
            image = self.device.image

        room_type = None
        if pre_type is not None:
            match pre_type:
                case RoomType.NORMAL_2:
                    room_type = RoomType.NORMAL_2 if check_2(image) else None
                case RoomType.NORMAL_3:
                    room_type = RoomType.NORMAL_3 if check_3(image) else None
                case RoomType.NORMAL_5:
                    room_type = RoomType.NORMAL_5 if check_5(image) else None
                case RoomType.ETERNITY_SEA:
                    room_type = RoomType.ETERNITY_SEA if check_eternity_sea(image) else None
        if room_type:
            return room_type
        if room_type is None and check_2(image):
            room_type = RoomType.NORMAL_2
            return room_type
        if room_type is None and check_3(image):
            room_type = RoomType.NORMAL_3
            return room_type
        if room_type is None and check_5(image):
            room_type = RoomType.NORMAL_5
            return room_type
        if room_type is None and check_eternity_sea(image):
            room_type = RoomType.ETERNITY_SEA
            return room_type
        return room_type

    def ensure_room_type(self, friend_number: int = None) -> bool:
        """
        确认设定的邀请人数是否会超出房间的最大
        :param friend_number: 这个输入的是用户选项中的invite_number
        :return:  如果超出了，就返回False
        """
        if isinstance(friend_number, InviteNumber):
            friend_number = 1 if friend_number == InviteNumber.ONE else 2

        if type(friend_number) is not int or friend_number not in (1, 2):
            logger.error(f'Invalid friend_number: {friend_number!r}')
            return False

        if friend_number == 2:
            if self.room_type == RoomType.NORMAL_2:
                # 整个房间就可以两个人，还邀请两个 这个是报错的
                logger.error('Room can only be one people, but invite two people')
                return False
            elif self.room_type == RoomType.ETERNITY_SEA:
                # 永生之海，只能邀请一个人
                logger.error('Room can only be one people, but invite two people')
                return False
            return True
        return True

    @cached_property
    def friend_class(self) -> list[str]:
        return ['好友', '最近', '跨区', '寮友', '蔡友', '路区', '察友', '区']

    def detect_select(self, name: str = None) -> bool:
        """
        在当前的页面检测是否有好友， 如果有就选中这个好友
        :return:
        """
        if not name:
            return False

        self.screenshot()
        # keyword 只写局部副本，不污染共享 OCR 规则
        name_rule_1 = copy.copy(self.O_FRIEND_NAME_1)
        name_rule_1.keyword = name
        name_rule_2 = copy.copy(self.O_FRIEND_NAME_2)
        name_rule_2.keyword = name
        appear_1 = self.ocr_appear_click(name_rule_1, interval=2, exact=True)
        appear_2 = self.ocr_appear_click(name_rule_2, interval=2, exact=True)
        if not appear_1 and not appear_2:
            logger.info('Current page no friend')
            return False

        timeout_timer = Timer(60).start()
        while appear_1 or appear_2:
            self.screenshot()
            if self.appear(self.I_SELECTED):
                break
            if timeout_timer.reached():
                logger.warning('Detect select timeout, friend not selected')
                return False
            appear_1 = self.ocr_appear_click(name_rule_1, interval=2, exact=True)
            appear_2 = self.ocr_appear_click(name_rule_2, interval=2, exact=True)

        return True

    def _switch_friend_tab(self, tab_index: int) -> bool:
        """
        切换到第 tab_index 个好友分类标签（原始 UI 位置 0..3），确认 ON 后返回 True。
        位置 0/1 沿用均值颜色判定，2/3 沿用模板出现判定；30 秒超时返回 False。
        """
        timeout_timer = Timer(30).start()
        while 1:
            self.screenshot()
            if tab_index == 0:
                if self.I_FLAG_1_ON.match_mean_color(self.device.image, self.I_FLAG_1_ON.mean_color, 10):
                    return True
                if timeout_timer.reached():
                    return False
                if self.click(self.I_FLAG_1_OFF, interval=1):
                    continue
            elif tab_index == 1:
                if self.I_FLAG_2_ON.match_mean_color(self.device.image, self.I_FLAG_2_ON.mean_color, 10):
                    return True
                if timeout_timer.reached():
                    return False
                if self.appear_then_click(self.I_FLAG_2_OFF, interval=1):
                    continue
            elif tab_index == 2:
                if self.appear(self.I_FLAG_3_ON):
                    return True
                if timeout_timer.reached():
                    return False
                if self.appear_then_click(self.I_FLAG_3_OFF, interval=1):
                    continue
            elif tab_index == 3:
                if self.appear(self.I_FLAG_4_ON):
                    return True
                if timeout_timer.reached():
                    return False
                if self.appear_then_click(self.I_FLAG_4_OFF, interval=1):
                    continue
            else:
                logger.warning(f'Invalid friend tab index: {tab_index}')
                return False

    def invite_friend(self, name: str = None, find_mode: FindMode = FindMode.AUTO_FIND) -> bool:
        """
        邀请好友
        :param find_mode: 寻找的方式
        :param name:
        :return:
        """
        logger.info('Click add to invite friend')
        # 点击＋号
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_LOAD_FRIEND):
                break
            if self.appear(self.I_INVITE_ENSURE):
                break
            if timeout_timer.reached():
                logger.warning('Click add to invite friend timeout')
                return False
            if self.appear_then_click(self.I_ADD_2, interval=1):
                continue
            if self.is_in_room(False) and self.room_type == RoomType.NORMAL_3:
                if not self.appear(self.I_ADD_1) and not self.appear(self.I_ADD_2):
                    logger.info('Room filled while preparing another invitation')
                    return True
                if self.appear_then_click(self.I_ADD_1, interval=1):
                    continue
            if self.appear_then_click(self.I_ADD_5_4, interval=1):
                continue
            if self.appear_then_click(self.I_ADD_SEA, interval=1):
                continue

        # 四个分类槽位统一清洗（OCR 无结果防御性归一化为空串），
        # 并保留原始 UI 位置：中间分类未识别时不能用压缩后的下标选标签按钮
        raw_lists = [(self.O_F_LIST_1.ocr(self.device.image) or '').replace(' ', '').replace('、', ''),
                     (self.O_F_LIST_2.ocr(self.device.image) or '').replace(' ', '').replace('、', ''),
                     (self.O_F_LIST_3.ocr(self.device.image) or '').replace(' ', '').replace('、', ''),
                     (self.O_F_LIST_4.ocr(self.device.image) or '').replace(' ', '').replace('、', '')]
        normalize = {'蔡友': '寮友', '路区': '跨区', '察友': '寮友', '区': '跨区'}
        friend_tabs = [(tab_index, normalize.get(text, text))
                       for tab_index, text in enumerate(raw_lists)
                       if text and text in self.friend_class]
        logger.info(f'Friend class: {[name for _, name in friend_tabs]}')

        is_select: bool = False  # 是否选中了好友
        if find_mode == FindMode.RECENT_FRIEND:
            logger.info('Find recent friend')
            # 获取’最近‘所在的原始标签位置（0 也是合法位置，不能用真假判断）
            recent_index = next((tab_index for tab_index, tab_name in friend_tabs
                                 if tab_name == '最近'), None)
            if recent_index is None:
                logger.warning('No recent friend')
                return False
            if not self._switch_friend_tab(recent_index):
                logger.warning('Switch to recent friend tab failed')
                return False

            logger.info(f'Now find friend in ”最近“')
            sleep(1)
            if not is_select:
                if self.detect_select(name):
                    is_select = True
            sleep(1)
            if not is_select:
                if self.detect_select(name):
                    is_select = True

        for tab_index, tab_name in friend_tabs:
            # 如果不是自动寻找，就跳过
            if find_mode != FindMode.AUTO_FIND:
                continue
            # 如果已经选中了好友，就不需要再选中了
            if is_select:
                continue
            # 首先切换到不同的好友列表；切换失败不执行当前分类的邀请动作
            if not self._switch_friend_tab(tab_index):
                logger.warning(f'Switch to friend tab {tab_name} failed, skip')
                continue

            # 选中好友， 在这里游戏获取在线的好友并不是很快，根据不同的设备会有不同的时间，而且没有什么元素提供我们来判断
            # 所以这里就直接等待一段时间
            logger.info(f'Now find friend in {tab_name}')
            sleep(1)
            if not is_select:
                if self.detect_select(name):
                    is_select = True
            sleep(1)
            if not is_select:
                if self.detect_select(name):
                    is_select = True

        # 点击确定
        logger.info('Click invite ensure')
        if not self.appear(self.I_INVITE_ENSURE):
            logger.warning('No appear invite ensure while invite friend')
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not self.appear(self.I_INVITE_ENSURE):
                break
            if timeout_timer.reached():
                logger.warning('Click invite ensure timeout')
                return False
            if self.appear_then_click(self.I_INVITE_ENSURE):
                continue
        # 哪怕没有找到好友也有点击 确认 以退出好友列表
        if not is_select:
            logger.warning('No find friend')
            # 这个时候任务运行失败
            logger.info('Task failed')
            return False

        return True

    def invite_friends(self, config: InviteConfig) -> bool:
        """
        看情况邀请两个好友
        :return:
        """
        success_1 = self.invite_friend(config.friend_1, config.find_mode)
        if not success_1:
            logger.warning('Invite friend 1 failed')
        success_2 = True
        # 如果是邀请第二个人（第一个失败也照常执行第二个，不短路）
        if config.invite_number == InviteNumber.TWO:
            # 确定邀请前等待一段时间，避免游戏弹出邀请过快
            sleep(3)
            success_2 = self.invite_friend(config.friend_2, config.find_mode)
            if not success_2:
                logger.warning('Invite friend 2 failed')
        sleep(0.5)
        return bool(success_1 and success_2)

    def invite_again(self, default_invite: bool=True) -> bool:
        """
        作为队长战斗胜利后再次邀请队友，
        :param default_invite:  是否勾选默认
        :return:
        """
        logger.info('Invite again')
        # 判断是否进入界面
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_UI_CONFIRM):
                break
            if timeout_timer.reached():
                logger.warning('Invite again: confirm dialog did not appear')
                return False
        # 如果勾选了默认邀请
        if default_invite:
            logger.info('Click default invite')
            timeout_timer = Timer(60).start()
            while 1:
                self.screenshot()
                if self.appear(self.I_UI_CHECK):
                    break
                if timeout_timer.reached():
                    logger.warning('Invite again: check default invite timeout')
                    return False
                if self.appear_then_click(self.I_UI_UNCHECK, interval=3):
                    continue
        else:
            logger.info('Click no default invite')
            timeout_timer = Timer(60).start()
            while 1:
                self.screenshot()
                if self.appear(self.I_UI_UNCHECK):
                    break
                if timeout_timer.reached():
                    logger.warning('Invite again: uncheck default invite timeout')
                    return False
                if self.appear_then_click(self.I_UI_CHECK, interval=1):
                    continue

        # 点击确认
        logger.info('Click invite ensure')
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not self.appear(self.I_UI_CONFIRM):
                break
            if timeout_timer.reached():
                logger.warning('Invite again: click confirm timeout')
                return False
            if self.appear_then_click(self.I_UI_CONFIRM):
                continue
        return True

    def check_and_invite(self, default_invite: bool=True) -> bool:
        """
        队长战斗后 邀请队友
        :param default_invite:
        :return:
        """
        if not self.appear(self.I_UI_CONFIRM):
            return False

        if default_invite:
            # 有可能是挑战失败的
            if self.appear(self.I_UI_CHECK) or self.appear(self.I_UI_UNCHECK):
                logger.info('Click default invite')
                timeout_timer = Timer(60).start()
                while 1:
                    self.screenshot()
                    if self.appear(self.I_UI_CHECK):
                        break
                    if timeout_timer.reached():
                        logger.warning('Check and invite: check default invite timeout')
                        return False
                    if self.appear_then_click(self.I_UI_UNCHECK, interval=3):
                        continue
        # 点击确认
        timeout_timer = Timer(60).start()
        while 1:
            self.screenshot()
            if not self.appear(self.I_UI_CONFIRM):
                break
            if timeout_timer.reached():
                logger.warning('Check and invite: click confirm timeout')
                return False
            if self.appear_then_click(self.I_UI_CONFIRM, interval=3):
                continue

        return True

    def check_then_accept(self) -> bool:
        """
        队员接受邀请
        :return:
        """
        if not self.appear(self.I_I_ACCEPT):
            return False
        logger.info('Click accept')
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if self.is_in_room():
                return True
            if timeout_timer.reached():
                logger.warning('Check then accept timeout')
                return False
            # 被秒开
            # https://github.com/runhey/OnmyojiAutoScript/issues/230
            if self.appear(GeneralBattleAssets.I_EXIT):
                return False
            if self.appear_then_click(self.I_UI_UNCHECK, interval=1):
                continue
            if self.appear_then_click(self.I_UI_CONFIRM, interval=1):
                continue
            if self.appear_then_click(self.I_I_ACCEPT_DEFAULT, interval=1):
                continue
            if self.appear_then_click(self.I_I_ACCEPT, interval=1):
                continue
        return True

    def wait_battle(self, wait_time: time) -> bool:
        """
        在房间等待,(要求保证在房间里面) 队长开启战斗
        如果队长跑路了，或者的等待了很久还没开始
        :return: 如果成功进入战斗（反正就是不在房间 ）返回 True
                 如果失败了，（退出房间）返回 False
        """
        self.timer_emoji = Timer(15)
        self.timer_emoji.start()
        wait_second = self._get_wait_seconds(wait_time)
        self.timer_wait = Timer(wait_second)
        self.timer_wait.start()
        logger.info(f'Wait battle {wait_second} seconds')
        success = True
        while 1:
            self.screenshot()

            # 如果自己在探索界面或者是庭院，那就是房间已经被销毁了
            if self.appear(self.I_GI_HOME) or self.appear(self.I_GI_EXPLORE):
                logger.warning('Room destroyed')
                success = False
                break


            if self.timer_wait.reached():
                logger.warning('Wait battle time out')
                success = False
                break

            # 如果队长跑路了，自己变成了队长: 自己也要跑路
            if self.appear(self.I_FIRE) or self.appear(self.I_FIRE_SEA):
                logger.warning('Leader run away while wait battle and become leader now')
                success = False
                break

            # 判断是否进入战斗
            if self.is_in_room(is_screenshot=False):
                if self.timer_emoji.reached():
                    self.timer_emoji.reset()
                    self.appear_then_click(self.I_GI_EMOJI_1)
                    self.appear_then_click(self.I_GI_EMOJI_2)
            else:
                break


        # 调出循环只有这些可能性：
        # 1. 进入战斗（ui是战斗）
        # 2. 队长跑路（自己还是在房间里面）
        # 3. 等待时间到没有开始（还是在房间里面）
        # 4. 房间的时间到了被迫提出房间（这个时候来到了探索界面）
        if not success:
            logger.info('Leave room')
            self.exit_room()

        return success




if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = GeneralInvite(c, d)

    # t.run_invite(c.orochi.invite_config, is_first=True)
    t.screenshot()
    print(t.appear(t.I_FIRE, threshold=0.8))

