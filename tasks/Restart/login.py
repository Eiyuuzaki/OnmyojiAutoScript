# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import copy
import random
from module.base.timer import Timer
from module.exception import RequestHumanTakeover, GameTooManyClickError, GameStuckError
from module.logger import logger
from tasks.Restart.assets import RestartAssets
from tasks.GameUi.assets import GameUiAssets
from tasks.Component.SwitchAccount.assets import SwitchAccountAssets
from tasks.Component.GeneralBuff.assets import GeneralBuffAssets
from tasks.Component.GeneralInvite.assets import GeneralInviteAssets as gia
from tasks.base_task import BaseTask
import time

# 登录期间 MPay 弹窗「关掉又重弹」的容忍上限，超过说明回车已走不出去，交 Restart 重建
DESKTOP_MPAY_CLOSE_LIMIT = 5


class LoginHandler(BaseTask, RestartAssets, GameUiAssets, GeneralBuffAssets):
    character: str

    def __init__(self, *wargs, **kwargs):
        super().__init__(*wargs, **kwargs)
        # 只保存角色名到实例，不写共享 OCR 规则的 keyword（资产为类级共享对象，
        # 写回会污染后续切号/登录）；使用处用局部副本设置 keyword
        self.character = self.config.restart.login_character_config.character
        # self.specific_usr = kwargs['config'].

    def _app_handle_login(self) -> bool:
        """
        最终是在庭院界面
        :return:
        """
        logger.hr('App login')
        self.device.stuck_record_add('LOGIN_CHECK')

        confirm_timer = Timer(1.5, count=2).start()
        orientation_timer = Timer(10)
        # 登录整体预算：资源下载等正常流程可能超过设备层 300s stuck 线，
        # 这里给 600s 硬上限，画面长时间不变时设备层 stuck 检测会先触发
        login_total_timer = Timer(600).start()
        # I_LOGIN_16 连续未命中计时（None 表示当前未处于未命中状态）
        login16_timer = None
        login_success = False
        # 本次登录已处理过的 MPay 弹窗次数，用于给「关掉又重弹」封顶
        popup_handled = 0

        def handle_desktop_login_popup() -> bool:
            """登录期间处理 MPay 弹窗，返回是否刚关闭了弹窗。

            MPay 是独立顶层窗口，主窗口截图识别不到，只能按 HWND 枚举检查。
            """
            nonlocal popup_handled
            if not self.device.is_desktop or not self.device.find_desktop_login_popup():
                return False
            popup_handled += 1
            if popup_handled > DESKTOP_MPAY_CLOSE_LIMIT:
                raise GameStuckError(
                    f'Desktop MPay login popup reappeared more than {DESKTOP_MPAY_CLOSE_LIMIT} times')
            if not self.device.desktop_confirm_login_popup():
                # 弹窗可能恰好在确认函数最后一次枚举后自行关闭，重新确认避免误判卡死
                if not self.device.find_desktop_login_popup():
                    return True
                # 弹窗仍存活时不能继续识别页面，否则 MPay 会被当成未知页面
                raise GameStuckError('Desktop MPay login popup cannot be closed')
            return True

        while 1:
            if login_total_timer.reached():
                raise GameStuckError('Login exceeded its 600-second total budget')
            # MPay 可能在启动后、重登时或登录中途反复出现，每轮都要处理
            if handle_desktop_login_popup():
                continue
            # Watch device rotation
            if not login_success and orientation_timer.reached():
                # Screen may rotate after starting an app
                self.device.get_orientation()
                orientation_timer.reset()

            self.device.screenshot()
            # 截图与窗口枚举有竞态，截图后再查一次，避免刚出现的 MPay 进入图像识别
            if handle_desktop_login_popup():
                continue
            # https://github.com/runhey/OnmyojiAutoScript/pull/1761
            if not self.device.check_screen_size_sample():
                continue
            self._burst()

            # 取消继续战斗
            if self.appear_then_click(self.I_UI_CANCEL_SAMLL, interval=0.8):
                logger.info('Cancel continue battle')
                continue
            # 确认进入庭院(优化：先检测加成图标确认在庭院页面，再检测式神录图标)
            if self.appear(self.I_BUFF_1, interval=0.2):
                # 加成图标存在，确认在庭院页面
                if self.appear(self.I_MAIN_GOTO_SHIKIGAMI_RECORDS, interval=0.2):
                    # 式神录图标存在，认为已在庭院
                    if confirm_timer.reached():
                        logger.info('Login to main confirm (buff and shikigami records button appears)')
                        break
                    login_success = True
                else:
                    # 式神录图标不存在，点击展开卷轴
                    if self.click(self.C_LOGIN_SCROLL_CLOSE_AREA, interval=2):
                        logger.info('Click scroll expand area because shikigami records not found')
                        self.screenshot()
                        continue
                    confirm_timer.reset()

            # 网络异常
            # if self.ocr_appear(self.O_LOGIN_NETWORK):
            #     logger.error('Network error')
            #     raise RequestHumanTakeover('Network error')

            # 跳过观看视频
            # if self.ocr_appear_click(self.O_LOGIN_SKIP_1, interval=1):
            #     continue
            # 下载插画
            if self.appear_then_click(self.I_LOGIN_LOAD_DOWN, interval=1):
                logger.info('Download inbetweening')
                continue
            # 不观看视频
            if self.appear_then_click(self.I_UI_CANCEL_SAMLL, interval=0.6):
                logger.info('Close video')
                continue
            # 右上角的红色的关闭
            if self.appear_then_click(self.I_LOGIN_RED_CLOSE, interval=0.6):
                logger.info('Close red close')
                continue
            # 左上角的黄色关闭
            if self.appear_then_click(self.I_LOGIN_YELLOW_CLOSE, interval=0.6):
                logger.info('Close yellow close')
                continue
            # 绑定手机号弹窗
            if self.appear_then_click(self.I_LOGIN_LOGIN_GOTO_BIND_PHONE):
                bind_phone_timer = Timer(30).start()
                while 1:
                    if bind_phone_timer.reached():
                        raise GameStuckError('Timed out closing the phone-binding dialog')
                    self.screenshot()
                    if self.appear_then_click(self.I_UI_CANCEL_SAMLL):
                        logger.info("Close bind phone")
                        break
                continue
            # 关闭各种邀请弹窗(主要时结界卡寄养邀请)
            if self.appear_then_click(gia.I_I_REJECT, interval=0.8):
                logger.info("reject invites")
                continue
            # 关闭阴阳师精灵提示
            if self.appear_then_click(self.I_LOGIN_LOGIN_ONMYOJI_GENIE):
                logger.info("click onmyoji genie")
                continue
            # mumu模拟器的全新引擎版本
            if self.appear_then_click(self.I_UPDATE_BACKGROUND, interval=2):
                continue
            # 点击屏幕进入游戏
            # 角色名关键字只写局部副本，不污染共享 OCR 规则
            serve_rule = copy.copy(self.O_LOGIN_SPECIFIC_SERVE)
            serve_rule.keyword = self.character
            if self.appear(self.I_LOGIN_SPECIFIC_SERVE, interval=0.6) \
                    and self.ocr_appear_click(serve_rule, interval=0.6):
                ensure_timer = Timer(60).start()
                ensure_clicks = 0
                while True:
                    self.screenshot()
                    if not self.appear(self.I_LOGIN_SPECIFIC_SERVE):
                        break
                    if ensure_timer.reached():
                        raise GameStuckError('Server confirmation timed out')
                    if ensure_clicks >= 15:
                        raise GameStuckError('Server confirmation exceeded 15 actual clicks')
                    if self.click(self.C_LOGIN_ENSURE_LOGIN_CHARACTER_IN_SAME_SVR, interval=2):
                        ensure_clicks += 1
                logger.info('login specific user')
                continue
            
            # 创建角色, 误入新区直接重启
            if self.appear(self.I_CREATE_ACCOUNT):
                logger.warning('Appear create account')
                raise GameStuckError('Appear create account')

            # Handle server selection before checking the rating badge because the new-server icon can shift it.
            if self.appear(self.I_CHARACTARS, interval=1):
                logger.info('误入区服设置')
                # https://github.com/runhey/OnmyojiAutoScript/issues/585
                self.device.click(x=106, y=535)
                
            # Accept the 16+ age-rating badge used by the current login screen.
            # 徽标连续 120 秒未识别（登录页改版/分辨率变化）则交外层重启，
            # 避免硬门禁让主循环无进展空转
            if not self.appear(self.I_LOGIN_16):
                if login16_timer is None:
                    login16_timer = Timer(120).start()
                if login16_timer.reached():
                    raise GameStuckError('I_LOGIN_16 was not detected for 120 seconds')
                continue
            login16_timer = None
            
            # 登录体验服时，点击“进入游戏”速度过快，可能会出现体验服的弹窗
            if self.appear(self.I_EARLY_SERVER):
                if self.appear_then_click(self.I_EARLY_SERVER_CANCEL):
                    logger.info('Cancel switch from early server to normal server')
                    continue
            if self.ocr_appear_click(self.O_LOGIN_ENTER_GAME_ORIGIN, interval=3) or self.ocr_appear_click(self.O_LOGIN_ENTER_GAME, interval=3):
                self.wait_until_appear(self.I_LOGIN_SPECIFIC_SERVE, True, wait_time=5)
                continue

        return login_success

    def app_handle_login(self) -> bool:
        attempts = 2
        for attempt in range(attempts):
            self.device.stuck_record_clear()
            self.device.click_record_clear()
            try:
                self._app_handle_login()
                # 桌面：登录成功后标记登录态，app_is_running 才会判定为已在游戏中
                if self.device.is_desktop:
                    self.device.desktop_mark_logged_in()
                if self.config.restart.harvest_config.enable:
                    self.harvest()
                return True
            except (GameTooManyClickError, GameStuckError) as e:
                logger.warning(f'Login attempt {attempt + 1}/{attempts} failed: {e}')
                self.device.app_stop()
                self.device.app_start()
                continue

        logger.critical(f'Login failed after {attempts} attempts')
        logger.critical('Onmyoji server may be under maintenance, or you may lost network connection')
        raise RequestHumanTakeover

    def harvest(self):
        """
        获得奖励
        :return: 如果没有发现任何奖励后退出
        """
        logger.hr('Harvest')
        timer_harvest = Timer(5)  # 如果连续5秒没有发现任何奖励，退出
        # 收菜整体预算：某个奖励点击反复"成功"但页面无进展时兜底退出
        harvest_total_timer = Timer(300).start()
        skip_default = False
        courtyard_affairs_done = False  # 庭院事务只执行一次
        courtyard_affairs_attempts = 0  # 庭院事务失败重试上限（总尝试次数）
        while 1:
            if harvest_total_timer.reached():
                logger.warning('Harvest exceeded its 300-second total budget')
                return
            self.device.screenshot()
            # https://github.com/runhey/OnmyojiAutoScript/pull/1761
            if not self.device.check_screen_size_sample():
                continue
            self._burst()

            # 获得插画：全屏弹窗，没有关闭控件。弹窗会遮挡后续所有识别，
            if self.appear(self.I_UI_SHARE, interval=0.5):
                logger.info('Close illustration popup')
                if self.device.is_desktop:
                    self.device.click(x=80, y=60)
                else:
                    self.device.adb_shell(['input', 'keyevent', '4'])
                timer_harvest.reset()
                continue

            # 点击'获得奖励'
            if self.ui_reward_appear_click():
                timer_harvest.reset()
                continue
            # 获得奖励
            if self.appear_then_click(self.I_UI_AWARD, interval=0.2):
                timer_harvest.reset()
                continue
            # 偶尔会打开到聊天频道
            if self.appear_then_click(self.I_HARVEST_CHAT_CLOSE, interval=1):
                timer_harvest.reset()
                continue
            # 偶尔会进入其他页面
            # 左上角的黄色关闭
            if self.appear_then_click(self.I_LOGIN_YELLOW_CLOSE, interval=0.6):
                timer_harvest.reset()
                logger.info('Close yellow close')
                continue
            # 关闭宠物小屋
            if self.appear_then_click(self.I_HARVEST_BACK_PET_HOUSE, interval=0.6):
                timer_harvest.reset()
                logger.info('Close yellow close')
                continue
            # 御魂溢确认
            if self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=2.5):
                timer_harvest.reset()
                skip_default = True
                logger.info('Soul overflow')
                continue
            # 关闭姿度出现的蒙版
            if self.appear(self.I_HARVEST_ZIDU, interval=1):
                # roi_front 是共享资产：临时替换为偏移副本，点击后还原原引用，
                # 避免每次出现都累计偏移 200px；点击未实际执行时不重置计时器
                zidu_rule = self.I_HARVEST_ZIDU
                original_roi = zidu_rule.roi_front
                try:
                    shifted_roi = list(original_roi)
                    shifted_roi[0] = max(0, shifted_roi[0] - 200)
                    shifted_roi[1] = max(0, shifted_roi[1] - 200)
                    zidu_rule.roi_front = shifted_roi
                    clicked = self.click(zidu_rule, interval=2)
                finally:
                    zidu_rule.roi_front = original_roi
                if clicked:
                    timer_harvest.reset()
                    logger.info('Close zidu')
                continue

            # 庭院事务
            if self.config.restart.harvest_config.enable_courtyard_affairs \
                    and not courtyard_affairs_done and courtyard_affairs_attempts < 3:
                courtyard_affairs_attempts += 1
                # 单次预算不超过收菜整体预算的剩余时间
                affairs_timeout = min(180, max(30, harvest_total_timer.remain()))
                if self.harvest_courtyard_affairs(timeout=affairs_timeout):
                    courtyard_affairs_done = True
                    timer_harvest.reset()
                else:
                    logger.error(
                        f'Harvest courtyard affairs failed '
                        f'(attempt {courtyard_affairs_attempts}/3)')
                continue
            # 勾玉
            if self.appear_then_click(self.I_HARVEST_JADE, interval=1.5):
                timer_harvest.reset()
                continue
            # 签到
            if self.appear_then_click(self.I_HARVEST_SIGN, interval=1.5):
                self.wait_until_appear(self.I_HARVEST_SIGN_2, wait_time=2)
                timer_harvest.reset()
                continue
            # 某些活动的特殊签到，有空看到就删掉
            if self.appear_then_click(self.I_HARVEST_SIGN_3, interval=0.7):
                timer_harvest.reset()
                continue
            if self.appear_then_click(self.I_HARVEST_SIGN_4, interval=1):
                timer_harvest.reset()
                continue
            if self.appear_then_click(self.I_HARVEST_SIGN_2, interval=1.5):
                self.wait_until_appear(self.I_LOGIN_RED_CLOSE, wait_time=2)
                timer_harvest.reset()
                continue
            # 999天的签到福袋
            if self.appear_then_click(self.I_HARVEST_SIGN_999, interval=1.5):
                timer_harvest.reset()
                continue
            # 判断是否勾选了收取邮件（不收取邮件可以查看每日收获）
            if not skip_default and self.config.restart.harvest_config.enable_mail and self.harvest_mail():
                timer_harvest.reset()
                continue
            if self.appear_then_click(self.I_HARVEST_AP, interval=1, threshold=0.7):
                timer_harvest.reset()
                continue
            # 御魂觉醒加成
            if self.appear_then_click(self.I_HARVEST_SOUL, interval=1):
                timer_harvest.reset()
                continue
            # 寮包
            if self.appear_then_click(self.I_HARVEST_GUILD_REWARD, interval=2):
                timer_harvest.reset()
                continue
            # 自选御魂
            if not skip_default and self.appear(self.I_HARVEST_SOUL_1):
                logger.info('Select soul 2')
                self.ui_click(self.I_HARVEST_SOUL_1, stop=self.I_HARVEST_SOUL_2)
                self.ui_click(self.I_HARVEST_SOUL_2, stop=self.I_HARVEST_SOUL_3, interval=3)
                self.ui_click_until_disappear(click=self.I_HARVEST_SOUL_3)
                timer_harvest.reset()

            # 红色的关闭
            if self.appear(self.I_LOGIN_RED_CLOSE):
                self.click(self.I_LOGIN_RED_CLOSE, interval=2)
                timer_harvest.reset()
                continue
            # 误点击到用户中心
            if self.appear_then_click(self.I_UI_BACK_GRAY, interval=2):
                timer_harvest.reset()
                continue

            # 五秒内没有发现任何奖励，退出
            if not timer_harvest.started():
                timer_harvest.start()
            else:
                if timer_harvest.reached():
                    logger.info('No more reward')
                    return

    def set_specific_usr(self, character: str):
        # 只更新实例角色名，共享 OCR 规则的 keyword 在使用处用局部副本设置
        self.character = character

    def harvest_mail(self) -> bool:
        if not self.appear_multi_scale(self.I_HARVEST_MAIL,scale_range=(0.8, 1.1)) and \
                not self.appear(self.I_HARVEST_MAIL_COPY):
            if not self.appear(self.I_READ_ALL_MAIL):
                return False
        # https://github.com/nearaura/OnmyojiAutoScript/issues/61
        if self.appear(SwitchAccountAssets.I_SA_USER_CENTER_PROFILE) or \
                self.appear(SwitchAccountAssets.I_SA_SWITCH_ACCOUNT_BTN):
            return False
        logger.info('Harvest mail')
        open_mail_timer = Timer(15).start()
        while 1:
            self.screenshot()
            if self.appear(self.I_READ_ALL_MAIL):
                break
            if open_mail_timer.reached():
                logger.warning('Harvest mail page did not open within 15 seconds, skip mail harvest')
                return False
            if self.appear_then_click_multi_scale(self.I_HARVEST_MAIL, interval=1.5, scale_range=(0.8, 1.1)):
                continue
            if self.appear_then_click(self.I_HARVEST_MAIL_COPY, interval=1.5):
                continue
        timeout_timer = Timer(6).start()
        logger.info('Exec harvest mail')
        # 是否真正执行过领取动作；没有进展时返回 False，
        # 调用方不重置收菜计时器，邮件图标常驻也不会让 harvest 无法退出
        made_progress = False
        timed_out = False
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                timed_out = True
                break
            if self.appear_then_click(self.I_UI_CONFIRM, interval=0.8):
                made_progress = True
                break

            if self.appear_then_click(self.I_READ_ALL_MAIL, interval=1.5):
                made_progress = True
                continue
            if self.appear_then_click(self.I_HARVEST_MAIL_ALL, interval=1.5):
                made_progress = True
                continue
            if self.appear_then_click(self.I_MAIL_RED_POINT, interval=4):
                made_progress = True
                continue
        self.ui_click_until_disappear(self.I_LOGIN_RED_CLOSE)
        if timed_out:
            logger.warning('Harvest mail timed out')
            return False
        return made_progress
    
    def harvest_courtyard_affairs(self, timeout: float = 180) -> bool:
        if not self.ui_click_multi_scale(self.I_NOTE, self.I_PAGE, timeout=3, scale_range=(0.8, 1.2)):
            logger.warning('courtyard affairs timeout!')
            return False
        count_success = 0
        # 内层循环整体超时：页面出现未覆盖弹窗/加载卡住时返回 False 交调用方重试，
        # 不再永久空转挂死整个 Restart 流程
        timeout_timer = Timer(timeout).start()
        while 1:
            if timeout_timer.reached():
                logger.warning(f'Courtyard affairs timed out after {timeout:.0f} seconds')
                return False
            self.screenshot()
            if self.appear(self.I_NO_TASKS):
                logger.info('courtyard affairs completed！')
                break
            # 每日六星御魂
            if self.appear_then_click(self.I_HARVEST_SOUL_2, interval=1) \
                    or self.appear_then_click(self.I_HARVEST_SOUL_3, interval=1):
                continue
            # 点击'获得奖励'
            if self.ui_reward_appear_click():
                continue
            # 获得奖励
            if self.appear_then_click(self.I_UI_AWARD, interval=0.2):
                continue
            # 式神满级，是否提取物经验？确定
            if self.appear_then_click(self.I_CONFIRM, interval=1):
                continue

            if self.appear_then_click(self.I_DAILY, interval=1):
                continue
            # 领取成功： 太傻逼了收取结界奖励游戏里面居然没有加上限制
            if self.appear_then_click(self.I_SUCCESS_CLAIMED, interval=1):
                continue
            if self.appear_then_click(self.I_SKIP):# 万花牌跳过
                continue
            if self.appear_then_click(self.I_LOGIN_RED_CLOSE, interval=1):# 万花牌X
                continue
            # 一键完成
            if count_success >= 3:
                logger.info(f'Click complete tasks {count_success} times')
                break
            if self.appear_then_click(self.I_COMPLETE_TASKS, interval=2.3):
                count_success += 1
                continue
        return True
