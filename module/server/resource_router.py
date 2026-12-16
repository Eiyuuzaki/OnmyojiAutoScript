# This Python file uses the following encoding: utf-8
"""资源资产接口（按角色隔离）。

路由（挂载在 `/resource` 前缀下）：

  GET  /resource/{config}/roles                    该配置下出现过的角色
  GET  /resource/{config}/dates?role_key=          某角色的可用日期
  GET  /resource/{config}?date=&role_key=          单日资源视图（含增量）
  GET  /resource/{config}/history?item_id=&role_key=&limit=
  GET  /resource/{config}/stream?date=&role_key=   当日 SSE 增量推送
  GET  /resource/{config}/status                   采集器状态
  POST /resource/{config}/collect                  立即采集一次
  POST /resource/{config}/start|stop               启停采集器
  POST /resource/{config}/migrate?role_key=        迁移旧版（无角色）数据

`role_key` 缺省时使用该配置下**最近更新**的角色，避免老前端直接 404。
"""
from __future__ import annotations

import asyncio
import json
from datetime import date

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from module.base.path_safety import PathSafetyError, validate_component
from module.logger import logger
from module.resource import filters, store
from module.resource.collector import collector_registry

resource_app = APIRouter(
    prefix="/resource",
    tags=["resource"],
)


# ---------------------------------------------------------------------- 模型
class ResourceItem(BaseModel):
    id: str = Field(description="资源 ID")
    name: str = Field(description="资源名称")
    icon: str = Field(default="", description="图标名")
    count: int = Field(description="当前数量")
    delta: int | None = Field(default=None, description="相对基线的增量；null 表示无基线")
    delta_from: str = Field(default="", description="基线来源：today / yesterday / 空")


class ResourceDayResponse(BaseModel):
    config_name: str
    role_key: str = ""
    role: dict = Field(default_factory=dict)
    date: str
    updated_at: str = ""
    items: list[ResourceItem] = Field(default_factory=list)
    sample_count: int = 0


class ResourceRole(BaseModel):
    role_key: str
    name: str = ""
    level: int = 0
    server_id: str = ""
    server_name: str = ""
    short_id: str = ""
    avatar_id: str = ""
    last_updated: str = ""
    dates: list[str] = Field(default_factory=list)


class ResourceRolesResponse(BaseModel):
    config_name: str
    roles: list[ResourceRole] = Field(default_factory=list)


class ResourceDatesResponse(BaseModel):
    config_name: str
    role_key: str
    dates: list[str] = Field(default_factory=list)


class ResourceHistoryPoint(BaseModel):
    date: str
    count: int


class ResourceHistoryResponse(BaseModel):
    config_name: str
    role_key: str
    item_id: str
    points: list[ResourceHistoryPoint] = Field(default_factory=list)


class ResourceSpanResponse(BaseModel):
    """数据日期跨度，决定前端是否允许自选范围。"""

    config_name: str
    role_key: str
    total_days: int = 0
    first: str = ""
    last: str = ""
    can_pick_range: bool = Field(
        default=False, description="超过 7 天才允许自选时间范围"
    )


class CollectorStatusResponse(BaseModel):
    config_name: str
    running: bool


class CollectNowResponse(BaseModel):
    success: bool
    message: str = ""
    role_key: str = ""
    sample_count: int = 0


class MigrateResponse(BaseModel):
    config_name: str
    role_key: str
    migrated: int
    message: str = ""


# ---------------------------------------------------------------------- 工具
def _normalize_config(config_name: str) -> str:
    try:
        return validate_component(config_name, field="config_name")
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="date 格式应为 YYYY-MM-DD") from exc


def _excluded() -> frozenset:
    """当前生效的排除集合（默认 + deploy.yaml 追加）。"""
    try:
        from module.server.setting import State
        return filters.excluded_ids(State.deploy_config)
    except Exception:
        return filters.excluded_ids()


