# This Python file uses the following encoding: utf-8
"""活动/每日任务接口：读客户端任务进度并自动判定完成。

路由：
  GET /activity/{config_name}  每日任务 + 悬赏封印 + 活动任务
"""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter
from module.logger import logger

from module.memory.daily_task_reader import DailyTaskReader
from module.memory.bridge import FridaServerManager, MemoryBridge
from module.server.device_router import _read_config_device
from module.server.adb_util import adb_try_connect

activity_app = APIRouter()

CACHE_TTL = 30.0

_lock = threading.RLock()
_bridges: dict[str, MemoryBridge] = {}
_cache: dict[str, tuple[float, dict]] = {}


def _resolve_device(config_name: str) -> tuple[str | None, str | None]:
    device = _read_config_device(config_name)
    serial = str(device.get('serial', '') or '')
    package = str(device.get('package_name', '') or '')
    if serial in ('', 'auto'):
        serial = None
    if package in ('', 'auto'):
        package = None
    return serial, package


_LIVE_ROLE_SCRIPT = """
import base64, json
_res = {}
import Globals as _g
_p = _g.player1
_res['avatar_id'] = str(getattr(_p, 'id', '') or '')
_res['server_id'] = str(getattr(_p, 'server_id', '') or '')
_res['name'] = str(getattr(_p, 'name', '') or '')
_res['level'] = int(getattr(_p, 'level', 0) or 0)
try:
    import userinfomgr
    _d = userinfomgr.ServerManager.m_instance.getServerDefineByServerID(
        int(_res['server_id'] or 0))
    _res['server_show_name'] = str(_d.get('showName')) if hasattr(_d, 'get') else ''
except Exception:
    _res['server_show_name'] = ''
__OUT__ = base64.b64encode(json.dumps(_res, ensure_ascii=False, default=str)
                           .encode('utf-8', 'surrogatepass')).decode('ascii')
"""


def _read_live_role(bridge) -> dict:
    """读游戏内当前登录角色（活动数据的真实归属者）。"""
    import base64 as _b64
    import json as _json
    import uuid as _uuid
    var = f'_live_{_uuid.uuid4().hex[:8]}'
    try:
        bridge.exec(_LIVE_ROLE_SCRIPT.replace('__OUT__', var))
        raw = bridge.eval(var)
        if raw and raw not in ('__ERR__', 'None'):
            data = _json.loads(_b64.b64decode(raw).decode('utf-8', 'replace'))
            data['role_key'] = f"{data.get('avatar_id', '')}@{data.get('server_id', '')}"
            return data
    except Exception as exc:
        logger.warning(f'[activity] 登录角色读取失败: {exc}'[:140])
    return {}


class DeviceOfflineError(RuntimeError):
    """模拟器离线：快速失败，避免 ensure_running 在 adb 上长时间等待。"""


def _device_online(serial: str | None, timeout: float = 3.0) -> tuple[bool, str | None]:
    """快速检查 adb 是否有在线设备；返回 (是否在线, 在线序列号)。

    目标 serial 不在线且是 TCP 形态时，先 adb connect 自愈一次再重查
    ——覆盖模拟器重启后 adb 桥未注册的场景（此前需手动 connect）。
    """
    import subprocess

    import adbutils

    try:
        adb = adbutils.adb_path()
    except Exception:
        adb = 'adb'

    def _query() -> list:
        try:
            proc = subprocess.run([adb, 'devices'], capture_output=True, text=True,
                                  timeout=timeout)
            out = proc.stdout or ''
        except Exception:
            return []
        return [line.split()[0] for line in out.splitlines()
                if len(line.split()) >= 2 and line.split()[1] == 'device']

    online = _query()
    if serial and serial not in online:
        # 自愈：connect 后重查一次
        adb_try_connect(serial, timeout=max(timeout, 8.0))
        online = _query()

    if not online:
        return False, []
    if serial:
        return serial in online, online
    return True, online


def _ensure_bridge(config_name: str) -> MemoryBridge:
    with _lock:
        old = _bridges.get(config_name)
        if old is not None:
            try:
                if old.eval('1') == '1':
                    return old
            except Exception:
                pass
            try:
                old.close()
            except Exception:
                pass
            _bridges.pop(config_name, None)

        serial, package = _resolve_device(config_name)
        # 模拟器离线时 ensure_running / connect 会在 adb 上长时间等待
        # （界面侧表现为"读取中"卡十几秒）。先做一次 3 秒内的存活检查。
        online, online_serial = _device_online(serial)
        if not online:
            raise DeviceOfflineError('模拟器离线（未检测到在线设备）')
        if serial is None:
            # adb 上可能挂着其它设备（如手机无线调试）——serial=auto 时只认
            # 模拟器形态的 serial，否则会抓错设备（比如手机）去装 frida-server。
            import re as _re
            emulators = [d for d in online_serial
                         if _re.match(r'^(127\.0\.0\.1:\d+|emulator-\d+)$', d)]
            if not emulators:
                raise DeviceOfflineError(
                    '未检测到模拟器（在线设备：' + ', '.join(online_serial) + '）')
            serial = emulators[0]
        try:
            FridaServerManager(device_serial=serial).ensure_running()
        except Exception as exc:
            logger.warning(f'[activity] frida-server 拉起失败（继续尝试连接）: {exc}')

        bridge = MemoryBridge(device_serial=serial, package=package).connect()
        _bridges[config_name] = bridge
        return bridge


@activity_app.get('/activity/{config_name}')
def activity_tasks(config_name: str, force: bool = False) -> dict[str, Any]:
    """每日任务/悬赏封印/活动任务（带完成判定）。"""
    with _lock:
        cached = _cache.get(config_name)
        if cached and not force and time.time() - cached[0] < CACHE_TTL:
            return cached[1]

    try:
        bridge = _ensure_bridge(config_name)
        data = DailyTaskReader(bridge).read_tasks()
        live = _read_live_role(bridge)
        result: dict[str, Any] = {'success': True, 'config_name': config_name,
                                  'live_role': live, **data}
    except Exception as exc:
        if isinstance(exc, DeviceOfflineError):
            logger.info(f'[activity] 设备离线，快速失败：{config_name}')
        else:
            logger.exception(f'[activity] 读取失败 {config_name}')
        result = {
            'success': False,
            'config_name': config_name,
            'error': str(exc) if isinstance(exc, DeviceOfflineError)
            else f'读取失败：{exc}',
            'hint': '需要游戏运行且已进入主界面（内存桥依赖游戏内嵌解释器）',
        }

    with _lock:
        _cache[config_name] = (time.time(), result)
    return result
