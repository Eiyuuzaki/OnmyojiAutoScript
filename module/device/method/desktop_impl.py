# This Python file uses the following encoding: utf-8
"""桌面客户端（阴阳师 PC 版）窗口控制实现。

从 module/device/handle.py 拆出：桌面模式与模拟器模式除"窗口句柄怎么拿到"外没有
任何共享逻辑，两者同处一个类会把 handle.py 撑到 1300+ 行，也让"移植到底动没动
模拟器基线"难以一眼看清。这里用纯 mixin ``DesktopWindow`` 承载全部桌面分支
（``Handle`` 继承它），handle.py 只保留模拟器逻辑与少量桌面内联判断。

边界约定：
- ``DesktopWindow`` 不定义 ``__init__``，全部实例状态由 ``Handle.__init__`` 的
  桌面分支设置；类内方法名与 Handle 模拟器方法无重名，MRO 无歧义；
- 本模块不反向依赖 handle.py，是叶子模块，无循环导入；
- 模块级常量与 helper（``list_desktop_windows`` / ``desktop_prepare_profile`` /
  ``desktop_launch_instance`` / ``dpi_awareness`` 等）一并住在这里，外部调用方直接
  从本模块导入，不经 handle.py 转出——避免"补丁打在转出别名上静默失效"。

PID 生命周期约定：客户端进程 PID 每次重启都会变，因此它**不写配置**，只活在
运行时（实例 root_handle）；配了档案目录时另在档案内写 oas_instance.json 状态
文件，供下次启动精确认领（多开必需，枚举无法区分多个同标题窗口的归属）。
"""

import os
import re
import json
import getpass
import shutil
import subprocess
import tempfile
import time
import ctypes
from ctypes import c_long, byref, POINTER, Structure, wintypes

from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from win32api import SendMessage
from win32process import GetWindowThreadProcessId
from win32gui import (GetWindowText, EnumWindows, GetWindowRect, IsWindow,
                      GetClientRect, ClientToScreen, GetWindowLong,
                      SetWindowPos, GetClassName, IsIconic, ShowWindow,
                      SetWindowText)
from win32con import (WM_KEYDOWN, WM_KEYUP, VK_RETURN, GWL_STYLE, GWL_EXSTYLE,
                      HWND_TOP, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE,
                      SWP_SHOWWINDOW, SW_RESTORE)

from module.base.decorator import del_cached_property
from module.exception import EmulatorNotRunningError
from module.logger import logger


# 桌面客户端窗口标题（官方桌面版，多开共用同一标题）
DESKTOP_WINDOW_TITLES = ('阴阳师-网易游戏', '阴阳师-MuMu模拟器专版')

# 祖先/中间进程已退出时，凭登记创建时间认领后代的时间窗口（FILETIME 100ns 单位）：
# 子进程创建时间须落在登记值 -1 秒（时钟粒度容差）到登记值 +30 分钟之间。
# 30 分钟经评估保留：启动器拉起游戏后可能先走更新/补丁流程才 spawn 主进程，
# 窗口须容纳该时长；窗口偏宽的误认领风险由 exclude（foreign|pending）与
# 保护路径的 unknown_result=True 极性兜底，收紧反而会让慢启动误拒认领。
_DESKTOP_DESCENT_WINDOW = 30 * 60 * 10_000_000

# 档案文件 OSError 连续失败计数（路径字符串 -> 次数）：瞬时失败下轮重试，
# 连续失败达阈值升级 error 提示人工检查，避免静默 fail-closed 长期卡死启动
_DESKTOP_READ_OSError_COUNTS = {}

# warning 限频记录（key -> 上次警告的 monotonic 时间）
_DESKTOP_WARN_TIMES = {}

# error 限频记录（key -> 上次错误的 monotonic 时间）
_DESKTOP_ERROR_TIMES = {}

# debug 限频记录（key -> 上次调试日志的 monotonic 时间）
_DESKTOP_DEBUG_TIMES = {}


def _desktop_bounded_set(mapping, key, value):
    """插入限频或计数记录，并限制字典最多保留 256 个路径/类型键。"""
    if key not in mapping and len(mapping) >= 256:
        mapping.pop(next(iter(mapping)))
    mapping[key] = value


def _desktop_note_read_success(path):
    """档案文件读取成功后清零该路径的 OSError 连续失败计数。"""
    _DESKTOP_READ_OSError_COUNTS.pop(str(path), None)


def _desktop_note_read_oserror(path, error):
    """记录一次档案文件 OSError；返回连续失败次数，第三次提示人工检查。"""
    key = str(path)
    count = _DESKTOP_READ_OSError_COUNTS.get(key, 0) + 1
    _desktop_bounded_set(_DESKTOP_READ_OSError_COUNTS, key, count)
    if count == 3:
        logger.error(
            f'连续 {count} 次读取桌面档案文件失败，请人工检查: {path}: '
            f'errno={getattr(error, "errno", None)}: {error}')
    elif count < 3:
        _desktop_warn_throttled(
            f'desktop-read-oserror:{key}',
            f'读取桌面档案文件暂时失败，稍后重试: {path}: {error}')
    else:
        # 持续失败不再静默：每 600 秒以 error 级别提醒一次
        _desktop_error_throttled(
            f'desktop-read-oserror:{key}',
            f'连续 {count} 次读取桌面档案文件失败，请人工检查: {path}: '
            f'errno={getattr(error, "errno", None)}: {error}')
    return count


def _desktop_warn_throttled(key, message):
    """同 key 的 warning 600 秒内只发一次，避免高频轮询路径刷屏淹没真故障。"""
    now = time.monotonic()
    if now - _DESKTOP_WARN_TIMES.get(key, float('-inf')) >= 600:
        _desktop_bounded_set(_DESKTOP_WARN_TIMES, key, now)
        logger.warning(message)


def _desktop_error_throttled(key, message):
    """同 key 的 error 600 秒内只发一次，保留错误级别但避免轮询刷屏。"""
    now = time.monotonic()
    if now - _DESKTOP_ERROR_TIMES.get(key, float('-inf')) >= 600:
        _desktop_bounded_set(_DESKTOP_ERROR_TIMES, key, now)
        logger.error(message)


def _desktop_debug_throttled(key, message):
    """同 key 的 debug 600 秒内只发一次，避免轮询路径刷屏。"""
    now = time.monotonic()
    if now - _DESKTOP_DEBUG_TIMES.get(key, float('-inf')) >= 600:
        _desktop_bounded_set(_DESKTOP_DEBUG_TIMES, key, now)
        logger.debug(message)


def desktop_window_titles(config=None) -> tuple:
    """本配置认可的窗口标题白名单：内置官方标题 + 自定义窗口标题。

    自定义标题（script.desktop.window_title）非空时，OAS 绑定客户端时会把窗口
    改名成它；此后**所有按标题找窗口的路径**都必须放行这个标题，否则改名后的
    实例会被当成「窗口不存在」——desktop_window_exists 判掉线触发重拉、
    _desktop_locate_window 认领不到，多开直接乱套。
    """
    custom = ''
    if config is not None:
        try:
            custom = str(config.script.desktop.window_title or '').strip()
        except AttributeError:
            custom = ''
    return DESKTOP_WINDOW_TITLES + ((custom,) if custom else ())


def desktop_rename_window(hwnd, config) -> bool:
    """把客户端窗口标题改成配置的自定义标题，返回是否实际改了名。

    仅用于多开时在任务栏区分实例。客户端会在首次登录流程中自行重设一次标题，
    故除绑定时的改名外，检测到 MPay 登录弹窗时补改一次；失败只记 warning，
    标题不参与识别与点击。
    """
    if not hwnd:
        return False
    try:
        custom = str(config.script.desktop.window_title or '').strip()
    except AttributeError:
        return False
    if not custom:
        return False
    try:
        if GetWindowText(hwnd) == custom:
            return False
        SetWindowText(hwnd, custom)
        # 回读确认：win32gui.SetWindowText 对无效句柄不抛异常，不回读会把
        # 「没改成」记成「已改名」，排查时会被日志带偏
        if GetWindowText(hwnd) != custom:
            logger.warning(f'重命名桌面客户端窗口未生效（目标标题 {custom}，不影响控制）')
            return False
        logger.info(f'Desktop window title renamed to: {custom}')
        return True
    except Exception as e:
        logger.warning(f'重命名桌面客户端窗口失败（不影响控制）: {e}')
        return False


# 「进程活着但窗口还没就绪」时的等待上限（秒）与轮询间隔。空窗期有两种：客户端
# 启动期还没出窗口、确认 MPay 弹窗后销毁登录界面重建主窗口的那几秒。这段等待只
# 轮询窗口，绝不重新启动进程——把「窗口暂时不在」当成「客户端没在运行」会拉起
# 多余实例（单实例语义下用户正在用的那个会被顶掉），并把配置里的 handle 覆盖成新实例
DESKTOP_WINDOW_READY_WAIT = 15
DESKTOP_WINDOW_READY_POLL_INTERVAL = 0.5

# 网易 MPay 账号登录弹窗的窗口类名。它是与游戏主窗口同 PID 的独立顶层窗口
# （DirectUI 绘制，无子控件），不在游戏渲染面内，因此主窗口 BitBlt 截不到它，
# 也无法用图像识别处理，只能按类名单独定位并注入消息。
DESKTOP_LOGIN_POPUP_CLASS = 'MPAY_LOGIN'

# 调整窗口尺寸时撞上客户端重建窗口的重试轮数与间隔（秒）。客户端确认登录弹窗后销毁
# 登录界面、重建游戏主窗口，实测这段空窗期在几百毫秒到数秒之间，6 轮 × 1s 足够覆盖
DESKTOP_RESIZE_ATTEMPTS = 6
DESKTOP_RESIZE_RETRY_INTERVAL = 1.0
# 关闭桌面客户端的强杀轮数。TerminateProcess 可能因权限被拒（实测本机出现过
# (5, '拒绝访问。')），也可能进程正在退出但还没消失，因此杀完必须验证进程真的没了，
# 没死就再杀一轮，而不是发完指令就当成功
DESKTOP_KILL_ATTEMPTS = 3
DESKTOP_KILL_POLL_INTERVAL = 0.5

# ---- 多开档案（profile）隔离 ----
# 档案内的只读大目录：junction 共享真实安装目录，不占空间、不重下资源
DESKTOP_PROFILE_SHARED_DIRS = ('bin', 'bin_patch', 'res', 'thd', 'thdext1', 'zipres', '_check_preload_')
# 档案内每实例独立的真实目录（Documents 内的子目录随后按 junction 共享）
DESKTOP_PROFILE_ISOLATED_DIRS = ('Documents', 'cefLocalStorage')
# 档案内「假用户主目录」子树。SDK 用 SHGetFolderPathW / SHGetSpecialFolderLocation 解析
# %APPDATA%，这些 API 拿【进程环境的 USERPROFILE】展开注册表里的 REG_EXPAND_SZ
# （"%USERPROFILE%\AppData\Roaming"），且目标目录必须真实存在，否则 API 直接失败
DESKTOP_PROFILE_HOME_DIRS = (
    'home/AppData/Roaming',
    'home/AppData/Local',
    'home/AppData/Local/Temp',
    'home/AppData/LocalLow',
    'home/Documents',
)
# QueryInformationJobObject 的 JobObjectBasicProcessIdList 信息类
_JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3

# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2，SetThreadDpiAwarenessContext 的入参
_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

# 桌面客户端运行期间强制保持显示器常亮：桌面模式截图走 BitBlt，依赖 DWM 合成，
# 屏幕一旦因电源超时关闭，DWM 停止合成，BitBlt 只能返回静止黑帧，登录循环会因此
# 死等 300s 超时。在客户端启动时开启、关闭时清除，只锁客户端生命周期，不影响
# OAS 空闲时用户正常让屏幕休眠。
ES_CONTINUOUS = 0x80000000
ES_DISPLAY_REQUIRED = 0x00000002


@contextmanager
def dpi_awareness():
    """临时把当前线程切到 Per-Monitor V2 DPI 感知，退出时恢复原上下文。

    OAS 进程自身未声明 DPI 感知，GDI 调用默认被系统虚拟化成逻辑像素：125% 缩放下
    物理 1280x720 的客户区只报 1024x576，BitBlt 也只能取到画面左上角那一块（右侧
    侧边栏与底部菜单栏直接丢失）。桌面客户端进程是 Per-Monitor DPI 感知、按物理
    像素原生渲染，因此桌面分支的窗口测量与截图必须在感知上下文里做才能拿到完整的
    物理像素画面。用线程级而非进程级，是为了不影响模拟器直控路径既有的逻辑像素假设。
    """
    user32 = ctypes.windll.user32
    previous = None
    try:
        previous = user32.SetThreadDpiAwarenessContext(_PER_MONITOR_AWARE_V2)
    except AttributeError:
        # Windows 10 1607 以前没有该 API，退化为原有逻辑像素行为
        pass
    try:
        yield
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)


def desktop_keep_screen_on(enable: bool) -> None:
    """按桌面客户端生命周期开关「强制保持显示器常亮」。

    SetThreadExecutionState 是线程级状态：ES_CONTINUOUS 保持该线程的请求，直到
    再次调用清除。OAS worker 的任务在同一长驻线程内启停客户端，因此这里设置即可。

    注意 ES_DISPLAY_REQUIRED 只「阻止未来关闭」，屏幕若已因电源超时熄灭，必须先用
    SC_MONITORPOWER(-1) 广播把显示器物理点亮，否则 BitBlt 仍返回黑帧。
    """
    if enable:
        # 物理点亮：SC_MONITORPOWER(-1) 单独发消息对部分显示器/驱动不触发硬件唤醒
        # （实测只发它屏幕仍黑），必须再模拟一次无害键盘输入与鼠标移动，产生真实
        # 输入事件才能真正点亮。VK_F15(0x7E) 无副作用，不会干扰游戏。
        try:
            # 必须用 SendMessageTimeoutW 而不是 SendMessageW：目标是
            # HWND_BROADCAST(0xFFFF)，SendMessageW 会同步等系统里每一个顶层窗口
            # 处理完才返回，只要有一个窗口消息循环繁忙或无响应就永久阻塞调用线程
            # （实测 pytest 里这一行挂死 26 分钟不返回，生产上等于 worker 线程卡住）。
            # SMTO_ABORTIFHUNG(0x0002) 遇到无响应窗口直接放弃，1000ms 上限兜底。
            ctypes.windll.user32.SendMessageTimeoutW(
                0xFFFF, 0x0111, 0xF170, -1, 0x0002, 1000, None)
        except Exception as e:
            logger.warning(f'SC_MONITORPOWER wake failed: {e}')
        try:
            user32 = ctypes.windll.user32
            user32.keybd_event(0x7E, 0, 0, 0)
            user32.keybd_event(0x7E, 0, 2, 0)
            user32.SetCursorPos(400, 300)
        except Exception as e:
            logger.warning(f'wake input failed: {e}')
    state = ES_CONTINUOUS | (ES_DISPLAY_REQUIRED if enable else 0)
    try:
        _win_kernel32().SetThreadExecutionState(state)
        logger.info(f'Desktop screen keep-awake {"ON" if enable else "OFF"}')
    except Exception as e:
        logger.warning(f'SetThreadExecutionState({enable}) failed: {e}')


class _RECT(Structure):
    _fields_ = [('left', c_long), ('top', c_long), ('right', c_long), ('bottom', c_long)]


_adjust_window_rect_ready = False


def _window_total_size(width: int, height: int, style: int, ex_style: int) -> tuple:
    """用 user32.AdjustWindowRectEx 计算包含标题栏/边框的窗口总尺寸 (w, h)。

    pywin32 未导出 AdjustWindowRectEx，故用 ctypes 调用。RECT 结构与函数签名
    只在首次调用时配置一次（模块级 _RECT），避免每次调整窗口重复定义。
    """
    global _adjust_window_rect_ready
    user32 = ctypes.windll.user32
    if not _adjust_window_rect_ready:
        user32.AdjustWindowRectEx.argtypes = [POINTER(_RECT), c_long, c_long, c_long]
        user32.AdjustWindowRectEx.restype = wintypes.BOOL
        _adjust_window_rect_ready = True
    rect = _RECT(0, 0, width, height)
    user32.AdjustWindowRectEx(byref(rect), style, False, ex_style)
    return rect.right - rect.left, rect.bottom - rect.top


def _desktop_process_image(pid) -> str:
    """返回进程 exe 完整路径；打开/查询失败（已退出、权限）返回空串。"""
    kernel32 = _win_kernel32()
    # PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = ctypes.c_ulong(520)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ''
    finally:
        kernel32.CloseHandle(handle)


def _desktop_exe_under_root(exe, root) -> bool:
    """exe 路径是否位于安装根目录之下（词法目录归属，不解析 junction）。

    用 commonpath 而非 startswith(root + sep)：安装根为盘符根（C:\\）或 UNC
    路径时拼接分隔符会误判；不同盘符/共享根时 commonpath 抛 ValueError，
    按不属于处理。
    """
    if not exe or not root:
        return False
    root_norm = os.path.normcase(os.path.abspath(root))
    exe_norm = os.path.normcase(os.path.abspath(exe))
    try:
        return os.path.commonpath([root_norm, exe_norm]) == root_norm
    except ValueError:
        return False


def _desktop_pid_under_root(pid, root) -> bool:
    """窗口归属进程的 exe 是否位于客户端安装目录之下。

    自动启动绑定时用于排除同标题的模拟器窗口（MuMu 专版窗口标题也在
    DESKTOP_WINDOW_TITLES 内），保证绑到的一定是安装目录拉起的客户端进程。
    """
    return _desktop_exe_under_root(_desktop_process_image(pid), root)


def _desktop_process_creation_time(pid) -> int:
    """返回进程创建时间（FILETIME 原始整数）；查询失败返回 0。

    与 exe 路径一起构成进程身份：PID 会被系统复用，创建时间不会撞车，
    状态文件凭两者校验认领的还是不是原来那个进程。
    """
    kernel32 = _win_kernel32()
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return 0
    try:
        created = ctypes.c_ulonglong()
        exited = ctypes.c_ulonglong()
        kernel_time = ctypes.c_ulonglong()
        user_time = ctypes.c_ulonglong()
        if not kernel32.GetProcessTimes(handle, byref(created), byref(exited),
                                        byref(kernel_time), byref(user_time)):
            return 0
        return int(created.value)
    finally:
        kernel32.CloseHandle(handle)


def _desktop_process_identity(pid) -> dict:
    """采集进程身份（exe 路径 + 创建时间）；任一查询失败对应字段为空/0。"""
    try:
        pid_int = int(str(pid))
    except (TypeError, ValueError):
        return {}
    return {
        'exe': _desktop_process_image(pid_int),
        'created': _desktop_process_creation_time(pid_int),
    }


def _desktop_parse_created(value) -> tuple:
    """解析创建时间字段，无法确认身份时返回明确的缺失或脏值状态。

    全仓 created 均为 _desktop_process_creation_time 的 FILETIME 原始
    整数，单位 100ns（2020 年约 1.325e17、2100 年约 1.58e17）；小于
    1e16 的正数是秒/毫秒级单位误写，判 garbage 而非 valid，避免窗口
    计算静默失效。JSON 往返可能把 FILETIME 写成 float（1.33e17 形式），
    整数值且不小于 1e16 的 float 与 int 分支同阈值判 valid（float64
    在该量级有 ≤16 个 100ns 单位的舍入误差，相等比较走
    _desktop_created_equal 容差）。0/空串/None 是明确的缺失（absent），
    与脏值区分。
    """
    if isinstance(value, bool):
        return ('garbage', 0) if value else ('absent', 0)
    if value is None:
        return 'absent', 0
    if isinstance(value, int):
        if value == 0:
            return 'absent', 0
        return ('valid', value) if value >= 10 ** 16 else ('garbage', 0)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 'absent', 0
        if text.isdecimal():
            parsed = int(text)
            if parsed == 0:
                return 'absent', 0
            return ('valid', parsed) if parsed >= 10 ** 16 else ('garbage', 0)
        return 'garbage', 0
    if isinstance(value, float):
        if value == 0.0:
            return 'absent', 0
        if value.is_integer() and value >= 10 ** 16:
            return 'valid', int(value)
        return 'garbage', 0
    return 'garbage', 0


