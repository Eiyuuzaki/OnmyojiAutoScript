# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from pydantic import BaseModel, Field

from tasks.Component.config_scheduler import Scheduler
from tasks.Component.config_base import ConfigBase

class KittyShopConfig(BaseModel):
    kitty_attempts: int = Field(default=1, ge=0, description='kitty_attempts_help')
    kitty_quit_when_finished: bool = Field(default=False, description='kitty_quit_when_finished_help')
    # farming 硬上限（秒）：仅防动画型卡死无限重置无进展计时，
    # 正常 farming 时长远小于 7200；下限 600 防误填过小误杀正常等待
    farming_hard_cap_seconds: int = Field(default=7200, ge=600, description='farming_hard_cap_seconds_help')


class KittyShop(ConfigBase):
    scheduler: Scheduler = Field(default_factory=Scheduler)
    kitty_shop_config: KittyShopConfig = Field(default_factory=KittyShopConfig)