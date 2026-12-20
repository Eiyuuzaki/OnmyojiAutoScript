# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import asyncio
import os
from pathlib import Path
from ipaddress import ip_address
from secrets import compare_digest

from contextlib import asynccontextmanager

from starlette.datastructures import Headers

import argparse
from starlette import status
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from fastapi import FastAPI, Request

from module.logger import logger
from module.base.path_safety import PathSafetyError
from module.server.auth_middleware import AuthMiddleware
from module.server.auth_router import auth_app
from module.ocr.rpc import shutdown_ocr_server
from module.server.home_router import home_app, update_coordinator
from module.server.script_router import script_app
from module.server.tool_router import tool_app
from module.server.resource_router import resource_app
from module.server.huijuan_router import huijuan_app
from module.server.activity_router import activity_app
from module.server.role_router import role_app
from module.server.notify_router import notify_app, ensure_foster_loop, stop_foster_loop
from module.server.huijuan_alert_router import (
    alert_app,
    ensure_huijuan_alert_loop,
    stop_huijuan_alert_loop,
)
from module.server.stats_router import stats_app
from module.server.device_router import device_app
from module.server.log_router import log_app
from module.server.transfer_router import transfer_app
from module.server.setting import State
from module.server.main_manager import mm
from module.server.script_process import ScriptState
from starlette.staticfiles import StaticFiles


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await on_startup()
        ensure_foster_loop()
        ensure_huijuan_alert_loop()
        yield
    finally:
        await on_shutdown()


class OASApplication(FastAPI):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        except ClientDisconnect:
            if scope['type'] != 'http':
                raise
            logger.warning(
                f"Client disconnected during {scope.get('method', '')} "
                f"{scope.get('path', '')}"
            )


app = OASApplication(
    title='OAS',
    description='OAS web service',
    version='0.0.0',
    lifespan=lifespan,
)

app.add_middleware(AuthMiddleware)


app.include_router(auth_app)
app.include_router(home_app)
# transfer 必须先于 script_app：script_app 里有 `/{script_name}/...`
# 这类通配路由，注册在它后面的 `/config/export` 会被抢先匹配成
# script_name="config"。
app.include_router(transfer_app)
app.include_router(script_app)
app.include_router(tool_app)
app.include_router(resource_app)
app.include_router(huijuan_app)
app.include_router(activity_app)
app.include_router(role_app)
app.include_router(notify_app)
app.include_router(alert_app)

app.include_router(stats_app)
app.include_router(device_app)
app.include_router(log_app)

annotator_static_dir = Path(__file__).resolve().parent / "web" / "annotator" / "static"