def _resolve_role(config_name: str, role_key: str) -> str:
    """确定要查询的角色。

    `role_key` 为空时退回「最近更新的角色」；一个角色都没有时返回 `_unknown`。
    """
    key = (role_key or "").strip()
    if key:
        return key
    roles = store.list_roles(config_name)
    if roles:
        return roles[0]["role_key"]
    return store.UNKNOWN_ROLE


# ---------------------------------------------------------------------- 路由
# ---------------------------------------------- 按角色端点（跨配置聚合）
# 资产属于角色而非调度器：同一角色在多个 config（oas1/御灵/…）下各有
# 采样（同一设备不同任务组合），这些端点按 role_key 扫全部 config 合并读取。
# 与现有 /{config}/... 端点并存，旧端点保留兼容（采集控制仍按 config）。
class ResourceRoleDatesResponse(BaseModel):
    role_key: str
    configs: list[str] = Field(default_factory=list)
    dates: list[str] = Field(default_factory=list)


@resource_app.get('/accounts')
def resource_accounts():
    """跨全部目录（含 device）枚举角色，按身份去重合并。

    账号枚举的最终口径：采集按设备挂载后采样可能落在 "device" 这类
    非 config 目录，按调度器枚举会漏掉今天的数据。
    """
    roles = store.list_roles_across_configs()
    return [
        {
            "config_name": r["configs"][0] if r["configs"] else "",
            "role_key": r["role_key"],
            "role": r["role"],
            "dates": r["dates"],
            "configs": r["configs"],
            "last_updated": r["last_updated"],
        }
        for r in roles
    ]


@resource_app.get("/collectors")
def resource_collectors():
    """列出全部采集器（按设备挂载），诊断用。须注册在 /{config_name} 通配路由之前。"""
    return [
        {"device_serial": serial, "running": c.running,
         "last_role_key": c._last_role_key or ""}
        for serial, c in collector_registry.all().items()
    ]


@resource_app.get('/role/{role_key}/dates')
def resource_role_dates(role_key: str):
    """某角色跨配置的日期覆盖（dates 为并集倒序）。"""
    try:
        key = validate_component(role_key, field="role_key")
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    merged = store.dates_across_configs(key)
    return ResourceRoleDatesResponse(
        role_key=key, configs=merged["configs"], dates=merged["dates"])


@resource_app.get('/role/{role_key}')
def resource_role_day(
    role_key: str,
    date_param: str = Query(default="", alias="date", description="YYYY-MM-DD，缺省用最新有数据的一天"),
):
    """某角色跨配置的单日资源视图。config_name 为实际数据来源。"""
    try:
        key = validate_component(role_key, field="role_key")
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    day = date_param.strip()
    if not day:
        merged = store.dates_across_configs(key)
        if not merged["dates"]:
            return ResourceDayResponse(config_name="", role_key=key, date="")
        day = merged["dates"][0]
    else:
        _parse_date(day)
    view = store.build_day_view_across_configs(key, day, excluded=_excluded())
    return view


@resource_app.get('/role/{role_key}/history')
def resource_role_history(
    role_key: str,
    item_id: str = Query(default=""),
    item_name: str = Query(default=""),
    limit: int = Query(default=30, ge=1, le=400),
    days: int = Query(default=0, ge=0, le=4000),
    start: str = Query(default=""),
    end: str = Query(default=""),
):
    """某角色跨配置的资源历史序列（同现有 /{config}/history 参数）。"""
    try:
        key = validate_component(role_key, field="role_key")
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not item_id and not item_name:
        raise HTTPException(status_code=422, detail="item_id 与 item_name 至少提供一个")
    points = store.build_history_across_configs(
        key, item_id=item_id, limit=limit, days=days,
        start=start, end=end, item_name=item_name)
    return {
        "config_name": "",
        "role_key": key,
        "item_id": item_id or item_name,
        "points": points,
    }


@resource_app.get('/role/{role_key}/history/span')
def resource_role_history_span(role_key: str):
    """某角色跨配置的数据日期跨度。"""
    try:
        key = validate_component(role_key, field="role_key")
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    span = store.history_span_across_configs(key)
    return {"config_name": "", "role_key": key, **span}


