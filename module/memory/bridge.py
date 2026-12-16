# This Python file uses the following encoding: utf-8
"""游戏内嵌 Python 的内存桥接层。

阴阳师（NeoX 引擎）在 `libclient.so` 中静态链接了一份完整的 CPython 3.11，
并导出了 `PyRun_String` / `PyGILState_Ensure` 等 C API。本模块通过 Frida
attach 到游戏进程，借这些导出函数在游戏自带的解释器里执行 Python 代码，
从而直接读取游戏内存中的对象（如 `Globals.player1.currency`）。

与「读原始内存地址」相比，这种做法的好处：
  * 不依赖结构体布局，游戏小版本更新不易失效；
  * 直接拿到 Python 对象，无需自己解析 Lua/序列化格式；
  * 只读，不修改游戏状态。

风险：游戏大版本若更换解释器或去掉导出符号，需要重新适配（见 docs）。
"""
import json
import shlex
import threading
import uuid
from pathlib import Path
from typing import Any

from module.logger import logger

BRIDGE_JS = (Path(__file__).parent / "bridge.js").resolve()

# 游戏主进程包名（auto 时按此前缀匹配）
DEFAULT_PACKAGE = "com.netease.onmyoji"


class MemoryBridgeError(Exception):
    """内存桥接失败。"""


