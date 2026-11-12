# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import json
from fastapi import APIRouter, Body
from pathlib import Path

from module.config.utils import write_file
from module.logger import logger
from module.ocr.rpc import shutdown_ocr_server
from module.server.main_manager import MainManager
from module.server.updater import Updater
from module.server.i18n import I18n

home_app = APIRouter(
    prefix="/home",
    tags=["home"],
)


@home_app.get('/test')
async def home_test():
    return {'message': 'test'}


#  gcc -Wall -pedantic -shared -fPIC -o group_work.so group_work.c -lwiringPi
@home_app.get('/home_menu')
async def home_menu():
    return {'Home': [], 'Updater': [], 'Tool': []}


@home_app.post('/notify_test')
async def notify_test(setting: str, title: str, content: str):
    from module.notify.notify import Notifier
    try:
        notifier = Notifier(setting, True)
        if notifier.push(title=title, content=content):
            del notifier
            return True
        else:
            del notifier
            return False
    except Exception as e:
        logger.exception(e)
        return str(e)


@home_app.get('/kill_server')
async def kill_server():
    shutdown_ocr_server()
    MainManager.signal_kill_server = True
    return 'success'


@home_app.get('/update_info')
async def update_info():
    try:
        updater = Updater()
        result = {'is_update': updater.check_update(),
                  'branch': updater.current_branch(),
                  'current_commit': updater.current_commit(),
                  'latest_commit': updater.latest_commit(),
                  'commit': updater.get_commit(n=15),
                  }
        return result
    except Exception as e:
        logger.error(e)
        return None


@home_app.get('/execute_update')
async def execute_update():
    # 下拉仓库 -> 关闭所有脚本进程 -> 最后重启oasx
    try:
        updater = Updater()
        updater.execute_pull()
    except Exception as e:
        logger.error(e)
    return '手动更新将会立即结束运行中的脚本服务, 最后你还需重启oasx'


@home_app.put('/chinese_translate')
async def chinese_translate(data: dict = Body(...)):
    try:
        I18n.save_zh_cn(data)
    except Exception as e:
        logger.error(e)
    return True


@home_app.get('/additional_translate')
async def additional_translate() -> dict:
    try:
        data = I18n.load_additions()
        return data
    except Exception as e:
        logger.error(e)
    return {}


@home_app.get('/i18n_full')
async def i18n_full() -> dict:
    """完整的中文翻译映射（含小写枚举值）。

    参数页的下拉项是枚举原始值（ignore / wait_10s / restart …），
    /task_name_translate 只返回首字母大写的键，覆盖不到；前端拉这份
    完整表即可把参数名、说明、枚举值一并翻译。
    """
    try:
        return I18n.load_zh_cn()
    except Exception as e:
        logger.error(e)
    return {}


@home_app.get('/task_name_translate')
async def task_name_translate() -> dict:
    """任务名 → 中文显示名。

    统计页展示的是日志里的任务类名（`Exploration` / `RealmRaid` …），
    直接显示对用户不友好。这里从 `module/config/i18n/zh-CN.json` 取对照表，
    前端拉一次缓存即可。

    只返回「键是大写开头、值是非 ASCII」的条目——这类才是任务/界面名的翻译，
    能滤掉大量 `xxx_help` 之类的参数说明。
    """
    try:
        data = I18n.load_zh_cn()
        result = {}
        for key, value in data.items():
            if not key or not key[0].isupper():
                continue
            if not isinstance(value, str) or not value:
                continue
            # 只保留含中文的（排除 "Assets" -> "Assets" 这种自反条目）
            if not any('\u4e00' <= ch <= '\u9fff' for ch in value):
                continue
            result[key] = value
        return result
    except Exception as e:
        logger.exception(e)
        return {}


@home_app.get('/export_diagnostic')
async def export_diagnostic(config_name: str = ''):
    from module.server.diagnostic import build_diagnostic_zip
    try:
        zip_path = build_diagnostic_zip(config_name)
        return {'success': True, 'path': str(zip_path)}
    except Exception as e:
        logger.exception(e)
        return {'success': False, 'path': '', 'error': str(e)}
