# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import os
from time import sleep
from random import randint
from paho.mqtt import client as mqtt_client

broker = 'v96bb091.ala.cn-hangzhou.emqxsl.cn'
port = 8883
topic = 'python/mqtt'
client_id = f'python-mqtt-{randint(0, 1000)}'
# 如果 broker 需要鉴权，从环境变量读取用户名密码
username = os.environ.get('MQTT_USERNAME')
password = os.environ.get('MQTT_PASSWORD')

def connect_mqtt():
    if not username or not password:
        raise RuntimeError('请设置 MQTT_USERNAME 和 MQTT_PASSWORD 后连接 MQTT')
    def on_connect(client, userdata, flags, rc):
        if rc == 0:
            print("Connected to MQTT Broker!")
        else:
            print("Failed to connect, return code %d\n", rc)

    # Set Connecting Client ID
    client = mqtt_client.Client(client_id)
    client.tls_set(ca_certs='./emqxsl-ca.crt')
    client.username_pw_set(username, password)
    client.on_connect = on_connect
    client.connect(broker, port)
    return client

def subscribe(client: mqtt_client):
    def on_message(client, userdata, msg):
        print(f"Received `{msg.payload.decode()}` from `{msg.topic}` topic")

    client.subscribe(topic=topic, qos=0)
    client.on_message = on_message


def publish(client, max_messages: int = 10):
    if not isinstance(max_messages, int) or max_messages < 0:
        raise ValueError('max_messages 必须为非负整数')
    msg_count = 0
    while msg_count < max_messages:
        sleep(1)
        msg = f"messages: {msg_count}"
        result = client.publish(topic, msg)
        # 兼容 paho 不同版本：优先 .rc 属性，其次下标访问
        status = getattr(result, 'rc', None)
        if status is None:
            try:
                status = result[0]
            except Exception:
                status = None
        if status == 0:
            print(f"Send `{msg}` to topic `{topic}`")
        else:
            print(f"Failed to send message to topic {topic} {status}")
        msg_count += 1

def on_message(client, userdata, msg):
    print(f"Received `{msg.payload.decode()}` from `{msg.topic}` topic")

def run(max_messages: int = 10):
    client = connect_mqtt()
    client.loop_start()
    try:
        publish(client, max_messages=max_messages)
    finally:
        client.disconnect()
        client.loop_stop()



if __name__ == '__main__':
    if not username or not password:
        raise SystemExit('请设置 MQTT_USERNAME 和 MQTT_PASSWORD 后运行示例')
    run()