@resource_app.get('/role/{role_key}/ledger')
def resource_role_ledger(
    role_key: str,
    days: int = Query(default=7, ge=1, le=90),
):
    """某角色跨配置的区间账本（选日期覆盖最全的 config 为数据源）。"""
    try:
        key = validate_component(role_key, field="role_key")
    except PathSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return store.build_ledger_across_configs(key, days, excluded=_excluded())


@resource_app.get("/{config_name}/roles", response_model=ResourceRolesResponse)
def resource_roles(config_name: str):
    """列出该配置下出现过的角色（按最后更新时间倒序）。"""
    name = _normalize_config(config_name)
    roles = []
    for r in store.list_roles(name):
        info = r.get("role") or {}
        roles.append(ResourceRole(
            role_key=r["role_key"],
            name=str(info.get("name", "")),
            level=int(info.get("level", 0) or 0),
            server_id=str(info.get("server_id", "")),
            server_name=str(info.get("server_name", "")),
            short_id=str(info.get("short_id", "")),
            avatar_id=str(info.get("avatar_id", "")),
            last_updated=r.get("last_updated", ""),
            dates=r.get("dates", []),
        ))
    return ResourceRolesResponse(config_name=name, roles=roles)


@resource_app.get("/{config_name}/dates", response_model=ResourceDatesResponse)
def resource_dates(
    config_name: str,
    role_key: str = Query(default="", description="角色键；留空用最近更新的角色"),
):
    """列出某角色有资源记录的日期（倒序）。"""
    name = _normalize_config(config_name)
    key = _resolve_role(name, role_key)
    return ResourceDatesResponse(
        config_name=name, role_key=key, dates=store.list_dates(name, key)
    )


@resource_app.get("/{config_name}", response_model=ResourceDayResponse)
def resource_day(
    config_name: str,
    date_text: str = Query(default="", alias="date", description="YYYY-MM-DD，默认今天"),
    role_key: str = Query(default="", description="角色键；留空用最近更新的角色"),
):
    """读取某一天的资源快照与增量（限定在该角色内）。"""
    name = _normalize_config(config_name)
    day = _parse_date(date_text).isoformat() if date_text else date.today().isoformat()
    key = _resolve_role(name, role_key)

    view = store.build_day_view(name, key, day, excluded=_excluded())
    return ResourceDayResponse(**view)


@resource_app.get("/{config_name}/history", response_model=ResourceHistoryResponse)
def resource_history(
    config_name: str,
    item_id: str = Query(default="", description="资源 ID（精确查询，与 item_name 二选一）"),
    item_name: str = Query(
        default="",
        description="资源名称；给定时按名称跨期聚合（绘卷碎片每期换 ID，需用名称）",
    ),
    role_key: str = Query(default="", description="角色键；留空用最近更新的角色"),
    limit: int = Query(default=30, ge=1, le=3650),
    days: int = Query(default=0, ge=0, le=3650, description="只取最近 N 天，0=不限"),
    start: str = Query(default="", description="自定义区间起，YYYY-MM-DD"),
    end: str = Query(default="", description="自定义区间止，YYYY-MM-DD"),
):
    """单项资源的历史序列（限定该角色）。

    前端逻辑：
    * 普通资产 → 传 item_id
    * 周期性资产（绘卷碎片）→ 传 item_name，跨期连成一条曲线
    * 数据不足 7 天 → 只传 days=7；超过 7 天 → 允许自选 start/end
    """
    name = _normalize_config(config_name)
    if not item_id and not item_name:
        raise HTTPException(
            status_code=422, detail="item_id 与 item_name 至少提供一个"
        )
    key = _resolve_role(name, role_key)
    # 区间格式校验（给错直接 422，避免静默返回空）
    if start:
        _parse_date(start)
    if end:
        _parse_date(end)
    points = store.build_history(
        name, key, str(item_id), limit=limit, days=days,
        start=start, end=end, item_name=item_name,
    )
    return ResourceHistoryResponse(
        config_name=name, role_key=key,
        item_id=str(item_id or item_name), points=points
    )


