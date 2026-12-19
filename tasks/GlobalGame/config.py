# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from enum import Enum
from pydantic import BaseModel, Field, model_validator

from module.logger import logger

from tasks.GlobalGame.config_emergency import Emergency
from tasks.Component.config_base import ConfigBase
from tasks.Component.Costume.config import CostumeConfig

class Transport(str, Enum):
    TCP = 'TCP'
    SSL_TLS = 'SSL/TLS'


class TeamFlow(BaseModel):
    enable: bool = Field(default=False, description='enable_help')
    broker: str = Field(default='', description='broker_help')
    port: int = Field(default=8883, description='port_help')
    # 默认端口 8883 是 MQTT 的 TLS 端口，默认传输方式与之对齐为 SSL/TLS，
    # 避免填了账号密码却以明文 TCP 连接（凭据明文传输且连不上 TLS 端口）
    transport: Transport = Field(default=Transport.SSL_TLS, description='transport_help')
    ca: str = Field(default='', description='ca_help')
    username: str = Field(default='', description='username_help')
    password: str = Field(default='', description='password_help')

    @model_validator(mode='after')
    def _align_transport_with_port(self):
        if self.transport == Transport.TCP and self.port == 8883:
            logger.warning('TeamFlow: port 8883 is the MQTT TLS port, '
                           'forcing transport to SSL/TLS instead of plaintext TCP')
            self.transport = Transport.SSL_TLS
        elif self.transport == Transport.TCP and (self.username or self.password):
            logger.warning('TeamFlow: credentials will be sent over plaintext TCP, '
                           'consider switching transport to SSL/TLS')
        elif self.transport == Transport.SSL_TLS and self.port == 1883:
            logger.warning('TeamFlow: port 1883 is the plaintext MQTT port, '
                           'TLS connection will likely fail, consider port 8883 or TCP transport')
        return self


class GlobalGame(BaseModel):
    emergency: Emergency = Field(default_factory=Emergency)
    costume_config: CostumeConfig = Field(default_factory=CostumeConfig)
    team_flow: TeamFlow = Field(default_factory=TeamFlow)