def _desktop_created_equal(a, b) -> bool:
    """比较创建时间；容差 1ms，容忍 FILETIME 经 float 往返的舍入误差。

    float64 在 FILETIME 量级的舍入误差 ≤16（100ns 单位）；1ms 容差
    远大于该误差、远小于 PID 复用所需的最短间隔（原进程退出加 PID
    回收重分配远超 1ms），不削弱复用检测。
    """
    return abs(a - b) <= 10_000


def _desktop_identity_record_valid(identity) -> bool:
    """判断身份记录是否至少包含一个可用于认领的字段。"""
    if not isinstance(identity, dict):
        return False
    exe = identity.get('exe')
    if isinstance(exe, str) and exe.strip():
        return True
    return _desktop_parse_created(identity.get('created'))[0] == 'valid'


def _desktop_state_is_new_format(state) -> bool:
    """判断状态文件是否包含新格式身份字段。"""
    return isinstance(state, dict) and ('exe' in state or 'created' in state)


def _desktop_identity_verdict(recorded, current) -> str:
    """逐字段比较记录身份与当前身份，冲突时立即判定不匹配。"""
    if not isinstance(recorded, dict) or not _desktop_identity_record_valid(recorded):
        return 'unverifiable'

    recorded_exe = recorded.get('exe')
    if isinstance(recorded_exe, str):
        recorded_exe = recorded_exe.strip()
        recorded_exe_status = 'valid' if recorded_exe else 'absent'
    elif recorded_exe is None:
        recorded_exe = ''
        recorded_exe_status = 'absent'
    else:
        recorded_exe = ''
        recorded_exe_status = 'garbage'

    recorded_created_status, recorded_created = _desktop_parse_created(
        recorded.get('created'))
    if recorded_exe_status == 'garbage' or recorded_created_status == 'garbage':
        return 'mismatch'

    current = current if isinstance(current, dict) else {}
    current_exe = current.get('exe')
    if isinstance(current_exe, str):
        current_exe = current_exe.strip()
    else:
        current_exe = ''
    current_created_status, current_created = _desktop_parse_created(
        current.get('created'))
    if current_created_status != 'valid':
        current_created = 0

    exe_equal = False
    exe_unverifiable = False
    created_equal = False
    created_unverifiable = False

    if recorded_exe_status == 'valid':
        if not current_exe:
            exe_unverifiable = True
        elif os.path.normcase(recorded_exe) != os.path.normcase(current_exe):
            return 'mismatch'
        else:
            exe_equal = True

    if recorded_created_status == 'valid':
        if not current_created:
            created_unverifiable = True
        elif not _desktop_created_equal(current_created, recorded_created):
            return 'mismatch'
        else:
            created_equal = True

    if ((recorded_exe_status == 'valid' and not exe_equal
         or recorded_created_status == 'valid' and not created_equal)
            and created_equal and exe_unverifiable):
        return 'partial'
    if ((recorded_exe_status != 'valid' or exe_equal)
            and (recorded_created_status != 'valid' or created_equal)):
        return 'match'
    return 'unverifiable'


def _desktop_merge_identity(a, b) -> dict:
    """合并两份身份记录；冲突字段退回不可核验值。"""
    def normalize(identity):
        identity = identity if isinstance(identity, dict) else {}
        exe = identity.get('exe')
        exe = exe.strip() if isinstance(exe, str) else ''
        created_status, created = _desktop_parse_created(
            identity.get('created'))
        return exe, created if created_status == 'valid' else 0

    exe_a, created_a = normalize(a)
    exe_b, created_b = normalize(b)

    if (exe_a and exe_b
            and os.path.normcase(exe_a) != os.path.normcase(exe_b)):
        exe = ''
    else:
        exe = exe_a or exe_b

    if (created_a and created_b
            and not _desktop_created_equal(created_a, created_b)):
        created = 0
    else:
        created = created_a or created_b

    merged = {'exe': exe, 'created': created}
    if not _desktop_identity_record_valid(merged):
        for normalized_exe, normalized_created in (
                (exe_a, created_a), (exe_b, created_b)):
            normalized = {
                'exe': normalized_exe,
                'created': normalized_created,
            }
            if _desktop_identity_record_valid(normalized):
                return normalized
    return merged


def _desktop_exe_trusted_for_kill(exe, root=None) -> bool:
    """只允许已确认的客户端程序进入强杀路径。"""
    if not isinstance(exe, str) or not exe.strip():
        return False
    exe = exe.strip()
    return bool(
        os.path.basename(exe).lower() in ('onmyoji.exe', 'launch.exe')
        and root
        and _desktop_exe_under_root(exe, root))


def _desktop_process_parent_pid(pid):
    """查询父 PID：>0 父 PID；0 无父（自然终止）；None 查询失败。

    PID 4（System）是父链终点，其父查询不可靠且无意义，按无父返回 0。
    查询失败（OpenProcess/NtQuery 失败或异常）是证据不足，与查询成功
    确认无父必须分开：调用方据此区分「没命中」与「证据缺口」，把失败
    当自然终止会让排除型调用点漏排除、认领型调用点误判链路终止。
    """
    try:
        pid_int = int(str(pid))
        if pid_int <= 0:
            return 0
        if pid_int == 4:
            # System 进程是父链终点，其父查询不可靠且无意义
            return 0

        class PROCESS_BASIC_INFORMATION(ctypes.Structure):
            _fields_ = [
                ('Reserved1', ctypes.c_void_p),
                ('PebBaseAddress', ctypes.c_void_p),
                ('Reserved2', ctypes.c_void_p * 2),
                ('UniqueProcessId', ctypes.c_void_p),
                ('InheritedFromUniqueProcessId', ctypes.c_void_p),
            ]

        kernel32 = _win_kernel32()
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        ntdll = _win_ntdll()
        ntdll.NtQueryInformationProcess.argtypes = [
            wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p,
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        handle = kernel32.OpenProcess(0x1000, False, pid_int)
        if not handle:
            try:
                error_code = _win_get_last_error()
            except Exception:
                error_code = None
            _desktop_debug_throttled(
                f'desktop-parent-open:{pid_int}',
                f'查询桌面进程父 PID 的 OpenProcess 失败: pid={pid_int}, '
                f'GetLastError={error_code}')
            return None
        try:
            information = PROCESS_BASIC_INFORMATION()
            return_length = ctypes.c_ulong()
            status = ntdll.NtQueryInformationProcess(
                handle, 0, ctypes.byref(information),
                ctypes.sizeof(information), ctypes.byref(return_length))
            if status != 0:
                _desktop_debug_throttled(
                    f'desktop-parent-ntquery:{pid_int}',
                    f'查询桌面进程父 PID 的 NtQueryInformationProcess 失败: '
                    f'pid={pid_int}, NTSTATUS=0x{status & 0xFFFFFFFF:08X}')
                return None
            return int(information.InheritedFromUniqueProcessId or 0)
        finally:
            kernel32.CloseHandle(handle)
    except Exception as e:
        _desktop_debug_throttled(
            f'desktop-parent-exception:{type(e).__name__}',
            f'查询桌面进程父 PID 异常: {type(e).__name__}: {e}')
        return None


_WIN_KERNEL32 = None
_WIN_NTDLL = None


def _win_kernel32():
    """缓存的 kernel32 WinDLL（use_last_error=True）。

    use_last_error 使 _win_get_last_error() 有效；模块级缓存避免每次
    查询反复构造 WinDLL。测试 patch 本函数注入替身，不再 patch 全局
    ctypes 属性（patch di.ctypes 会改全局 ctypes 模块、与并行测试串扰）。

    本函数返回进程级缓存的同一 WinDLL 对象；任何调用方在该对象上设置的
    argtypes/restype 对全进程所有 kernel32 调用生效。调用方不得依赖 ctypes
    默认值（默认按 32 位 int 收发，x64 句柄高位会被截断）；需要指针尺寸
    签名的调用方须显式声明，如 _desktop_toolhelp_api_ready、
    _desktop_job_api_ready 的做法。

    缓存初始化幂等：重复调用只返回同一对象、不重建；各 *_api_ready 的
    重复声明以 argtypes+restype 双守卫短路。两守卫函数声明的导出互不
    重叠，同一导出不得在别处另设不同签名。
    """
    global _WIN_KERNEL32
    if _WIN_KERNEL32 is None:
        _WIN_KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
    return _WIN_KERNEL32


def _win_ntdll():
    """缓存的 ntdll 句柄；测试 patch 本函数注入替身。"""
    global _WIN_NTDLL
    if _WIN_NTDLL is None:
        _WIN_NTDLL = ctypes.windll.ntdll
    return _WIN_NTDLL


def _win_get_last_error():
    """ctypes.get_last_error 的模块内引用名；测试 patch 本函数。"""
    return ctypes.get_last_error()


# Toolhelp32 进程条目布局，模块级定义供快照与测试共用同一布局
class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wintypes.DWORD),
        ('cntUsage', wintypes.DWORD),
        ('th32ProcessID', wintypes.DWORD),
        ('th32DefaultHeapID', ctypes.c_void_p),
        ('th32ModuleID', wintypes.DWORD),
        ('cntThreads', wintypes.DWORD),
        ('th32ParentProcessID', wintypes.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', wintypes.DWORD),
        ('szExeFile', wintypes.WCHAR * 260),
    ]


def _ensure_api(func, restype, argtypes) -> None:
    """仅在导出声明不匹配时设置类型。

    ctypes 读回的 argtypes 可能是 tuple；将两侧规范化为 tuple，
    避免 tuple 与 list 比较恒为 False，导致守卫无法短路。
    """
    if (func.restype is restype
            and tuple(func.argtypes or ()) == tuple(argtypes)):
        return
    func.restype = restype
    func.argtypes = argtypes


def _desktop_toolhelp_api_ready() -> None:
    """给 kernel32 的 Toolhelp32 导出声明指针尺寸的 argtypes/restype。

    ctypes 默认按 32 位 int 收发返回值，x64 上快照句柄高位会被截断
    （与 _desktop_job_api_ready 同理）。
    """
    kernel32 = _win_kernel32()
    _ensure_api(
        kernel32.CreateToolhelp32Snapshot,
        wintypes.HANDLE,
        [wintypes.DWORD, wintypes.DWORD],
    )
    _ensure_api(
        kernel32.Process32FirstW,
        wintypes.BOOL,
        [wintypes.HANDLE, ctypes.c_void_p],
    )
    _ensure_api(
        kernel32.Process32NextW,
        wintypes.BOOL,
        [wintypes.HANDLE, ctypes.c_void_p],
    )


def _desktop_process_table_snapshot() -> dict:
    """用 Toolhelp32 快照枚举当前全进程表，失败时返回空表。"""
    _desktop_toolhelp_api_ready()
    kernel32 = _win_kernel32()

    snapshot = None
    try:
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            _desktop_warn_throttled(
                'desktop-snapshot-failed',
                '桌面进程快照失败，observed 桥接证据将停滞')
            return {}
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, byref(entry)):
            _desktop_warn_throttled(
                'desktop-snapshot-failed',
                '桌面进程快照失败，observed 桥接证据将停滞')
            return {}
        result = {}
        while True:
            result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snapshot, byref(entry)):
                break
        return result
    except Exception:
        _desktop_warn_throttled(
            'desktop-snapshot-failed',
            '桌面进程快照失败，observed 桥接证据将停滞')
        return {}
    finally:
        if snapshot and snapshot != ctypes.c_void_p(-1).value:
            try:
                kernel32.CloseHandle(snapshot)
            except Exception:
                pass


def _desktop_refresh_observed(observed, process_table):
    """用一轮进程快照刷新 observed 桥接记录（原地更新并返回 observed）。

    每轮对快照中每个 pid 重采创建时间：父 PID 变化或创建时间与记录
    不一致都说明 PID 已被新进程复用，旧记录作废重置，避免拿旧进程的
    窗口证据桥接新进程。采样读不到（0）时保留旧创建时间。快照中
    消失的 pid 记录保留——死中间进程的桥接靠它。

    取舍量化：每轮对全表逐个采样（典型桌面 200-400 个进程，各一次
    OpenProcess+GetProcessTimes），单轮开销估算数十毫秒量级（未实测，
    随进程数与权限浮动）；调用方在
    90 秒 spawn 轮询窗口内每轮调用，开销可接受。全表重采换来同父
    PID 复用可检出（只看父 PID 变化检不出同父复用）；不降频——
    降频会拉长复用误桥接窗口。
    """
    for pid, parent in process_table.items():
        try:
            created = _desktop_process_creation_time(pid)
        except Exception:
            created = 0
        record = observed.get(pid)
        if record is None:
            observed[pid] = {'parent': parent, 'created': created}
        elif record.get('parent') != parent:
            observed[pid] = {'parent': parent, 'created': created}
        elif record.get('created', 0) > 0 and created > 0 and \
                record['created'] != created:
            observed[pid] = {'parent': parent, 'created': created}
        elif record.get('created', 0) == 0 and created > 0:
            record['created'] = created
        else:
            record['parent'] = parent
    return observed


def _desktop_pid_descends_from(pid, ancestors, max_hops=4,
                               ancestor_created=None, recorded=None,
                               exclude=None, unknown_result=False) -> bool:
    """沿父链有限上溯，避免把别的实例进程树认领进来。

    ancestor_created 为祖先登记创建时间（pid -> FILETIME）：父活着时实读
    创建时间与登记不一致说明祖先 PID 已被复用，拒绝认领；父已死（实读
    创建时间读不到）时须子创建时间落在登记值窗口内且子 exe 在白名单内
    才认领，无登记值一律拒绝。这里的“无登记值一律拒绝”只适用于死祖先；
    祖先为本轮 spawned 且身份采样失败时登记值可能缺失，祖先仍活着时可
    通过实读创建时间不晚于子进程来认领。recorded 为已知中间进程记录
    （pid -> {'created': int, 'parent': int}）：中间进程已死时实读父链
    断裂，用记录中的创建时间做窗口校验、记录中的父 PID 桥接继续上溯。
    exclude 中的 PID（子本身或任一跳父）一律拒绝，防止把兄弟档案的
    进程树认领进来。中间进程若在两次快照之间出生并退出且从未被观察到，
    没有记录可供桥接，只能返回 unknown_result 表示证据不足。返回值区分
    三类：命中祖先 True；没命中（祖先集为空、父链自然终止、耗尽
    max_hops 且全程无证据缺口）或硬否定（exclude 命中、祖先 PID 复用、
    父创建时间晚于子、叶子 exe 读到且不在白名单）False；证据缺口
    （输入非法、父查询失败、父链成环、死中间进程无记录、创建时间或
    exe 读不到、死祖先窗口不满足）unknown_result。耗尽 max_hops 判
    False 是有意接受的漏判：链深超过 max_hops 的真后代会被漏认领/
    漏排除，但判 unknown_result 会让排除型调用点把整条长链候选全排除
    （fix6 M-1 的回归形态）；调用方每轮把 Job 成员并入 spawned 祖先集
    并刷新 observed 记录，深链中间进程被并入后后续轮次上溯距离缩短
    （Job 不可用时此兜底不成立，漏认领只影响强认领、弱候选仍拒绝认领）。
    max_hops=4 为经验估计：onmyoji.exe 启动器 →游戏进程 1-2 跳，中间
    加壳/更新器至多 3-4 跳。descends 漏判（判 False）不会导致误认领：
    强认领须 descends 返回 True 才成立，漏判的真后代至多落入弱候选，
    而弱候选只告警、拒绝认领且不登记待清理（见宽松窗口归属判定），
    不会被强杀。身份校验（_desktop_identity_verdict）与程序可信校验
    （_desktop_exe_trusted_for_kill）只证 PID 身份与 exe 可信、不证
    归属，不作为归属兜底论据。
    """
    def normalize_int(value):
        try:
            return int(str(value))
        except (TypeError, ValueError, OverflowError):
            return None

    current = normalize_int(pid)
    if current is None or current <= 0:
        return unknown_result
    normalized = set()
    try:
        # ancestors=None 与空集同归「空」：无祖先可命中，显式按没命中
        # 处理（下方 normalized 为空早退），不算证据缺口
        for ancestor in ancestors or ():
            ancestor_int = normalize_int(ancestor)
            if ancestor_int is not None and ancestor_int > 0:
                normalized.add(ancestor_int)
    except TypeError:
        return unknown_result
    if not normalized:
        # 祖先集为空：不可能命中，是没命中而非证据缺口。排除型调用点
        # 传 unknown_result=True 时若在此返回 True，会把全部候选误排除。
        return False
    created_map = {}
    if isinstance(ancestor_created, dict):
        for key, value in ancestor_created.items():
            key_int = normalize_int(key)
            value_int = normalize_int(value)
            if key_int is not None and value_int is not None:
                created_map[key_int] = value_int
    recorded_map = {}
    if isinstance(recorded, dict):
        for key, value in recorded.items():
            key_int = normalize_int(key)
            if key_int is None or not isinstance(value, dict):
                continue
            created_int = normalize_int(value.get('created'))
            parent_int = normalize_int(value.get('parent'))
            recorded_map[key_int] = {
                'created': created_int if created_int is not None else 0,
                'parent': parent_int if parent_int is not None else 0,
            }
    excluded = set()
    if isinstance(exclude, (set, frozenset, list, tuple)):
        for value in exclude:
            value_int = normalize_int(value)
            if value_int is not None:
                excluded.add(value_int)
    elif exclude is not None:
        _desktop_warn_throttled(
            f'desktop-descends-exclude:{type(exclude).__name__}',
            f'桌面进程归属 exclude 类型非法: {type(exclude).__name__}')
        return unknown_result
    if current in excluded:
        return False

    def child_in_descent_window(child_created, registered):
        # created 或 registered 为 0 时返回 False=窗口校验不通过
        # （证据不足）≠否定后代关系；调用方映射为 unknown_result 由业务极性决定。
        # 窗口越界（差值超 _DESKTOP_DESCENT_WINDOW 或 child 早于
        # registered 减 10_000_000）同样返回 False。
        return (registered > 0 and child_created > 0
                and child_created >= registered - 10_000_000
                and child_created - registered <= _DESKTOP_DESCENT_WINDOW)

    leaf_pid = current
    leaf_whitelist_state = None

    def leaf_whitelisted():
        """叶子（原始 pid）exe 白名单三态：'yes'/'no'/'unknown'。

        白名单只查叶子一次：桥接上溯时 current 换成中间进程，对已死
        中间进程查 exe 必假，不能作为证据。exe 读不到（权限/已退出）
        是证据不足（unknown），读到且不在白名单才是硬否定（no）。
        """
        nonlocal leaf_whitelist_state
        if leaf_whitelist_state is None:
            image = _desktop_process_image(leaf_pid)
            if isinstance(image, str) and image:
                leaf_whitelist_state = (
                    'yes' if Path(image).name.lower()
                    in ('onmyoji.exe', 'launch.exe') else 'no')
            else:
                leaf_whitelist_state = 'unknown'
        return leaf_whitelist_state

    seen = set()
    child_created = _desktop_process_creation_time(current)
    try:
        hops = max(0, int(max_hops))
    except (TypeError, ValueError, OverflowError):
        return unknown_result
    for _ in range(hops):
        parent = normalize_int(_desktop_process_parent_pid(current))
        if parent is None:
            # 父查询失败（None）属证据缺口：先用登记记录桥接——死中间进程
            # OpenProcess 失败返回 None，桥接是其唯一上溯通道；桥接父
            # 仍落入后续 excluded/seen/创建时间校验。无桥接判 unknown。
            bridge = recorded_map.get(current)
            if bridge:
                # 桥接一致性校验与 parent_created 分支同口径：记录的
                # created 须与子创建时间落在同一窗口（防 PID 复用后
                # 旧记录桥接），叶子 exe 白名单三态同样把关
                if not child_in_descent_window(
                        child_created,
                        normalize_int(bridge.get('created')) or 0):
                    return unknown_result
                state = leaf_whitelisted()
                if state == 'no':
                    return False
                if state == 'unknown':
                    return unknown_result
            parent = (normalize_int(bridge.get('parent')) or 0) if bridge else 0
            if parent <= 0:
                return unknown_result
        if parent <= 0:
            # 父查询成功确认无父（0）属自然终止：先用登记记录桥接父 PID 作
            # 双保险（快照父 PID 与 NtQuery 同为创建者 PID 数据，0 时桥接
            # 通常也为 0）；无桥接（或桥接父为 0）判 False。两分支语义
            # 差异有意：None 是查询失败、证据缺口；0 是查询成功确认无父、
            # 自然终止。死中间进程无记录的证据缺口走下方
            # parent_created<=0 分支。0 分支桥接不做 created 窗口校验：
            # 查询成功确认无父时桥接仅为双保险，且桥接父仍须过下方
            # excluded/seen/父创建时间校验，故与 None 分支的口径差异
            # 不构成 PID 复用误桥接通道。
            bridge = recorded_map.get(current)
            parent = (normalize_int(bridge.get('parent')) or 0) if bridge else 0
            if parent <= 0:
                return False
        if parent == 4 and 4 not in normalized:
            # _desktop_process_parent_pid 对 pid=4 本身已返 0；此处拦父链
            # 上溯到 System 的情形（含桥接父=4），两层互为双保险。
            return False
        if parent in excluded:
            return False
        if parent in seen:
            return unknown_result
        parent_created = _desktop_process_creation_time(parent)
        if parent in normalized:
            registered = created_map.get(parent, 0)
            if parent_created > 0:
                # 祖先活着：实读创建时间与登记不一致 = 祖先 PID 已被复用
                # （登记值可能经 float 往返，容差比较防舍入误判复用）
                if registered > 0 and not _desktop_created_equal(
                        registered, parent_created):
                    return False
                if child_created <= 0:
                    return unknown_result
                if parent_created > child_created:
                    return False
                return True
            # 祖先已退出：登记创建时间窗口 + 叶子 exe 白名单双证据才认领
            if not child_in_descent_window(child_created, registered):
                return unknown_result
            state = leaf_whitelisted()
            if state == 'yes':
                return True
            return False if state == 'no' else unknown_result
        if parent_created <= 0:
            # 中间进程已死：实读父链在此断裂，凭登记记录校验时间窗口并
            # 以记录中的父 PID 桥接继续上溯
            bridge = recorded_map.get(parent)
            if bridge is None:
                return unknown_result
            intermediate_created = normalize_int(bridge.get('created')) or 0
            if not child_in_descent_window(child_created,
                                           intermediate_created):
                return unknown_result
            state = leaf_whitelisted()
            if state == 'no':
                return False
            if state == 'unknown':
                return unknown_result
            next_parent = normalize_int(bridge.get('parent')) or 0
            if next_parent <= 0:
                # 登记的父 PID 为 0：快照观察到的链路在此自然终止，没命中
                return False
            if next_parent in excluded:
                return False
            if next_parent in seen:
                return unknown_result
            seen.add(parent)
            current = parent
            child_created = intermediate_created
            continue
        if child_created <= 0:
            return unknown_result
        if parent_created > child_created:
            return False
        seen.add(parent)
        current = parent
        child_created = parent_created
    # 耗尽 max_hops 且全程未遇证据缺口（缺口均已在循环内返回）：已知
    # 漏判，按 S-B 取舍判没命中（宁可漏判不全排除）
    _desktop_debug_throttled(
        f'desktop-descends-max-hops:{pid}',
        f'桌面进程归属耗尽 max_hops={hops} 判没命中（已知漏判）: pid={pid}')
    return False


