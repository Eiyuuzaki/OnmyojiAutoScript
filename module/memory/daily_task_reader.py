# This Python file uses the following encoding: utf-8
"""每日/活动任务读取器：从游戏客户端读任务进度并自动判定完成。

数据来源（实测验证，见 probe/task_records_fields.txt）：
  Globals.player1.daily_task          → {任务id: {cur_times, score?}}
  com.data.cdata.daily_task.data[id]  → {dsc(名称), a_ui_title(标题), max_times(目标),
                                         total_scores(完成得分), type, gotoPanel}
  Globals.player1.monster_task        → 悬赏封印明细（fin=是否完成）
  Globals.player1.activity_task       → 活动面板任务（需游戏内打开过活动页，否则空）
  Globals.player1.serverWeekDay/serverTime → 服务器周几与时间

判定：cur_times >= max_times 即完成（与游戏内打勾一致）。
"""
from __future__ import annotations

import datetime
import uuid
from typing import Any

from module.logger import logger
from module.memory.bridge import MemoryBridge


class DailyTaskReader:
    """封装每日任务/悬赏封印的单次读取。"""

    def __init__(self, bridge: MemoryBridge) -> None:
        self.bridge = bridge

    @staticmethod
    def _var(prefix: str) -> str:
        return f'_{prefix}_{uuid.uuid4().hex[:10]}'

    def _run_json_block(self, body_lines: list[str], out_var: str) -> Any:
        head = ['import base64, json', f'{out_var} = None', '_res = {}']
        tail = [f"{out_var} = base64.b64encode("
                f"json.dumps(_res, ensure_ascii=False, default=str)"
                f".encode('utf-8', 'surrogatepass')).decode('ascii')"]
        self.bridge.exec('\n'.join(head + body_lines + tail))
        try:
            return self.bridge.eval_json(out_var)
        finally:
            try:
                self.bridge.exec(f'del {out_var}')
            except Exception:
                pass

    def read_tasks(self) -> dict:
        """读取每日任务 + 悬赏封印 + 活动任务。"""
        out_var = self._var('dt')
        body = [
            'import Globals',
            'import com.data.cdata.daily_task as _D',
            '_p = Globals.player1',
            # 每日任务
            'try:',
            '    _d = _p.daily_task or {}',
            '    _rows = []',
            '    for _k, _v in _d.items():',
            '        try:',
            '            _cfg = _D.data[int(_k)]',
            '            _get = (lambda n: _cfg.get(n)) if hasattr(_cfg, "get") else (lambda n: None)',
            '            _cur = int((_v or {}).get("cur_times", 0) or 0)',
            '            _max = int(_get("max_times") or 0)',
            '            _rows.append({',
            '                "id": int(_k),',
            '                "name": str(_get("dsc") or ""),',
            '                "title": str(_get("a_ui_title") or ""),',
            '                "cur": _cur,',
            '                "max": _max,',
            '                "score": int(_get("total_scores") or 0),',
            '                "type": str(_get("type") or ""),',
            '            })',
            '        except Exception:',
            '            continue',
            '    _res["daily"] = _rows',
            'except Exception as _e:',
            '    _res["daily"] = []',
            '    _res["daily_err"] = repr(_e)',
            # 悬赏封印明细
            'try:',
            '    _m = _p.monster_task or {}',
            '    _res["monster"] = [',
            '        {"id": str(k), "process": int((v or {}).get("process", 0) or 0),',
            '         "need": int((v or {}).get("need_val", 0) or 0),',
            '         "fin": bool((v or {}).get("fin")),',
            '         "type": (v or {}).get("type")}',
            '        for k, v in list(_m.items())[:10]]',
            'except Exception as _e:',
            '    _res["monster"] = []',
            '    _res["monster_err"] = repr(_e)',
            # 活动面板任务（游戏内打开过活动页才有）
            'try:',
            '    _a = _p.activity_task or {}',
            '    _ts = _a.get("tasks") or []',
            '    _res["activity"] = [str(x)[:200] for x in _ts[:20]]',
            'except Exception:',
            '    _res["activity"] = []',
            # 服务器时间/周几
            'try:',
            '    _res["server_week_day"] = int(getattr(_p, "serverWeekDay", 0) or 0)',
            '    _res["server_time"] = int(getattr(_p, "serverTime", 0) or 0)',
            'except Exception:',
            '    pass',
            # 当前参与的活动（activity_info id → cdata.activity 名称/起止）
            'try:',
            '    import com.data.cdata.activity as _A',
            '    _info = _p.activity_info or {}',
            '    _acts = []',
            '    for _k in _info.keys():',
            '        try:',
            '            _cfg = _A.data[int(_k)]',
            '            _acts.append({',
            '                "id": str(_k),',
            '                "name": str(_cfg.get("name") or ""),',
            '                "begin": str(_cfg.get("begin_time") or "")[:40],',
            '                "end": str(_cfg.get("end_time") or "")[:40],',
            '            })',
            '        except Exception:',
            '            continue',
            '    _res["current_activities"] = _acts',
            'except Exception as _e:',
            '    _res["current_activities"] = []',
            '    _res["acts_err"] = repr(_e)',
            # 阴阳寮
            'try:',
            '    _g = _p.guild_info or {}',
            '    _guild = {"name": str(_g.get("name") or ""), "lv": _g.get("lv"),',
            '              "duty": _g.get("duty")}',
            '    try:',
            '        _gym = _p.guild_gym_info or {}',
            '        _guild["gym_state"] = _gym.get("gym_state")',
            '        _guild["gym_left_challenge"] = _gym.get("day_left_challenge_times")',
            '    except Exception:',
            '        pass',
            '    try:',
            '        _house = _p.guild_house or {}',
            '        _guild["gift_bag_week_times"] = _house.get("guild_gift_bag_week_times")',
            '    except Exception:',
            '        pass',
            '    _res["guild"] = _guild',
            'except Exception:',
            '    _res["guild"] = {}',
            # 周常反推信号（斗技/协同/道馆/花合战/结界卡）
            'try:',
            '    _sig = {}',
            '    _sig["pvp_score"] = int(getattr(_p, "pvp_score", 0) or 0)',
            '    _sig["pvp_rank"] = int(getattr(_p, "pvp_rank", -1) or -1)',
            '    _sig["last_week_pvp_stage"] = int(getattr(_p, "last_week_pvp_stage", 0) or 0)',
            '    _sig["season_daily_win"] = int(getattr(_p, "season_pvp_daily_win", 0) or 0)',
            '    try:',
            '        _coop = (_p.pvp2v2_2022_data or {}).get("my_team_info") or {}',
            '        _sig["coop_play_times"] = int(_coop.get("play_times", 0) or 0)',
            '        _sig["coop_join_times"] = int(_coop.get("join_times", 0) or 0)',
            '        _sig["coop_total_win"] = int(_coop.get("total_win", 0) or 0)',
            '    except Exception:',
            '        pass',
            '    try:',
            '        _dojo = _p.dojo_info or {}',
            '        _sig["dojo_win"] = int(_dojo.get("win_times", 0) or 0)',
            '        _sig["dojo_lose"] = int(_dojo.get("lose_times", 0) or 0)',
            '        _sig["dojo_score"] = int(_dojo.get("dojo_pvpscore", 0) or 0)',
            '    except Exception:',
            '        pass',
            '    try:',
            '        _bp = _p.act_battle_pass or {}',
            '        _bp_lv = {}',
            '        for _k, _v in list(_bp.items())[:6]:',
            '            _bp_lv[str(_k)] = int((_v or {}).get("lv", 0) or 0)',
            '        _sig["battlepass_lv"] = _bp_lv',
            '    except Exception:',
            '        pass',
            '    try:',
            '        _sig["jiejie_cards"] = len(_p.myJiejieCardDataDict or {})',
            '    except Exception:',
            '        pass',
            '    _res["weekly_signals"] = _sig',
            'except Exception as _e:',
            '    _res["weekly_signals"] = {}',
            '    _res["signals_err"] = repr(_e)',
            # 进行中的活动时段（active_time_list：key → [[start,end], …]）
            'try:',
            '    _t = _p.active_time_list or {}',
            '    _now = int(getattr(_p, "serverTime", 0) or 0)',
            '    _live = []',
            '    for _k, _v in _t.items():',
            '        try:',
            '            for _seg in (_v or []):',
            '                if len(_seg) >= 2 and int(_seg[0]) <= _now <= int(_seg[1]):',
            '                    _live.append({"key": str(_k), "end": int(_seg[1])})',
            '                    break',
            '        except Exception:',
            '            continue',
            '    _live.sort(key=lambda x: x["end"])',
            '    _res["live_windows"] = _live[:30]',
            'except Exception:',
            '    _res["live_windows"] = []',
        ]
        raw = self._run_json_block(body, out_var)

        daily = []
        for row in raw.get('daily') or []:
            cur = int(row.get('cur') or 0)
            need = int(row.get('max') or 0)
            daily.append({
                'id': row.get('id'),
                'name': row.get('name') or row.get('title') or f'任务 {row.get("id")}',
                'title': row.get('title') or '',
                'cur': cur,
                'max': need,
                'score': int(row.get('score') or 0),
                'done': need > 0 and cur >= need,
                'progress_text': f'{cur}/{need}' if need else str(cur),
            })
        # 已完成的排后面？保持游戏内 sort：按完成状态 + 名称
        daily.sort(key=lambda x: (x['done'], x['id']))

        monster = raw.get('monster') or []
        st = int(raw.get('server_time') or 0)
        live = raw.get('live_windows') or []
        for w in live:
            end = int(w.get('end') or 0)
            w['end_text'] = (datetime.datetime.fromtimestamp(end)
                             .strftime('%H:%M') if end else '')
        return {
            'weekly_signals': raw.get('weekly_signals') or {},
            'current_activities': raw.get('current_activities') or [],
            'guild': raw.get('guild') or {},
            'live_windows': live,
            'daily': daily,
            'daily_done': sum(1 for x in daily if x['done']),
            'daily_total': len(daily),
            'monster': monster,
            'monster_done': sum(1 for x in monster if x.get('fin')),
            'activity': raw.get('activity') or [],
            'activity_available': bool(raw.get('activity')),
            'server_week_day': int(raw.get('server_week_day') or 0),
            'server_time_text': (datetime.datetime.fromtimestamp(st)
                                 .strftime('%Y-%m-%d %H:%M:%S') if st else ''),
        }