# This Python file uses the following encoding: utf-8
# @author runhey
# 脚本进程
# github https://github.com/runhey
import sys, os
import asyncio
import signal
import time
import asyncio
import multiprocessing
import threading
from asyncio import QueueEmpty, CancelledError, sleep
from contextlib import asynccontextmanager
from enum import Enum

from module.logger import logger
from module.config.config import Config
from module.config.instance_guard import InstanceGuard
from module.server.config_manager import ConfigManager
from module.server.script_websocket import ScriptWSManager


def _state_text(state) -> str:
    """ScriptState → 小写字符串（running/inactive/warning/updating）。"""
    name = getattr(state, 'name', None)
    return name.lower() if name else str(state).lower()


class ScriptState(int, Enum):
    INACTIVE = 0
    RUNNING = 1
    WARNING = 2
    UPDATING = 3


class ScriptProcess(ScriptWSManager):

    # 看门狗：每 5 秒检查一次子进程，10 分钟内最多自动拉起 2 次
    WATCHDOG_INTERVAL = 5
    WATCHDOG_WINDOW = 600
    WATCHDOG_MAX_RESTART = 2

    def __init__(self, config_name: str) -> None:
        super().__init__()
        if config_name not in ConfigManager.all_script_files():
            raise FileNotFoundError(f'{config_name}.json not found')
        self.config_name = config_name
        self.log_pipe_out, self.log_pipe_in = multiprocessing.Pipe(False)
        self.state_queue = multiprocessing.Queue()
        self.state: ScriptState = ScriptState.INACTIVE
        self._process = None
        self._watchdog_restarts: list[float] = []
        self._lifecycle_lock = threading.Lock()
        self._tasks_lock = threading.Lock()
        self._background_tasks: dict[str, asyncio.Task] = {}
        self._disposing = False
        self._disposed = False
        self._stop_requested = False
        self._watchdog_restart_handler = None

    @property
    def device_serial(self) -> str | None:
        """返回固定设备 serial；auto/HTTP 配置无法安全参与互斥。"""
        try:
            serial = str(Config(self.config_name, task=None).script.device.serial).strip()
        except Exception:
            return None
        if not serial or serial.lower() in {'auto', 'none', 'null'} or '://' in serial:
            return None
        return serial.replace('：', ':')

    def state_payload(self, state: ScriptState | None = None) -> dict:
        payload = {'state': _state_text(self.state if state is None else state)}
        serial = self.device_serial
        if serial is not None:
            payload['config'] = self.config_name
            payload['serial'] = serial
        return payload

    @asynccontextmanager
    async def _lifecycle(self):
        loop = asyncio.get_running_loop()
        acquiring = loop.run_in_executor(None, self._lifecycle_lock.acquire)
        try:
            await asyncio.shield(acquiring)
        except CancelledError:
            # 执行器可能在线程取消后才取得锁，取得后立即归还。
            def release_if_acquired(future):
                if future.cancelled():
                    return
                try:
                    acquired = future.result()
                except Exception:
                    return
                if acquired:
                    self._lifecycle_lock.release()
            acquiring.add_done_callback(release_if_acquired)
            raise
        try:
            yield
        finally:
            self._lifecycle_lock.release()

    @staticmethod
    async def _wait_for_cleanup(coroutine):
        task = asyncio.ensure_future(coroutine)
        try:
            return await asyncio.shield(task)
        except CancelledError:
            await task
            raise

    async def start(self, from_watchdog: bool = False):
        if from_watchdog and self._stop_requested:
            return
        if not from_watchdog:
            self._stop_requested = False
        if self._disposing or self._disposed:
            raise RuntimeError(f'Script {self.config_name} is disposed')
        async with self._lifecycle():
            if from_watchdog and self._stop_requested:
                return
            if self._disposing or self._disposed:
                raise RuntimeError(f'Script {self.config_name} is disposed')
            process = self._process
            if process is not None and process.is_alive():
                logger.warning(f'Script {self.config_name} is already running and first stop it')
                await self._wait_for_cleanup(self._stop_process(collect_final=False))
            elif process is not None:
                self._process = None
                self._close_process(process)

            process = multiprocessing.Process(
                target=func,
                args=(self.config_name, self.state_queue, self.log_pipe_in,),
                name=self.config_name,
                daemon=True,
            )
            try:
                process.start()
            except Exception:
                self._process = None
                self.state = ScriptState.INACTIVE
                self._close_process(process)
                await self.broadcast_state(self.state_payload())
                raise

            self._process = process
            self.state = ScriptState.RUNNING
            self._notify_resource('on_task_start')
            await self.broadcast_state(self.state_payload())

    async def stop(self, collect_final: bool = True):
        self._stop_requested = True
        await self._wait_for_cleanup(self._stop_and_detach_tasks(collect_final))

    async def _stop_and_detach_tasks(self, collect_final: bool):
        async with self._lifecycle():
            await self._stop_process(collect_final=collect_final)
        await self.stop_background_tasks()

    async def _stop_process(self, collect_final: bool = True):
        """调用方必须已持有生命周期锁。"""
        try:
            if collect_final:
                await self._collect_final_async()
            process = self._process
            if process is not None:
                if process.is_alive():
                    process.terminate()
                    await asyncio.to_thread(process.join, timeout=0.7)
                if process.is_alive():
                    logger.error(f'Script {self.config_name} subprocess terminate failed')
                    process.kill()
                    await asyncio.to_thread(process.join, timeout=2)
                if process.is_alive():
                    raise RuntimeError(f'Script {self.config_name} subprocess kill failed')
                self._process = None
                self._close_process(process)
        finally:
            process = self._process
            if process is not None and not process.is_alive():
                self._process = None
                self._close_process(process)
            if self._process is None:
                try:
                    await asyncio.to_thread(self._remove_from_instance_queue)
                finally:
                    self.state = ScriptState.INACTIVE
                    await self.broadcast_state(self.state_payload())
            else:
                self.state = ScriptState.WARNING
                await self.broadcast_state(self.state_payload())

    def _close_process(self, process) -> None:
        try:
            process.close()
        except Exception as e:
            logger.warning(f'Script {self.config_name} process handle close failed: {e}')

    def _remove_from_instance_queue(self) -> None:
        InstanceGuard(self.config_name).remove_from_queue()

    async def dispose(self) -> None:
        if self._disposed:
            return
        self._disposing = True
        self._stop_requested = True
        try:
            await self._wait_for_cleanup(self._dispose())
        except Exception:
            self._disposing = False
            raise

    async def _dispose(self) -> None:
        await self.stop_background_tasks()
        async with self._lifecycle():
            await self._stop_process(collect_final=True)
            self._close_ipc()
            self._disposed = True

    def _close_ipc(self) -> None:
        for resource in (self.state_queue, self.log_pipe_in, self.log_pipe_out):
            try:
                resource.close()
            except Exception as e:
                logger.warning(f'Script {self.config_name} IPC close failed: {e}')

    async def _collect_final_async(self) -> None:
        """在杀进程前把收尾采样做完，最多等 5 秒。

        资产采集跟设备走（不跟调度器）：广播给全部采集器——本调度器
        跑在哪个设备上，那个设备的游戏进程就会被收尾采样。
        """
        try:
            from module.resource.collector import collector_registry

            collectors = [c for c in collector_registry.all().values() if c.running]
            if not collectors:
                return
        except Exception as e:
            logger.warning(f'[Resource] 通知采集器失败: {e}')
            return

        loop = asyncio.get_running_loop()

        def collect_one(collector) -> None:
            collector.collect_final_once()

        try:
            await asyncio.wait_for(
                asyncio.gather(*[
                    loop.run_in_executor(None, collect_one, c) for c in collectors
                ]),
                timeout=5.0,
            )
            logger.info(f'[Resource] {self.config_name} 收尾采集完成')
        except asyncio.TimeoutError:
            logger.warning(f'[Resource] {self.config_name} 收尾采集超时，跳过')
        except Exception as e:
            logger.warning(f'[Resource] {self.config_name} 收尾采集失败: {e}')

    def _notify_resource(self, event: str) -> None:
        """把脚本启停事件广播给资源采集器，触发一次采集。

        采集跟设备走：不再按 config 名找采集器（御灵跑起来时 oas1 的
        采集器永远不会被触发）。采集器在自己的线程里跑，这里只是打
        标记，不阻塞启停流程（attach 要 0.5~1.3s，不能卡在这里）。
        """
        try:
            from module.resource.collector import collector_registry

            if event == 'on_task_start':
                collector_registry.notify_task_start()
                logger.info(f'[Resource] {self.config_name} {event} → 已广播采集')
            else:
                collector_registry.notify_task_stop()
        except Exception as e:
            logger.warning(f'[Resource] 通知采集器失败: {e}')

    def ensure_background_tasks(self) -> None:
        if self._disposing or self._disposed:
            return
        running_loop = asyncio.get_running_loop()
        with self._tasks_lock:
            definitions = (
                ('state', self.coroutine_broadcast_state),
                ('log', self.coroutine_broadcast_log),
                ('watchdog', self.coroutine_watchdog),
            )
            for name, factory in definitions:
                task = self._background_tasks.get(name)
                if task is None or task.done() or task.get_loop() is not running_loop:
                    self._background_tasks[name] = asyncio.create_task(
                        factory(), name=f'{name}:{self.config_name}')

    async def stop_background_tasks(self) -> None:
        with self._tasks_lock:
            tasks = list(self._background_tasks.values())
            self._background_tasks.clear()
        current = asyncio.current_task()
        await asyncio.gather(*(
            self._cancel_background_task(task)
            for task in tasks if task is not current
        ))

    @staticmethod
    async def _cancel_background_task(task: asyncio.Task) -> None:
        if task.done():
            return
        task_loop = task.get_loop()
        running_loop = asyncio.get_running_loop()
        if task_loop is running_loop:
            task.cancel()
        else:
            task_loop.call_soon_threadsafe(task.cancel)
        if task_loop is running_loop:
            try:
                await task
            except CancelledError:
                pass
            return

        async def wait() -> None:
            try:
                await task
            except CancelledError:
                pass

        waiter = asyncio.run_coroutine_threadsafe(wait(), task_loop)
        await asyncio.wrap_future(waiter)

    async def coroutine_watchdog(self):
        """脚本子进程看门狗。

        子进程异常退出（断网、脚本错误触发的 exit(1)）后以前没人管，
        GUI 只显示 warning，必须人工点启动。这里按全局配置
        GlobalGame.Emergency.auto_restart_script 决定是否自动拉起，
        并做限频，避免崩溃循环。
        """
        from module.config.config import Config

        while 1:
            await sleep(self.WATCHDOG_INTERVAL)
            try:
                # 用户主动停止 / 服务端退出：不干预
                if self.state == ScriptState.INACTIVE:
                    continue
                if self._process is not None and self._process.is_alive():
                    continue

                try:
                    if not Config(self.config_name).global_game.emergency.auto_restart_script:
                        continue
                except Exception as e:
                    logger.warning(f'[{self.config_name}] Read auto_restart_script failed: {e}')
                    continue

                now = time.time()
                self._watchdog_restarts = [
                    t for t in self._watchdog_restarts if now - t < self.WATCHDOG_WINDOW
                ]
                if len(self._watchdog_restarts) >= self.WATCHDOG_MAX_RESTART:
                    logger.error(f'[{self.config_name}] Script died too often, give up auto restart')
                    self.state = ScriptState.WARNING
                    await self.broadcast_state(self.state_payload())
                    continue

                logger.warning(f'[{self.config_name}] Script process died, restarting automatically')
                self._watchdog_restarts.append(now)
                if self._watchdog_restart_handler is not None:
                    await self._watchdog_restart_handler(self.config_name)
                else:
                    await self.start(from_watchdog=True)
            except CancelledError:
                raise
            except Exception as e:
                logger.error(f'[{self.config_name}] Watchdog error: {e}')
                continue

    async def coroutine_broadcast_state(self):
        try:
            while 1:
                if self.state == ScriptState.INACTIVE:
                    await sleep(1)
                    continue
                await sleep(0.1)
                try:
                    if self.state_queue.empty():
                        await sleep(1)
                        continue
                    data = self.state_queue.get_nowait()
                    if not data:
                        await sleep(0.5)
                        continue
                    if 'state' in data and data['state'] == ScriptState.WARNING:
                        self.state = ScriptState.WARNING
                    # 统一状态格式：IntEnum → 小写字符串（与 REST /state 一致）
                    if 'state' in data:
                        data = self.state_payload(data['state'])
                    await self.broadcast_state(data)
                except QueueEmpty as e:
                    logger.warning(f'QueueEmpty: {e}')
                    await sleep(0.5)
                    continue
                except Exception as e:
                    logger.error(f'Error: {e}')
                    await sleep(1)
                    continue
        except CancelledError as e:
            logger.warning(f'{self.config_name} state coroutine is cancelled')
            return

    async def coroutine_broadcast_log(self):
        try:
            while 1:
                if self.state == ScriptState.INACTIVE:
                    await sleep(1)
                    continue
                await sleep(0.05)
                try:
                    if not self.log_pipe_out.poll():
                        await sleep(0.3)
                        continue
                    log = self.log_pipe_out.recv()
                    if not log:
                        await sleep(0.5)
                        continue
                    await self.broadcast_log(log)
                except EOFError as e:
                    await sleep(0.5)
                    logger.warning(f'EOFError: {e}')
                    continue
                except Exception as e:
                    logger.error(f'Log Error: {e}')
                    await sleep(1)
                    continue
        except CancelledError as e:
            logger.warning(f'{self.config_name} log coroutine is cancelled')
            return


