# This Python file uses the following encoding: utf-8
"""结界寄养提醒：复用 OAS 本家的 onepush 通知（script.error.notify_config）。

数据源（实测验证）：player1.recordparam.lbc.reward_t = 最近一次寄养时刻。
成熟时间 = reward_t + 卡周期（6/8/12 小时，用户在设置里选）。

通知：module/notify/notify.py 的 Notifier（onepush，16 种渠道：
gocqhttp/Server酱/PushPlus/Bark/Qmsg/Telegram/钉钉/企业微信/SMTP/自定义…）。
配置存 OAS 脚本配置 script.error.notify_enable + notify_config，由 OASX 设置页读写。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from module.config.atomicwrites import atomic_write
from module.logger import logger
from module.notify.notify import Notifier, SUPPORTED_PROVIDERS, custom_notifications_enabled

notify_app = APIRouter()

STATE_PATH = Path.cwd() / 'log' / 'notify_state.json'

_lock = threading.RLock()


def _read_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _write_state(data: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(STATE_PATH, overwrite=True, encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)


def _config_wrapper(script_name: str):
    from module.server.main_manager import mm
    return mm.config_cache(script_name)


def _default_script_name(script: str | None = None) -> str:
    """解析默认脚本名：显式参数 → notify_state 保存的 script → 首个配置 → oas1。"""
    if script and script.strip():
        return script.strip()
    saved = str(_read_state().get('script') or '').strip()
    if saved:
        return saved
    try:
        from module.server.config_manager import ConfigManager
        names = ConfigManager.all_script_files()
        if 'oas1' in names:
            return 'oas1'
        if names:
            return names[0]
    except Exception:
        pass
    return 'oas1'


def _notifier_of(script_name: str) -> Notifier:
    """按本家配置构建 Notifier（enable 由 notify_enable 决定）。"""
    wrapper = _config_wrapper(script_name)
    error = wrapper.model.script.error
    notifier = Notifier(error.notify_config, enable=error.notify_enable)
    notifier.config_name = wrapper.config_name.upper()
    return notifier


@notify_app.get('/notify/config')
def read_config(script: str = '') -> dict:
    target = _default_script_name(script)
    error = _config_wrapper(target).model.script.error
    return {
        'success': True,
        'notify_enable': error.notify_enable,
        'notify_config': error.notify_config,
        'cycle_hours': int(_read_state().get('cycle_hours') or 6),
        'manual_card_type': _manual_card_type(),
        'auto_card_type': _read_oas_card_type(target),
    }


class NotifyConfigBody(BaseModel):
    notify_enable: bool = False
    provider: str = 'null'
    params: dict[str, Any] | None = None
    cycle_hours: int = 6
    manual_card_type: str | None = None


@notify_app.put('/notify/config')
def write_config(script: str = '', body: NotifyConfigBody = None) -> dict:
    if body is None:
        return {'success': False, 'error': '缺少请求体'}
    target = _default_script_name(script)
    params = body.params or {}
    if 'provider' in params:
        raise HTTPException(400, '通知参数不能指定渠道')
    if body.provider in ('', 'null'):
        config_yaml = 'provider: null'
    else:
        if body.provider not in SUPPORTED_PROVIDERS:
            raise HTTPException(400, '不支持的通知渠道')
        if body.notify_enable and body.provider == 'custom' and not custom_notifications_enabled():
            raise HTTPException(403, '后端未开启自定义通知')
        cfg = {'provider': body.provider}
        cfg.update({k: v for k, v in params.items() if v not in (None, '')})
        config_yaml = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)
    wrapper = _config_wrapper(target)
    with wrapper.transaction():
        wrapper.reload()
        error = wrapper.model.script.error
        error.notify_enable = body.notify_enable
        error.notify_config = config_yaml
        wrapper.save()
    with _lock:
        state = _read_state()
        state['script'] = target
        state['cycle_hours'] = max(1, min(48, int(body.cycle_hours or 6)))
        if body.manual_card_type is not None:
            state['manual_card_type'] = body.manual_card_type
        _write_state(state)
    logger.info(f'[notify] 配置已更新 enable={body.notify_enable} '
                f'provider={body.provider}')
    return {'success': True}


@notify_app.get('/notify/providers')
def list_providers() -> dict:
    """onepush 全部渠道及参数说明（供设置页动态生成字段）。"""
    from onepush import get_notifier
    import onepush.providers as _p
    import pkgutil
    out = {}
    for m in pkgutil.iter_modules(_p.__path__):
        name = m.name
        try:
            nt = get_notifier(name)
            out[name] = {
                'required': list(nt.params.get('required') or []),
                'optional': list(nt.params.get('optional') or []),
            }
        except Exception:
            continue
    return {'success': True, 'providers': out}


@notify_app.post('/notify/test')
def test_notify(script: str = '') -> dict:
    notifier = _notifier_of(_default_script_name(script))
    if not notifier.enable:
        return {'success': False, 'result': '通知未启用（notify_enable=false）'}
    ok = notifier.push(title='【OASX】通知测试',
                       content='如果你看到这条消息，说明通知渠道配置成功。')
    return {'success': bool(ok), 'result': '已发送' if ok else '发送失败，详见后端日志'}


_FOSTER_BODY = [
    "import sys, time",
    "import datetime as _dt",
    "_p = __import__('Globals').player1",
    "_res['now'] = int(time.time())",
    "try:",
    "    _so = getattr(_p, 'set_other', None)",
    "    if isinstance(_so, dict) and _so:",
    "        _t = int(float(_so.get('t') or 0))",
    "        _item = _so.get('card_item')",
    "        _DC = sys.modules.get('DynamicConfigData')",
    "        _dcmod = getattr(_DC, 'DATA_CONSTANT', None) if _DC else None",
    "        _const = (_dcmod.data.get(643) or {}) if _dcmod else {}",
    "        _hours = (_const.get('value') or [6])[0]",
    "        try:",
    "            _hours = int(float(_hours))",
    "        except Exception:",
    "            _hours = 6",
    "        _end = _t + _hours * 3600",
    "        _res['foster'] = {'t': _t, 'start_text': _dt.datetime.fromtimestamp(_t).strftime('%H:%M:%S'), 'end_text': _dt.datetime.fromtimestamp(_end).strftime('%H:%M:%S'), 'hours': _hours, 'card_item': str(_item), 'remaining': max(0, _end - int(time.time()))}",
    "    else:",
    "        _res['foster'] = {'active': False}",
    "except Exception as e:",
    "    _res['foster'] = {'error': repr(e)[:150]}",
    "try:",
    "    import module.guild.GuildLogic as _GL",
    "    _lbs = getattr(_GL, 'lbs_info', None)",
    "    _slots = None",
    "    if _lbs is not None:",
    "        _slots = _lbs.get('ls_cards') if hasattr(_lbs, 'get') else getattr(_lbs, 'ls_cards', None)",
    "    _res['ls_cards'] = str(_slots)[:400]",
    "    if isinstance(_slots, (list, tuple)) and _slots:",
    "        _slot = _slots[0]",
    "        _card_id = _slot[0] if isinstance(_slot, (list, tuple)) and len(_slot) >= 2 else None",
    "        _start = int(float(_slot[1])) if _card_id is not None and len(_slot) >= 2 else 0",
    "        _cards = _p.myJiejieCardDataDict or {}",
    "        _card = _cards.get(_card_id)",
    "        if _card is not None:",
    "            _hours = int(float(getattr(_card, 'totalTime', 0) or 0))",
    "            _item = str(getattr(_card, 'itemid', ''))",
    "            _end = _start + _hours * 3600",
    "            _res['own'] = {'itemid': _item, 'hours': _hours, 'start_text': _dt.datetime.fromtimestamp(_start).strftime('%H:%M:%S'), 'end_text': _dt.datetime.fromtimestamp(_end).strftime('%H:%M:%S'), 'remaining': max(0, _end - int(time.time()))}",
    "        else:",
    "            _res['own'] = {'unknown': True}",
    "    elif _slots is not None:",
    "        _res['own'] = {'empty': True, 'active': False}",
    "    else:",
    "        _res['own'] = {'unknown': True}",
    "except Exception as e:",
    "    _res['own'] = {'error': repr(e)[:200]}",
    "try:",
    "    import com.data.cdata.JJCard as _J",
    "    _names = {}",
    "    for _k in list(_J.data.keys()):",
    "        try:",
    "            _nm = str(_J.data[_k].get('name') or '')",
    "            if any(x in _nm for x in ('斗鱼', '太鼓', '太阴', '伞室内')):",
    "                _names[str(_k)] = _nm + '/' + str(_J.data[_k].get('star') or '') + '星'",
    "        except Exception:",
    "            continue",
    "    _res['card_names'] = _names",
    "except Exception:",
    "    _res['card_names'] = {}",
]


def _read_foster_full(bridge) -> dict | None:
    """读寄养(set_other+常量643)与自结界卡(GuildLogic.lbs_info)，含卡名映射。"""
    for _ in range(2):
        try:
            data = bridge.eval_json_block(_FOSTER_BODY, prefix='foster')
            if isinstance(data, dict):
                return data
        except Exception as exc:
            logger.warning(f'[notify] 寄养读取失败: {exc}'[:160])
        time.sleep(1)
    return None


def _read_oas_card_type(script_name: str) -> str:
    """仅当 OAS 自动寄养（KekkaiActivation 调度器）启用时，返回其配置的卡类型。

    手动寄养的用户放什么卡我们读不到（寄养槽是懒加载数据），
    此时绝不拿 OAS 配置充数——那会显示错误信息。
    """
    try:
        wrapper = _config_wrapper(script_name)
        ka = wrapper.model.kekkai_activation
        sched = ka.scheduler
        if not getattr(sched, 'enable', False):
            return ''  # OAS 自动寄养未启用 → 不显示卡类型
        ac = ka.activation_config
        raw = str(getattr(ac, 'card_type', '') or '')
        value = raw.split('.')[-1] if '.' in raw else raw
        if 'FISH' in value.upper():
            return '斗鱼'
        if 'TAIKO' in value.upper():
            return '太鼓'
        return value or ''
    except Exception as exc:
        logger.warning(f'[notify] card_type 读取失败: {exc}'[:120])
        return ''


def _manual_card_type() -> str:
    """用户在设置页手动选择的寄养卡类型（手动寄养时客户端读不到）。"""
    return str(_read_state().get('manual_card_type') or '')


def _read_reward_t(bridge) -> int | None:
    """读 recordparam.lbc.reward_t（最近一次寄养时刻）。"""
    expr = ('str(int((((getattr(__import__("Globals").player1,'
            ' "recordparam", None) or {}).get("lbc") or {}).get("reward_t", 0)) or 0))')
    for _ in range(3):
        try:
            out = bridge.eval(expr)
            logger.info(f'[notify] reward_t raw = {out!r}'[:180])
            if out and out != '__ERR__' and out != 'None':
                return int(float(out))
        except Exception as exc:
            logger.warning(f'[notify] reward_t 读取失败: {exc}'[:160])
        time.sleep(1)
    return None


def _foster_check_once() -> None:
    """单轮检查：到期则用本家 Notifier 推送。"""
    cfg_script = _default_script_name()
    try:
        from module.server.activity_router import _ensure_bridge
        bridge = _ensure_bridge(cfg_script)
        reward_t = _read_reward_t(bridge)
        if not reward_t:
            return
        state = _read_state()
        cycle_hours = max(1, min(48, int(state.get('cycle_hours') or 6)))
        harvest = reward_t + cycle_hours * 3600
        if time.time() < harvest:
            return
        key = f'{cfg_script}:{reward_t}'
        if state.get('notified') == key:
            return
        notifier = _notifier_of(cfg_script)
        if not notifier.enable:
            return
        card_type = _read_oas_card_type(cfg_script)
        ok = notifier.push(
            title='【OASX】结界寄养已成熟',
            content=f'调度器 {cfg_script} 的结界卡（{card_type or "结界卡"}）已到 '
                    f'{datetime.fromtimestamp(harvest):%H:%M}，快去收取！')
        logger.info(f'[notify] 寄养成熟推送 {cfg_script}: {ok}')
        if not ok:
            return
        with _lock:
            state = _read_state()
            state['notified'] = key
            state['notified_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            _write_state(state)
    except Exception as exc:
        logger.warning(f'[notify] 寄养检查失败: {exc}'[:160])


def _foster_loop() -> None:
    while not _stop_event.is_set():
        try:
            _foster_check_once()
        except Exception as exc:
            logger.warning(f'[notify] 循环异常: {exc}'[:160])
        _stop_event.wait(60)


_stop_event = threading.Event()
_start_lock = threading.Lock()
_thread: threading.Thread | None = None


def ensure_foster_loop() -> None:
    global _thread
    with _start_lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop_event.clear()
        thread = threading.Thread(target=_foster_loop, daemon=True,
                                  name='foster-notify')
        _thread = thread
        try:
            thread.start()
        except Exception:
            _thread = None
            _stop_event.set()
            raise


def stop_foster_loop(timeout: float = 5) -> bool:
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


@notify_app.api_route('/notify/foster/refresh', methods=['GET', 'POST'])
def foster_refresh(script: str = '') -> dict:
    """OASX 页面刷新时调用：读一次当前寄养状态（含剩余时间）。"""
    from module.server.activity_router import _ensure_bridge

    config_name = _default_script_name(script)
    try:
        bridge = _ensure_bridge(config_name)
        data = _read_foster_full(bridge)
        if not data:
            return {'success': False, 'error': '读取失败（需要游戏运行且已进主界面）'}
        try:
            notifier = _notifier_of(config_name)
            notify_enabled = notifier.enable
        except Exception:
            notify_enabled = False
        manual = _manual_card_type()
        auto = _read_oas_card_type(config_name)
        names = data.get('card_names') or {}
        for slot in ('foster', 'own'):
            slot_data = data.get(slot)
            if isinstance(slot_data, dict) and slot_data.get('card_item'):
                item = str(slot_data['card_item'])
                if item in names:
                    slot_data['card_name'] = names[item]
        from module.server.activity_router import _read_live_role
        live = _read_live_role(bridge)
        return {
            'success': True,
            'config_name': config_name,
            'foster': data.get('foster'),
            'own': data.get('own'),
            'card_names': names,
            'notify_enabled': notify_enabled,
            'card_type': auto or manual,
            'card_type_source': 'oas' if auto else ('manual' if manual else ''),
            'live_role': live,
        }
    except Exception as exc:
        from module.server.activity_router import DeviceOfflineError
        if isinstance(exc, DeviceOfflineError):
            return {'success': False,
                    'error': '模拟器离线——启动模拟器后自动恢复'}
        return {'success': False, 'error': f'读取失败：{exc}'[:160]}