def _desktop_pid_created_after(pid, reference_created) -> bool:
    """用创建时间限定宽松候选，避免认领启动前已经存在的窗口进程。"""
    created = _desktop_process_creation_time(pid)
    return bool(created and reference_created
                and created >= reference_created - 10_000_000)


def _desktop_state_spawned_records(state) -> dict:
    """把状态文件中的 spawned 统一解析成 PID 到身份的映射。"""
    records = {}
    if not isinstance(state, dict) or not isinstance(state.get('spawned'), list):
        return records
    for item in state['spawned']:
        try:
            if isinstance(item, dict):
                pid = int(str(item.get('pid')))
                if pid <= 0:
                    continue
                created_status, created = _desktop_parse_created(
                    item.get('created'))
                identity = {
                    'exe': item.get('exe') if isinstance(item.get('exe'), str)
                    else '',
                    'created': created if created_status == 'valid' else 0,
                }
                records[pid] = _desktop_merge_identity(
                    records[pid], identity) if pid in records else identity
            elif isinstance(item, int) and not isinstance(item, bool):
                if item > 0:
                    identity = {'exe': '', 'created': 0}
                    records[item] = _desktop_merge_identity(
                        records[item], identity) if item in records else identity
        except (TypeError, ValueError, OverflowError):
            continue
    return records


def _desktop_pending_cleanup_path(profile):
    """返回待清理记录文件路径。"""
    if profile is not None:
        return Path(profile) / 'oas_pending_cleanup.json'
    try:
        user = re.sub(r'[^A-Za-z0-9]', '_', getpass.getuser())
    except Exception:
        user = ''
    if not user:
        user = 'default'
    return Path(tempfile.gettempdir()) / f'oas_pending_cleanup_{user}.json'


def _desktop_pending_cleanup_legacy_path(profile):
    if profile is not None:
        return None
    return Path(tempfile.gettempdir()) / 'oas_pending_cleanup.json'


def _desktop_pending_cleanup_records(profile) -> dict:
    """读取跨轮次待核验清理记录；旧文件兼容一轮，过期损坏文件自动隔离。"""
    path = _desktop_pending_cleanup_path(profile)
    read_path = path
    if not path.exists():
        legacy = _desktop_pending_cleanup_legacy_path(profile)
        if legacy is None or not legacy.exists():
            return {}
        read_path = legacy
    try:
        data = json.loads(read_path.read_text(encoding='utf-8'))
        if not isinstance(data, list):
            raise ValueError('待清理记录不是列表')
        _desktop_note_read_success(read_path)
    except FileNotFoundError:
        # exists 与 read 之间的删除竞态：文件已不存在等同无记录
        _desktop_note_read_success(read_path)
        return {}
    except OSError as e:
        # 瞬时读失败（权限/共享冲突）不是损坏：返回 None 表示不可确认，
        # 不隔离、不丢记录，下轮重试；连续失败由计数升级 error
        _desktop_note_read_oserror(read_path, e)
        return None
    # RecursionError：json 深嵌套触发的损坏；MemoryError 不捕获——进程级
    # 紧急状态下捕获也无法可靠恢复，任其向上冒泡终止本轮
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError,
            RecursionError) as e:
        try:
            mtime = read_path.stat().st_mtime
        except FileNotFoundError:
            _desktop_note_read_success(read_path)
            return {}
        except Exception:
            return None
        if time.time() - mtime <= 600:
            return None
        corrupt = read_path.with_name(
            read_path.name + f'.corrupt-{int(mtime)}')
        try:
            os.replace(read_path, corrupt)
        except FileNotFoundError:
            _desktop_note_read_success(read_path)
            return {}
        except Exception as rename_error:
            logger.error(
                f'隔离损坏的待清理桌面进程记录失败: {read_path}: {rename_error}')
            return None
        logger.error(f'已隔离损坏的待清理桌面进程记录: {read_path} -> {corrupt}: {e}')
        _desktop_note_read_success(read_path)
        return {}
    records = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            pid = int(str(item.get('pid')))
            if pid <= 0:
                continue
            created_status, created = _desktop_parse_created(
                item.get('created'))
            identity = {
                'exe': item.get('exe') if isinstance(item.get('exe'), str)
                else '',
                'created': created if created_status == 'valid' else 0,
            }
            records[pid] = _desktop_merge_identity(
                records[pid], identity) if pid in records else identity
        except (TypeError, ValueError, OverflowError):
            continue
    return records


def _desktop_write_pending_cleanup(profile, records) -> bool:
    """原子保存待核验清理记录。"""
    path = _desktop_pending_cleanup_path(profile)
    legacy = _desktop_pending_cleanup_legacy_path(profile)
    try:
        if not records:
            path.unlink(missing_ok=True)
            if legacy is not None and legacy != path:
                try:
                    legacy.unlink(missing_ok=True)
                except Exception as e:
                    logger.warning(f'删除旧待清理桌面进程记录失败: {legacy}: {e}')
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        data = []
        for pid, identity in sorted(records.items()):
            data.append({
                'pid': int(pid),
                'exe': identity.get('exe', '') if isinstance(identity, dict)
                else '',
                'created': identity.get('created', 0)
                if isinstance(identity, dict) else 0,
            })
        temporary = path.with_name(path.name + '.tmp')
        text = json.dumps(data, ensure_ascii=False)
        try:
            temporary.write_text(text, encoding='utf-8')
            os.replace(temporary, path)
        except OSError:
            # 与实例状态写入同口径：瞬时共享冲突等待后重试一次
            time.sleep(0.2)
            temporary.write_text(text, encoding='utf-8')
            os.replace(temporary, path)
        if legacy is not None and legacy != path and legacy.exists():
            try:
                legacy.unlink()
            except Exception as e:
                logger.warning(f'删除旧待清理桌面进程记录失败: {legacy}: {e}')
        return True
    except Exception as e:
        logger.warning(f'写入待清理桌面进程记录失败: {path}: {e}')
        return False


def _desktop_cleanup_recorded_leftovers(state, exclude_pids=None,
                                        profile=None, root=None) -> dict:
    """按身份清理历史残留；无法确认归属的进程只登记待核验。"""
    records = _desktop_state_spawned_records(state)
    pending = _desktop_pending_cleanup_records(profile)
    pending_readable = pending is not None
    if not pending_readable:
        logger.error('读取待清理桌面进程记录失败，保留原文件')
        pending = {}
    for pid, identity in pending.items():
        records[pid] = _desktop_merge_identity(
            records[pid], identity) if pid in records else identity

    excluded = set()
    if isinstance(exclude_pids, (int, str)):
        exclude_pids = (exclude_pids,)
    try:
        for item in exclude_pids or ():
            try:
                pid = int(str(item))
            except (TypeError, ValueError, OverflowError):
                continue
            if pid > 0:
                excluded.add(pid)
    except TypeError:
        pass

    foreign = _desktop_foreign_owned_pids(profile)
    remaining = {}
    if foreign is None:
        for pid, recorded in records.items():
            if pid not in excluded and desktop_pid_alive(pid):
                remaining[pid] = recorded
        if pending_readable and not _desktop_write_pending_cleanup(
                profile, remaining):
            logger.error('写入待清理桌面进程记录失败')
        return remaining

    to_kill = set()
    for pid, recorded in records.items():
        if pid in excluded or not desktop_pid_alive(pid):
            continue
        if pid in foreign:
            logger.warning(
                f'跳过历史桌面进程 PID={pid}：属于兄弟档案')
            continue
        current = _desktop_process_identity(pid)
        verdict = _desktop_identity_verdict(recorded, current)
        if verdict in ('match', 'partial'):
            to_kill.add(pid)
        elif verdict == 'unverifiable':
            current_exe = current.get('exe') if isinstance(current, dict) else ''
            if not current_exe:
                remaining[pid] = recorded
            elif _desktop_exe_trusted_for_kill(current_exe, root):
                to_kill.add(pid)
            else:
                logger.warning(
                    f'跳过历史桌面进程 PID={pid}：身份不完整且程序不可信')
        else:
            logger.warning(
                f'跳过历史桌面进程 PID={pid}：身份不匹配，疑似 PID 已复用')

    if to_kill:
        try:
            still = _desktop_terminate_pids(to_kill, root=root, identities=records)
        except Exception as e:
            logger.warning(f'清理历史桌面进程失败: {e}')
            still = to_kill
        for pid in still:
            if pid in records:
                remaining[pid] = records[pid]
    if pending_readable and not _desktop_write_pending_cleanup(
            profile, remaining):
        logger.error('写入待清理桌面进程记录失败')
    return remaining


def _desktop_foreign_pending_launcher_identities(profile) -> dict:
    """收集兄弟档案仍在启动中的、未确认不匹配的启动器登记创建时间。

    返回 pid -> created（created 经 _desktop_parse_created 解析，无效记 0）；
    归属不可确认（瞬时读失败、未过期的损坏登记）返回 None，调用方必须
    fail-closed。profile 为 None 时返回空 dict。
    """
    if profile is None:
        return {}
    result = {}
    try:
        current_profile = Path(profile).resolve()
        parent = current_profile.parent
        for sibling in parent.iterdir():
            if not sibling.is_dir() or sibling.resolve() == current_profile:
                continue
            path = sibling / 'oas_launch_pending.json'
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(data, dict):
                    raise ValueError('启动登记不是对象')
                pid = int(str(data.get('launcher_pid')))
                _desktop_note_read_success(path)
            except FileNotFoundError:
                # exists 与 read 之间的删除竞态：该兄弟登记已消失，跳过
                continue
            except OSError as e:
                # 瞬时读失败不按损坏处理：归属不可确认，返回 None
                _desktop_note_read_oserror(path, e)
                return None
            # RecursionError：json 深嵌套触发的损坏；MemoryError 不捕获
            # （进程级紧急状态，捕获也无法可靠恢复）
            except (json.JSONDecodeError, UnicodeDecodeError, TypeError,
                    ValueError, RecursionError):
                try:
                    mtime = path.stat().st_mtime
                except FileNotFoundError:
                    # stat 与读取之间兄弟登记已消失
                    continue
                except Exception:
                    return None
                if time.time() - mtime > 600:
                    logger.warning(f'跳过过期损坏的兄弟档案启动登记: {path}')
                    continue
                return None
            if pid <= 0 or not desktop_pid_alive(pid):
                continue
            created_status, created = _desktop_parse_created(
                data.get('created'))
            recorded = {
                'exe': data.get('exe') if isinstance(data.get('exe'), str)
                else '',
                'created': created if created_status == 'valid' else 0,
            }
            if _desktop_identity_verdict(
                    recorded, _desktop_process_identity(pid)) != 'mismatch':
                result[pid] = recorded['created']
    except Exception:
        return None
    return result


def _desktop_foreign_owned_pids(profile) -> set:
    """收集兄弟档案中未确认不匹配的主进程和 spawned 进程。"""
    if profile is None:
        return set()
    result = set()
    try:
        current_profile = Path(profile).resolve()
        for sibling in current_profile.parent.iterdir():
            if not sibling.is_dir() or sibling.resolve() == current_profile:
                continue
            path = sibling / 'oas_instance.json'
            if not path.exists():
                continue
            try:
                state = json.loads(path.read_text(encoding='utf-8'))
                _desktop_note_read_success(path)
            except FileNotFoundError:
                # exists 与 read 之间的删除竞态：该兄弟状态已消失，跳过
                continue
            except OSError as e:
                _desktop_note_read_oserror(path, e)
                return None
            except (json.JSONDecodeError, UnicodeDecodeError, TypeError,
                    ValueError, RecursionError) as e:
                state = None
                corrupt_error = e
            else:
                corrupt_error = None
                if not isinstance(state, dict):
                    corrupt_error = ValueError('兄弟档案状态不是对象')
            if corrupt_error is not None:
                try:
                    mtime = path.stat().st_mtime
                except FileNotFoundError:
                    continue
                except Exception:
                    return None
                if time.time() - mtime <= 600:
                    return None
                corrupt = path.with_name(
                    path.name + f'.corrupt-{int(mtime)}')
                try:
                    os.replace(path, corrupt)
                except FileNotFoundError:
                    continue
                except Exception:
                    return None
                _desktop_note_read_success(path)
                # 取舍：损坏的兄弟状态不隔离会让 foreign 恒为 None、
                # 所有启动被 fail-closed 挡死；600 秒宽限是给兄弟实例
                # 自行重写状态的机会，宽限后隔离是两害相权。隔离后该
                # 兄弟档案的活进程不再受 foreign 保护，可能被本实例
                # 宽松路径误认领，故以 error 级别留痕待人工检查。
                logger.error(
                    f'已隔离过期损坏的兄弟桌面状态文件: {path} -> {corrupt}: '
                    f'{corrupt_error}。隔离后该兄弟档案的活进程不再受 '
                    f'foreign 保护，可能被本实例误认领，请人工检查该档案')
                continue
            try:
                main_pid = int(str(state.get('pid')))
            except (TypeError, ValueError, OverflowError):
                main_pid = 0
            if main_pid > 0 and desktop_pid_alive(main_pid):
                if _desktop_state_is_new_format(state):
                    verdict = _desktop_identity_verdict(
                        state, _desktop_process_identity(main_pid))
                else:
                    verdict = 'unverifiable'
                if verdict != 'mismatch':
                    result.add(main_pid)
            for pid, recorded in _desktop_state_spawned_records(state).items():
                if (not desktop_pid_alive(pid)
                        or pid == main_pid):
                    continue
                verdict = _desktop_identity_verdict(
                    recorded, _desktop_process_identity(pid))
                if verdict != 'mismatch':
                    result.add(pid)
    except Exception:
        return None
    return result


def list_desktop_windows(titles=None) -> list:
    """枚举当前所有桌面客户端窗口。

    返回 [{'pid': int, 'title': str, 'hwnd': int, 'x': int, 'y': int}]，按屏幕位置
    排序。桌面客户端多开时窗口标题完全相同，只能靠 PID 区分，附带左上角坐标是为了
    按"窗口摆在哪"对号入座。按坐标排序保证同一组窗口每次枚举顺序稳定
    （EnumWindows 的返回顺序随 Z 序变化）。

    titles 为 None 时用 DESKTOP_WINDOW_TITLES；调用方按配置里的窗口标题
    （device.handle）过滤候选时传入自定义标题组。坐标在 DPI 感知上下文内读取，
    是物理像素，与 desktop_window_pos 配置同一空间（OAS 进程自身未声明 DPI 感知，
    上下文外读到的是虚拟化坐标）。
    """
    wanted = tuple(titles) if titles else DESKTOP_WINDOW_TITLES

    def enum_cb(hwnd, param):
        # 回调内先按标题过滤，只收集命中的窗口；标题读取撞上窗口销毁竞态时
        # 跳过该窗口并继续枚举（返回 True），不能让异常中断整轮枚举
        try:
            title = GetWindowText(hwnd)
        except Exception:
            return True
        if title in wanted:
            param.append((hwnd, title))
        return True

    handles = []
    EnumWindows(enum_cb, handles)
    result = []
    with dpi_awareness():
        for hwnd, title in handles:
            try:
                rect = GetWindowRect(hwnd)
                pid = GetWindowThreadProcessId(hwnd)[1]
            except Exception:
                # 窗口在枚举与取属性之间被关闭，跳过即可
                continue
            result.append({
                'pid': pid,
                'title': title,
                'hwnd': hwnd,
                'x': rect[0],
                'y': rect[1],
            })
    result.sort(key=lambda w: (w['x'], w['y'], w['pid']))
    return result


# ---------------------------------------------------------------------- 多开档案隔离

def _desktop_is_junction(path: Path) -> bool:
    """路径是否为目录联接（junction）。Python 3.12+ 有 Path.is_junction；
    旧版本用 GetFileAttributesW 的重解析点属性位判断。"""
    is_junction = getattr(path, 'is_junction', None)
    if callable(is_junction):
        try:
            return bool(is_junction())
        except OSError:
            return False
    try:
        get_attributes = _win_kernel32().GetFileAttributesW
        get_attributes.restype = ctypes.c_ulong
        attrs = get_attributes(str(path))
        return attrs != 0xFFFFFFFF and bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except Exception:
        return False


