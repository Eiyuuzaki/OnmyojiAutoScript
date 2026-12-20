# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import asyncio
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from fastapi import WebSocket, WebSocketDisconnect
from datetime import datetime
from module.config.utils import convert_to_underscore

from module.logger import logger
from module.server.main_manager import mm
from module.server.script_process import ScriptProcess, ScriptState

from tasks.Component.config_base import TimeDelta


script_app = APIRouter()
_registry_lock = asyncio.Lock()


@script_app.get('/test')
async def script_test():
    return 'success'

@script_app.get('/script_menu')
async def script_menu():
    return mm.config_cache('template').gui_menu_list
# ----------------------------------   配置文件管理   ----------------------------------
@script_app.get('/config_list')
async def config_list():
    return mm.all_script_files()

@script_app.post('/config_copy')
async def config_copy(file: str, template: str = 'template'):
    mm.copy(file, template)
    return mm.all_script_files()

@script_app.get('/config_new_name')
async def config_new_name():
    return mm.generate_script_name()

@script_app.get('/config_all')
async def config_all():
    return mm.all_json_file()


@script_app.put('/config')
async def config_rename(old_name: str = '', new_name: str = ''):
    """
    update config name
    :param old_name: old config name
    :param new_name: new config name
    :return: True or False
    """
    async with _registry_lock:
        if old_name == new_name or new_name == '':
            return False

        sp = None
        if new_name in mm.script_process:
            target = mm.script_process[new_name]
            try:
                target_alive = target.is_process_alive()
            except Exception:
                target_alive = True
            if target_alive or target.state != ScriptState.INACTIVE:
                raise HTTPException(status_code=409, detail='Target script process is active, rename refused')

        if old_name in mm.script_process:
            sp = mm.script_process[old_name]
            try:
                old_alive = sp.is_process_alive()
            except Exception:
                old_alive = True
            if sp.state != ScriptState.INACTIVE or old_alive:
                if not await sp.stop():
                    logger.error(f'Script {old_name} process is still running; rename refused')
                    raise HTTPException(status_code=409, detail='Script process still running, rename refused')

            try:
                old_alive = sp.is_process_alive()
            except Exception:
                old_alive = True
            if old_alive:
                mm.script_process[old_name] = sp
                raise HTTPException(status_code=409, detail='Script process still running, rename refused')
            if mm.script_process.get(old_name) is sp:
                del mm.script_process[old_name]

        try:
            renamed = mm.rename(old_name, new_name)
        except Exception as e:
            if sp is not None and old_name not in mm.script_process:
                mm.script_process[old_name] = sp
            logger.error(f'Rename failed: {e}')
            raise HTTPException(status_code=400, detail='Rename failed') from e

        if not renamed:
            if sp is not None and old_name not in mm.script_process:
                mm.script_process[old_name] = sp
            raise HTTPException(status_code=400, detail='Rename failed')
        return True


@script_app.delete('/config')
async def config_delete(name: str = ''):
    """
    delete config file
    :param name: config name
    :return: True or False
    """
    async with _registry_lock:
        if name == '' or name == 'template':
            raise HTTPException(status_code=400, detail='Delete failed')

        sp = None
        if name in mm.script_process:
            sp = mm.script_process[name]
            try:
                process_alive = sp.is_process_alive()
            except Exception:
                process_alive = True
            if sp.state != ScriptState.INACTIVE or process_alive:
                if not await sp.stop():
                    logger.error(f'Script {name} process is still running; delete refused')
                    raise HTTPException(status_code=409, detail='Script process still running, delete refused')

            try:
                process_alive = sp.is_process_alive()
            except Exception:
                process_alive = True
            if process_alive:
                mm.script_process[name] = sp
                raise HTTPException(status_code=409, detail='Script process still running, delete refused')
            if mm.script_process.get(name) is sp:
                del mm.script_process[name]

        try:
            deleted = mm.delete(name)
        except Exception as e:
            if sp is not None and name not in mm.script_process:
                mm.script_process[name] = sp
            logger.error(f'Delete failed: {e}')
            raise HTTPException(status_code=400, detail='Delete failed') from e

        if not deleted:
            if sp is not None and name not in mm.script_process:
                mm.script_process[name] = sp
            raise HTTPException(status_code=400, detail='Delete failed')
        return True


@script_app.put('/config/task/copy')
async def task_copy(task_name: str, dest_config_name: str, source_config_name: str):
    if dest_config_name not in mm.script_process or source_config_name not in mm.script_process:
        return False
    source_task = getattr(mm.config_cache(source_config_name).model, convert_to_underscore(task_name), None)
    if source_task is None:
        return False
    return mm.config_cache(dest_config_name).model.copy_script_task(task_name, source_task)


@script_app.put('/config/task/group/copy')
async def task_group_copy(task_name: str, group_name: str, dest_config_name: str, source_config_name: str):
    if dest_config_name not in mm.script_process or source_config_name not in mm.script_process:
        return False
    source_task = getattr(mm.config_cache(source_config_name).model, convert_to_underscore(task_name), None)
    if source_task is None:
        return False
    return mm.config_cache(dest_config_name).model.copy_task_group(task_name, group_name, source_task)


