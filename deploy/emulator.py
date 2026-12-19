import asyncio
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys

# winreg 与 WindowsProactorEventLoopPolicy 仅 Windows 存在：条件导入，
# 保证模块在 Linux/macOS 可导入（实际模拟器探测调用时再明确报错）
if sys.platform == 'win32':
    import winreg
else:
    winreg = None

from deploy.logger import logger
from deploy.utils import cached_property

if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())


class VirtualBoxEmulator:
    UNINSTALL_REG = "SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
    UNINSTALL_REG_2 = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall"

    def __init__(self, name, root_path, adb_path, vbox_path, vbox_name):
        """
        Args:
            name (str): Emulator name in windows uninstall list.
            root_path (str): Relative path from uninstall.exe to emulator installation folder.
            adb_path (str, list[str]): Relative path to adb.exe. List of str if there are multiple adb in emulator.
            vbox_path (str): Relative path to virtual box folder.
            vbox_name (str): Regular Expression to match the name of .vbox file.
        """
        self.name = name
        self.root_path = root_path
        self.adb_path = adb_path if isinstance(adb_path, list) else [adb_path]
        self.vbox_path = vbox_path
        self.vbox_name = vbox_name

    @cached_property
    def root(self):
        """
        Returns:
            str: Root installation folder of emulator.

        Raises:
            FileNotFoundError: If emulator not installed.
        """
        if self.name == 'LDPlayer4':
            root = self.get_install_dir_from_reg('SOFTWARE\\leidian\\ldplayer', 'InstallDir')
            if root is not None:
                return root
        if self.name == 'LDPlayer9':
            root = self.get_install_dir_from_reg('SOFTWARE\\leidian\\ldplayer9', 'InstallDir')
            if root is not None:
                return root

        if winreg is None:
            raise FileNotFoundError(f'winreg unavailable on {sys.platform}, emulator {self.name} not detectable')
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f'{self.UNINSTALL_REG}\\{self.name}', 0) as reg:
                res = winreg.QueryValueEx(reg, 'UninstallString')[0]
        except FileNotFoundError:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f'{self.UNINSTALL_REG_2}\\{self.name}', 0) as reg:
                res = winreg.QueryValueEx(reg, 'UninstallString')[0]

        file = re.search('"(.*?)"', res)
        file = file.group(1) if file else res
        root = os.path.abspath(os.path.join(os.path.dirname(file), self.root_path))
        return root

    def get_install_dir_from_reg(self, path, key):
        """
        Args:
            path (str): f'SOFTWARE\\leidian\\ldplayer'
            key (str): 'InstallDir'

        Returns:
            str: Installation dir or None
        """
        if winreg is None:
            return None
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, path, 0) as reg:
                    root = winreg.QueryValueEx(reg, key)[0]
                if os.path.exists(root):
                    return root
            except FileNotFoundError:
                continue

        return None

    @cached_property
    def adb_binary(self):
        return [os.path.abspath(os.path.join(self.root, a)) for a in self.adb_path]

    def _allocate_backup(self, adb):
        """为 adb 分配第一个可用备份路径（.bak、.bak1、…）。

        编号不设小上限：槽位耗尽必须显式失败，不能像旧实现那样让
        zip 截断、静默跳过某个 ADB 的替换。1000 槽仍满视为异常环境。
        """
        for n in range(1000):
            backup = f'{adb}.bak{n}' if n else f'{adb}.bak'
            if not os.path.exists(backup):
                return backup
        raise RuntimeError(f'No available backup slot for {adb} (1000 slots exhausted)')

    @property
    def adb_backup(self):
        return [self._allocate_backup(adb) for adb in self.adb_binary]

    @staticmethod
    def _backup_record(adb):
        return f'{adb}.oas_backup.json'

    def _recorded_backup(self, adb):
        """读取替换时记录的实际备份路径；无记录返回 None。"""
        record = self._backup_record(adb)
        try:
            with open(record, 'r', encoding='utf-8') as f:
                backup = json.load(f).get('backup')
            return backup if backup and os.path.exists(backup) else None
        except (OSError, ValueError, AttributeError):
            return None

    def _find_backup(self, adb):
        """恢复时定位备份：优先替换时记录的实际路径（跨进程重启仍有效）；
        无记录时扫描 .bak/.bakN，取修改时间最新者（兼容旧版本备份）。"""
        recorded = self._recorded_backup(adb)
        if recorded:
            return recorded
        candidates = [f'{adb}.bak'] + [f'{adb}.bak{n}' for n in range(1, 1000)]
        existing = [c for c in candidates if os.path.exists(c)]
        if not existing:
            return None
        return max(existing, key=os.path.getmtime)

    @staticmethod
    def _atomic_copy(src, dst):
        """复制 src 到 dst：先写同目录临时文件并校验大小，再原子替换。

        失败时 dst 原文件保持不变（绝不先删/先移走原文件），临时文件清理。
        """
        tmp = f'{dst}.oas_tmp'
        try:
            shutil.copy(src, tmp)
            if os.path.getsize(tmp) != os.path.getsize(src):
                raise OSError(f'copy size mismatch: {src} -> {dst}')
            os.replace(tmp, dst)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise

    @property
    def serial(self):
        """
        Returns:
            list[str]: Such as ['127.0.0.1:62001', '127.0.0.1:62025']
        """
        vbox = []
        for path, folders, files in os.walk(os.path.join(self.root, self.vbox_path)):
            for file in files:
                if re.match(self.vbox_name, file):
                    file = os.path.join(path, file)
                    vbox.append(file)

        serial = []
        for file in vbox:
            with open(file, 'r', encoding='utf-8', errors='ignore') as f:
                for line in f:
                    # <Forwarding name="port2" proto="1" hostip="127.0.0.1" hostport="62026" guestport="5555"/>
                    res = re.search('<*?hostport="(\\d+)".*?guestport="5555"/>', line)
                    if res:
                        serial.append(f'127.0.0.1:{res.group(1)}')

        return serial

    def adb_replace(self, adb):
        """
        Backup the adb in emulator folder to xxx.bak, replace it with your adb.
        Need to call `adb kill-server` before replacing.

        Args:
            adb (str): Absolute path to adb.exe
        """
        # 先为全部 ADB 预分配备份槽，任一耗尽即整体失败，不做半截替换
        pairs = [(ori, self._allocate_backup(ori)) for ori in self.adb_binary]
        replaced = []
        try:
            for ori, bak in pairs:
                logger.info(f'Replacing {ori}')
                if not os.path.exists(ori):
                    logger.info(f'{ori} not exists, skip')
                    continue
                if filecmp.cmp(adb, ori, shallow=False):
                    logger.info(f'{adb} is same as {ori}, skip')
                    continue
                # 先原子备份原文件并记录实际备份路径（恢复凭记录定位，
                # 不再假设备份一定在 .bak），再原子替换；任一步失败
                # 原位置文件都保持完整
                logger.info(f'{ori} -----> {bak}')
                self._atomic_copy(ori, bak)
                with open(self._backup_record(ori), 'w', encoding='utf-8') as f:
                    json.dump({'backup': bak}, f)
                logger.info(f'{adb} -----> {ori}')
                self._atomic_copy(adb, ori)
                replaced.append((ori, bak))
        except Exception:
            # 整组回滚已替换项，恢复到替换前状态后把失败如实抛出。
            # 回滚走 adb_recover(rollback=...)：成功项删除备份与记录
            # （已恢复原状，陈旧记录会误导后续 recover），失败项保留
            # 备份与记录；单项失败只记日志、不中断其余回滚
            for ori, bak in replaced:
                try:
                    self.adb_recover(rollback={ori: bak})
                except Exception as rollback_error:
                    logger.info(f'Rollback failed for {ori}: {rollback_error}')
            raise

    def adb_recover(self, rollback=None):
        """ Revert adb replacement

        Args:
            rollback (dict): Optional {ori: bak} mapping for in-process
                rollback after a failed adb_replace; when given, only
                those pairs are recovered and the backup path is taken
                from the mapping instead of _find_backup.
        """
        failures = []
        for ori in (self.adb_binary if rollback is None else rollback):
            logger.info(f'Recovering {ori}')
            bak = self._find_backup(ori) if rollback is None else rollback[ori]
            if bak is None:
                logger.info(f'No backup found for {ori}, skip')
                continue
            try:
                # 先把备份原子复制回原位（不先删当前文件），成功后才
                # 删除备份与记录；失败时备份保留，可重试恢复
                logger.info(f'{bak} -----> {ori}')
                self._atomic_copy(bak, ori)
                os.remove(bak)
                record = self._backup_record(ori)
                if os.path.exists(record):
                    os.remove(record)
            except Exception as e:
                logger.info(f'Recover failed for {ori}: {e}')
                failures.append(ori)
        if failures:
            raise RuntimeError(f'ADB recover failed: {failures}')