def _desktop_junction_target_matches(link: Path, target: Path) -> bool:
    """junction 的实际目标是否指向 target（规范化后比较，容忍 \\\\?\\ 前缀）。"""
    try:
        actual = os.readlink(link)
    except OSError:
        return False
    actual = actual[4:] if actual.startswith('\\\\?\\') else actual
    if not os.path.isabs(actual):
        actual = os.path.join(os.path.dirname(os.path.abspath(link)), actual)
    return (os.path.normcase(os.path.normpath(actual))
            == os.path.normcase(os.path.normpath(str(target))))


def desktop_make_junction(link: Path, target: Path) -> bool:
    """创建目录联接（junction 不需要管理员权限）；返回 link 是否已正确指向 target。

    junction 是 NTFS 重解析点，对程序透明且不占空间，用来让每个档案共享真实安装
    目录里的只读大目录（bin/res/zipres 等），避免多开复制数个 GB。

    已存在路径必须验证：预先存在的普通目录不是 junction（is_dir 会穿透误判），
    指向错误目标的 junction 也不能当作已满足——两者都返回 False 交调用方判失败，
    绝不擅自删除用户或旧版本留下的目录。
    """
    if os.path.lexists(link):
        if _desktop_is_junction(link):
            if _desktop_junction_target_matches(link, target):
                return True
            if not link.exists():
                # 断裂的 junction：原目标已被删掉，摘掉后按新目标重建
                try:
                    os.rmdir(link)
                except OSError:
                    return False
            else:
                logger.warning(f'junction 目标不符（不自动删除）: {link} 应指向 {target}')
                return False
        elif not link.exists():
            # 无法确认类型的断裂重解析点：不自动处理，按失败交调用方
            logger.warning(f'路径已存在且无法确认是 junction，不自动处理: {link}')
            return False
        else:
            logger.warning(f'路径已存在且不是 junction（普通目录/文件，不自动删除）: {link}')
            return False
    if not target.is_dir():
        logger.warning(f'junction 目标不存在，跳过共享: {target}')
        return False
    link.parent.mkdir(parents=True, exist_ok=True)
    # 不走 text=True：mklink 的输出是中文 GBK，按 UTF-8 解码会在管道读取线程里
    # 炸 UnicodeDecodeError；bytes 接收，只在失败时容错解码后记日志
    try:
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning(f'mklink 执行失败（超时/系统异常）: {link} <- {target}: {e}')
        return False
    if result.returncode != 0:
        stdout = result.stdout.decode('utf-8', errors='replace')
        stderr = result.stderr.decode('utf-8', errors='replace')
        logger.warning(f'mklink 失败: {link} <- {target}\\n{stdout}{stderr}')
        return False
    if not link.is_dir():
        logger.warning(f'mklink 返回成功但链接不可用: {link}')
        return False
    return True


DESKTOP_PROFILE_READY_MARKER = '.oas_profile_ready.json'
DESKTOP_PROFILE_LAYOUT_VERSION = 1


def _desktop_profile_key_files_ok(profile: Path, root: Path) -> bool:
    """档案关键结构是否齐备：假主目录、Documents 与安装根小文件副本。

    安装根小文件按大小校验（源文件是只读的，副本大小不符即半成品复制）；
    Documents 根文件是账号记忆、客户端会改写，只校验存在，不校验大小。
    """
    if not (profile / 'home' / 'AppData' / 'Roaming').is_dir():
        return False
    if not (profile / 'home' / 'AppData' / 'Local' / 'Temp').is_dir():
        return False
    if not (profile / 'Documents').is_dir():
        return False
    for item in root.iterdir():
        if item.is_dir():
            continue
        destination = profile / item.name
        if not destination.is_file() or destination.stat().st_size != item.stat().st_size:
            return False
    return True


def _desktop_profile_marker_ok(profile: Path) -> bool:
    """完成标记是否存在且布局版本匹配。标记只在全部搭建成功后原子落盘。"""
    marker = profile / DESKTOP_PROFILE_READY_MARKER
    if not marker.is_file():
        return False
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
    except Exception:
        return False
    return isinstance(data, dict) and data.get('version') == DESKTOP_PROFILE_LAYOUT_VERSION


def desktop_prepare_profile(profile: Path, root: Path) -> None:
    """搭建多开实例档案目录（幂等，可重复执行）。

    隔离结构：
    - 安装根与 Documents 下的大量子目录：junction 共享，0 额外占用；
    - Documents 根配置文件（clientconfig 等，实测合计仅几 MB）：复制成独立文件；
    - home/：假用户主目录，SDK 账号库（Netease\\Mpay）按档案落盘。

    完成语义：开始搭建先摘除旧完成标记，全部 junction/复制成功且关键文件
    校验通过后才原子写入新标记。中途中断的半成品没有标记，下次会重新走
    搭建补齐，绝不会被当作就绪直接启动（那会登录到错误账号）。
    任一共享 junction 失败（目标存在却建不成）即抛 RuntimeError 拒绝启动。
    """
    profile.mkdir(parents=True, exist_ok=True)
    marker = profile / DESKTOP_PROFILE_READY_MARKER
    marker.unlink(missing_ok=True)
    failed = []
    for name in DESKTOP_PROFILE_SHARED_DIRS:
        if (root / name).is_dir() and not desktop_make_junction(profile / name, root / name):
            failed.append(name)
    for name in DESKTOP_PROFILE_ISOLATED_DIRS:
        (profile / name).mkdir(exist_ok=True)
    for name in DESKTOP_PROFILE_HOME_DIRS:
        (profile / name).mkdir(parents=True, exist_ok=True)
    # 安装根小文件（neox.xml / client.ini / pkginfo.json 等，KB 级）。引擎在 cwd 下
    # 找 neox.xml，缺了起不来；cwd 即档案目录，所以这些文件必须各档案一份。
    # 副本大小与源不符说明上次复制中断，重新复制覆盖半成品
    for item in root.iterdir():
        if item.is_dir():
            continue
        destination = profile / item.name
        if not destination.is_file() or destination.stat().st_size != item.stat().st_size:
            shutil.copy2(item, destination)
    # Documents：根文件独立复制（账号记忆所在），子目录 junction 共享（8G 资源不复制）
    real_docs = root / 'Documents'
    if real_docs.is_dir():
        for sub in real_docs.iterdir():
            destination = profile / 'Documents' / sub.name
            if sub.is_dir():
                if not desktop_make_junction(destination, sub):
                    failed.append(f'Documents/{sub.name}')
            elif not destination.exists():
                shutil.copy2(sub, destination)
    if failed:
        raise RuntimeError(f'多开档案共享目录搭建失败: {", ".join(failed)}')
    if not _desktop_profile_key_files_ok(profile, root):
        raise RuntimeError(f'多开档案关键文件校验未通过: {profile}')
    tmp = marker.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(
        {'version': DESKTOP_PROFILE_LAYOUT_VERSION, 'prepared_at': time.time()},
        ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, marker)


def desktop_profile_env(profile: Path) -> dict:
    """构造档案隔离的启动环境：USERPROFILE 指向档案内的假主目录。

    SDK 并不读 APPDATA 环境变量（走 Shell 已知文件夹 API + 注册表），真正起隔离
    作用的是 USERPROFILE；APPDATA/LOCALAPPDATA/TEMP 一并设上，避免个别组件走
    环境变量时写到全局用户目录。
    """
    home = profile / 'home'
    env = dict(os.environ)
    env['USERPROFILE'] = str(home)
    env['HOMEDRIVE'] = home.drive
    env['HOMEPATH'] = str(home)[len(home.drive):]
    env['APPDATA'] = str(home / 'AppData' / 'Roaming')
    env['LOCALAPPDATA'] = str(home / 'AppData' / 'Local')
    env['TEMP'] = str(home / 'AppData' / 'Local' / 'Temp')
    env['TMP'] = env['TEMP']
    return env


def desktop_profile_path(configured: str):
    """把配置里的档案目录归一化成 Path；未配置返回 None（原行为，不隔离）。"""
    configured = (configured or '').strip()
    if not configured:
        return None
    path = Path(configured).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def _desktop_is_install_root(path: Path) -> bool:
    """安装根判定与 desktop_game_exe 的选择规则一致：bin\\onmyoji.exe 或根 Launch.exe。

    两处必须同规则，否则只有 Launch.exe 的安装目录过不了校验，
    desktop_game_exe 的 Launch.exe 回退永远不可达。
    """
    return (path / 'bin' / 'onmyoji.exe').is_file() or (path / 'Launch.exe').is_file()


def desktop_root_from_path(value: str):
    """把用户填的路径归一化成安装目录；无效返回 None。"""
    path = Path(value).expanduser()
    if path.is_file():
        # 允许直接填 bin\onmyoji.exe 或 Launch.exe 的完整路径
        if path.name.lower() == 'onmyoji.exe' and path.parent.name.lower() == 'bin':
            path = path.parent.parent
        elif path.name.lower() == 'launch.exe':
            path = path.parent
        else:
            path = path.parent
    if _desktop_is_install_root(path):
        return path.resolve()
    return None


def desktop_discover_install_root():
    """按 %ProgramFiles%\Onmyoji 与注册表 Uninstall 的 InstallLocation 自动发现安装目录。"""
    for env in ('ProgramFiles', 'ProgramFiles(x86)'):
        raw = os.environ.get(env)
        if raw and _desktop_is_install_root(Path(raw) / 'Onmyoji'):
            return (Path(raw) / 'Onmyoji').resolve()
    try:
        import winreg
    except ImportError:
        # 非 Windows 环境没有注册表，自动发现到此为止（预期情况，不刷警告）
        logger.info('winreg 不可用，跳过注册表自动发现安装目录')
        return None
    try:
        roots = (
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'),
            (winreg.HKEY_CURRENT_USER, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
        )
        for hive, key_path in roots:
            try:
                with winreg.OpenKey(hive, key_path) as parent:
                    for index in range(winreg.QueryInfoKey(parent)[0]):
                        try:
                            with winreg.OpenKey(parent, winreg.EnumKey(parent, index)) as child:
                                display, _ = winreg.QueryValueEx(child, 'DisplayName')
                                if '阴阳师' not in str(display) and 'Onmyoji' not in str(display):
                                    continue
                                location, _ = winreg.QueryValueEx(child, 'InstallLocation')
                                if location and _desktop_is_install_root(Path(location)):
                                    return Path(location).resolve()
                        except OSError:
                            continue
            except OSError:
                continue
    except Exception as e:
        # 注册表键不存在等预期情况已在内层按 OSError 跳过；走到这里的是
        # 类型转换等未预期错误，必须留痕，否则只表现为「未找到安装目录」
        logger.warning(f'注册表自动发现安装目录异常: {type(e).__name__}: {e}')
    return None


def desktop_install_root(game_path: str) -> str:
    """解析桌面客户端安装目录：优先配置的 game_path，其次自动发现。

    只认含 bin\onmyoji.exe（或根目录 Launch.exe）的安装目录，找不到返回空串。
    """
    configured = (game_path or '').strip()
    if configured:
        root = desktop_root_from_path(configured)
        if root is not None:
            return str(root)
        logger.warning(f'游戏安装目录配置无效: {configured}，尝试自动发现')
    root = desktop_discover_install_root()
    return str(root) if root else ''


def desktop_instance_state_path(profile):
    """档案内运行时状态文件路径；未配档案返回 None。

    PID 不写配置（每次重启都会变），改记在档案里：OAS 下次启动凭它精确认领
    "这个档案的实例是哪个 PID"，多开时枚举同标题窗口无法区分归属。
    """
    if profile is None:
        return None
    return Path(profile) / 'oas_instance.json'


def desktop_read_instance_state(profile) -> Optional[dict]:
    """读档案状态文件；不存在/损坏/未配档案返回空 dict。

    瞬时 OSError（权限/共享冲突）返回 None 表示归属不可确认，调用方必须
    fail-closed（拒绝启动/拒绝认领），不能按无状态继续拉起新实例。
    """
    path = desktop_instance_state_path(profile)
    if path is None:
        return {}
    if not path.is_file():
        _desktop_note_read_success(path)
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        _desktop_note_read_success(path)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        # is_file 与 read 之间的删除竞态：文件已不存在等同无状态
        _desktop_note_read_success(path)
        return {}
    except OSError as e:
        _desktop_note_read_oserror(path, e)
        return None
    # RecursionError：json 深嵌套触发的损坏；MemoryError 不捕获
    # （进程级紧急状态，捕获也无法可靠恢复）
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
        _desktop_error_throttled(
            f'desktop-state-corrupt:{path}',
            f'桌面实例状态文件损坏: {path}: {e}')
        return {}
    except Exception as e:
        _desktop_error_throttled(
            f'desktop-state-read:{path}',
            f'读取桌面实例状态文件失败，无法确认归属: {path}: {e}')
        return None


def desktop_write_instance_state(profile, pid, spawned=None, spawned_identities=None) -> bool:
    """把当前实例 PID 与进程身份写进档案状态文件（tmp + replace 原子替换）。

    除 PID 外保存 exe 路径与进程创建时间：PID 会被系统复用，下次认领时
    凭身份校验「还是不是原来那个进程」，防止跳过启动或控制到别的进程。
    spawned 为本轮启动拉起的全部进程（启动器等），供停止时一并清理；
    spawned 逐项同样保存 exe+created，停止强杀前凭它校验、PID 被复用
    给无关进程时跳过不杀。spawned=None 表示保留状态文件中既有记录
    （认领路径不丢启动器记录），空集合表示明确无残留。

    返回 True 表示写入成功或无需写入（未配档案）；False 表示重试后仍
    放弃或失败。瞬时 OSError（读 previous 失败、写盘失败）内部 sleep
    0.2 秒重试一次，调用方无需再重试，只需留痕。
    """
    path = desktop_instance_state_path(profile)
    if path is None:
        return True
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        identities = spawned_identities if isinstance(spawned_identities, dict) else {}
        try:
            pid_int = int(str(pid))
        except (TypeError, ValueError, OverflowError):
            pid_int = None
        identity = _desktop_merge_identity(
            identities.get(pid_int) if pid_int is not None else None,
            _desktop_process_identity(pid))
        data = {'pid': int(pid), 'exe': identity.get('exe', ''),
                'created': identity.get('created', 0)}
        if spawned is None:
            previous = desktop_read_instance_state(profile)
            if previous is None:
                # previous 为 None 只源于瞬时 OSError 读失败（不存在/损坏
                # 返回 {}）：短暂等待让兄弟实例的 replace 竞态/共享冲突
                # 消退后重读一次，仍不可确认才为保全 spawned 记录放弃
                time.sleep(0.2)
                previous = desktop_read_instance_state(profile)
            if previous is None:
                logger.warning(
                    f'桌面实例状态不可确认，为保全 spawned 记录放弃写入: {path}')
                return False
            if isinstance(previous, dict) and 'spawned' in previous:
                data['spawned'] = previous['spawned']
        else:
            saved_spawned = {}
            for item in spawned:
                try:
                    item_identity = item if isinstance(item, dict) else {}
                    spawned_pid = int(item_identity.get('pid') if item_identity else item)
                except (TypeError, ValueError, OverflowError):
                    continue
                item_id = identities.get(spawned_pid) or item_identity
                try:
                    item_id = _desktop_merge_identity(
                        item_id, _desktop_process_identity(spawned_pid))
                except Exception:
                    pass
                try:
                    created = int(item_id.get('created') or 0)
                except (TypeError, ValueError, OverflowError):
                    created = 0
                saved_spawned[spawned_pid] = {
                    'pid': spawned_pid,
                    'exe': str(item_id.get('exe') or ''),
                    'created': created,
                }
            data['spawned'] = [saved_spawned[p] for p in sorted(saved_spawned)]
        tmp = path.with_suffix('.json.tmp')
        text = json.dumps(data, ensure_ascii=False)
        try:
            tmp.write_text(text, encoding='utf-8')
            os.replace(tmp, path)
        except OSError:
            # 瞬时写盘失败（共享冲突/兄弟实例 replace 竞态）：等待后重试
            # 一次，第二次仍失败抛给外层统一留痕；非 OSError 不重试
            time.sleep(0.2)
            tmp.write_text(text, encoding='utf-8')
            os.replace(tmp, path)
        return True
    except Exception as e:
        logger.warning(f'写入桌面实例状态文件失败: {path}: {e}')
        return False


def _desktop_write_state_or_log(profile, pid, scene, spawned=None,
                                spawned_identities=None) -> bool:
    """写实例状态，失败时以 error 留痕（scene 标注调用场景便于定位）。"""
    if desktop_write_instance_state(
            profile, pid, spawned=spawned,
            spawned_identities=spawned_identities):
        return True
    logger.error(f'主 PID={pid} 状态落盘失败（{scene}）')
    return False


def _desktop_write_state_and_clear_pending(profile, pid, scene, spawned=None,
                                           spawned_identities=None) -> bool:
    """绑定路径写状态：成功才清启动登记，失败保留登记供下轮合并清理。

    启动登记（oas_launch_pending.json）是兄弟实例排除本实例进程树的
    证据；状态落盘失败时清掉它会让兄弟实例失去排除依据、可能误认领。
    """
    written = _desktop_write_state_or_log(
        profile, pid, scene, spawned=spawned,
        spawned_identities=spawned_identities)
    if written:
        _desktop_clear_launch_pending(profile)
    else:
        logger.warning(
            f'主 PID={pid} 保留启动登记待下轮合并清理（{scene}）')
    return written


def _desktop_state_identity_matches(state: dict) -> bool:
    """判断状态文件记录的 PID 是否仍是该档案认领的客户端进程。

    新格式必须按记录的身份字段校验；字段无法确认时只接受窗口归属。
    旧格式保留进程名白名单或窗口归属的兼容认领路径。
    """
    if not isinstance(state, dict):
        return False
    pid = state.get('pid')
    if not pid:
        return False
    if _desktop_state_is_new_format(state):
        verdict = _desktop_identity_verdict(
            {'exe': state.get('exe'), 'created': state.get('created')},
            _desktop_process_identity(pid))
        if verdict in ('match', 'partial'):
            return True
        if verdict == 'mismatch':
            return False
        try:
            hwnd = find_desktop_window_by_pid(pid)
        except EmulatorNotRunningError:
            return False
        if not hwnd:
            return False
        exe = _desktop_process_image(pid)
        if not exe:
            # 身份不可确认但窗口确属该 PID：窗口归属兜底认领并留痕，
            # PID 被无关窗口进程复用且映像不可读的残余风险靠此日志可观测
            _desktop_warn_throttled(
                ('state-window-claim', str(pid)),
                f'档案状态 PID={pid} 身份不可确认且映像不可读，凭窗口归属认领')
            return True
        return os.path.basename(exe).lower() in (
            'onmyoji.exe', 'launch.exe')
    current_exe = _desktop_process_image(pid)
    if current_exe:
        return os.path.basename(current_exe).lower() in (
            'onmyoji.exe', 'launch.exe')
    try:
        find_desktop_window_by_pid(pid)
        _desktop_warn_throttled(
            ('legacy-window-claim', str(pid)),
            f'旧格式档案状态 PID={pid} 映像不可读，凭窗口归属认领')
        return True
    except EmulatorNotRunningError:
        return False


def desktop_clear_instance_state(profile) -> None:
    """清除档案状态文件（客户端已关闭/状态失效时）。"""
    path = desktop_instance_state_path(profile)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f'清除桌面实例状态文件失败: {path}: {e}')


def desktop_prepare_profile_if_needed(profile: Path, root: str) -> None:
    """档案未就绪时搭建隔离目录；已就绪（含历史登录态）直接用。

    就绪判据 = 完成标记（全部搭建成功后才落盘）+ 关键文件校验，两者缺一
    即重新搭建补齐。只看目录存在会把中途中断的半成品当就绪——那会悄悄
    退回全局账号库，登录到错误的账号。旧版本档案没有标记时走同一条
    补齐路径：prepare 幂等且不覆盖 Documents/home 内的既有登录态，
    补齐后落标记完成迁移。
    """
    root_path = Path(root)
    if _desktop_profile_marker_ok(profile) and _desktop_profile_key_files_ok(profile, root_path):
        return
    logger.info(f'多开档案未就绪，正在准备隔离目录: {profile}')
    desktop_prepare_profile(profile, root_path)
    logger.info(f'多开档案就绪: {profile}')


