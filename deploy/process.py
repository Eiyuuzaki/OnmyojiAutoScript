# This Python file uses the following encoding: utf-8
# copy from alas https://github.com/LmeSzinc/AzurLaneAutoScript
import os
import sys

from deploy.config import DeployConfig, ExecutionError
from deploy.logger import logger
from deploy.utils import cached_property


class ProcessManager(DeployConfig):
    @cached_property
    def process_folder(self):
        return [
            self.filepath("PythonExecutable"),
            self.root_filepath
        ]

    @cached_property
    def self_pid(self):
        return os.getpid()

    def _process_belongs(self, executable_path):
        """进程是否属于本安装：等于配置的 Python 可执行文件，或位于安装根目录内。

        用完整路径相等 + commonpath 目录边界判断，替代裸子串匹配——
        子串会把路径前缀相同但不在安装目录内的进程误判为目标误杀。
        """
        exe = os.path.normcase(os.path.normpath(executable_path))
        python_exe, root = self.process_folder
        if exe == os.path.normcase(os.path.normpath(python_exe)):
            return True
        root_norm = os.path.normcase(os.path.normpath(root))
        try:
            return os.path.commonpath([root_norm, exe]) == root_norm
        except ValueError:
            return False

    def iter_processes_by_names(self, names):
        """
        Args:
            names (iterable[str]): process names, such as ['oas.exe']

        Yields:
            str, str, str: executable_path, process_name, process_id

        一次 WMI 枚举筛全部目标名（原实现每个名字各枚举一遍）。
        枚举本身失败（WMI 不可用、权限不足）时抛 ExecutionError：
        「枚举失败」不能伪装成「没有进程」，否则安装会带着未终止的
        旧进程继续更新。单个进程属性读取失败只跳过该进程。
        """
        try:
            from win32com.client import GetObject
        except ModuleNotFoundError:
            logger.info('pywin32 not installed, cannot verify running processes')
            raise ExecutionError('pywin32 not installed, cannot verify running processes')

        wanted = set(names)
        try:
            wmi = GetObject('winmgmts:')
            processes = wmi.InstancesOf('Win32_Process')
            rows = []
            for p in processes:
                try:
                    executable_path = p.Properties_["ExecutablePath"].Value
                    process_name = p.Properties_("Name").Value
                    process_id = p.Properties_["ProcessID"].Value
                except Exception as e:
                    logger.info(f'Skip process with unreadable properties: {e}')
                    continue
                if executable_path is not None and process_name in wanted and process_id != self.self_pid:
                    executable_path = executable_path.replace(r'\\', '/').replace('\\', '/')
                    if self._process_belongs(executable_path):
                        rows.append((executable_path, process_name, process_id))
        except ExecutionError:
            raise
        except Exception as e:
            # Possible exception
            # pywintypes.com_error: (-2147217392, 'OLE error 0x80041010', None, None)
            logger.info(f'WMI process enumeration failed: {e}')
            raise ExecutionError(f'WMI process enumeration failed: {e}') from e
        yield from rows

    def iter_process_by_name(self, name):
        yield from self.iter_processes_by_names([name])

    def kill_by_name(self, name):
        """
        Args:
            name (str): Process name
        """
        if sys.platform != 'win32':
            logger.info(f'taskkill is Windows-only, skip killing {name} on {sys.platform}')
            return
        logger.hr(f'Kill {name}', 1)
        failed = []
        for row in self.iter_process_by_name(name):
            logger.info(' '.join(map(str, row)))
            if not self.execute(f'taskkill /f /pid {row[2]}', allow_failure=True, output=False):
                failed.append(row[2])
        if failed:
            # taskkill 失败可能只是进程刚自行退出：复查仍存活才算真失败
            still = [row[2] for row in self.iter_process_by_name(name) if row[2] in failed]
            if still:
                raise ExecutionError(f'Failed to kill processes: {still}')

    def process_kill(self):
        if sys.platform != 'win32':
            logger.info(f'taskkill is Windows-only, skip process_kill on {sys.platform}')
            return
        logger.hr(f'Kill existing Alas', 0)
        names = ['oas.exe', 'python.exe', 'pythonw.exe']
        rows = list(self.iter_processes_by_names(names))
        failed = []
        for name in names:
            logger.hr(f'Kill {name}', 1)
            for row in [r for r in rows if r[1] == name]:
                logger.info(' '.join(map(str, row)))
                if not self.execute(f'taskkill /f /pid {row[2]}', allow_failure=True, output=False):
                    failed.append(row[2])
        if failed:
            still = [row[2] for row in self.iter_processes_by_names(names) if row[2] in failed]
            if still:
                raise ExecutionError(f'Failed to kill processes: {still}')


if __name__ == '__main__':
    ProcessManager().kill_by_name('pythonw')
