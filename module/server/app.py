# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from pathlib import Path

from contextlib import asynccontextmanager

import argparse
from starlette import status
from starlette.responses import JSONResponse
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from module.logger import logger
from module.server.home_router import home_app
from module.server.script_router import script_app
from module.server.tool_router import tool_app
from module.server.resource_router import resource_app
from module.server.huijuan_router import huijuan_app
from module.server.activity_router import activity_app
from module.server.role_router import role_app
from module.server.notify_router import notify_app, ensure_foster_loop
from module.server.huijuan_alert_router import alert_app, ensure_huijuan_alert_loop
from module.server.stats_router import stats_app
from module.server.device_router import device_app
from module.server.log_router import log_app
from module.server.transfer_router import transfer_app
from module.server.setting import State
from module.server.main_manager import mm
from starlette.staticfiles import StaticFiles


@asynccontextmanager
async def lifespan(app: FastAPI):
    await on_startup()
    yield
    await on_shutdown()

app = FastAPI(
    title='OAS',
    description='OAS web service',
    version='0.0.0',
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)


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

# 寄养到期提醒 + 绘卷进度提醒常驻线程
@app.on_event("startup")
def _start_notify_loop():
    ensure_foster_loop()
    ensure_huijuan_alert_loop()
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
    # adb server 重启会丢失 TCP serial 注册，先预热已配置设备再拉起脚本/采集器
    from module.server.adb_util import preheat_configured_serials
    preheat_configured_serials()
    if app.state.script_instances:
        await mm.restart_processes(app.state.script_instances)

    # 资源采集器：按 deploy.yaml 的 Resource 段决定是否自启
    _start_resource_collectors()


def _start_resource_collectors() -> None:
    """按配置启动资源采集器。"""
    from module.resource.collector import collector_registry

    try:
        deploy = State.deploy_config
        if not getattr(deploy, 'ResourceEnable', False):
            logger.info('[Resource] 采集器未启用（deploy.yaml → Resource.Enable）')
            return

        names = getattr(deploy, 'ResourceConfigs', None) or []
        if isinstance(names, str):
            names = [n.strip(" ['\"]") for n in names.split(',') if n.strip()]

        interval = int(getattr(deploy, 'ResourceInterval', 0) or 0)
        daily_at = getattr(deploy, 'ResourceDailyAt', None) or None
        heartbeat = int(getattr(deploy, 'ResourceHeartbeat', 21600) or 0)
        serial = getattr(deploy, 'ResourceDeviceSerial', None) or None
        package = getattr(deploy, 'ResourcePackage', None) or None
        frida_local = getattr(deploy, 'ResourceFridaServer', None) or None

        for name in names:
            collector_registry.start(
                name,
                device_serial=serial,
                interval=interval,
                daily_at=daily_at,
                heartbeat_seconds=heartbeat,
                package=package,
                frida_server_local=frida_local,
            )
            logger.info(f'[Resource] 采集器已启动: {name}')
    except Exception as e:
        logger.exception(f'[Resource] 启动采集器失败: {e}')


async def on_shutdown():
    logger.info('OAS web service shutdown done')
    try:
        from module.resource.collector import collector_registry
        collector_registry.stop_all()
    except Exception:
        pass


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # 客户端在响应写完前断开（轮询设备/统计时关页面、取消请求）会抛
    # ClientDisconnect。这不是服务端错误，降到 warning、不打整段栈，
    # 免得 /device/current、/stats/<name> 的正常断连刷屏误导排障。
    from starlette.requests import ClientDisconnect

    if isinstance(exc, ClientDisconnect):
        logger.warning(f"Client disconnected during {request.method} {request.url.path}")
        # 499 = nginx 风格的"客户端已关闭"语义；starlette 无此常量，用字面量。
        return JSONResponse(
            status_code=499,
            content={'message': 'Client closed request'},
        )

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