@resource_app.get("/{config_name}/history/span", response_model=ResourceSpanResponse)
def resource_history_span(
    config_name: str,
    role_key: str = Query(default="", description="角色键；留空用最近更新的角色"),
):
    """数据的日期跨度，决定前端是否允许自选时间范围。"""
    name = _normalize_config(config_name)
    key = _resolve_role(name, role_key)
    span = store.history_span(name, key)
    return ResourceSpanResponse(config_name=name, role_key=key, **span)


@resource_app.get("/{config_name}/ledger")
def resource_ledger(
    config_name: str,
    days: int = Query(default=7, ge=1, le=365, description="区间天数（最近 N 天）"),
    role_key: str = Query(default="", description="角色键；留空用最近更新的角色"),
):
    """区间账本：最近 N 天首尾对比，每资产的净增量（|delta| 降序）。"""
    name = _normalize_config(config_name)
    key = _resolve_role(name, role_key)
    view = store.build_ledger(name, key, days=days, excluded=_excluded())
    return view


def _config_device_serial(config_name: str) -> str:
    """config 名 → 该 config 绑定的设备 serial（采集控制端点用）。

    采集器按设备挂载：操作某 config 的采集 = 操作它设备上的采集器。
    config 自己的 Emulator.Serial 优先，缺省回退 deploy 的
    ResourceDeviceSerial（全局默认设备，正是它的语义）。
    """
    try:
        from module.server.main_manager import mm
        from module.server.setting import State
        cfg = mm.config_cache(config_name)
        serial = getattr(getattr(cfg, 'Emulator', None), 'Serial', None)
        if serial:
            # "auto" 交给采集器的现有解析链（多模拟器时报"无法唯一确定"）
            return serial
        fallback = getattr(State.deploy_config, 'ResourceDeviceSerial', None)
        if fallback:
            return fallback
    except PathSafetyError:
        raise
    except Exception as e:
        logger.warning(f'[Resource] 读取 {config_name} 的设备配置失败: {e}')
    raise HTTPException(
        status_code=404,
        detail=f"配置 {config_name} 未绑定设备（Emulator.Serial 缺失），"
               f"且未配置全局 ResourceDeviceSerial")


@resource_app.get("/{config_name}/status", response_model=CollectorStatusResponse)
def resource_status(config_name: str):
    """查询采集器是否在跑（按该 config 绑定的设备）。"""
    name = _normalize_config(config_name)
    serial = _config_device_serial(name)
    collector = collector_registry.get(serial)
    return CollectorStatusResponse(config_name=name, running=bool(collector and collector.running))


@resource_app.post("/{config_name}/start", response_model=CollectorStatusResponse)
def resource_start(config_name: str, interval: int = Query(default=300, ge=30, le=86400)):
    """启动该配置绑定设备的资源采集器。"""
    name = _normalize_config(config_name)
    serial = _config_device_serial(name)
    try:
        from module.server.app import _active_resource_config
        collector_registry.start(serial, interval=interval,
                                 active_config_fn=_active_resource_config)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise HTTPException(status_code=500, detail=f"启动失败: {e}") from e
    return CollectorStatusResponse(config_name=name, running=True)


@resource_app.post("/{config_name}/stop", response_model=CollectorStatusResponse)
async def resource_stop(config_name: str):
    """停止采集器。

    **不能直接在事件循环里调 stop**：它内部 `join(timeout=5)` 并关闭桥接，
    而关桥要拿 eval 持有的锁（frida 的 eval 没有超时，游戏正在加载时
    PyGILState_Ensure 可阻塞数秒以上）。同步执行会把整个 FastAPI 事件
    循环冻住，期间所有 API/WebSocket 全部卡死。丢进线程池执行，接口本身
    立即返回。
    """
    name = _normalize_config(config_name)
    serial = _config_device_serial(name)
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, collector_registry.stop, serial)
    except Exception as e:
        logger.exception(e)
        raise HTTPException(status_code=500, detail=f"停止失败: {e}") from e
    return CollectorStatusResponse(config_name=name, running=False)


