# This Python file uses the following encoding: utf-8
"""配置与任务的 JSON 备份 / 脱敏分享 / 导入。

前端（OASX-Prism）的「导出配置」「导入配置」「分享任务参数」都走这里。
设计上刻意保持**纯 JSON over HTTP**，不用 multipart：本仓库依赖里没有
`python-multipart`，而前端本来就只接受「UTF-8 JSON 对象」，双方约定
用 raw body 即可，避免为一个功能引入新依赖。

三种 mode：

* `backup` —— 原样导出，含设备地址等本机信息，用于自己备份/迁移。
* `share`  —— 脱敏导出：抹掉设备串号、模拟器路径、账号名、通知凭据等
  只在某台机器上有意义、或涉及隐私的字段，便于贴给别人抄参数。
* 导入     —— 校验结构 → 沙箱化名称 → 原子写入 → 让主管理器重新加载。

**导入只新建，不覆盖已有配置**（前端也按此校验），避免误删别人的配置。
"""
import json
import re
from pathlib import Path
from urllib.parse import quote

from module.base.path_safety import PathSafetyError, config_files, safe_config_file_path, validate_component
from module.config.atomicwrites import atomic_write
from module.config.utils import shared_file_lock

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response


from module.logger import logger
from module.server.main_manager import mm

transfer_app = APIRouter()

# 前端限制 2 MiB；这里留一点余量给 JSON 包装，最终仍以本值为准。
MAX_IMPORT_BYTES = 2 * 1024 * 1024

# 名称白名单：与前端 `validateConfigImportName` 保持一致。
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}$")
_RESERVED_NAMES = {"home", "template"}
_RESERVED_DEVICE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.I)

# share 模式下要抹掉的字段（按 key 匹配，递归处理）。
# 只列真正涉及隐私/本机环境的，不动游戏策略参数。
_SENSITIVE_KEYS = {
    "serial",                 # 设备串号（127.0.0.1:16384 之类，别人机器上无效）
    "handle",                 # adb handle
    "emulatorinfo_path",      # 本机模拟器安装路径
    "emulatorinfo_name",      # 本机实例名
    "notify_config",          # 通知凭据（pushplus/token 等）
    "character",              # 登录角色名
    "broker",                 # team_flow 的 broker 地址
    "username",               # team_flow 账号
    "password",
    "ca",                     # team_flow 证书
    "certfile",
    "keyfile",
}


def _config_dir() -> Path:
    return Path.cwd() / "config"


def _normalize_name(raw: str) -> str:
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="配置名必须是字符串")
    return raw[:-5] if raw.lower().endswith(".json") else raw


def _validate_name(name: str) -> str:
    """校验并返回规范名；非法时抛 400。"""
    if not _NAME_RE.fullmatch(name):
        raise HTTPException(
            status_code=400,
            detail="名称需为 1–64 位中文、字母、数字、下划线或短横线。",
        )
    lower = name.lower()
    if lower in _RESERVED_NAMES or _RESERVED_DEVICE.match(lower):
        raise HTTPException(status_code=400, detail="该名称不可用于配置。")
    _transfer_path(name)
    return name


def _transfer_path(name: str) -> Path:
    try:
        return safe_config_file_path(name, root=_config_dir(), allow_template=False)
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail="该名称不可用于配置。") from exc


def _existing_names() -> set[str]:
    return {p.stem.lower() for p in config_files(_config_dir())}


def _atomic_write_json(name: str, data: dict, *, overwrite: bool) -> None:
    path = _transfer_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with atomic_write(path, overwrite=overwrite, encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail="配置已存在") from exc


def _read_config(name: str) -> dict:
    path = _transfer_path(name)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"配置 {name} 不存在")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        raise HTTPException(status_code=500, detail=f"读取配置失败: {e}") from e
    if not isinstance(data, dict):
        raise HTTPException(status_code=500, detail="配置内容不是 JSON 对象")
    return data


