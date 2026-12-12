# This Python file uses the following encoding: utf-8
"""从游戏内存读取玩家资源（货币/道具）。

数据来源（游戏内 CPython 命名空间）：
  * `Globals.player1`                 → `ClientAvatar` 实例
  * `.currency`                       → `{item_id: count}`，191 项左右
  * `.currency_lgt`                   → `{item_id: 到期时间戳}`，不是数量
  * `.currency_lt`                    → 限时流水 `{hash: {ct, itemid, reason}}`
  * `module_new.bag.currency.Currency_49.BagUtil.get_currency_data(id)`
                                      → 该项的名称 / 图标 / 描述 / 分类

已知 ID（实测）：
  900001 金币 / 900002 勾玉 / 900003 体力 / 900006 友情点 / 900007 百鬼夜行门票
  490001 神秘的符咒 / 400001~400012 觉醒材料

实现约定
--------
游戏解释器里的变量是**进程全局**的，多次读取若共用同一个变量名（如 `_out`），
并发或多段脚本之间会互相覆盖。因此这里每段脚本都用一个唯一的临时变量名，
并且只依赖「本段脚本自己」写出的值。
"""
import uuid
from typing import Any

from module.logger import logger
from module.memory.bridge import MemoryBridge, MemoryBridgeError


class ResourceReader:
    """封装「读资源 + 读名称表」的游戏内查询。"""

    def __init__(self, bridge: MemoryBridge) -> None:
        self.bridge = bridge
        self._name_cache: dict[int, dict] = {}

    # ---------------------------------------------------------------- 内部工具
    @staticmethod
    def _var(prefix: str) -> str:
        """生成一个尽量不会撞车的游戏侧变量名。"""
        return f"_{prefix}_{uuid.uuid4().hex[:10]}"

    def _cleanup_temp_names(self, *names: str) -> None:
        quoted = ", ".join(repr(name) for name in names)
        self.bridge.exec(
            f"for _name in ({quoted},): globals().pop(_name, None)\n"
            "del _name"
        )

    def _run_json_block(self, body_lines: list[str], out_var: str) -> Any:
        """执行一段 Python 语句，并把结果（JSON→base64）取回来。

        Args:
            body_lines: 语句块，内部约定把 dict 赋给 `_res`。
            out_var: 本段脚本专用的输出变量名。
        """
        fn_var = self._var("query")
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
        try:
            self.bridge.exec(code)
            result = self.bridge.eval_json(out_var)
        except Exception:
            try:
                self._cleanup_temp_names(out_var, fn_var)
            except Exception as cleanup_error:
                logger.warning(
                    f"[ResourceReader] 查询异常后的临时变量清理失败: {cleanup_error}"
                )
            raise
        self._cleanup_temp_names(out_var, fn_var)
        return result

    # ---------------------------------------------------------------- 资源数值
    def read_currency(self) -> dict[int, int]:
        """读取全部货币/道具**数量**。

        只读 `player1.currency`：`currency_lgt` 是到期时间戳，`currency_lt` 是流水，
        两者都不是数量（早期混用导致「神秘的符咒」显示成 1792332082）。

        Returns:
            {item_id: count}
        """
        out_var = self._var("cur")
        body = [
            "p = __import__('Globals').player1",
            "_src = p.currency or {}",
            "for _k, _v in (_src.items() if hasattr(_src, 'items') else []):",
            "    if isinstance(_v, bool) or not isinstance(_v, (int, float, str)):",
            "        continue",
            "    try:",
            "        _res[int(_k)] = int(_v)",
            "    except Exception:",
            "        pass",
        ]
        raw = self._run_json_block(body, out_var)
        return {int(k): int(v) for k, v in raw.items()}

    # ---------------------------------------------------------------- 名称表
    def read_currency_meta(self, item_ids: list[int]) -> dict[int, dict]:
        """批量读取资源的名称/图标/描述，结果按 ID 缓存。

        Returns:
            {item_id: {"name": str, "icon": str, "desc": str, "type": Any}}
        """
        missing = [i for i in item_ids if i not in self._name_cache]
        if not missing:
            return {i: self._name_cache[i] for i in item_ids}

        out_var = self._var("meta")
        body = [
            "import module_new.bag.currency.Currency_49 as _c49",
            "_bu = _c49.BagUtil",
            f"_ids = {missing!r}",
            "for _i in _ids:",
            "    try:",
            "        _d = _bu.get_currency_data(_i)",
            "    except Exception:",
            "        _d = None",
            "    if not _d:",
            "        continue",
            "    try:",
            "        _res[_i] = {",
            "            'name': _d.get('name') or '',",
            "            'icon': _d.get('icon') or _d.get('normal_icon') or '',",
            "            'desc': _d.get('desc') or '',",
            "            'type': _d.get('type'),",
            "        }",
            "    except Exception:",
            "        pass",
        ]
        raw = self._run_json_block(body, out_var)

        for k, v in raw.items():
            if isinstance(v, dict):
                self._name_cache[int(k)] = v

        return {i: self._name_cache.get(i, {}) for i in item_ids}

    def warm_name_cache(self) -> int:
        """一次性把当前所有资源的名称读入缓存，返回条目数。"""
        ids = list(self.read_currency().keys())
        self.read_currency_meta(ids)
        return len(self._name_cache)

    # ---------------------------------------------------------------- 玩家信息
    def read_player_info(self) -> dict:
        """读取角色基础信息（名称/等级/经验）。"""
        out_var = self._var("ply")
        body = [
            "p = __import__('Globals').player1",
            "for _k, _a in (('name', 'name'), ('level', 'level'), ('exp', 'exp')):",
            "    try:",
            "        _v = getattr(p, _a, None)",
            "        if isinstance(_v, (int, float, str)):",
            "            _res[_k] = _v",
            "    except Exception:",
            "        pass",
        ]
        try:
            return self._run_json_block(body, out_var)
        except MemoryBridgeError as e:
            logger.warning(f"[ResourceReader] 读取角色信息失败: {e}")
            return {}

    # ---------------------------------------------------------------- 角色身份
    def read_identity(self) -> dict:
        """读取能唯一区分「角色」的身份信息。

        同一台设备、同一个 config 可能登录不同账号/角色，必须用角色维度隔离数据。
        这里的 `avatarId` 是角色的 ObjectId（`Globals.AVATAR_ID` 与 `player1.id` 一致），
        配合 `server_id` 构成稳定主键；`short_id` 是同服内的短 ID，用于展示。

        Returns:
            {
              "role_key": "6a99...c1e@10123",   # 目录名用的稳定键
              "avatar_id": "...",
              "server_id": "...",
              "short_id": "...",
              "name": "...",
              "level": 38,
            }
            读不到时 `role_key` 为空字符串。
        """
        out_var = self._var("ident")
        body = [
            "import Globals as _g",
            "p = _g.player1",
            "_avatar = ''",
            "try:",
            "    _avatar = str(p.id or '')",
            "except Exception:",
            "    _avatar = ''",
            "if not _avatar:",
            "    try:",
            "        _avatar = str(getattr(_g, 'AVATAR_ID', '') or '')",
            "    except Exception:",
            "        _avatar = ''",
            "_server = ''",
            "try:",
            "    _server = str(getattr(p, 'server_id', '') or '')",
            "except Exception:",
            "    _server = ''",
            "_short = ''",
            "try:",
            "    _short = str(getattr(p, 'short_id', '') or '')",
            "except Exception:",
            "    _short = ''",
            "_name = ''",
            "try:",
            "    _name = str(getattr(p, 'name', '') or '')",
            "except Exception:",
            "    _name = ''",
            "_lv = 0",
            "try:",
            "    _lv = int(getattr(p, 'level', 0) or 0)",
            "except Exception:",
            "    _lv = 0",
            # 角色键：avatarId@server_id；缺一不可（缺了就无法安全隔离）
            "_res = {",
            "    'avatar_id': _avatar,",
            "    'server_id': _server,",
            "    'short_id': _short,",
            "    'name': _name,",
            "    'level': _lv,",
            "    'role_key': ('%s@%s' % (_avatar, _server)) if (_avatar and _server) else '',",
            "}",
        ]
        try:
            data = self._run_json_block(body, out_var)
        except MemoryBridgeError as e:
            logger.warning(f"[ResourceReader] 读取角色身份失败: {e}")
            return {}

        if not isinstance(data, dict):
            return {}
        data["role_key"] = str(data.get("role_key") or "")
        return data

    # ---------------------------------------------------------------- 快照
    def snapshot(self, include_meta: bool = True) -> dict:
        """生成一次完整快照，供存储层落盘。

        身份先读：如果连角色都识别不到，说明游戏可能停在登录/切号界面，
        此时读到的资源没有可信归属，调用方应拒绝落盘。

        Returns:
            {
              "role_key": "6a99...@10123" | "",
              "role": {"name","level","server_id","short_id","avatar_id"},
              "items": {id: {"count","name","icon"}},
              "player": {...},          # 兼容旧字段
            }

        注意：不再写入 `expire`。它只在 67 项上有值、前端从未使用，
        却让单日文件膨胀到 5 MB（一天 6 次采样）。过期资产已经
        由「count == 0」在读取时剔除了。
        """
        identity = self.read_identity()

        counts = self.read_currency()
        meta = self.read_currency_meta(list(counts.keys())) if include_meta else {}

        items: dict[str, Any] = {}
        for item_id, count in counts.items():
            m = meta.get(item_id) or {}
            items[str(item_id)] = {
                "count": count,
                "name": m.get("name") or f"未知({item_id})",
                "icon": m.get("icon") or "",
            }

        player = self.read_player_info()
        identity_after = self.read_identity()
        if identity.get("role_key", "") != identity_after.get("role_key", ""):
            raise MemoryBridgeError("采集期间角色已切换，本次快照已丢弃")
        return {
            "role_key": identity_after.get("role_key", ""),
            "role": identity_after,
            "items": items,
            "player": player,
        }
