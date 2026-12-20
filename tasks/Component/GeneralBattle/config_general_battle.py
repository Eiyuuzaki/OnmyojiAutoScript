# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from enum import Enum
from pydantic import BaseModel, Field, field_validator, model_validator

from module.logger import logger

class GreenMarkType(str, Enum):
    GREEN_LEFT1 = 'green_left1'
    GREEN_LEFT2 = 'green_left2'
    GREEN_LEFT3 = 'green_left3'
    GREEN_LEFT4 = 'green_left4'
    GREEN_LEFT5 = 'green_left5'
    GREEN_MAIN = 'green_main'

class GreenMarkEnum(str, Enum):
    # 按 green_mark 指定的坐标点击
    CHOOSE = 'choose'
    # 按式神名OCR 匹配后点击
    NAME = 'name'

class GeneralBattleConfig(BaseModel):

    # 是否锁定阵容, 有些的战斗是外边的锁定阵容甚至有些的战斗没有锁定阵容的
    lock_team_enable: bool = Field(default=False, description='lock_team_enable_help')

    # 是否启动 预设队伍
    preset_enable: bool = Field(default=False, description='preset_enable_help')
    # 选哪一个预设组
    preset_group: int = Field(default=1, description='preset_group_help', ge=1, le=7)
    # 选哪一个队伍（资产只定义了 C_PRESET_TEAM_1..4）
    preset_team: int = Field(default=1, description='preset_team_help', ge=1, le=4)
    # 是否启动开启buff
    # buff_enable: bool = Field(default=False, description='buff_enable_help')
    # 是否点击觉醒Buff
    # buff_awake_click: bool = Field(default=False, description='')
    # 是否点击御魂buff
    # buff_soul_click: bool = Field(default=False, description='')
    # 是否点击金币50buff
    # buff_gold_50_click: bool = Field(default=False, description='')
    # 是否点击金币100buff
    # buff_gold_100_click: bool = Field(default=False, description='')
    # 是否点击经验50buff
    # buff_exp_50_click: bool = Field(default=False, description='')
    # 是否点击经验100buff
    # buff_exp_100_click: bool = Field(default=False, description='')

    # 是否开启绿标
    green_enable: bool = Field(default=False, description='green_enable_help')
    # 选哪一个绿标
    green_mark: GreenMarkType = Field(default=GreenMarkType.GREEN_LEFT1, description='green_mark_help')
    # 绿标按坐标还是按式神名点击
    green_mark_type: GreenMarkEnum = Field(default=GreenMarkEnum.CHOOSE, description='green_mark_type_help')
    # 绿标式神的名称
    green_mark_name: str = Field(default='', description='green_mark_name_help')

    # 是否启动战斗时随机点击或者随机滑动
    random_click_swipt_enable: bool = Field(default=False, description='random_click_swipt_enable_help')

    @field_validator('preset_team', mode='before')
    @classmethod
    def _clamp_preset_team(cls, value):
        # 旧配置允许 preset_team=5，但队伍资产只有 1-4：在字段校验前夹到 [1, 4]；
        # 非数字值原样返回，交给正常校验报错
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            number = value
        elif isinstance(value, float):
            if not value.is_integer():
                return value
            number = int(value)
        elif isinstance(value, str):
            text = value.strip()
            try:
                number = int(text)
            except ValueError:
                try:
                    parsed = float(text)
                except ValueError:
                    return value
                if not parsed.is_integer():
                    return value
                number = int(parsed)
        else:
            return value
        clamped = min(max(number, 1), 4)
        if clamped != number:
            logger.warning(
                f'preset_team value {value!r} out of range, clamped to {clamped!r}'
            )
        return clamped

    @model_validator(mode='after')
    def _check_green_mark_name(self):
        # 按式神名绿标时必须有名字，否则战斗中无 OCR 匹配目标
        if self.green_enable and self.green_mark_type == GreenMarkEnum.NAME:
            if not (self.green_mark_name or '').strip():
                raise ValueError('green_mark_name must not be empty when green_mark_type is name')
        return self


