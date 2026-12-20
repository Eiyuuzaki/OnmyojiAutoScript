import asyncio
import ctypes
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial, wraps
from pathlib import Path

import cv2
import numpy as np

from module.base.decorator import cached_property, del_cached_property, has_cached_property
from module.base.utils import ensure_time
from module.device.method.minitouch import insert_swipe, random_rectangle_point
from module.device.method.utils import RETRY_TRIES, retry_sleep
from module.exception import RequestHumanTakeover
from module.logger import logger


class NemuIpcIncompatible(Exception):
    pass


class NemuIpcError(Exception):
    pass


class CaptureStd:
    """
    Capture stdout and stderr from both python and C library
    https://stackoverflow.com/questions/5081657/how-do-i-prevent-a-c-shared-library-to-print-on-stdout-in-python/17954769

    ```
    with CaptureStd() as capture:
        # String wasn't printed
        print('whatever')
    # But captured in ``capture.stdout``
    print(f'Got stdout: "{capture.stdout}"')
    print(f'Got stderr: "{capture.stderr}"')
    ```
    """

    def __init__(self):
        self.stdout = b''
        self.stderr = b''

    def _redirect_stdout(self, to):
        sys.stdout.close()
        os.dup2(to, self.fdout)
        sys.stdout = os.fdopen(self.fdout, 'w')

    def _redirect_stderr(self, to):
        sys.stderr.close()
        os.dup2(to, self.fderr)
        sys.stderr = os.fdopen(self.fderr, 'w')

    def __enter__(self):
        try:
            self.fdout = sys.stdout.fileno()
        except (AttributeError, OSError, ValueError):
            self.fdout = 1
        try:
            self.fderr = sys.stderr.fileno()
        except (AttributeError, OSError, ValueError):
            self.fderr = 2
        self.reader_out, self.writer_out = os.pipe()
        self.reader_err, self.writer_err = os.pipe()
        self.old_stdout = os.dup(self.fdout)
        self.old_stderr = os.dup(self.fderr)

        file_out = os.fdopen(self.writer_out, 'w')
        file_err = os.fdopen(self.writer_err, 'w')
        try:
            self._redirect_stdout(to=file_out.fileno())
            self._redirect_stderr(to=file_err.fileno())
        except Exception:
            # Roll back partial redirection
            try:
                self._redirect_stdout(to=self.old_stdout)
            except Exception:
                pass
            try:
                self._redirect_stderr(to=self.old_stderr)
            except Exception:
                pass
            for fd in (self.old_stdout, self.old_stderr, self.reader_out, self.reader_err):
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise
        finally:
            # fdout/fderr now hold dup2 copies of the pipe write ends
            file_out.close()
            file_err.close()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            self._redirect_stdout(to=self.old_stdout)
        finally:
            try:
                self._redirect_stderr(to=self.old_stderr)
            finally:
                os.close(self.old_stdout)
                os.close(self.old_stderr)
                try:
                    self.stdout = self.recvall(self.reader_out)
                    self.stderr = self.recvall(self.reader_err)
                finally:
                    os.close(self.reader_out)
                    os.close(self.reader_err)

    @staticmethod
    def recvall(reader, length=1024, timeout=5., max_bytes=1 << 20) -> bytes:
        """
        Read until EOF, with a deadline and a size cap so a leaked pipe
        write end cannot block forever or exhaust memory.
        """
        output = bytearray()
        try:
            os.set_blocking(reader, False)
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while len(output) < max_bytes:
            try:
                chunk = os.read(reader, min(length, max_bytes - len(output)))
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
                continue
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
        return bytes(output)


