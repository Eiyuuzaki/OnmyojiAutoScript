"""通知内容由渠道格式化，网络目的地由本机策略决定。"""
import ipaddress
import os
import smtplib
import socket
import ssl
import threading
import time
from concurrent.futures import Future
from contextlib import closing
from functools import partial
from urllib.parse import urlsplit

import idna
import requests
import yaml
from onepush import get_notifier
from urllib3.connection import HTTPConnection, HTTPSConnection

from module.logger import logger

CUSTOM_ENABLED_ENV = 'OAS_NOTIFY_CUSTOM_ENABLED'
CUSTOM_ALLOWED_HOSTS_ENV = 'OAS_NOTIFY_ALLOWED_HOSTS'
CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 10.0
TOTAL_TIMEOUT_SECONDS = 20.0
MAX_CUSTOM_RESPONSE_BYTES = 1024 * 1024
_DNS_SLOTS = threading.BoundedSemaphore(8)
_PROVIDER_HOSTS = {
    'bark': {'api.day.app'},
    'dingtalk': {'oapi.dingtalk.com'},
    'discord': {'discord.com', 'discordapp.com'},
    'gocqhttp': set(),
    'gotify': set(),
    'lark': {'open.feishu.cn', 'open.larksuite.com'},
    'pushdeer': {'api2.pushdeer.com'},
    'pushplus': {'www.pushplus.plus'},
    'qmsg': {'qmsg.zendee.cn'},
    'qqbot': {'bots.qq.com', 'api.sgroup.qq.com'},
    'serverchan': {'sc.ftqq.com'},
    'serverchanturbo': {'sctapi.ftqq.com'},
    'telegram': {'api.telegram.org'},
    'wechatworkapp': {'qyapi.weixin.qq.com'},
    'wechatworkbot': {'qyapi.weixin.qq.com'},
}
SUPPORTED_PROVIDERS = frozenset(_PROVIDER_HOSTS) | {'custom', 'smtp'}


class CustomNotifyError(Exception):
    pass


class CustomNotifyDisabledError(CustomNotifyError):
    pass


def custom_notifications_enabled() -> bool:
    return os.environ.get(CUSTOM_ENABLED_ENV, '').strip().lower() == 'true'


def _host_name(host: str) -> str:
    if not host or '%' in host:
        raise ValueError('invalid host')
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return idna.encode(host, uts46=True, std3_rules=True).decode('ascii').lower()


def _allowed_custom_hosts() -> set[tuple[str, int]]:
    allowed = set()
    for item in os.environ.get(CUSTOM_ALLOWED_HOSTS_ENV, '').split(','):
        item = item.strip()
        if not item or any(c in '/\\@?#' or c.isspace() or ord(c) < 32 for c in item):
            continue
        try:
            endpoint = urlsplit('//' + item)
            if endpoint.port:
                allowed.add((_host_name(endpoint.hostname), endpoint.port))
        except (ValueError, idna.IDNAError):
            continue
    return allowed


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise CustomNotifyError('通知请求超时')
    return remaining