def func(config: str, state_queue: multiprocessing.Queue, log_pipe_in) -> None:
    # 子进程 stdout/stderr 在 Windows 中文系统默认是 gbk；rich 的日志
    # Console 直接用 file.encoding 编码，遇到 emoji（如 KekkaiUtilize 的
    # "⬆️"）会抛 UnicodeEncodeError 打崩整个 script.loop()，表现为一整天的
    # 调度在某个任务处突然 Exit(1)、被看门狗判成 died-too-often 连锁重启。
    # 这里在起日志前把两个流强制成 utf-8，从根上消除编码分叉。
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError, OSError):
            # 流已被重定向成非 TextIO（或平台不支持）时退回默认编码，不阻塞启动
            pass

    def signal_handler(signum, frame):
        logger.info(f'Script {config} received signal {signum}, exiting gracefully')
        log_pipe_in.close()
        state_queue.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    def start_log() -> None:
        try:
            from module.logger import set_file_logger, set_func_logger
            set_file_logger(name=config)
            set_func_logger(log_pipe_in.send)
        except Exception as e:
            logger.exception(f'Start log error')
            logger.error(f'Error: {e}')
            raise
    start_log()
    import time
    try:
        # while 1:
        #     time.sleep(1)
        #     logger.info(f'Script {config} is running')
        #     state_queue.put({"state": ScriptState.RUNNING})
        from script import Script
        script = Script(config_name=config)
        script.state_queue = state_queue
        script.loop()
    except SystemExit as e:
        logger.info(f'Script {config} process exit')
        logger.error(f'Error: {e}')
        state_queue.put({"state": ScriptState.WARNING})
        time.sleep(0.1)
        exit(-1)
    except Exception as e:
        logger.exception(f'Run script {config} error')
        logger.error(f'Error: {e}')
        try:
            state_queue.put({"state": ScriptState.WARNING})
            time.sleep(0.1)
        except Exception:
            pass
        raise

    if getattr(script, 'scheduler_state', None) == 'error':
        logger.error(f'Script {config} stopped with error: {getattr(script, "last_error", None)}')
        state_queue.put({"state": ScriptState.WARNING})
        time.sleep(0.1)
        exit(-1)


if __name__ == '__main__':
    import asyncio

    async def main():
        p = ScriptProcess('oas1')
        await p.start()
        try:
            await sleep(10)
            logger.info(p._process.exitcode)
        finally:
            await p.stop()

    asyncio.run(main())

