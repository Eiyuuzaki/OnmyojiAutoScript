import socket
import struct
import threading
import time
import typing as t
from time import sleep

import numpy as np
from adbutils import _AdbStreamConnection, AdbError, Network

from module.base.decorator import cached_property
from module.base.timer import Timer
from module.device.connection import Connection
from module.device.method.scrcpy.control import ControlSender
from module.device.method.scrcpy.options import ScrcpyOptions
from module.device.method.utils import recv_all
from module.exception import RequestHumanTakeover
from module.logger import logger


class ScrcpyError(Exception):
    pass


class ScrcpyCore(Connection):
    """
    Scrcpy: https://github.com/Genymobile/scrcpy
    Module from https://github.com/leng-yue/py-scrcpy-client
    """

    _scrcpy_last_frame: t.Optional[np.ndarray] = None
    _scrcpy_last_frame_time: float = 0.

    _scrcpy_alive = False
    _scrcpy_server_stream: t.Optional[_AdbStreamConnection] = None
    _scrcpy_video_socket: t.Optional[socket.socket] = None
    _scrcpy_control_socket: t.Optional[socket.socket] = None
    _scrcpy_control_socket_lock = threading.Lock()

    _scrcpy_stream_loop_thread = None
    _scrcpy_resolution: t.Tuple[int, int] = (1280, 720)

    def __init__(self, *args, **kwargs):
        # Instance attributes, class attributes above only serve as defaults
        # for objects created without __init__.
        # Device.__init__ may retry super().__init__(), stop the previous
        # server first to avoid leaking sockets and the stream thread.
        if '_scrcpy_control_socket_lock' in self.__dict__:
            self._scrcpy_server_stop()
        self._scrcpy_last_frame: t.Optional[np.ndarray] = None
        self._scrcpy_last_frame_time: float = 0.
        self._scrcpy_alive: bool = False
        self._scrcpy_server_stream: t.Optional[_AdbStreamConnection] = None
        self._scrcpy_video_socket: t.Optional[socket.socket] = None
        self._scrcpy_control_socket: t.Optional[socket.socket] = None
        self._scrcpy_control_socket_lock = threading.Lock()
        self._scrcpy_stream_loop_thread = None
        self._scrcpy_resolution: t.Tuple[int, int] = (1280, 720)
        super().__init__(*args, **kwargs)

    @cached_property
    def _scrcpy_control(self) -> ControlSender:
        return ControlSender(self)

    def scrcpy_init(self):
        self._scrcpy_server_stop()

        logger.hr('Scrcpy init')
        logger.info(f'pushing {self.config.SCRCPY_FILEPATH_LOCAL}')
        self.adb_push_atomic(self.config.SCRCPY_FILEPATH_LOCAL, self.config.SCRCPY_FILEPATH_REMOTE)

        self._scrcpy_alive = False
        self.scrcpy_ensure_running()

    def scrcpy_ensure_running(self):
        if not self._scrcpy_alive:
            with self._scrcpy_control_socket_lock:
                self._scrcpy_server_start()

    def _scrcpy_recv_exact(self, size: int, timeout: float = 3.) -> bytes:
        """
        Receive exactly `size` bytes from video socket before timeout.

        Raises:
            ScrcpyError:
        """
        if self._scrcpy_video_socket is None:
            raise ScrcpyError('Video socket is not connected')
        deadline = time.monotonic() + timeout
        ret = bytearray()
        while len(ret) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ScrcpyError('Receive scrcpy video header timeout')
            self._scrcpy_video_socket.settimeout(remaining)
            try:
                chunk = self._scrcpy_video_socket.recv(size - len(ret))
            except socket.timeout as e:
                raise ScrcpyError('Receive scrcpy video header timeout') from e
            if not chunk:
                raise ScrcpyError('Scrcpy video stream disconnected')
            ret.extend(chunk)
        return bytes(ret)

    def _scrcpy_server_start(self):
        """
        Connect to scrcpy server, there will be two sockets, video and control socket.

        Raises:
            ScrcpyError:
        """
        logger.hr('Scrcpy server start')
        commands = ScrcpyOptions.command_v120(jar_path=self.config.SCRCPY_FILEPATH_REMOTE)
        self._scrcpy_server_stream: _AdbStreamConnection = self.adb.shell(
            commands,
            stream=True,
        )

        logger.info('Create server stream')
        ret = self._scrcpy_server_stream.read(10)
        # b'Aborted \r\n'
        # Probably because file not exists
        if b'Aborted' in ret:
            raise ScrcpyError('Aborted')
        if ret == b'[server] E':
            # [server] ERROR: ...
            ret += recv_all(self._scrcpy_server_stream)
            logger.error(ret)
            # java.lang.IllegalArgumentException: The server version (1.25) does not match the client (...)
            if b'does not match the client' in ret:
                raise ScrcpyError('Server version does not match the client')
            else:
                raise ScrcpyError('Unknown scrcpy error')
        else:
            # [server] INFO: Device: ...
            ret += self._scrcpy_receive_from_server_stream()
            logger.info(ret)
            pass

        logger.info('Create video socket')
        timeout = Timer(3).start()
        while 1:
            if timeout.reached():
                raise ScrcpyError('Connect scrcpy-server timeout')

            try:
                self._scrcpy_video_socket = self.adb.create_connection(
                    Network.LOCAL_ABSTRACT, "scrcpy"
                )
                break
            except AdbError:
                sleep(0.1)
        dummy_byte = self._scrcpy_recv_exact(1)
        if dummy_byte != b"\x00":
            raise ScrcpyError('Did not receive Dummy Byte from video stream')

        logger.info('Create control socket')
        self._scrcpy_control_socket = self.adb.create_connection(
            Network.LOCAL_ABSTRACT, "scrcpy"
        )

        logger.info('Fetch device info')
        device_name = self._scrcpy_recv_exact(64).decode("utf-8", errors="replace").rstrip("\x00")
        if len(device_name):
            logger.attr('Scrcpy Device', device_name)
        else:
            raise ScrcpyError('Did not receive Device Name')
        ret = self._scrcpy_recv_exact(4)
        self._scrcpy_resolution = struct.unpack(">HH", ret)
        if self._scrcpy_resolution[0] <= 0 or self._scrcpy_resolution[1] <= 0:
            raise ScrcpyError(f'Invalid scrcpy resolution: {self._scrcpy_resolution}')
        logger.attr('Scrcpy Resolution', self._scrcpy_resolution)

        self._scrcpy_video_socket.setblocking(False)
        self._scrcpy_alive = True

        logger.info('Start video stream loop thread')
        self._scrcpy_stream_loop_thread = threading.Thread(
            target=self._scrcpy_stream_loop, daemon=True
        )
        self._scrcpy_stream_loop_thread.start()
        timeout = Timer(3).start()
        while 1:
            if timeout.reached():
                raise ScrcpyError('Start scrcpy stream loop timeout')
            if self._scrcpy_stream_loop_thread is None or not self._scrcpy_stream_loop_thread.is_alive():
                raise ScrcpyError('_scrcpy_stream_loop_thread died')
            break

        logger.info('Scrcpy server is up')

    def _scrcpy_server_stop(self):
        """
        Stop listening (both threaded and blocked)
        """
        logger.hr('Scrcpy server stop')
        # err = self._scrcpy_receive_from_server_stream()
        # if err:
        #     logger.error(err)

        self._scrcpy_alive = False
        if self._scrcpy_server_stream is not None:
            try:
                self._scrcpy_server_stream.close()
            except Exception as e:
                logger.warning(f'Failed to close scrcpy server stream: {e}')
            finally:
                self._scrcpy_server_stream = None

        if self._scrcpy_control_socket is not None:
            try:
                self._scrcpy_control_socket.close()
            except Exception as e:
                logger.warning(f'Failed to close scrcpy control socket: {e}')
            finally:
                self._scrcpy_control_socket = None

        if self._scrcpy_video_socket is not None:
            try:
                self._scrcpy_video_socket.close()
            except Exception as e:
                logger.warning(f'Failed to close scrcpy video socket: {e}')
            finally:
                self._scrcpy_video_socket = None

        stream_loop_thread = self._scrcpy_stream_loop_thread
        if stream_loop_thread is not None and stream_loop_thread is not threading.current_thread():
            stream_loop_thread.join(timeout=2)
        self._scrcpy_stream_loop_thread = None

        logger.info('Scrcpy server stopped')

    def _scrcpy_receive_from_server_stream(self) -> bytes:
        if self._scrcpy_server_stream is not None:
            try:
                return self._scrcpy_server_stream.conn.recv(4096)
            except Exception as e:
                logger.error(e)
        return b''

    def _scrcpy_stream_loop(self) -> None:
        """
        Core loop for video parsing
        """
        try:
            self._scrcpy_stream_loop_impl()
        finally:
            # 仅当退出线程仍是登记线程时才清标志：stop() join 超时后旧线程
            # 延迟退出时，登记已被置 None 或换成新线程，避免覆盖新一轮 True
            if self._scrcpy_stream_loop_thread is threading.current_thread():
                self._scrcpy_alive = False

    def _scrcpy_stream_loop_impl(self) -> None:
        try:
            from av.codec import CodecContext
            from av.error import InvalidDataError
        except ImportError as e:
            logger.error(e)
            logger.error('You must have `av` installed to use scrcpy screenshot, please update dependencies')
            raise RequestHumanTakeover

        codec = CodecContext.create("h264", "r")
        video_socket = self._scrcpy_video_socket
        if video_socket is None:
            return
        while self._scrcpy_alive:
            try:
                raw_h264 = video_socket.recv(0x10000)
                if raw_h264 == b"":
                    if not self._scrcpy_alive:
                        return
                    raise ScrcpyError("Video stream is disconnected")
                packets = codec.parse(raw_h264)
                for packet in packets:
                    frames = codec.decode(packet)
                    for frame in frames:
                        # logger.info('frame received')
                        frame = frame.to_ndarray(format="rgb24")
                        self._scrcpy_last_frame = frame
                        self._scrcpy_last_frame_time = time.time()
                        self._scrcpy_resolution = (frame.shape[1], frame.shape[0])
            except (BlockingIOError, InvalidDataError):
                # only return nonempty frames, may block cv2 render thread
                time.sleep(0.001)
            except (ConnectionError, OSError) as e:  # Socket Closed
                if self._scrcpy_alive:
                    logger.error(f'_scrcpy_stream_loop_thread: {repr(e)}')
                    raise

        if not self._scrcpy_alive:
            return
        raise ScrcpyError('_scrcpy_stream_loop stopped')
