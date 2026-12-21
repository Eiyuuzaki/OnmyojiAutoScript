# MF-N / S-BH / S-BI / S-BF 回归测试：负数上限钳制到 0、格式/业务错误区分、
# run_sequence 空段清洗、preset_team=5 迁移钳制。
# 纯函数测试，只写不跑——待 Rin/NAS 在 OAS 运行环境执行。
from datetime import timedelta
from typing import Optional

import pytest
from pydantic import BaseModel, Field, ValidationError, field_validator

from tasks.Component.BaseActivity.config_activity import GeneralClimb
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.Component.config_base import ConfigBase, TimeDelta


class _DefaultValueConfig(ConfigBase):
    # TimeDelta 格式错误走 FormatValueError 回退，必经 _default_value
    value: TimeDelta = Field(default=timedelta(seconds=5))


def _trigger_default_value_fallback():
    return _DefaultValueConfig(value="not-a-timedelta")


def test_default_value_passes_validated_data(monkeypatch):
    import functools

    from pydantic.fields import FieldInfo

    original = FieldInfo.get_default
    seen = {}

    @functools.wraps(original)
    def spy(self, *args, **kwargs):
        seen.update(kwargs)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(FieldInfo, "get_default", spy)
    cfg = _trigger_default_value_fallback()
    assert cfg.value == timedelta(seconds=5)
    assert seen.get("validated_data") == {}


def test_default_value_supports_old_get_default_signature(monkeypatch):
    from pydantic.fields import FieldInfo

    def old_signature(self, call_default_factory=False):
        return timedelta(seconds=7)

    monkeypatch.setattr(FieldInfo, "get_default", old_signature)
    cfg = _trigger_default_value_fallback()
    assert cfg.value == timedelta(seconds=7)


def test_default_value_propagates_factory_type_error(monkeypatch):
    from pydantic.fields import FieldInfo

    def boom(self, call_default_factory=False, validated_data=None):
        raise TypeError("factory boom")

    monkeypatch.setattr(FieldInfo, "get_default", boom)
    with pytest.raises(TypeError, match="factory boom"):
        _trigger_default_value_fallback()


def test_kitty_shop_farming_hard_cap_clamps_to_minimum():
    # 钳制在 ConfigBase 顶层加载路径生效，嵌套叶子同样夹取到 ge 下限
    from tasks.KittyShop.config import KittyShop

    cfg = KittyShop(kitty_shop_config={"farming_hard_cap_seconds": 100})
    assert cfg.kitty_shop_config.farming_hard_cap_seconds == 600


@pytest.mark.parametrize("kwargs,field,expected", [
    ({"ap_limit": -1}, "ap_limit", 0),       # 旧配置禁用语义：钳制到 0 而非默认 300
    ({"pass_limit": -5}, "pass_limit", 0),
    ({"boss_limit": -1}, "boss_limit", 0),
    ({"ap100_limit": -1}, "ap100_limit", 0),
    ({"ap_limit": "-1"}, "ap_limit", 0),     # 数字字符串同样钳制
    ({"ap_limit": 10}, "ap_limit", 10),      # 正常值不动
    ({"ap_limit": 0}, "ap_limit", 0),
])
def test_negative_limits_clamp_to_zero(kwargs, field, expected):
    assert getattr(GeneralClimb(**kwargs), field) == expected


def test_nested_clamp_via_parent_model():
    # ConfigModel 顶层加载时 GeneralClimb 是嵌套模型，before 校验器仍须生效
    from tasks.ActivityShikigami.config import ActivityShikigami

    cfg = ActivityShikigami(general_climb={"ap_limit": -1, "pass_limit": -2})
    assert cfg.general_climb.ap_limit == 0
    assert cfg.general_climb.pass_limit == 0


def test_bondling_limit_num_clamp():
    # MF-N 兄弟路径：BondlingConfig.limit_num 同为 ge=0，负数不得回退默认 2000
    from tasks.BondlingFairyland.config import BondlingConfig

    assert BondlingConfig(limit_num=-1).limit_num == 0


@pytest.mark.parametrize("raw,cleaned", [
    ("pass,ap,", "pass,ap"),
    ("pass,,ap", "pass,ap"),
    (" pass , ap ", "pass,ap"),
    ("pass,ap100,boss,ap", "pass,ap100,boss,ap"),
])
def test_run_sequence_empty_segments_cleaned(raw, cleaned):
    cfg = GeneralClimb(run_sequence=raw)
    assert cfg.run_sequence == cleaned
    assert cfg.run_sequence_v == cleaned.split(",")


