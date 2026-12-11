# This Python file uses the following encoding: utf-8
# @author runhey
# 脚本进程
# github https://github.com/runhey
import sys, os
import signal
import time
import asyncio
import multiprocessing
from asyncio import QueueEmpty, CancelledError, sleep
from enum import Enum

from module.logger import logger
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
        self.config_name = config_name  # config_name
        self.log_pipe_out, self.log_pipe_in = multiprocessing.Pipe(False)
        self.state_queue = multiprocessing.Queue()
        self.state: ScriptState = ScriptState.INACTIVE
        self._process = None
        self._watchdog_restarts: list[float] = []
        # start/stop 互斥：看门狗、前端 ws、启动预热三路都可能并发调用，
        # 而 start 内有 await 点（broadcast、收尾采集），交错执行会让两个
        # 调用都通过 is_alive() 检查、各自 spawn 一个子进程（双进程互踩）。
        # 用实例级锁把启停全程串行化。
        self._lifecycle_lock = asyncio.Lock()

    async def start(self):
        async with self._lifecycle_lock:
            self.state = ScriptState.RUNNING
            await self.broadcast_state({"state": _state_text(self.state)})
            if self._process:
                logger.warning(f'Script {self.config_name} is initialized')
            if self._process and self._process.is_alive():
                logger.warning(f'Script {self.config_name} is already running and first stop it')
                # 必须 await：stop() 是协程，裸调用只会创建一个永不执行的
                # 协程对象，旧进程不会被 terminate，新旧两个脚本并存互踩
                # （抢 minitouch、同点一个游戏 → GameTooManyClickError 刷屏）。
                # 重启场景不做收尾采集：新进程 on_task_start 会采一次基线。
                await self._stop_unlocked(collect_final=False)
            self._process = multiprocessing.Process(target=func,
                                                    args=(self.config_name, self.state_queue, self.log_pipe_in,),
                                                    name=self.config_name,
                                                    daemon=True
                                                    )
            self._process.start()
            # 资源采集：脚本启动时抓一次基线
            self._notify_resource("on_task_start")

    async def stop(self, collect_final: bool = True):
        async with self._lifecycle_lock:
            await self._stop_unlocked(collect_final=collect_final)

    async def _stop_unlocked(self, collect_final: bool = True):
        """停止子进程；调用方必须已持有 _lifecycle_lock。"""
        self.state = ScriptState.INACTIVE
        await self.broadcast_state({"state": _state_text(self.state)})
        # 资源采集：脚本结束前记录收尾数值。
        #
        # **必须等它采完再杀进程**：采集要 attach 游戏（0.5~1.3s），
        # 而 terminate 会立刻结束子进程、模拟器也可能被关。这里把收尾
        # 采集丢到线程里跑并等它返回，超时上限 5s，不影响正常停止速度。
        # collect_final=False 用于"停了马上重启"的场景，跳过收尾采集。
        if collect_final:
            await self._collect_final_async()
        if self._process is None:
            logger.warning(f'Script {self.config_name} process is removed')
            return
        if not self._process.is_alive():
            logger.warning(f'Script {self.config_name} is not running')
            return
        self._process.terminate()
        self._process.join(timeout=0.7)
        if self._process.is_alive():
            logger.error(f'Script {self.config_name} subprocess terminate failed')
            self._process.kill()
            # kill 后补一次 join，避免 SIGKILL 后进程残留成僵尸
            self._process.join(timeout=2)
        self._process = None

    async def _collect_final_async(self) -> None:
        """在杀进程前把收尾采样做完，最多等 5 秒。"""
        try:
            from module.resource.collector import collector_registry

            collector = collector_registry.get(self.config_name)
            if collector is None:
                return
        except Exception as e:
            logger.warning(f'[Resource] 通知采集器失败: {e}')
            return

        loop = asyncio.get_running_loop()
        try:
            await asyncio.wait_for(
                loop.run_in_executor(None, collector.collect_final_once),
                timeout=5.0,
            )
            logger.info(f'[Resource] {self.config_name} 收尾采集完成')
        except asyncio.TimeoutError:
            logger.warning(f'[Resource] {self.config_name} 收尾采集超时，跳过')
        except Exception as e:
            logger.warning(f'[Resource] {self.config_name} 收尾采集失败: {e}')

    def _notify_resource(self, event: str) -> None:
        """把脚本启停事件转给资源采集器，触发一次采集。

        采集器在自己的线程里跑，这里只是打个标记，
        不阻塞启停流程（attach 要 0.5~1.3s，不能卡在这里）。
        """
        try:
            from module.resource.collector import collector_registry

            collector = collector_registry.get(self.config_name)
            if collector is None:
                return
            handler = getattr(collector, event, None)
            if callable(handler):
                handler()
                logger.info(f'[Resource] {self.config_name} {event} → 已请求采集')
        except Exception as e:
            logger.warning(f'[Resource] 通知采集器失败: {e}')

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
                    continue

                logger.warning(f'[{self.config_name}] Script process died, restarting automatically')
                self._watchdog_restarts.append(now)
                await self.start()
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
                        data = {'state': _state_text(data['state'])}
                    await self.broadcast_state(data)
                except QueueEmpty as e:
                    logger.warning(f'QueueEmpty: {e}')
                    await sleep(0.5)
                    continue
                except Exception as e:
                    logger.error(f'Error: {e}')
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
        raise


if __name__ == '__main__':
    p = ScriptProcess('oas1')
    p.start()
    from time import sleep
    sleep(10)
    logger.info(p._process.exitcode)