def _redact(value, key: str = ""):
    """递归抹掉敏感字段；空值保持原样，避免把结构改形。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _SENSITIVE_KEYS:
                # 保留键但清空内容——结构一致，导入时不会因缺键出错
                out[k] = "" if isinstance(v, str) else v if v is None else ""
            else:
                out[k] = _redact(v, k)
        return out
    if isinstance(value, list):
        return [_redact(v, key) for v in value]
    return value


def _task_key(config_name: str, task_name: str) -> str:
    """任务名 → 配置里的顶层键。

    配置是「一个任务一个顶层键」的扁平结构（如 `bondling_fairyland`），
    这里只做基础校验，真实存在性交给调用方判断。
    """
    from module.config.utils import convert_to_underscore
    return convert_to_underscore(validate_component(task_name, field='任务名'))


# ------------------------------------------------------------------ 能力探测
@transfer_app.get("/config/transfer/capabilities")
async def transfer_capabilities():
    """告知前端本后端支持哪些能力。

    前端要求 `version == 1`、`modes` 同时含 `backup`/`share`、
    `config_import`/`task_import` 均为 true，否则会提示"后端不支持"。
    """
    return {
        "version": 1,
        "modes": ["backup", "share"],
        "config_import": True,
        "task_import": True,
        "max_bytes": MAX_IMPORT_BYTES,
    }


def _attachment(filename: str) -> str:
    name = validate_component(filename, field='附件名')
    if name.isascii():
        return f'attachment; filename="{name}"'
    return "attachment; filename*=UTF-8''" + quote(name, safe='')


# ------------------------------------------------------------------ 导出
@transfer_app.get("/config/export")
async def config_export(
    name: str = Query(..., description="配置名（不带 .json）"),
    mode: str = Query("backup", description="backup | share"),
):
    """导出整份配置，返回可直接落盘的 JSON 文件。"""
    name = _validate_name(_normalize_name(name))
    if mode not in ("backup", "share"):
        raise HTTPException(status_code=400, detail="mode 只支持 backup / share")

    data = _read_config(name)
    if mode == "share":
        data = _redact(data)

    # 标注来源，导入时便于提示；不影响配置本身
    payload = {
        "_transfer": {
            "kind": "config",
            "mode": mode,
            "source": name,
            "version": 1,
        },
        "config": data,
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    filename = f"{name}-{mode}.json"
    logger.info(f"[ConfigTransfer] 导出 {name}（{mode}，{len(body)} 字节）")
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": _attachment(filename)},
    )


@transfer_app.get("/config/task/export")
async def task_export(
    config_name: str = Query(...),
    task_name: str = Query(...),
    mode: str = Query("backup", description="backup | share"),
):
    """导出单个任务的参数块。"""
    config_name = _validate_name(_normalize_name(config_name))
    if mode not in ("backup", "share"):
        raise HTTPException(status_code=400, detail="mode 只支持 backup / share")

    data = _read_config(config_name)
    key = _task_key(config_name, task_name)
    if key not in data:
        raise HTTPException(
            status_code=404, detail=f"配置 {config_name} 里没有任务 {task_name}"
        )

    task_data = data[key]
    if mode == "share":
        task_data = _redact(task_data)

    payload = {
        "_transfer": {
            "kind": "task",
            "mode": mode,
            "source": config_name,
            "task": task_name,
            "version": 1,
        },
        "task": task_data,
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    filename = f"{config_name}-{task_name}-{mode}.json"
    logger.info(f"[ConfigTransfer] 导出任务 {config_name}/{task_name}（{mode}）")
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": _attachment(filename)},
    )


# ------------------------------------------------------------------ 导入
def _extract_config(document: dict) -> dict:
    """从导出文件里取出配置本体，兼容裸配置对象。"""
    if isinstance(document.get("config"), dict):
        return document["config"]
    if isinstance(document.get("task"), dict):
        return document
    transfer = document.get("_transfer")
    if isinstance(transfer, dict) and transfer.get("kind"):
        # 有包装但内容形态不对
        raise HTTPException(status_code=400, detail="文件缺少 config 或 task 内容")
    return document


@transfer_app.post("/config/import")
async def config_import(request: Request):
    """导入一份配置为新配置（只新建，不覆盖）。"""
    document = await _read_document(request)
    metadata = document["payload"].get("_transfer") or {}
    if not isinstance(metadata, dict):
        raise HTTPException(status_code=400, detail="导入信息格式无效")
    raw_name = document["name"] or metadata.get("source", "")
    name = _validate_name(_normalize_name(raw_name))

    if name.lower() in _existing_names():
        raise HTTPException(
            status_code=409,
            detail="名称已存在；导入只会新建配置，请换一个名称。",
        )

    config = _extract_config(document["payload"])
    if not isinstance(config, dict) or not config:
        raise HTTPException(status_code=400, detail="配置内容为空或不是 JSON 对象")

    warnings = _sanitize_config(config, name)
    _atomic_write_json(name, config, overwrite=False)

    # 让主管理器把新配置纳入管理（否则 /script_menu 之类看不到它）
    try:
        mm.add_script_file(name)
    except Exception as e:  # noqa: BLE001 - 索引失败不应让导入白做
        logger.warning(f"[ConfigTransfer] 注册新配置到管理器失败: {e}")
        warnings.append(f"配置已写入，但热加载失败（重启后端即可）: {e}")

    logger.info(f"[ConfigTransfer] 已导入配置 {name}")
    return {"name": name, "warnings": warnings}


@transfer_app.post("/config/task/import")
async def task_import(request: Request):
    """把任务参数导入到现有配置。"""
    document = await _read_document(request)
    config_name = _validate_name(_normalize_name(document["config_name"]))
    if config_name.lower() not in _existing_names():
        raise HTTPException(status_code=404, detail=f"配置 {config_name} 不存在")

    task_name = (document["task_name"] or "").strip()
    if not task_name:
        raise HTTPException(status_code=400, detail="缺少 task_name")

    key = _task_key(config_name, task_name)
    payload = document["payload"]
    # 优先取导出文件里的 `task` 包装；否则认为用户直接给的就是任务参数块
    if isinstance(payload.get("task"), dict):
        task_data = payload["task"]
    else:
        task_data = _extract_config(payload)
    if not isinstance(task_data, dict) or not task_data:
        raise HTTPException(status_code=400, detail="任务参数为空或不是 JSON 对象")

    with shared_file_lock(_transfer_path(config_name)):
        config = _read_config(config_name)
        existed = key in config
        config[key] = task_data
        _atomic_write_json(config_name, config, overwrite=True)

    logger.info(f"[ConfigTransfer] 已导入任务参数 {config_name}/{task_name}")
    warnings = []
    if not existed:
        warnings.append(f"配置里原本没有 {key} 这一项，已新建")
    return {
        "config_name": config_name,
        "task_name": task_name,
        "updated": True,
        "warnings": warnings,
    }


async def _read_document(request: Request) -> dict:
    """读取并校验导入请求体。

    前端按 `multipart/form-data` 发（name + file），本仓库却没有
    `python-multipart`，所以两边约定改用 JSON：
    `{name|config_name, task_name, payload}`。
    为兼容手工 curl，也接受直接 POST 裸配置对象（此时用 query/默认名）。
    """
    try:
        raw = await request.body()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"读取请求体失败: {e}") from e

    if not raw:
        raise HTTPException(status_code=400, detail="请求体为空")
    if len(raw) > MAX_IMPORT_BYTES + 65536:
        raise HTTPException(status_code=413, detail="文件超过导入大小限制")

    try:
        body = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise HTTPException(status_code=400, detail=f"不是有效的 UTF-8 JSON: {e}") from e

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

    # 形态一：{name/config_name/task_name, payload}
    if isinstance(body.get("payload"), dict):
        return {
            "name": str(body.get("name") or ""),
            "config_name": str(body.get("config_name") or ""),
            "task_name": str(body.get("task_name") or ""),
            "payload": body["payload"],
        }

    # 形态二：裸配置对象（手工 curl 场景），名称从 query 取
    params = request.query_params
    return {
        "name": params.get("name", ""),
        "config_name": params.get("config_name", ""),
        "task_name": params.get("task_name", ""),
        "payload": body,
    }


def _sanitize_config(config: dict, name: str) -> list[str]:
    """导入前的轻量校验与修正，返回给用户看的提示。

    只做安全相关的兜底：配置名与文件名对齐、剔除明显非法的键。
    不猜测用户的策略参数是否正确——那是后端 config 模型自己的事。
    """
    warnings = []
    if config.get("config_name") not in (None, "", name):
        warnings.append(
            f"配置内的 config_name 原为 {config['config_name']}，已改为 {name}"
        )
    config["config_name"] = name

    # 顶层必须是字典，否则后面 Config 解析会炸
    for key, value in list(config.items()):
        if key.startswith("_"):
            config.pop(key)
            continue
        if value is not None and not isinstance(value, (dict, list, str, int, float, bool)):
            warnings.append(f"字段 {key} 类型异常，已忽略")
            config.pop(key)
    return warnings