class CaptureNemuIpc(CaptureStd):
    instance = None
    # stdout/stderr redirection is process-global, serialize captures.
    # RLock so same-thread nesting can be detected under the lock.
    _capture_lock = threading.RLock()

    def is_capturing(self):
        """
        Only capture at the topmost wrapper to avoid nested capturing
        If a capture is ongoing, this instance does nothing
        """
        cls = self.__class__
        return isinstance(cls.instance, cls) and cls.instance != self

    def __enter__(self):
        CaptureNemuIpc._capture_lock.acquire()
        if self.is_capturing():
            # Nested capture in the same thread, outer one owns the lock
            CaptureNemuIpc._capture_lock.release()
            return self

        try:
            super().__enter__()
        except Exception:
            CaptureNemuIpc._capture_lock.release()
            raise
        CaptureNemuIpc.instance = self
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.is_capturing():
            return

        CaptureNemuIpc.instance = None
        try:
            super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            CaptureNemuIpc._capture_lock.release()

        self.check_stdout()
        self.check_stderr()

    def check_stdout(self):
        if not self.stdout:
            return
        logger.info(f'NemuIpc stdout: {self.stdout}')

    def check_stderr(self):
        if not self.stderr:
            return
        logger.error(f'NemuIpc stderr: {self.stderr}')

        # Calling an old MuMu12 player
        # Tested on 3.4.0
        # b'nemu_capture_display rpc error: 1783\r\n'
        # Tested on 3.7.3
        # b'nemu_capture_display rpc error: 1745\r\n'
        if b'error: 1783' in self.stderr or b'error: 1745' in self.stderr:
            raise NemuIpcIncompatible(
                f'NemuIpc requires MuMu12 version >= 3.8.13, please check your version')
        # contact_id incorrect
        # b'nemu_capture_display cannot find rpc connection\r\n'
        if b'cannot find rpc connection' in self.stderr:
            raise NemuIpcError(self.stderr)
        # Emulator died
        # b'nemu_capture_display rpc error: 1722\r\n'
        # MuMuVMMSVC.exe died
        # b'nemu_capture_display rpc error: 1726\r\n'
        # No idea how to handle yet
        if b'error: 1722' in self.stderr or b'error: 1726' in self.stderr:
            raise NemuIpcError('Emulator instance is probably dead')