# NoxPlayer 夜神模拟器
nox_player = VirtualBoxEmulator(
    name="Nox",
    root_path=".",
    adb_path=["./adb.exe", "./nox_adb.exe"],
    vbox_path="./BignoxVMS",
    vbox_name='.*.vbox$'
)
nox_player_64 = VirtualBoxEmulator(
    name="Nox64",
    root_path=".",
    adb_path=["./adb.exe", "./nox_adb.exe"],
    vbox_path="./BignoxVMS",
    vbox_name='.*.vbox$'
)
# LDPlayer 雷电模拟器
ld_player = VirtualBoxEmulator(
    name="LDPlayer",
    root_path=".",
    adb_path="./adb.exe",
    vbox_path="./vms",
    vbox_name='.*.vbox$'
)
ld_player_4 = VirtualBoxEmulator(
    name="LDPlayer4",
    root_path=".",
    adb_path="./adb.exe",
    vbox_path="./vms",
    vbox_name='.*.vbox$'
)
ld_player_9 = VirtualBoxEmulator(
    name="LDPlayer9",
    root_path=".",
    adb_path="./adb.exe",
    vbox_path="./vms",
    vbox_name='.*.vbox$'
)
# MemuPlayer 逍遥模拟器
memu_player = VirtualBoxEmulator(
    name="MEmu",
    root_path="../",
    adb_path="./adb.exe",
    vbox_path="./MemuHyperv VMs",
    vbox_name='.*.memu$'
)
# MumuPlayer MuMu模拟器
mumu_player = VirtualBoxEmulator(
    name="Nemu",
    root_path=".",
    adb_path="./vmonitor/bin/adb_server.exe",
    vbox_path="./vms",
    vbox_name='.*.nemu$'
)
mumu12_player = VirtualBoxEmulator(
    name="Nemu12",
    root_path=".",
    adb_path="./shell/adb.exe",
    vbox_path="./vms",
    vbox_name='.*.nemu$'
)

