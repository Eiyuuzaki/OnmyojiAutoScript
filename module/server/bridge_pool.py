# This Python file uses the following encoding: utf-8
"""共享的内存桥连接池。

统一管理 activity_router / huijuan_router / role_router 使用的 Frida MemoryBridge：
  * 按 (serial, package) 复用连接，避免同设备多条路由重复 attach；
  * 复用前核对 eval('1') 与游戏主进程 PID，避免游戏重启后持死连接；
  * 服务关闭时由 app.py:on_shutdown() 统一释放全部 Frida session。
"""
from __future__ import annotations

import threading
from fastapi import HTTPException

from module.logger import logger
from module.memory.bridge import FridaServerManager, MemoryBridge
from module.server.device_router import _read_config_device


class MemoryBridgePool:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bridges: dict[str, MemoryBridge] = {}

    @staticmethod
    def resolve_device(config_name: str, *, allow_global_fallback: bool = True) -> tuple[str | None, str | None]:
        """解析配置的 (serial, package)；缺失时可选回退全局 ResourceDeviceSerial。"""
        serial: str | None = None
        package: str | None = None
        try:
            device = _read_config_device(config_name)
            serial = str(device.get('serial', '') or '')
            package = str(device.get('package_name', '') or '')
        except HTTPException:
            if not allow_global_fallback:
                raise
            logger.warning(f'[BridgePool] {config_name} 不是有效调度器，回退全局设备配置')
        if serial in ('', 'auto'):
            serial = None
        if package in ('', 'auto'):
            package = None
        if serial is None and allow_global_fallback:
            try:
                from module.server.setting import State
                global_serial = getattr(State.deploy_config, 'ResourceDeviceSerial', None)
                if global_serial:
                    serial = str(global_serial)
            except Exception as exc:
                logger.warning(f'[BridgePool] 读取全局设备配置失败: {exc}')
        return serial, package

    @staticmethod
    def _is_alive(bridge: MemoryBridge) -> bool:
        try:
            if bridge.eval('1') != '1':
                return False
        except Exception:
            return False
        old_pid = getattr(bridge, '_pid', None)
        if old_pid is None:
            return True
        try:
            import frida
            device = bridge._get_device_with_refresh(frida)
            current_pid = bridge._find_game_pid(device)
            return current_pid is not None and current_pid == old_pid
        except Exception as exc:
            logger.warning(f'[BridgePool] PID 校验失败，将重建桥接: {exc}')
            return False

    @staticmethod
    def _configured_frida_local() -> str | None:
        try:
            from module.server.setting import State
            return getattr(State.deploy_config, 'ResourceFridaServer', None) or None
        except Exception:
            return None

    def get(
        self,
        key: str,
        *,
        serial: str | None,
        package: str | None,
        log_tag: str = 'bridge',
    ) -> MemoryBridge:
        with self._lock:
            old = self._bridges.get(key)
            if old is not None:
                if self._is_alive(old):
                    return old
                try:
                    old.close()
                except Exception:
                    pass
                self._bridges.pop(key, None)

            try:
                FridaServerManager(
                    device_serial=serial,
                    local_binary=self._configured_frida_local(),
                ).ensure_running()
            except Exception as exc:
                logger.warning(f'[{log_tag}] frida-server 拉起失败（继续尝试连接）: {exc}')

            bridge = MemoryBridge(device_serial=serial, package=package).connect()
            self._bridges[key] = bridge
            return bridge

    def is_attached(self, key: str) -> bool:
        with self._lock:
            return key in self._bridges

    def close_all(self) -> None:
        with self._lock:
            items = list(self._bridges.items())
            self._bridges.clear()
        for key, bridge in items:
            try:
                bridge.close()
            except Exception as exc:
                logger.warning(f'[BridgePool] 关闭桥接失败 ({key}): {exc}')


bridge_pool = MemoryBridgePool()
