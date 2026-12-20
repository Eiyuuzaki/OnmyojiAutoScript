# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import asyncio
from fastapi import APIRouter, Body, HTTPException

from module.logger import logger
from module.server.main_manager import mm
from module.server.updater import Updater, UpdateCommandError, UpdateTimeoutError
from module.server.i18n import I18n

home_app = APIRouter(
    prefix="/home",
    tags=["home"],
)


class UpdateCoordinator:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._operation: str | None = None
        self._closed = False

    async def run(self) -> bool:
        return await self._run_shared('pull', self._run_update)

    async def info(self) -> dict:
        return await self._run_shared('info', self._run_info)

    async def _run_shared(self, operation: str, factory):
        while True:
            if self._closed:
                raise RuntimeError('Update service is shutting down')
            task = self._task
            if task is None or task.done():
                task = asyncio.create_task(factory())
                self._task = task
                self._operation = operation
                return await asyncio.shield(task)
            if self._operation == operation:
                return await asyncio.shield(task)
            try:
                await asyncio.shield(task)
            except Exception:
                pass

    @staticmethod
    async def _run_update() -> bool:
        return await Updater().execute_pull_async()

    @staticmethod
    async def _run_info() -> dict:
        return await Updater().get_update_info_async()

    async def close(self) -> None:
        self._closed = True
        task = self._task
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


update_coordinator = UpdateCoordinator()


@home_app.get('/test')
async def home_test():
    return {'message': 'test'}


#  gcc -Wall -pedantic -shared -fPIC -o group_work.so group_work.c -lwiringPi
@home_app.get('/home_menu')
async def home_menu():
    return {'Home': [], 'Updater': [], 'Tool': []}


@home_app.post('/notify_test')
def notify_test(setting: str, title: str, content: str) -> bool:
    from module.notify.notify import Notifier
    return Notifier(setting, True).push(title=title, content=content)


@home_app.post('/kill_server')
async def kill_server():
    try:
        mm.request_shutdown()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return 'success'


@home_app.get('/update_info')
async def update_info():
    try:
        return await update_coordinator.info()
    except UpdateTimeoutError as e:
        raise HTTPException(status_code=504, detail=f'更新查询超时，子进程已终止: {e}') from e
    except UpdateCommandError as e:
        raise HTTPException(status_code=502, detail=f'Git 查询失败: {e}') from e
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.exception(f'Update query failed: {e}')
        raise HTTPException(status_code=500, detail=f'更新查询失败: {e}') from e


@home_app.post('/execute_update')
async def execute_update():
    try:
        success = await update_coordinator.run()
    except UpdateTimeoutError as e:
        raise HTTPException(status_code=504, detail=f'更新超时，子进程已终止: {e}') from e
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.exception(f'Update failed: {e}')
        raise HTTPException(status_code=500, detail=f'更新执行失败: {e}') from e
    if not success:
        raise HTTPException(status_code=502, detail='Git pull 连续三次失败')
    return '手动更新已完成, 最后你还需重启oasx'


@home_app.put('/chinese_translate')
async def chinese_translate(data: dict = Body(...)):
    try:
        I18n.save_zh_cn(data)
    except Exception as e:
        logger.error(e)
        return False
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
def export_diagnostic(config_name: str = ''):
    from module.server.diagnostic import build_diagnostic_zip
    try:
        zip_path = build_diagnostic_zip(config_name)
        return {'success': True, 'path': str(zip_path)}
    except Exception as e:
        logger.exception(e)
        return {'success': False, 'path': '', 'error': str(e)}
