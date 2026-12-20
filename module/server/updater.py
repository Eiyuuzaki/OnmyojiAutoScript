import asyncio
import datetime
import os
import signal
import subprocess
import time
from typing import Tuple

from deploy.config import ExecutionError
from deploy.git import GitManager
from deploy.pip import PipManager
from deploy.utils import DEPLOY_CONFIG
from module.logger import logger
from module.server.config import DeployConfig


class UpdateTimeoutError(TimeoutError):
    pass


class UpdateCommandError(RuntimeError):
    pass


class Updater(DeployConfig, GitManager, PipManager):
    def __init__(self, file=DEPLOY_CONFIG):
        super().__init__(file=file)
        self.state = 0
        self._last_output_failed = False

    @property
    def delay(self):
        self.read()
        return max(60, int(self.CheckUpdateInterval) * 60)

    @property
    def schedule_time(self):
        self.read()
        t = self.AutoRestartTime
        if t is not None:
            return datetime.time.fromisoformat(t)
        else:
            return None

    def current_branch(self) -> str:
        return self.Branch

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise UpdateTimeoutError('Git query exceeded its total deadline')
        return remaining

    async def _run_to_deadline(self, command: list[str], deadline: float) -> tuple[int, str]:
        return await self._run_command(command, self._remaining(deadline))

    async def _run_checked(self, command: list[str], deadline: float) -> str:
        returncode, output = await self._run_to_deadline(command, deadline)
        if returncode != 0:
            raise UpdateCommandError(
                f'Git command failed with exit code {returncode}: {output[-2000:]}'
            )
        return output

    async def get_commit_async(
            self, revision='', n=1, short_sha1=False, deadline: float | None = None):
        if deadline is None:
            deadline = asyncio.get_running_loop().time() + 120
        ph = 'h' if short_sha1 else 'H'
        command = [
            self.git,
            'log',
            *([revision] if revision else []),
            f'--pretty=format:%{ph}---%an---%ad---%s',
            '--date=iso',
            f'-{n}',
        ]
        output = await self._run_checked(command, deadline)
        text = output.strip()
        if not text:
            return None, None, None, None
        # 只切前三处分隔符，提交信息中的 --- 留在 message 字段内
        logs = [tuple((line.split('---', 3) + [None] * 4)[:4]) for line in text.splitlines()]
        return logs[0] if n == 1 else logs

    async def _check_update(self, deadline: float) -> bool:
        self.state = 'checking'
        source = 'origin'
        for attempt in range(1, 4):
            returncode, output = await self._run_to_deadline(
                [self.git, 'fetch', source, self.Branch], deadline
            )
            if returncode == 0:
                break
            logger.warning(
                f'Git fetch attempt {attempt}/3 failed with exit code {returncode}: '
                f'{output[-2000:]}'
            )
        else:
            raise UpdateCommandError('Git fetch failed after 3 attempts')

        output = await self._run_checked(
            [self.git, 'log', '--not', f'--remotes={source}/*', '-1', '--oneline'],
            deadline,
        )
        if output.strip():
            logger.info(
                f'Cannot find local commit {output.split()[0]} in upstream, skip update'
            )
            return False

        sha1, _, _, message = await self.get_commit_async(
            f'..{source}/{self.Branch}', deadline=deadline
        )
        if sha1:
            logger.info('New update available')
            logger.info(f'{sha1[:8]} - {message}')
            return True
        logger.info('No update')
        return False

    async def check_update_async(self, timeout: float = 120) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        return await self._check_update(deadline)

    async def get_update_info_async(self, timeout: float = 120) -> dict:
        deadline = asyncio.get_running_loop().time() + timeout
        is_update = await self._check_update(deadline)
        current_commit = await self.get_commit_async(deadline=deadline)
        latest_commit = await self.get_commit_async(
            f'origin/{self.Branch}', deadline=deadline
        )
        commits = await self.get_commit_async(n=15, deadline=deadline)
        return {
            'is_update': is_update,
            'branch': self.current_branch(),
            'current_commit': current_commit,
            'latest_commit': latest_commit,
            'commit': commits,
        }

    async def current_commit_async(self, deadline: float | None = None):
        return await self.get_commit_async(deadline=deadline)

    async def latest_commit_async(self, deadline: float | None = None):
        return await self.get_commit_async(
            f'origin/{self.Branch}', deadline=deadline
        )

    async def _run_command(self, command: list[str], timeout: float) -> tuple[int, str]:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=os.name != 'nt',
            creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError) as e:
            await asyncio.shield(self._terminate_process_tree(process))
            if isinstance(e, asyncio.CancelledError):
                raise
            raise UpdateTimeoutError(
                f'Command exceeded {timeout:.3f}s and was terminated'
            ) from e
        output = (stdout or b'').decode('utf-8', errors='replace')
        return process.returncode, output

    async def _terminate_process_tree(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == 'nt':
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    ['taskkill', '/F', '/T', '/PID', str(process.pid)],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            finally:
                if process.returncode is None:
                    process.kill()
            await process.wait()
            return

        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()

    async def execute_pull_async(self, timeout: float = 120) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        command = [self.git, 'pull', 'origin', self.Branch, '--no-rebase']
        for attempt in range(1, 4):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise UpdateTimeoutError('Git pull exceeded its total deadline')
            returncode, output = await self._run_command(command, remaining)
            if returncode == 0:
                return True
            logger.warning(
                f'Git pull attempt {attempt}/3 failed with exit code {returncode}: '
                f'{output[-2000:]}'
            )
        return False



if __name__ == "__main__":
    updater = Updater()
    print(asyncio.run(updater.latest_commit_async()))



