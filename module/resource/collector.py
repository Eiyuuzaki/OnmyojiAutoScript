# This Python file uses the following encoding: utf-8
"""资源采集器：独立线程，定时从游戏内存抓取资源快照。

设计：
  * 与脚本主循环解耦，不占用 Device 的截图通道，也不影响任务调度；
  * 连不上游戏时静默重试，不抛异常打断脚本；
  * 采样间隔可配（默认 300 秒），并做去重（数值未变则跳过写盘）。
"""
import threading
import time
from datetime import datetime

from module.base.path_safety import validate_component
from module.logger import logger
from module.memory.bridge import MemoryBridge, MemoryBridgeError, FridaServerManager
from module.memory.resource_reader import ResourceReader
from module.resource import filters, schedule, store
from module.resource.schedule import CollectSchedule, build_plan


class ResourceCollector:
    """单个配置的资源采集线程。

    采集时机由 `CollectSchedule` 决定（启动/结束/每日固定时刻/心跳兜底），
    不再按固定短间隔轮询——实测 attach 要 0.5~1.3s，比采集本身贵 20 倍。
    桥接保持长连接，避免反复 attach。
    """

    STOP_TIMEOUT_SECONDS = 10.0

    def __init__(self, config_name: str, device_serial: str = None,
                 interval: int = 0, package: str = None,
                 frida_server_local: str = None,
                 exclude_ids: frozenset[int] = None,
                 daily_at=None,
                 heartbeat_seconds: int = 6 * 3600) -> None:
        self.config_name = validate_component(config_name, field="配置名")
        self.device_serial = device_serial
        self.package = package
        self.frida_server_local = frida_server_local

        # 采集计划：interval 是旧配置项，作为心跳下限兼容
        self.schedule = CollectSchedule(
            build_plan(
                interval_seconds=int(interval or 0),
                daily_at=daily_at,
                heartbeat_seconds=heartbeat_seconds,
            )
        )

        # 要剔除的版本相关资源 ID（活动次数、限时加成等）
        self._excluded = exclude_ids if exclude_ids is not None else filters.excluded_ids()
        self._logged_filter = False

        self._thread: threading.Thread = None
        self._stop = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._stop_error: str = None
        self._close_error: str = None
        self._bridge: MemoryBridge = None
        # 复用的读取器：保存资源名称表缓存（首次全量查 194 项，之后只读
        # currency）。原先每次采集都新建 ResourceReader，缓存随之丢弃，
        # 等于每轮都跑一次全量查询。
        self._reader: ResourceReader = None
        self._last_signature: str = None
        # 上一次采集到的角色键，用于检测切号
        self._last_role_key: str = None
        # 串行化采集：后台线程与手动 POST /collect 不能同时进游戏解释器
        self._collect_lock = threading.Lock()

    # ------------------------------------------------------------------ 控制
    def start(self) -> None:
        with self._lifecycle_lock:
            if self._stop.is_set():
                raise RuntimeError(
                    f"采集器 {self.config_name} 正在停止或已经停止，请创建新实例"
                )
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_error = None
            self._close_error = None
            self._thread = threading.Thread(
                target=self._loop,
                name=f"ResourceCollector-{self.config_name}",
                daemon=True,
            )
            self._thread.start()
            daily = (self.schedule.plan.daily_at.strftime('%H:%M')
                     if self.schedule.plan.daily_at else 'off')
            logger.info(
                f"[ResourceCollector] {self.config_name} started "
                f"(daily={daily}, heartbeat={self.schedule.plan.heartbeat_seconds}s)"
            )

    def stop(self) -> None:
        """在统一期限内停止；超时或桥接清理失败必须显式抛错。"""
        with self._lifecycle_lock:
            self._stop.set()
            self._stop_error = None
            thread = self._thread
            deadline = time.monotonic() + self.STOP_TIMEOUT_SECONDS
            try:
                if thread is not None:
                    thread.join(timeout=max(0.0, deadline - time.monotonic()))
                    if thread.is_alive():
                        raise TimeoutError("采集线程未退出")

                remaining = max(0.0, deadline - time.monotonic())
                if not self._collect_lock.acquire(timeout=remaining):
                    raise TimeoutError("采集锁未释放")
                self._collect_lock.release()
            except TimeoutError as e:
                self._stop_error = f"停止超时: {e}"
                logger.error(
                    f"[ResourceCollector] {self.config_name} {self._stop_error}"
                )
                raise TimeoutError(self._stop_error) from e

            if self._close_error is not None:
                raise RuntimeError(self._close_error)
            self._thread = None
            logger.info(f"[ResourceCollector] {self.config_name} stopped")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    @property
    def stop_error(self) -> str:
        return self._stop_error or self._close_error

    # ------------------------------------------------------------------ 事件
    def on_task_start(self) -> None:
        """脚本启动：标记下次检查时立刻采一次。"""
        self.schedule.on_task_start()
        logger.info(f"[ResourceCollector] {self.config_name} 脚本启动，将采集一次")

    def collect_final_once(self) -> None:
        """同步执行一次收尾采集（供 `script_process.stop()` 在线程池里调用）。

        做成**同步**而不是只打标记：`script_process.stop()` 紧接着就
        terminate 子进程，模拟器也可能马上被关。原先只清
        `_last_collected_at`，真正采集要等后台线程下一轮 60 秒轮询，
        那次收尾就丢了（注释写着"要在杀进程之前"，实现却跑在之后）。

        调用方用 `run_in_executor` + 超时包住，不阻塞事件循环。
        """
        self.schedule.on_task_end()
        logger.info(f"[ResourceCollector] {self.config_name} 脚本结束，收尾采集中")
        self._collect_once("脚本结束", schedule.KIND_FIRST)

    # ------------------------------------------------------------------ 主循环
    def _loop(self) -> None:
        try:
            # 首次采样稍作延迟，避开游戏刚启动的加载期
            if self._stop.wait(15):
                return

            while not self._stop.is_set():
                should, kind, reason = self.schedule.should_collect_detailed()
                if should:
                    try:
                        self._collect_once(reason, kind)
                    except Exception as e:
                        logger.warning(f"[ResourceCollector] 采样失败: {e}")

                # 每 60 秒检查一次时机；真正的采集频率由 schedule 决定
                if self._stop.wait(60):
                    break
        finally:
            try:
                with self._collect_lock:
                    self._close_bridge()
            except Exception as e:
                logger.error(
                    f"[ResourceCollector] {self.config_name} 桥接关闭失败: {e}"
                )

    def _collect_once(self, reason: str = "手动", kind: str = "") -> None:
        """串行采集，并由持锁线程完成异常或停止时的桥接清理。"""
        with self._collect_lock:
            try:
                self._collect_locked(reason, kind)
            except Exception:
                try:
                    self._close_bridge()
                except Exception as close_error:
                    logger.error(
                        f"[ResourceCollector] {self.config_name} "
                        f"异常后的桥接清理失败: {close_error}"
                    )
                raise
            finally:
                if ((self.stopping or not self.running)
                        and self._bridge is not None):
                    self._close_bridge()

    def _collect_locked(self, reason: str = "手动", kind: str = "") -> None:
        """实际采集；调用方必须持有 `_collect_lock`。"""
        bridge = self._ensure_bridge()
        # 复用 reader（名称表缓存挂在它身上）；桥接重建时一并重建
        if self._reader is None:
            self._reader = ResourceReader(bridge)
        snapshot = self._reader.snapshot()

        if not snapshot.get("items"):
            raise MemoryBridgeError("读到空资源集合")

        role_key = (snapshot.get("role_key") or "").strip()
        if not role_key:
            raise MemoryBridgeError(
                "未能识别角色身份（avatarId/server_id），"
                "可能游戏停在登录或切换角色界面，本次跳过写入"
            )

        # 剔除版本相关的噪声资源（活动次数、限时加成等），见 module/resource/filters.py
        snapshot, dropped = filters.filter_snapshot(snapshot, self._excluded)
        if dropped and not self._logged_filter:
            logger.info(
                f"[ResourceCollector] 已按规则剔除 {dropped} 项版本相关资源"
            )
            self._logged_filter = True

        # 角色变了（切号），清空去重签名，避免把新角色数据当成"重复"跳过
        if role_key != self._last_role_key:
            logger.info(f"[ResourceCollector] 角色变更: {self._last_role_key} -> {role_key}")
            self._last_role_key = role_key
            self._last_signature = None

        # 去重：数值完全没变且不是事件触发（启停/每日）就跳过写盘
        #
        # **不要拿 reason 文案做判断**：心跳的 reason 里带分钟数
        # （"心跳兜底（已 360 分钟）"），与字面量等值比较永远不成立，
        # 去重会静默失效、反复写入重复样本。这里用结构化的 kind；
        # kind 为空代表手动触发，按事件处理。
        signature = str(sorted((k, v["count"]) for k, v in snapshot["items"].items()))
        is_event = (not kind) or (kind in schedule.EVENT_KINDS)
        if signature == self._last_signature and not is_event:
            logger.debug(f"[ResourceCollector] 数值未变，跳过（{reason}）")
            self.schedule.mark_collected()
            return

        self._last_signature = signature
        store.append_sample(self.config_name, role_key, snapshot)
        self.schedule.mark_collected()
        # 每日采集成功后才记账（失败允许下个 tick 重试）
        if kind == schedule.KIND_DAILY:
            self.schedule.mark_daily_done()
        logger.info(f"[ResourceCollector] 采样完成（{reason}）")

    # ------------------------------------------------------------------ 连接管理
    def _ensure_bridge(self) -> MemoryBridge:
        """拿到可用的桥接；失效则重建。

        探活不能只 `eval("1")`：游戏重启后旧 session 可能还「看起来能连」，
        但实际已经指向消失的 PID。所以额外核对进程是否还活着 / PID 是否变了。
        """
        if self._bridge is not None:
            if self._bridge_alive():
                return self._bridge
            logger.info("[ResourceCollector] 旧桥接失效，准备重建")
            self._close_bridge()

        manager = FridaServerManager(
            device_serial=self.device_serial,
            local_binary=self.frida_server_local,
        )
        # frida-server 可能随模拟器重启消失，确保它在跑
        manager.ensure_running()
        self.device_serial = manager.device_serial

        self._bridge = MemoryBridge(
            device_serial=self.device_serial,
            package=self.package,
        ).connect()
        return self._bridge

    def _bridge_alive(self) -> bool:
        """旧桥接是否仍然可用。"""
        bridge = self._bridge
        if bridge is None:
            return False
        try:
            if bridge.eval("1") != "1":
                return False
        except Exception:
            return False

        # 核对 PID：游戏重启后 frida 的 session 会失效，PID 也会变
        old_pid = getattr(bridge, "_pid", None)
        if old_pid is None:
            return True
        try:
            import frida
            device = bridge._get_device_with_refresh(frida)
            current = bridge._find_game_pid(device)
            if current is None:
                logger.info("[ResourceCollector] 游戏进程不存在（可能已关闭）")
                return False
            if current != old_pid:
                logger.info(
                    f"[ResourceCollector] 游戏 PID 变化 {old_pid} -> {current}"
                    f"（换号/重启游戏），需重连"
                )
                return False
        except Exception as e:
            logger.warning(f"[ResourceCollector] PID 校验失败: {e}")
            return False
        return True

    def _close_bridge(self) -> None:
        self._reader = None
        bridge = self._bridge
        if bridge is None:
            self._close_error = None
            return
        try:
            bridge.close()
        except Exception as e:
            self._close_error = f"桥接关闭失败: {e}"
            raise
        self._bridge = None
        self._close_error = None


