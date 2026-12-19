# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from pathlib import Path
from ipaddress import ip_address
from secrets import compare_digest

from contextlib import asynccontextmanager

from starlette.datastructures import Headers

import argparse
from starlette import status
from starlette.responses import JSONResponse
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from module.logger import logger
from module.server.home_router import home_app
from module.server.script_router import script_app
from module.server.tool_router import tool_app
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
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"]
)


class PasswordMiddleware:
    """设置口令后，非本机请求必须携带正确口令（X-OAS-Password 或 Bearer）。

    注意：本机判定只看连接来源 IP。同机 Nginx/Caddy 反代会使外部请求
    全被判为本机、口令形同虚设；部署反代时须与本服务不同机，或由反代
    自行增加口令校验。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] not in {'http', 'websocket'}:
            await self.app(scope, receive, send)
            return

        # CORS 预检不带口令头：Password 在 CORS 外层时直接放行 OPTIONS，
        # 否则远程跨源部署的预检会被 401 且无 CORS 头
        if scope['type'] == 'http' and scope.get('method') == 'OPTIONS':
            await self.app(scope, receive, send)
            return

        fastapi_app = scope.get('app')
        password = getattr(getattr(fastapi_app, 'state', None), 'password', '') or ''
        client = scope.get('client')
        local = False
        if client:
            try:
                address = ip_address(client[0])
                mapped = getattr(address, 'ipv4_mapped', None)
                local = address.is_loopback or (
                    mapped is not None and mapped.is_loopback
                )
            except ValueError:
                pass

        if password and not local:
            # 只信任连接来源，不使用 Host 或转发头判断本机请求
            headers = Headers(scope=scope)
            supplied = [headers.get('X-OAS-Password', '')]
            scheme, _, token = headers.get('Authorization', '').partition(' ')
            if scheme.lower() == 'bearer':
                supplied.append(token.strip())
            if scope['type'] == 'websocket':
                # 浏览器 WebSocket 无法设置请求头，允许 query 兜底
                from urllib.parse import parse_qs

                query = parse_qs(scope.get('query_string', b'').decode('utf-8', 'replace'))
                supplied.extend(query.get('password', []))
            expected = str(password).encode('utf-8')
            if not any(
                compare_digest(value.encode('utf-8'), expected)
                for value in supplied
            ):
                if scope['type'] == 'websocket':
                    await send({'type': 'websocket.close', 'code': 1008})
                else:
                    response = JSONResponse(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        content={'message': 'Unauthorized'},
                    )
                    await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


app.state.password = getattr(State.deploy_config, 'Password', '') or ''
app.add_middleware(PasswordMiddleware)

app.include_router(home_app)
app.include_router(script_app)
app.include_router(tool_app)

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
    script_instances = getattr(app.state, 'script_instances', None)
    if script_instances:
        await mm.restart_processes(script_instances)


async def on_shutdown():
    logger.info('OAS web service shutdown done')


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Internal Server Error: ", exc_info=True)

    message = ', '.join(str(arg) for arg in exc.args) if exc.args else str(exc)

    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            'message': message
        },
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
        app.state.password = args.key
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
