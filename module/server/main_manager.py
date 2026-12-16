# This Python file uses the following encoding: utf-8
# @author runhey
# 主进程的管理
# github https://github.com/runhey
import asyncio
import threading
from contextlib import asynccontextmanager
from threading import Thread

from module.base.path_safety import safe_config_file_path
from module.logger import logger
from module.config.config import Config
from module.server.script_process import ScriptProcess, ScriptState
from module.server.config_manager import ConfigManager


class MainManager(ConfigManager):
    script_process: dict[str: ScriptProcess] = None
    push_data_thread: Thread = None

    def __init__(self, start_background: bool = True) -> None:
        super().__init__()
        self._registry_lock = threading.RLock()
        self._shutdown_event = threading.Event()
        self._uvicorn_server = None
        self._changing_configs: set[str] = set()
        self._start_thread_lock = threading.Lock()
        self._reconcile_task: asyncio.Task | None = None
        self._start_background = start_background
        self.script_process: dict[str: ScriptProcess] = {}
        self._all_script_files = self.all_script_files()
        for script_name in self._all_script_files:
            self.script_process[script_name] = self._attach_process(ScriptProcess(script_name))

    def _attach_process(self, process: ScriptProcess) -> ScriptProcess:
        process._watchdog_restart_handler = self._watchdog_restart_script
        return process

    @asynccontextmanager
    async def _start_guard(self):
        loop = asyncio.get_running_loop()
        acquiring = loop.run_in_executor(None, self._start_thread_lock.acquire)
        try:
            await asyncio.shield(acquiring)
        except asyncio.CancelledError:
            def release_if_acquired(future):
                if future.cancelled():
                    return
                try:
                    if future.result():
                        self._start_thread_lock.release()
                except Exception:
                    return
            acquiring.add_done_callback(release_if_acquired)
            raise
        try:
            yield
        finally:
            self._start_thread_lock.release()

    def ensure_background_loop(self) -> None:
        """在当前主事件循环（与 WebSocket 同一循环）中启动状态/日志协调任务。"""
        if not self._start_background or self._shutdown_event.is_set():
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._reconcile_task
        if task is None or task.done() or task.get_loop() is not running_loop:
            self._reconcile_task = asyncio.create_task(
                self.push_data_handle(), name='main_manager_reconcile'
            )

    @staticmethod
    def config_cache(name: str) -> Config:
        return Config(name)

    def set_uvicorn_server(self, server) -> None:
        self._uvicorn_server = server

    def request_shutdown(self) -> None:
        server = self._uvicorn_server
        if server is None:
            raise RuntimeError('Uvicorn server is not registered')
        server.should_exit = True

    async def shutdown(self) -> None:
        self._shutdown_event.set()
        errors = []
        reconcile = self._reconcile_task
        self._reconcile_task = None
        if reconcile is not None and not reconcile.done():
            try:
                if reconcile.get_loop() is asyncio.get_running_loop():
                    reconcile.cancel()
                    try:
                        await reconcile
                    except asyncio.CancelledError:
                        pass
                else:
                    reconcile.get_loop().call_soon_threadsafe(reconcile.cancel)
            except Exception as e:
                errors.append(f'reconcile: {e}')
        for name, process in self._process_snapshot():
            try:
                await process.dispose()
            except Exception as e:
                errors.append(f'{name}: {e}')
                logger.exception(f'[{name}] Script shutdown failed: {e}')

        thread = self.push_data_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            await asyncio.to_thread(thread.join, 5)
            if thread.is_alive():
                errors.append('process manager thread did not exit')
        if errors:
            raise RuntimeError('; '.join(errors))

    def _process_snapshot(self) -> list[tuple[str, ScriptProcess]]:
        with self._registry_lock:
            return list(self.script_process.items())

    def get_script(self, name: str) -> ScriptProcess | None:
        with self._registry_lock:
            return self.script_process.get(name)

    def get_or_create_script(self, name: str) -> ScriptProcess:
        with self._registry_lock:
            if name in self._changing_configs:
                raise RuntimeError(f'Configuration {name} is being changed')
            process = self.script_process.get(name)
            if process is None:
                process = self._attach_process(ScriptProcess(name))
                self.script_process[name] = process
                self._track_name(name)
            return process

    def _track_name(self, name: str) -> None:
        if name not in self._all_script_files:
            self._all_script_files.append(name)
            self._all_script_files.sort()

    def _untrack_name(self, name: str) -> None:
        if name in self._all_script_files:
            self._all_script_files.remove(name)

    def add_script_file(self, file_name: str) -> ScriptProcess:
        return self.get_or_create_script(file_name)

    async def start_script(self, name: str, from_watchdog: bool = False) -> None:
        self.ensure_background_loop()
        async with self._start_guard():
            target = self.get_or_create_script(name)
            if from_watchdog and target._stop_requested:
                return
            serial = target.device_serial
            if serial is not None:
                for other_name, process in self._process_snapshot():
                    if other_name == name or process.state == ScriptState.INACTIVE:
                        continue
                    if process.device_serial != serial:
                        continue
                    if from_watchdog:
                        logger.warning(
                            f'[DeviceGuard] skip watchdog restart for {name}: '
                            f'{other_name} is already active on serial {serial}'
                        )
                        target.state = ScriptState.INACTIVE
                        await target.broadcast_state(target.state_payload())
                        return
                    logger.warning(
                        f'[DeviceGuard] stop {other_name} before starting {name} '
                        f'on serial {serial}'
                    )
                    await process.stop()
            await target.start(from_watchdog=from_watchdog)
            target.ensure_background_tasks()

    async def _watchdog_restart_script(self, name: str) -> None:
        await self.start_script(name, from_watchdog=True)

    async def stop_script(self, name: str) -> bool:
        process = self.get_script(name)
        if process is None:
            return False
        await process.stop()
        return True

    def _begin_config_change(self, *names: str) -> None:
        with self._registry_lock:
            if any(name in self._changing_configs for name in names):
                raise RuntimeError(f'Configuration operation already in progress: {names}')
            self._changing_configs.update(names)

    def _end_config_change(self, *names: str) -> None:
        with self._registry_lock:
            self._changing_configs.difference_update(names)

    def _restore_process(self, name: str, process: ScriptProcess | None,
                         disposed: bool) -> None:
        disposed = disposed or (process is not None and process._disposed)
        with self._registry_lock:
            if process is not None and not disposed:
                self.script_process[name] = process
            else:
                path = safe_config_file_path(name, allow_template=False)
                if not path.is_file():
                    if process is None:
                        return
                    raise RuntimeError(f'Cannot rollback {name}: configuration file is missing')
                self.script_process[name] = ScriptProcess(name)
                self._attach_process(self.script_process[name])
            self._track_name(name)

    async def rename_config(self, old_name: str, new_name: str) -> bool:
        safe_config_file_path(old_name, allow_template=False)
        safe_config_file_path(new_name, allow_template=False)
        self._begin_config_change(old_name, new_name)
        process = None
        renamed = False
        try:
            with self._registry_lock:
                if new_name in self.script_process:
                    return False
                process = self.script_process.pop(old_name, None)
                self._untrack_name(old_name)
            if process is not None:
                await process.stop()
            if not self.rename(old_name, new_name):
                self._restore_process(old_name, process, disposed=False)
                return False
            renamed = True
            replacement = process or self._attach_process(ScriptProcess(new_name))
            replacement.config_name = new_name
            with self._registry_lock:
                self.script_process[new_name] = replacement
                self._track_name(new_name)
            return True
        except BaseException as operation_error:
            if renamed and not self.rename(new_name, old_name):
                raise RuntimeError(
                    f'Rename {old_name} registration failed and file rollback failed'
                ) from operation_error
            if self.get_script(old_name) is None:
                self._restore_process(old_name, process, disposed=False)
            raise
        finally:
            self._end_config_change(old_name, new_name)

    async def delete_config(self, name: str) -> bool:
        safe_config_file_path(name, allow_template=False)
        self._begin_config_change(name)
        process = None
        disposed = False
        try:
            with self._registry_lock:
                process = self.script_process.pop(name, None)
                self._untrack_name(name)
            if process is not None:
                await process.dispose()
                disposed = True
            deleted = self.delete(name)
        except BaseException:
            if self.get_script(name) is None:
                self._restore_process(name, process, disposed)
            raise
        finally:
            self._end_config_change(name)
        if deleted:
            return True
        self._restore_process(name, process, disposed)
        return False

    def start_push_data_thread(self):
        try:
            asyncio.run(self.push_data_handle())
        except Exception as e:
            logger.exception(e)

    async def push_data_handle(self):
        while not self._shutdown_event.is_set():
            await asyncio.sleep(3)
            if self._shutdown_event.is_set():
                return
            try:
                for name, process in self._process_snapshot():
                    try:
                        if process.state == ScriptState.INACTIVE:
                            await process.stop_background_tasks()
                        else:
                            process.ensure_background_tasks()
                    except Exception as e:
                        logger.exception(f'[{name}] Background task reconcile failed: {e}')
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception(f'Process manager iteration failed: {e}')

    async def restart_processes(self, script_instances: list[str]):
        for instance in script_instances:
            logger.info(f'Restart script {instance}')
            try:
                await self.start_script(instance)
            except FileNotFoundError:
                logger.error(f'{instance} file not found')


mm = MainManager()
