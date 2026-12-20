# LESSONS.md — OAS 主线高危教训

> **晋升规则**：同一类教训在不同日期重复出现 **3 次** 时，必须升级为**硬规范或自动化守卫测试**（写进测试/CI/断言），不得只停留在本文档。

本文件记录 **PR #1（上游补丁向 main 移植，提交 e49dec78，2026-12-20）** 期间**已验证**的高危事实。
每条给出「规则 / 原因 / 证据（源码路径） / 出现日期」。改动相关代码前请逐条核对；行号会漂移，以符号与内容为准。

---

## 1. `server.py` 默认必须监听 `0.0.0.0`，不得因 Password 为空改回 `127.0.0.1`
- **规则**：保持 `host` 默认 `0.0.0.0`；端口解析保留非法值回退 `22270`。禁止“密码为空就强制绑 `127.0.0.1`”的改动。
- **原因**：main 的 OASX 局域网配对依赖 `AuthMiddleware` 的**令牌鉴权**（非 `PasswordMiddleware`）。绑 `127.0.0.1` 会切断局域网客户端连接；`Password` 是否为空与鉴权方式无关。
- **证据**：`server.py:90` `host = args.host or State.deploy_config.WebuiHost or "0.0.0.0"`；`server.py:91-95` `int(WebuiPort) or 22270` 且异常回退 `22270`；`module/server/app.py:75` `app.add_middleware(AuthMiddleware)`；`module/server/auth_middleware.py:229` `class AuthMiddleware`；全仓无 `PasswordMiddleware`。
- **出现日期**：2026-12-20

## 2. `module/config/config.py` 已无 `del_cached_property`；重载配置须调用 `self._reload_config()`
- **规则**：任何需要“重载配置”的分支（断网保持、等待等）一律调用 `self._reload_config()`，不要再用 `del_cached_property(self, 'config')`。
- **原因**：main 的 `config.py` 已移除 `del_cached_property`，旧写法会抛 `NameError`；`_reload_config()` 在清缓存的同时同步设备持有的配置，避免“任务读新配置、设备仍用旧配置”。
- **证据**：`module/config/config.py:10` `from cached_property import cached_property`、`:130` `@cached_property`，**无** `del_cached_property`；`script.py:93` `def _reload_config(self)`（`:95` pop `config`、`:99` 同步 `device.config`）；调用点 `script.py:386,394,872,903,923,927`；`script.py:862` 仅剩注释掉的旧写法。
- **出现日期**：2026-12-20

## 3. 移植上游补丁必须静态+运行检查隐式缺失导入
- **规则**：移植后对每个改动文件做静态导入核对，并实际运行相关任务/测试；不能只看 diff 就判定成功。
- **原因**：上游补丁可能引用本仓未导入的名字，语法能过但运行即 `NameError`。本次已发现两例：`monotonic` 与 `shutil`。
- **证据**：`tasks/Orochi/script_task.py:5` `from time import monotonic, sleep`（使用于 `:45,173,239,296,359`）；`tasks/AutoCheckinBigGod/script_task.py:11` `import shutil`（`:395` `shutil.copyfileobj`）。
- **出现日期**：2026-12-20

## 4. `module/server/script_process.py` 异常停机须保留“单次 WARNING 上报 + 非零退出”
- **规则**：子进程因 `scheduler_state == 'error'` 异常停机时，必须保留**单次 WARNING 状态上报**与**非零退出码**。
- **原因**：异常退出若静默或误报成功，看门狗（`coroutine_watchdog`）与 GUI 无法区分“正常结束”与“错误停机”，导致不自动重启或状态误判；重复上报 WARNING 也会污染状态。
- **证据**：`module/server/script_process.py:501-505`：`if getattr(script, 'scheduler_state', None) == 'error':` → `logger.error(...)` → `state_queue.put({"state": ScriptState.WARNING})`（仅一次）→ `time.sleep(0.1)` → `exit(-1)`；看门狗见 `:333` `coroutine_watchdog`。
- **出现日期**：2026-12-20

## 5. `GeneralInvite` 必须保留 main 既有的 `I_FLAG_2_ON` 检测与 `interval=1` 调整
- **规则**：`general_invite.py` 的标签页检测必须保留 main 既有的 `I_FLAG_2_ON` 检测分支与 `interval=1` 点击节流，不得被上游旧实现覆盖。
- **原因**：上游旧逻辑与 main 的 UI 交互节奏不同；覆盖会退回旧的错误检测/过快点击，导致邀请流程卡住或误判。
- **证据**：`tasks/Component/GeneralInvite/general_invite.py:397` `if self.appear(self.I_FLAG_2_ON):`；`:401` `appear_then_click(self.I_FLAG_2_OFF, interval=1)`；同构分支 `:394,404,411` 均为 `interval=1`。
- **出现日期**：2026-12-20
