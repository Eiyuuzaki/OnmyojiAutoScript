from deploy.patch import pre_checks
from deploy.adb import AdbManager
from deploy.process import ProcessManager
from deploy.fluentui import FluentuiManager
from deploy.config import ExecutionError
from deploy.git import GitManager
from deploy.pip import PipManager


class Installer(GitManager, PipManager, AdbManager, FluentuiManager, ProcessManager):
    def install(self):
        try:
            # 补丁检查放在安装入口执行，不在 import 时产生文件写入副作用
            pre_checks()
            # 先停掉正在运行的 OAS/Python 进程再更新仓库：旧顺序先拉取
            # 后杀进程，运行中进程占用文件会导致更新失败或继续执行旧代码。
            # process_kill 无法确认清理成功时会抛 ExecutionError 中止更新
            self.process_kill()
            self.git_install()
            self.pip_install()
            self.adb_install()
        except ExecutionError:
            exit(1)


if __name__ == '__main__':
    Installer().install()
