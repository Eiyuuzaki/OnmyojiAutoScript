# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from time import sleep

import json
from random import randint
from paho.mqtt import client as mqtt_client
from threading import Event, Thread, current_thread
from queue import Empty, Queue

from tasks.GlobalGame.config import TeamFlow, Transport

from module.logger import logger
from module.base.timer import Timer


def on_message(client, userdata, msg):
    if msg.topic == 'FirstNotice':
        return
    logger.info(f"Received `{msg.payload}` from `{userdata}` ")
# ----------------------------------------------------------------------------------------------------------------------
# 使用MQTT是为了做广播，自己手撸的话太麻烦了
# 0. 所有玩家更新自己的策略后必须广播出去, 可以延迟一下
# 1. 当一个玩家启动接入网络后，会向服务器发送FirstNotice，这个时候所有的玩家都要发送一次自己的策略来给新加入的玩家来优化自己的策略
# 2. 当一个玩家退出网络后，会向服务器发送LastNotice，这个时候所有的玩家都要更新自己的策略
# ----------------------------------------------------------------------------------------------------------------------
class Mqtt:
    # 队列的结构必须是一个tuple，第一个元素是topic，第二个元素是msg
    q_publish: Queue = None

    def __init__(self, team_flow: TeamFlow):
        def on_connect(client, userdata, flags, rc):
            if rc == 0:
                logger.info("Connected to MQTT Broker!")
            elif rc == 1:
                # 协议版本错误
                logger.error(f"Connection refused - incorrect protocol version. return code: {rc}")
            elif rc == 2:
                # 无效的客户端标识
                logger.error(f"Connection refused - invalid client identifier. return code: {rc}")
            elif rc == 3:
                # 服务器不可用
                logger.error(f"Connection refused - server unavailable. return code: {rc}")
            elif rc == 4:
                # 错误的用户名或密码
                logger.error(f"Connection refused - bad username or password. return code: {rc}")
            elif rc == 5:
                # 未授权
                logger.error(f"Connection refused - not authorised. return code: {rc}")
            else:
                logger.info("Failed to connect, return code %d\n", rc)
        self.q_publish = Queue()
        self.broker = team_flow.broker
        self.port = team_flow.port
        self.protocol = team_flow.transport
        self.ca = team_flow.ca
        self.username = team_flow.username
        self.password = team_flow.password
        self.client_id = f'{self.username}-{randint(0, 1000)}'
        # 连接服务器
        self.client = mqtt_client.Client(self.client_id, clean_session=True, userdata=self)
        if self.protocol == Transport.SSL_TLS:
            self.client.tls_set(ca_certs=self.ca or None)
        self.client.username_pw_set(self.username, self.password)
        self.client.on_connect = on_connect
        self.client.on_message = on_message
        self.client.will_set(topic='LastWill', payload=json.dumps({self.username: ""}), qos=2)
        self.client.connect(self.broker, self.port)
        # 订阅主题: FirstNotice LastWill TaskStart Strategy
        self.client.subscribe(topic='FirstNotice', qos=2)
        self.client.subscribe(topic='LastWill', qos=2)
        self.client.subscribe(topic='TaskStart', qos=0)
        self.client.subscribe(topic='Strategy', qos=0)
        # publish FirstNotice
        self.publish("FirstNotice", {"type": "join"})
        # 开启一个线程来处理消息
        self.mqtt_timer = Timer(30)
        self.mqtt_timer.start()
        self._mqtt_stop_event = Event()
        self.mqtt_thread = Thread(target=self.mqtt_loop, name='mqtt_loop', daemon=True)
        self.mqtt_thread.start()



    def set_on_message(self, on_msg):
        self.client.on_message = on_msg

    def publish(self, topic: str, msg: dict) -> bool:
        """

        :param topic:
        :param msg: 必须是一个字典
        :return:
        """
        if not isinstance(msg, dict):
            logger.warning(f"Msg must be a dict, but got {type(msg)}")
            return False
        msg = {self.username: msg}
        result = self.client.publish(topic, json.dumps(msg))
        # 兼容 paho 不同版本：优先 .rc 属性，其次下标访问
        status = getattr(result, 'rc', None)
        if status is None:
            try:
                status = result[0]
            except Exception:
                status = None
        if status == 0:
            logger.info(f"Send `msg` to topic `{topic}`")
            return True
        else:
            logger.info(f"Failed to send message to topic {topic} {status}")
            return False

    def TaskStart(self, msg):
        self.publish('TaskStart', msg)

    def Strategy(self, msg):
        self.publish('Strategy', msg)

    def stop(self):
        # 置停止信号并等待循环线程退出（循环退出时断开连接）
        self._mqtt_stop_event.set()
        thread = getattr(self, 'mqtt_thread', None)
        if thread is not None and thread.is_alive() and thread is not current_thread():
            thread.join(timeout=6)
            if thread.is_alive():
                logger.error('MQTT loop thread did not stop')

    def mqtt_loop(self):
        stop_event = self._mqtt_stop_event
        try:
            while not stop_event.is_set():
                # loop 最多等待 5 秒，随后检查停止事件
                try:
                    self.client.loop(timeout=5)
                except Exception as e:
                    logger.error(e)

                if stop_event.is_set():
                    break
                if not self.mqtt_timer.reached():
                    continue
                self.mqtt_timer.reset()
                publish_strategy_msg = None
                while not stop_event.is_set():
                    try:
                        topic, msg = self.q_publish.get(block=False)
                    except Empty:
                        break
                    if topic == 'Strategy':
                        publish_strategy_msg = msg
                        continue
                    self.publish(topic, msg)
                if publish_strategy_msg and not stop_event.is_set():
                    # 先进先出，保证只发送一次最新的
                    self.publish('Strategy', publish_strategy_msg)
        finally:
            try:
                self.client.disconnect()
            except Exception:
                logger.exception('MQTT disconnect failed')





if __name__ == '__main__':
    import os

    username = os.environ.get('MQTT_USERNAME')
    password = os.environ.get('MQTT_PASSWORD')
    if not username or not password:
        raise SystemExit('请设置 MQTT_USERNAME 和 MQTT_PASSWORD 后运行示例')

    team_flow = TeamFlow()
    team_flow.broker = 'v96bb091.ala.cn-hangzhou.emqxsl.cn'
    team_flow.port = 8883
    team_flow.transport = Transport.SSL_TLS
    team_flow.ca = './config/emqxsl-ca.crt'
    team_flow.username = username
    team_flow.password = password
    mqtt = Mqtt(team_flow)
    sleep(20)


