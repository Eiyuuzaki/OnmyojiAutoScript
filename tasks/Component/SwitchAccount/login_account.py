import copy
import time

import cv2
from module.atom.click import RuleClick
from module.atom.gif import RuleGif
from module.atom.image import RuleImage
from module.atom.ocr import RuleOcr
from module.base.timer import Timer
from module.exception import GameStuckError
from module.logger import logger
from tasks.Component.SwitchAccount.assets import SwitchAccountAssets
from tasks.Component.SwitchAccount.switch_account_config import AccountInfo
from tasks.Restart.assets import RestartAssets
from tasks.base_task import BaseTask


class LoginAccount(BaseTask, SwitchAccountAssets):

    def get_svr_name(self):
        self.screenshot()
        ocrRes = self.O_SA_LOGIN_FORM_SVR_NAME.ocr(self.device.image)
        return ocrRes

    def switch_svr(self, svrName: str):
        """
            需保证账号已登录 且处于登录界面
        @param svrName:
        @type svrName:
        """
        # keyword 只写局部副本，不污染共享 OCR 规则
        svr_name_rule = copy.copy(self.O_SA_LOGIN_FORM_SVR_NAME)
        svr_name_rule.keyword = svrName
        if self.ocr_appear(svr_name_rule):
            return True
        self.ui_click(self.C_SA_LOGIN_FORM_SWITCH_SVR_BTN, self.I_SA_CHECK_SELECT_SVR_1, 1.5)
        # 展开底部角色列表,显示角色所属服务器
        self.screenshot()
        if self.appear(self.I_SA_CHECK_SELECT_SVR_1) and (not self.appear(self.I_SA_CHECK_SELECT_SVR_2)):
            self.click(self.O_SA_SELECT_SVR_CHARACTER_LIST)

        found = False
        found_area = None
        lastSvrList: tuple = ()
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            # 图像预处理只用局部变量，不写回 device.image 污染后续识别
            image = self.device.image.copy()
            # 灰度图
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            ret, image = cv2.threshold(image, 100, 255, cv2.THRESH_BINARY)
            image = abs(255 - image)

            # RGB图
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)

            ocrRes = self.O_SA_SELECT_SVR_SVR_LIST.detect_and_ocr(image)
            # 受限于图像识别文字准确率,此处对识别结果与实际服务器名字 进行检查 字重合度大于阈值 就认为查找成功
            thresh = 0.5
            ocrSvrList = [res.ocr_text for res in ocrRes]
            for index, ocrSvrName in enumerate(ocrSvrList):
                if len(ocrSvrName) < 3:
                    continue
                tmp = set(svrName).intersection(set(ocrSvrName))
                if len(tmp) > max(len(svrName), len(ocrSvrName)) * thresh:
                    logger.info("found svr %s which is similar with %s", ocrSvrName, svrName)
                    found = True
                    # 确定点击位置（只记录坐标，不写共享规则 area）
                    box = ocrRes[index].box
                    found_area = [self.O_SA_SELECT_SVR_SVR_LIST.roi[0] + box[0][0],
                                  self.O_SA_SELECT_SVR_SVR_LIST.roi[1] + box[0][1],
                                  box[1][0] - box[0][0],
                                  box[2][1] - box[1][1]]
                    # 跳出此层for循环
                    break
            # 两次OCR结果相等表示滑动到最右侧
            if found or lastSvrList == ocrSvrList:
                break
            if timeout_timer.reached():
                logger.warning('Switch svr search timeout')
                found = False
                break
            lastSvrList = ocrSvrList
            self.swipe(self.S_SA_SVR_SWIPE_LEFT)
            time.sleep(3.5)
        if found:
            # 点击用副本承载本次 area，不写回共享规则
            svr_list_rule = copy.copy(self.O_SA_SELECT_SVR_SVR_LIST)
            svr_list_rule.area = list(found_area)
            self.click(svr_list_rule, interval=1.5)
            return True
        # 没找到 点击空白区域关闭选择服务器界面，并确认已退出选服界面
        self.click(self.C_SA_LOGIN_FORM_CANCEL_SVR_SELECT)
        self.screenshot()
        if self.appear(self.I_SA_CHECK_SELECT_SVR_1) or self.appear(self.I_SA_CHECK_SELECT_SVR_2):
            raise GameStuckError('Cannot leave select server page after switch svr failed')
        return False

    def switch_character(self, characterName: str):
        """
              需保证账号已登录 且处于登录界面
        @param characterName:
        @return:
        @rtype:
        """
        logger.info("start switch_character")
        # 改成对比是否出现 已有角色 
        self.ui_click(self.C_SA_LOGIN_FORM_SWITCH_SVR_BTN, self.O_SA_CHECK_SELECT_SVR)
        # 展开底部角色列表,显示角色所属服务器
        self.screenshot()
        expand_timer = Timer(60).start()
        while (not self.appear(self.I_SA_CHECK_SELECT_SVR_2)) and self.appear(self.I_SA_CHECK_SELECT_SVR_1):
            if expand_timer.reached():
                logger.warning('Expand character list timeout')
                self.click(self.C_SA_LOGIN_FORM_CANCEL_SVR_SELECT, interval=1.5)
                self.screenshot()
                if self.appear(self.I_SA_CHECK_SELECT_SVR_1) or self.appear(self.I_SA_CHECK_SELECT_SVR_2):
                    raise GameStuckError('Cannot leave select server page after expand timeout')
                return False
            logger.info("open svr icon")
            self.click(self.C_SA_SELECT_SVR_CHARACTER_LIST, interval=1.5)
            self.wait_until_appear(self.I_SA_CHECK_SELECT_SVR_2, False, 1)
            # self.ui_click(self.C_SA_SELECT_SVR_CHARACTER_LIST, self.I_SA_CHECK_SELECT_SVR_2, 1.5)
            self.screenshot()

        # detect_and_ocr 不使用 keyword（角色名是手动比对），不再写共享规则
        lastCharacterNameList = []
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                logger.warning('Switch character search timeout')
                break
            ocrRes = self.O_SA_SELECT_SVR_CHARACTER_LIST.detect_and_ocr(self.device.image)
            # 去除角色等级数字
            characterNameList = [ocrResItem.ocr_text.lstrip('1234567890 ([<>])【】（）《》') for ocrResItem in ocrRes]
            logger.info(characterNameList)
            ocrResBoxList = [ocrResItem.box for ocrResItem in ocrRes]
            for index, item in enumerate(characterNameList):
                if item != characterName:
                    continue
                tmp = self.O_SA_SELECT_SVR_CHARACTER_LIST
                from copy import deepcopy
                tmpClick = RuleClick(
                    roi_back=deepcopy(tmp.roi),
                    roi_front=[
                        tmp.roi[0] + ocrResBoxList[index][0][0],
                        tmp.roi[1] + ocrResBoxList[index][0][1],
                        ocrResBoxList[index][1][0] - ocrResBoxList[index][0][0],
                        ocrResBoxList[index][2][1] - ocrResBoxList[index][1][1]],
                    name="tmpClick"
                )

                # 此时 tmp 内存储的时角色名位置,而点击角色名没有反应
                # 所以需要获取到对应的服务器图标位置
                tmpClick.roi_front[1] -= 30
                self.ui_click_until_disappear(tmpClick, stop=self.I_SA_CHECK_SELECT_SVR_2,
                                              interval=3)
                logger.info("character %s found,and clicked svr icon", characterName)
                return True
            if lastCharacterNameList == characterNameList:
                break
            logger.info(f'{characterName} not found,start swipe')
            lastCharacterNameList = characterNameList
            self.swipe(self.S_SA_ACCOUNT_LIST_UP)
            # 等待滑动动画完成
            time.sleep(1.5)

        self.click(self.C_SA_LOGIN_FORM_CANCEL_SVR_SELECT, interval=1.5)
        self.screenshot()
        if self.appear(self.I_SA_CHECK_SELECT_SVR_1) or self.appear(self.I_SA_CHECK_SELECT_SVR_2):
            raise GameStuckError('Cannot leave select server page after switch character failed')
        return False

    def jump2SelectAccount(self):
        """
            跳转到切换账号页面 该页面有红色登录按钮
        @return:
        @rtype:
        """
        timeout_timer = Timer(120).start()
        while 1:
            # 每轮先截图，否则 appear 一直用旧图判断
            self.screenshot()
            if self.appear(self.I_SA_NETEASE_GAME_LOGO) and self.appear(self.I_SA_ACCOUNT_LOGIN_BTN):
                return
            if timeout_timer.reached():
                raise GameStuckError('Jump to select account page timeout')
            if self.appear_then_click(self.I_SA_SWITCH_ACCOUNT_BTN, interval=1.5):
                continue
            if self.appear(RestartAssets.I_LOGIN_16):
                self.click(self.C_SA_LOGIN_FORM_USER_CENTER, interval=1.5)
                continue

    def selectAccount(self, accountInfo: AccountInfo):
        logger.info("start selectAccount")
        # keyword 只写局部副本，不污染共享 OCR 规则
        selected_rule = copy.copy(self.O_SA_ACCOUNT_ACCOUNT_SELECTED)
        selected_rule.keyword = accountInfo.account
        list_rule = copy.copy(self.O_SA_ACCOUNT_ACCOUNT_LIST)
        list_rule.keyword = accountInfo.account
        exact_names = {accountInfo.account}
        exact_names.update(alias for alias in accountInfo.account_alias.split('#') if alias)
        # 正常情况一次就行,但防不住OCR搞幺蛾子 保险起见 多来几次吧 反正挂机不差这点
        for i in range(3):
            timeout_timer = Timer(120).start()
            while 1:
                self.screenshot()
                if timeout_timer.reached():
                    logger.warning('Select account timeout')
                    break
                if self.appear(self.I_SA_ACCOUNT_DROP_DOWN_CLOSED):
                    if self.ocr_appear(selected_rule):
                        return True
                    self.ui_click_until_disappear(self.I_SA_ACCOUNT_DROP_DOWN_CLOSED,
                                                  interval=1.5)
                    continue

                # 账号列表已打开状态
                ocrRes = list_rule.detect_and_ocr(self.device.image)
                ocr_accounts = [ocrResItem.ocr_text for ocrResItem in ocrRes]
                ocrResBoxList = [ocrResItem.box for ocrResItem in ocrRes]

                # 当前页先精确匹配（账号或别名全等），再前缀匹配；
                # 多个不同文本都满足前缀时不自动选择，避免误选同前缀账号
                target_index = None
                for index, ocr_account in enumerate(ocr_accounts):
                    if ocr_account in exact_names:
                        target_index = index
                        break
                if target_index is None:
                    prefix_matches = [index for index, ocr_account in enumerate(ocr_accounts)
                                      if accountInfo.is_account_alias(ocr_account)]
                    distinct_prefix = {ocr_accounts[index] for index in prefix_matches}
                    if len(distinct_prefix) == 1:
                        target_index = prefix_matches[0]
                    elif len(distinct_prefix) > 1:
                        logger.warning(
                            'Multiple accounts match prefix of %s: %s, skip auto select',
                            accountInfo.account, distinct_prefix)

                if target_index is not None:
                    # 点击用副本承载本次 area，不写回共享规则
                    click_rule = copy.copy(list_rule)
                    click_rule.area = [
                        list_rule.roi[0] + ocrResBoxList[target_index][0][0],
                        list_rule.roi[1] + ocrResBoxList[target_index][0][1],
                        ocrResBoxList[target_index][1][0] - ocrResBoxList[target_index][0][0],
                        ocrResBoxList[target_index][2][1] - ocrResBoxList[target_index][1][1]]
                    time.sleep(1)
                    self.click(click_rule)
                    logger.info("account [ %s ] found", accountInfo.account)
                    return True

                # 未找到该账号
                if self.appear(self.I_SA_ACCOUNT_DROP_DOWN_ADD_ACCOUNT):
                    break
                self.swipe(self.S_SA_ACCOUNT_LIST_UP, 1.5)
                time.sleep(0.5)
        logger.info("account [ %s ] not found ", accountInfo.account)
        return False

    # def loginSubmit(self, appleOrAndroid: bool):
    #     """
    #
    #     @param appleOrAndroid: 安卓平台还是苹果平台
    #     @type appleOrAndroid:   False           Apple
    #                             True            Android
    #     @return:
    #     @rtype:
    #     """
    #     self.screenshot()
    #     if not (self.appear(self.I_SA_ACCOUNT_LOGIN_BTN) and self.appear(self.I_SA_NETEASE_GAME_LOGO)):
    #         # 不在登录界面,返回失败
    #         return False
    #     self.ui_click(self.C_SA_LOGIN_FORM_LOGIN_BTN, self.I_SA_LOGIN_FORM_APPLE, 1)
    #     if appleOrAndroid:
    #         logger.info("APPLE selected")
    #         self.ui_click_until_disappear(self.I_SA_LOGIN_FORM_APPLE, 1)
    #     else:
    #         logger.info("ANDROID selected")
    #         self.ui_click_until_disappear(self.I_SA_LOGIN_FORM_ANDROID, 1)
    #     return True

    def login(self, accountInfo: AccountInfo) -> bool:
        """

        @param accountInfo:
        @type accountInfo:
        @return:    True    点击了"进入游戏"按钮
                    False   未找到相应角色
        @rtype:bool
        """
        self.screenshot()
        #
        if not (self.appear(RestartAssets.I_LOGIN_16) or self.appear(self.I_SA_NETEASE_GAME_LOGO)):
            logger.error("Unknown Page,%s %s Login Failed", accountInfo.character, accountInfo.svr)
            return False

        #
        isAccountLogon = False
        isCharacterSelected = False
        # keyword 只写局部副本，不污染共享 OCR 规则；
        # 用户中心账号只用 ocr_single（不使用 keyword），不再写共享规则
        selected_rule = copy.copy(self.O_SA_ACCOUNT_ACCOUNT_SELECTED)
        selected_rule.keyword = accountInfo.account
        timeout_timer = Timer(300).start()
        while 1:
            self.screenshot()
            if timeout_timer.reached():
                logger.error('Login state machine timeout')
                return False
            # 处于 选择服务器界面 直接点击空白区域退出该界面 进入切换账号流程
            if self.appear(self.I_SA_CHECK_SELECT_SVR_1) or self.appear(self.I_SA_CHECK_SELECT_SVR_2):
                self.click(self.C_SA_LOGIN_FORM_CANCEL_SVR_SELECT)
                continue

            # 处于选择 苹果安卓界面
            if self.appear(self.I_SA_LOGIN_FORM_APPLE):
                btn = self.I_SA_LOGIN_FORM_ANDROID if accountInfo.apple_or_android else self.I_SA_LOGIN_FORM_APPLE
                self.ui_click_until_disappear(btn)
                isAccountLogon = True
                continue
            # 处于选择账号界面
            if self.appear(self.I_SA_NETEASE_GAME_LOGO) and not self.appear(self.I_SA_LOGIN_FORM_APPLE):
                if not accountInfo.account:
                    logger.error("param account is None,cannot switch account")
                    return False
                # 当前选择账号不是account
                if not self.ocr_appear(selected_rule):
                    # 没有找到account
                    if not self.selectAccount(accountInfo):
                        self.ui_click_until_disappear(self.C_SA_LOGIN_FORM_ACCOUNT_CLOSE_BTN,
                                                      stop=self.I_SA_NETEASE_GAME_LOGO)
                        return False
                    # selectAccount 后更新图片
                    self.screenshot()
                self.ui_click(self.I_SA_ACCOUNT_LOGIN_BTN, stop=self.I_SA_LOGIN_FORM_APPLE, interval=1)
                continue
            # 在用户中心界面
            if self.appear(self.I_SA_SWITCH_ACCOUNT_BTN):
                # 如果当前已登录用户就是account
                # ocr_single 无结果契约是返回 ""，or "" 只是冗余防御
                ocrRes = self.O_SA_LOGIN_FORM_USER_CENTER_ACCOUNT.ocr_single(self.device.image) or ""
                # NOTE 由于邮箱账号@符号极易被误识别为其他,故对账号信息做预处理 便于比对
                if (accountInfo.account is None) or accountInfo.account == "" or accountInfo.is_account_alias(ocrRes):
                    logger.info("current is the account we want:ocr result %s", ocrRes)
                    isAccountLogon = True
                    self.ui_click_until_disappear(self.C_SA_LOGIN_FORM_USER_CENTER_CLOSE_BTN, interval=1,
                                                  stop=self.I_SA_SWITCH_ACCOUNT_BTN)
                    continue
                #
                if self.ui_click(self.I_SA_SWITCH_ACCOUNT_BTN, self.I_SA_NETEASE_GAME_LOGO):
                    isAccountLogon = False
                    continue
                continue
            # 在游戏登录界面 不在用户中心 不在切换账号界面
            if not (self.appear(self.I_SA_NETEASE_GAME_LOGO) or self.appear(self.I_SA_SWITCH_ACCOUNT_BTN)):
                # 判断是否已经账号登录
                if not isAccountLogon:
                    self.click(self.C_SA_LOGIN_FORM_USER_CENTER)
                    continue

                # 已登录 查找对应角色
                if not isCharacterSelected and self.switch_character(accountInfo.character):
                    isCharacterSelected = True
                    continue
                break
            continue

        # 切换角色失败 /未找到该角色
        # 尝试使用 选择服务器方式
        if isAccountLogon and not isCharacterSelected and accountInfo.svr is not None and accountInfo.svr != "":
            logger.info("try to find character with svrName %s", accountInfo.svr)
            isCharacterSelected = self.switch_svr(accountInfo.svr)
        if isAccountLogon and isCharacterSelected:
            # 成功登录账号 找到角色
            # self.ui_click_until_disappear(self.C_SA_LOGIN_FORM_ENTER_GAME_BTN, stop=RestartAssets.I_LOGIN_16)
            logger.info("character %s-%s account:%s %s login Success", accountInfo.character, accountInfo.svr,
                        accountInfo.account,
                        'Android' if accountInfo.apple_or_android else 'Apple')
            return True

        logger.error("character %s-%s account:%s %s login Failed", accountInfo.character, accountInfo.svr,
                     accountInfo.account,
                     'Android' if accountInfo.apple_or_android else 'Apple')
        return False

    def ui_click_until_disappear(self, click, interval: float = 1, stop: RuleImage | RuleGif = None):
        """
        重写原ui_click_until_disappear方法,增加stop参数
        点击一个按钮直到stop消失
        如果click为RuleOcr ,直接当作RuleClick点击,不会进行ocr识别,
        @param interval:
        @param click:
        @param stop:
        @type stop:
        @return:
        """
        if stop is None:
            if isinstance(click, (RuleImage, RuleGif, RuleOcr)):
                # 目标自身可检测：以它作为消失判定对象
                stop = click
            else:
                # 纯坐标点击规则无从判定消失：只点击一次（appear(None) 会抛 AttributeError）
                self.click(click, interval=interval)
                return
        timeout_timer = Timer(120).start()
        while 1:
            self.screenshot()
            if not self.appear(stop):
                break
            if timeout_timer.reached():
                raise GameStuckError(f'Wait for {stop} to disappear timeout')
            if isinstance(click, RuleImage) or isinstance(click, RuleGif):
                self.appear_then_click(click, interval=interval)
                continue
            elif isinstance(click, RuleClick):
                self.click(click, interval=interval)
                continue
            elif isinstance(click, RuleOcr):
                self.click(click)
                continue
