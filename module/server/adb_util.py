# This Python file uses the following encoding: utf-8
"""adb TCP 自愈工具：模拟器重启后 adb 桥未注册时自动 connect。

独立模块以避免 activity_router ↔ device_router 的循环导入。
"""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def project_adb_binary() -> str:
    """项目自带的 adb；PATH 里的第三方 adb 可能连到另一个 server。"""
    from module.server.setting import State

    configured = getattr(State.deploy_config, 'AdbExecutable', '') or 'adb'
    path = Path(configured)
    if not path.is_absolute():
        path = Path.cwd() / path
    return str(path) if path.is_file() else 'adb'


_project_adb_binary = project_adb_binary


def preheat_configured_serials() -> None:
    """预热所有配置里用到的 TCP serial，避免 adb server 重启后设备掉线。"""
    import json
    from module.base.path_safety import config_files

    serials = set()
    for path in config_files():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            serial = str(data.get('script', {}).get('device', {}).get('serial', '') or '')
        except Exception:
            continue
        if re.match(r'^[0-9.]+:[0-9]+$', serial):
            serials.add(serial)

    adb = _project_adb_binary()
    for serial in sorted(serials):
        adb_try_connect(serial, adb_binary=adb)


def adb_try_connect(serial: str, timeout: float = 3.0, adb_binary: str | None = None) -> None:
    """对 TCP 形态 serial 执行一次 adb connect。

    只处理 host:port 形态；emulator-*/USB 设备由 adb 自管，不适用。
    失败静默——自愈不应引入新故障。
    adb_binary 由调用方传入项目自带的 adb，避免 PATH 里的第三方 adb。
    """
    if not re.match(r'^[0-9.]+:[0-9]+$', serial or ''):
        return
    try:
        adb = adb_binary or 'adb'
        subprocess.run(
            [adb, 'connect', serial], capture_output=True, text=True,
            timeout=timeout,
        )
        logger.info(f'[adb] 已对 {serial} 执行 connect 自愈')
    except Exception as e:
        logger.warning(f'[adb] connect 自愈失败（继续）: {e}')