def retry(func):
    @wraps(func)
    def retry_wrapper(self, *args, **kwargs):
        """
        Args:
            self (NemuIpcImpl):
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
            except (TypeError, AttributeError, NameError, ctypes.ArgumentError):
                raise
            # Can't handle
            except NemuIpcIncompatible as e:
                last_exc = e
                logger.error(e)
                break
            # Function call timeout
            except asyncio.TimeoutError as e:
                last_exc = e
                logger.warning(f'Func {func.__name__}() call timeout, retrying: {_}')

                def init():
                    self.reconnect()
            # NemuIpcError
            except NemuIpcError as e:
                last_exc = e
                logger.error(e)

                def init():
                    self.reconnect()
            # Unknown, probably a trucked image
            except Exception as e:
                last_exc = e
                logger.exception(e)

                def init():
                    pass

        logger.critical(f'Retry {func.__name__}() failed')
        raise RequestHumanTakeover(f'Retry {func.__name__}() failed') from last_exc

    return retry_wrapper


class NemuIpcImpl:
    def __init__(self, nemu_folder: str, instance_id: int, display_id: int = 0):
        """
        Args:
            nemu_folder: Installation path of MuMu12, e.g. E:/ProgramFiles/MuMuPlayer-12.0
            instance_id: Emulator instance ID, starting from 0
            display_id: Always 0 if keep app alive was disabled
        """
        self.nemu_folder: str = nemu_folder
        self.instance_id: int = instance_id
        self.display_id: int = display_id

        list_dll = [
            # MuMuPlayer12
            os.path.abspath(os.path.join(nemu_folder, './shell/sdk/external_renderer_ipc.dll')),
            # MuMuPlayer12 5.0
            os.path.abspath(os.path.join(nemu_folder, './nx_device/12.0/shell/sdk/external_renderer_ipc.dll')),
            # MuMuPlayer15
            os.path.abspath(os.path.join(nemu_folder, './nx_device/15.0/shell/sdk/external_renderer_ipc.dll')),
        ]
        self.lib = None
        for ipc_dll in list_dll:
            if not os.path.exists(ipc_dll):
                continue
            try:
                self.lib = ctypes.CDLL(ipc_dll)
                break
            except OSError as e:
                logger.error(e)
                logger.error(f'ipc_dll={ipc_dll} exists, but cannot be loaded')
                continue
        if self.lib is None:
            # not found
            raise NemuIpcIncompatible(
                f'NemuIpc requires MuMu12 version >= 3.8.13, please check your version. '
                f'None of the following path exists: {list_dll}')
        # success
        logger.info(
            f'NemuIpcImpl init, '
            f'nemu_folder={nemu_folder}, '
            f'ipc_dll={ipc_dll}, '
            f'instance_id={instance_id}, '
            f'display_id={display_id}'
        )

        self.connect_id: int = 0
        self.width = 0
        self.height = 0
        # Serialize event loop driving and native calls: the DLL is not
        # known to be thread-safe, and a timed-out executor call must not
        # overlap the next native call.
        self._ev_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='nemu-ipc')

    def connect(self):
        if self.connect_id > 0:
            return

        connect_id = self.ev_run_sync(
            self.lib.nemu_connect,
            self.nemu_folder, self.instance_id
        )
        if connect_id == 0:
            raise NemuIpcError(
                'Connection failed, please check if nemu_folder is correct and emulator is running'
            )

        self.connect_id = connect_id
        # logger.info(f'NemuIpc connected: {self.connect_id}')

    def disconnect(self):
        if self.connect_id == 0:
            return

        try:
            self.ev_run_sync(
                self.lib.nemu_disconnect,
                self.connect_id
            )
        except Exception as e:
            logger.warning(f'nemu_disconnect failed: {e}')
        finally:
            # logger.info(f'NemuIpc disconnected: {self.connect_id}')
            self.connect_id = 0

    def reconnect(self):
        self.disconnect()
        self.connect()

    def close(self):
        """
        Disconnect and release the event loop and executor.
        The impl must not be used after close().
        """
        try:
            self.disconnect()
        finally:
            if has_cached_property(self, '_ev'):
                loop = self._ev
                try:
                    if not loop.is_closed():
                        loop.run_until_complete(loop.shutdown_asyncgens())
                        loop.close()
                except Exception as e:
                    logger.warning(f'Failed to close nemu ipc event loop: {e}')
                del_cached_property(self, '_ev')
            try:
                self._executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                self._executor.shutdown(wait=False)

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    @cached_property
    def _ev(self):
        return asyncio.new_event_loop()

    async def ev_run_async(self, func, *args, **kwargs):
        """
        Args:
            func: Sync function to call
            *args:
            **kwargs:

        Raises:
            asyncio.TimeoutError: If function call timeout
        """
        func_wrapped = partial(func, *args, **kwargs)
        # Increased timeout for slow PCs
        # Default screenshot interval is 0.2s, so a 0.15s timeout would have a fast retry without extra time costs
        result = await asyncio.wait_for(self._ev.run_in_executor(self._executor, func_wrapped), timeout=0.15)
        return result

    def ev_run_sync(self, func, *args, **kwargs):
        """
        Args:
            func: Sync function to call
            *args:
            **kwargs:

        Raises:
            asyncio.TimeoutError: If function call timeout
            NemuIpcIncompatible:
            NemuIpcError
        """
        # Capture from the first call: re-running a failed call only to
        # collect stderr would execute non-idempotent operations twice.
        # CaptureNemuIpc.__exit__ raises on known stderr errors.
        with self._ev_lock:
            with CaptureNemuIpc():
                result = self._ev.run_until_complete(self.ev_run_async(func, *args, **kwargs))

        if func.__name__ == 'nemu_connect':
            err = result == 0
        else:
            err = result > 0
        if err:
            logger.warning(f'Failed to call {func.__name__}, result={result}')

        return result

    def get_resolution(self):
        """
        Get emulator resolution, `self.width` and `self.height` will be set
        """
        if self.connect_id == 0:
            self.connect()

        width_ptr = ctypes.pointer(ctypes.c_int(0))
        height_ptr = ctypes.pointer(ctypes.c_int(0))
        nullptr = ctypes.POINTER(ctypes.c_int)()

        ret = self.ev_run_sync(
            self.lib.nemu_capture_display,
            self.connect_id, self.display_id, 0, width_ptr, height_ptr, nullptr
        )
        if ret > 0:
            raise NemuIpcError('nemu_capture_display failed during get_resolution()')
        self.width = width_ptr.contents.value
        self.height = height_ptr.contents.value

    @retry
    def screenshot(self):
        """
        Returns:
            np.ndarray: Image array in RGBA color space
                Note that image is upside down
        """
        if self.connect_id == 0:
            self.connect()

        self.get_resolution()
        if self.width <= 0 or self.height <= 0:
            raise NemuIpcError(f'Invalid Nemu IPC resolution: {self.width}x{self.height}')

        width_ptr = ctypes.pointer(ctypes.c_int(self.width))
        height_ptr = ctypes.pointer(ctypes.c_int(self.height))
        length = self.width * self.height * 4
        pixels_pointer = ctypes.pointer((ctypes.c_ubyte * length)())

        ret = self.ev_run_sync(
            self.lib.nemu_capture_display,
            self.connect_id, self.display_id, length, width_ptr, height_ptr, pixels_pointer
        )
        if ret > 0:
            raise NemuIpcError('nemu_capture_display failed during screenshot()')

        # image = np.ctypeslib.as_array(pixels_pointer, shape=(self.height, self.width, 4))
        image = np.ctypeslib.as_array(pixels_pointer.contents).reshape((self.height, self.width, 4))
        return image

    def convert_xy(self, x, y):
        """
        Convert classic ADB coordinates to Nemu's
        `self.height` must be updated before calling this method

        Returns:
            int, int
        """
        x, y = int(x), int(y)
        x, y = self.height - y, x
        return x, y

    @retry
    def down(self, x, y):
        """
        Contact down, continuous contact down will be considered as swipe
        """
        if self.connect_id == 0:
            self.connect()
        if self.height == 0:
            self.get_resolution()

        x, y = self.convert_xy(x, y)

        ret = self.ev_run_sync(
            self.lib.nemu_input_event_touch_down,
            self.connect_id, self.display_id, x, y
        )
        if ret > 0:
            raise NemuIpcError('nemu_input_event_touch_down failed')

    @retry
    def up(self):
        """
        Contact up
        """
        if self.connect_id == 0:
            self.connect()

        ret = self.ev_run_sync(
            self.lib.nemu_input_event_touch_up,
            self.connect_id, self.display_id
        )
        if ret > 0:
            raise NemuIpcError('nemu_input_event_touch_up failed')


def serial_to_id(serial: str):
    """
    Predict instance ID from serial
    E.g.
        "127.0.0.1:16384" -> 0
        "127.0.0.1:16416" -> 1

    Returns:
        int: instance_id, or None if failed to predict
    """
    if not isinstance(serial, str):
        return None
    parts = serial.rsplit(':', 1)
    if len(parts) != 2:
        return None
    try:
        port = int(parts[1])
    except ValueError:
        return None
    index, offset = divmod(port - 16384, 32)
    if 0 <= index < 32 and offset in [0, 1, 2]:
        return index
    else:
        return None


class NemuIpc():
    @staticmethod
    def _create_nemu_ipc(nemu_folder: str, instance_id: int):
        """
        Returns:
            NemuIpcImpl or None if initialization failed with a known error
        """
        impl = None
        try:
            impl = NemuIpcImpl(
                nemu_folder=nemu_folder,
                instance_id=instance_id,
                display_id=0
            )
            return impl.__enter__()
        except (NemuIpcIncompatible, NemuIpcError) as e:
            logger.error(e)
            if impl is not None:
                impl.close()
            return None
        except Exception:
            if impl is not None:
                impl.close()
            raise

    @cached_property
    def nemu_ipc(self) -> NemuIpcImpl:
        """
        Initialize a nemu ipc implementation
        """
        # Try existing settings first
        if self.config.script.device.emulatorinfo_path:
            folder = str(Path(self.config.script.device.emulatorinfo_path).parent.parent)
            index = serial_to_id(self.serial)
            if index is not None:
                impl = self._create_nemu_ipc(folder, index)
                if impl is not None:
                    return impl
                logger.error('Emulator info incorrect')

        # Search emulator instance
        # with E:\ProgramFiles\MuMuPlayer-12.0\shell\MuMuPlayer.exe
        # installation path is E:\ProgramFiles\MuMuPlayer-12.0
        if self.emulator_instance is None:
            logger.error('Unable to use NemuIpc because emulator instance not found')
            raise RequestHumanTakeover
        if self.emulator_instance.MuMuPlayer12_id is None:
            logger.error(f'Unable to use NemuIpc because MuMu instance index not found: {self.emulator_instance}')
            raise RequestHumanTakeover
        impl = self._create_nemu_ipc(
            self.emulator_instance.emulator.abspath('../'),
            self.emulator_instance.MuMuPlayer12_id,
        )
        if impl is None:
            logger.error('Unable to initialize NemuIpc')
            raise RequestHumanTakeover
        return impl

    def nemu_ipc_available(self) -> bool:
        if not self.is_mumu_family:
            return False
        if self.nemud_app_keep_alive == '':
            return False
        try:
            _ = self.nemu_ipc
        except RequestHumanTakeover:
            return False
        except Exception as e:
            logger.warning(f'Nemu IPC availability check failed: {e}')
            return False
        return True

    def nemu_ipc_release(self):
        if has_cached_property(self, 'nemu_ipc'):
            self.nemu_ipc.close()
        del_cached_property(self, 'nemu_ipc')
        logger.info('nemu_ipc released')

    def screenshot_nemu_ipc(self):
        image = self.nemu_ipc.screenshot()
        if image is None or image.size == 0:
            raise NemuIpcError('Nemu IPC screenshot returned an empty image')

        image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        cv2.flip(image, 0, dst=image)
        return image

    def _nemu_ipc_up_quietly(self):
        try:
            self.nemu_ipc.up()
        except Exception as e:
            logger.warning(e)

    def click_nemu_ipc(self, x, y):
        self.nemu_ipc.down(x, y)
        try:
            self.sleep(ensure_time((0.050, 0.110)))
            self.nemu_ipc.down(x + random.randint(-2, 2), y + random.randint(-2, 2))
            self.sleep(ensure_time((0.008, 0.020)))
        finally:
            self._nemu_ipc_up_quietly()
        self.sleep(ensure_time((0.020, 0.045)))

    def long_click_nemu_ipc(self, x, y, duration=1.0):
        self.nemu_ipc.down(x, y)
        try:
            self.sleep(duration)
        finally:
            self._nemu_ipc_up_quietly()
        self.sleep(0.050)

    def swipe_nemu_ipc(self, p1, p2):
        points = insert_swipe(p0=p1, p3=p2)

        try:
            for point in points:
                self.nemu_ipc.down(*point)
                self.sleep(ensure_time((0.006, 0.015)))
        finally:
            self._nemu_ipc_up_quietly()
        self.sleep(0.050)

    def drag_nemu_ipc(self, p1, p2, point_random=(-10, -10, 10, 10)):
        p1 = np.array(p1) - random_rectangle_point(point_random)
        p2 = np.array(p2) - random_rectangle_point(point_random)
        points = insert_swipe(p0=p1, p3=p2, speed=20)

        try:
            for point in points:
                self.nemu_ipc.down(*point)
                self.sleep(0.010)

            self.nemu_ipc.down(*p2)
            self.sleep(0.140)
            self.nemu_ipc.down(*p2)
            self.sleep(0.140)
        finally:
            self._nemu_ipc_up_quietly()
        self.sleep(0.050)
