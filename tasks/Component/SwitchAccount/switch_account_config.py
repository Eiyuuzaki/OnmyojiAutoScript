from pydantic import Field, BaseModel

from tasks.Component.config_base import DateTime


class AccountInfo(BaseModel):
    """
        character:   角色名字
        svr:         角色所在服务器
        account:     账号
        appleOrAndroid:  角色所属平台 安卓/苹果(可选)
                False           Apple
                True            Android
    """
    character: str = Field(default="", description='character_help')
    svr: str = Field(default="", description="svr_help")
    account: str = Field(default="", description="account_help")
    # 为防止ocr出错 暂定格式 字符串以#分割
    account_alias: str = Field(default="", description="account_alias_help")
    apple_or_android: bool = Field(default=True, description="apple_or_android_help")
    # 上一次执行成功的时间 ,防止出错时重复登录浪费时间
    last_complete_time: DateTime = Field(default=DateTime.fromisoformat("2023-01-01 00:00:00"), description="last_complete_time_help")

    def is_account_alias(self, ocr_account):
        # 空账号/空 OCR 结果直接拒绝：空字符串是任意文本的前缀，
        # 不拦截会把列表第一个 OCR 结果误判为目标账号
        if not self.account or not ocr_account:
            return False
        if not isinstance(ocr_account, str):
            return False
        ocr_text = ocr_account.strip()
        if not ocr_text:
            return False

        candidates = [self.account]
        if self.account_alias:
            candidates.extend(
                alias for alias in self.account_alias.split('#') if alias
            )
        return any(
            self._match_account_text(candidate, ocr_text)
            for candidate in candidates
        )

    @staticmethod
    def _match_account_text(candidate, ocr_text):
        # 边界规则：邮箱只按「本地部分完全相同 + 域名完全相同」判定，
        # 不做前缀匹配，避免 player1 误匹配 player12 或别的域名
        if not isinstance(candidate, str) or not candidate:
            return False
        candidate = candidate.strip()
        if not candidate:
            return False
        if ocr_text == candidate:
            return True
        if '@' not in candidate:
            # 裸账号配置（无域名）：OCR 文本的本地部分与 candidate 全等即匹配。
            # 本地部分取 '@' 前段；无 '@' 时取首个非字母数字分隔符前段
            #（分隔符误读容错，与邮箱分支同口径）。全等判定，player1 不匹配 player12。
            if '@' in ocr_text:
                local_part = ocr_text.split('@', 1)[0]
            else:
                local_chars = []
                for char in ocr_text:
                    if not char.isalnum():
                        break
                    local_chars.append(char)
                local_part = ''.join(local_chars)
            return bool(local_part) and local_part == candidate
        account_local = AccountInfo.preprocessAccount(candidate)
        if not account_local:
            return False
        domain = candidate.split('@', 1)[1]
        if not domain:
            return False
        if '@' in ocr_text:
            ocr_local, ocr_domain = ocr_text.split('@', 1)
            return ocr_local == account_local and ocr_domain == domain
        # OCR 常把 '@' 误识别成其它符号：本地部分后紧跟单个非字母数字分隔符
        if ocr_text == account_local:
            return True
        if not ocr_text.startswith(account_local):
            return False
        rest = ocr_text[len(account_local):]
        if len(rest) != len(domain) + 1:
            return False
        if rest[0].isalnum():
            return False
        return rest[1:] == domain

    @staticmethod
    def preprocessAccount(account: str):
        """
            预处理账号信息 便于比对
            邮箱账号        去除@后面的部分 防止@被识别为其他
        @param account:
        @type account:
        @return:
        @rtype:
        """
        return account.split('@')[0]

    def is_valid(self):
        return self.character!="" and self.character is not None