@contextmanager
def _desktop_launch_mutex(profile, timeout: float = 180):
    """按档案串行化「查状态 → 启动 → 写状态」全过程的进程间互斥。

    GUI 按钮与 worker 可能并发启动同一档案：没有互斥时两个调用都观察到
    无活动实例并各自拉起客户端，后写的 PID 还覆盖先写的。锁文件放在档案
    内（无档案时用系统临时目录的共享锁文件），用 msvcrt 锁首字节实现
    跨进程/跨句柄互斥；只在最外层入口持锁，内部 helper 不重复获取。
    获取超时 yield False，调用方必须放弃本次启动而不是无锁继续。
    锁文件不删除（删除会让后来者锁到新文件、互斥失效）。
    """
    try:
        import msvcrt
    except ImportError:
        # 非 Windows 无法用 msvcrt；桌面模式本就依赖 Windows API，
        # 到此仅作防御：放行并留痕
        logger.warning('msvcrt 不可用，桌面启动互斥未生效')
        yield True
        return
    if profile is not None:
        lock_path = Path(profile) / 'oas_launch.lock'
    else:
        lock_path = Path(tempfile.gettempdir()) / 'oas_desktop_launch.lock'
    handle = None
    acquired = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, 'a+b')
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    logger.error(f'等待桌面启动互斥锁超时: {lock_path}')
                    break
                time.sleep(0.2)
        yield acquired
    finally:
        if handle is not None:
            if acquired:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            handle.close()


def _desktop_handle_identity(handle) -> dict:
    """从同一进程句柄读取可执行文件路径和创建时间。"""
    identity = {'exe': '', 'created': 0}
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if _win_kernel32().QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)):
            identity['exe'] = buffer.value
    except Exception:
        pass
    try:
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel_time = wintypes.FILETIME()
        user_time = wintypes.FILETIME()
        if _win_kernel32().GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_time),
                ctypes.byref(kernel_time), ctypes.byref(user_time)):
            value = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            if value:
                identity['created'] = value
    except Exception:
        pass
    return identity


def _desktop_terminate_pids(pids, wait: float = 5.0, root=None,
                            identities=None) -> set:
    """强杀指定 PID 集合并有界等待退出；先用目标句柄复核身份。"""
    kernel32 = _win_kernel32()
    remaining = set()
    identities = identities if isinstance(identities, dict) else {}
    for pid in pids:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError, OverflowError):
            continue
        if pid_int <= 0:
            continue

        handle = kernel32.OpenProcess(0x1001, False, pid_int)
        if not handle:
            if desktop_pid_alive(pid_int):
                remaining.add(pid_int)
            continue

        should_terminate = False
        try:
            identity = _desktop_handle_identity(handle)
            if pid_int in identities:
                verdict = _desktop_identity_verdict(
                    identities[pid_int], identity)
                if verdict in ('match', 'partial'):
                    should_terminate = True
                elif verdict == 'unverifiable':
                    exe = identity.get('exe', '')
                    if _desktop_exe_trusted_for_kill(exe, root):
                        should_terminate = True
                    else:
                        remaining.add(pid_int)
            elif _desktop_exe_trusted_for_kill(
                    identity.get('exe', ''), root):
                should_terminate = True
            else:
                logger.warning(
                    f'跳过强杀桌面进程 PID={pid_int}：进程身份不可信')
                if desktop_pid_alive(pid_int):
                    remaining.add(pid_int)

            if should_terminate:
                kernel32.TerminateProcess(handle, 0)
        finally:
            kernel32.CloseHandle(handle)

        if should_terminate:
            deadline = time.monotonic() + wait
            while desktop_pid_alive(pid_int):
                if time.monotonic() >= deadline:
                    remaining.add(pid_int)
                    break
                time.sleep(0.2)
    return remaining


def _desktop_job_api_ready() -> None:
    """给 kernel32 的 Job 相关导出声明指针尺寸的 argtypes/restype。

    ctypes 默认按 32 位 int 收发返回值，x64 上句柄高位会被截断。这几个导出只在
    本模块的多开归属判定里使用，声明不影响文件内其他 kernel32 调用。
    """
    kernel32 = _win_kernel32()
    _ensure_api(
        kernel32.CreateJobObjectW,
        wintypes.HANDLE,
        [wintypes.LPVOID, wintypes.LPWSTR],
    )
    _ensure_api(
        kernel32.AssignProcessToJobObject,
        wintypes.BOOL,
        [wintypes.HANDLE, wintypes.HANDLE],
    )
    _ensure_api(
        kernel32.QueryInformationJobObject,
        wintypes.BOOL,
        [
            wintypes.HANDLE,
            wintypes.INT,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.PDWORD,
        ],
    )


def _desktop_job_member_pids(job):
    """查询 Job 当前成员进程 PID 集合。

    返回 set 表示查询成功（空集 = Job 确无成员，调用方应严格匹配）；
    返回 None 表示查询失败（调用方才可退回宽松匹配并留痕）。把失败与
    空集混为一谈会让「查不到」被当成「没有成员」而放宽归属判定。
    成员数超过初始容量时按实际计数扩容重试一次。
    """
    kernel32 = _win_kernel32()
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    capacity = 2048
    for _ in range(2):
        buffer = ctypes.create_string_buffer(8 + capacity * pointer_size)
        returned = wintypes.DWORD()
        if not kernel32.QueryInformationJobObject(
                wintypes.HANDLE(job), _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                buffer, len(buffer), ctypes.byref(returned)):
            return None
        count = int.from_bytes(buffer.raw[4:8], 'little')
        if count <= capacity:
            pids = set()
            for index in range(count):
                offset = 8 + index * pointer_size
                pids.add(int.from_bytes(buffer.raw[offset:offset + pointer_size], 'little'))
            return pids
        capacity = count
    return None


def _desktop_attach_job(pid) -> int:
    """把本轮 Popen 的启动器进程挂进新建的匿名 Job，返回 Job 句柄；失败返回 0。

    多开时各实例同标题同 exe，并发启动会把别人刚出现的窗口当成自己的绑走；
    窗口进程由启动器派生、自动加入同一 Job，成员名单即「本轮拉起的全部进程」。
    刻意不设 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE：OAS 退出不影响客户端继续运行，
    句柄关闭也不会杀成员。
    """
    kernel32 = _win_kernel32()
    try:
        _desktop_job_api_ready()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            logger.warning('CreateJobObjectW 失败，多开窗口归属退回宽松匹配')
            return 0
        # PROCESS_SET_QUOTA(0x0100) | PROCESS_TERMINATE(0x0001)
        handle = kernel32.OpenProcess(0x0101, False, int(pid))
        if not handle:
            kernel32.CloseHandle(job)
            logger.warning(f'OpenProcess 失败（PID={pid}），多开窗口归属退回宽松匹配')
            return 0
        try:
            if not kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle)):
                kernel32.CloseHandle(job)
                logger.warning('AssignProcessToJobObject 失败，多开窗口归属退回宽松匹配')
                return 0
        finally:
            kernel32.CloseHandle(handle)
        return int(job)
    except Exception as e:
        logger.warning(f'Job 归属初始化异常，退回宽松匹配: {e}')
        return 0


def desktop_pid_alive(pid) -> bool:
    """进程是否还活着。无法判定时按「还活着」返回，宁可多等一轮也不误报已关闭。

    不能只看 OpenProcess 是否成功：进程已退出但仍有内核对象引用时 OpenProcess
    照样返回句柄，必须再用 GetExitCodeProcess 看退出码是否还是 STILL_ACTIVE(259)。
    窗口枚举不能替代这里——强杀被拒时窗口可能已销毁而进程还在，只验窗口会误判。
    """
    try:
        pid_int = int(str(pid))
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    kernel32 = _win_kernel32()
    # PROCESS_QUERY_LIMITED_INFORMATION(0x1000)，比 QUERY_INFORMATION 权限要求更低
    handle = kernel32.OpenProcess(0x1000, False, pid_int)
    if not handle:
        # 区分「进程不存在」与「无法查询」：ERROR_INVALID_PARAMETER(87) 才是
        # 确定不存在；权限不足(5)等其余错误按约定保守判活着——误报已退出会
        # 清掉档案状态并重复拉起实例，代价比多等一轮大得多
        error = _win_get_last_error()
        if error == 87:
            return False
        _desktop_warn_throttled(
            ('open-process', pid_int, error),
            f'OpenProcess 失败（PID={pid_int}, error={error}），按进程存活处理')
        return True
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def desktop_game_exe(root) -> str:
    """返回游戏可执行文件路径；找不到返回空串。

    顺序即优先级：必须优先游戏本体 bin/onmyoji.exe。
    Launch.exe 是登录器，它会再拉起 bin/onmyoji.exe，
    导致双开且 OAS 绑定到登录器 PID 上找不到游戏窗口。
    """
    root = Path(root)
    for name in ('bin/onmyoji.exe', 'Launch.exe'):
        exe = root / name
        if exe.is_file():
            return str(exe)
    return ''


def _desktop_state_identity_verdict(state) -> str:
    """判定状态文件记录的 PID 当前是否仍是原进程。"""
    if not isinstance(state, dict):
        return 'unverifiable'
    pid = state.get('pid')
    if not pid:
        return 'unverifiable'
    if _desktop_state_is_new_format(state):
        return _desktop_identity_verdict(
            {'exe': state.get('exe'), 'created': state.get('created')},
            _desktop_process_identity(pid))
    exe = _desktop_process_image(pid)
    if (isinstance(exe, str) and exe
            and os.path.basename(exe).lower() not in (
                'onmyoji.exe', 'launch.exe')):
        return 'mismatch'
    return 'unverifiable'


def _desktop_clear_launch_pending(profile) -> None:
    if profile is None:
        return
    path = Path(profile) / 'oas_launch_pending.json'
    try:
        path.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f'删除桌面启动登记失败: {path}: {e}')


def _desktop_warn_weak_ambiguous(ambiguous_pids, context):
    """弱候选（不能证明归属）只告警、不登记待清理，统一三处重复日志。"""
    ambiguous_alive = sorted(
        p for p in ambiguous_pids if desktop_pid_alive(p))
    if ambiguous_alive:
        logger.warning(f'{context}: {ambiguous_alive}')


def desktop_spawn_client(exe: str, root: str, profile=None, timeout: int = 90,
                         attempt: int = 1, on_bound=None):
    """启动客户端并等其窗口就绪；返回 (bound_pid, spawned_pids, spawned_identities)，Popen 失败返回 None。

    profile 非空时按档案隔离启动：cwd=档案目录（游戏数据 <cwd>\Documents 独立），
    env 的 USERPROFILE 指向档案内假主目录（SDK 账号库 Netease\\Mpay 独立）。
    on_bound(pid, hwnd) 在窗口就绪时回调，供调用方绑定自己的实例状态。

    多开窗口归属靠匿名 Job（见 _desktop_attach_job）：没有它，并发启动的实例会把
    别人刚出现的窗口绑走——实测 4/4 复现。Job 不可用时退回旧宽松匹配（新出现 +
    exe 归属），单开场景不受影响。
    """
    before_pids = {w['pid'] for w in list_desktop_windows()}
    logger.info(f'启动桌面客户端（第 {attempt} 轮）: {exe}')
    spawned = set()
    spawned_identities = {}
    observed = {}
    keep_pending = False
    cwd = str(profile) if profile is not None else root
    env = desktop_profile_env(Path(profile)) if profile is not None else None
    if profile is not None:
        logger.info(f'多开档案隔离启动: cwd={cwd}, USERPROFILE={env["USERPROFILE"]}')
    pending_path = Path(profile) / 'oas_launch_pending.json' \
        if profile is not None else None
    job = None
    try:
        proc = subprocess.Popen([exe], cwd=cwd, env=env,
                                creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
        spawned.add(proc.pid)
        identity = _desktop_process_identity(proc.pid)
        if identity:
            spawned_identities[proc.pid] = _desktop_merge_identity(
                spawned_identities.get(proc.pid), identity)
        launcher_created = _desktop_process_creation_time(proc.pid)
        if pending_path is not None:
            try:
                pending_path.parent.mkdir(parents=True, exist_ok=True)
                pending_temporary = pending_path.with_name(
                    pending_path.name + '.tmp')
                pending_temporary.write_text(json.dumps({
                    'launcher_pid': proc.pid,
                    'exe': _desktop_process_image(proc.pid) or exe,
                    'created': launcher_created,
                }, ensure_ascii=False), encoding='utf-8')
                os.replace(pending_temporary, pending_path)
            except Exception as e:
                logger.error(f'写入桌面启动登记失败，终止本轮进程: {pending_path}: {e}')
                _desktop_terminate_pids(
                    spawned, root=root, identities=spawned_identities)
                return 0, spawned, spawned_identities
    except Exception as e:
        logger.error(f'启动桌面客户端失败: {e}')
        return None

    job = _desktop_attach_job(proc.pid)
    exe_cache = {}

    def under_root(pid):
        exe = exe_cache.get(pid)
        if exe is None:
            exe = _desktop_process_image(pid)
            if exe:
                exe_cache[pid] = exe
        return _desktop_exe_under_root(exe, root)

    job_query_warned = False
    job_strict_started = None
    job_fallback_warned = False
    last_candidate_pids = set()
    last_weak_ambiguous_pids = set()
    ambiguous_pids = set()
    loose_ambiguous_warned = False
    try:
        deadline = time.monotonic() + timeout
        stable_hwnd = 0
        stable_count = 0
        while time.monotonic() < deadline:
            process_table = _desktop_process_table_snapshot()
            _desktop_refresh_observed(observed, process_table)
            job_pids = _desktop_job_member_pids(job) if job else None
            if job and job_pids is None and not job_query_warned:
                logger.warning('Job 成员查询失败，多开窗口归属退回宽松匹配（可能误认领）')
                job_query_warned = True
            if job and job_pids is not None:
                if job_strict_started is None:
                    job_strict_started = time.monotonic()
                elif (time.monotonic() - job_strict_started >= 30
                      and not job_fallback_warned):
                    logger.warning('Job 严格匹配 30 秒内未找到候选窗口，退回宽松匹配')
                    job_fallback_warned = True
            strict_job_match = (job_pids is not None
                                and not job_fallback_warned)
            if job_pids:
                new_pids = set(job_pids) - spawned
                spawned.update(job_pids)
                for pid in new_pids:
                    identity = _desktop_process_identity(pid)
                    if identity:
                        spawned_identities[pid] = _desktop_merge_identity(
                            spawned_identities.get(pid), identity)

            windows = list_desktop_windows()
            if strict_job_match:
                candidates = [w for w in windows
                              if under_root(w['pid'])
                              and w['pid'] in job_pids]
            else:
                foreign = _desktop_foreign_owned_pids(profile)
                pending_identities = \
                    _desktop_foreign_pending_launcher_identities(profile)
                pending = (None if pending_identities is None
                           else set(pending_identities))
                if foreign is None or pending is None:
                    candidates = []
                else:
                    loose = [w for w in windows
                             if under_root(w['pid'])
                             and w['pid'] not in before_pids
                             and w['pid'] not in foreign
                             and w['pid'] not in pending
                             and not _desktop_pid_descends_from(
                                 w['pid'], pending,
                                 ancestor_created=pending_identities,
                                 unknown_result=True)]
                    spawned_created = {
                        p: ident.get('created', 0)
                        for p, ident in spawned_identities.items()
                        if isinstance(ident, dict)
                    }
                    strong = {
                        w['pid'] for w in loose
                        if w['pid'] == proc.pid
                        or w['pid'] in spawned
                        or _desktop_pid_descends_from(
                            w['pid'], spawned,
                            ancestor_created=spawned_created,
                            recorded=observed,
                            exclude=foreign | pending,
                            unknown_result=False)
                    }
                    if strong:
                        candidates = [w for w in loose if w['pid'] in strong]
                    else:
                        weak = {
                            w['pid'] for w in loose
                            if _desktop_pid_created_after(w['pid'], launcher_created)
                        }
                        if weak:
                            candidates = []
                            ambiguous_pids.update(weak)
                            last_weak_ambiguous_pids = set(weak)
                            if not loose_ambiguous_warned:
                                logger.warning(
                                    f'宽松窗口归属仅有弱候选，拒绝认领: {sorted(weak)}')
                                loose_ambiguous_warned = True
                        else:
                            candidates = []

            if candidates:
                last_candidate_pids = {w['pid'] for w in candidates}
                ambiguous_pids -= last_candidate_pids
                last_weak_ambiguous_pids = set()
                candidate = candidates[0]
                if candidate['hwnd'] == stable_hwnd:
                    stable_count += 1
                else:
                    stable_hwnd = candidate['hwnd']
                    stable_count = 1
                if stable_count >= 2:
                    spawned.add(candidate['pid'])
                    identity = _desktop_process_identity(candidate['pid'])
                    if identity:
                        spawned_identities[candidate['pid']] = _desktop_merge_identity(
                            spawned_identities.get(candidate['pid']), identity)
                    hwnd = _desktop_best_window(candidate['pid'], candidate['hwnd'])
                    if on_bound is not None:
                        on_bound(candidate['pid'], hwnd)
                    final_job_pids = _desktop_job_member_pids(job) if job else None
                    if final_job_pids:
                        new_pids = set(final_job_pids) - spawned
                        spawned.update(final_job_pids)
                        for pid in new_pids:
                            identity = _desktop_process_identity(pid)
                            if identity:
                                spawned_identities[pid] = _desktop_merge_identity(
                                    spawned_identities.get(pid), identity)
                    keep_pending = True
                    logger.info(f'桌面客户端已启动并就绪 PID={candidate["pid"]}')
                    return candidate['pid'], spawned, spawned_identities
            time.sleep(1)

        final_job_pids = _desktop_job_member_pids(job) if job else None
        if final_job_pids:
            spawned.update(final_job_pids)
        logger.warning(f'桌面客户端进程已启动，但 {timeout} 秒内未识别到游戏窗口，清理本轮进程')
        foreign = _desktop_foreign_owned_pids(profile)
        pending_identities = \
            _desktop_foreign_pending_launcher_identities(profile)
        pending = (None if pending_identities is None
                   else set(pending_identities))
        remaining = _desktop_terminate_pids(
            spawned, root=root, identities=spawned_identities)
        if foreign is None or pending is None:
            extra = set()
            pending_orphans = {
                p for p in last_candidate_pids
                if desktop_pid_alive(p)
            }
            _desktop_warn_weak_ambiguous(
                ambiguous_pids, '弱候选不登记待清理')
        else:
            extra = {
                p for p in last_candidate_pids
                if p not in spawned and desktop_pid_alive(p)
                and p not in foreign
                and not _desktop_pid_descends_from(
                    p, pending, ancestor_created=pending_identities,
                    unknown_result=True)
            }
            if extra:
                extra_identities = {
                    p: _desktop_process_identity(p) for p in extra
                }
                remaining.update(_desktop_terminate_pids(
                    extra, root=root, identities=extra_identities))
            pending_orphans = set()
            _desktop_warn_weak_ambiguous(
                ambiguous_pids, '弱候选不登记待清理')
        pending_records = _desktop_pending_cleanup_records(profile)
        if pending_records is None:
            logger.error('无法读取待清理进程登记，启动超时进程未能持久化')
        else:
            for pid in pending_orphans | remaining:
                identity = _desktop_process_identity(pid)
                pending_records[pid] = _desktop_merge_identity(
                    pending_records.get(pid), identity)
            if not _desktop_write_pending_cleanup(profile, pending_records):
                logger.error('写入启动超时待清理进程登记失败')
        if remaining or pending_orphans:
            logger.error('启动超时进程身份无法立即确认，已登记待核验清理')
        return 0, spawned, spawned_identities
    except Exception:
        final_job_pids = _desktop_job_member_pids(job) if job else None
        if final_job_pids:
            new_pids = set(final_job_pids) - spawned
            spawned.update(final_job_pids)
            for pid in new_pids:
                identity = _desktop_process_identity(pid)
                if identity:
                    spawned_identities[pid] = _desktop_merge_identity(
                        spawned_identities.get(pid), identity)
        remaining = _desktop_terminate_pids(
            spawned, root=root, identities=spawned_identities)
        pending_records = _desktop_pending_cleanup_records(profile)
        _desktop_warn_weak_ambiguous(
            ambiguous_pids, '异常清理时弱候选不登记待清理')
        if pending_records is not None:
            for pid in remaining:
                identity = _desktop_process_identity(pid)
                pending_records[pid] = _desktop_merge_identity(
                    pending_records.get(pid), identity)
            if not _desktop_write_pending_cleanup(profile, pending_records):
                logger.error('异常清理后写入待清理进程登记失败')
        else:
            logger.error('异常清理后无法读取待清理进程登记')
        raise
    finally:
        if pending_path is not None and not keep_pending:
            try:
                pending_path.unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f'删除桌面启动登记失败: {pending_path}: {e}')
        if job:
            _win_kernel32().CloseHandle(wintypes.HANDLE(job))