class CollectorRegistry:
    """全局采集器注册表，供 FastAPI 生命周期与路由共用。"""

    def __init__(self) -> None:
        self._collectors: dict[str, ResourceCollector] = {}
        self._lock = threading.Lock()

    def get(self, config_name: str) -> ResourceCollector:
        with self._lock:
            return self._collectors.get(config_name)

    def start(self, config_name: str, **kwargs) -> ResourceCollector:
        # 未显式传 exclude_ids 时，从 deploy.yaml 读（含默认值 + 配置追加）
        if "exclude_ids" not in kwargs:
            try:
                from module.server.setting import State
                kwargs["exclude_ids"] = filters.excluded_ids(State.deploy_config)
            except Exception:
                kwargs["exclude_ids"] = filters.excluded_ids()

        with self._lock:
            c = self._collectors.get(config_name)
            if c is None:
                c = ResourceCollector(config_name, **kwargs)
                self._collectors[config_name] = c
            if not c.running:
                c.start()
            return c

    def stop(self, config_name: str) -> None:
        with self._lock:
            c = self._collectors.get(config_name)
        if c is None:
            return
        c.stop()
        with self._lock:
            if self._collectors.get(config_name) is c and not c.running:
                self._collectors.pop(config_name, None)

    def stop_all(self) -> None:
        with self._lock:
            items = list(self._collectors.items())
        errors = []
        for name, c in items:
            try:
                c.stop()
            except Exception as e:
                errors.append(f"{name}: {e}")
                logger.error(f"[ResourceCollector] {name} 停止失败: {e}")
                continue
            with self._lock:
                if self._collectors.get(name) is c and not c.running:
                    self._collectors.pop(name, None)
        if errors:
            raise RuntimeError("部分采集器停止失败: " + "; ".join(errors))

    def status(self) -> dict[str, bool]:
        with self._lock:
            return {k: v.running for k, v in self._collectors.items()}

    def collect_once(self, config_name: str) -> ResourceCollector:
        """做一次**一次性**采集，不启动常驻调度线程。

        `POST /collect` 用它：原先调 `start()`，会给任何 config 建一个
        常驻采集器（默认 04:00 + 6h 心跳），绕过 `ResourceEnable` 开关，
        状态还永远是 running。手动「立即采集」不该有这种副作用。
        """
        existing = self.get(config_name)
        if existing is not None and existing.stopping:
            raise RuntimeError(f"采集器 {config_name} 正在停止，不能开始手动采集")
        if existing is not None and existing.running:
            # 已有常驻采集器：借它采一次即可。**不要关它的桥**——那条
            # 连接是后台线程正在用的，关掉会让它下一轮重新 attach。
            existing._collect_once("手动", schedule.KIND_FIRST)
            return existing

        try:
            from module.server.setting import State
            exclude = filters.excluded_ids(State.deploy_config)
        except Exception:
            exclude = filters.excluded_ids()

        temp = ResourceCollector(config_name, exclude_ids=exclude)
        try:
            temp._collect_once("手动", schedule.KIND_FIRST)
        finally:
            # 临时实例没有后台线程，采完即关，避免占着 frida 连接
            temp._close_bridge()
        return temp


collector_registry = CollectorRegistry()
