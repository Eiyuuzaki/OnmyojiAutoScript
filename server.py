# This Python file uses the following encoding: utf-8
# Copy from https://github.com/LmeSzinc/AzurLaneAutoScript/gui.py


"""
在任何平台把当前 Python 进程（含子线程、子进程）切到北京时间。
• Linux/macOS/WSL 及 Win-Py 3.11+ → TZ='Asia/Shanghai' + time.tzset()
• Win-Py ≤ 3.10            → TZ='CST-8'       + _tzset()（POSIX 语法）
"""
import os, sys, time

if hasattr(time, "tzset"):
    # Unix 全系  /  Windows 3.11+ 走这条
    os.environ["TZ"] = "Asia/Shanghai"     # IANA 名称，glibc/Apple libc 都认识
    time.tzset()
else:
    # 只有旧 Windows 才会落到这里
    import ctypes
    os.environ["TZ"] = "CST-8"             # POSIX 字符串：UTC+8 且无 DST
    for dll in ("ucrtbase", "msvcrt"):     # 新旧 CRT 都试一遍
        try:
            ctypes.CDLL(dll)._tzset()
            break
        except (OSError, AttributeError):
            continue
        
import threading

from module.logger import logger
from module.server.setting import State
from module.server.main_manager import mm
from module.server.auth_middleware import configure_auth
from module.ocr.rpc import ensure_ocr_server_started, shutdown_ocr_server


def create_uvicorn_server(host: str, port: int):
    import uvicorn

    config = uvicorn.Config(
        'module.server.app:fastapi_app',
        host=host,
        port=port,
        factory=True,
    )
    server = uvicorn.Server(config)
    configure_auth(host, port)
    mm.set_uvicorn_server(server)
    return server


def fun(ev: threading.Event):
    import argparse
    import asyncio
    import sys

    # 不知道干啥的照着抄就行了
    if sys.platform.startswith("win"):
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    State.restart_event = ev

    parser = argparse.ArgumentParser(description="Alas web service")
    parser.add_argument(
        "--host",
        type=str,
        help="Host to listen. Default to WebuiHost in deploy setting",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        help="Port to listen. Default to WebuiPort in deploy setting",
    )
    parser.add_argument(
        "-k", "--key", type=str, help="Password of alas. No password by default"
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
        help="Run alas by config names on startup",
    )
    args, _ = parser.parse_known_args()

    host = args.host or State.deploy_config.WebuiHost or "127.0.0.1"
    try:
        port = args.port or int(State.deploy_config.WebuiPort) or 22270
    except (TypeError, ValueError):
        logger.warning(f"WebuiPort 配置无效：{State.deploy_config.WebuiPort!r}，回退到 22270")
        port = 22270
    # 未设口令时仅允许本机绑定，避免局域网未授权控制
    password = args.key or getattr(State.deploy_config, "Password", None)
    if not password and host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(f"未设置 WebUI 口令，拒绝监听 {host}，已改回 127.0.0.1；如需局域网访问请先设置口令")
        host = "127.0.0.1"

    logger.hr("Launcher config")
    logger.attr("Host", host)
    logger.attr("Port", port)
    logger.attr("Reload", ev is not None)

    if args.key is not None:
        os.environ['OAS_API_KEY'] = args.key
    ensure_ocr_server_started()

    server = create_uvicorn_server(host, port)
    try:
        server.run()
    finally:
        mm.set_uvicorn_server(None)
        shutdown_ocr_server()


if __name__ == "__main__":
    fun(None)
