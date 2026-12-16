# This Python file uses the following encoding: utf-8
"""当前在线角色接口：用于前端标注"哪个账号是此刻登录的"+数据新鲜度。

路由：
  GET /role/current/{config_name}
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from module.logger import logger

from module.memory.bridge import MemoryBridge
from module.server.bridge_pool import bridge_pool

role_app = APIRouter()

def _resolve_device(config_name: str) -> tuple[str | None, str | None]:
    return bridge_pool.resolve_device(config_name, allow_global_fallback=False)


def _ensure_bridge(config_name: str) -> MemoryBridge:
    serial, package = _resolve_device(config_name)
    return bridge_pool.get(config_name, serial=serial, package=package, log_tag='role')


_ROLE_BODY = [
    "import Globals as _g",
    "p = _g.player1",
    "_res['avatar_id'] = str(getattr(p, 'id', '') or '')",
    "_res['server_id'] = str(getattr(p, 'server_id', '') or '')",
    "_res['short_id'] = str(getattr(p, 'short_id', '') or '')",
    "_res['name'] = str(getattr(p, 'name', '') or '')",
    "_res['level'] = int(getattr(p, 'level', 0) or 0)",
    "try:",
    "    import userinfomgr",
    "    _sm = userinfomgr.ServerManager.m_instance",
    "    _d = _sm.getServerDefineByServerID(int(_res['server_id'] or 0))",
    "    _res['server_show_name'] = str(_d.get('showName')) if hasattr(_d, 'get') else ''",
    "except Exception:",
    "    _res['server_show_name'] = ''",
]


@role_app.get('/role/current/{config_name}')
def current_role(config_name: str) -> dict[str, Any]:
    """当前登录角色（avatar_id/server_id/name/level）+ 游戏内服务器显示名。"""
    try:
        bridge = _ensure_bridge(config_name)
        data = bridge.eval_json_block(_ROLE_BODY, prefix='role')
        avatar = data.get("avatar_id", "")
        server = data.get("server_id", "")
        return {
            'success': True,
            'config_name': config_name,
            **{k: data.get(k) for k in
               ('avatar_id', 'server_id', 'short_id', 'name', 'level',
                'server_show_name')},
            # role_key 口径与资源采集一致：avatar@server
            'role_key': f'{avatar}@{server}' if (avatar and server) else '',
        }
    except Exception as exc:
        logger.exception(f'[role] 读取失败 {config_name}')
        return {
            'success': False,
            'config_name': config_name,
            'error': f'读取失败：{exc}',
            'hint': '需要游戏运行且已进入主界面',
        }
