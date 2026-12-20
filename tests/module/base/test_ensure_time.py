# MF-A 回归测试：ensure_time 连字符区间解析。
# 纯函数测试，只写不跑——待 Rin/NAS 在 OAS 运行环境执行（依赖 cv2/PIL/numpy）。
import pytest

pytest.importorskip("cv2")
pytest.importorskip("PIL")
pytest.importorskip("numpy")

from module.base.utils.utils import ensure_time


@pytest.mark.parametrize("spec", ["10-30", "10 - 30", "10,30", "10, 30", "30-10"])
def test_range_specs_sample_within_bounds(spec):
    for _ in range(50):
        value = ensure_time(spec)
        assert 10 <= value <= 30


def test_float_range():
    for _ in range(50):
        value = ensure_time("0.5-1.5")
        assert 0.5 <= value <= 1.5


@pytest.mark.parametrize("spec,expected", [("5", 5), (" 5 ", 5), ("+5", 5), ("1.5", 1.5), ("0", 0)])
def test_single_number(spec, expected):
    assert ensure_time(spec) == expected


@pytest.mark.parametrize("spec", [
    "abc5xyz", "-5", "10--30", "10,-30", "10-30-50", "10,", "", "1.2.3", "10-", "-", "1 0x",
])
def test_invalid_specs_raise(spec):
    with pytest.raises(ValueError):
        ensure_time(spec)


def test_tuple_bounds():
    for _ in range(50):
        assert 10 <= ensure_time((10, 30)) <= 30
        assert 10 <= ensure_time((30, 10)) <= 30


@pytest.mark.parametrize("spec", [(-1, 5), (10, -30)])
def test_negative_tuple_raises(spec):
    with pytest.raises(ValueError):
        ensure_time(spec)


def test_non_string_passthrough():
    assert ensure_time(7) == 7
    assert ensure_time(2.5) == 2.5


def test_leading_dot_single():
    assert ensure_time(".5") == 0.5
    assert ensure_time("+.5") == 0.5
    assert ensure_time("5.") == 5


def test_leading_dot_negative_raises():
    with pytest.raises(ValueError):
        ensure_time("-.5")


def test_leading_dot_range():
    for _ in range(50):
        assert 0.5 <= ensure_time(".5-1.5") <= 1.5
        assert 0.5 <= ensure_time(".5,.75") <= 0.75


@pytest.mark.parametrize("spec", [".", ".5-", "-."])
def test_dot_garbage_raises(spec):
    with pytest.raises(ValueError):
        ensure_time(spec)