class MemoryBridge:
    """与游戏内 CPython 解释器的双向通道。

    用法::

        with MemoryBridge(device_serial) as bridge:
            value = bridge.eval("__import__('Globals').player1.currency[900001]")

    同一个实例可反复调用，内部保持一条 frida session。
    """

    def __init__(self, device_serial: str = None, package: str = None,
                 frida_server: str = "/data/local/tmp/frida-server") -> None:
        # serial 留空时由 _resolve_serial() 从 frida 的设备列表里自动挑选，
        # 避免模拟器换实例后端口变化（16384 → 7555）导致连不上
        self.device_serial = device_serial or ""
        self.package = package or DEFAULT_PACKAGE
        self.frida_server = frida_server

        self._device = None
        self._session = None
        self._script = None
        self._api = None
        self._pid: int = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 生命周期
    def connect(self) -> "MemoryBridge":
        """建立连接：确认 frida-server 在线 → 找游戏主进程 → attach → 注入桥接脚本。"""
        with self._lock:
            if self._api is not None:
                return self

            try:
                try:
                    import frida
                except ImportError as e:
                    raise MemoryBridgeError(f"未安装 frida: {e}") from e

                self._device = self._get_device_with_refresh(frida)
                self._pid = self._find_game_pid(self._device)
                if self._pid is None:
                    raise MemoryBridgeError(
                        f"未找到游戏进程（包名前缀 {self.package}），请确认游戏已启动"
                    )

                try:
                    self._session = self._device.attach(self._pid)
                except Exception as e:
                    raise MemoryBridgeError(
                        f"attach 失败 pid={self._pid}: {e}\n"
                        f"请确认 {self.frida_server} 已以 root 运行"
                    ) from e

                source = BRIDGE_JS.read_text(encoding="utf-8")
                self._script = self._session.create_script(source)
                self._script.on("message", self._on_message)
                self._script.load()
                self._api = self._script.exports_sync

                if self.eval("1+1") != "2":
                    raise MemoryBridgeError("桥接脚本已加载，但 Python 求值不可用")

                logger.info(f"[MemoryBridge] attached pid={self._pid}")
                return self
            except Exception:
                try:
                    self.close()
                except Exception as cleanup_error:
                    logger.error(
                        f"[MemoryBridge] 初始化失败后的资源清理也失败: {cleanup_error}"
                    )
                raise

    def close(self) -> None:
        with self._lock:
            script = self._script
            session = self._session
            self._script = None
            self._session = None
            self._device = None
            self._api = None
            self._pid = None

            errors = []
            if script is not None:
                try:
                    script.unload()
                except Exception as e:
                    errors.append(f"脚本卸载失败: {e}")
            if session is not None:
                try:
                    session.detach()
                except Exception as e:
                    errors.append(f"session 释放失败: {e}")
            if errors:
                raise MemoryBridgeError("; ".join(errors))

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ 求值
    def eval(self, code: str) -> str:
        """在游戏解释器里执行表达式，返回 `str(result)`。

        返回值统一是字符串；调用方自行 `int()` / `json.loads()`。
        `__ERR__` 表示 Python 侧抛异常（已打印 traceback 到游戏日志）。
        """
        with self._lock:
            if self._api is None:
                raise MemoryBridgeError("桥接未连接，请先 connect()")
            return self._api.ev(code)

    def exec(self, code: str) -> None:
        """在游戏解释器里执行语句块。

        Python 侧一旦抛异常，`PyRun_String` 会返回 NULL，桥接脚本把它变成 `__ERR__`。
        这里必须显式检查并抛错，否则调用方会读到上一次残留的变量（曾经因此把
        「名称表」当成「到期时间表」解析，报 `int() argument ... not 'dict'`）。
        """
        with self._lock:
            if self._api is None:
                raise MemoryBridgeError("桥接未连接，请先 connect()")
            ret = self._api.ex(code)
            if ret == "__ERR__":
                raise MemoryBridgeError("游戏内 Python 执行失败（traceback 见游戏日志）")

    def eval_json(self, code: str) -> Any:
        """执行一个返回 JSON 字符串的表达式并解析。

        为避免中文编码问题，约定表达式把结果 base64 编码后返回，
        本方法负责解码 + JSON 解析。
        """
        import base64

        raw = self.eval(code)
        if raw in ("__ERR__", "__NULL__", "None"):
            raise MemoryBridgeError(f"求值失败: {raw}")
        try:
            text = base64.b64decode(raw).decode("utf-8", "replace")
        except Exception as e:
            raise MemoryBridgeError(f"base64 解码失败: {e}; raw={raw[:200]}") from e
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise MemoryBridgeError(f"JSON 解析失败: {e}; text={text[:300]}") from e

    def eval_json_block(self, body_lines: list[str], prefix: str = "q") -> Any:
        """在独立临时函数闭包内执行语句块并返回 JSON 对象，执行后清理游戏全局符号。

        语句块约定将结果写入局部字典 `_res`。
        """
        token = uuid.uuid4().hex[:10]
        fn_var = f"_{prefix}_fn_{token}"
        out_var = f"_{prefix}_out_{token}"
        code = "\n".join([
            f"def {fn_var}():",
            "    import base64, json",
            "    _res = {}",
            *(f"    {line}" for line in body_lines),
            "    return base64.b64encode("
            "json.dumps(_res, ensure_ascii=False, default=str)"
            ".encode('utf-8', 'surrogatepass')).decode('ascii')",
            f"{out_var} = {fn_var}()",
        ])

        def _cleanup() -> None:
            self.exec(
                f"for _n in ({out_var!r}, {fn_var!r}): globals().pop(_n, None)\n"
                "del _n"
            )

        try:
            self.exec(code)
            return self.eval_json(out_var)
        finally:
            try:
                _cleanup()
            except Exception as cleanup_error:
                logger.warning(f"[MemoryBridge] 清理临时变量失败: {cleanup_error}")

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _is_emulator_serial(serial: str) -> bool:
        return serial.startswith(("127.0.0.1:", "localhost:", "emulator-"))

    @staticmethod
    def _select_device_serial(requested: str, candidates: list[str]) -> str:
        requested = (requested or "").strip()
        ids = list(dict.fromkeys(candidates))
        if requested and requested in ids:
            return requested
        if requested and not MemoryBridge._is_emulator_serial(requested):
            raise MemoryBridgeError(f"指定的设备 {requested!r} 不在线，请显式检查连接")

        emulators = sorted({
            serial for serial in ids
            if MemoryBridge._is_emulator_serial(serial)
        })
        if len(emulators) != 1:
            raise MemoryBridgeError(
                f"无法唯一确定模拟器（配置={requested!r}，模拟器={emulators}）；"
                "请显式配置 serial"
            )
        return emulators[0]

    def _resolve_serial(self, frida) -> str:
        """只使用显式设备或唯一模拟器，绝不回退到其他真实设备。"""
        serial = (self.device_serial or "").strip()
        try:
            manager = frida.get_device_manager()
            devices = manager.enumerate_devices()
        except Exception as e:
            if not serial:
                raise MemoryBridgeError(f"枚举设备失败且未配置 serial: {e}") from e
            logger.warning(f"[MemoryBridge] 枚举设备失败: {e}")
            return serial

        ids = [d.id for d in devices]
        if serial and serial in ids:
            return serial

        # TCP 设备可能只是 adb 桥未注册，重连后使用同一套安全选择规则。
        self._ensure_adb_connected()
        try:
            devices = frida.get_device_manager().enumerate_devices()
            ids = [d.id for d in devices]
        except Exception as e:
            logger.warning(f"[MemoryBridge] 自连后重扫失败: {e}")

        picked = self._select_device_serial(serial, ids)
        if picked != serial:
            logger.info(
                f"[MemoryBridge] 配置的模拟器 serial {serial!r} 不可用，"
                f"唯一候选为 {picked!r}"
            )
        self.device_serial = picked
        return picked

    def _get_device_with_refresh(self, frida):
        """取 frida 设备，必要时强制刷新设备列表。

        踩过的坑：`frida.get_device(serial, timeout=...)` 依赖 **device manager
        内部的设备缓存**。如果后端进程在模拟器 ADB 掉线期间启动过，
        缓存里就没有这台设备，之后即便 ADB 恢复，本进程内仍一直报
        `InvalidArgumentError: device not found`——换号时游戏重启触发重连，
        就会看到「采集不到」。

        这里先用 `get_device`，失败则 `enumerate_devices()` 强制重扫一次再取；
        重扫时会自动纠正过时的 serial（模拟器端口会变）。
        """
        serial = self._resolve_serial(frida)
        try:
            return frida.get_device(serial, timeout=10)
        except Exception as first_err:
            logger.warning(
                f"[MemoryBridge] get_device({serial}) 失败: {first_err}；"
                f"尝试刷新设备列表"
            )

        try:
            manager = frida.get_device_manager()
            devices = manager.enumerate_devices()
            for device in devices:
                if device.id == serial:
                    logger.info(f"[MemoryBridge] 刷新后找到设备: {device.id}")
                    return device
            ids = [d.id for d in devices]
            raise MemoryBridgeError(
                f"未找到设备 {serial}；当前可用: {ids}\n"
                f"请确认模拟器已启动且 adb 可连接（adb devices）"
            )
        except MemoryBridgeError:
            raise
        except Exception as e:
            raise MemoryBridgeError(
                f"刷新设备列表失败: {e}；请检查 adb 连接"
            ) from e

    def _find_game_pid(self, device) -> int:
        """找到游戏主进程。

        frida 的 `enumerate_processes` 可能只列出可见进程，主进程名即包名；
        若枚举不到，回退到 `ps` 查（需要 adb）。
        """
        # 只用主进程。游戏有 `:PushService` 等子进程，attach 它们会超时，
        # 且子进程里没有游戏主线程的 Python 状态。
        # 包名可能带渠道后缀（如 com.netease.onmyoji.wyzymnqsd_cps），故用前缀匹配，
        # 但排除含 ':' 的子进程名。
        try:
            for proc in device.enumerate_processes():
                if self._is_main_process(proc.name):
                    return proc.pid
        except Exception as e:
            logger.warning(f"[MemoryBridge] enumerate_processes 失败: {e}")

        # 回退：frida 枚举可能漏掉主进程，用 ps 精确匹配
        return self._find_pid_by_ps()

    def _is_main_process(self, name: str) -> bool:
        if ":" in name:
            return False
        return name == self.package or name.startswith(self.package + ".")

    def _find_pid_by_ps(self) -> int:
        import subprocess

        adb = self._adb_executable()
        try:
            out = subprocess.run(
                [adb, "-s", self.device_serial, "shell", "ps", "-A"],
                capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace",
            ).stdout
        except Exception as e:
            logger.warning(f"[MemoryBridge] ps 失败: {e}")
            return None

        candidates = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 9:
                continue
            name = parts[-1]
            if self._is_main_process(name):
                try:
                    candidates.append((len(name), int(parts[1])))
                except ValueError:
                    continue
        if not candidates:
            return None
        # 名字最长者最贴近真实包名（避免前缀误匹配到更短的进程）
        candidates.sort(reverse=True)
        return candidates[0][1]

    @staticmethod
    def _adb_executable() -> str:
        """定位 adb：优先用当前解释器同级的 toolkit（便携环境），其次 cwd，最后 PATH。"""
        import sys
        from pathlib import Path

        candidates = [
            Path(sys.executable).parent / "Lib" / "site-packages" / "adbutils" / "binaries" / "adb.exe",
            Path.cwd() / "toolkit" / "Lib" / "site-packages" / "adbutils" / "binaries" / "adb.exe",
        ]
        for c in candidates:
            if c.exists():
                return str(c)
        return "adb"

    def _ensure_adb_connected(self) -> None:
        """TCP 形态 serial 离线时自动 adb connect 一次。

        MuMu 等模拟器重启后 adb 桥不会自动注册，adb devices 里看不到
        127.0.0.1:port —— 之前需要手动 connect。这里在解析 frida 设备
        前做一次自愈：不在线且是 host:port 形态就 connect，失败不阻塞
        （后续仍走正常的设备解析与错误路径）。
        """
        import re as _re
        import subprocess

        serial = self.device_serial or ""
        # 只处理 TCP 形态（127.0.0.1:port / IP:port）；emulator-* / USB 由 adb 自管
        if not _re.match(r'^[0-9.]+:[0-9]+$', serial):
            return
        try:
            adb = self._adb_executable()
            out = subprocess.run(
                [adb, "devices"], capture_output=True, text=True,
                timeout=8, encoding="utf-8", errors="replace",
            ).stdout
            online = any(
                len(parts) >= 2 and parts[0] == serial and parts[1] == "device"
                for parts in (line.split() for line in out.splitlines())
            )
            if online:
                return
            logger.info(f"[MemoryBridge] {serial} 不在 adb devices，尝试自动 connect")
            subprocess.run(
                [adb, "connect", serial],
                capture_output=True, text=True, timeout=8,
                encoding="utf-8", errors="replace",
            )
            # connect 后给 adb 一点注册时间
            import time as _time
            _time.sleep(0.5)
        except Exception as e:
            logger.warning(f"[MemoryBridge] adb 自动连接失败（继续）: {e}")

    @staticmethod
    def _on_message(message, data) -> None:
        if message.get("type") == "error":
            logger.error(f"[MemoryBridge] {message.get('description')}")
        elif message.get("type") == "send":
            payload = message.get("payload")
            if isinstance(payload, dict) and payload.get("kind") == "error":
                logger.error(f"[MemoryBridge] {payload.get('msg')}")


