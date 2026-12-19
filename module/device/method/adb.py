import math
import re
from functools import wraps
from numbers import Real

import cv2
import numpy as np
import time
from adbutils.errors import AdbError
from lxml import etree

from module.base.decorator import Config
from module.device.connection import Connection
from module.device.method.minitouch import smooth_path
from module.device.method.utils import (RETRY_TRIES, retry_sleep, remove_prefix, handle_adb_error,
                                        ImageTruncated, PackageNotInstalled)
from module.exception import RequestHumanTakeover, ScriptError, EmulatorNotRunningError
from module.logger import logger


_FOCUSED_RE = re.compile(
    r'mCurrentFocus=Window{.*\s+(?P<package>[^\s]+)/(?P<activity>[^\s]+)\}'
)
_ACTIVITY_RE = re.compile(
    r'ACTIVITY (?P<package>[^\s]+)/(?P<activity>[^/\s]+) \w+ pid=(?P<pid>\d+)'
)


def retry(func):
    @wraps(func)
    def retry_wrapper(self, *args, **kwargs):
        """
        Args:
            self (Adb):
        """
        init = None
        last_exc = None
        for _ in range(RETRY_TRIES):
            try:
                if callable(init):
                    retry_sleep(_)
                    init()
                return func(self, *args, **kwargs)
            # Can't handle
            except RequestHumanTakeover:
                raise
            except (TypeError, AttributeError, NameError):
                raise
            # Emulator not running, try to restart it
            except EmulatorNotRunningError as e:
                last_exc = e
                logger.error('Emulator not running, attempting to restart')
                try:
                    if hasattr(self, 'emulator_start'):
                        self.emulator_start()
                except (RequestHumanTakeover, TypeError, AttributeError, NameError):
                    raise
                except Exception as start_exc:
                    last_exc = start_exc
                    logger.exception('Failed to start emulator')

                def init():
                    self.adb_reconnect()
            # When adb server was killed
            except ConnectionResetError as e:
                last_exc = e
                logger.error(e)

                def init():
                    self.adb_reconnect()
            # AdbError
            except AdbError as e:
                last_exc = e
                if handle_adb_error(e):
                    def init():
                        self.adb_reconnect()
                else:
                    break
            # Package not installed
            except PackageNotInstalled as e:
                last_exc = e
                logger.error(e)

                def init():
                    self.detect_package()
            # ImageTruncated
            except ImageTruncated as e:
                last_exc = e
                logger.error(e)

                def init():
                    pass
            # Unknown
            except Exception as e:
                last_exc = e
                logger.exception(e)

                def init():
                    pass

        logger.critical(f'Retry {func.__name__}() failed')
        raise RequestHumanTakeover(f'Retry {func.__name__}() failed') from last_exc

    return retry_wrapper


def load_screencap(data):
    """
    Args:
        data: Raw data from `screencap`

    Returns:
        np.ndarray:
    """
    # Load data
    if len(data) < 12:
        raise ImageTruncated('Incomplete screencap header')

    try:
        width, height, _ = map(int, np.frombuffer(data[0:12], dtype=np.uint32))
    except (TypeError, ValueError) as e:
        raise ImageTruncated('Invalid screencap header') from e

    if not (0 < width <= 16384 and 0 < height <= 16384):
        raise ImageTruncated(f'Invalid screencap dimensions: {width}x{height}')

    channel = 4  # screencap sends an RGBA image
    expected = width * height * channel
    if len(data) - 12 < expected:
        raise ImageTruncated('Incomplete screencap pixel data')

    try:
        image = np.frombuffer(data, dtype=np.uint8)
        image = image[-expected:].reshape(height, width, channel)
    except (TypeError, ValueError) as e:
        raise ImageTruncated(str(e)) from e

    image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return image