def desktop_launch_instance(config) -> bool:
    """「启动实例」按钮的落地动作：按 config.script.desktop 参数拉起一个客户端实例。

    在 GUI/主进程里执行（script_set_arg 的副作用），不依赖 worker 的 Device 实例：
    启动、Job 归属、档案状态文件都是模块级能力，worker 下次需要窗口时按状态文件
    认领。已在运行（状态文件里的 PID 还活着）则跳过，避免多开出一个。
    """
    desktop = getattr(config.script, 'desktop', None)
    if desktop is None or not desktop.enable:
        logger.error('未启用桌面客户端模式（script.desktop.enable），已忽略启动请求')
        return False
    root = desktop_install_root(desktop.game_path)
    if not root:
        logger.error('未找到阴阳师桌面客户端安装目录，'
                     '请在 设置-Script-桌面客户端 中填写 游戏安装目录')
        return False
    exe = desktop_game_exe(root)
    if not exe:
        logger.error(f'未找到游戏程序（bin\\onmyoji.exe 或 Launch.exe）：{root}')
        return False
    profile = desktop_profile_path(desktop.profile_dir)
    # 查状态→判存活→启动→写状态全程持档案互斥锁，与 worker 的启动路径
    # 串行化，避免双击/GUI 与 worker 并发各拉起一个实例
    with _desktop_launch_mutex(profile) as acquired:
        if not acquired:
            logger.error('等待桌面启动互斥锁超时，放弃本次启动')
            return False
        if profile is not None:
            try:
                desktop_prepare_profile_if_needed(profile, root)
            except Exception as e:
                logger.error(f'准备多开档案失败，拒绝启动（避免登录到错误账号）: {e}')
                return False
        state = desktop_read_instance_state(profile)
        if state is None:
            logger.error('无法读取桌面实例状态，拒绝启动')
            return False
        state_pid = state.get('pid')
        if state_pid and desktop_pid_alive(state_pid):
            identity_ok = _desktop_state_identity_matches(state)
            if identity_ok and profile is not None:
                try:
                    parsed_state_pid = int(str(state_pid))
                except (TypeError, ValueError, OverflowError):
                    parsed_state_pid = None
                foreign = _desktop_foreign_owned_pids(profile)
                if foreign is None:
                    logger.error(
                        f'档案状态 PID={state_pid} 归属不可确认，拒绝启动')
                    return False
                if parsed_state_pid in foreign:
                    verdict = _desktop_state_identity_verdict(state)
                    if verdict != 'mismatch':
                        logger.warning(
                            f'档案状态 PID={state_pid} 属于兄弟档案，拒绝启动')
                        return False
                    identity_ok = False
                    logger.warning(
                        f'档案状态 PID={state_pid} 记录已不属于本档案'
                        f'（身份不匹配），继续启动新实例')
            if identity_ok:
                logger.info(f'客户端实例已在运行（PID={state_pid}），跳过启动')
                return True
            verdict = _desktop_state_identity_verdict(state)
            if verdict == 'unverifiable':
                logger.error(
                    f'档案状态 PID={state_pid} 身份不可确认，拒绝重复启动')
                return False
            logger.warning(
                f'档案状态 PID={state_pid} 身份校验不通过，保留状态等待合并清理')
        if profile is None:
            existing = [
                w for w in list_desktop_windows()
                if _desktop_pid_under_root(w['pid'], root)
            ]
            if existing:
                logger.info('已有客户端窗口运行，跳过重复启动')
                return True
        # 按钮路径不经过 Device.desktop_bind_pid，窗口标题改名在这里补上：
        # 绑定瞬间（on_bound）就改，与 Device 流程同一时机
        result = desktop_spawn_client(
            exe, root, profile,
            on_bound=lambda pid, hwnd: desktop_rename_window(hwnd, config))
        if result is None:
            return False
        bound_pid, spawned, spawned_identities = result
        if not bound_pid:
            logger.error('客户端已启动但未识别到游戏窗口')
            return False
        try:
            remaining = _desktop_cleanup_recorded_leftovers(
                state,
                exclude_pids=set(spawned) | {bound_pid},
                profile=profile,
                root=root)
        except Exception as e:
            logger.warning(f'清理旧实例残留失败，保留其状态记录: {e}')
            excluded = set(spawned) | {bound_pid}
            remaining = {
                pid: identity for pid, identity
                in _desktop_state_spawned_records(state).items()
                if pid not in excluded
            }
        merged = set(spawned) | set(remaining)
        identities = {
            p: _desktop_merge_identity(
                spawned_identities.get(p), _desktop_process_identity(p))
            for p in spawned
        }
        for p, identity in remaining.items():
            identities[p] = _desktop_merge_identity(identities.get(p), identity)
        _desktop_write_state_and_clear_pending(
            profile, bound_pid, '按钮启动绑定', spawned=merged,
            spawned_identities=identities)
        logger.info(f'已按按钮请求启动客户端实例 PID={bound_pid}')
        return True


def find_desktop_window_by_pid(pid, titles=None) -> int:
    """按 PID 查找桌面客户端窗口，返回窗口句柄；未找到抛 EmulatorNotRunningError。

    「找不到窗口」记 warning 而非 error：本方法的调用方多为探测存在性
    （desktop_window_exists 判断是否需要重拉、_desktop_wait_closed 确认已关闭），
    找不到是正常答案。真正的故障由上层在拿到 EmulatorNotRunningError 后判定，
    这样真故障不会被淹没在每轮任务收尾都出现的噪音里。

    同一 PID 下可能同时存在多个标题命中的顶层窗口（客户端多开共用同一标题；
    新版 MuMu 内核客户端启动期还带着启动器残留窗口），取客户区最大者即可。

    这里刻意**不设客户区面积下限**：窗口被最小化时客户区是 0x0，但客户端仍在
    运行，还原交给 desktop_window_restore_if_minimized。用面积下限去宣布「未运行」
    会把这个正常挂着的客户端判成掉线 → 触发误重拉（真机实测的循环就是这么起来的），
    而 BitBlt 截图前本来就会先把窗口还原。

    titles 为 None 时用 DESKTOP_WINDOW_TITLES；配置了自定义窗口标题
    （script.desktop.window_title）时必须传 desktop_window_titles(config)，
    否则改名后的实例会被当成「窗口不存在」。
    """
    try:
        pid_int = int(str(pid))
    except (TypeError, ValueError):
        logger.error(f'Invalid desktop PID: {pid}')
        raise EmulatorNotRunningError(f'Invalid desktop client PID: {pid}')

    wanted = tuple(titles) if titles else DESKTOP_WINDOW_TITLES

    def enum_cb(hwnd, param):
        param.append(hwnd)
        return True

    windows = []
    EnumWindows(enum_cb, windows)
    matches = []
    for hwnd in windows:
        # 枚举与取标题/PID 之间窗口可能被销毁重建，逐窗口容错跳过失效句柄，
        # 不能让一个刚关闭的窗口的 Win32 异常中断整个绑定流程
        try:
            if GetWindowText(hwnd) not in wanted:
                continue
            _, win_pid = GetWindowThreadProcessId(hwnd)
        except Exception:
            continue
        if win_pid == pid_int:
            matches.append(hwnd)
    # 同 PID 的多个候选里取客户区最大者：正常渲染窗口面积最大，启动器残留/
    # 最小化窗口（客户区 0x0）会排在后面。读不到客户区的（枚举与取值之间被销毁）
    # 直接跳过，全部读不到才算未找到
    best, best_area = 0, -1
    for hwnd in matches:
        try:
            cl, ct, cr, cb = GetClientRect(hwnd)
            area = (cr - cl) * (cb - ct)
        except Exception:
            continue
        if area > best_area:
            best, best_area = hwnd, area
    if best:
        return best
    logger.warning(f'Desktop client window not found, PID={pid}')
    raise EmulatorNotRunningError(f'Desktop client window not found, PID={pid}')


def _desktop_best_window(pid, fallback: int = 0, titles=None) -> int:
    """取指定 PID 下客户区最大的候选窗口；查不到时回退 fallback。

    用于自动启动完成时的句柄确定：同一 PID 可能既带启动器残留窗口又带真渲染窗口，
    取客户区最大者才不会把截图绑到残壳上。titles 语义同 find_desktop_window_by_pid。
    """
    try:
        return find_desktop_window_by_pid(pid, titles)
    except EmulatorNotRunningError:
        return fallback


