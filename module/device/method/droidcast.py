import re
import time
import typing as t
from functools import wraps

import cv2
import numpy as np
import requests
from adbutils.errors import AdbError

from module.base.decorator import cached_property, del_cached_property
from module.base.timer import Timer
from module.device.method.uiautomator_2 import Uiautomator2, ProcessInfo
from module.device.method.utils import (retry_sleep, RETRY_TRIES, handle_adb_error,
                                        ImageTruncated, PackageNotInstalled)
from module.exception import RequestHumanTakeover
from module.logger import logger


class DroidCastVersionIncompatible(Exception):
    pass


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
            except RequestHumanTakeover:
                raise
            except (TypeError, AttributeError, NameError):
                raise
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
            # DroidCast not running
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                last_exc = e
                logger.error(e)

                def init():
                    self.droidcast_init()
            # DroidCastVersionIncompatible
            except DroidCastVersionIncompatible as e:
                last_exc = e
                logger.warning(e)

                def init():
                    self.droidcast_init()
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


class DroidCast(Uiautomator2):
    """
    DroidCast, another screenshot method, https://github.com/rayworks/DroidCast
    DroidCast_raw, a modified version of DroidCast sending raw bitmap and png, https://github.com/Torther/DroidCastS
    """

    _droidcast_port: int = 0
    droidcast_width: int = 0
    droidcast_height: int = 0

    @cached_property
    def droidcast_session(self):
        session = requests.Session()
        ready = False
        try:
            session.trust_env = False  # Ignore proxy
            self._droidcast_port = self.adb_forward('tcp:53516')
            ready = True
            return session
        finally:
            if not ready:
                session.close()

    def _droidcast_close_session(self):
        session = self.__dict__.get('droidcast_session')
        port = self.__dict__.get('_droidcast_port', 0)
        try:
            if session is not None:
                session.close()
        finally:
            try:
                if port:
                    self.adb_forward_remove(f'tcp:{port}')
            finally:
                try:
                    del_cached_property(self, 'droidcast_session')
                finally:
                    self._droidcast_port = 0

    """
    Check APIs from source code:
    https://github.com/Torther/DroidCast_raw/blob/DroidCast_raw/app/src/main/java/ink/mol/droidcast_raw/KtMain.kt
    Available APIs:
    - /screenshot
        To get a RGB565 bitmap
    - /preview
        To get PNG screenshots.
    """
    def _droidcast_build_url(self, path):
        url = f'http://127.0.0.1:{self._droidcast_port}{path}'
        if self.is_mumu_over_version_356:
            w, h = self.droidcast_width, self.droidcast_height
            orientation = self.orientation
            if orientation in (0, 2):
                return f'{url}?width={w}&height={h}'
            elif orientation in (1, 3):
                return f'{url}?width={h}&height={w}'
            else:
                logger.warning(f'DroidCast receives invalid device orientation: {orientation}')
        return url

    def droidcast_url(self, url='/preview'):
        return self._droidcast_build_url(url)

    def droidcast_raw_url(self, url='/screenshot'):
        return self._droidcast_build_url(url)


    def droidcast_init(self):
        remote = self._droidcast_remote_path()
        logger.hr('DroidCast init')
        self.droidcast_stop()
        self._droidcast_update_resolution()

        logger.info('Pushing DroidCast apk')
        self.adb_push_atomic(self.config.DROIDCAST_FILEPATH_LOCAL, remote)

        logger.info('Starting DroidCast apk')
        resp = self.u2_shell_background([
            'env',
            f'CLASSPATH={remote}',
            'app_process',
            '/',
            'ink.mol.droidcast_raw.Main',
        ])
        logger.info(resp)
        _ = self.droidcast_session

        if self.config.DROIDCAST_VERSION == 'DroidCast':
            logger.attr('DroidCast', self.droidcast_url())
        elif self.config.DROIDCAST_VERSION == 'DroidCast_raw':
            logger.attr('DroidCast_raw', self.droidcast_raw_url())
        else:
            logger.error(f'Unknown DROIDCAST_VERSION: {self.config.DROIDCAST_VERSION}')
            return

        self.droidcast_wait_startup()

    def _droidcast_remote_path(self):
        remote = self.config.DROIDCAST_FILEPATH_REMOTE
        if not isinstance(remote, str) or re.fullmatch(r'/data/local/tmp/[\w.\-]+', remote) is None:
            raise ValueError(f'Invalid DROIDCAST_FILEPATH_REMOTE: {remote!r}')
        return remote

    def _droidcast_update_resolution(self):
        if self.is_mumu_over_version_356:
            logger.info('Update droidcast resolution')
            w, h = self.resolution_uiautomator2(cal_rotation=False)
            self.get_orientation()
            # 720, 1280
            # mumu12 > 3.5.6 is always a vertical device
            self.droidcast_width, self.droidcast_height = w, h
            logger.info(f'Droicast resolution: {(w, h)}')


    @retry
    def screenshot_droidcast(self):
        self.config.DROIDCAST_VERSION = 'DroidCast'

        if self.is_mumu_over_version_356:
            if not self.droidcast_width or not self.droidcast_height:
                self._droidcast_update_resolution()

        resp = self.droidcast_session.get(self.droidcast_url(), timeout=3)

        if resp.status_code == 404:
            raise DroidCastVersionIncompatible('DroidCast server does not have /preview')
        if resp.status_code != 200:
            raise ImageTruncated(f'DroidCast /preview returned HTTP {resp.status_code}')
        image = resp.content
        image = np.frombuffer(image, np.uint8)
        if image.size == 0:
            raise ImageTruncated('Empty image after reading from buffer')
        if image.shape == (1843200,):
            raise DroidCastVersionIncompatible('Requesting screenshots from `DroidCast` but server is `DroidCast_raw`')

        image = cv2.imdecode(image, cv2.IMREAD_COLOR)
        if image is None:
            raise ImageTruncated('Empty image after cv2.imdecode')

        image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

        if self.is_mumu_over_version_356:
            if self.orientation == 1:
                image = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)

        return image

    @retry
    def screenshot_droidcast_raw(self):
        self.config.DROIDCAST_VERSION = 'DroidCast_raw'

        shape = (720, 1280)
        if self.is_mumu_over_version_356:
            if not self.droidcast_width or not self.droidcast_height:
                self._droidcast_update_resolution()
            if self.droidcast_height and self.droidcast_width:
                shape = (self.droidcast_height, self.droidcast_width)

        rotate = self.is_mumu_over_version_356 and self.orientation == 1

        resp = self.droidcast_session.get(self.droidcast_raw_url(), timeout=3)
        if resp.status_code == 404:
            raise DroidCastVersionIncompatible('DroidCast server does not have /screenshot')
        if resp.status_code != 200:
            raise ImageTruncated(f'DroidCast /screenshot returned HTTP {resp.status_code}')
        image = resp.content
        # DroidCast_raw returns a RGB565 bitmap

        try:
            arr = np.frombuffer(image, dtype=np.uint16)
            if rotate:
                arr = arr.reshape(shape)
                # arr = cv2.rotate(arr, cv2.ROTATE_90_CLOCKWISE)
                # A little bit faster?
                arr = cv2.transpose(arr)
                cv2.flip(arr, 1, dst=arr)
            else:
                arr = arr.reshape(shape)
        except ValueError as e:
            if len(image) < 500:
                logger.warning(f'Unexpected screenshot: {image}')
            # Try to load as `DroidCast`
            image = np.frombuffer(image, np.uint8)
            if image.size:
                image = cv2.imdecode(image, cv2.IMREAD_COLOR)
                if image is not None:
                    raise DroidCastVersionIncompatible(
                        'Requesting screenshots from `DroidCast_raw` but server is `DroidCast`')
            # ValueError: cannot reshape array of size 0 into shape (720,1280)
            raise ImageTruncated(str(e))

            # Convert RGB565 to RGB888
            # https://blog.csdn.net/happy08god/article/details/10516871

            # r = (arr & 0b1111100000000000) >> (11 - 3)
            # g = (arr & 0b0000011111100000) >> (5 - 2)
            # b = (arr & 0b0000000000011111) << 3
            # r |= (r & 0b11100000) >> 5
            # g |= (g & 0b11000000) >> 6
            # b |= (b & 0b11100000) >> 5
            # r = r.astype(np.uint8)
            # g = g.astype(np.uint8)
            # b = b.astype(np.uint8)
            # image = cv2.merge([r, g, b])

            # The same as the code above but costs about 3~4ms instead of 10ms.
            # Note that cv2.convertScaleAbs is 5x fast as cv2.multiply, cv2.add is 8x fast as cv2.convertScaleAbs
            # Note that cv2.convertScaleAbs includes rounding
        r = cv2.bitwise_and(arr, 0b1111100000000000)
        r = cv2.convertScaleAbs(r, alpha=0.00390625)
        m = cv2.convertScaleAbs(r, alpha=0.03125)
        cv2.add(r, m, dst=r)

        g = cv2.bitwise_and(arr, 0b0000011111100000)
        g = cv2.convertScaleAbs(g, alpha=0.125)
        m = cv2.convertScaleAbs(g, alpha=0.015625, dst=m)
        cv2.add(g, m, dst=g)

        b = cv2.bitwise_and(arr, 0b0000000000011111)
        b = cv2.convertScaleAbs(b, alpha=8)
        m = cv2.convertScaleAbs(b, alpha=0.03125, dst=m)
        cv2.add(b, m, dst=b)

        image = cv2.merge([r, g, b])

        return image

    def droidcast_wait_startup(self):
        """
        Wait until DroidCast startup completed.
        """
        timeout = Timer(10).start()
        deadline = time.monotonic() + 10
        while not timeout.reached():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.sleep(min(0.25, remaining))

            remaining = deadline - time.monotonic()
            if timeout.reached() or remaining <= 0:
                break

            try:
                with self.droidcast_session.get(
                    self.droidcast_url('/'), timeout=min(3, remaining)
                ) as resp:
                    # Route `/` is unavailable, but 404 means startup completed
                    if resp.status_code == 404:
                        logger.attr('DroidCast', 'online')
                        return True
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                logger.attr('DroidCast', 'offline')

        logger.warning('Wait DroidCast startup timeout, assume started')
        return False

    def droidcast_uninstall(self):
        """
        Stop DroidCast processes and remove DroidCast APK.
        DroidCast hasn't been installed but a JAVA class call, uninstall is a file delete.
        """
        remote = self._droidcast_remote_path()
        self.droidcast_stop()
        logger.info('Removing DroidCast')
        self.adb_shell(["rm", remote])


    def _iter_droidcast_proc(self) -> t.Iterable[ProcessInfo]:
        """
        List all DroidCast processes.
        """
        processes = self.proc_list_uiautomator2()
        for proc in processes:
            if 'com.rayworks.droidcast.Main' in proc.cmdline:
                yield proc
            if 'com.torther.droidcasts.Main' in proc.cmdline:
                yield proc
            if 'ink.mol.droidcast_raw.Main' in proc.cmdline:
                yield proc

    def droidcast_stop(self):
        """
        Stop DroidCast processes.
        """
        logger.info('Stopping DroidCast')
        try:
            for proc in self._iter_droidcast_proc():
                logger.info(f'Kill pid={proc.pid}')
                self.adb_shell(['kill', '-s', 9, proc.pid])
        finally:
            self._droidcast_close_session()



if __name__ == '__main__':
    dc = DroidCast(config='oas1')
    cv2.imshow("iiii", dc.screenshot_droidcast_raw())
    cv2.waitKey(0)
