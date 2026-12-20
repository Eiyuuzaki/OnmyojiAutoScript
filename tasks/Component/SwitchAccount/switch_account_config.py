import time

from pydantic import Field, BaseModel

from module.logger import logger

from tasks.Component.config_base import DateTime


_account_match_warning_times = {}


def _warn_ambiguous_account_match(candidate, ocr_text):
    key = (candidate, ocr_text)
    now = time.monotonic()
    last_warning = _account_match_warning_times.get(key)
    if last_warning is not None and now - last_warning < 600:
        return
    _account_match_warning_times[key] = now
    logger.warning(
        f'Ambiguous bare account OCR match: '
        f'{candidate!r} vs {ocr_text!r}')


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
        # 边界规则：邮箱按「本地部分完全相同 + 域名相同」判定，本地
        # 部分不做前缀匹配，避免 player1 误匹配 player12；域名允许
        # OCR 尾部截断形态（真前缀且含 '.'、长度>=4，如 163.c）
        if not isinstance(candidate, str) or not candidate:
            return False
        candidate = candidate.strip()
        if not candidate:
            return False
        if ocr_text == candidate:
            return True
        if '@' not in candidate:
            # 裸账号配置（无域名）：本地部分全等之外，分隔符后的剩余段须
            # 符合邮箱域名形态（OCR 把 '@' 误读为分隔符的情形；首 label
            # 至少 2 字符挡 player-x.com，末 label 允许 1 字符截断容忍
            # OCR 尾部截断如 163.c），否则 player 会误匹配
            # player_2/player-x/player.b。裸账号不携带
            # 域名信息，不同域名同本地部分在此不可区分，歧义消解依赖
            # 调用方的 distinct 检查（login_account 已有）。
            def _looks_like_email_domain(domain):
                if not isinstance(domain, str):
                    return False
                labels = domain.split('.')
                return (
                    len(labels) >= 2
                    and all(
                        label
                        and all(
                            char.isascii()
                            and (char.isalnum() or char in '.-')
                            for char in label
                        )
                        for label in labels
                    )
                    and labels[-1].isalpha()
                    and len(labels[-1]) >= 1
                    and len(labels[0]) >= 2
                )

            if '@' in ocr_text:
                local_part, domain = ocr_text.split('@', 1)
                if local_part != candidate:
                    return False
                if not _looks_like_email_domain(domain):
                    _warn_ambiguous_account_match(candidate, ocr_text)
                    return False
                return True
            local_chars = []
            for char in ocr_text:
                # 账号本地部分为 ASCII；CJK 等噪声字符应截断本地部分，
                # 而不是并入账号。
                if not (char.isascii() and char.isalnum()):
                    break
                local_chars.append(char)
            local_part = ''.join(local_chars)
            if not local_part or local_part != candidate:
                return False
            rest = ocr_text[len(candidate):]
            if not rest or not _looks_like_email_domain(rest[1:]):
                _warn_ambiguous_account_match(candidate, ocr_text)
                return False
            return True
        account_local = AccountInfo.preprocessAccount(candidate)
        if not account_local:
            return False
        domain = candidate.split('@', 1)[1]
        if not domain:
            return False

        def _domain_matches(ocr_domain, candidate_domain):
            if not isinstance(ocr_domain, str) or not isinstance(candidate_domain, str):
                return False
            # 完全相等先判：候选域名来自用户配置可信，OCR 读到一致即
            # 命中，不受下方长度门槛影响（短域名如 'x.y' 亦然）
            if ocr_domain == candidate_domain:
                return True
            if len(ocr_domain) < 4 or '.' not in ocr_domain:
                return False
            # 只容忍末标签截断（OCR 常截断行尾）；非末标签截断如
            # 'sina.c' 对 'sina.com.cn' 标签数不等一律拒绝——那可能是
            # 另一个真实域名，放宽会把账号串到别人头上，宁可漏配走人工
            ocr_labels = ocr_domain.split('.')
            candidate_labels = candidate_domain.split('.')
            if len(ocr_labels) != len(candidate_labels):
                return False
            if ocr_labels[:-1] != candidate_labels[:-1]:
                return False
            return (
                ocr_labels[-1] == candidate_labels[-1]
                or (
                    len(ocr_labels[-1]) >= 1
                    and candidate_labels[-1].startswith(ocr_labels[-1])
                    and ocr_labels[-1] != candidate_labels[-1]
                )
            )

        if '@' in ocr_text:
            ocr_local, ocr_domain = ocr_text.split('@', 1)
            return (ocr_local == account_local
                    and _domain_matches(ocr_domain, domain))
        # OCR 常把 '@' 误识别成其它符号：本地部分后紧跟单个非字母数字分隔符
        if ocr_text == account_local:
            return True
        if not ocr_text.startswith(account_local):
            return False
        rest = ocr_text[len(account_local):]
        if not rest or (rest[0].isascii() and rest[0].isalnum()):
            return False
        return _domain_matches(rest[1:], domain)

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