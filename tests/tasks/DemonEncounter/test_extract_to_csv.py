# MF-C / S-F / S-G 回归测试：Extracter.parse_one 签名与分隔符兼容。
# 纯函数测试，只写不跑——待 Rin/NAS 在 OAS 运行环境执行（依赖 pandas）。
import importlib.util
import inspect
import sys
from pathlib import Path

import pytest

pytest.importorskip("pandas")

_DATA_DIR = Path(__file__).resolve().parents[3] / "tasks" / "DemonEncounter" / "data"
sys.path.insert(0, str(_DATA_DIR))
_spec = importlib.util.spec_from_file_location(
    "extract_to_csv", _DATA_DIR / "extract_to_csv.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
Extracter = _module.Extracter
parse_one = Extracter.parse_one


def test_signature_single_value_param():
    # @staticmethod 只保留 value 一个参数，self.parse_one(item) 不再 TypeError
    assert list(inspect.signature(parse_one).parameters) == ["value"]


@pytest.mark.parametrize("value,expected", [
    ("题目？------答案", ("题目", "答案")),
    ("题目？-答案", ("题目", "答案")),
    ("题目？--答案", ("题目", "答案")),
    ("题目？---答案", ("题目", "答案")),
    ("题目------答案", ("题目", "答案")),
    ("题目----答案", ("题目", "答案")),
    ("什么？是------答案", ("什么？是", "答案")),
    ("题目?----答案", ("题目", "答案")),
    ("题目？—答案", ("题目", "答案")),
])
def test_separator_forms(value, expected):
    assert parse_one(value) == expected


@pytest.mark.parametrize("value", [float("nan"), None, 123, 1.5, "", "   "])
def test_non_string_cells_return_none(value):
    assert parse_one(value) == (None, None)


@pytest.mark.parametrize("value", ["没有分隔符的文本", "a-b", "题目？答案"])
def test_no_separator_returns_none(value):
    assert parse_one(value) == (None, None)


def test_no_separator_residue_in_question_or_answer():
    question, answer = parse_one("题目？--------答案")
    assert "-" not in question
    assert not answer.startswith("-")
