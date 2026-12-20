# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey

import inspect
import inflection
import random
from typing import Union
from datetime import datetime, time as clock_time, timedelta
from pathlib import Path
from time import sleep, time

from module.atom.animate import RuleAnimate
from module.atom.click import RuleClick
from module.atom.gif import RuleGif
from module.atom.image import RuleImage
from module.atom.frame import RuleFrame, FrameResult
from module.atom.list import RuleList
from module.atom.long_click import RuleLongClick
from module.atom.ocr import RuleOcr
from module.atom.swipe import RuleSwipe
from module.base.timer import Timer
from module.config.config import Config
from module.device.device import Device
from module.device.network import is_online, wait_until_online
from module.exception import GameStuckError, ScriptError
from module.logger import logger
from module.ocr.base_ocr import OcrMode

from tasks.Component.Costume.costume_base import CostumeBase
from tasks.Component.config_base import Time
from tasks.GlobalGame.assets import GlobalGameAssets
from tasks.GlobalGame.config_emergency import (FriendInvitation,
                                               WhenNetworkAbnormal,
                                               WhenNetworkError)



class BaseTask(GlobalGameAssets, CostumeBase):
    config: Config = None
    device: Device = None

    folder: str
    name: str
    stage: str

    limit_time: timedelta = None  # 限制运行的时间，是软时间，不是硬时间
    limit_count: int = None  # 限制运行的次数
    current_count: int = None  # 当前运行的次数

    def __init__(self, config: Config, device: Device) -> None:
        """

        :rtype: object
        """
        self.config = config
        self.device = device

        self.interval_timer = {}  # 这个是用来记录每个匹配的运行间隔的，用于控制运行频率
        self.animates = {}  # 保存缓存
        self.start_time = datetime.now()  # 启动的时间
        self.check_costume(self.config.global_game.costume_config)
        # self.friend_timer = None  # 这个是用来记录勾协的时间的
        # if self.config.global_game.emergency.invitation_detect_interval:
        #     self.interval_time = self.config.global_game.emergency.invitation_detect_interval
        #     self.friend_timer = Timer(self.interval_time)
        #     self.friend_timer.start()

        # 战斗次数相关
        self.current_count = 0  # 战斗次数
        self._boss_mark_flag = False

    def get_task_name(self) -> str:
        model_task_name = getattr(self.config.model, 'running_task', '')
        class_file = inspect.getfile(type(self))
        path_task_name = Path(class_file).parent.name

        model_task_name = (
            inflection.camelize(model_task_name, uppercase_first_letter=True)
            if model_task_name else ''
        )
        path_task_name = inflection.camelize(
            path_task_name,
            uppercase_first_letter=True,
        )

        # if model_task_name and model_task_name != path_task_name:
        #     raise ScriptError(
        #         f'Task name mismatch: model={model_task_name}, path={path_task_name}'
        #     )
        return model_task_name or path_task_name

    def _burst(self) -> bool:
        """
        游戏界面突发异常检测
        :return: 没有出现返回False, 其他True
        """
        image = self.device.image
        appear_invitation = self.appear(self.I_G_ACCEPT)
        if not appear_invitation:
            return False
        logger.info('Invitation appearing')
        invite_type = self.config.global_game.emergency.friend_invitation
        detect_record = self.device.detect_record
        try:
            match invite_type:
                case FriendInvitation.ACCEPT:
                    logger.info(f"Accept friend invitation")
                    click_button = self.I_G_ACCEPT
                case FriendInvitation.REJECT:
                    logger.info(f"Reject friend invitation")
                    click_button = self.I_G_REJECT
                case FriendInvitation.ONLY_JADE:
                    # 勾协
                    logger.info(f"Only accept jade invitation")
                    if self.appear(self.I_G_JADE):
                        click_button = self.I_G_ACCEPT
                    else:
                        click_button = self.I_G_IGNORE
                case FriendInvitation.JADE_AND_FOOD:
                    # 如果是接受勾协和粮协
                    logger.info(f"Accept jade and food invitation")
                    if self.appear(self.I_G_JADE) or self.appear(self.I_G_CAT_FOOD) or self.appear(self.I_G_DOG_FOOD):
                        click_button = self.I_G_ACCEPT
                    else:
                        click_button = self.I_G_IGNORE
                case FriendInvitation.IGNORE:
                    # 如果是忽略
                    logger.info(f"Ignore friend invitation")
                    click_button = self.I_G_IGNORE
                case _:
                    raise ScriptError(f'Unknown friend invitation type: {invite_type}')
            if not click_button:
                raise ScriptError(f'Unknown click button type: {invite_type}')
            invite_timer = Timer(60).start()
            while 1:
                self.device.screenshot()
                if not self.appear(target=click_button):
                    logger.info('Deal with invitation done')
                    break
                if invite_timer.reached():
                    raise GameStuckError('Deal with invitation timeout')
                if self.appear_then_click(click_button, interval=0.8):
                    continue
        finally:
            # 有的时候长战斗 点击后会取消战斗状态
            self.device.detect_record = detect_record
        # 如果接受邀请则立即执行悬赏任务
        if click_button == self.I_G_ACCEPT:
            self.set_next_run(task='WantedQuests', target=datetime.now().replace(microsecond=0))
        return True

    def screenshot(self):
        """
        截图 引入中间函数的目的是 为了解决如协作的这类突发的事件
        :return:
        """
        self.device.screenshot()
        # 判断勾协
        self._burst()

        # 判断网络异常 / 需要重新连接服务器
        # 历史实现里这段是注释，断网时只能等设备层 300 秒卡死判定，
        # 再被登录重试打满后 exit(1)，长时间断网后脚本会永久停摆。
        self._handle_network_popup()

        return self.device.image

    # 网络弹窗检测间隔（秒）：截图每帧都调，必须限频
    NETWORK_POPUP_INTERVAL = 5
    # 同一弹窗的处理冷却时间（秒），避免连续截图时反复等待/反复重启
    NETWORK_POPUP_COOLDOWN = 60

    def _handle_network_popup(self) -> None:
        """
        检测网络弹窗，按全局配置 GlobalGame.Emergency 处理

        Raises:
            GameStuckError: 需要重启游戏 / 网络等待超时
        """
        try:
            emergency = self.config.global_game.emergency
        except Exception:
            return

        if self.appear(self.I_NETWORK_ABNORMAL, interval=self.NETWORK_POPUP_INTERVAL):
            if self._network_popup_ready():
                self._on_network_abnormal(emergency)
            return

        if self.appear(self.I_NETWORK_ERROR, interval=self.NETWORK_POPUP_INTERVAL):
            if self._network_popup_ready():
                self._on_network_error(emergency)

    def _network_popup_ready(self) -> bool:
        """限频：同一个弹窗冷却时间内只处理一次"""
        now = time()
        last = getattr(self, '_network_popup_ts', 0.0)
        if now - last < self.NETWORK_POPUP_COOLDOWN:
            return False
        self._network_popup_ts = now
        return True

    def _on_network_abnormal(self, emergency) -> None:
        policy = emergency.when_network_abnormal
        if policy == WhenNetworkAbnormal.DO_NOTHING:
            return
        logger.warning(f'Network abnormal, policy: {policy.value}')
        if policy == WhenNetworkAbnormal.WAIT_10S:
            self.device.sleep(10)
            return
        if policy == WhenNetworkAbnormal.WAIT_UNTIL_ONLINE:
            if self.wait_network_recover(emergency):
                logger.info('Network recovered, resume current task')
                return
            raise GameStuckError('Network not recovered in time')
        raise GameStuckError('Network abnormal')

    def _on_network_error(self, emergency) -> None:
        """游戏客户端已掉线（需要重新连接服务器），只能重进"""
        policy = emergency.when_network_error
        logger.warning(f'Network error, policy: {policy.value}')
        if policy == WhenNetworkError.WAIT_UNTIL_ONLINE:
            if not self.wait_network_recover(emergency):
                raise GameStuckError('Network still offline')
        raise GameStuckError('Network error, game client disconnected')

    def wait_network_recover(self, emergency=None) -> bool:
        """
        按全局配置等待外网恢复

        Returns:
            bool: True 已恢复，False 等待超时
        """
        if is_online():
            return True
        if emergency is None:
            emergency = self.config.global_game.emergency
        timeout = emergency.network_wait_timeout.total_seconds()
        interval = max(1, int(emergency.network_check_interval))
        logger.warning(f'Waiting for network, timeout {timeout:.0f}s')
        return wait_until_online(timeout=timeout, interval=interval)

    def maybe_screenshot(self, soft_skip: bool = False):
        """
        可能截图
        :param soft_skip: True跳过截图(但保证设备一定有图才跳过,否则依然截图)
        :return:
        """
        if not soft_skip or not self.exist_image():
            return self.screenshot()
        return self.device.image

    def exist_image(self) -> bool:
        """
        判断当前设备是否有图片
        :return: 有返回True，没有返回False
        """
        return hasattr(self.device, 'image') and self.device.image is not None

    def _interval_ready(self, name: str, interval: float = None) -> bool:
        """
        间隔门控：interval 为空时直接放行；否则确保同名计时器存在且 limit 一致，
        计时器未启动时首次放行且不自动启动，命中后由调用方 reset() 开始节流。
        """
        if not interval:
            return True
        if name in self.interval_timer:
            if self.interval_timer[name].limit != interval:
                self.interval_timer[name] = Timer(interval)
        else:
            self.interval_timer[name] = Timer(interval)
        if not self.interval_timer[name].started():
            return True
        return self.interval_timer[name].reached()

    def appear(self,
               target: RuleImage | RuleGif | RuleOcr,
               interval: float = None,
               threshold: float = None):
        """

        :param target: 匹配的目标可以是RuleImage, 也可以是RuleOcr
        :param interval:
        :param threshold:
        :return: interval时间到达且匹配成功则返回True, 否则False
        """
        if not self._interval_ready(target.name, interval):
            return False
        if isinstance(target, RuleOcr):
            appear = self.ocr_appear(target, interval)
        else:
            appear = target.match(self.device.image, threshold=threshold)

        if appear and interval:
            self.interval_timer[target.name].reset()

        return appear

    def runframe(self, target: RuleFrame, *range_results, interval=None,
                 threshold=None) -> FrameResult:
        """读取 frame.data（坐标、裁剪图、文字）；仅 Click 显式 True 时点击。

        百鬼棋局用 RuleFrame 表达"徽章 + 相对区域的多个操作位"，
        这里把它接到任务的 appear/click 上。
        """
        if not isinstance(target, RuleFrame):
            raise ScriptError('runframe 的第一个参数必须是 RuleFrame')
        try:
            return target.run(self, *range_results, interval=interval,
                              threshold=threshold)
        except (TypeError, ValueError) as error:
            raise ScriptError(f'runframe 配置或区域无效: {error}') from error

    def appear_then_click(self,
                          target: RuleImage | RuleGif | RuleOcr,
                          action: Union[RuleClick, RuleLongClick, RuleImage, RuleOcr] = None,
                          interval: float = None,
                          threshold: float = None,
                          duration: float = None):
        """
        出现了就点击，默认点击图片的位置，如果添加了click参数，就点击click的位置
        :param duration: 如果是长按，可以手动指定duration，不指定默认.单位是ms！！！！
        :param action: 可以是RuleClick, 也可以是RuleLongClick
        :param target: 可以是RuleImage后续支持RuleOcr
        :param interval:
        :param threshold:
        :return: True or False
        """
        appear = self.appear(target, interval=interval, threshold=threshold)
        if appear and not action:
            x, y = target.coord()
            self.device.click(x, y, control_name=target.name)

        elif appear and action:
            x, y = action.coord()
            if isinstance(action, RuleLongClick):
                if duration is None:
                    self.device.long_click(x, y, duration=action.duration / 1000, control_name=target.name)
                else:
                    self.device.long_click(x, y, duration=duration / 1000, control_name=target.name)
            elif isinstance(action, RuleClick):
                self.device.click(x, y, control_name=target.name)

        return appear

    def appear_multi_scale(self,
                           target: RuleImage,
                           interval: float = None,
                           threshold: float = None,
                           scales: list = None,
                           scale_range: tuple = None):
        """
        多尺度图片识别，自动尝试多个缩放比例以适应图片大小的变化
        :param target: RuleImage对象
        :param interval: 匹配间隔时间
        :param threshold: 匹配阈值
        :param scales: 缩放比例列表
        :param scale_range: 缩放范围 (start, end, step)，例如 (0.8, 1.2, 0.1)
        :return: interval时间到达且匹配成功则返回True, 否则False
        """
        if not self._interval_ready(target.name, interval):
            return False

        appear = target.match_multi_scale(self.device.image, threshold=threshold, scales=scales, scale_range=scale_range)

        if appear and interval:
            self.interval_timer[target.name].reset()

        return appear

    def appear_then_click_multi_scale(self,
                                      target: RuleImage,
                                      action: Union[RuleClick, RuleLongClick] = None,
                                      interval: float = None,
                                      threshold: float = None,
                                      scales: list = None,
                                      scale_range: tuple = None,
                                      duration: float = None):
        """
        多尺度图片识别并点击，自动尝试多个缩放比例以适应图片大小的变化
        :param target: RuleImage对象
        :param action: 点击位置，可以是RuleClick或RuleLongClick
        :param interval: 匹配间隔时间
        :param threshold: 匹配阈值
        :param scales: 缩放比例列表
        :param scale_range: 缩放范围 (start, end, step)，例如 (0.8, 1.2, 0.1)
        :param duration: 长按时间（毫秒）
        :return: True or False
        """
        appear = self.appear_multi_scale(target, interval=interval, threshold=threshold, scales=scales, scale_range=scale_range)

        if appear and not action:
            x, y = target.coord()
            self.device.click(x, y, control_name=target.name)
        elif appear and action:
            x, y = action.coord()
            if isinstance(action, RuleLongClick):
                if duration is None:
                    self.device.long_click(x, y, duration=action.duration / 1000, control_name=target.name)
                else:
                    self.device.long_click(x, y, duration=duration / 1000, control_name=target.name)
            elif isinstance(action, RuleClick):
                self.device.click(x, y, control_name=target.name)

        return appear

    def wait_until_appear(self,
                          target: RuleImage | RuleGif | RuleOcr,
                          skip_first_screenshot=False,
                          wait_time: int = None) -> bool:
        """
        等待直到出现目标
        :param wait_time: 等待时间，单位秒；0 表示不超时，None 表示 60 秒兜底且超时抛 GameStuckError，正数超时返回 False
        :param target:
        :param skip_first_screenshot:
        :return:
        """
        # 未指定 wait_time 时给一个总超时兜底，避免目标永不出现时永久挂死
        wait_timer = None if wait_time == 0 else Timer(60 if wait_time is None else wait_time).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.screenshot()
            if wait_timer and wait_timer.reached():
                logger.warning(f"Wait until appear {target.name} timeout")
                if wait_time is None:
                    raise GameStuckError(f'Wait until appear {target.name} timeout')
                return False
            if isinstance(target, (RuleImage, RuleGif)) and self.appear(target):
                return True
            if isinstance(target, RuleOcr) and self.ocr_appear(target):
                return True

    def wait_until_appear_then_click(self,
                                     target: RuleImage | RuleGif,
                                     action: Union[RuleClick, RuleLongClick] = None,
                                     wait_time: int = None) -> bool:
        """
        等待直到出现目标，然后点击
        :param wait_time:
        :param action:
        :param target:
        :return:
        """
        if not self.wait_until_appear(target, wait_time=wait_time):
            return False
        click_x, click_y = target.coord()
        if action is None:
            self.device.click(click_x, click_y, control_name=target.name)
        elif isinstance(action, RuleLongClick):
            self.device.long_click(click_x, click_y, duration=action.duration / 1000, control_name=target.name)
        elif isinstance(action, RuleClick):
            self.device.click(click_x, click_y, control_name=target.name)
        return True

    def wait_until_disappear(self, target: RuleImage, wait_time: float = 60) -> None:
        wait_timer = Timer(wait_time).start()
        while 1:
            self.screenshot()
            if not self.appear(target):
                break
            if wait_timer.reached():
                raise GameStuckError(f'Wait until disappear {target.name} timeout')

    def wait_until_pos_stable(self, target: RuleImage, stable_time: float = 0.3, timeout: float = 2,
                              threshold: float = None, skip_first_screenshot: bool = True) -> bool:
        """
        等待直到在同一位置稳定出现
        :param skip_first_screenshot:
        :param threshold: target匹配阈值
        :param target: 目标图像
        :param stable_time: 判断是否稳定的时间
        :param timeout: 等待稳定的超时时间
        :return: timer时间内稳定出现则返回True, 否则False
        """
        logger.info(f'Wait until {target.name} position stable')
        timeout_timer = Timer(timeout).start()
        stable_timer = Timer(stable_time).start()
        pre_roi_front, cur_roi_front = None, None
        origin_roi_back = target.roi_back
        try:
            while not timeout_timer.reached():
                self.maybe_screenshot(skip_first_screenshot)
                skip_first_screenshot = False
                # 当前页面能够匹配到target
                if target.match(self.device.image, threshold=threshold):
                    cur_roi_front = target.roi_front
                    logger.info(f'Current:{cur_roi_front}, pre:{pre_roi_front}')
                    target.roi_back = pre_roi_front
                    # 上一次匹配到的位置还能匹配到target
                    if pre_roi_front is not None and target.match(self.device.image, threshold=threshold):
                        # 到达稳定时间
                        if stable_timer.reached():
                            logger.info(f'{target.name} position has stabilized')
                            return True
                    else:
                        stable_timer.reset()  # 上一次匹配到的位置这次匹配不到了, 重置定时器
                else:
                    stable_timer.reset()  # 当前页面都匹配不到, 重置定时器
                # 记录这一次的target位置
                pre_roi_front = cur_roi_front
                # 还原target的匹配区域
                target.roi_back = origin_roi_back
        finally:
            # target 是共享规则对象，异常/提前返回时也必须还原 roi_back
            target.roi_back = origin_roi_back
        logger.warning(f'Wait until pos stable({target}) timeout')
        return False

    def wait_until_stable(self,
                          target: RuleImage,
                          timer=None,
                          timeout=None,
                          skip_first_screenshot=True):
        """
        等待目标稳定，即连续多次匹配成功
        :param target:
        :param timer: 稳定计时器，None 时新建 Timer(0.3, count=1) 并启动
        :param timeout: 超时计时器，None 时新建 Timer(5, count=10)
        :param skip_first_screenshot:
        :return:
        """
        # Timer 是有状态对象，不能用可变默认参数跨调用共享
        if timer is None:
            timer = Timer(0.3, count=1).reset()
        if timeout is None:
            timeout = Timer(5, count=10)
        target._match_init = False
        timeout.reset()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.screenshot()

            if target._match_init:
                if target.match(self.device.image):
                    if timer.reached():
                        break
                else:
                    # button.load_color(self.device.image)
                    timer.reset()
            else:
                # target.load_color(self.device.image)
                target._match_init = True

            if timeout.reached():
                logger.warning(f'Wait_until_stable({target}) timeout')
                break

    def wait_animate_stable(self, rule: RuleAnimate, interval: float = None, timeout: float = None):
        """
        不同与上面的wait_until_stable，这个将会匹配连续的两帧图片的特定区域
        @param rule:
        @param interval:
        @param timeout: 超时时间，单位秒；0 表示不超时，None 表示 60 秒兜底，超时返回 False、稳定返回 True
        @return:
        """
        if not isinstance(rule, RuleAnimate):
            rule = RuleAnimate(rule)
        # 未指定 timeout 时给总超时兜底，避免动画永不稳定时永久挂死
        timeout_timer = None if timeout == 0 else Timer(60 if timeout is None else timeout).start()
        while 1:
            self.screenshot()

            if not self._interval_ready(rule.name, interval):
                return False

            stable = rule.stable(self.device.image)
            if stable:
                if interval:
                    self.interval_timer[rule.name].reset()
                return True

            if timeout_timer and timeout_timer.reached():
                logger.warning(f'Wait_animate_stable({rule}) timeout')
                return False

    def swipe(self, swipe: RuleSwipe, interval: float = None) -> None:
        """

        :param interval:
        :param swipe:
        :return:
        """
        if not isinstance(swipe, RuleSwipe):
            return

        if not self._interval_ready(swipe.name, interval):
            return

        x1, y1, x2, y2 = swipe.coord()
        self.device.swipe(p1=(x1, y1), p2=(x2, y2), control_name=swipe.name)

        # 执行后，如果有限制时间，则重置限制时间
        if interval:
            # logger.info(f'Swipe {swipe.name}')
            self.interval_timer[swipe.name].reset()

    def click(self, click: Union[RuleClick, RuleLongClick, RuleImage, RuleOcr] = None, interval: float = None) -> bool:
        """
        点击或者长按
        :param interval:
        :param click:
        :return: 返回值不是click是否成功，而是interval是否设置以及是否到时间
        """
        if not click:
            return False

        if not self._interval_ready(click.name, interval):
            return False

        x, y = click.coord()
        if isinstance(click, RuleLongClick):
            self.device.long_click(x=x, y=y, duration=click.duration / 1000, control_name=click.name)
        elif isinstance(click, RuleClick) or isinstance(click, RuleImage) or isinstance(click, RuleOcr):
            self.device.click(x=x, y=y, control_name=click.name)

        # 执行后，如果有限制时间，则重置限制时间
        if interval:
            self.interval_timer[click.name].reset()
            return True
        return False

    def ocr_appear(self, target: RuleOcr, interval: float = None, exact: bool = False) -> bool:
        """
        ocr识别目标
        :param interval:
        :param target:
        :param exact: 是否只匹配完整的单个 OCR 文本， 加上这个参数是为了 https://github.com/runhey/OnmyojiAutoScript/issues/1782
        :return: 如果target有keyword或者是keyword存在，返回是True，否则返回False
                 但是没有指定keyword，返回的是匹配到的值，具体取决于target的mode
        """
        if not isinstance(target, RuleOcr):
            return None

        if not self._interval_ready(target.name, interval):
            return None

        result = target.ocr(self.device.image, exact=exact)
        appear = False

        if not target.keyword or target.keyword == '':
            appear = False
        match target.mode:
            case OcrMode.FULL:  # 全匹配
                appear = result != (0, 0, 0, 0)
            case OcrMode.SINGLE:
                appear = result == target.keyword
            case OcrMode.DIGIT:
                appear = result == int(target.keyword)
            case OcrMode.DIGITCOUNTER:
                appear = result == target.ocr_str_digit_counter(target.keyword)
            case OcrMode.DURATION:
                appear = result == target.parse_time(target.keyword)

        if interval and appear:
            self.interval_timer[target.name].reset()

        return appear

    def ocr_appear_click(self,
                         target: RuleOcr,
                         action: Union[RuleClick, RuleLongClick, RuleImage, RuleOcr] = None,
                         interval: float = None,
                         duration: float = None,
                         exact: bool = False) -> bool:
        """
        ocr识别目标，如果目标存在，则触发动作
        :param target:
        :param action:
        :param interval:
        :param duration:
        :param exact: 是否只匹配完整的单个 OCR 文本 ， 加上这个参数是为了 https://github.com/runhey/OnmyojiAutoScript/issues/1782
        :return:
        """
        appear = self.ocr_appear(target, interval, exact=exact)

        if not appear:
            return False

        if action:
            if isinstance(action, RuleLongClick):
                x, y = action.coord()
                if duration is None:
                    self.device.long_click(x, y, duration=action.duration / 1000, control_name=action.name)
                else:
                    self.device.long_click(x, y, duration=duration / 1000, control_name=action.name)
            elif isinstance(action, RuleClick):
                x, y = action.coord()
                self.device.click(x, y, control_name=action.name)
            elif isinstance(action, (RuleImage, RuleOcr)):
                x, y = action.coord()
                self.device.click(x, y, control_name=action.name)
            else:
                logger.warning(f'ocr_appear_click unknown action type: {type(action).__name__}')
                return False
        else:
            x, y = target.coord()
            self.device.click(x=x, y=y, control_name=target.name)
        return True

    def list_find(self, target: RuleList, name: str | list[str], max_swipe: int = 10) -> bool | tuple:
        """
        会一致在列表寻找目标，找到了就退出。
        如果是图片列表会一直往下找
        如果是纯文字的，会自动识别自己的位置，根据位置选择向前还是向后翻
        :param max_swipe: 最大滑动次数
        :param target:
        :param name:
        :return:
        """
        swipe_down = False
        swipe_distance_ratio = None
        result = None
        if not target:
            return False
        appear = False
        for _ in range(max_swipe):
            self.screenshot()
            if target.is_image:
                result = target.image_appear(self.device.image, name=name)
                swipe_down = True
            elif target.is_ocr:
                result = target.ocr_appear(self.device.image, name=name)
                swipe_down = result is not None and isinstance(result, int) and result > 0
                swipe_distance_ratio = 1
            # 结果是坐标证明找到了, 非坐标都是没找到
            if result is not None and isinstance(result, tuple):
                appear = True
                break
            if swipe_distance_ratio:
                x1, y1, x2, y2 = target.swipe_pos(number=swipe_distance_ratio, after=swipe_down)
            else:
                x1, y1, x2, y2 = target.swipe_pos(after=swipe_down)
            self.device.swipe(p1=(x1, y1), p2=(x2, y2))
            sleep(random.uniform(0.8, 1.3))  # 等待滑动完成, 待优化
        if appear:
            return result
        return False

    def list_appear_click(self, target: RuleList, interval: float = None, max_swipe: int = 10) -> bool:
        if not self._interval_ready(target.name, interval):
            return False
        appear = self.list_find(target, name=target.array[0], max_swipe=max_swipe)
        if isinstance(appear, tuple) and interval:
            x, y = appear
            self.device.click(x, y)
            self.interval_timer[target.name].reset()
            return True
        return False

    def set_next_run(self, task: str, finish: bool = False,
                     success: bool = None, server: bool = True, target: datetime = None) -> None:
        """
        设置下次运行时间  当然这个也是可以重写的
        :param target: 可以自定义的下次运行时间
        :param server: True
        :param success: 判断是成功的还是失败的时间间隔
        :param task: 任务名称，大驼峰的
        :param finish: 是完成任务后的时间为基准还是开始任务的时间为基准
        :return:
        """
        if finish:
            start_time = datetime.now().replace(microsecond=0)
        else:
            start_time = self.start_time
        self.config.task_delay(task, start_time=start_time, success=success, server=server, target=target)

    def set_next_run_next_monday(self, task: str, scheduler) -> None:
        """周目标达成后改到下周一，保留用户在配置里显式指定的运行时刻。"""
        finished_at = datetime.now().replace(microsecond=0)
        configured_time = scheduler.server_update
        run_time = (
            finished_at.time()
            if configured_time == clock_time(hour=9)
            else configured_time
        )
        next_monday = finished_at.date() + timedelta(
            days=7 - finished_at.weekday()
        )
        target = datetime.combine(next_monday, run_time)
        self.set_next_run(task=task, server=False, target=target)

    def custom_next_run(self, task: str, custom_time: Time = None, time_delta: float = 1) -> None:
        """
        设置下次自定义运行时间
        :param task: 任务名称，大驼峰的
        :param custom_time: 可以自定义的下次运行时间
        :param time_delta: 下次运行日期为几天后，默认为第二天
        :return:
        """
        target_time = (datetime.now() + timedelta(days=time_delta)).replace(hour=custom_time.hour,
                                                                            minute=custom_time.minute,
                                                                            second=custom_time.second)
        self.set_next_run(task, target=target_time)

    #  ---------------------------------------------------------------------------------------------------------------
    #
    #  ---------------------------------------------------------------------------------------------------------------
    def ui_reward_appear_click(self, screenshot=False) -> bool:
        """
        如果出现 ‘获得奖励’ 就点击
        :return:
        """
        if screenshot:
            self.screenshot()
        return self.appear_then_click(self.I_UI_REWARD, action=self.C_UI_REWARD, interval=0.4, threshold=0.6)

    def ui_get_reward(self, click_image: RuleImage | RuleOcr | RuleClick, click_interval: float = 1):
        """
        传进来一个点击图片 或是 一个ocr， 会点击这个图片，然后等待‘获得奖励’，
        最后当获得奖励消失后 退出
        :param click_interval:
        :param click_image:
        :return:
        """
        _timer = Timer(10)
        _timer.start()
        while 1:
            self.screenshot()

            if self.ui_reward_appear_click():
                sleep(0.5)
                reward_timer = Timer(30).start()
                while 1:
                    self.screenshot()
                    # 等待动画结束
                    if not self.appear(self.I_UI_REWARD, threshold=0.6):
                        logger.info('Get reward success')
                        break
                    if reward_timer.reached():
                        raise GameStuckError('Get reward timeout, reward still present')

                    # 一直点击
                    if self.ui_reward_appear_click():
                        continue
                break
            if _timer.reached():
                logger.warning('Get reward timeout')
                break

            if isinstance(click_image, RuleImage):
                if self.appear_then_click(click_image, interval=click_interval):
                    continue
            elif isinstance(click_image, RuleOcr):
                if self.ocr_appear_click(click_image, interval=click_interval):
                    continue
            elif isinstance(click_image, RuleClick):
                if self.click(click_image, interval=click_interval):
                    continue

        return True

    def ui_click(self, click, stop, interval=1, timeout=300):
        """
        循环的一个操作，直到出现stop
        :param click:
        :param stop:
        :param interval: 点击间隔
        :param timeout: 超时时间（秒），默认300秒兜底，None表示不超时
        :return:
        """
        timer = Timer(timeout).start() if timeout else None
        while 1:
            self.screenshot()
            if self.appear(stop):
                return True
            if timer and timer.reached():
                logger.warning(f'ui_click timeout after {timeout}s')
                return False
            if isinstance(click, RuleImage) and self.appear_then_click(click, interval=interval):
                continue
            if isinstance(click, RuleClick) and self.click(click, interval=interval):
                continue
            elif isinstance(click, RuleOcr) and self.ocr_appear_click(click, interval=interval):
                continue

    def ui_clicks(self, clicks: list[RuleImage | RuleOcr | RuleClick], stop: RuleImage, interval=1, timeout: float = 300):
        timer = Timer(timeout).start() if timeout else None
        while 1:
            self.screenshot()
            if self.appear(stop):
                break
            if timer and timer.reached():
                raise GameStuckError(f'ui_clicks timeout after {timeout}s')
            for click in clicks:
                if isinstance(click, RuleImage) and self.appear_then_click(click, interval=interval):
                    continue
                elif isinstance(click, RuleClick) and self.click(click, interval=interval):
                    continue
                elif isinstance(click, RuleOcr) and self.ocr_appear_click(click, interval=interval):
                    continue

    def ui_click_until_disappear(self, click, interval: float = 1, *,
                                 click_target=None, visible=None, guard=None,
                                 timeout: float | None = None,
                                 confirm_frames: int = 1):
        """点击直到目标消失；可独立指定点击区、可见性判定和有界多帧确认。

        超时或 guard 不满足时返回 False；不传新参数时行为与旧实现一致
        （百鬼棋局会用 click_target 把"看哪里"和"点哪里"分开）。
        """
        from time import monotonic

        appear_and_clicked = False
        missing = 0
        deadline = monotonic() + timeout if timeout is not None else None
        while deadline is None or monotonic() < deadline:
            self.screenshot()
            if guard is not None and not guard():
                return False
            present = visible() if visible is not None else self.appear(click)
            if not present:
                missing += 1
                if missing >= confirm_frames:
                    return appear_and_clicked
                continue
            missing = 0
            if click_target is not None:
                if self.click(click_target, interval=interval):
                    appear_and_clicked = True
            elif self.appear_then_click(click, interval=interval):
                appear_and_clicked = True
        return False

    def ui_click_until_smt_disappear(self, click, stop, interval: float = 1, timeout: float = 300):
        """
        点击一个按钮/区域/文字直到stop消失

        """
        timer = Timer(timeout).start() if timeout else None
        while 1:
            self.screenshot()
            if not self.appear(stop):
                break
            if timer and timer.reached():
                raise GameStuckError(f'ui_click_until_smt_disappear timeout after {timeout}s')
            if isinstance(click, RuleImage) or isinstance(click, RuleGif):
                self.appear_then_click(click, interval=interval)
                continue
            if isinstance(click, RuleClick):
                self.click(click, interval)
                continue
            if isinstance(click, RuleOcr):
                # 先确认 OCR 命中再点击，避免未命中时盲点 ROI 区域
                self.ocr_appear_click(click, interval=interval)
                continue

    def ui_click_multi_scale(self, click, stop, interval=1, scale_range=None, timeout=300):
        """
        循环的一个操作，直到出现stop（支持多尺度图片识别）
        :param click:
        :param stop:
        :param interval:
        :param scale_range: 多尺度缩放范围 (start, end, step)
        :param timeout: 超时时间（秒），默认300秒兜底，None表示不超时
        :return: True-找到stop条件, False-超时
        """
        timer = Timer(timeout).start() if timeout else None
        while 1:
            self.screenshot()
            if self.appear(stop):
                return True
            if timer and timer.reached():
                logger.warning(f'ui_click_multi_scale timeout after {timeout}s')
                return False
            if isinstance(click, RuleImage) and self.appear_then_click_multi_scale(click, scale_range=scale_range, interval=interval):
                continue
            if isinstance(click, RuleClick) and self.click(click, interval=interval):
                continue
            elif isinstance(click, RuleOcr) and self.ocr_appear_click(click, interval=interval):
                continue

    def push_notify(self, content='', title=None, level=3):
        logger.info(f'Push notify: {content}')

    def save_image(self, task_name=None, content=None, wait_time=2, image_type=False, push_flag=False, level=3):
        logger.info(f'Save image: {task_name}')
