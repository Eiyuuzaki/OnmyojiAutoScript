# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import socket
import random
import time
import zerorpc
import cv2
import numpy as np
import io
import json

from typing import Dict
from PySide6.QtCore import QObject, Slot, Signal
from PySide6.QtGui import QImage
from queue import Queue, Empty
from multiprocessing.managers import SyncManager
from threading import Event, Thread

from module.base.log_highlighter import highlight_text
from module.gui.process.script_process import ScriptProcess
from module.config.config_menu import ConfigMenu
from module.config.config_modify import ConfigModify
from module.gui.context.add import Add
from module.logger import logger


def is_port_in_use(ip, port) -> bool:
    """
    检查端口是否被占用
    :param ip:
    :param port:
    :return:
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            s.connect((ip, port))
        logger.info(f'Port {port} is in use')
        return True
    except OSError:
        logger.info(f'Port {port} is not in use')
        return False




class ProcessManager(QObject):
    """
    进程管理
    """
    log_signal = Signal(str, str)  # 日志信号
    sig_update_task = Signal(str, str)  # 更新当前运行的任务任务信号
    sig_update_pending = Signal(str, str)  # 更新等待运行的任务信号
    sig_update_waiting = Signal(str, str)  # 更新等待运行的任务信号

    def __init__(self) -> None:
        """
        init
        """
        super().__init__()
        self.processes: Dict[str, ScriptProcess] = {}  # 持有所有的进程
        self.configs: Dict[str, ConfigModify] = {}  # 持有所有的配置, 权宜之计
        self.ports: Dict[str, int] = {}  # 持有所有的端口
        self.clients = {}  # zerorpc连接的客户端

        self.manager = SyncManager()  # 管理器
        self.manager.start()
        self.log_queue: Dict[str, Queue] = {}  # 日志队列
        self.log_thread: Dict[str, Thread] = {}  # 日志线程
        self.log_stop_events: Dict[str, Event] = {}  # 日志线程停止信号

        self.update_queue: Queue = None  # 每次更新任务的时候push进来给gui显示
        self.update_thread: Thread = None  # 更新线程
        self.update_stop_event = Event()  # 更新线程停止信号
        self.start_update_tasks()  # 启动更新线程

        # self.event_loop = asyncio.get_event_loop()  # 事件循环



    @Slot()
    def create_all(self) -> None:
        """
        创建所有的配置实例
        :return:
        """
        configs = Add().all_script_files()
        for config in configs:
            self.add(config)

    @Slot(str)
    def add(self, config: str) -> None:
        """
        add
        :param config: 如oas1
        :return:
        """
        if config not in self.processes:
            # 有限次尝试分配端口，避免重复选择及占用本管理器已分配的端口
            max_attempts = 50
            for port in random.sample(range(40000, 40201), max_attempts):
                if port in self.ports.values():
                    continue
                if not is_port_in_use('127.0.0.1', port):
                    break
            else:
                raise RuntimeError(f'Cannot allocate port for {config} after {max_attempts} attempts')
            self.ports[config] = port
            # 初始化日志队列
            q = self.start_log(config)

            # 初始化启动进程
            self.processes[config] = ScriptProcess(config, port, q, update_queue=self.update_queue)
            if not self.log_thread[config].is_alive():
                self.log_thread[config].start()

            # 下面是启动 zerorpc 客户端
            logger.info(f'Create script {config} on port {port}')
            try:
                self._connect_client(config)
                self.processes[config].start()
                self._wait_port_bound(config)
            except Exception:
                self.remove(config)
                logger.exception(f'Connect to script {config} error')
                raise
            logger.info(f'Add script {config}')
        else:
            logger.info(f'Script {config} is already running')

    def _wait_port_bound(self, config: str, timeout: float = 10.0) -> None:
        # 等待子进程真正监听端口，缩小探测与绑定之间的竞态窗口
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            process = self.processes.get(config)
            if process is None or not process.is_alive():
                raise RuntimeError(f'Script {config} exited before binding port')
            if is_port_in_use('127.0.0.1', self.ports[config]):
                return
            time.sleep(0.2)
        raise RuntimeError(f'Script {config} did not bind port {self.ports[config]} in time')

    def _close_client(self, config: str) -> None:
        client = self.clients.pop(config, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                logger.exception(f'Close client of {config} error')

    def _connect_client(self, config: str) -> None:
        # 关闭旧客户端后重新连接，连接失败也释放新客户端
        self._close_client(config)
        client = zerorpc.Client()
        try:
            client.connect(f'tcp://127.0.0.1:{self.ports[config]}')
        except Exception:
            try:
                client.close()
            except Exception:
                logger.exception(f'Close client of {config} error')
            raise
        self.clients[config] = client

    def _terminate_process(self, process: ScriptProcess) -> None:
        # 等待旧进程退出，超时后强制杀死，避免新旧进程同时占用端口
        if process.pid is None:
            return
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
        if process.is_alive():
            raise RuntimeError('Script process did not exit')

    def remove(self, config: str) -> None:
        """
        移除进程并清理客户端、日志线程和队列
        :param config:
        :return:
        """
        process = self.processes.get(config)
        if process is not None:
            try:
                self._terminate_process(process)
            except Exception:
                logger.exception(f'Terminate script {config} error')
        try:
            self.stop_log(config)
        except Exception:
            logger.exception(f'Stop log thread of {config} error')
        try:
            self._close_client(config)
        except Exception:
            logger.exception(f'Close client of {config} error')
        self.processes.pop(config, None)
        self.ports.pop(config, None)
        self.configs.pop(config, None)
        logger.info(f'Remove script {config}')

    @Slot(str)
    def restart(self, config: str) -> None:
        """
        重启进程并重建客户端，日志线程退出时重新创建
        :param config:
        :return:
        """
        process = self.processes.get(config)
        if process is None:
            logger.info(f'Script {config} is not running')
            return
        if self.ports.get(config) is None:
            logger.error(f'{config} port is None')
            return

        self._terminate_process(process)
        self._close_client(config)
        q = self.start_log(config)
        if not self.log_thread[config].is_alive():
            self.log_thread[config].start()

        process = ScriptProcess(
            config=config,
            port=self.ports[config],
            log_queue=q,
            update_queue=self.update_queue,
        )
        self.processes[config] = process
        try:
            self._connect_client(config)
            process.start()
            self._wait_port_bound(config)
        except Exception:
            self._terminate_process(process)
            self._close_client(config)
            raise
        logger.info(f'Restart script {config}')

    def stop_all(self) -> None:
        """
        stop_all
        :return:
        """
        for config in list(self.processes):
            try:
                self.processes[config].stop()
            except Exception:
                logger.exception(f'Stop script {config} error')
        logger.info(f'Stop all script')

    def restart_all(self) -> None:
        """
        restart_all
        :return:
        """
        for config in list(self.processes):
            try:
                self.restart(config)
            except Exception:
                logger.exception(f'Restart script {config} error')
        logger.info(f'Restart all script')

    def get_client(self, config: str) -> zerorpc.Client:
        """
        get_client
        :param config:
        :return:
        """
        if config in self.clients:
            return self.clients[config]
        else:
            logger.info(f'Script {config} is not running')
            return None

    @Slot(result="QString")
    def gui_menu(self) -> str:
        """
        get_gui_menu
        :param config:
        :return:
        """
        menu = ConfigMenu()
        return menu.gui_menu

    def check_script(self, config: str):
        """
        检查脚本是否存在
        :param config:
        :return:
        """
        if config in self.processes and self.processes[config].is_alive():  # 如果脚本进程存在
            if config in self.configs:
                del self.configs[config]
            return self.clients[config]
        else:
            if config not in self.configs:
                self.configs[config] = ConfigModify(config)  # 初始化一个
            return self.configs[config]

    @Slot(str, str, result="QString")
    def gui_args(self, config: str, task: str) -> str:
        """
        获取显示task的gui参数
        :param config:
        :param task:
        :return:
        """
        if config in self.clients:
            logger.info(f'Gui get args of {config} {task}')
            return self.check_script(config).gui_args(task)
        else:
            logger.info(f'Script {config} is not running')
            return ""

    @Slot(str, str, result="QString")
    def gui_task(self, config: str, task: str) -> str:
        """
        获取显示task的gui
        :param config:
        :param task:
        :return:
        """
        if config in self.clients:
            logger.info(f'Gui get value of {config} {task}')
            return self.check_script(config).gui_task(task)
        else:
            logger.info(f'Script {config} is not running')
            return ""

    @Slot(str, str, str, str, str, result="bool")
    def gui_set_task(self, config: str, task: str, group: str, arg: str, value) -> bool:
        """
        设置task的gui   是string类型的
        :param config:
        :param task:
        :param group:
        :param arg:
        :param value:
        :return:
        """
        if config in self.clients:
            logger.info(f'Gui set value of {config} {task}')
            return bool(self.check_script(config).gui_set_task(task, group, arg, value))
        else:
            logger.info(f'Script {config} is not running')
            return False

    @Slot(str, str, str, str, bool, result="bool")
    def gui_set_task_bool(self, config: str, task: str, group: str, arg: str, value: bool) -> bool:
        """
        设置task的gui   是bool类型的
        :param config:
        :param task:
        :param group:
        :param arg:
        :param value:
        :return:
        """
        if config in self.clients:
            logger.info(f'Gui set value of {config} {task}')
            return bool(self.check_script(config).gui_set_task(task, group, arg, value))
        else:
            logger.info(f'Script {config} is not running')
            return False

    @Slot(str, str, str, str, float, result="bool")
    def gui_set_task_number(self, config: str, task: str, group: str, arg: str, value) -> bool:
        """
        设置task的gui   是float类型的或者是int
        :param config:
        :param task:
        :param group:
        :param arg:
        :param value:
        :return:
        """
        if config in self.clients:
            logger.info(f'Gui set value of {config} {task}')
            return bool(self.check_script(config).gui_set_task(task, group, arg, value))
        else:
            logger.info(f'Script {config} is not running')
            return False

    @Slot(str, result="QImage")
    def gui_mirror_image(self, config: str) -> QImage:
        """
        :param config:
        :return:
        """
        if config in self.clients:
            logger.info(f'Gui get mirror image of {config}')
            # 接收流对象
            stream = self.clients[config].gui_mirror_image()
            # 创建 BytesIO 对象来存储图像数据
            buffer = io.BytesIO()
            for data in stream:
                buffer.write(data)
            # 将 BytesIO 对象的内容作为字节流解码为 cv2 图像
            buffer.seek(0)  # 将读取位置重置为起始位置
            image_data = np.frombuffer(buffer.getvalue(), dtype=np.uint8)
            if image_data.size == 0:
                logger.error(f'Empty mirror image of {config}')
                return QImage()
            try:
                image = cv2.imdecode(image_data, cv2.IMREAD_COLOR)
            except cv2.error:
                logger.exception(f'Decode mirror image of {config} error')
                return QImage()
            if image is None:
                logger.error(f'Invalid mirror image of {config}')
                return QImage()

            height, width, _ = image.shape
            image_qt = QImage(
                image.data, width, height, image.strides[0], QImage.Format_RGB888
            ).rgbSwapped().copy()
            return image_qt



        else:
            logger.info(f'Script {config} is not running')
            return None



    @Slot(str, result="QString")
    def gui_task_list(self, config: str) -> str:
        if config in self.clients:
            logger.info(f'Gui get {config} task list')
            return self.check_script(config).gui_task_list()
        else:
            logger.info(f'Script {config} is not running')
            return ""




    def start_log(self, config_name: str) -> Queue:
        """
        创建日志队列；日志线程不存在或已退出时重新创建
        :param config_name:
        :return:
        """
        if self.log_queue.get(config_name) is None:
            self.log_queue[config_name] = self.manager.Queue()

        thread = self.log_thread.get(config_name)
        stop_event = self.log_stop_events.get(config_name)
        if stop_event is not None and stop_event.is_set():
            # 旧线程已收到停止信号：强制重建队列与线程，避免复用无人消费的旧队列
            self.log_queue[config_name] = self.manager.Queue()
            thread = None
        if thread is None or not thread.is_alive():
            stop_event = Event()
            self.log_stop_events[config_name] = stop_event
            self.log_thread[config_name] = Thread(
                target=self.log_thread_func,
                args=(config_name, self.log_queue[config_name], stop_event),
                daemon=True,
            )

        return self.log_queue[config_name]

    def stop_log(self, config_name: str) -> None:
        """
        停止日志线程，确认退出后清理队列及线程引用；未退出时保留引用避免误报已清理
        """
        stop_event = self.log_stop_events.get(config_name)
        if stop_event is not None:
            stop_event.set()
        thread = self.log_thread.get(config_name)
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
            if thread.is_alive():
                logger.error(f'Log thread of {config_name} did not stop')
                return
        self.log_thread.pop(config_name, None)
        self.log_stop_events.pop(config_name, None)
        self.log_queue.pop(config_name, None)

    def log_thread_func(self, config_name: str, q: Queue, stop_event: Event) -> None:
        """
        读取日志队列，通过停止信号退出
        """
        while not stop_event.is_set():
            try:
                log = q.get(timeout=1)
                if stop_event.is_set():
                    break
                if log is None:
                    continue
                log = highlight_text(str(log))
                self.log_signal.emit(config_name, log)
            except Empty:
                continue
            except Exception as e:
                logger.error(f'Log thread of {config_name} error: {e}')
                break

    def start_update_tasks(self) -> None:
        """
        启动更新任务的线程；已在运行时直接返回，保留既有队列
        :return:
        """
        if self.update_thread is not None and self.update_thread.is_alive():
            return

        if self.update_queue is None:
            self.update_queue = self.manager.Queue()
        self.update_stop_event.clear()
        self.update_thread = Thread(target=self.update_thread_func, daemon=True)
        self.update_thread.start()

    def stop_update_tasks(self) -> None:
        """
        停止更新线程，保留队列以便之后重新启动
        """
        self.update_stop_event.set()
        thread = self.update_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
            if thread.is_alive():
                logger.error('Update thread did not stop')
                return
        self.update_thread = None

    @Slot()
    def shutdown(self) -> None:
        """
        应用退出时调用，统一释放进程、线程及管理器
        """
        self.stop_update_tasks()
        for config in list(self.processes):
            try:
                self.remove(config)
            except Exception:
                logger.exception(f'Remove script {config} during shutdown error')
        for config in list(self.log_thread):
            try:
                self.stop_log(config)
            except Exception:
                logger.exception(f'Stop log thread of {config} during shutdown error')
        for config in list(self.clients):
            try:
                self._close_client(config)
            except Exception:
                logger.exception(f'Close client of {config} during shutdown error')
        self.manager.shutdown()
        self.update_queue = None

    def update_thread_func(self) -> None:
        """
        更新 任务的 线程函数
        从self.update_queue中获取信息，然后解析, 推送到gui
        :return:
        """
        logger.info(f'Update thread start')
        while not self.update_stop_event.is_set():
            if self.update_queue is None:
                break
            try:
                update = self.update_queue.get(timeout=1)
                if self.update_stop_event.is_set():
                    break
                if update is None:
                    continue
                if not isinstance(update, dict):
                    continue

                logger.info(f'Update thread get')
                for key, value in update.items():
                    if not isinstance(key, str) or not isinstance(value, dict):
                        continue
                    if not all(k in value for k in ("task", "pending", "waiting")):
                        continue
                    try:
                        task = json.dumps(value["task"])
                        pending = json.dumps(value["pending"])
                        waiting = json.dumps(value["waiting"])
                    except (TypeError, ValueError, OverflowError) as e:
                        logger.error(f'Invalid update of {key}: {e}')
                        continue
                    self.sig_update_task.emit(key, task)
                    self.sig_update_pending.emit(key, pending)
                    self.sig_update_waiting.emit(key, waiting)

            except Empty:
                continue
            except Exception as e:
                logger.error(f'Update thread error: {e}')
                self.update_stop_event.wait(0.1)
                continue

    @Slot(str)
    def start_script(self, config: str) -> None:
        """
        启动脚本的loop
        :param config:
        :return:
        """
        if config not in self.processes:
            logger.error(f'Script {config} does not exist')
            return
        if not self.processes[config].is_alive():
            logger.info(f'Start script {config}')
            try:
                self.restart(config)
            except Exception:
                logger.exception(f'Start script {config} error')
                return
        else:
            logger.info(f'Script {config} is already running')

        client = self.clients.get(config)
        if client is None:
            logger.error(f'Client of {config} does not exist')
            return
        client.start_loop()

    @Slot(str)
    def stop_script(self, config: str) -> None:
        """
        停止脚本的loop
        :param config:
        :return:
        """
        if config in self.processes:
            logger.info(f'Stop script {config}')
            self.processes[config].stop()
        else:
            logger.info(f'Script {config} is not running')

