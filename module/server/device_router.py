# This Python file uses the following encoding: utf-8
"""安卓实例枚举与切换。

OAS 原来的设备配置只认一个 `device.serial`，多开模拟器时前端完全看不出
当前连的是哪个实例。这里提供：

- `GET  /device/instances`  枚举本机可发现的安卓实例（含在线状态）
- `GET  /device/current`    查询某个配置当前绑定的设备
- `PUT  /device/current`    改写某配置的 `device.serial`（只改配置，不重启脚本）

## 为什么只有 MuMu 12

MuMu 12 的多开实例在磁盘上是「一实例一目录」：

    <MuMu 根目录>/vms/<实例目录名>/configs/vm_config.json

其中 `vm.nat.port_forward.adb.host_port` 就是 adb 端口，
`vm.phone` 给出机型，`extra_config.json` 的 `playerName` 是用户自定义名。
其他模拟器（雷电/夜神/蓝蓝叠）目录结构完全不同，需要各自适配——目前返回空列表，
前端按「无实例信息」降级处理即可。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from module.base.path_safety import safe_config_file_path
from module.config.utils import shared_file_lock, write_file
from module.logger import logger
from module.server.api_logger import ApiLoggingRoute
from module.server.adb_util import adb_try_connect as _adb_try_connect

PROJECT_ROOT = Path.cwd().resolve()
CONFIG_ROOT = PROJECT_ROOT / "config"


def _adb_binary() -> str:
    """项目自带的 adb；PATH 里的第三方 adb 会连到另一个 server 并报 offline。"""
    from module.server.setting import State

    configured = getattr(State.deploy_config, 'AdbExecutable', '') or 'adb'
    path = Path(configured)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return str(path) if path.is_file() else 'adb'


device_app = APIRouter(
    prefix="/device",
    tags=["device"],
    route_class=ApiLoggingRoute,
)

# MuMu 12 的典型安装路径（只做探测，不硬依赖）
_MUMU_ROOT_CANDIDATES = [
    Path(r"D:\Program Files\Netease\MuMuPlayer-12.0"),
    Path(r"C:\Program Files\Netease\MuMuPlayer-12.0"),
    Path(r"D:\Program Files\Netease\MuMuPlayer-12"),
    Path(r"C:\Program Files\Netease\MuMuPlayer-12"),
]


class DeviceInstance(BaseModel):
    """一个可发现的安卓实例。"""

    instance_name: str = Field(description="磁盘目录名，唯一标识")
    display_name: str = Field(description="展示名（用户自定义名优先）")
    serial: str | None = Field(default=None, description="adb serial，如 127.0.0.1:16384")
    adb_port: int | None = Field(default=None, description="adb 端口")
    online: bool = Field(default=False, description="adb 是否可见")
    model: str | None = Field(default=None, description="机型")
    brand: str | None = Field(default=None, description="品牌")
    root: bool | None = Field(default=None, description="是否开启 root")
    emulator: str = Field(default="mumu", description="模拟器类型")


class DeviceInstancesResponse(BaseModel):
    instances: list[DeviceInstance]
    adb_devices: list[str] = Field(description="adb devices 看到的 serial 列表")


class CurrentDeviceResponse(BaseModel):
    config_name: str
    serial: str
    emulator_name: str | None = None
    emulator_type: str | None = None
    online: bool = False


class SwitchDeviceRequest(BaseModel):
    config_name: str = Field(description="要修改的配置名")
    serial: str = Field(description="目标 adb serial")


def _adb_devices_auto(target: str | None = None) -> dict[str, dict[str, str]]:
    """_adb_devices + TCP 自愈：target 不在线时 connect 一次再枚举。"""
    adb = _adb_binary()
    devs = _adb_devices()
    if target and target not in devs:
        _adb_try_connect(target, adb_binary=adb)
        devs = _adb_devices()
    return devs


def _adb_devices() -> dict[str, dict[str, str]]:
    """adb devices -l → {serial: {model, product}}。

    Windows 版 adb 用**空格**分隔字段（不是 tab），所以按 token 解析。
    """
    try:
        result = subprocess.run(
            [_adb_binary(), 'devices', '-l'],
            capture_output=True, text=True, timeout=5,
        )
        out = result.stdout or ""
    except Exception as exc:
        logger.warning(f"[Device] adb devices 失败: {exc}")
        return {}

    devices: dict[str, dict[str, str]] = {}
    for line in out.split("\n")[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        info: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                key, value = token.split(":", 1)
                info[key] = value
        devices[parts[0]] = info
    return devices


def _find_mumu_root() -> Path | None:
    for candidate in _MUMU_ROOT_CANDIDATES:
        if (candidate / "vms").is_dir():
            return candidate
    return None


def _enumerate_mumu(adb_online: dict[str, dict[str, str]]) -> list[DeviceInstance]:
    """扫描 MuMu vms 目录，每个子目录是一个实例。"""
    root = _find_mumu_root()
    if root is None:
        return []

    vms = root / "vms"
    instances: list[DeviceInstance] = []
    try:
        entries = sorted(vms.iterdir())
    except Exception as exc:
        logger.warning(f"[Device] 读取 MuMu vms 目录失败: {exc}")
        return []

    for vm_dir in entries:
        if not vm_dir.is_dir():
            continue

        adb_port: int | None = None
        model: str | None = None
        brand: str | None = None
        is_root: bool | None = None
        player_name: str | None = None

        vm_conf = vm_dir / "configs" / "vm_config.json"
        if vm_conf.exists():
            try:
                data = json.loads(vm_conf.read_text(encoding="utf-8", errors="ignore"))
                vm = data.get("vm", {})
                port_text = (
                    vm.get("nat", {})
                    .get("port_forward", {})
                    .get("adb", {})
                    .get("host_port")
                )
                if port_text:
                    adb_port = int(port_text)
                phone = vm.get("phone", {})
                model = phone.get("model")
                brand = phone.get("brand")
                root_text = vm.get("root")
                if isinstance(root_text, str):
                    is_root = root_text.lower() == "true"
                elif isinstance(root_text, bool):
                    is_root = root_text
            except Exception as exc:
                logger.warning(f"[Device] 解析 {vm_conf} 失败: {exc}")

        extra_conf = vm_dir / "configs" / "extra_config.json"
        if extra_conf.exists():
            try:
                data = json.loads(extra_conf.read_text(encoding="utf-8", errors="ignore"))
                player_name = data.get("playerName")
            except Exception:
                pass

        serial = f"127.0.0.1:{adb_port}" if adb_port else None
        instances.append(
            DeviceInstance(
                instance_name=vm_dir.name,
                display_name=player_name or vm_dir.name,
                serial=serial,
                adb_port=adb_port,
                online=bool(serial and serial in adb_online),
                model=model,
                brand=brand,
                root=is_root,
                emulator="mumu",
            )
        )

    return instances


@device_app.get("/instances", response_model=DeviceInstancesResponse)
async def list_instances():
    """枚举本机可发现的安卓实例。

    MuMu 实例有固定 TCP 端口（adb_port），重启后 adb 桥常未注册——
    先对每个实例的端口 connect 自愈一次再枚举，否则设备页永远显示离线。
    """
    adb_online = _adb_devices()
    mumu_ports = []
    try:
        mumu_ports = [inst for inst in _enumerate_mumu(adb_online)
                      if inst.emulator == "mumu" and inst.adb_port]
    except Exception:
        mumu_ports = []
    adb = _adb_binary()
    healed = False
    for inst in mumu_ports:
        serial = inst.serial or f"127.0.0.1:{inst.adb_port}"
        if serial not in adb_online:
            _adb_try_connect(serial, adb_binary=adb)
            healed = True
    if healed:
        adb_online = _adb_devices()
    instances = _enumerate_mumu(adb_online)
    # 兜底：把 adb 看到但没被枚举到的设备也列出来（其他模拟器/真机）
    known = {inst.serial for inst in instances if inst.serial}
    for serial, info in adb_online.items():
        if serial in known:
            continue
        instances.append(
            DeviceInstance(
                instance_name=serial,
                display_name=f"{info.get('model', serial)} ({serial})",
                serial=serial,
                adb_port=None,
                online=True,
                model=info.get("model"),
                brand=None,
                root=None,
                emulator="unknown",
            )
        )
    return DeviceInstancesResponse(
        instances=instances,
        adb_devices=sorted(adb_online.keys()),
    )


def _read_config_device(config_name: str) -> dict[str, Any]:
    path = safe_config_file_path(config_name, root=CONFIG_ROOT, allow_template=False)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"配置不存在: {config_name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取配置失败: {exc}")
    return data.get("script", {}).get("device", {}) or {}


@device_app.get("/current", response_model=CurrentDeviceResponse)
async def get_current_device(config_name: str):
    """查询某个配置当前绑定的设备。"""
    device = _read_config_device(config_name)
    serial = str(device.get("serial", "") or "")
    adb_online = _adb_devices()
    return CurrentDeviceResponse(
        config_name=config_name,
        serial=serial,
        emulator_name=device.get("emulatorinfo_name"),
        emulator_type=device.get("emulatorinfo_type"),
        online=serial in adb_online,
    )


@device_app.put("/current", response_model=CurrentDeviceResponse)
async def switch_device(payload: SwitchDeviceRequest):
    """改写某配置的 device.serial。

    只改配置文件，**不重启正在运行的脚本**——避免选错实例时中断当前任务。
    脚本下次启动时生效。
    """
    path = safe_config_file_path(payload.config_name, root=CONFIG_ROOT, allow_template=False)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="配置不存在")

    adb_online = _adb_devices()
    instances = _enumerate_mumu(adb_online)
    with shared_file_lock(path):
        path = safe_config_file_path(payload.config_name, root=CONFIG_ROOT, allow_template=False)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            device = data.setdefault("script", {}).setdefault("device", {})
            old_serial = device.get("serial", "")
            device["serial"] = payload.serial
            for inst in instances:
                if inst.serial == payload.serial:
                    device["emulatorinfo_name"] = inst.instance_name
                    device["emulatorinfo_type"] = "MuMuPlayer12"
                    break
            write_file(path, data)
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=500, detail="更新设备配置失败") from exc

    logger.info(
        f"[Device] {payload.config_name}: serial {old_serial!r} → {payload.serial!r}"
    )

    return CurrentDeviceResponse(
        config_name=payload.config_name,
        serial=payload.serial,
        emulator_name=device.get("emulatorinfo_name"),
        emulator_type=device.get("emulatorinfo_type"),
        online=payload.serial in adb_online,
    )
