# This Python file uses the following encoding: utf-8
# @author runhey
# 脚本进程
# github https://github.com/runhey
import sys, os
import asyncio
import signal
import multiprocessing
from asyncio import QueueEmpty, CancelledError, sleep
from enum import Enum

from module.logger import logger
from module.server.config_manager import ConfigManager
from module.server.script_websocket import ScriptWSManager


class ScriptState(int, Enum):
    INACTIVE = 0
    RUNNING = 1
    WARNING = 2
    UPDATING = 3


class ScriptProcess(ScriptWSManager):

    def __init__(self, config_name: str) -> None:
        super().__init__()
        if config_name not in ConfigManager.all_script_files():
            raise FileNotFoundError(f'{config_name}.json not found')
        self.config_name = config_name  # config_name
        self.log_pipe_out, self.log_pipe_in = multiprocessing.Pipe(False)
        self.state_queue = multiprocessing.Queue()
        self.state: ScriptState = ScriptState.INACTIVE
        self._process = None
        # 启停串行化：start/stop 含 await 让出点，无锁并发会覆盖 _process 使先起进程成孤儿
        self._lifecycle_lock = asyncio.Lock()

    def is_process_alive(self) -> bool:
        return self._process is not None and self._process.is_alive()

    async def start(self) -> bool:
        """Start the script process; return False if the previous process is still running."""
        async with self._lifecycle_lock:
            previous = self._process
            if previous is not None:
                logger.warning(f'Script {self.config_name} is initialized, first stop it')
                stopped = await self._stop_locked()
                if not stopped:
                    logger.error(f'Script {self.config_name} process is still running; start refused')
                    return False
            process = multiprocessing.Process(target=func,
                                              args=(self.config_name, self.state_queue, self.log_pipe_in,),
                                              name=self.config_name,
                                              daemon=True
                                              )
            try:
                process.start()
            except Exception:
                def alive_or_unknown(candidate):
                    if candidate is None:
                        return False
                    try:
                        return candidate.is_alive()
                    except Exception:
                        # start 状态无法确认时保留引用，避免丢失可能仍存活的进程
                        return True

                self._process = process if alive_or_unknown(process) else (
                    previous if alive_or_unknown(previous) else None
                )
                self.state = ScriptState.WARNING if self._process is not None else ScriptState.INACTIVE
                await self.broadcast_state({"state": self.state})
                raise
            self._process = process
            self.state = ScriptState.RUNNING
            await self.broadcast_state({"state": self.state})
            return True

    async def stop(self) -> bool:
        async with self._lifecycle_lock:
            return await self._stop_locked()

    async def _stop_locked(self) -> bool:
        if self._process is None:
            if self.state != ScriptState.INACTIVE:
                logger.warning(f'Script {self.config_name} has no process reference while state is {self.state}')
            self.state = ScriptState.INACTIVE
            await self.broadcast_state({"state": self.state})
            logger.warning(f'Script {self.config_name} process is removed')
            return True

        process = self._process
        try:
            if process.is_alive():
                process.terminate()
            else:
                logger.warning(f'Script {self.config_name} is not running')

            # join 移到线程执行，不阻塞事件循环；未 start 的 Process 无 _popen，join 会抛错
            if process._popen is not None:
                await asyncio.to_thread(process.join, timeout=0.7)
            if process.is_alive():
                logger.error(f'Script {self.config_name} subprocess terminate failed')
                process.kill()

            # 确认旧进程退出并回收后，才允许启动新进程
            if process._popen is not None:
                await asyncio.to_thread(process.join, timeout=5)
            if process.is_alive():
                logger.error(f'Script {self.config_name} subprocess still alive after kill')
                self.state = ScriptState.WARNING
                await self.broadcast_state({"state": self.state})
                return False
        except Exception as e:
            logger.exception(f'Script {self.config_name} stop failed: {e}')
            self.state = ScriptState.WARNING
            await self.broadcast_state({"state": self.state})
            return False

        self._process = None
        self.state = ScriptState.INACTIVE
        await self.broadcast_state({"state": self.state})
        return True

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


