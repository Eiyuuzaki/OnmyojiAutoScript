# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from datetime import datetime, time, timedelta
from enum import Enum
from pydantic import BaseModel, ValidationError, validator, Field

from tasks.Component.config_base import TimeDelta

class FriendInvitation(str, Enum):
    '''
    协作
    '''
    ACCEPT = 'accept'
    REJECT = 'reject'
    ONLY_JADE = 'only_jade'  # 仅接受勾玉邀请
    JADE_AND_FOOD = 'jade_and_food' # 勾协+粮协
    IGNORE = 'ignore'

class WhenNetworkAbnormal(str, Enum):
    '''
    网络异常弹窗（I_NETWORK_ABNORMAL）的处理策略
    '''
    WAIT_10S = 'wait_10s'  # 等 10 秒后继续，历史默认值
    WAIT_UNTIL_ONLINE = 'wait_until_online'  # 阻塞等待外网恢复（推荐）
    RESTART = 'restart'  # 立刻重启游戏
    DO_NOTHING = 'do_nothing'  # 不处理，交给设备层卡死检测

class WhenNetworkError(str, Enum):
    '''
    "需要重新连接服务器"（I_NETWORK_ERROR / 正在连接服务器）的处理策略
    '''
    RESTART = 'restart'
    WAIT_UNTIL_ONLINE = 'wait_until_online'

# 也可以是左边的邀请什么的
class Emergency(BaseModel):
    friend_invitation: FriendInvitation = Field(default=FriendInvitation.ACCEPT,description='friend_invitation_help')
    # invitation_detect_interval: int = Field(default=5, description='invitation_detect_interval_help')
    when_network_abnormal: WhenNetworkAbnormal = Field(default=WhenNetworkAbnormal.WAIT_10S, description='when_network_abnormal_help')
    when_network_error: WhenNetworkError = Field(default=WhenNetworkError.RESTART, description='when_network_error_help')
    # 断网后最长等待多少时间（选择 wait_until_online 时生效）
    network_wait_timeout: TimeDelta = Field(default=timedelta(minutes=15), description='network_wait_timeout_help')
    # 断网轮询外网的间隔（秒）
    network_check_interval: int = Field(default=5, ge=1, le=600, description='network_check_interval_help')
    # 调度子进程异常退出后自动拉起
    auto_restart_script: bool = Field(default=True, description='auto_restart_script_help')
    home_client_clear: bool = Field(default=True, description='home_client_clear_help')