class Adb(Connection):
    __screenshot_method = [0, 1, 2]
    __screenshot_method_fixed = [0, 1, 2]

    @staticmethod
    def __load_screenshot(screenshot, method):
        if method == 0:
            pass
        elif method == 1:
            screenshot = screenshot.replace(b'\r\n', b'\n')
        elif method == 2:
            screenshot = screenshot.replace(b'\r\r\n', b'\n')
        else:
            raise ScriptError(f'Unknown method to load screenshots: {method}')

        # fix compatibility issues for adb screencap decode problem when the data is from vmos pro
        # When use adb screencap for a screenshot from vmos pro, there would be a header more than that from emulator
        # which would cause image decode problem. So i check and remove the header there.
        screenshot = remove_prefix(screenshot, b'long long=8 fun*=10\n')

        if len(screenshot) == 0:
            raise ImageTruncated('Empty screenshot buffer')

        image = np.frombuffer(screenshot, np.uint8)
        image = cv2.imdecode(image, cv2.IMREAD_COLOR)
        if image is None:
            raise ImageTruncated('Empty image after cv2.imdecode')

        image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        return image

    def __process_screenshot(self, screenshot):
        for method in self.__screenshot_method_fixed:
            try:
                result = self.__load_screenshot(screenshot, method=method)
                self.__screenshot_method_fixed = [method] + self.__screenshot_method
                return result
            except (OSError, ImageTruncated):
                continue

        self.__screenshot_method_fixed = self.__screenshot_method
        if len(screenshot) < 500:
            logger.warning(f'Unexpected screenshot: {screenshot}')
        raise OSError(f'cannot load screenshot')

    @retry
    @Config.when(DEVICE_OVER_HTTP=False)
    def screenshot_adb(self):
        data = self.adb_shell(['screencap', '-p'], stream=True)
        if len(data) < 500:
            logger.warning(f'Unexpected screenshot: {data}')

        return self.__process_screenshot(data)

    @retry
    @Config.when(DEVICE_OVER_HTTP=True)
    def screenshot_adb(self):
        data = self.adb_shell(['screencap'], stream=True)
        if len(data) < 500:
            logger.warning(f'Unexpected screenshot: {data}')

        return load_screencap(data)

    @retry
    def screenshot_adb_nc(self):
        data = self.adb_shell_nc(['screencap'])
        if len(data) < 500:
            logger.warning(f'Unexpected screenshot: {data}')

        return load_screencap(data)

    @retry
    def click_adb(self, x, y):
        start = time.time()
        self.adb_shell(['input', 'tap', x, y])
        if time.time() - start <= 0.05:
            self.sleep(0.05)

    @retry
    def swipe_adb(self, p1, p2, duration=0.1):
        # 桌面客户端模式没有 adb 设备，滑动改走窗口消息路径（不影响模拟器流程）
        if getattr(self, 'is_desktop', False):
            return self.swipe_window_message(p1, p2)
        duration = int(duration * 1000)
        self.adb_shell(['input', 'swipe', *p1, *p2, duration])

    def long_click_adb(self, x: float, y: float, duration: float):
        """

        :param x:
        :param y:
        :param duration: 单位是s
        :return:
        """
        if isinstance(duration, bool) or not isinstance(duration, Real):
            raise ValueError('duration must be a finite positive number of seconds')

        try:
            finite = math.isfinite(duration)
        except OverflowError:
            finite = isinstance(duration, int)

        if not finite or duration <= 0:
            raise ValueError('duration must be a finite positive number of seconds')

        if duration > 60:
            logger.warning('long_click_adb duration exceeds 60 seconds; clamping to 60')
            duration = 60

        self.adb_shell(
            ['input', 'swipe', x, y, x, y, int(duration * 1000)],
            timeout=max(10, duration + 5)
        )

    @retry
    def app_current_adb(self):
        """
        Copied from uiautomator2

        Returns:
            str: Package name.

        Raises:
            OSError

        For developer:
            Function reset_uiautomator need this function, so can't use jsonrpc here.
        """
        # Related issue: https://github.com/openatx/uiautomator2/issues/200
        # $ adb shell dumpsys window windows
        # Example output:
        #   mCurrentFocus=Window{41b37570 u0 com.incall.apps.launcher/com.incall.apps.launcher.Launcher}
        #   mFocusedApp=AppWindowToken{422df168 token=Token{422def98 ActivityRecord{422dee38 u0 com.example/.UI.play.PlayActivity t14}}}
        # Regexp
        #   r'mFocusedApp=.*ActivityRecord{\w+ \w+ (?P<package>.*)/(?P<activity>.*) .*'
        #   r'mCurrentFocus=Window{\w+ \w+ (?P<package>.*)/(?P<activity>.*)\}')
        m = _FOCUSED_RE.search(self.adb_shell(['dumpsys', 'window', 'windows']))
        if m:
            return m.group('package')

        # try: adb shell dumpsys activity top
        output = self.adb_shell(['dumpsys', 'activity', 'top'])
        ms = _ACTIVITY_RE.finditer(output)
        ret = None
        for m in ms:
            ret = m.group('package')
        if ret:  # get last result
            return ret
        raise OSError("Couldn't get focused app")

    @retry
    def app_start_adb(self, package_name=None, allow_failure=False):
        """
        Args:
            package_name (str):
            allow_failure (bool):

        Returns:
            bool: If success to start
        """
        if not package_name:
            package_name = self.package
        result = self.adb_shell([
            'monkey', '-p', package_name, '-c',
            'android.intent.category.LAUNCHER', '--pct-syskeys', '0', '1'
        ])
        if 'No activities found' in result:
            # ** No activities found to run, monkey aborted.
            if allow_failure:
                return False
            else:
                logger.error(result)
                raise PackageNotInstalled(package_name)
        elif 'inaccessible' in result:
            # /system/bin/sh: monkey: inaccessible or not found
            pass
        else:
            # Events injected: 1
            # ## Network stats: elapsed time=4ms (0ms mobile, 0ms wifi, 4ms not connected)
            return True

        logger.warning('Fallback to use am start')
        result = self.adb_shell(['dumpsys', 'package', package_name])
        res = re.search(r'android.intent.action.MAIN:\s+\w+ ([\w.\/]+) filter \w+\s+'
                        r'.*\s+Category: "android.intent.category.LAUNCHER"',
                        result)
        if res:
            command = [
                'am', 'start', '-a', 'android.intent.action.MAIN', '-c',
                'android.intent.category.LAUNCHER', '-n', res.group(1)
            ]
        elif 'com.netease.ntunisdk.base.deeplink.UniDeepLinkActivity' in result:
            command = [
                'am', 'start', '-n',
                f'{package_name}/com.netease.ntunisdk.base.deeplink.UniDeepLinkActivity'
            ]
        else:
            if allow_failure:
                return False
            logger.error(result)
            raise PackageNotInstalled(package_name)

        result = self.adb_shell(command)
        if re.search(
            r'(?im)^\s*(?:error\b|(?:[\w.$]*exception|security\s+exception)\b'
            r'|.*:\s*(?:inaccessible|not found)\b)',
            result
        ):
            if allow_failure:
                return False
            logger.error(result)
            raise PackageNotInstalled(package_name)
        return True

    @retry
    def app_stop_adb(self, package_name=None):
        """ Stop one application: am force-stop"""
        if not package_name:
            package_name = self.package
        self.adb_shell(['am', 'force-stop', package_name])

    def dump_hierarchy_adb(self, temp: str = '/data/local/tmp/hierarchy.xml') -> etree._Element:
        """
        Args:
            temp (str): Temp file store on emulator.

        Returns:
            etree._Element:
        """
        if (
            not isinstance(temp, str)
            or not temp.startswith('/data/local/tmp/')
            or not temp.endswith('.xml')
            or '..' in temp
            or '\x00' in temp
        ):
            raise ValueError('temp must be an XML path under /data/local/tmp/ without ".."')
        return self._dump_hierarchy_adb(temp)

    @retry
    def _dump_hierarchy_adb(self, temp: str) -> etree._Element:
        # Remove existing file
        # self.adb_shell(['rm', '/data/local/tmp/hierarchy.xml'])

        # Dump hierarchy
        for _ in range(2):
            response = self.adb_shell(['uiautomator', 'dump', '--compressed', temp])
            if 'hierchary' in response:
                # UI hierchary dumped to: /data/local/tmp/hierarchy.xml
                break
            else:
                # <None>
                # Must kill uiautomator2
                self.app_stop_adb('com.github.uiautomator')
                self.app_stop_adb('com.github.uiautomator.test')
                continue

        # Read from device with a hard size bound. Prefer a device-side
        # `head -c` cap so an oversized file is never fully transferred;
        # fall back to a capped sync read when head is unavailable.
        max_bytes = 16 * 1024 * 1024
        content = bytearray()
        chunk = self.adb_shell(
            ['head', '-c', str(max_bytes + 1), temp],
            stream=True,
            timeout=10
        )
        if b'not found' in chunk or b'inaccessible' in chunk:
            deadline = time.monotonic() + 30
            for part in self.adb.sync.iter_content(temp):
                if not part:
                    break
                content.extend(part)
                if len(content) > max_bytes:
                    raise OSError('Hierarchy XML exceeds 16 MiB')
                if time.monotonic() > deadline:
                    raise OSError('Hierarchy XML read timeout')
        else:
            if len(chunk) > max_bytes:
                raise OSError('Hierarchy XML exceeds 16 MiB')
            content.extend(chunk)

        # Parse with lxml, entities/DTD/network disabled
        parser = etree.XMLParser(
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
            dtd_validation=False,
            huge_tree=False
        )
        try:
            hierarchy = etree.fromstring(bytes(content), parser=parser)
        except etree.XMLSyntaxError as e:
            raise OSError('Invalid hierarchy XML') from e
        return hierarchy

    def draw_adb(self, points: list, interval=0.01):
        """
        通过多个点画连续线段，模拟连续触摸绘制

        Args:
            points: 点的列表，格式为 [(x1, y1), (x2, y2), ...]
            interval: 移动间隔时间（秒）
        """
        if len(points) < 2:
            logger.warning('至少需要2个点来画线')
            return

        # 平滑路径
        smooth_points = smooth_path(points)

        start_point = smooth_points[0]

        final_point = start_point
        try:
            # 按下起始点
            self.adb_shell(['input', 'motionevent', 'DOWN', str(start_point[0]), str(start_point[1])])

            # 移动到后续点
            for point in smooth_points[1:]:
                # 给点间隔
                time.sleep(interval)
                final_point = point
                self.adb_shell(['input', 'motionevent', 'MOVE', str(point[0]), str(point[1])])
        finally:
            # 即使命令失败，设备也可能已经按下或移动
            try:
                self.adb_shell(['input', 'motionevent', 'UP', str(final_point[0]), str(final_point[1])])
            except Exception:
                logger.exception('Failed to send touch UP')


if __name__ == "__main__":
    adb = Adb(config='oas1')
    # logger.info(adb.app_start_adb())
    cv2.imshow("iiii", adb.screenshot_adb_nc())
    cv2.waitKey(0)
