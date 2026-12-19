# This Python file uses the following encoding: utf-8
# copy from alas https://github.com/LmeSzinc/AzurLaneAutoScript
import os
import re
import shutil
import sys
import time

from deploy.config import DeployConfig, ExecutionError
from deploy.logger import logger
from deploy.utils import cached_property, iter_process


def _validate_shell_safe(value, name):
    """配置值拼进 os.system 命令前的校验：拒绝 shell 元字符与选项注入。

    仓库/代理/分支来自本地 deploy.yaml，但含 &、;、空格等字符会改变
    命令语义（意外执行或参数错位），必须在拼接前拒绝并指出配置项。
    """
    value = str(value)
    if not value or value.startswith('-') or re.search(r'[\s&|;`$<>\n\r"\']', value):
        logger.info(f'Invalid {name} in deploy config: {value!r}')
        raise ExecutionError(f'Invalid {name}: {value!r}')
    return value


def _git_lock_is_stale(lock_file):
    """锁文件是否可确认是异常退出遗留：锁龄足够老且无活动 git 进程。

    进程枚举不可用（无 psutil）时无法确认，按非遗留处理——误删活动锁
    会导致索引/引用并发写入损坏，代价远高于中止一次更新。
    """
    try:
        age = time.time() - os.path.getmtime(lock_file)
    except OSError:
        return False
    if age < 60:
        return False
    seen_any = False
    try:
        for info in iter_process():
            seen_any = True
            if 'git' in info.name.lower():
                return False
    except Exception:
        return False
    return seen_any


class GitManager(DeployConfig):
    @cached_property
    def git(self):
        exe = self.filepath('GitExecutable')
        if sys.platform != 'win32' and not os.path.exists(exe):
            return shutil.which('git') or 'git'
        return exe

    @staticmethod
    def remove(file):
        try:
            os.remove(file)
            logger.info(f'Removed file: {file}')
        except FileNotFoundError:
            logger.info(f'File not found: {file}')

    def git_repository_init(
            self, repo, source='origin', branch='master',
            proxy='', ssl_verify=True, keep_changes=False
    ):
        repo = _validate_shell_safe(repo, 'Repository')
        source = _validate_shell_safe(source, 'Git source')
        branch = _validate_shell_safe(branch, 'Branch')
        if proxy:
            proxy = _validate_shell_safe(proxy, 'GitProxy')
        logger.hr('Git Init', 1)
        if not self.execute(f'"{self.git}" init', allow_failure=True):
            self.remove('./.git/config')
            self.remove('./.git/index')
            self.remove('./.git/HEAD')
            self.execute(f'"{self.git}" init')

        logger.hr('Set Git Proxy', 1)
        if proxy:
            self.execute(f'"{self.git}" config --local http.proxy {proxy}')
            self.execute(f'"{self.git}" config --local https.proxy {proxy}')
        else:
            self.execute(f'"{self.git}" config --local --unset http.proxy', allow_failure=True)
            self.execute(f'"{self.git}" config --local --unset https.proxy', allow_failure=True)

        if ssl_verify:
            self.execute(f'"{self.git}" config --local http.sslVerify true', allow_failure=True)
        else:
            self.execute(f'"{self.git}" config --local http.sslVerify false', allow_failure=True)

        logger.hr('Set Git Repository', 1)
        if not self.execute(f'"{self.git}" remote set-url {source} {repo}', allow_failure=True):
            self.execute(f'"{self.git}" remote add {source} {repo}')

        logger.hr('Fetch Repository Branch', 1)
        self.execute(f'"{self.git}" fetch {source} {branch}')

        logger.hr('Pull Repository Branch', 1)
        # Remove git lock only when confirmed stale: an active lock deleted
        # blindly allows concurrent index/ref writes and corrupts the repo
        for lock_file in [
            './.git/index.lock',
            './.git/HEAD.lock',
            './.git/refs/heads/master.lock',
            f'./.git/refs/heads/{branch}.lock',
            './.git/packed-refs.lock',
        ]:
            if os.path.exists(lock_file):
                if _git_lock_is_stale(lock_file):
                    logger.info(f'Stale lock file {lock_file}, removing')
                    os.remove(lock_file)
                else:
                    logger.info(f'Lock file {lock_file} may be active, abort update')
                    raise ExecutionError(f'Git lock file may be active: {lock_file}')
        if keep_changes:
            if self.execute(f'"{self.git}" stash', allow_failure=True):
                self.execute(f'"{self.git}" pull --ff-only {source} {branch}')
                if self.execute(f'"{self.git}" stash pop', allow_failure=True):
                    pass
                else:
                    # Stash may be empty (no local changes) or pop may have
                    # conflicted; the stash entry is retained either way
                    logger.info('Stash pop failed, stash (if any) is retained, check `git stash list`')
            else:
                # KeepLocalChanges=True 时已有仓库的 stash 失败绝不能降级为
                # 硬重置丢弃本地修改；只有尚无提交的首次安装才走重置路径
                has_head = self.execute(f'"{self.git}" rev-parse --verify HEAD', allow_failure=True)
                if has_head:
                    logger.info('Stash failed on existing repository, abort instead of dropping changes')
                    raise ExecutionError('git stash failed, local changes preserved')
                logger.info('Stash failed, this may be the first installation, drop changes instead')
                self.execute(f'"{self.git}" reset --hard {source}/{branch}')
                self.execute(f'"{self.git}" pull --ff-only {source} {branch}')
        else:
            self.execute(f'"{self.git}" reset --hard {source}/{branch}')
            self.execute(f'"{self.git}" pull --ff-only {source} {branch}')

        logger.hr('Show Version', 1)
        self.execute(f'"{self.git}" --no-pager log --no-merges -1')

    def git_install(self):
        logger.hr('Update Alas', 0)

        if not self.AutoUpdate:
            logger.info('AutoUpdate is disabled, skip')
            return

        self.git_repository_init(
            repo=self.Repository,
            source='origin',
            branch=self.Branch,
            proxy=self.GitProxy,
            ssl_verify=self.SSLVerify,
            keep_changes=self.KeepLocalChanges,
        )
