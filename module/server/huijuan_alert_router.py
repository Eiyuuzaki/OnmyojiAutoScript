# This Python file uses the following encoding: utf-8
"""绘卷进度提醒：区服卷进度达到阈值（默认 90%）时经本家通知渠道推送 QQ。

复用三块现成设施：
  * huijuan_router.huijuan_board()   读棋盘（带 20s 缓存与 stale-while-revalidate）
  * notify_router._notifier_of()     onepush 通知渠道（gocqhttp/Qmsg/Server酱…，
    与寄养提醒共用同一份 notify_config，渠道在 OASX 设置页配置）
  * notify_router 的状态文件         log/notify_state.json（追加 huijuan_alert 节）

去重口径：每期(issue)每卷(scroll_id)只提醒一次——90% 后进度只会继续涨，
重复提醒没有意义；换期后自动清理旧 key。
活动期校验：end_text 能解析且已过期 → 视为上期遗留，不再提醒。

设计成 60s 轻量 tick + 可配置轮询间隔（默认 600s）：内存读一次 3.5s+，
进度涨得慢，10 分钟粒度足够；force=False 复用页面缓存，不额外打扰游戏。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from module.base.path_safety import validate_component
from module.logger import logger

from module.server.huijuan_router import huijuan_board
from module.server.notify_router import _notifier_of, _read_state, _write_state, _lock

alert_app = APIRouter(tags=['huijuan-alert'])

DEFAULT_SCRIPT = 'oas1'
DEFAULT_THRESHOLD = 90
DEFAULT_INTERVAL = 600          # 秒；轮询间隔
MIN_INTERVAL = 300              # 内存读太贵，不低于 5 分钟
TICK_SECONDS = 60               # 主循环 tick 粒度

_DATE_FORMATS = ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d')


def _end_in_future(end_text: Any) -> bool:
    """活动截止时间在将来 → True；解析不了 → True（不拦提醒）。"""
    text = str(end_text or '').strip()
    if not text:
        return True
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt) > datetime.now()
        except ValueError:
            continue
    return True


def _alert_state() -> dict:
    """读 huijuan_alert 节，缺省补全。"""
    state = _read_state()
    alert = state.get('huijuan_alert') or {}
    alert.setdefault('script', DEFAULT_SCRIPT)
    alert.setdefault('enabled', False)
    alert.setdefault('threshold', DEFAULT_THRESHOLD)
    alert.setdefault('interval_seconds', DEFAULT_INTERVAL)
    alert.setdefault('notified', {})       # {"<issue>:<scroll_id>": ts}
    return alert


def _save_alert_state(alert: dict) -> None:
    with _lock:
        state = _read_state()
        state['huijuan_alert'] = alert
        _write_state(state)


def _update_alert_runtime(**runtime_fields) -> None:
    """只合并后台轮询运行时状态，避免覆盖并发提交的用户配置变更。"""
    with _lock:
        state = _read_state()
        current = state.get('huijuan_alert') or {}
        current.setdefault('script', DEFAULT_SCRIPT)
        current.setdefault('enabled', False)
        current.setdefault('threshold', DEFAULT_THRESHOLD)
        current.setdefault('interval_seconds', DEFAULT_INTERVAL)
        current.setdefault('notified', {})
        for key, value in runtime_fields.items():
            current[key] = value
        state['huijuan_alert'] = current
        _write_state(state)


@alert_app.get('/huijuan/alert/config')
def read_alert_config() -> dict:
    alert = _alert_state()
    return {
        'success': True,
        'script': alert['script'],
        'enabled': alert['enabled'],
        'threshold': alert['threshold'],
        'interval_seconds': alert['interval_seconds'],
        'notified': alert['notified'],
        'last_poll': alert.get('last_poll') or None,
        'last_alert': alert.get('last_alert') or None,
    }


class AlertConfigBody(BaseModel):
    enabled: bool = False
    threshold: int = DEFAULT_THRESHOLD
    interval_seconds: int = DEFAULT_INTERVAL
    script: str = DEFAULT_SCRIPT


@alert_app.put('/huijuan/alert/config')
def write_alert_config(body: AlertConfigBody) -> dict:
    threshold = min(99, max(50, int(body.threshold)))
    interval = min(3600, max(MIN_INTERVAL, int(body.interval_seconds)))
    script = validate_component((body.script or DEFAULT_SCRIPT).strip() or DEFAULT_SCRIPT, field='script')
    with _lock:
        alert = _alert_state()
        alert.update(enabled=bool(body.enabled), threshold=threshold,
                     interval_seconds=interval, script=script)
        state = _read_state()
        state['huijuan_alert'] = alert
        _write_state(state)
    logger.info(f'[huijuan-alert] 配置更新 enabled={alert["enabled"]} '
                f'threshold={threshold} interval={interval}s script={script}')
    return read_alert_config()


@alert_app.post('/huijuan/alert/test')
def test_alert() -> dict:
    """走与真实提醒完全相同的链路发一条测试消息。"""
    alert = _alert_state()
    notifier = _notifier_of(alert['script'])
    if not notifier.enable:
        return {'success': False,
                'result': '通知未启用——先在设置页打开通知开关并配置渠道（gocqhttp/Qmsg）'}
    ok = notifier.push(
        title='【OASX】绘卷进度提醒·测试',
        content='这是一条测试消息。绘卷进度达到阈值时会以相同格式推送。')
    return {'success': bool(ok), 'result': '已发送' if ok else '发送失败，详见后端日志'}


def _notify_once(alert: dict, issue: int, scroll: dict, index: int) -> bool:
    """给单卷发提醒；返回是否成功。"""
    try:
        notifier = _notifier_of(alert['script'])
        if not notifier.enable:
            logger.info('[huijuan-alert] 通知渠道未启用，跳过推送')
            return False
        name = scroll.get('name') or f"绘卷 {scroll.get('id')}"
        percent = float(scroll.get('percent') or 0)
        score = int(scroll.get('score') or 0)
        ok = notifier.push(
            title=f'【OASX】绘卷《{name}》进度已达 {alert["threshold"]}%',
            content=(f'区服进度 {percent:.1f}%（总分 {score:,}），'
                     f'本期第 {index} 卷，'
                     f'活动截止 {scroll.get("end_text") or "未知"}。'
                     f'快去看看要不要冲榜！'))
        logger.info(f'[huijuan-alert] 推送 {issue}:{scroll.get("id")} → {ok}')
        return bool(ok)
    except Exception as exc:
        logger.warning(f'[huijuan-alert] 推送失败: {exc}'[:160])
        return False


def _check_once() -> None:
    """单轮：读棋盘 → 找未满且过阈值的卷 → 每期每卷推一次。"""
    alert = _alert_state()
    if not alert['enabled']:
        return

    # 轮询间隔控制：距上次读板不够久就先不读（内存读太贵）
    last_poll = alert.get('last_poll') or 0
    if time.time() - float(last_poll) < alert['interval_seconds']:
        return

    script = alert['script']
    try:
        board = huijuan_board(script, force=False)
    except Exception as exc:
        logger.warning(f'[huijuan-alert] 读板失败: {exc}'[:160])
        _update_alert_runtime(last_poll=time.time())  # 失败也计一次，避免密集重试
        return
    poll_ts = time.time()

    if not board.get('success'):
        # 游戏没开/桥接失败：如实记录，等下一轮（轮询而已，不打扰）
        logger.info(f'[huijuan-alert] 棋盘不可读: {board.get("error")}'[:160])
        _update_alert_runtime(last_poll=poll_ts)
        return

    issue = int(board.get('issue') or 0)
    notified: dict[str, float] = dict(alert['notified'])
    # 换期 → 清掉上期的去重 key（键以 "issue:" 开头）
    stale = [k for k in notified if not k.startswith(f'{issue}:')]
    for k in stale:
        notified.pop(k, None)

    fired = False
    for index, scroll in enumerate(board.get('scrolls') or [], start=1):
        try:
            percent = float(scroll.get('percent') or 0)
        except (TypeError, ValueError):
            continue
        if scroll.get('finished') or percent < alert['threshold']:
            continue
        if not _end_in_future(scroll.get('end_text')):
            continue      # 活动已结束的遗留数值，不提醒
        key = f'{issue}:{scroll.get("id")}'
        if key in notified:
            continue
        if _notify_once(alert, issue, scroll, index):
            notified[key] = time.time()
            fired = True

    updates: dict[str, Any] = {'last_poll': poll_ts, 'notified': notified}
    if fired:
        updates['last_alert'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    _update_alert_runtime(**updates)


def _loop() -> None:
    logger.info('[huijuan-alert] 后台轮询线程启动')
    while not _stop_event.is_set():
        try:
            _check_once()
        except Exception as exc:
            logger.warning(f'[huijuan-alert] 循环异常: {exc}'[:160])
        _stop_event.wait(TICK_SECONDS)


_stop_event = threading.Event()
_start_lock = threading.Lock()
_thread: threading.Thread | None = None


def ensure_huijuan_alert_loop() -> None:
    global _thread
    with _start_lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop_event.clear()
        thread = threading.Thread(target=_loop, daemon=True,
                                  name='huijuan-alert')
        _thread = thread
        try:
            thread.start()
        except Exception:
            _thread = None
            _stop_event.set()
            raise


def stop_huijuan_alert_loop(timeout: float = 5) -> bool:
    global _thread
    with _start_lock:
        thread = _thread
        _stop_event.set()
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(timeout)
        if thread.is_alive():
            return False
        _thread = None
        return True