def _lookup(host: str, port: int, deadline: float):
    # 系统解析器没有超时参数；限并发，迟到的结果不能触发连接。
    if not _DNS_SLOTS.acquire(blocking=False):
        raise CustomNotifyError('通知 DNS 解析繁忙')
    future = Future()

    def resolve():
        try:
            future.set_result(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except Exception as exc:
            future.set_exception(exc)
        finally:
            _DNS_SLOTS.release()

    try:
        threading.Thread(target=resolve, name='notify-dns', daemon=True).start()
    except RuntimeError:
        _DNS_SLOTS.release()
        raise
    try:
        return future.result(timeout=min(CONNECT_TIMEOUT_SECONDS, _remaining(deadline)))
    except Exception:
        raise CustomNotifyError('通知目标 DNS 解析失败或超时') from None


def _approved_ip(host: str, port: int, deadline: float, trusted: bool) -> str:
    addresses = []
    for item in _lookup(host, port, deadline):
        address = ipaddress.ip_address(item[4][0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if (address.is_unspecified or address.is_multicast or address.is_link_local or
                address.is_reserved or (not trusted and not address.is_global)):
            raise CustomNotifyError('通知目标地址不允许')
        addresses.append(str(address))
    if not addresses:
        raise CustomNotifyError('通知目标 DNS 无结果')
    return addresses[0]


def _endpoint(url: str, provider: str, deadline: float):
    if not isinstance(url, str) or any(c in '\\#' or ord(c) < 32 or ord(c) == 127 for c in url):
        raise CustomNotifyError('通知 URL 无效')
    parsed = urlsplit(url)
    if (parsed.scheme not in ('https', 'http') or parsed.username is not None or
            not parsed.hostname or parsed.netloc.endswith(':') or parsed.port == 0):
        raise CustomNotifyError('通知 URL 必须是无用户信息的 HTTP/HTTPS 地址')
    host = _host_name(parsed.hostname)
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    trusted = (host, port) in _allowed_custom_hosts()
    if not trusted and provider != 'custom':
        if parsed.scheme != 'https' or port != 443 or host not in _PROVIDER_HOSTS[provider]:
            raise CustomNotifyError('非官方通知目标需显式配置 OAS_NOTIFY_ALLOWED_HOSTS')
    ip = _approved_ip(host, port, deadline, trusted)
    return parsed, ip, host, port


def _bounded_response(raw, deadline: float, interrupted=None) -> requests.Response:
    if 300 <= raw.status < 400:
        raise CustomNotifyError('通知不接受重定向')
    if raw.headers.get('Content-Encoding', 'identity').lower() != 'identity':
        raise CustomNotifyError('通知不接受压缩响应')
    length = raw.headers.get('Content-Length')
    if length is not None and (not length.isdecimal() or int(length) > MAX_CUSTOM_RESPONSE_BYTES):
        raise CustomNotifyError('通知响应长度无效或超过上限')
    content = bytearray()
    while True:
        _remaining(deadline)
        chunk = raw.read(min(8192, MAX_CUSTOM_RESPONSE_BYTES + 1 - len(content)), decode_content=False)
        # 截止边界上先发生中断时，空响应也必须判为超时。
        if interrupted is not None and interrupted.is_set():
            raise CustomNotifyError('通知请求超时')
        _remaining(deadline)
        if not chunk:
            break
        content.extend(chunk)
        if len(content) > MAX_CUSTOM_RESPONSE_BYTES:
            raise CustomNotifyError('通知响应超过 1 MiB')
    # onepush 的部分渠道需要在连接释放后调用 Response.json()。
    response = requests.Response()
    response.status_code = raw.status
    response.headers.update(raw.headers)
    response._content = bytes(content)
    response._content_consumed = True
    return response


def _interrupt(sock, interrupted=None):
    if interrupted is not None:
        interrupted.set()
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        return  # 正常关闭与到期同时发生。


def _http_request(method: str, url: str, *, provider: str, deadline: float, **kwargs):
    if method.upper() not in ('GET', 'POST'):
        raise CustomNotifyError('通知仅支持 GET/POST')
    try:
        parsed, ip, host, port = _endpoint(url, provider, deadline)
        prepared = requests.Request(method.upper(), url, **kwargs).prepare()
        target = urlsplit(prepared.url)
        if (target.scheme != parsed.scheme or _host_name(target.hostname) != host or
                target.port != parsed.port or target.username is not None):
            raise CustomNotifyError('通知 URL 解析不一致')
        prepared.headers['Host'] = target.netloc
        prepared.headers['Accept-Encoding'] = 'identity'
        timeout = min(CONNECT_TIMEOUT_SECONDS, _remaining(deadline))
        # 固定审核过的数字地址，Host、TLS SNI 和证书校验仍使用原始主机名。
        if parsed.scheme == 'https':
            conn = HTTPSConnection(ip, port, timeout=timeout, server_hostname=host,
                                   cert_reqs=ssl.CERT_REQUIRED, ca_certs=requests.certs.where())
        else:
            conn = HTTPConnection(ip, port, timeout=timeout)
        with closing(conn):
            conn.connect()
            interrupted = threading.Event()
            timer = threading.Timer(_remaining(deadline), _interrupt, args=(conn.sock, interrupted))
            timer.daemon = True
            timer.start()
            try:
                conn.timeout = min(READ_TIMEOUT_SECONDS, _remaining(deadline))
                conn.request(method.upper(), prepared.path_url, body=prepared.body,
                             headers=prepared.headers, preload_content=False, decode_content=False)
                with closing(conn.getresponse()) as raw:
                    return _bounded_response(raw, deadline, interrupted)
            finally:
                timer.cancel()
    except CustomNotifyError:
        raise
    except Exception:
        raise CustomNotifyError('通知地址无效或网络请求失败') from None


def send_custom_notification(config: dict) -> requests.Response:
    if not custom_notifications_enabled():
        raise CustomNotifyDisabledError('custom 通知需在本机设置 OAS_NOTIFY_CUSTOM_ENABLED=true')
    method = str(config.get('method') or 'POST').upper()
    data = config.get('data', {})
    if not isinstance(data, dict):
        raise CustomNotifyError('custom 的 data 必须是对象')
    data = {**data, **{k: config[k] for k in ('title', 'content') if k in config}}
    datatype = str(config.get('datatype') or 'json').lower()
    if datatype not in ('json', 'data'):
        raise CustomNotifyError('custom 的 datatype 只支持 json 或 data')
    key = 'params' if method == 'GET' else datatype
    return _http_request(method, config.get('url'), provider='custom',
                         deadline=time.monotonic() + TOTAL_TIMEOUT_SECONDS, **{key: data})


class Notifier:
    def __init__(self, _config: str, enable: bool = False) -> None:
        self.config_name = ''
        self.enable = enable
        self.config = {}
        self.provider_name = None
        if not enable:
            return
        try:
            for item in yaml.safe_load_all(_config):
                if not isinstance(item, dict):
                    raise ValueError('invalid provider configuration')
                self.config.update(item)
            provider = self.config.pop('provider', None)
            if isinstance(provider, str) and provider.lower() in SUPPORTED_PROVIDERS:
                self.provider_name = provider.lower()
        except (yaml.YAMLError, ValueError, TypeError):
            self.enable = False
            logger.error('通知配置无效，未启用')

    def _send(self, config: dict):
        name = self.provider_name
        if name == 'custom':
            return send_custom_notification(config)
        if name not in SUPPORTED_PROVIDERS:
            raise CustomNotifyError('没有可用的通知渠道')
        provider = get_notifier(name)
        if name == 'smtp':
            host = _host_name(config.get('host'))
            port = int(config.get('port') or (465 if config.get('ssl') else 25))
            if (host, port) not in _allowed_custom_hosts():
                raise CustomNotifyError('SMTP 目标需显式配置 OAS_NOTIFY_ALLOWED_HOSTS')
            deadline = time.monotonic() + TOTAL_TIMEOUT_SECONDS
            _approved_ip(host, port, deadline, trusted=True)

            def _bounded_prepare_url(
                host: str,
                user: str,
                password: str,
                port: int = 0,
                ssl_flag: bool = None,
                starttls: bool = False,
                **kwargs,
            ):
                use_ssl = kwargs.get('ssl', ssl_flag)
                if use_ssl is None and port == smtplib.SMTP_SSL_PORT:
                    use_ssl = True
                timeout = min(CONNECT_TIMEOUT_SECONDS, _remaining(deadline))
                if use_ssl:
                    provider._server = smtplib.SMTP_SSL(
                        host, port, timeout=timeout, context=ssl.create_default_context()
                    )
                else:
                    provider._server = smtplib.SMTP(host, port, timeout=timeout)
                if starttls:
                    provider._server.starttls(context=ssl.create_default_context())
                try:
                    provider._server.login(user=user, password=password)
                except smtplib.SMTPException as exc:
                    provider._server.close()
                    raise ValueError(exc) from exc

            provider._prepare_url = _bounded_prepare_url
            return provider.notify(**{**config, 'host': host, 'port': port})
        if name == 'gocqhttp' and config.get('access_token'):
            config['token'] = config['access_token']
        if name == 'gotify':
            config.setdefault('message', config.get('content', ''))
        provider.request = partial(_http_request, provider=name, deadline=time.monotonic() + TOTAL_TIMEOUT_SECONDS)
        if name == 'qqbot':
            # 本机 QQ 插件的取令牌步骤直接调用 requests.post，需与发送共用策略。
            def fetch_token(appid, secret):
                response = provider.request('post', 'https://bots.qq.com/app/getAppAccessToken',
                                            json={'appId': appid, 'clientSecret': secret})
                response.raise_for_status()
                return response.json()['access_token']
            provider._fetch_token = fetch_token
        return provider.notify(**config)

    def push(self, **kwargs) -> bool:
        if not self.enable:
            return False
        config = {**self.config, **kwargs}
        config['title'] = f"{self.config_name} {config.get('title', '')}".strip()
        try:
            resp = self._send(config)
            if self.provider_name == 'smtp':
                return resp == {}
            if not isinstance(resp, requests.Response) or not 200 <= resp.status_code < 300:
                logger.warning('通知渠道返回失败')
                return False
            if self.provider_name == 'gocqhttp' and resp.json().get('status') == 'failed':
                return False
            return True
        except CustomNotifyError as exc:
            logger.warning(f'通知发送失败：{exc}')
            return False
        except Exception as exc:
            logger.error(f'通知发送异常：{type(exc).__name__}')
            return False