class DesktopWindow:
    def desktop_pid(self):
        """返回当前桌面客户端 PID（int）；取不到返回 None。

        只用实例 root_handle：PID 每次重启都会变、不写配置，本会话的 PID 判断
        必须以实例状态为准。为空的唯一场景是还没绑定过（尚未启动/认领）。
        """
        pid = getattr(self, 'root_handle', None)
        try:
            return int(str(pid))
        except (TypeError, ValueError):
            return None

    def find_desktop_login_popup(self) -> int:
        """按 PID + 类名查找 MPay 账号登录弹窗，返回句柄；没有则返回 0。

        弹窗与游戏主窗口同 PID 但是独立顶层窗口（owner 为主窗口，非子窗口），
        没有子控件可枚举，只能按窗口类名定位。
        按 PID 过滤保证多开时各实例只处理自己客户端的弹窗。

        主窗口 BitBlt 是否包含这个 owner 窗口受桌面合成状态影响，同一个弹窗可能在
        不同错误截图中出现或消失，所以登录状态不能依赖截图判断。
        改按「HWND 是否仍存活」判断而不再过滤 IsWindowVisible：真机验证过已登录的
        客户端全系统枚举不到任何 MPAY_LOGIN 顶层窗口，说明客户端确认弹窗后是销毁它、
        而非隐藏。因此 HWND 存活即代表尚未登录。
        """
        pid_int = self.desktop_pid()
        if pid_int is None:
            return 0

        def enum_cb(hwnd, param):
            param.append(hwnd)
            return True

        windows = []
        EnumWindows(enum_cb, windows)
        for hwnd in windows:
            try:
                if GetClassName(hwnd) != DESKTOP_LOGIN_POPUP_CLASS:
                    continue
                if GetWindowThreadProcessId(hwnd)[1] == pid_int:
                    return hwnd
            except Exception:
                # 窗口在枚举与取属性之间被关闭，跳过即可
                continue
        return 0

    def desktop_confirm_login_popup(self, wait: float = 15.0) -> bool:
        """向 MPay 登录弹窗发送回车，并确认对应 HWND 已真实消失。

        弹窗是 DirectUI 独立顶层窗口，"进入游戏"只是绘制出来的像素、没有真实控件，
        实测后台鼠标消息（WM_MOUSEMOVE/LBUTTONDOWN/LBUTTONUP，Post 与 Send 都试过）
        完全无响应；同步与异步回车在无前台焦点时均可触发默认按钮。因此这里只发回车，
        并在 wait 秒内轮询确认弹窗 HWND 真的消失。

        返回 True 表示弹窗确实已关闭；False 表示没有弹窗，或超时后弹窗仍然存活。
        """
        if not self.find_desktop_login_popup():
            return False
        logger.info('Desktop MPay login popup found, press Enter to enter game')
        # 客户端在首次登录流程中会自行重设一次标题（绑定时的改名因此被覆盖），
        # 检测到弹窗时补改一次；标题已正确时仅是字符串比较
        desktop_rename_window(self.root_handle_num, self.config)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            hwnd = self.find_desktop_login_popup()
            if not hwnd:
                logger.info('Desktop MPay login popup confirmed closed')
                return True
            self._desktop_send_enter(hwnd)
            time.sleep(1)
        logger.warning(f'Desktop MPay login popup still present after {wait}s, Enter had no effect')
        return False

    def desktop_window_is_own_launch(self) -> bool:
        """当前窗口是不是本轮由 launch_desktop_client() 拉起的实例（用来避免刚启动就强杀重拉）。"""
        pid = self.desktop_pid()
        spawned = getattr(self, '_desktop_spawned_pids', None)
        if not spawned or pid is None:
            return False
        try:
            return int(str(pid)) in spawned
        except (TypeError, ValueError):
            return False

    def desktop_window_exists(self) -> bool:
        """桌面模式：目标 PID 对应窗口仍存在即视为客户端运行中。

        只判「标题命中的顶层窗口在不在」，不看客户区尺寸——窗口被最小化或被遮挡时
        客户端仍在运行，截图方法会先把窗口还原回来再取帧。

        只用实例 root_handle：PID 不写配置，本会话的窗口存在性判断必须以实例状态
        为准。root_handle 为空说明还没绑定过（未启动/未认领），按未运行处理。
        """
        pid = getattr(self, 'root_handle', None)
        if not pid:
            return False
        try:
            find_desktop_window_by_pid(pid, self._desktop_titles())
            return True
        except EmulatorNotRunningError:
            return False

    def _desktop_wait_window_ready(self, pid, wait: float = DESKTOP_WINDOW_READY_WAIT) -> bool:
        """在 wait 秒内等待指定 PID 的客户端窗口出现；超时返回 False。

        用于「进程还活着、窗口暂时不可见」的空窗期。这段时间只能等，不能重新启动
        客户端：真正在跑的那个实例会变成多开或被顶掉，从此再也绑不回原来那个。
        """
        deadline = time.monotonic() + wait
        while True:
            try:
                find_desktop_window_by_pid(pid, self._desktop_titles())
                return True
            except EmulatorNotRunningError:
                pass
            if time.monotonic() >= deadline:
                logger.error(f'Desktop client process alive but window not ready in {wait}s, PID={pid}')
                return False
            time.sleep(DESKTOP_WINDOW_READY_POLL_INTERVAL)

    def desktop_client_offset(self) -> tuple:
        """返回客户区在窗口 DC 内的偏移 (x, y)，用于 BitBlt 扣除标题栏/边框。"""
        with dpi_awareness():
            window_rect = GetWindowRect(self.screenshot_handle_num)
            client_origin = ClientToScreen(self.screenshot_handle_num, (0, 0))
            return client_origin[0] - window_rect[0], client_origin[1] - window_rect[1]

    def desktop_client_size(self) -> tuple:
        """返回桌面客户端窗口客户区的物理像素尺寸 (width, height)。"""
        with dpi_awareness():
            rect = GetClientRect(self.screenshot_handle_num)
            return rect[2] - rect[0], rect[3] - rect[1]

    def desktop_client_size_virtual(self) -> tuple:
        """返回客户区在 DPI 虚拟化空间下的尺寸 (width, height)。

        OAS 进程未声明 DPI 感知，PostMessage 的 lParam 会被系统按该空间解释，
        因此后台输入的坐标必须换算到这里，而不是截图所用的物理空间。
        """
        rect = GetClientRect(self.screenshot_handle_num)
        return rect[2] - rect[0], rect[3] - rect[1]

    def _desktop_client_size(self, hwnd):
        """读窗口客户区物理尺寸，句柄已失效返回 None。

        客户端从登录界面切到游戏主窗口时会销毁重建渲染窗口，因此调整窗口期间的任何
        一次 Win32 调用都可能撞上失效句柄。GetClientRect 对废句柄抛
        (1400, '无效的窗口句柄')，不接住会直接崩掉整个脚本进程。
        """
        if not IsWindow(hwnd):
            return None
        try:
            rect = GetClientRect(hwnd)
        except Exception as e:
            logger.warning(f'GetClientRect failed (hwnd={hwnd}): {e}')
            return None
        return rect[2] - rect[0], rect[3] - rect[1]

    def _desktop_clear_handle_cache(self) -> None:
        """失效截图相关 cached_property，使其按当前 root_handle_num 重新求值。

        桌面模式下 screenshot_handle_num 直接返回 root_handle_num，但它是
        cached_property：客户端重开后 root_handle_num 已换成新 hwnd，缓存仍指向
        旧句柄，截图时 GetClientRect 会拿废句柄抛 (1400)。
        """
        for prop in ('screenshot_handle_num', 'screenshot_size'):
            if prop in self.__dict__:
                del_cached_property(self, prop)

    def _desktop_rebind_window(self) -> bool:
        """按 PID 重新查找客户端窗口并绑定新 hwnd，返回是否绑定成功。

        用于两类句柄刷新：窗口重建（登录界面切游戏主窗口）后更换句柄，以及同一 PID
        下换到客户区更大的那个候选窗口。进程还活着，不需要重拉客户端。
        """
        verdict = self._desktop_bound_identity_verdict(self.root_handle)
        if verdict == 'mismatch':
            logger.warning(f'拒绝重新绑定桌面窗口 PID={self.root_handle}：身份不匹配')
            return False
        if verdict == 'unverifiable':
            exe = _desktop_process_image(self.root_handle)
            root = self.desktop_resolve_install_root()
            foreign = _desktop_foreign_owned_pids(self.desktop_profile_dir())
            try:
                pid_int = int(str(self.root_handle))
            except (TypeError, ValueError, OverflowError):
                pid_int = None
            trusted = (
                _desktop_exe_trusted_for_kill(exe, root)
                and foreign is not None
                and pid_int is not None
                and pid_int not in foreign)
            if not trusted:
                logger.warning(
                    f'拒绝重新绑定桌面窗口 PID={self.root_handle}：身份不可确认')
                return False
        try:
            hwnd = find_desktop_window_by_pid(self.root_handle, self._desktop_titles())
        except EmulatorNotRunningError:
            return False
        if hwnd != self.root_handle_num:
            logger.info(f'Desktop window handle changed, rebind hwnd {self.root_handle_num} -> {hwnd}')
            self.root_handle_num = hwnd
            self._desktop_clear_handle_cache()
        return True


    def desktop_window_set_size(self, width: int = 1280, height: int = 720) -> bool:
        """桌面模式：检测窗口客户区尺寸，非目标大小时用 SetWindowPos 调整到 width×height。

        窗口位置保持不变；返回是否执行了调整。全过程在 DPI 感知上下文内完成，
        GetClientRect/SetWindowPos 处理的都是物理像素，因此目标尺寸无需按缩放比换算，
        调整后客户区物理尺寸恰为 width×height，游戏画面与资产 1:1 对应。

        客户端确认登录弹窗后会销毁登录界面、重建游戏主窗口，调整过程中旧 hwnd 随时可能
        失效。此时不抛异常也不重拉客户端（进程还活着），而是按 PID 重新绑定重建后的
        窗口再试，最多 DESKTOP_RESIZE_ATTEMPTS 轮。
        """
        if not getattr(self, 'is_desktop_window', False):
            return False
        if not (isinstance(width, int) and isinstance(height, int)
                and 1 <= width <= 16384 and 1 <= height <= 16384):
            logger.error(f'Desktop window target size invalid: {width}x{height}')
            return False
        for attempt in range(1, DESKTOP_RESIZE_ATTEMPTS + 1):
            result = self._desktop_try_set_size(width, height)
            if result is not None:
                return result
            if attempt >= DESKTOP_RESIZE_ATTEMPTS:
                break
            logger.info(f'Desktop window invalid, rebind and retry resize '
                        f'({attempt}/{DESKTOP_RESIZE_ATTEMPTS})')
            time.sleep(DESKTOP_RESIZE_RETRY_INTERVAL)
            self._desktop_rebind_window()
        logger.warning(f'Desktop window resize gave up after {DESKTOP_RESIZE_ATTEMPTS} attempts, '
                       f'window kept invalid')
        return False

    def _desktop_try_set_size(self, width: int, height: int):
        """单轮尝试调整窗口尺寸。

        返回 True/False 表示本轮已得出结论（是否执行了调整）；返回 None 表示句柄失效，
        需由调用方重新绑定窗口后再试。三态的意义在于把「尺寸本来就对」（False）和
        「窗口正在重建」（None）区分开，否则前者会白等重试。
        """
        if not (1 <= width <= 16384 and 1 <= height <= 16384):
            logger.error(f'Desktop window target size invalid: {width}x{height}')
            return False
        hwnd = self.root_handle_num
        if not hwnd or not IsWindow(hwnd):
            logger.warning(f'Desktop window handle invalid (hwnd={hwnd})')
            return None
        with dpi_awareness():
            size = self._desktop_client_size(hwnd)
            if size is None:
                logger.warning(f'Desktop window vanished before resize (hwnd={hwnd})')
                return None
            client_w, client_h = size
            logger.info(f'Desktop client size: {client_w}x{client_h} (physical), target {width}x{height}')
            # 多开摆位与尺寸校准解耦：客户端启动后会自行把窗口挪回屏幕中央，
            # 摆位只挂在「尺寸不对」的分支上会被尺寸已正确的窗口整份跳过
            self._desktop_assert_window_pos(hwnd)
            if client_w == width and client_h == height:
                logger.info('Desktop client size already matches target')
                return False
            # 用 AdjustWindowRectEx 精确计算含标题栏/边框的窗口总尺寸。
            # 样式读取同样可能撞上窗口重建：GetWindowLong 对失效句柄可能抛
            # 异常也可能返回 0，异常与 IsWindow 复查双保险，失效即返回 None
            # 交调用方重新绑定后再试
            try:
                style = GetWindowLong(hwnd, GWL_STYLE)
                ex_style = GetWindowLong(hwnd, GWL_EXSTYLE)
            except Exception as e:
                logger.warning(f'GetWindowLong failed (hwnd={hwnd}): {e}')
                return None
            if not IsWindow(hwnd):
                logger.warning(f'Desktop window vanished while reading style (hwnd={hwnd})')
                return None
            total_w, total_h = _window_total_size(width, height, style, ex_style)
            logger.info(f'Resize desktop window to {total_w}x{total_h} to get client {width}x{height}')
            try:
                SetWindowPos(hwnd, HWND_TOP, 0, 0, total_w, total_h, SWP_NOMOVE | SWP_SHOWWINDOW)
            except Exception as e:
                # 拒绝访问通常是目标窗口权限更高（游戏以管理员运行）或客户端锁定窗口大小
                logger.error(f'SetWindowPos failed: {e}. '
                             f'请以管理员身份运行 OAS，或手动把游戏窗口设为 1280x720')
                return False
            # 校准：SetWindowPos 后的实际客户区可能与目标差几像素，按差值持续修正。
            # SetWindowPos 本身可能正好撞上客户端重建窗口，因此每轮都要重新确认句柄有效。
            # 连续多轮尺寸不变说明校准已停滞（客户端锁定尺寸等），提前结束走最终复查
            previous_size = None
            stalled = 0
            for _ in range(5):
                size = self._desktop_client_size(hwnd)
                if size is None:
                    logger.warning(f'Desktop window vanished during resize (hwnd={hwnd}), '
                                   f'client is rebuilding its window')
                    return None
                cw, ch = size
                if cw == width and ch == height:
                    return True
                if size == previous_size:
                    stalled += 1
                    if stalled >= 2:
                        logger.warning(f'Desktop window size stalled at {cw}x{ch}, stop calibrating')
                        break
                else:
                    stalled = 0
                previous_size = size
                total_w += width - cw
                total_h += height - ch
                logger.info(f'Calibrate desktop window to {total_w}x{total_h}, current client {cw}x{ch}')
                try:
                    SetWindowPos(hwnd, HWND_TOP, 0, 0, total_w, total_h, SWP_NOMOVE | SWP_SHOWWINDOW)
                except Exception as e:
                    logger.warning(f'SetWindowPos failed during calibration (hwnd={hwnd}): {e}')
                    return None
                # 给客户端窗口重排留一帧时间，避免读到调整前的旧尺寸误判停滞
                time.sleep(0.08)
            # 校准轮次耗尽/停滞后必须复查：未达标如实返回 False，
            # 不能让上层以为尺寸已调整成功而按错误比例截图识别
            final_size = self._desktop_client_size(hwnd)
            if final_size is None:
                logger.warning(f'Desktop window vanished after calibration (hwnd={hwnd})')
                return None
            if final_size == (width, height):
                return True
            logger.warning(f'Desktop window calibration did not reach target: '
                           f'actual {final_size[0]}x{final_size[1]}, target {width}x{height}')
            return False

    # ------------------------------------------------------------------ 桌面客户端自动生命周期

    def desktop_profile_dir(self):
        """返回多开档案目录（Path）；未配置 script.desktop.profile_dir 时返回 None。"""
        return desktop_profile_path(getattr(self.config.script.desktop, 'profile_dir', ''))

    def desktop_window_pos(self):
        """返回配置的窗口摆位 (x, y)；未配置返回 None。"""
        return self.desktop_window_pos_parsed(
            getattr(self.config.script.desktop, 'window_pos', ''))

    @staticmethod
    def desktop_window_pos_parsed(value: str):
        """解析窗口摆位配置（"x,y"）；非法或留空返回 None。"""
        matched = re.fullmatch(r'\s*(-?\d+)\s*[,，]\s*(-?\d+)\s*', str(value or ''))
        if not matched:
            return None
        return int(matched.group(1)), int(matched.group(2))

    def desktop_resolve_install_root(self) -> str:
        """解析桌面客户端安装目录：优先 script.desktop.game_path 配置，其次自动发现。"""
        return desktop_install_root(getattr(self.config.script.desktop, 'game_path', ''))

    def launch_desktop_client(self, timeout: int = 90) -> bool:
        """自动启动桌面客户端并绑定新窗口的 PID/HWND，成功返回 True。

        单轮 = 启动 exe → 等新窗口出现并稳定 → 绑定其 PID/HWND。到此启动即完成；
        MPay 登录弹窗与进游戏属登录流程，由 Restart 的 app_handle_login 负责。
        timeout 内没等到窗口说明客户端起歪了（卡加载、崩在启动期等），强杀本轮进程后
        整轮重跑一次；第二轮仍失败则记 error 返回 False，由上层停下等人工，不无限重试。
        安装目录/exe 找不到属配置问题，重试无意义，直接返回 False。

        配置了档案目录（script.desktop.profile_dir）时按档案隔离启动：cwd 与
        USERPROFILE 都落在档案内，每个档案拥有独立的 Documents 与 SDK 账号库
        （多开账号隔离）；未配置时行为不变。
        """
        root = self.desktop_resolve_install_root()
        if not root:
            logger.error('未找到阴阳师桌面客户端安装目录，'
                         '请在 设置-Script-桌面客户端 中填写 游戏安装目录')
            return False
        exe = desktop_game_exe(root)
        if not exe:
            logger.error(f'未找到游戏程序（bin\\onmyoji.exe 或 Launch.exe）：{root}')
            return False
        profile = self.desktop_profile_dir()
        with _desktop_launch_mutex(profile) as acquired:
            if not acquired:
                logger.error('等待桌面启动互斥锁超时，放弃本次启动')
                return False
            if profile is not None:
                try:
                    desktop_prepare_profile_if_needed(profile, root)
                except Exception as e:
                    logger.error(f'准备多开档案失败，拒绝启动（避免登录到错误账号）: {e}')
                    return False

            located_pid, located_hwnd = self._desktop_locate_window()
            if located_pid:
                if not located_hwnd:
                    if not self._desktop_wait_window_ready(located_pid, timeout):
                        logger.error(f'桌面客户端 PID={located_pid} 窗口未就绪')
                        return False
                try:
                    located_hwnd = find_desktop_window_by_pid(
                        located_pid, self._desktop_titles())
                except EmulatorNotRunningError:
                    return False
                if not located_hwnd:
                    return False
                if profile is not None:
                    state = desktop_read_instance_state(profile)
                    if state is None:
                        logger.error('无法读取桌面实例状态，拒绝绑定')
                        return False
                    try:
                        state_pid = int(str(state.get('pid')))
                        located_int = int(str(located_pid))
                    except (TypeError, ValueError, OverflowError):
                        state_pid = located_int = 0
                    foreign = _desktop_foreign_owned_pids(profile)
                    identity_ok = (
                        state_pid == located_int
                        and _desktop_state_identity_matches(state)
                        and foreign is not None
                        and located_int not in foreign)
                else:
                    identity_ok = (
                        desktop_pid_alive(located_pid)
                        and _desktop_pid_under_root(located_pid, root))
                if not identity_ok:
                    logger.error(f'认领桌面客户端 PID={located_pid} 复验失败，拒绝绑定')
                    return False
                self.desktop_bind_pid(located_pid, located_hwnd,
                                      just_launched=False)
                logger.info(f'已认领运行中的桌面客户端 PID={located_pid}')
                return True

            prior_state = desktop_read_instance_state(profile)
            if prior_state is None:
                logger.error('无法读取桌面实例状态，拒绝重复启动')
                return False
            prior_pid = prior_state.get('pid')
            if prior_pid and desktop_pid_alive(prior_pid):
                prior_verdict = _desktop_state_identity_verdict(prior_state)
                if (prior_verdict == 'unverifiable'
                        and not _desktop_state_identity_matches(prior_state)):
                    logger.error(
                        f'档案状态 PID={prior_pid} 身份不可确认，拒绝重复启动')
                    return False
                if profile is not None:
                    foreign = _desktop_foreign_owned_pids(profile)
                    try:
                        prior_pid_int = int(str(prior_pid))
                    except (TypeError, ValueError, OverflowError):
                        prior_pid_int = None
                    if (foreign is None
                            or (prior_pid_int in foreign
                                and prior_verdict != 'mismatch')):
                        if foreign is None:
                            logger.error(
                                f'档案状态 PID={prior_pid} 归属不可确认，拒绝重复启动')
                        else:
                            logger.error(
                                f'档案状态 PID={prior_pid} 属于兄弟档案，拒绝重复启动')
                        return False
            carried = {}

            def persist_carried():
                pending = _desktop_pending_cleanup_records(profile)
                if pending is None:
                    logger.error('无法读取待清理进程登记，残留进程未能持久化')
                    return
                for pid in carried:
                    if desktop_pid_alive(pid):
                        identity = _desktop_process_identity(pid)
                        pending[pid] = _desktop_merge_identity(
                            pending.get(pid), identity)
                if not _desktop_write_pending_cleanup(profile, pending):
                    logger.error('写入残留进程待清理登记失败')
            for attempt in (1, 2):
                pids = desktop_spawn_client(exe, root, profile, timeout, attempt,
                                            on_bound=self.desktop_bind_pid)
                if pids is None:
                    if carried:
                        persist_carried()
                    return False
                bound_pid, spawned_pid, spawned_identities = pids
                if bound_pid:
                    spawned_pid = set(spawned_pid)
                    try:
                        remaining = _desktop_cleanup_recorded_leftovers(
                            prior_state,
                            exclude_pids=spawned_pid
                            | ({bound_pid} if bound_pid else set())
                            | set(carried),
                            profile=profile,
                            root=root)
                    except Exception as e:
                        logger.warning(f'清理旧实例残留失败，保留其状态记录: {e}')
                        excluded = spawned_pid | {bound_pid} | set(carried)
                        remaining = {
                            pid: identity for pid, identity
                            in _desktop_state_spawned_records(prior_state).items()
                            if pid not in excluded
                        }
                    self._desktop_spawned_pids = (
                        spawned_pid | set(remaining) | set(carried))
                    identities = {
                        p: _desktop_merge_identity(
                            spawned_identities.get(p),
                            _desktop_process_identity(p))
                        for p in spawned_pid
                    }
                    for p, identity in remaining.items():
                        identities[p] = _desktop_merge_identity(
                            identities.get(p), identity)
                    for p, identity in carried.items():
                        identities[p] = _desktop_merge_identity(
                            identities.get(p), identity)
                    self._desktop_spawned_identities = identities
                    _desktop_write_state_and_clear_pending(
                        profile, bound_pid, '启动绑定',
                        spawned=self._desktop_spawned_pids,
                        spawned_identities=identities)
                    return True
                if attempt == 1:
                    logger.warning('第 1 轮启动未就绪，清理本轮客户端后重试')
                identities = {
                    p: _desktop_merge_identity(
                        spawned_identities.get(p), _desktop_process_identity(p))
                    for p in spawned_pid
                }
                self._desktop_kill_pids(spawned_pid, identities=identities)
                for p in spawned_pid:
                    if desktop_pid_alive(p):
                        carried[p] = _desktop_merge_identity(
                            carried.get(p),
                            _desktop_merge_identity(
                                spawned_identities.get(p),
                                _desktop_process_identity(p)))
            logger.error('桌面客户端连续 2 轮启动均未就绪，请检查客户端状态与机器负载')
            if carried:
                persist_carried()
            return False

    def _desktop_assert_window_pos(self, hwnd) -> None:
        """按 script.desktop.window_pos 摆放窗口；未配置或已在位则什么都不做。

        客户端启动后会自行把窗口挪回屏幕中央，只在绑定时摆一次压不住，故在尺寸
        校准与截图路径上持续重断言。SWP_NOZORDER|SWP_NOACTIVATE：不抢焦点也不改
        层级——多开窗口互相遮挡是允许的（后台截图不受遮挡影响）。
        """
        position = self.desktop_window_pos()
        if not position or not hwnd:
            return
        x, y = position
        try:
            with dpi_awareness():
                rect = GetWindowRect(hwnd)
                if (rect[0], rect[1]) == (x, y):
                    return
                SetWindowPos(hwnd, HWND_TOP, x, y, 0, 0,
                             SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            logger.info(f'多开窗口已摆放到 ({x},{y}): hwnd={hwnd}')
        except Exception as e:
            logger.warning(f'摆放多开窗口失败 (hwnd={hwnd}): {e}')

    def _desktop_kill_pids(self, pids, identities=None) -> None:
        """强杀指定 PID 集合（本轮启动失败的清理），逐个容错并验证真的退出。"""
        kernel32 = _win_kernel32()
        wait = self._desktop_close_wait_seconds()
        root = self.desktop_resolve_install_root()
        for pid in pids:
            try:
                pid_int = int(pid)
            except (TypeError, ValueError, OverflowError):
                continue
            if pid_int <= 0:
                continue
            for attempt in range(1, DESKTOP_KILL_ATTEMPTS + 1):
                handle = kernel32.OpenProcess(0x1001, False, pid_int)
                if not handle:
                    if not desktop_pid_alive(pid_int):
                        break
                    logger.warning(f'OpenProcess 失败但桌面客户端 PID={pid_int} 仍存活，'
                                   f'可能是权限不足，重试 ({attempt}/{DESKTOP_KILL_ATTEMPTS})')
                    continue
                try:
                    identity = _desktop_handle_identity(handle)
                    exe = identity.get('exe') if isinstance(identity, dict) else ''
                    if isinstance(identities, dict) and pid_int in identities:
                        verdict = _desktop_identity_verdict(
                            identities.get(pid_int), identity)
                        if verdict == 'mismatch':
                            logger.warning(
                                f'跳过清理桌面客户端 PID={pid_int}：身份判定为 {verdict}')
                            break
                        if (verdict == 'unverifiable'
                                and not _desktop_exe_trusted_for_kill(exe, root)):
                            logger.warning(
                                f'跳过清理桌面客户端 PID={pid_int}：身份不可确认且进程映像不可信')
                            break
                        if verdict not in ('match', 'partial', 'unverifiable'):
                            logger.warning(
                                f'跳过清理桌面客户端 PID={pid_int}：身份判定为 {verdict}')
                            break
                    elif not _desktop_exe_trusted_for_kill(exe, root):
                        logger.warning(f'跳过清理桌面客户端 PID={pid_int}：进程身份不可信')
                        break
                    kernel32.TerminateProcess(handle, 0)
                    logger.info(f'清理桌面客户端 PID={pid_int}')
                finally:
                    kernel32.CloseHandle(handle)
                if self._desktop_wait_pid_gone(pid_int, wait):
                    break
                logger.warning(f'桌面客户端 PID={pid_int} 强杀后仍存活，重试 '
                               f'({attempt}/{DESKTOP_KILL_ATTEMPTS})')
            else:
                logger.error(f'桌面客户端 PID={pid_int} 无法清理，可能需要手动结束进程')
        self._desktop_wait_closed(wait)

    def _desktop_wait_pid_gone(self, pid, wait: float) -> bool:
        """在 wait 秒内等待指定进程退出，返回是否已退出。"""
        deadline = time.monotonic() + wait
        while True:
            if not desktop_pid_alive(pid):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(DESKTOP_KILL_POLL_INTERVAL)

    def _desktop_titles(self) -> tuple:
        """本配置认可的窗口标题白名单（内置官方标题 + 自定义窗口标题）。"""
        return desktop_window_titles(getattr(self, 'config', None))

    def _desktop_locate_window(self):
        """定位本配置对应的已在运行的客户端窗口，返回 (pid, hwnd)。

        pid 非空而 hwnd 为 0 表示进程活着但窗口还没就绪（启动期/登录后重建），
        由调用方等待；两者都空表示没有可归属的实例，应走启动流程。

        归属优先级：
        1. 档案内的运行时状态文件（oas_instance.json）——OAS 自己拉起的实例都记了
           PID，多开重开后凭它精确认领，绝不会绑到别的账号实例上；
        2. 窗口枚举——仅未配档案的单实例场景用：按 device.handle（窗口标题）过滤，
           只剩一个候选时才认领。多开时各实例标题相同，枚举无法区分归属，
           宁可重拉一个自己的，也不能控制别人的客户端。
        """
        profile = self.desktop_profile_dir()
        state = desktop_read_instance_state(profile)
        if state is None:
            logger.error('无法读取桌面实例状态，拒绝认领桌面客户端')
            return None, 0
        state_pid = state.get('pid')
        if state_pid:
            state_verdict = _desktop_state_identity_verdict(state)
            state_pid_alive = desktop_pid_alive(state_pid)
            identity_ok = state_pid_alive and _desktop_state_identity_matches(state)
            if identity_ok and profile is not None:
                try:
                    parsed_pid = int(str(state_pid))
                except (TypeError, ValueError, OverflowError):
                    parsed_pid = None
                foreign = _desktop_foreign_owned_pids(profile)
                if foreign is None or parsed_pid in foreign:
                    logger.warning(f'档案状态 PID={state_pid} 属于兄弟档案或归属不可确认，拒绝认领')
                    identity_ok = False
            if identity_ok:
                records = _desktop_state_spawned_records(state)
                self._desktop_spawned_pids = set(records)
                self._desktop_spawned_identities = records
                try:
                    return int(state_pid), find_desktop_window_by_pid(
                        state_pid, self._desktop_titles())
                except EmulatorNotRunningError:
                    return int(state_pid), 0

            try:
                excluded_pid = int(str(state_pid))
            except (TypeError, ValueError, OverflowError):
                excluded_pid = None
            excluded = {excluded_pid} if excluded_pid is not None else set()
            try:
                remaining = _desktop_cleanup_recorded_leftovers(
                    state, exclude_pids=excluded, profile=profile,
                    root=self.desktop_resolve_install_root())
            except Exception as e:
                logger.warning(f'清理旧实例残留失败，保留其状态记录: {e}')
                remaining = {
                    pid: identity
                    for pid, identity in _desktop_state_spawned_records(state).items()
                    if pid not in excluded
                }

            if state_pid_alive and state_verdict == 'unverifiable':
                spawned = [
                    {'pid': pid, **(identity if isinstance(identity, dict) else {})}
                    for pid, identity in remaining.items()
                ]
                written = _desktop_write_state_or_log(
                    profile, state_pid, '身份不可确认保留状态',
                    spawned=spawned,
                    spawned_identities=remaining)
                if written:
                    logger.warning(
                        f'主 PID={state_pid} 仍存活但身份不可确认，保留状态并等待合并清理')
                else:
                    logger.error(
                        f'主 PID={state_pid} 身份不可确认且状态保留写盘失败，'
                        f'记录可能丢失需人工检查')
            elif remaining:
                if not state_pid_alive:
                    spawned = [
                        {'pid': pid, **(identity if isinstance(identity, dict) else {})}
                        for pid, identity in remaining.items()
                    ]
                    written = _desktop_write_state_or_log(
                        profile, state_pid, '残留进程写回',
                        spawned=spawned,
                        spawned_identities=remaining)
                    if written:
                        logger.error(
                            f'主 PID={state_pid} 已退出，残留进程已写回状态等待清理')
                    else:
                        logger.error(
                            f'主 PID={state_pid} 已退出，残留进程写回失败，'
                            f'残留记录可能丢失需人工检查')
                else:
                    logger.warning(
                        f'主 PID={state_pid} 仍存活但身份不可确认，保留状态并等待合并清理')
            else:
                desktop_clear_instance_state(profile)
        if profile is not None:
            return None, 0

        title = str(getattr(self.config.script.device, 'handle', '') or '').strip()
        custom = str(getattr(self.config.script.desktop, 'window_title', '') or '').strip()
        wanted = tuple(t for t in (title, custom) if t)
        candidates = list_desktop_windows(wanted or None)
        root = self.desktop_resolve_install_root()
        if root:
            candidates = [
                w for w in candidates if _desktop_pid_under_root(w['pid'], root)
            ]
        if not candidates:
            fallback = list_desktop_windows()
            if root:
                fallback = [
                    w for w in fallback
                    if _desktop_pid_under_root(w['pid'], root)
                ]
            if len(fallback) == 1:
                candidates = fallback
            elif len(fallback) > 1:
                logger.warning(f'按标题过滤未命中，且检测到 {len(fallback)} 个桌面客户端窗口，'
                               f'无法区分归属，将重新拉起一个实例')
        if len(candidates) == 1:
            candidate = candidates[0]
            return candidate['pid'], _desktop_best_window(
                candidate['pid'], candidate['hwnd'], self._desktop_titles())
        if len(candidates) > 1:
            logger.warning(f'检测到 {len(candidates)} 个桌面客户端窗口且未配置档案目录，'
                           f'无法区分归属，将重新拉起一个实例')
        return None, 0

    def desktop_bind_pid(self, pid, hwnd=0, just_launched=True) -> None:
        """把运行时 PID/HWND 绑定到实例；PID 不写配置，只进档案状态文件。

        PID 每次重启都会变，落配置只会认领一个死进程；配了档案目录时写
        oas_instance.json 供下次认领。同时强制显示器常亮，防止电源超时关屏导致
        BitBlt 截图返回黑帧卡死登录循环。

        just_launched=True 表示窗口是本轮新拉起的，必然未登录；
        False 表示认领已存在的窗口，登录态由 find_desktop_login_popup() 实测判断。
        """
        self.root_handle = str(pid)
        self.root_handle_num = int(hwnd) if hwnd else 0
        if hwnd:
            try:
                title = GetWindowText(hwnd) or DESKTOP_WINDOW_TITLES[0]
            except Exception:
                title = DESKTOP_WINDOW_TITLES[0]
            desktop_rename_window(hwnd, self.config)
            try:
                title = GetWindowText(hwnd) or title
            except Exception:
                pass
        else:
            title = DESKTOP_WINDOW_TITLES[0]
        self.root_handle_title = title
        self.is_desktop_window = True
        self._desktop_clear_handle_cache()
        if just_launched:
            self._desktop_login_done = False
        else:
            self._desktop_login_done = not self.find_desktop_login_popup()
        desktop_keep_screen_on(True)
        # 写状态文件前采集绑定身份；身份记录与 PID 一起保存，防止 PID 复用后误认领。
        identities = getattr(self, '_desktop_spawned_identities', None)
        if not isinstance(identities, dict):
            identities = {}
            self._desktop_spawned_identities = identities
        try:
            pid_int = int(str(pid))
            identities[pid_int] = _desktop_merge_identity(
                identities.get(pid_int), _desktop_process_identity(pid))
        except (TypeError, ValueError, OverflowError):
            pass
        _desktop_write_state_or_log(
            self.desktop_profile_dir(), pid, '绑定窗口',
            spawned=getattr(self, '_desktop_spawned_pids', None),
            spawned_identities=getattr(self, '_desktop_spawned_identities', None))
        logger.info(f'Desktop client bound: PID={pid}, hwnd={hwnd}')

    def _desktop_send_enter(self, hwnd) -> None:
        """向窗口发送回车键，用于确认 MPay 账号登录弹窗的默认按钮"进入游戏"。

        窗口可能在两条消息之间被销毁（回车已生效），此时忽略异常即可。
        """
        try:
            SendMessage(hwnd, WM_KEYDOWN, VK_RETURN, 0)
            SendMessage(hwnd, WM_KEYUP, VK_RETURN, 0)
        except Exception as e:
            logger.info(f'Send Enter to window {hwnd} failed (window may be closed): {e}')

    def _desktop_wait_closed(self, wait: float) -> bool:
        """在 wait 秒内轮询等待桌面客户端窗口消失，返回是否已关闭。

        循环由单调时钟 deadline 界定（wait 经 _desktop_close_wait_seconds
        下界保证为正），不是无界循环；先检测一次再判超时，wait 极小时
        也至少给出一次真实检测结果。
        """
        deadline = time.monotonic() + max(0.0, float(wait))
        while True:
            if not self.desktop_window_exists():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)

    def _desktop_wait_released(self, pid, wait: float) -> bool:
        """在 wait 秒内等待客户端真正释放：窗口消失 **且** 进程退出。

        两个条件都要，缺一个都可能是假关闭：
        - 只验窗口：强杀被拒时窗口已销毁但进程还在，会漏掉残留进程
        - 只验进程：进程刚退出时窗口可能还在被系统回收，下一轮新窗口识别会撞上
        """
        deadline = time.monotonic() + wait
        while True:
            if not self.desktop_window_exists() and not desktop_pid_alive(pid):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(DESKTOP_KILL_POLL_INTERVAL)

    def desktop_stop_client(self) -> bool:
        """关闭桌面客户端：强杀进程并验证真的释放，返回是否确认关闭。

        客户端的退出确认框画在游戏窗口内部（不是独立顶层窗口），实测回车确认经常无效
        （进程不退出、主窗口只是被移到屏幕外），走 WM_CLOSE + 确认反而要多等几秒还未必
        关得掉，因此这里不发任何窗口消息，直接强杀进程。

        强杀不等于已关闭：TerminateProcess 可能因权限被拒（本机出现过 (5, '拒绝访问。')），
        进程也可能正在退出还没消失。所以每轮杀完都验证「窗口消失 且 进程退出」，没释放
        就再杀一轮，全部轮次用尽仍在则返回 False——调用方据此决定是重建还是交人工，
        绝不能发完 kill 指令就当成功返回。

        PID 只活在运行时：确认全部释放后才清除档案状态文件，下次启动由
        启动/重拉链路重新拉起并绑定新 PID（不写配置）。未确认释放时保留
        状态与 PID 记录供重试，绝不报假成功。
        """
        # 停止与启动共用档案互斥锁，避免停止清状态与并发启动写状态互相覆盖
        with _desktop_launch_mutex(self.desktop_profile_dir()) as acquired:
            if not acquired:
                logger.error('等待桌面启动互斥锁超时，放弃本次停止')
                return False
            return self._desktop_stop_client_locked()

    def _desktop_stop_client_locked(self) -> bool:
        """desktop_stop_client 的实际执行体（已持档案互斥锁）。"""
        self._desktop_login_done = False
        pid = getattr(self, 'root_handle', None)
        hwnd = self.root_handle_num
        if (not hwnd or not IsWindow(hwnd)) and not desktop_pid_alive(pid):
            logger.info('Desktop client not running, skip stop')
            leftovers_cleared = self._desktop_kill_spawned_leftovers(pid)
            if leftovers_cleared:
                desktop_keep_screen_on(False)
                self._reset_desktop_handle_state()
                desktop_clear_instance_state(self.desktop_profile_dir())
            else:
                logger.error('Desktop client launcher leftovers not cleared, state retained for retry')
            return leftovers_cleared

        wait = self._desktop_close_wait_seconds()
        released = False
        if (desktop_pid_alive(pid)
                and self._desktop_bound_identity_verdict(pid) == 'mismatch'):
            logger.warning(f'跳过强杀桌面客户端 PID={pid}：身份不匹配')
            released = True
        else:
            for attempt in range(1, DESKTOP_KILL_ATTEMPTS + 1):
                logger.info(f'Stopping desktop client: force kill '
                            f'({attempt}/{DESKTOP_KILL_ATTEMPTS}, PID={pid})')
                self.desktop_force_kill()
                if self._desktop_wait_released(pid, wait):
                    logger.info(f'Desktop client released (PID={pid})')
                    released = True
                    break
                logger.warning(f'Desktop client PID={pid} still present after {wait}s, retry kill')
        leftovers_cleared = self._desktop_kill_spawned_leftovers(pid)
        if released and leftovers_cleared:
            desktop_keep_screen_on(False)
            self._reset_desktop_handle_state()
            desktop_clear_instance_state(self.desktop_profile_dir())
            return True
        logger.error(f'Desktop client PID={pid} not fully released '
                     f'(released={released}, leftovers_cleared={leftovers_cleared}), '
                     f'state retained for retry, manual cleanup may be needed')
        _desktop_write_state_or_log(
            self.desktop_profile_dir(), pid, '停止未完全释放保留状态',
            spawned=getattr(self, '_desktop_spawned_pids', None),
            spawned_identities=getattr(self, '_desktop_spawned_identities', None))
        return False

    def _desktop_kill_spawned_leftovers(self, bound_pid) -> bool:
        """清理本次自己拉起、但没被绑定的客户端进程，返回是否已全部清掉。

        onmyoji.exe 是启动器：Popen 起来后它派生真正的游戏窗口进程，自己继续存活且
        没有窗口（实测启动器 89 线程、42s CPU、主窗口句柄为 0）。OAS 靠枚举游戏窗口
        绑定，只会绑到窗口进程，关闭时若只杀它，启动器就成了无主残留——既占内存，
        也让下一轮启动的窗口识别多一个干扰源。这些 PID 由 launch_desktop_client
        在启动成功时留档到 _desktop_spawned_pids。
        """
        spawned = getattr(self, '_desktop_spawned_pids', None)
        identities = getattr(self, '_desktop_spawned_identities', {})
        if not isinstance(identities, dict):
            identities = {}
        if not spawned:
            self._desktop_spawned_identities = {}
            return True
        try:
            bound = int(str(bound_pid))
        except (TypeError, ValueError, OverflowError):
            bound = None

        profile = self.desktop_profile_dir()
        try:
            root = self.desktop_resolve_install_root()
        except Exception as e:
            root = None
            logger.warning(
                f'解析桌面安装根目录失败: {type(e).__name__}: {e}')
        # root 为空/解析失败时 trusted 恒 False：unverifiable 进程不强杀，
        # 状态记录保留待人工处理，下轮清理重试（可用性换安全性）
        foreign = _desktop_foreign_owned_pids(profile)
        if foreign is None:
            self._desktop_spawned_pids = {
                p for p in spawned if p != bound and desktop_pid_alive(p)
            }
            self._desktop_spawned_identities = {
                p: identity for p, identity in identities.items()
                if p in self._desktop_spawned_pids
            }
            return False

        leftovers = set()
        retained = set()
        for p in spawned:
            if p == bound or not desktop_pid_alive(p):
                continue
            if p in foreign:
                identities.pop(p, None)
                logger.warning(f'跳过清理 spawned PID={p}：属于兄弟档案')
                continue
            current = _desktop_process_identity(p)
            recorded = identities.get(p)
            verdict = _desktop_identity_verdict(recorded, current)
            if verdict in ('match', 'partial'):
                leftovers.add(p)
            elif verdict == 'mismatch':
                logger.warning(f'跳过清理 spawned PID={p}：进程身份不匹配，疑似 PID 已复用')
                identities.pop(p, None)
            else:
                current_exe = current.get('exe') if isinstance(current, dict) else ''
                if not current_exe:
                    retained.add(p)
                elif _desktop_exe_trusted_for_kill(current_exe, root):
                    leftovers.add(p)
                else:
                    logger.warning(f'跳过清理 spawned PID={p}：身份不明且程序不可信')
                    identities.pop(p, None)

        if leftovers:
            logger.info(f'清理本次启动残留的客户端进程（启动器）: {sorted(leftovers)}')
            self._desktop_kill_pids(leftovers, identities=identities)
            still = {p for p in leftovers if desktop_pid_alive(p)}
        else:
            still = set()
        final = still | retained
        if not final:
            self._desktop_spawned_pids = set()
            self._desktop_spawned_identities = {}
            return True
        self._desktop_spawned_pids = final
        self._desktop_spawned_identities = {
            p: identity for p, identity in identities.items() if p in final
        }
        logger.error(f'客户端启动器进程无法清理: {sorted(final)}，可能需要手动结束')
        return False

    def _reset_desktop_handle_state(self) -> None:
        """清零桌面窗口句柄与截图句柄缓存。

        进程已杀，hwnd 随窗口销毁立即失效。必须清零，否则后续在同一个 device 对象
        生命周期内被唤醒的任务（如配置变更触发的即时调度）会跳过 Handle.__init__，
        直接拿这个废句柄去 GetClientRect，抛 (1400, '无效的窗口句柄') 搞崩整个进程。
        """
        self.root_handle_num = 0
        # PID 与标题一并清零：只清 hwnd 时 desktop_pid() 仍返回已死亡的
        # 旧 PID，后续逻辑会继续按陈旧 PID 查弹窗/判归属
        self.root_handle = ''
        self.root_handle_title = ''
        # 截图句柄缓存指向的也是刚被销毁的窗口，一并失效
        self._desktop_clear_handle_cache()

    def _desktop_close_wait_seconds(self) -> int:
        """关闭游戏等待时长（秒），读 config.script.optimization.close_game_wait_duration。

        配置为 0 时所有等待循环会立即超时、进程未完全退出就进入下一步，
        故设下界 5 秒（强杀轮询与窗口消失确认的最小有意义等待），
        上界 600 秒防止异常配置把停止流程长时间挂住。
        """
        try:
            t = self.config.script.optimization.close_game_wait_duration
            seconds = t.hour * 3600 + t.minute * 60 + t.second
            return max(5, min(600, int(seconds)))
        except Exception:
            return 10

    def _desktop_bound_recorded_identity(self, pid_int):
        identities = getattr(self, '_desktop_spawned_identities', {})
        if not isinstance(identities, dict):
            identities = {}
        cached = identities.get(pid_int)
        state = desktop_read_instance_state(self.desktop_profile_dir())
        # state 为 None（状态不可确认）时 state_recorded 保持 None 继续，
        # 只凭本轮缓存判定，不崩
        try:
            state_pid = int(str(state.get('pid'))) \
                if isinstance(state, dict) else 0
        except (TypeError, ValueError, OverflowError):
            state_pid = 0
        state_recorded = None
        if (state_pid == pid_int and isinstance(state, dict)
                and _desktop_state_is_new_format(state)):
            state_recorded = {
                'exe': state.get('exe'),
                'created': state.get('created'),
            }
        if cached is not None and state_recorded is not None:
            return _desktop_merge_identity(cached, state_recorded)
        if cached is not None and _desktop_identity_record_valid(cached):
            return cached
        return state_recorded

    def _desktop_bound_identity_verdict(self, pid) -> str:
        """返回当前绑定 PID 的身份判定，优先合并本轮缓存与状态文件记录。"""
        try:
            pid_int = int(str(pid))
        except (TypeError, ValueError, OverflowError):
            return 'unverifiable'
        recorded = self._desktop_bound_recorded_identity(pid_int)
        if recorded is None:
            return 'unverifiable'
        return _desktop_identity_verdict(
            recorded, _desktop_process_identity(pid_int))

    def desktop_force_kill(self) -> None:
        """强杀桌面客户端进程（WM_CLOSE 超时未退出的兜底）。"""
        pid = getattr(self, 'root_handle', None)
        try:
            pid_int = int(str(pid))
        except (TypeError, ValueError, OverflowError):
            logger.error(f'Invalid desktop PID: {pid}, skip force kill')
            return
        handle = None
        try:
            recorded = self._desktop_bound_recorded_identity(pid_int)
            kernel32 = _win_kernel32()
            handle = kernel32.OpenProcess(0x1001, False, pid_int)
            if not handle:
                return
            identity = _desktop_handle_identity(handle)
            exe = identity.get('exe') if isinstance(identity, dict) else ''
            verdict = (_desktop_identity_verdict(recorded, identity)
                       if recorded is not None else 'unverifiable')
            if verdict in ('match', 'partial'):
                kernel32.TerminateProcess(handle, 0)
                logger.info(f'Desktop client PID={pid_int} force terminated')
                return
            if verdict == 'mismatch':
                logger.error(f'拒绝强杀桌面客户端 PID={pid_int}：身份不匹配')
                return
            root = self.desktop_resolve_install_root()
            profile = self.desktop_profile_dir()
            foreign = (_desktop_foreign_owned_pids(profile)
                       if profile is not None else set())
            trusted = (
                _desktop_exe_trusted_for_kill(exe, root)
                and foreign is not None
                and pid_int not in foreign)
            if not trusted:
                logger.error(
                    f'拒绝强杀桌面客户端 PID={pid_int}：身份不明或归属不可信')
                return
            kernel32.TerminateProcess(handle, 0)
            logger.info(f'Desktop client PID={pid_int} force terminated')
        except Exception as e:
            logger.error(f'强杀桌面客户端 PID={pid_int} 时发生异常，拒绝继续: {e}')
            return
        finally:
            if handle:
                _win_kernel32().CloseHandle(handle)

    def desktop_window_restore_if_minimized(self, wait: float = 3.0) -> bool:
        """桌面窗口被最小化（用户误操作）时还原并等待客户区恢复，返回是否发生过还原。

        还原成功后若客户区尺寸偏离目标（1280x720），一并重校准，保证识别 1:1。
        """
        if not getattr(self, 'is_desktop_window', False):
            return False
        hwnd = self.root_handle_num
        try:
            minimized = bool(hwnd) and IsIconic(hwnd)
        except Exception:
            minimized = False
        if not minimized:
            return False
        logger.warning('Desktop client window is minimized, restoring')
        deadline = time.monotonic() + wait
        restored = False
        # 等待期间客户端可能销毁重建窗口（登录切换）：每轮都从当前绑定
        # 取句柄，读客户区失败即按 PID 重新绑定，在原期限内继续尝试，
        # 绝不让失效句柄的异常中断任务、也不刷新期限无限重试
        while time.monotonic() < deadline:
            hwnd = self.root_handle_num
            try:
                if not hwnd or not IsWindow(hwnd):
                    raise EmulatorNotRunningError('window handle invalid')
                ShowWindow(hwnd, SW_RESTORE)
                with dpi_awareness():
                    rect = GetClientRect(hwnd)
            except Exception:
                if not self._desktop_rebind_window():
                    time.sleep(0.2)
                    continue
                continue
            if (rect[2] - rect[0]) > 0 and (rect[3] - rect[1]) > 0:
                restored = True
                break
            time.sleep(0.2)
        if restored:
            self.desktop_window_set_size()
        return restored
