# This Python file uses the following encoding: utf-8
"""绘卷棋盘接口（区服维度，按配置对应的账号服务器）。

路由：
  GET /huijuan/{config_name}        读取该配置账号所在区服的绘卷棋盘
  GET /huijuan/{config_name}/status 桥接/缓存状态（不打游戏）

数据是**实时**从运行中的游戏客户端读取的（客户端缓存了服务器下发的棋盘），
无需云服务：一个账号只能看到自己所在区服的数据，这也是客户端本身的行为。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from module.logger import logger

from module.memory.bridge import FridaServerManager, MemoryBridge
from module.memory.huijuan_reader import HuijuanReader
from module.server.device_router import _read_config_device

huijuan_app = APIRouter()

CACHE_TTL = 20.0
FAILURE_TTL = 3.0   # 读取失败的缓存时长：游戏恢复可读后尽快重试

_lock = threading.RLock()
_bridges: dict[str, MemoryBridge] = {}
_cache: dict[str, tuple[float, dict]] = {}
_refreshing: set[str] = set()


def _resolve_device(config_name: str) -> tuple[str | None, str | None]:
    """从配置里取 (serial, package)；auto/空 → None（由桥自动探测）。

    config_name 可能不是调度器（采集器按设备挂载后资产目录会出现
    "device" 这类非 config 目录名，canonical 会指过去）——读取设备
    配置失败时回落：deploy 的 ResourceDeviceSerial（本机显式配置的
    游戏设备）→ 全自动探测（多 adb 通道指向同一模拟器时会因
    "无法唯一确定"失败）。
    """
    serial: str | None = None
    package: str | None = None
    try:
        device = _read_config_device(config_name)
        serial = str(device.get('serial', '') or '')
        package = str(device.get('package_name', '') or '')
    except HTTPException:
        logger.warning(f'[huijuan] {config_name} 不是有效调度器，设备走全局配置')
    if serial in ('', 'auto'):
        serial = None
    if package in ('', 'auto'):
        package = None
    if serial is None:
        try:
            from module.server.setting import State
            global_serial = getattr(State.deploy_config, 'ResourceDeviceSerial', None)
            if global_serial:
                serial = str(global_serial)
        except Exception as e:
            logger.warning(f'[huijuan] 读取全局设备配置失败: {e}')
    return serial, package


def _ensure_bridge(config_name: str) -> MemoryBridge:
    """拿可用桥接；失效则重建。"""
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
        try:
            FridaServerManager(device_serial=serial).ensure_running()
        except Exception as exc:
            logger.warning(f'[huijuan] frida-server 拉起失败（继续尝试连接）: {exc}')

        bridge = MemoryBridge(device_serial=serial, package=package).connect()
        _bridges[config_name] = bridge
        return bridge


@huijuan_app.get('/huijuan/{config_name}')
def huijuan_board(config_name: str, force: bool = False) -> dict[str, Any]:
    """读取绘卷棋盘（区服维度）。

    游戏未运行或桥接失败时返回 success=False 与原因（前端显示"需要游戏运行"）。
    """
    with _lock:
        cached = _cache.get(config_name)
        fresh = cached and not force and time.time() - cached[0] < CACHE_TTL

    # 缓存新鲜 → 直接回
    if fresh:
        return cached[1]

    # 过期但有旧值 → 先回旧值，后台线程静默刷新（stale-while-revalidate）。
    # 内存桥一次读取 3.5s+，同步等会让每次进页面都白屏。
    if cached and not force:
        if config_name not in _refreshing:
            _refreshing.add(config_name)

            def _refresh():
                try:
                    bridge = _ensure_bridge(config_name)
                    board = HuijuanReader(bridge).read_board()
                    result: dict[str, Any] = {
                        'success': True, 'config_name': config_name, **board,
                    }
                except Exception as exc:
                    logger.warning(f'[huijuan] 后台刷新失败 {config_name}: {exc}')
                    return
                finally:
                    with _lock:
                        _refreshing.discard(config_name)
                with _lock:
                    _cache[config_name] = (time.time(), result)

            threading.Thread(target=_refresh, daemon=True).start()
        return cached[1]

    # 无旧值（首次）或 force → 同步读取
    try:
        bridge = _ensure_bridge(config_name)
        board = HuijuanReader(bridge).read_board()
        result: dict[str, Any] = {'success': True, 'config_name': config_name, **board}
    except Exception as exc:
        logger.exception(f'[huijuan] 读取失败 {config_name}')
        result = {
            'success': False,
            'config_name': config_name,
            'error': f'读取失败：{exc}',
            'hint': '需要游戏运行且已进入主界面（内存桥依赖游戏内嵌解释器）',
        }

    with _lock:
        # 失败结果只缓存 3 秒：游戏从"不可读"（战斗/读条）恢复到主界面后，
        # 下一次请求应尽快重试——缓存整个 TTL 会让前端多等 20 秒才看到新进度。
        # 成功值维持 CACHE_TTL + stale-while-revalidate 不变。
        failure = not result.get('success')
        _cache[config_name] = (time.time() - (CACHE_TTL - FAILURE_TTL if failure else 0), result)
    return result


@huijuan_app.get('/huijuan/{config_name}/status')
def huijuan_status(config_name: str) -> dict[str, Any]:
    """桥接与缓存状态（不触达游戏）。"""
    with _lock:
        cached = _cache.get(config_name)
        return {
            'config_name': config_name,
            'bridge_attached': config_name in _bridges,
            'cache_age_seconds': round(time.time() - cached[0], 1) if cached else None,
            'cache_ttl_seconds': CACHE_TTL,
        }