# MF-L 回归测试：账号判定精确匹配（player1 / player12 矩阵）。
# 纯函数测试，只写不跑——待 Rin/NAS 在 OAS 运行环境执行。
import pytest

from tasks.Component.SwitchAccount.switch_account_config import AccountInfo


def _info(account="player1@163.com", alias=""):
    return AccountInfo(account=account, account_alias=alias)


@pytest.mark.parametrize("ocr,expected", [
    ("player1@163.com", True),    # 全等
    ("player12@163.com", False),  # 同前缀不同账号（原 bug）
    ("player1@qq.com", False),    # 域名不同
    ("player1©163.com", True),    # '@' 误读为非字母数字符号
    ("player1x163.com", False),   # '@' 误读为字母，拒绝
    ("player1", True),            # OCR 只读到本地部分
    ("player12", False),          # 本地部分不同
    ("player1@163.com ", True),   # OCR 尾随空白
    ("", False),
    (None, False),
])
def test_email_account_matrix(ocr, expected):
    assert _info().is_account_alias(ocr) is expected


def test_alias_exact_and_boundary():
    info = _info(alias="player1@163.corn#player1@163.com")
    assert info.is_account_alias("player1@163.corn") is True
    assert info.is_account_alias("player12@163.corn") is False
    assert info.is_account_alias("player1@163.com") is True


def test_bare_account_matches_local_part():
    # 裸账号配置（无域名）：OCR 本地部分全等即匹配，域名不参与判定
    info = _info(account="player1")
    assert info.is_account_alias("player1@163.com") is True
    assert info.is_account_alias("player12@163.com") is False
    assert info.is_account_alias("player1#163.com") is True  # '@' 误读为分隔符
    assert info.is_account_alias("player1") is True
    assert info.is_account_alias("player12") is False
    assert info.is_account_alias("player1@qq.com") is True
    assert info.is_account_alias("") is False


def test_empty_account_never_matches():
    assert _info(account="").is_account_alias("player1@163.com") is False