@pytest.mark.parametrize("raw", [",,,", "", "pass,unknown"])
def test_run_sequence_still_rejects_invalid(raw):
    with pytest.raises(ValidationError):
        GeneralClimb(run_sequence=raw)


@pytest.mark.parametrize("value,expected", [(5, 4), (0, 1), (-3, 1), (3, 3), ("5", 4), (5.0, 4)])
def test_preset_team_migration_clamp(value, expected):
    assert GeneralBattleConfig(preset_team=value).preset_team == expected


def test_preset_team_non_numeric_still_rejected():
    with pytest.raises(ValidationError):
        GeneralBattleConfig(preset_team="abc")


class _Probe(ConfigBase):
    interval: TimeDelta = Field(default=timedelta(hours=1))
    guarded: int = Field(default=1)

    @field_validator("guarded")
    @classmethod
    def _business_rule(cls, v):
        if v == 13:
            raise ValueError("business rule rejection")
        return v


def test_format_error_falls_back_to_default():
    assert _Probe(interval="not-a-delta").interval == timedelta(hours=1)


def test_business_rejection_propagates():
    # S-BH：业务校验拒绝不得被静默改默认
    with pytest.raises(ValidationError):
        _Probe(guarded=13)


class _BoundsProbe(ConfigBase):
    count: int = Field(default=30, ge=1)
    interval: float = Field(default=0.3, gt=0)


def test_ge1_clamps_to_bound():
    # ge=1 字段的 0 钳制到下界 1（最近合法值），不回退默认 30
    assert _BoundsProbe(count=0).count == 1
    assert _BoundsProbe(count=-2).count == 1


def test_float_gt_falls_back_to_default_not_bound_plus_one():
    # 浮点 gt=0：0.0 钳到默认值 0.3，而不是 bound+1 的 1.0
    assert _BoundsProbe(interval=0.0).interval == 0.3
    assert _BoundsProbe(interval=-1.0).interval == 0.3
    assert _BoundsProbe(interval=0.5).interval == 0.5


class _NestedChild(ConfigBase):
    interval: TimeDelta = Field(default=timedelta(hours=2))
    factory_interval: TimeDelta = Field(
        default_factory=lambda: timedelta(hours=3))
    guarded: int = Field(default=1)

    @field_validator("guarded")
    @classmethod
    def _business_rule(cls, v):
        if v == 13:
            raise ValueError("business rule rejection")
        return v


class _NestedParent(ConfigBase):
    child: _NestedChild = Field(default_factory=_NestedChild)


class _PlainChild(BaseModel):
    # 非 ConfigBase：无 before 钳制器，范围错误须由父级 __init__ 叶子回退修复
    count: int = Field(default=30, ge=1)


class _PlainParent(ConfigBase):
    child: _PlainChild = Field(default_factory=_PlainChild)


class _OptionalParent(ConfigBase):
    child: Optional[_NestedChild] = None


def test_nested_format_error_falls_back_to_leaf_default():
    assert _NestedParent(
        child={"interval": "not-a-delta"}).child.interval == timedelta(hours=2)


def test_nested_factory_leaf_format_error_uses_factory_default():
    assert _NestedParent(
        child={"factory_interval": "bogus"}).child.factory_interval == timedelta(hours=3)


def test_nested_range_error_clamps_to_bound():
    assert _PlainParent(child={"count": 0}).child.count == 1
    assert _PlainParent(child={"count": -5}).child.count == 1


def test_nested_business_rejection_propagates():
    # 嵌套业务规则拒绝同样不得被静默改默认
    with pytest.raises(ValidationError):
        _NestedParent(child={"guarded": 13})


def test_optional_nested_format_error_falls_back():
    assert _OptionalParent(
        child={"interval": "bogus"}).child.interval == timedelta(hours=2)


def test_nested_non_dict_still_rejected():
    with pytest.raises(ValidationError):
        _NestedParent(child="not-a-dict")


def test_nested_other_fields_preserved():
    child = _NestedParent(
        child={"interval": "bogus", "guarded": 7}).child
    assert child.interval == timedelta(hours=2)
    assert child.guarded == 7


def _raise_factory_type_error():
    raise TypeError("factory boom")


class _FactoryTypeErrorConfig(ConfigBase):
    interval: TimeDelta = Field(default_factory=_raise_factory_type_error)


def test_default_factory_type_error_is_reraised():
    # S-10：default_factory 自身的 TypeError 不得被签名回退吞掉改默认值
    with pytest.raises(TypeError, match="factory boom"):
        _FactoryTypeErrorConfig(interval="bogus")