class EmulatorConnect:
    SUPPORTED_EMULATORS = [
        nox_player,
        nox_player_64,
        ld_player,
        ld_player_4,
        ld_player_9,
        memu_player,
        mumu_player,
        mumu12_player
    ]

    def __init__(self, adb='adb.exe'):
        self.adb_binary = adb

    def _execute(self, cmd, timeout=10, output=True):
        """
        Returns:
            Object: Stdout(str) of cmd if output,
                    return code(int) of cmd if not output.
        """
        if not output:
            cmd.extend(['>nul', '2>nul'])
        logger.info(' '.join(cmd))
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, shell=True)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            ret_code = process.returncode
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                # kill 后回收也必须有界：无超时 communicate 可能被子进程
                # 残留的管道句柄永久挂住
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                stdout, stderr = b'', b''
                logger.info('Process did not exit after kill, giving up waiting')
            ret_code = 1
            logger.info(f'TimeoutExpired, stdout={stdout}, stderr={stderr}')
        if output:
            return stdout
        else:
            return ret_code

    @property
    def emulators(self):
        """
        Returns:
            list: List of installed emulators on current computer.

        动态探测不缓存：模拟器启停/实例增减后每次访问都重新枚举，
        避免永久缓存旧列表导致连接状态不一致。
        """
        emulators = []
        for emulator in self.SUPPORTED_EMULATORS:
            try:
                serial = emulator.serial
                emulators.append(emulator)
            except FileNotFoundError:
                continue
            if len(serial):
                logger.info(f'Emulator {emulator.name} found, instances: {serial}')

        return emulators

    def devices(self):
        """
        Returns:
            list[str]: Connected devices in adb
        """
        result = self._execute([self.adb_binary, 'devices']).decode()
        devices = []
        for line in result.replace('\r\r\n', '\n').replace('\r\n', '\n').split('\n'):
            if line.startswith('List') or '\t' not in line:
                continue
            # 不同 ADB 版本可能输出额外字段：只取前两段，状态取第二段首个
            # token，不能假设每行恰好一个制表符导致解包异常
            parts = line.split('\t')
            if len(parts) < 2:
                continue
            serial = parts[0].strip()
            status = parts[1].strip().split()[0] if parts[1].strip() else ''
            if status == 'device':
                devices.append(serial)

        logger.info(f'Devices: {devices}')
        return devices

    def adb_kill(self):
        # self._execute([self.adb_binary, 'devices'])
        # self._execute([self.adb_binary, 'kill-server'])

        # Just kill it, because some adb don't obey.
        logger.info('Kill all known ADB')
        for exe in [
            # Most emulator use this
            'adb.exe',
            # NoxPlayer 夜神模拟器
            'nox_adb.exe',
            # MumuPlayer MuMu模拟器
            'adb_server.exe',
            # Bluestacks 蓝叠模拟器
            'HD-Adb.exe'
        ]:
            ret_code = self._execute(['taskkill', '/f', '/im', exe], output=False)
            if ret_code == 0:
                logger.info(f'Task {exe} killed')
            elif ret_code == 128:
                logger.info(f'Task {exe} not found')
            else:
                logger.info(f'Error occurred when killing task {exe}, return code {ret_code}')

    @property
    def serial(self):
        """
        Returns:
            list[str]: All available emulator serial on current computer.

        动态列表不缓存；同一轮枚举内每模拟器只读一次 serial 并复用，
        保证同一份快照内结果一致。
        """
        serial = ['127.0.0.1:7555']
        for emulator in self.emulators:
            emulator_serial = emulator.serial
            serial += emulator_serial
            for s in emulator_serial:
                try:
                    ip, port = s.rsplit(':', 1)
                    port = int(port) - 1
                except (ValueError, AttributeError):
                    # 虚拟机配置里端口非数字/缺失时跳过该条，不中断整体枚举
                    logger.info(f'Invalid emulator serial, skip: {s}')
                    continue
                if 5554 <= port < 5600:
                    serial.append(f'emulator-{port}')

        return serial

    def brute_force_connect(self):
        """ Brute-force connect all available emulator instances """
        self.devices()

        async def connect_one(serial):
            process = await asyncio.create_subprocess_exec(
                self.adb_binary, 'connect', serial,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                await asyncio.wait_for(process.communicate(), timeout=10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                logger.info(f'ADB connect timeout: {serial}')
                return
            if process.returncode != 0:
                logger.info(f'ADB connect failed: {serial}, return code {process.returncode}')

        async def connect():
            # 必须等每个 connect 子进程真正退出并检查返回码后才查设备，
            # 只等 create_subprocess_exec 创建完成会漏报刚连接的模拟器
            results = await asyncio.gather(
                *[connect_one(serial) for serial in self.serial],
                return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    logger.info(f'ADB connect error: {result}')

        asyncio.run(connect())

        return self.devices()

    def adb_replace(self, adb=None):
        """
        Different version of ADB will kill each other when starting.
        Chinese emulators (NoxPlayer, LDPlayer, MemuPlayer, MuMuPlayer) use their own adb,
        instead of the one in system PATH, so when they start they kill the adb.exe Alas is using.
        Replacing the ADB in emulator is the simplest way to solve this.

        Args:
            adb (str): Absolute path to adb.exe
        """
        self.adb_kill()
        for emulator in self.emulators:
            emulator.adb_replace(adb if adb is not None else self.adb_binary)
        self.brute_force_connect()

    def adb_recover(self):
        """ Revert adb replacement """
        self.adb_kill()
        for emulator in self.emulators:
            emulator.adb_recover()
        self.brute_force_connect()


if __name__ == '__main__':
    emu = EmulatorConnect()
    logger.info(emu.brute_force_connect())
