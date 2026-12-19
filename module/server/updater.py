import datetime
import subprocess
import time
from typing import Tuple

from deploy.config import ExecutionError
from deploy.git import GitManager
from deploy.pip import PipManager
from deploy.utils import DEPLOY_CONFIG
from module.logger import logger
from module.server.config import DeployConfig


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

    def execute_output(self, command) -> str:
        command = command.replace(r"\\", "/").replace("\\", "/").replace('"', '"')
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf8", shell=True
        )
        self._last_output_failed = result.returncode != 0
        if self._last_output_failed:
            logger.error(
                f'Git command failed ({result.returncode}): {command}\n{result.stderr}'
            )
            return ""
        return result.stdout

    def get_commit(self, revision="", n=1, short_sha1=False) -> Tuple:
        """
        Return:
            (sha1, author, isotime, message,)
        """
        ph = "h" if short_sha1 else "H"

        log = self.execute_output(
            f'"{self.git}" log {revision} --pretty=format:"%{ph}---%an---%ad---%s" --date=iso -{n}'
        )

        # 命令失败不能当作没有提交
        if self._last_output_failed:
            raise ExecutionError("Git log failed")
        if not log:
            return None, None, None, None

        logs = log.split("\n")
        # 只切前三处分隔符，提交信息中的 --- 留在 message 字段内
        logs = [tuple((log.split("---", 3) + [None] * 4)[:4]) for log in logs]

        if n == 1:
            return logs[0]
        else:
            return logs

    def current_branch(self) -> str:
        return self.Branch

    def current_commit(self) -> Tuple:
        return self.get_commit()

    def latest_commit(self) -> Tuple:
        source = "origin"
        return self.get_commit(f"{source}/{self.Branch}")

    def _execute_with_retry(self, command, attempts=3) -> bool:
        for attempt in range(attempts):
            if self.execute(command, allow_failure=True):
                return True
            logger.warning(f'Git command failed (attempt {attempt + 1}/{attempts}): {command}')
            if attempt < attempts - 1:
                # 重试前退避，最后一次失败后不再等待
                time.sleep(2 ** attempt)
        return False

    def check_update(self) -> bool:
        self.state = "checking"

        # if State.deploy_config.GitOverCdn:
        #     status = self.goc_client.get_status()
        #     if status == "uptodate":
        #         logger.info(f"No update")
        #         return False
        #     elif status == "behind":
        #         logger.info(f"New update available")
        #         return True
        #     else:
        #         # failed, should fallback to `git pull`
        #         pass

        source = "origin"
        if not self._execute_with_retry(
                f'"{self.git}" fetch {source} {self.Branch}'
        ):
            logger.warning("Git fetch failed")
            return False

        log = self.execute_output(
            f'"{self.git}" log --not --remotes={source}/* -1 --oneline'
        )
        if self._last_output_failed:
            raise ExecutionError("Git log failed")
        if log:
            logger.info(
                f"Cannot find local commit {log.split()[0]} in upstream, skip update"
            )
            return False

        sha1, _, _, message = self.get_commit(f"..{source}/{self.Branch}")

        if sha1:
            logger.info(f"New update available")
            logger.info(f"{sha1[:8]} - {message}")
            return True
        else:
            logger.info(f"No update")
            return False

    def execute_pull(self) -> bool:
        source = "origin"
        if not self._execute_with_retry(
                f'"{self.git}" pull {source} {self.Branch} --no-rebase'
        ):
            logger.warning("Git pull failed")
            return False
        return True



if __name__ == "__main__":
    updater = Updater()
    print(updater.latest_commit())