class NoCacheStaticFiles(StaticFiles):
    """
    静态资源响应加 Cache-Control: no-cache：
    浏览器仍可缓存，但每次都携带 ETag 回源校验，未变更返回 304。
    StaticFiles 默认不下发 Cache-Control，Edge 等按启发式缓存旧 JS，
    前端更新后页面会继续执行旧脚本（表现为控件读不到数据/点了没反应）。
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


if annotator_static_dir.exists():
    app.mount("/tool/annotator/static", NoCacheStaticFiles(directory=str(annotator_static_dir)), name="annotator_static")


async def on_startup():
    """
    app.state 的生命周期在定义app的时候就有了
    :return:
    """
    logger.info('OAS web service startup done')
    mm.ensure_background_loop()
    # adb server 重启会丢失 TCP serial 注册，先预热已配置设备再拉起脚本/采集器
    from module.server.adb_util import preheat_configured_serials
    await asyncio.to_thread(preheat_configured_serials)
    if app.state.script_instances:
        await mm.restart_processes(app.state.script_instances)

    # 资源采集器：按 deploy.yaml 的 Resource 段决定是否自启
    _start_resource_collectors()


def _start_resource_collectors() -> None:
    """按设备启动资源采集器。

    资产采集跟设备上的游戏进程走，不跟调度器走：设备清单 =
    deploy 明确配置的 ResourceDeviceSerial（优先）∪ 各 config JSON 里
    的 Emulator.Serial（去重）。写入目录名在采集时动态解析为
    "活跃调度器名"（_active_resource_config），无运行中的调度器用 "device"。
    """
    from module.resource.collector import collector_registry

    try:
        deploy = State.deploy_config
        if not getattr(deploy, 'ResourceEnable', False):
            logger.info('[Resource] 采集器未启用（deploy.yaml → Resource.Enable）')
            return

        interval = int(getattr(deploy, 'ResourceInterval', 0) or 0)
        daily_at = getattr(deploy, 'ResourceDailyAt', None) or None
        heartbeat = int(getattr(deploy, 'ResourceHeartbeat', 21600) or 0)
        serial = getattr(deploy, 'ResourceDeviceSerial', None) or None
        package = getattr(deploy, 'ResourcePackage', None) or None
        frida_local = getattr(deploy, 'ResourceFridaServer', None) or None

        serials = []
        if serial:
            serials.append(serial)
        else:
            # 未明确配置设备时，收集各 config 声明的模拟器 serial（去重保序）
            for name in mm.all_script_files():
                try:
                    cfg = mm.config_cache(name)
                    s = getattr(getattr(cfg, 'Emulator', None), 'Serial', None)
                    if s and s not in serials:
                        serials.append(s)
                except Exception as e:
                    logger.warning(f'[Resource] 读取 {name} 的设备配置失败: {e}')
        if not serials:
            logger.warning('[Resource] 未配置 ResourceDeviceSerial 且各 config '
                           '无 Emulator.Serial，采集器无法启动')

        for s in serials:
            # start 的第一个参数就是 device_serial，不能重复传
            collector_registry.start(
                s,
                interval=interval,
                daily_at=daily_at,
                heartbeat_seconds=heartbeat,
                package=package,
                frida_server_local=frida_local,
                active_config_fn=_active_resource_config,
            )
            logger.info(f'[Resource] 采集器已启动: {s}')
    except Exception as e:
        logger.exception(f'[Resource] 启动采集器失败: {e}')


def _active_resource_config() -> str:
    """当前运行中的调度器名（写入资产时用作目录名）；无则返回空串。"""
    try:
        running = sorted(
            name for name, process in mm._process_snapshot()
            if process.state == ScriptState.RUNNING
        )
        return running[0] if running else ''
    except Exception as e:
        logger.warning(f'[Resource] 活跃调度器查询失败: {e}')
        return ''


async def _stop_notify_loops() -> None:
    foster_ok, huijuan_ok = await asyncio.gather(
        asyncio.to_thread(stop_foster_loop),
        asyncio.to_thread(stop_huijuan_alert_loop),
    )
    failed = []
    if not foster_ok:
        failed.append('寄养提醒')
    if not huijuan_ok:
        failed.append('绘卷提醒')
    if failed:
        raise RuntimeError('、'.join(failed) + '线程未在期限内退出')


async def on_shutdown():
    logger.info('OAS web service shutting down')
    errors = []

    async def capture(name, operation):
        try:
            await operation
        except Exception as e:
            errors.append(f'{name}: {e}')
            logger.exception(f'{name}关闭失败: {e}')

    await capture('更新任务', update_coordinator.close())
    await capture('提醒线程', _stop_notify_loops())
    await capture('脚本进程', mm.shutdown())

    from module.resource.collector import collector_registry
    from module.server.bridge_pool import bridge_pool
    from module.server.tool import annotator_manager
    await capture('资源采集器', asyncio.to_thread(collector_registry.stop_all))
    await capture('内存桥接池', asyncio.to_thread(bridge_pool.close_all))
    await capture('标注会话', asyncio.to_thread(annotator_manager.shutdown))
    await capture('OCR 服务', asyncio.to_thread(shutdown_ocr_server))

    if errors:
        raise RuntimeError('; '.join(errors))
    logger.info('OAS web service shutdown done')


@app.exception_handler(PathSafetyError)
async def invalid_config_path(request: Request, exc: PathSafetyError):
    return JSONResponse(status_code=400, content={'detail': '配置或资源名称无效'})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    if isinstance(exc, ClientDisconnect):
        raise exc
    logger.error(f"Internal Server Error: ", exc_info=True)

    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={'message': 'Internal Server Error'},
    )


def fastapi_app():
    parser = argparse.ArgumentParser(description="OAS web service")
    parser.add_argument(
        "-k", "--key", type=str, help="Password of OAS. No password by default"
    )
    parser.add_argument(
        "--cdn",
        action="store_true",
        help="Use jsdelivr cdn for pywebio static files (css, js). Self host cdn by default.",
    )
    parser.add_argument(
        "--run",
        nargs="+",
        type=str,
        help="Run OAS by config names on startup",
    )
    args, _ = parser.parse_known_args()
    if args.key is not None:
        os.environ['OAS_API_KEY'] = args.key
    # ------------------------------------------------------------------------------------------------------------------

    runs = None
    if args.run:
        runs = args.run
    elif State.deploy_config.Run:
        # TODO: refactor poor_yaml_read() to support list
        tmp = State.deploy_config.Run.split(",")
        runs = [l.strip(" ['\"]") for l in tmp if len(l)]
    # ------------------------------------------------------------------------------------------------------------------
    app.state.script_instances = runs

    return app