@resource_app.post("/{config_name}/collect", response_model=CollectNowResponse)
async def resource_collect(config_name: str):
    """立即采集一次（同步执行，用于调试）。

    用 `collect_once` 而不是 `start`：后者会给该 config 建一个**常驻**
    采集器（默认每天 04:00 + 6h 心跳），绕过 `ResourceEnable` 开关，
    状态还永远显示 running。手动采一次就只采一次。
    """
    name = _normalize_config(config_name)
    serial = _config_device_serial(name)

    loop = asyncio.get_running_loop()
    try:
        from module.server.app import _active_resource_config

        def _write_dir():
            return _active_resource_config() or name

        collector = await loop.run_in_executor(
            None, lambda: collector_registry.collect_once(serial, active_config_fn=_write_dir)
        )
    except Exception as e:
        logger.exception(e)
        return CollectNowResponse(success=False, message=str(e))

    key = collector._last_role_key or _resolve_role(name, "")
    stored_config = collector._last_write_config or name
    today = date.today().isoformat()
    day_data = store.load_day(stored_config, key, today)
    return CollectNowResponse(
        success=True,
        message="已采集",
        role_key=key,
        sample_count=len(day_data.get("samples") or []),
    )


@resource_app.post("/{config_name}/migrate", response_model=MigrateResponse)
def resource_migrate(
    config_name: str,
    role_key: str = Query(default="", description="把旧版无角色数据迁给哪个角色"),
):
    """把旧版 `log/resource/<config>/<date>.json` 迁移到角色目录下。

    升级前采集的数据没有角色信息，只有你确认当时用的是哪个角色时才应迁移。
    """
    name = _normalize_config(config_name)
    key = _resolve_role(name, role_key)
    if key == store.UNKNOWN_ROLE:
        raise HTTPException(status_code=400, detail="没有可迁移的目标角色，请先采集一次")
    migrated = store.migrate_legacy(name, key)
    return MigrateResponse(
        config_name=name, role_key=key, migrated=migrated,
        message=f"已迁移 {migrated} 个文件" if migrated else "没有需要迁移的文件",
    )


@resource_app.get("/{config_name}/stream")
async def resource_stream(
    config_name: str,
    date_text: str = Query(default="", alias="date", description="YYYY-MM-DD，默认今天"),
    role_key: str = Query(default="", description="角色键；留空用最近更新的角色"),
):
    """当日资源的 SSE 推送：数值有变化时推一条 `event: snapshot`。"""
    name = _normalize_config(config_name)
    fixed_day = _parse_date(date_text).isoformat() if date_text else ""

    async def event_stream():
        last_signature = None
        while True:
            # 未显式指定日期时按当前日历日动态滚动，避免跨午夜停留在前一天
            day = fixed_day or date.today().isoformat()
            # 每次重新解析角色：切号后会自动跟随到新角色（磁盘 I/O 放线程池避免阻塞事件循环）
            def _read_snapshot():
                key = _resolve_role(name, role_key)
                return key, store.build_day_view(name, key, day, excluded=_excluded())

            key, view = await asyncio.to_thread(_read_snapshot)
            signature = json.dumps(
                [day, key, [[i["id"], i["count"]] for i in view["items"]]],
                ensure_ascii=False,
            )
            if signature != last_signature:
                last_signature = signature
                payload = json.dumps(view, ensure_ascii=False)
                yield f"event: snapshot\ndata: {payload}\n\n"
            else:
                yield ": keepalive\n\n"
            await asyncio.sleep(10)

    response = StreamingResponse(event_stream(), media_type="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Connection"] = "keep-alive"
    response.headers["X-Accel-Buffering"] = "no"
    return response
