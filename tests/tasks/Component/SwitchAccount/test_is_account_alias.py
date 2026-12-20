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
    # 裸账号配置（无域名）：OCR 本地部分全等且域名形态合法时匹配
    info = _info(account="player1")
    assert info.is_account_alias("player1@163.com") is True
    assert info.is_account_alias("player12@163.com") is False
    assert info.is_account_alias("player1#163.com") is True  # '@' 误读为分隔符
    assert info.is_account_alias("player1") is True
    assert info.is_account_alias("player12") is False
    assert info.is_account_alias("player1@qq.com") is True
    assert info.is_account_alias("") is False


@pytest.mark.parametrize("candidate,ocr,expected", [
    ("x@sina.com.cn", "x@sina.com", False),
    ("x@sina.com", "x@sina.com.cn", False),
    ("player@163.com", "player@163.c", True),
    ("a@mail.163.com", "a@163.com", False),
    ("player", "player1.163.com", False),
])
def test_domain_label_boundaries(candidate, ocr, expected):
    assert _info(account=candidate).is_account_alias(ocr) is expected


@pytest.mark.parametrize("ocr", [
    "player_2",
    "player-x",
    "player.b",
])
def test_bare_account_rejects_non_domain_suffix(ocr):
    # 分隔符后剩余段不像邮箱域名：歧义拒绝，不得误命中
    info = _info(account="player")
    assert info.is_account_alias(ocr) is False


def test_bare_account_requires_domain_shape():
    info = _info(account="player1")
    assert info.is_account_alias("player1@163") is False
    assert info.is_account_alias("player1#163.com") is True


def test_empty_account_never_matches():
    assert _info(account="").is_account_alias("player1@163.com") is False


def test_bare_account_domain_label_boundaries_and_truncation():
    info = _info(account="player")
    assert info.is_account_alias("player-x.com") is False
    assert info.is_account_alias("player@x.com") is False
    assert info.is_account_alias("player@qq.com") is True

    bare_info = _info(account="player1")
    assert bare_info.is_account_alias("player1@163.c") is True
    assert bare_info.is_account_alias("player1@163.co") is True
    assert bare_info.is_account_alias("player12@163.com") is False
    assert bare_info.is_account_alias("player1@163.c0") is False


def test_email_account_domain_truncation_boundaries():
    info = _info()
    assert info.is_account_alias("player1@163.c") is True
    assert info.is_account_alias("player1@163.co") is True
    assert info.is_account_alias("player1@163x.com") is False
    assert info.is_account_alias("player1@163.com.cn") is False
    assert info.is_account_alias("player12@163.c") is False


def test_email_account_domain_label_boundaries_and_separator():
    info = _info(account="x@sina.com.cn")
    # 非末标签截断：标签数不等一律拒绝
    assert info.is_account_alias("x@sina.c") is False
    assert info.is_account_alias("x@sina.com") is False
    assert info.is_account_alias("x@sina.com.cn") is True
    # 末标签截断容忍
    assert _info(account="x@sina.com").is_account_alias("x@sina.co") is True
    # 短域名完全相等命中（相等判断先于长度门槛，经分隔符路径触发）
    assert _info(account="a@x.y").is_account_alias("a#x.y") is True
    # 分隔符放宽：'@' 误识别为非字母数字字符
    assert info.is_account_alias("x#sina.com.cn") is True
    assert _info(account="player1@sina.com.cn").is_account_alias(
        "player1#sina.com.cn") is True
    # 本地部分后直接跟字母数字（无分隔符）不命中
    assert _info(account="player1@sina.com.cn").is_account_alias(
        "player1x@sina.com.cn") is False
    assert info.is_account_alias("x.y") is False


def test_email_account_separator_domain_truncation():
    assert _info().is_account_alias("player1©163.c") is True