# ---------------------------------   脚本实例管理   ----------------------------------
@script_app.get('/{script_name}/start')
async def script_start(script_name: str):
    async with _registry_lock:
        if script_name not in mm.script_process:
            mm.script_process[script_name] = ScriptProcess(script_name)
        if not await mm.script_process[script_name].start():
            raise HTTPException(status_code=409, detail='Script process still running, start refused')
    return

@script_app.get('/{script_name}/stop')
async def script_stop(script_name: str):
    if script_name not in mm.script_process:
        logger.warning(f'[{script_name}] script process does not exist')
        return
    await mm.script_process[script_name].stop()
    return

@script_app.get('/{script_name}/{task}/args')
async def script_task(script_name: str, task: str):
    return mm.config_cache(script_name).model.script_task(task)

@script_app.put('/{script_name}/{task}/{group}/{argument}/value')
async def script_task(script_name: str, task: str, group: str, argument: str, types: str, value):
    try:
        match types:
            case 'integer':
                value = int(value)
            case 'number':
                value = float(value)
            case 'boolean':
                if isinstance(value, str):
                    logger.warning(f'[{script_name}] script argument {argument} value is string, try to convert to bool')
                    if value.lower() in ['true', '1']:
                        value = True
                    elif value.lower() in ['false', '0']:
                        value = False
                    else:
                        raise ValueError(f'Invalid boolean value: {value}')
                value = bool(value)
            case 'string':
                pass
            case 'date_time':
                value = datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
            case 'time_delta':
                # strptime 是个好东西，但是不能解析00的天数
                day = int(value[1])
                date_time = datetime.strptime(value[3:], '%H:%M:%S')
                value = TimeDelta(days=day, hours=date_time.hour, minutes=date_time.minute, seconds=date_time.second)
            case 'time':
                value = datetime.strptime(value, '%H:%M:%S').time()
            case _: pass
    except Exception as e:
        # 类型不正确
        raise HTTPException(status_code=400, detail=f'Argument type error: {e}')
    return mm.config_cache(script_name).model.script_set_arg(task, group, argument, value)


@script_app.put('/{script_name}/{task}/sync_next_run')
async def sync_next_run(script_name: str, task: str, target_dt: str):
    if script_name not in mm.script_process:
        return False
    config = mm.config_cache(script_name)
    target = datetime.strptime(target_dt, '%Y-%m-%d %H:%M:%S') if target_dt else None
    config.task_delay(task=task, success=True, target=target)
    script_process = mm.script_process[script_name]
    config.get_next()
    await script_process.broadcast_state({"schedule": config.get_schedule_data()})
    return True


# --------------------------------------  SSE  --------------------------------------
@script_app.get('/{script_name}/state')
async def script_task_state(script_name: str):
    async def state_generate_events():
        while True:
            # 生成 SSE 事件数据
            event_data = "data: Hello, SSE!\n\n"
            yield event_data

            # 模拟异步操作，可以替换为您的实际处理逻辑
            await asyncio.sleep(1)

    response = StreamingResponse(state_generate_events(), media_type="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    return response

@script_app.get('/{script_name}/log')
async def script_task_log(script_name: str):
    async def log_generate_events():
        while True:
            # 生成 SSE 事件数据
            event_data = "data: log\n"
            yield event_data

            # 模拟异步操作，可以替换为您的实际处理逻辑
            await asyncio.sleep(1)

    response = StreamingResponse(log_generate_events(), media_type="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    return response

# -------------------------------------- websocket --------------------------------------

@script_app.websocket("/ws/{script_name}")
async def websocket_endpoint(websocket: WebSocket, script_name: str):
    if script_name not in mm.script_process:
        mm.script_process[script_name] = ScriptProcess(script_name)
    script_process = mm.script_process[script_name]
    await script_process.connect(websocket)

    try:
        await script_process.send_json(websocket, {"state": script_process.state})
        config = mm.config_cache(script_name)
        config.get_next()
        await script_process.send_json(websocket, {"schedule": config.get_schedule_data()})

        while True:
            # 初次进入，广播state schedule
            data = await websocket.receive_text()
            if data == 'get_state':
                await script_process.broadcast_state({"state": script_process.state})
            elif data == 'get_schedule':
                config = mm.config_cache(script_name)
                config.get_next()
                await script_process.broadcast_state({"schedule": config.get_schedule_data()})
            elif data == 'start':
                started = await script_process.start()
                if not started:
                    logger.error(f'[{script_name}] script start refused: previous process still running')
            elif data == 'stop':
                await script_process.stop()

    except WebSocketDisconnect:
        logger.warning(f'[{script_name}] websocket disconnect')
        await script_process.disconnect(websocket)
    except Exception as e:
        logger.exception(f'[{script_name}] websocket error: {e}')
        await script_process.disconnect(websocket)
