# This Python file uses the following encoding: utf-8
# copy from alas https://github.com/LmeSzinc/AzurLaneAutoScript
import os
import re
import sys
from urllib.parse import urlparse

from deploy.config import DeployConfig, ExecutionError
from deploy.logger import logger
from deploy.utils import cached_property


class PipManager(DeployConfig):
    @cached_property
    def python(self):
        exe = self.filepath("PythonExecutable")
        if sys.platform != 'win32' and not os.path.exists(exe):
            return sys.executable
        return exe

    @cached_property
    def requirements_file(self):
        if self.RequirementsFile == 'requirements.txt':
            return 'requirements.txt'
        else:
            return self.filepath("RequirementsFile")

    @cached_property
    def pip(self):
        return f'"{self.python}" -m pip'

    def pip_install(self):
        logger.hr('Update Dependencies', 0)

        if not self.InstallDependencies:
            logger.info('InstallDependencies is disabled, skip')
            return

        logger.hr('Check Python', 1)
        self.execute(f'"{self.python}" --version')

        arg = []
        if self.PypiMirror:
            mirror = self.PypiMirror
            # 镜像地址拼进 shell 命令前校验：scheme/hostname 合法且无
            # shell 元字符。格式错误时 urlparse().hostname 为 None，
            # 直接拼接会抛 TypeError 且不指出是哪个配置项的问题
            parsed = urlparse(mirror)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname \
                    or re.search(r'[\s&|;`$<>\n\r"\']', mirror):
                logger.info(f'Invalid PypiMirror in deploy config: {mirror!r}')
                raise ExecutionError(f'Invalid PypiMirror: {mirror!r}')
            arg += ['-i', mirror]
            # Trust http mirror or skip ssl verify
            if 'http:' in mirror or not self.SSLVerify:
                arg += ['--trusted-host', parsed.hostname]
        elif not self.SSLVerify:
            arg += ['--trusted-host', 'pypi.org']
            arg += ['--trusted-host', 'files.pythonhosted.org']

        # Don't update pip, just leave it.
        # logger.hr('Update pip', 1)
        # self.execute(f'"{self.pip}" install --upgrade pip{arg}')
        arg += ['--disable-pip-version-check']

        logger.hr('Update Dependencies', 1)
        arg = ' ' + ' '.join(arg) if arg else ''
        self.execute(f'{self.pip} install -r "{self.requirements_file}"{arg}')