class FridaServerManager:
    """frida-server 的推送与启动（需要 adb root）。

    多设备共存：不同设备的 CPU 架构不同（MuMu 是 x86_64，
    RK3588 上的 redroid 是 arm64），frida-server 必须按 ABI 匹配。
    约定把各架构的二进制放在 `bin/frida-server-<abi>`
    （如 `bin/frida-server-arm64`、`bin/frida-server-x86_64`），
    推送前查询设备 `ro.product.cpu.abi` 自动选择；
    没有对应文件时回退到默认查找的 `bin/frida-server`。
    """

    # 未显式配置时的查找顺序
    DEFAULT_LOCAL_CANDIDATES = (
        "bin/frida-server",
        "bin/frida-server.exe",
        "frida-server",
    )

    def __init__(self, device_serial: str = None,
                 local_binary: str = None,
                 remote_binary: str = "/data/local/tmp/frida-server") -> None:
        self.device_serial = device_serial or ""
        self.local_binary = local_binary or self._find_default_binary()
        self.remote_binary = remote_binary

    def _pick_serial(self) -> str:
        """与 MemoryBridge 共用设备选择规则，并在本实例固定选择结果。"""
        import subprocess

        adb = MemoryBridge._adb_executable()
        try:
            r = subprocess.run([adb, "devices"], capture_output=True, text=True,
                               timeout=10, encoding="utf-8", errors="replace")
        except Exception as e:
            raise MemoryBridgeError(f"adb devices 执行失败: {e}") from e
        ids = []
        for line in (r.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                ids.append(parts[0])

        picked = MemoryBridge._select_device_serial(self.device_serial, ids)
        if picked != self.device_serial:
            logger.info(f"[FridaServer] 唯一模拟器设备: {picked}")
        self.device_serial = picked
        return picked

    @classmethod
    def _find_default_binary(cls) -> str:
        """按默认位置找 frida-server，找不到返回 None（设备上已有则无需本地文件）。"""
        from pathlib import Path

        for rel in cls.DEFAULT_LOCAL_CANDIDATES:
            p = Path.cwd() / rel
            if p.exists():
                return str(p)
        return None
    def _adb_run(self, *args, timeout: int = 20) -> tuple[int, str]:
        import subprocess

        adb = MemoryBridge._adb_executable()
        # serial 为空时自动选一台，避免 "-s" 后面跟空串
        if not self.device_serial:
            self.device_serial = self._pick_serial()
            if self.device_serial:
                logger.info(f"[FridaServer] 自动选用设备: {self.device_serial}")
        cmd = [adb]
        if self.device_serial:
            cmd += ["-s", self.device_serial]
        cmd += list(args)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
        except Exception as e:
            logger.warning(f"[FridaServer] adb 执行失败 {args}: {e}")
            return -1, ""
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def _adb(self, *args, timeout: int = 20) -> str:
        _, out = self._adb_run(*args, timeout=timeout)
        return out

    def ensure_running(self) -> bool:
        """确保 frida-server 在设备上以 root 运行。"""
        self._pick_serial()
        if self._is_running():
            return True

        if not self._prepare_root():
            logger.error("[FridaServer] adb root 失败，无法启动 frida-server")
            return False

        if not self._is_installed():
            if not self._push():
                return False

        quoted = shlex.quote(self.remote_binary)
        self._adb("shell", f"chmod 755 {quoted}")
        self._adb("shell", f"nohup {quoted} -D > /data/local/tmp/frida.log 2>&1 &")

        import time
        for _ in range(10):
            time.sleep(0.5)
            if self._is_running():
                logger.info("[FridaServer] started")
                return True
        logger.error("[FridaServer] 启动失败，查看 /data/local/tmp/frida.log")
        return False

    def _is_running(self) -> bool:
        return "frida-server" in self._adb("shell", "ps -A | grep frida-server")

    def _is_installed(self) -> bool:
        quoted = shlex.quote(self.remote_binary)
        rc, out = self._adb_run("shell", f"ls {quoted}")
        return rc == 0 and bool(out.strip()) and "No such file" not in out

    def _prepare_root(self) -> bool:
        """确保 adb 以 root 身份工作。

        KernelSU / Magisk 环境下 `adb root` 常返回
        "adbd is already running as root"，这不代表失败——
        关键是最终 `whoami` 是否为 root。
        """
        import time

        out = self._adb("root")
        # 真正的失败信号（MuMu 等会明确报错）
        if "cannot run as root" in out or "not allowed" in out:
            logger.warning(f"[FridaServer] adb root 被拒: {out.strip()}")

        # 轮询等待 adbd 重启完成（KernelSU 下重启较慢，1.5s 常不够）
        for attempt in range(10):
            time.sleep(1.0)
            who = self._adb("shell", "whoami").strip()
            if who == "root":
                return True
            if attempt == 0:
                logger.info(f"[FridaServer] 等待 adbd root（当前 whoami={who!r}）")

        logger.error("[FridaServer] 无法获得 root 权限（whoami 始终不是 root）")
        return False

    def _device_abi(self) -> str:
        """查询设备主 ABI（arm64-v8a / x86_64 / armeabi-v7a ...）。失败返回空串。"""
        out = self._adb("shell", "getprop ro.product.cpu.abi").strip()
        # 过滤掉 adb 偶尔混入的警告行
        abi = out.splitlines()[-1].strip() if out else ""
        if abi and " " not in abi and ":" not in abi:
            return abi
        return ""

    @staticmethod
    def _abi_to_abi_tag(abi: str) -> str:
        """Android ABI 名 → frida 发布版后缀。"""
        return {
            "arm64-v8a": "arm64",
            "armeabi-v7a": "arm",
            "x86_64": "x86_64",
            "x86": "x86",
        }.get(abi, "")

    def _resolve_local_binary(self) -> str:
        """按设备 ABI 选择本地 frida-server。

        优先 `bin/frida-server-<abi_tag>`；不存在则回退到构造时确定的
        `self.local_binary`（默认查找的 bin/frida-server）。
        显式配置过 local_binary 时不自动换，尊重用户选择。
        """
        from pathlib import Path

        abi = self._device_abi()
        if abi:
            tag = self._abi_to_abi_tag(abi)
            if tag:
                cand = Path.cwd() / f"bin/frida-server-{tag}"
                if cand.exists():
                    logger.info(
                        f"[FridaServer] 设备 ABI={abi}，使用 {cand}")
                    return str(cand)
                logger.warning(
                    f"[FridaServer] 未找到 {cand}（ABI={abi}），"
                    f"回退默认 {self.local_binary}")
        return self.local_binary

    def _push(self) -> bool:
        local = self._resolve_local_binary()
        if not local:
            logger.error("[FridaServer] 未指定本地 frida-server 路径")
            return False
        from pathlib import Path

        if not Path(local).exists():
            logger.error(f"[FridaServer] 本地文件不存在: {local}")
            return False
        out = self._adb("push", local, self.remote_binary, timeout=120)
        ok = "1 file pushed" in out or "skipped" in out
        if not ok:
            logger.error(f"[FridaServer] push 失败: {out}")
        return ok
