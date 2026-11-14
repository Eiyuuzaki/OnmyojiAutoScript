# This Python file uses the following encoding: utf-8
"""绘卷棋盘读取器：通过内存桥读游戏客户端缓存的区服绘卷数据。

数据来源（实测验证，见 docs/绘卷实现说明.md）：
  ui.huijuan.HuiJuanPanel.HuiJuanInfoMgr.instance()
    .serverInfo      → {绘卷id: {score: 区服总分, finish_time: 满卷时间戳}}
    .unlockDonation  → 解锁门槛（进度分母）
    .hero_paint_dict → {hero_id: [奖励档位配置…]}（issue/img/score_reward/rank_reward）
    .selfInfo/.rankInfo → 活动期自己的积分与排名（活动外为空）

**一个账号只能看到自己所在区服的棋盘**：客户端本来只拉取当前登录服的数据。
"""
from __future__ import annotations

import datetime
import json
import uuid
from pathlib import Path
from typing import Any

from module.logger import logger
from module.memory.bridge import MemoryBridge

# 游戏侧缓存字段（实测路径见模块文档）
_GAME_PATH = 'ui.huijuan.HuiJuanPanel.HuiJuanInfoMgr.instance()'


class HuijuanReader:
    """封装绘卷棋盘的单次读取。"""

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
        code = '\n'.join(head + body_lines + tail)
        self.bridge.exec(code)
        try:
            return self.bridge.eval_json(out_var)
        finally:
            try:
                self.bridge.exec(f'del {out_var}')
            except Exception:
                pass

    # ---------------------------------------------------------------- 读取
    def read_board(self) -> dict:
        """读取绘卷棋盘快照。

        Returns:
            {
              'issue': 期数, 'threshold': 解锁门槛,
              'scrolls': [{id, score, percent, finished, finish_time, finish_time_text}],
              'hero_paint': {hero_id: {issue, img, score_reward, rank_reward}},
              'self': selfInfo 原始字典（活动外为空 {}）,
              'rank': rankInfo 前 20 条（活动外为 []）,
              'active': 是否有未满卷（活动期判定）,
            }
        """
        out_var = self._var('hj')
        body = [
            'import ui.huijuan',          # 游戏 __main__ 里未预导入，必须先 import
            f'_inst = {_GAME_PATH}',
            'try:',
            '    _res["issue"] = int(_inst.get_cur_issue() or 0)',
            'except Exception:',
            '    _res["issue"] = 0',
            'try:',
            '    _res["threshold"] = int(getattr(_inst, "unlockDonation", 0) or 0)',
            'except Exception:',
            '    _res["threshold"] = 0',
            # 区服棋盘
            'try:',
            '    _rows = []',
            '    for _sid, _info in (getattr(_inst, "serverInfo", {}) or {}).items():',
            '        _sc = int(_info.get("score", 0) or 0)',
            '        _ft = int(_info.get("finish_time", 0) or 0)',
            '        _rows.append({"id": str(_sid), "score": _sc, "finish_time": _ft})',
            '    _res["scrolls"] = _rows',
            'except Exception as _e:',
            '    _res["scrolls"] = []',
            '    _res["scrolls_err"] = repr(_e)',
            # 绘卷 ↔ 式神/奖励档位
            'try:',
            '    _hp = {}',
            '    for _hid, _lst in (getattr(_inst, "hero_paint_dict", {}) or {}).items():',
            '        _first = _lst[0] if isinstance(_lst, (list, tuple)) and _lst else {}',
            '        _hp[str(_hid)] = {',
            '            "issue": _first.get("issue"),',
            '            "img": _first.get("imgPath"),',
            '            "score_reward": list(_first.get("score_reward") or [])[:10],',
            '            "rank_reward": list(_first.get("rank_reward") or [])[:10],',
            '        }',
            '    _res["hero_paint"] = _hp',
            'except Exception as _e:',
            '    _res["hero_paint"] = {}',
            '    _res["hero_paint_err"] = repr(_e)',
            # 我的积分：按卷取 getSelfTotalScore(卷ID)（已实测口径，签名 self,paintID）
            'try:',
            '    _mine = {}',
            '    for _row in (getattr(_inst, "serverInfo", {}) or {}).keys():',
            '        try:',
            '            _mine[str(_row)] = int(_inst.getSelfTotalScore(int(_row)) or 0)',
            '        except Exception:',
            '            _mine[str(_row)] = 0',
            '    _res["self_scores"] = _mine',
            'except Exception as _e:',
            '    _res["self_scores"] = {}',
            '    _res["self_scores_err"] = repr(_e)',
            # 排名缓存（需游戏内拉过榜单；否则空，不造假）
            'try:',
            '    _self = getattr(_inst, "selfInfo", {}) or {}',
            '    _res["self"] = _self if isinstance(_self, dict) else {}',
            'except Exception:',
            '    _res["self"] = {}',
            'try:',
            '    _rank = getattr(_inst, "rankInfo", []) or []',
            '    _res["rank"] = _rank[:20] if isinstance(_rank, (list, tuple)) else []',
            'except Exception:',
            '    _res["rank"] = []',
        ]
        raw = self._run_json_block(body, out_var)

        # 卷名与活动窗口：com.data.cdata.Paintings_character.data[卷id]
        ids = [str(row.get('id')) for row in (raw.get('scrolls') or [])]
        if ids:
            name_var = self._var('hjn')
            name_body = [
                'import com.data.cdata.Paintings_character as _PC',
                '_d = _PC.data',
                f'_ids = {ids!r}',
                '_out = {}',
                'for _i in _ids:',
                '    try:',
                '        _e = _d[int(_i)]',
                '    except Exception:',
                '        _e = None',
                '    if _e is None:',
                '        continue',
                '    _out[_i] = {',
                '        "name": _e.get("name") or "",',
                '        "hero_id": _e.get("hero_id"),',
                '        "img": _e.get("img") or "",',
                '        "begin": list(_e.get("begin_time") or []),',
                '        "end": list(_e.get("end_time") or []),',
                '        "type": _e.get("type"),',
                '    }',

                '_res["names"] = _out',
            ]
            try:
                names = self._run_json_block(name_body, name_var)
                raw['names'] = names.get('names') or {}
            except Exception as exc:
                logger.warning(f'[huijuan] 卷名读取失败: {exc}')
                raw['names'] = {}

        threshold = int(raw.get('threshold') or 0)
        scrolls = []
        for row in raw.get('scrolls') or []:
            score = int(row.get('score') or 0)
            finish_time = int(row.get('finish_time') or 0)
            percent = round(score * 100.0 / threshold, 2) if threshold else 0.0
            scrolls.append({
                'id': row.get('id'),
                'score': score,
                'percent': percent,
                'finished': finish_time > 0,
                'finish_time': finish_time,
                'finish_time_text': self._fmt_ts(finish_time),
            })
        scrolls.sort(key=lambda x: str(x['id']))

        names = raw.get('names') or {}
        for row in scrolls:
            meta = names.get(str(row['id'])) or {}
            row['name'] = meta.get('name') or f'绘卷 {row["id"]}'
            row['hero_id'] = meta.get('hero_id')
            row['img'] = meta.get('img') or ''
            # 距满卷还差多少分（未满时才有意义）
            row['remain'] = max(0, threshold - int(row['score'])) if threshold else 0
            row['begin_text'] = self._fmt_tuple(meta.get('begin'))
            row['end_text'] = self._fmt_tuple(meta.get('end'))

        # 活动期判定：按活动窗口 + 是否仍有未满卷
        now = datetime.datetime.now()
        window_open = False
        for row in scrolls:
            meta = names.get(str(row['id'])) or {}
            begin, end = meta.get('begin'), meta.get('end')
            if begin and end:
                try:
                    b = datetime.datetime(*[int(x) for x in begin[:5]])
                    e = datetime.datetime(*[int(x) for x in end[:5]])
                    if b <= now <= e:
                        window_open = True
                        break
                except Exception:
                    continue
        active = window_open or any(not s['finished'] for s in scrolls) if scrolls else False

        # 剩余绘卷碎片/积分：currency 里名称含"绘卷"的项（活动期即有 小/中/大）
        fragments = self._read_fragments()

        # 每卷排名：服务器推送的 selfInfo / 拉取的 rankInfo 里按卷 ID 匹配
        self_ranks = self._extract_ranks(
            raw.get('self'), raw.get('rank'), [str(x['id']) for x in scrolls])

        # 最佳排名：各卷独立榜里名次最好的那一卷（数值最小）
        best_rank = None
        best_rank_scroll = ''
        best_rank_index = None
        for idx, row in enumerate(scrolls, start=1):
            r = self_ranks.get(str(row['id']))
            if r and r > 0 and (best_rank is None or r < best_rank):
                best_rank = r
                best_rank_scroll = row['name']
                best_rank_index = idx   # 卷序号（1 起），前端显示"卷一"

        # 我的积分：并入每卷行 + 汇总
        self_scores = raw.get('self_scores') or {}
        self_total = 0
        for row in scrolls:
            mine = int(self_scores.get(str(row['id'])) or 0)
            row['self_score'] = mine
            row['self_rank'] = self_ranks.get(str(row['id']))
            self_total += mine

        # 探针：活动期首次读到非空 selfInfo 时，把真实结构落盘一次
        # （给"每卷排名"的解析提供实证依据，避免长期靠猜）
        self._probe_self_structure(raw)

        return {
            'issue': int(raw.get('issue') or 0),
            'threshold': threshold,
            'scrolls': scrolls,
            'hero_paint': raw.get('hero_paint') or {},
            'self_scores': self_scores,
            'self_ranks': self_ranks,
            'self_total': self_total,
            'best_rank': best_rank,
            'best_rank_scroll': best_rank_scroll,
            'best_rank_index': best_rank_index,
            'fragments': fragments,
            'self': raw.get('self') or {},
            'rank': raw.get('rank') or [],
            'active': active,
        }

    @staticmethod
    def _probe_self_structure(raw: dict) -> None:
        """活动期首次读到非空 selfInfo/rankInfo 时写一份结构快照。

        每期只写一次（marker 文件按 issue 落盘）：活动期自 Info 的字段名
        是服务端定义的，非活动期为空无从验证；这里自动留证据，
        之后可把 _extract_ranks 的泛化解析收紧成精确解析。
        """
        self_info = raw.get('self') or {}
        rank_info = raw.get('rank') or []
        if not self_info and not rank_info:
            return

        try:
            log_dir = Path.cwd() / 'log'
            log_dir.mkdir(parents=True, exist_ok=True)
            issue = int(raw.get('issue') or 0)
            marker = log_dir / f'huijuan_self_probe_issue{issue}.done'
            if marker.exists():
                return

            stamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            keys = list(self_info.keys())[:40] if isinstance(self_info, dict) else type(self_info).__name__
            payload = (
                f'\n===== {stamp} issue={issue} =====\n'
                f'selfInfo keys={keys}\n'
                f'selfInfo={json.dumps(self_info, ensure_ascii=False, default=str)[:4000]}\n'
                f'rankInfo={json.dumps(rank_info, ensure_ascii=False, default=str)[:4000]}\n'
            )
            probe_log = log_dir / 'huijuan_self_probe.log'
            with probe_log.open('a', encoding='utf-8') as f:
                f.write(payload)
            marker.write_text(stamp, encoding='utf-8')
            logger.info(f'[huijuan] selfInfo 结构已落盘（issue={issue}）')
        except Exception as exc:
            # 探针失败绝不能影响棋盘读取
            logger.warning(f'[huijuan] 结构探针写入失败: {exc}')

    def _read_fragments(self) -> list[dict]:
        """读 currency 里名称含"绘卷"的项（小/中/大碎片与积分）。

        复用资源模块的货币读取 + 名字表；失败返回空（不影响棋盘）。
        """
        try:
            from module.memory.resource_reader import ResourceReader
            reader = ResourceReader(self.bridge)
            currency = reader.read_currency()
            if not currency:
                return []
            meta = reader.read_currency_meta(list(currency.keys()))
            out = []
            for item_id, count in currency.items():
                name = (meta.get(item_id) or {}).get('name') or ''
                if '绘卷' in name and count:
                    out.append({
                        # 字符串化：与 scrolls[].id 口径一致，客户端按 String 解析
                        # （曾因输出数字 id 让 Android 端 kotlinx 解析直接失败）
                        'id': str(item_id),
                        'name': name,
                        'count': count,
                        'icon': (meta.get(item_id) or {}).get('icon') or '',
                    })
            out.sort(key=lambda x: x['name'])
            return out
        except Exception as exc:
            logger.warning(f'[huijuan] 碎片读取失败: {exc}')
            return []

    @staticmethod
    def _extract_ranks(self_info, rank_info, scroll_ids: list[str]) -> dict:
        """从服务器推送的个人数据里提取"每卷排名"。

        结构未在活动期验证过，因此做**泛化解析**：
        兼容 {卷ID: {rank: N}} / {卷ID: N} / [{id|paint|pic: 卷ID, rank: N}] 三种形态。
        取不到就返回空（前端显示 —，绝不编造）。
        """
        out: dict[str, int | None] = {}

        def take(obj):
            if not isinstance(obj, dict):
                return
            pid = None
            for key in ('id', 'paint', 'paint_id', 'paintId', 'pic', 'pic_id',
                        'picId', 'scroll', 'juan', 'index'):
                if key in obj:
                    try:
                        pid = str(int(obj[key]))
                    except (TypeError, ValueError):
                        pid = str(obj[key])
                    break
            if pid is None or pid not in scroll_ids:
                return
            for key in ('rank', 'self_rank', 'my_rank', 'ranking', 'order'):
                if key in obj:
                    try:
                        out[pid] = int(obj[key])
                    except (TypeError, ValueError):
                        pass
                    return

        # 形态 1：{卷ID: {rank: N, ...}}
        if isinstance(self_info, dict):
            for k, v in self_info.items():
                try:
                    kid = str(int(k))
                except (TypeError, ValueError):
                    kid = str(k)
                if kid in scroll_ids:
                    if isinstance(v, dict):
                        for key in ('rank', 'self_rank', 'my_rank', 'ranking'):
                            if key in v:
                                try:
                                    out[kid] = int(v[key])
                                except (TypeError, ValueError):
                                    pass
                                break
                    else:
                        try:
                            out[kid] = int(v)
                        except (TypeError, ValueError):
                            pass
                elif isinstance(v, dict):
                    take(v)   # 形态 3：嵌套对象
        # 形态 3：列表 [{id, rank}]
        for src in (self_info, rank_info):
            if isinstance(src, (list, tuple)):
                for item in src:
                    take(item)
        return out

    @staticmethod
    def _fmt_tuple(val) -> str:
        """(2026, 10, 10, 8, 0) → '2026-10-10 08:00'。"""
        if not val:
            return ''
        try:
            parts = [int(x) for x in list(val)[:5]]
            while len(parts) < 5:
                parts.append(0)
            return datetime.datetime(*parts[:5]).strftime('%Y-%m-%d %H:%M')
        except Exception:
            return ''

    @staticmethod
    def _fmt_ts(ts: int) -> str:
        if not ts:
            return ''
        try:
            return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
        except (OSError, ValueError, OverflowError):
            return ''