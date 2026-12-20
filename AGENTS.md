# AGENTS.md — OnmyojiAutoScript (OAS) 主线

> 薄入口。开始改代码前，**必读同目录 [LESSONS.md](LESSONS.md)** 的高危教训。
> 事实查代码，不查旧文档；命令以本仓实测为准。

## 仓库定位
- 本仓为 **OASX 适配主线**：在开源 OAS 基础上为 OASX 客户端（Windows/Android）做联调与适配。
- 与上游 `nearaura/OnmyojiAutoScript` 的 `dev` 分支**无共同提交历史**（`git merge-base main upstream/dev` 返回非零，无共同祖先）。
- 因此**不可直接 merge / cherry-pick 上游 PR**；上游补丁一律**按模块手工移植**并逐处静态+运行验证。

## 真相源（关键目录）
- 服务入口：`server.py`（监听地址/端口）、`module/server/app.py`（FastAPI 与中间件装配）
- 任务契约：`tasks/<TaskName>/script_task.py`，`class ScriptTask` + `run()`，结束时 `raise TaskEnd`
- 配置：`module/config/config.py`、`module/config/config_model.py`
- 调度子进程：`module/server/script_process.py`
- 测试：`tests/`（按模块）与 `tasks/**/*_test.py`

## 测试（仓库实测可用）
- 解释器：仓库自带 `toolkit/python.exe`（Python 3.10），不要用系统 Python。
- 全量：
  `toolkit/python.exe -m pytest tests tasks --import-mode=importlib`
  - **必须加 `--import-mode=importlib`**：`tests/` 下多个同名测试文件（如 `test_script_task.py`、`test_upstream_sync.py`）在默认 `prepend` 模式下会 `import file mismatch`，收集中断。
  - 裸跑 `python -m pytest` 在本机不可靠，请用上面显式范围。
- 已知基线（main @ e49dec78，本机）：约 `376 passed, 1 skipped`，另有 3 项环境相关的进程/时序用例既有失败（如 `tests/module/server/test_update_execution.py`）。**纯文档改动不得改变该结果。**

## 红线（务必遵守）
- **不要触碰兄弟仓 OASX**（同级 `OASX` 仓库），本仓任务只改 OAS。
- **不要改 `config/*.json`、`auth.json`** 等个人运行配置，也不要提交它们。
- 删除/覆盖/推送/发布/重启/改权限/改网络等不可逆动作，先停下说明并等确认。
- 文档内不写内网地址、账号、密钥、本机绝对路径。
- 改动只覆盖任务范围；不删测试、不放宽断言。

## 动手前
1. 先读 [LESSONS.md](LESSONS.md)。
2. 核对真实命令与源码符号（行号会漂移，以符号/内容为准），不凭记忆猜。
