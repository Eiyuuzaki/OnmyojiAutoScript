# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
"""全局网络可用性探测。

断网（例如路由器深夜重启）时，OAS 原先只有设备层 300 秒卡死检测兜底，
再叠加登录 2 次重试，最终以 RequestHumanTakeover 退出整个调度进程。
这里提供一个统一的探测入口，供 BaseTask / 登录流程 / 调度器共用。

为什么直连 IP 而不是域名：路由器刚恢复时链路通常先通、DNS 往往还没好，
用域名判断会把"其实已经能连"误判成"还没网"。
"""
import socket
import time

from module.logger import logger

# 阿里 DNS / 腾讯 DNS / 114 DNS：任一可建立 TCP 连接即认为外网可用
PROBE_TARGETS = (
    ('223.5.5.5', 443),
    ('119.29.29.29', 443),
    ('114.114.114.114', 53),
)

# 探测结果缓存：BaseTask.screenshot() 每帧都会调用，不能每次都开 socket
_CACHE_SECONDS = 2.0
_cache_result = True
_cache_time = 0.0


def _probe(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_online(timeout: float = 3.0, use_cache: bool = True) -> bool:
    """外网是否可用。

    Args:
        timeout: 单个探测目标的连接超时（秒）。
        use_cache: 是否使用 2 秒缓存，避免高频调用拖慢截图。

    Returns:
        bool: True 表示外网可用。
    """
    global _cache_result, _cache_time

    now = time.monotonic()
    if use_cache and now - _cache_time < _CACHE_SECONDS:
        return _cache_result

    for host, port in PROBE_TARGETS:
        if _probe(host, port, timeout):
            _cache_result = True
            _cache_time = now
            return True

    if _cache_result:
        logger.warning('Network probe failed, assume offline')
    _cache_result = False
    _cache_time = now
    return False


def wait_until_online(timeout: float = 900, interval: float = 5) -> bool:
    """阻塞等待外网恢复。

    Args:
        timeout: 最长等待秒数，<=0 表示不限时长。
        interval: 轮询间隔（秒）。

    Returns:
        bool: True 表示已恢复，False 表示等待超时。
    """
    if is_online(use_cache=False):
        return True

    interval = max(1.0, float(interval))
    deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
    logger.warning('Network is offline, waiting for recovery')

    waited = 0.0
    next_report = 60.0
    while 1:
        time.sleep(interval)
        waited += interval
        if is_online(use_cache=False):
            logger.info(f'Network recovered after {waited:.0f}s')
            _reset_cache()
            return True
        if deadline is not None and time.monotonic() >= deadline:
            logger.error(f'Network still offline after {waited:.0f}s')
            return False
        if waited >= next_report:
            logger.warning(f'Still waiting for network, elapsed {waited:.0f}s')
            next_report += 60.0


def _reset_cache() -> None:
    global _cache_result, _cache_time
    _cache_result = True
    _cache_time = time.monotonic()
