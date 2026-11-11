# This Python file uses the following encoding: utf-8
"""当前在线角色接口：用于前端标注"哪个账号是此刻登录的"+数据新鲜度。

路由：
  GET /role/current/{config_name}
"""
from __future__ import annotations

import threading
from typing import Any

from fastapi import APIRouter
from module.logger import logger

from module.memory.bridge import FridaServerManager, MemoryBridge
from module.server.device_router import _read_config_device

role_app = APIRouter()

_lock = threading.RLock()
_bridges: dict[str, MemoryBridge] = {}


def _resolve_device(config_name: str) -> tuple[str | None, str | None]:
    device = _read_config_device(config_name)
    serial = str(device.get('serial', '') or '')
    package = str(device.get('package_name', '') or '')
    if serial in ('', 'auto'):
        serial = None
    if package in ('', 'auto'):
        package = None
    return serial, package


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
        try:
            FridaServerManager(device_serial=serial).ensure_running()
        except Exception as exc:
            logger.warning(f'[role] frida-server 拉起失败: {exc}')
        bridge = MemoryBridge(device_serial=serial, package=package).connect()
        _bridges[config_name] = bridge
        return bridge


@role_app.get('/role/current/{config_name}')
def current_role(config_name: str) -> dict[str, Any]:
    """当前登录角色（avatar_id/server_id/name/level）+ 游戏内服务器显示名。"""
    try:
        bridge = _ensure_bridge(config_name)
        out_var = f'_role_{threading.get_ident()}'
        body = [
            'import base64, json',
            f'{out_var} = None',
            '_res = {}',
            'import Globals as _g',
            'p = _g.player1',
            "_res['avatar_id'] = str(getattr(p, 'id', '') or '')",
            "_res['server_id'] = str(getattr(p, 'server_id', '') or '')",
            "_res['short_id'] = str(getattr(p, 'short_id', '') or '')",
            "_res['name'] = str(getattr(p, 'name', '') or '')",
            "_res['level'] = int(getattr(p, 'level', 0) or 0)",
            'try:',
            '    import userinfomgr',
            '    _sm = userinfomgr.ServerManager.m_instance',
            '    _d = _sm.getServerDefineByServerID(int(_res["server_id"] or 0))',
            '    _res["server_show_name"] = str(_d.get("showName")) if hasattr(_d, "get") else ""',
            'except Exception:',
            '    _res["server_show_name"] = ""',
            f"{out_var} = base64.b64encode(json.dumps(_res, ensure_ascii=False, default=str)"
            f".encode('utf-8', 'surrogatepass')).decode('ascii')",
        ]
        bridge.exec('\n'.join(body))
        try:
            data = bridge.eval_json(out_var)
        finally:
            try:
                bridge.exec(f'del {out_var}')
            except Exception:
                pass
        return {
            'success': True,
            'config_name': config_name,
            **{k: data.get(k) for k in
               ('avatar_id', 'server_id', 'short_id', 'name', 'level',
                'server_show_name')},
            # role_key 口径与资源采集一致：avatar@server
            'role_key': f'{data.get("avatar_id", "")}@{data.get("server_id", "")}',
        }
    except Exception as exc:
        logger.exception(f'[role] 读取失败 {config_name}')
        return {
            'success': False,
            'config_name': config_name,
            'error': f'读取失败：{exc}',
            'hint': '需要游戏运行且已进入主界面',
        }