# This Python file uses the following encoding: utf-8
"""资源快照的按日存储与增量计算（支持多角色隔离）。

目录结构
--------
::

    log/resource/<config_name>/<role_key>/<YYYY-MM-DD>.json

* `config_name`：OAS 的配置名（oas1 / 御灵 …）
* `role_key`：**角色**的唯一标识，由游戏内存里的 `avatarId`（ObjectId）+ `server_id` 生成。
  同一台设备、同一个 config 切换账号时，不同角色会落到不同目录，互不污染。
* 若读不到角色身份（游戏未登录等），退化为 `_unknown`，并**拒绝写入**以免产生脏数据。

每个文件格式::

    {
      "config_name": "oas1",
      "role_key": "6a991b3cc05b2c58e953ee1c@10123",
      "role": {"name": "英雄崎凛", "level": 38, "server_id": "10123", "short_id": "43529"},
      "date": "2026-10-18",
      "samples": [
        {"ts": "2026-10-18 21:30:00",
         "items": {"900001": {"count": 1, "name": "金币", "icon": "..."}}}
      ]
    }

「当日最终值」取最后一次采样；「增量」= 当日最后 - 当日最初
（若只有一次采样则对比**同一角色**的上一日最后）。
"""
import json
import re
from datetime import date, timedelta, datetime
from pathlib import Path

from filelock import FileLock

from module.base.path_safety import PathSafetyError, safe_child_path
from module.config.atomicwrites import atomic_write
from module.logger import logger
from module.resource import filters

RESOURCE_ROOT = Path.cwd() / "log" / "resource"

# 读不到角色身份时使用，且不允许写入（防止把多个账号的数据混进同一个桶）
UNKNOWN_ROLE = "_unknown"

# role_key 里只允许安全字符
_SAFE_ROLE = re.compile(r"[^0-9A-Za-z_@.\-]")


def sanitize_role_key(role_key: str) -> str:
    """把 role_key 收敛成安全的目录名。"""
    key = (role_key or "").strip()
    if not key:
        return UNKNOWN_ROLE
    key = _SAFE_ROLE.sub("_", key)
    # 防路径穿越、超长及 Windows 尾部点号/空格（与 path_safety.validate_component 对齐）
    key = key.replace("..", "_").strip(" .")[:96].rstrip(" .")
    return key or UNKNOWN_ROLE


def _config_dir(config_name: str) -> Path:
    return safe_child_path(RESOURCE_ROOT, config_name)


def _dir_of(config_name: str, role_key: str) -> Path:
    return safe_child_path(_config_dir(config_name), sanitize_role_key(role_key))


def _file_of(config_name: str, role_key: str, day: date) -> Path:
    return safe_child_path(_dir_of(config_name, role_key), f"{day.isoformat()}.json")


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"[ResourceStore] 读取失败 {path}: {e}")
        return {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, overwrite=True, encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------- 写入
def append_sample(config_name: str, role_key: str, snapshot: dict,
                  when: datetime = None) -> dict:
    """把一次快照追加进「当天 + 该角色」的文件。

    Args:
        config_name: 配置名（oas1 / 御灵 …）
        role_key: 角色唯一标识；为空或 `_unknown` 时拒绝写入
        snapshot: `ResourceReader.snapshot()` 的返回值
        when: 采样时间，默认现在

    Returns:
        写入后的当天数据；拒绝写入时返回空 dict
    """
    key = sanitize_role_key(role_key)
    if key == UNKNOWN_ROLE:
        logger.warning("[ResourceStore] 未识别到角色身份，跳过本次写入（避免多账号串数据）")
        return {}

    when = when or datetime.now()
    day = when.date()
    path = _file_of(config_name, key, day)
    path.parent.mkdir(parents=True, exist_ok=True)

    # 原子写只保证文件完整；读改写必须由同一文件锁保护，才能避免并发丢样本。
    lock_path = safe_child_path(path.parent, path.name + '.lock')
    with FileLock(str(lock_path), timeout=10):
        data = _read(path) or {
            "config_name": config_name,
            "role_key": key,
            "role": {},
            "date": day.isoformat(),
            "samples": [],
        }

        if snapshot.get("player"):
            data["player"] = snapshot["player"]
        if snapshot.get("role"):
            data["role"] = snapshot["role"]
        data["role_key"] = key

        data["samples"].append({
            "ts": when.strftime("%Y-%m-%d %H:%M:%S"),
            "items": snapshot.get("items", {}),
        })

        # 防止单文件无限膨胀：同一天最多保留 2000 次采样
        if len(data["samples"]) > 2000:
            data["samples"] = data["samples"][-2000:]

        _write(path, data)
    logger.info(
        f"[ResourceStore] {config_name}/{key} {day} 采样已保存"
        f"（共 {len(data['samples'])} 次）"
    )
    return data


# ---------------------------------------------------------------------- 读取
# 阴阳师 服务器ID → 名称（网易官方列表，见 server_names.py 头注释）。
# 未收录的 ID 一律回落显示 server_id 本身（旧行为）。
from module.resource.server_names import SERVER_NAMES


def server_display_name(server_id: str) -> str:
    """优先服务器名，无映射时回落到编号。"""
    sid = str(server_id or "")
    return SERVER_NAMES.get(sid, sid)


def _day_files(directory: Path) -> list[Path]:
    files = []
    for item in directory.glob('*.json'):
        try:
            if date.fromisoformat(item.stem).isoformat() != item.stem:
                continue
            path = safe_child_path(directory, item.name)
        except ValueError:
            continue
        if path.is_file():
            files.append(path)
    return sorted(files)


def list_roles(config_name: str) -> list[dict]:
    """列出该配置下出现过的角色。

    Returns:
        [{"role_key": "...", "role": {...}, "dates": [...], "last_updated": "..."}]
        按最后更新时间倒序。
    """
    base = _config_dir(config_name)
    if not base.exists():
        return []

    out = []
    for entry in sorted(base.iterdir()):
        try:
            role_dir = safe_child_path(base, entry.name)
        except PathSafetyError:
            continue
        if not role_dir.is_dir():
            continue
        files = _day_files(role_dir)
        if not files:
            continue
        latest = files[-1]
        data = _read(latest)
        role_info = dict(data.get("role") or data.get("player") or {})
        role_info["server_name"] = server_display_name(
            role_info.get("server_id", ""))
        out.append({
            "role_key": role_dir.name,
            "role": role_info,
            "dates": [p.stem for p in reversed(files)],
            "last_updated": (
                data["samples"][-1]["ts"] if data.get("samples") else ""
            ),
        })

    out.sort(key=lambda x: x["last_updated"], reverse=True)
    return out


def list_dates(config_name: str, role_key: str) -> list[str]:
    """列出该「配置 + 角色」有记录的日期（倒序）。"""
    d = _dir_of(config_name, role_key)
    if not d.exists():
        return []
    return [p.stem for p in reversed(_day_files(d))]


def load_day(config_name: str, role_key: str, day: str) -> dict:
    """读取某一天的原始数据。"""
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return {}
    return _read(_file_of(config_name, role_key, d))


def _last_items(day_data: dict) -> dict:
    samples = day_data.get("samples") or []
    if not samples:
        return {}
    return samples[-1].get("items", {}) or {}


def _first_items(day_data: dict) -> dict:
    samples = day_data.get("samples") or []
    if not samples:
        return {}
    return samples[0].get("items", {}) or {}


def build_day_view(config_name: str, role_key: str, day: str,
                   excluded: frozenset = frozenset(),
                   drop_zero: bool = True) -> dict:
    """构造给前端的单日视图（已限定在该角色内）。

    Args:
        excluded: 需要剔除的资源 ID 集合。历史文件里可能残留已被排除的项
            （活动次数、限时加成等），读取时统一过滤，不必迁移旧数据。
        drop_zero: 是否剔除数量为 0 的项（默认 True）。过期道具、往期活动
            遗留物会一直留在 `currency` 里，留着只会淹没真正有用的资产。

    Returns:
        {
          "config_name": str,
          "role_key": str,
          "role": dict,
          "date": str,
          "updated_at": str,
          "items": [
            {"id","name","icon","count","delta","delta_from"}  # delta_from: today|yesterday|""
          ],
          "sample_count": int,
        }
    """
    empty = {
        "config_name": config_name,
        "role_key": sanitize_role_key(role_key),
        "role": {},
        "date": day,
        "updated_at": "",
        "items": [],
        "sample_count": 0,
    }

    day_data = load_day(config_name, role_key, day)
    if not day_data:
        return empty

    samples = day_data.get("samples") or []
    last = _last_items(day_data)
    first = _first_items(day_data)

    # 只有一次采样时，用「同一角色」前一天的最后值作为基线
    baseline_from = "today"
    if len(samples) <= 1:
        prev = None
        for d in list_dates(config_name, role_key):
            if d < day:
                prev = d
                break
        if prev:
            first = _last_items(load_day(config_name, role_key, prev))
            baseline_from = "yesterday"
        else:
            first = {}
            baseline_from = ""

    items = []
    for item_id, info in last.items():
        # 历史文件里可能残留已被排除的资源（活动次数等），读的时候再滤一遍
        try:
            if int(item_id) in excluded:
                continue
        except (TypeError, ValueError):
            pass

        count = int(info.get("count", 0))

        # 数量为 0 的一律不返回：`currency` 里常年躺着大量过期道具
        # （绘卷碎片就有 181 个往期活动 ID，全是 0），留着只会淹没真正有用的资产。
        # 只有当 drop_zero=False 时才返回（调试用）。
        if count == 0 and drop_zero:
            continue

        base = first.get(item_id)
        if base is None:
            delta = None          # 基线里没有该项，无法比较
            delta_from = ""
        else:
            delta = count - int(base.get("count", 0))
            delta_from = baseline_from
        items.append({
            "id": item_id,
            "name": info.get("name", ""),
            "icon": info.get("icon", ""),
            "count": count,
            "delta": delta,
            "delta_from": delta_from,
        })

    # 稳定排序：先按增量绝对值降序，再按名称
    items.sort(key=lambda x: (-abs(x["delta"] or 0), x["name"]))

    role_view = dict(day_data.get("role") or day_data.get("player") or {})
    role_view["server_name"] = server_display_name(
        role_view.get("server_id", ""))
    return {
        "config_name": config_name,
        "role_key": sanitize_role_key(role_key),
        "role": role_view,
        "date": day,
        "updated_at": samples[-1]["ts"] if samples else "",
        "items": items,
        "sample_count": len(samples),
    }


def build_history(config_name: str, role_key: str, item_id: str = "",
                  limit: int = 30, days: int = 0,
                  start: str = "", end: str = "",
                  item_name: str = "") -> list[dict]:
    """取某个资源的历史序列（限定该角色），供画折线图。

    Args:
        item_id: 资源 ID（精确查询）
        item_name: 资源名称。给定时改为**按名称跨期聚合**：
            绘卷碎片每期活动换新 ID，老碎片在新活动前会被回收，
            所以任一时刻只有一期非零。按单个 ID 查会「换期就断」，
            按名称查才能把 55 期连成一条连续曲线。
        limit / days / start / end: 时间范围（见下）

    Returns:
        [{"date": "2026-10-18", "count": 123}, ...]  按日期升序
    """
    all_dates = sorted(list_dates(config_name, role_key))

    if start or end:
        # 自定义区间：两端都可省略
        selected = [
            d for d in all_dates
            if (not start or d >= start) and (not end or d <= end)
        ]
    elif days and days > 0:
        selected = all_dates[-days:]
    else:
        selected = all_dates[-limit:] if limit > 0 else all_dates

    out = []
    for d in selected:
        day_data = load_day(config_name, role_key, d)
        last = _last_items(day_data)

        if item_name:
            # 同名即同一种资产的不同期版本（已回收旧期，故通常只有一项非零）
            total = 0
            found = False
            for _iid, info in last.items():
                if info.get("name") != item_name:
                    continue
                total += int(info.get("count", 0))
                found = True
            if not found:
                continue
            out.append({"date": d, "count": total})
        else:
            info = last.get(item_id)
            if info is None:
                continue
            out.append({"date": d, "count": int(info.get("count", 0))})
    return out


def build_ledger(config_name: str, role_key: str, days: int = 7,
                 excluded: frozenset = frozenset()) -> dict:
    """区间账本：最近 N 天首尾对比，每资产的净增量。

    基线取区间首日之前最近一个有数据日期的日末值——
    这样区间首日当天的变动也计入账本。基线缺失时 delta=None（无法比较）。

    与 build_day_view 的差异：
    * 末值为 0 但基线有值的项**保留**（花光的资产是账本的重要事件）；
      末值与基线都为 0/缺失的项才跳过。
    """
    empty = {
        "config_name": config_name,
        "role_key": sanitize_role_key(role_key),
        "first_date": "", "last_date": "", "base_date": "",
        "days": 0, "items": [],
    }
    all_dates = list_dates(config_name, role_key)      # 倒序（新→旧）
    if not all_dates:
        return empty
    last_date = all_dates[0]
    # 「最近 N 天」按自然日算：cutoff = 最新数据日 - (N-1) 天。
    # 不能按「最近 N 个有数据的日期」取——日期稀疏时会意外跨月。
    cutoff = (date.fromisoformat(last_date) - timedelta(days=days - 1)).isoformat()
    picked = [d for d in all_dates if d >= cutoff]
    first_date = picked[-1] if picked else last_date
    # 基线 = cutoff 之前最近一个有数据日期的日末
    # （区间内最早数据日可能晚于 cutoff，cutoff→它之间的变动也属于本区间）
    older = [d for d in all_dates if d < cutoff]
    base_date = older[0] if older else ""
    base_from = base_date
    if base_date:
        base_items = _last_items(load_day(config_name, role_key, base_date))
    else:
        # 数据起点就在区间内（账号刚开始记录）：用区间内最早**有样本**的
        # 日期的首样本作基线——首样本→末样本即区间净变化，边界诚实。
        # 早期可能有空壳文件（采集启动但没采到样本，samples=[]），要跳过。
        base_items = {}
        for d in sorted(picked):
            it = _first_items(load_day(config_name, role_key, d))
            if it:
                base_items = it
                base_from = f"{d}（首样本）"
                break
    last_items = _last_items(load_day(config_name, role_key, last_date))

    items = _build_ledger_items(last_items, base_items, excluded)
    return {
        "config_name": config_name,
        "role_key": sanitize_role_key(role_key),
        "first_date": first_date,
        "last_date": last_date,
        "base_date": base_from,
        "days": len(picked),
        "items": items,
    }


def _build_ledger_items(last_items: dict, base_items: dict, excluded: frozenset) -> list[dict]:
    items = []
    for item_id in last_items.keys() | base_items.keys():
        try:
            if int(item_id) in excluded:
                continue
        except (TypeError, ValueError):
            pass
        info = last_items.get(item_id) or {}
        base = base_items.get(item_id)
        count = int(info.get("count", 0))
        base_count = int(base.get("count", 0)) if base else None
        if count == 0 and (base_count is None or base_count == 0):
            continue
        meta = info if info else (base or {})
        delta = (count - base_count) if base_count is not None else None
        items.append({
            "id": item_id,
            "name": meta.get("name", ""),
            "icon": meta.get("icon", ""),
            "count": count,
            "first_count": base_count,
            "delta": delta,
        })
    items.sort(key=lambda x: abs(x["delta"]) if x["delta"] is not None else -1, reverse=True)
    return items


def history_span(config_name: str, role_key: str) -> dict:
    """返回该角色数据的日期跨度，供前端决定「能不能自选范围」。

    Returns:
        {"total_days": 12, "first": "2026-10-11", "last": "2026-10-22",
         "can_pick_range": true}   # 超过 7 天才允许自选
    """
    dates = sorted(list_dates(config_name, role_key))
    if not dates:
        return {"total_days": 0, "first": "", "last": "", "can_pick_range": False}
    return {
        "total_days": len(dates),
        "first": dates[0],
        "last": dates[-1],
        "can_pick_range": len(dates) > 7,
    }


# ---------------------------------------------------------------- 跨配置聚合
# 同一角色可能被多个调度器（config）采集（同一设备不同任务组合），
# 采样内容相同、只是各 config 覆盖的日期段不同。资产属于**角色**而非
# 调度器：读取按 role_key 扫全部 config，选覆盖最全的那份作为数据源。
# 存储与写入不动（role_key 隔离保持），旧按 config 端点保留兼容。


def list_roles_across_configs() -> list[dict]:
    """跨全部目录（含采集器的 device 目录）枚举角色，按身份去重合并。

    账号枚举的最终口径：资产属于角色而非调度器。同一角色在多个
    config（oas1/御灵/device/…）下各有条目，合并规则：
    - dates 取并集倒序（游戏跑哪个调度器都有今天的采样）；
    - role 信息取数据最新的那份（各份内容相同）；
    - configs 列出该角色出现过的全部目录名。
    """
    merged: dict[str, dict] = {}
    for config in all_configs():
        for role in list_roles(config):
            key = role["role_key"]
            if key in merged:
                entry = merged[key]
                entry["dates"] = sorted(set(entry["dates"]) | set(role["dates"]),
                                        reverse=True)
                entry["configs"].append(config)
                if role["last_updated"] > entry["last_updated"]:
                    entry["role"] = role["role"]
                    entry["last_updated"] = role["last_updated"]
            else:
                merged[key] = {
                    "role_key": key,
                    "role": role["role"],
                    "dates": list(role["dates"]),
                    "last_updated": role["last_updated"],
                    "configs": [config],
                }
    # 真实调度器在前（字母序），采集目录（device 等）排最后——
    # 前端用它选 canonical/绑 WS，第一个必须是真调度器。
    out = []
    for entry in merged.values():
        entry["configs"] = sorted(
            entry["configs"], key=lambda c: (c == "device", c))
        out.append(entry)
    out.sort(key=lambda x: x["last_updated"], reverse=True)
    return out


def all_configs() -> list[str]:
    """列出 log/resource 下出现过采集数据的全部配置名（排序）。"""
    root = RESOURCE_ROOT
    if not root.exists():
        return []
    out = []
    for entry in sorted(root.iterdir()):
        if entry.name.startswith('.'):
            continue
        try:
            checked = safe_child_path(root, entry.name)
        except PathSafetyError:
            continue
        if checked.is_dir():
            out.append(checked.name)
    return out


def configs_with_role(role_key: str) -> list[str]:
    """列出某角色有采样数据出现的全部配置名（按最近日期倒序）。"""
    key = sanitize_role_key(role_key)
    if key == "_unknown":
        return []
    out = []
    for config in all_configs():
        if _dir_of(config, key).exists() and list_dates(config, key):
            out.append(config)
    return out


def dates_across_configs(role_key: str) -> dict:
    """跨配置读取某角色的日期覆盖。

    Returns:
        {"configs": [...], "dates": [...]}   dates 为并集倒序。
    """
    merged: set[str] = set()
    configs = configs_with_role(role_key)
    for config in configs:
        merged.update(list_dates(config, role_key))
    return {"configs": configs, "dates": sorted(merged, reverse=True)}


def _richest_config(role_key: str) -> str:
    """选「日期覆盖最全」的 config 作为数据源（并列取名字序第一个）。

    同一时刻各 config 的采样内容相同，数据源选择不影响数值口径。
    """
    configs = configs_with_role(role_key)
    if not configs:
        return ""
    best, best_dates = "", -1
    for config in configs:
        n = len(list_dates(config, role_key))
        if n > best_dates:
            best, best_dates = config, n
    return best


def _load_merged_day_across_configs(role_key: str, day: str,
                                    configs: list[str] | None = None) -> tuple[str, dict]:
    """跨全部配置合并某角色单日采样，按时间戳排序并返回最新采样来源配置名。"""
    key = sanitize_role_key(role_key)
    source_configs = configs if configs is not None else configs_with_role(key)
    merged_samples: list[tuple[str, str, dict, dict]] = []
    for config in source_configs:
        day_data = load_day(config, key, day)
        if not day_data:
            continue
        role_info = day_data.get("role") or day_data.get("player") or {}
        for sample in (day_data.get("samples") or []):
            ts = str(sample.get("ts") or "")
            merged_samples.append((ts, config, sample, role_info))
    if not merged_samples:
        return "", {}
    # 按时间戳升序，同秒优先真实调度器（非 device）
    merged_samples.sort(key=lambda row: (row[0], row[1] == "device", row[1]))
    latest_ts, latest_cfg, _, latest_role = merged_samples[-1]
    samples = [row[2] for row in merged_samples]
    return latest_cfg, {
        "config_name": latest_cfg,
        "role_key": key,
        "role": latest_role,
        "date": day,
        "samples": samples,
        "updated_at": latest_ts,
    }


def build_day_view_across_configs(role_key: str, day: str,
                                  excluded: frozenset = frozenset(),
                                  drop_zero: bool = True) -> dict:
    """按角色读取单日视图：跨全部 config 按时间戳合并当日采样并跨配置查找前一日基线。"""
    key = sanitize_role_key(role_key)
    merged_meta = dates_across_configs(key)
    configs = merged_meta["configs"]
    all_dates = merged_meta["dates"]
    source, day_data = _load_merged_day_across_configs(key, day, configs)
    if not day_data:
        return {
            "config_name": "", "role_key": key, "role": {}, "date": day,
            "updated_at": "", "items": [], "sample_count": 0, "configs": configs,
        }
    samples = day_data.get("samples") or []
    last = _last_items(day_data)
    first = _first_items(day_data)
    baseline_from = "today"
    if len(samples) <= 1:
        prev = next((d for d in all_dates if d < day), None)
        if prev:
            _, prev_data = _load_merged_day_across_configs(key, prev, configs)
            first = _last_items(prev_data)
            baseline_from = "yesterday"
        else:
            first = {}
            baseline_from = ""

    items = []
    for item_id, info in last.items():
        try:
            if int(item_id) in excluded:
                continue
        except (TypeError, ValueError):
            pass
        count = int(info.get("count", 0))
        if count == 0 and drop_zero:
            continue
        base = first.get(item_id)
        if base is None:
            delta = None
            delta_from = ""
        else:
            delta = count - int(base.get("count", 0))
            delta_from = baseline_from
        items.append({
            "id": item_id,
            "name": info.get("name", ""),
            "icon": info.get("icon", ""),
            "count": count,
            "delta": delta,
            "delta_from": delta_from,
        })
    items.sort(key=lambda x: (-abs(x["delta"] or 0), x["name"]))
    role_view = dict(day_data.get("role") or {})
    role_view["server_name"] = server_display_name(role_view.get("server_id", ""))
    return {
        "config_name": source,
        "role_key": key,
        "role": role_view,
        "date": day,
        "updated_at": samples[-1]["ts"] if samples else "",
        "items": items,
        "sample_count": len(samples),
        "configs": configs,
    }


def build_ledger_across_configs(role_key: str, days: int = 7,
                                excluded: frozenset = frozenset()) -> dict:
    """按角色读取区间账本：基于跨 config 日期并集与按日合并采样计算净增量。"""
    key = sanitize_role_key(role_key)
    merged = dates_across_configs(key)
    configs = merged["configs"]
    all_dates = merged["dates"]
    if not all_dates:
        return {
            "config_name": "", "role_key": key, "first_date": "",
            "last_date": "", "base_date": "", "days": 0, "items": [],
            "configs": configs,
        }
    last_date = all_dates[0]
    cutoff = (date.fromisoformat(last_date) - timedelta(days=days - 1)).isoformat()
    picked = [d for d in all_dates if d >= cutoff]
    first_date = picked[-1] if picked else last_date
    older = [d for d in all_dates if d < cutoff]
    base_date = older[0] if older else ""
    base_from = base_date
    if base_date:
        _, base_day = _load_merged_day_across_configs(key, base_date, configs)
        base_items = _last_items(base_day)
    else:
        base_items = {}
        for d in sorted(picked):
            _, candidate = _load_merged_day_across_configs(key, d, configs)
            it = _first_items(candidate)
            if it:
                base_items = it
                base_from = f"{d}（首样本）"
                break
    source, last_day = _load_merged_day_across_configs(key, last_date, configs)
    last_items = _last_items(last_day)
    return {
        "config_name": source,
        "role_key": key,
        "first_date": first_date,
        "last_date": last_date,
        "base_date": base_from,
        "days": len(picked),
        "items": _build_ledger_items(last_items, base_items, excluded),
        "configs": configs,
    }


def build_history_across_configs(role_key: str, item_id: str = "",
                                 limit: int = 30, days: int = 0,
                                 start: str = "", end: str = "",
                                 item_name: str = "") -> list[dict]:
    """按角色读取历史序列：跨全部 config 的日期并集取每日最新采样。"""
    key = sanitize_role_key(role_key)
    merged = dates_across_configs(key)
    configs = merged["configs"]
    all_dates = sorted(merged["dates"])
    if not all_dates:
        return []
    if start or end:
        selected = [d for d in all_dates if (not start or d >= start) and (not end or d <= end)]
    elif days and days > 0:
        selected = all_dates[-days:]
    else:
        selected = all_dates[-limit:] if limit > 0 else all_dates

    out = []
    for d in selected:
        _, day_data = _load_merged_day_across_configs(key, d, configs)
        last = _last_items(day_data)
        if item_name:
            total = 0
            found = False
            for _iid, info in last.items():
                if info.get("name") != item_name:
                    continue
                total += int(info.get("count", 0))
                found = True
            if not found:
                continue
            out.append({"date": d, "count": total})
        else:
            info = last.get(item_id)
            if info is None:
                continue
            out.append({"date": d, "count": int(info.get("count", 0))})
    return out


def history_span_across_configs(role_key: str) -> dict:
    """按角色读取日期跨度（跨 config 并集）。"""
    merged = dates_across_configs(role_key)
    dates = merged["dates"]
    if not dates:
        return {"total_days": 0, "first": "", "last": "", "can_pick_range": False}
    return {
        "total_days": len(dates),
        "first": dates[-1],
        "last": dates[0],
        "can_pick_range": len(dates) > 7,
    }


# ---------------------------------------------------------------------- 迁移
def migrate_legacy(config_name: str, role_key: str) -> int:
    """把旧版 `log/resource/<config>/<date>.json` 迁移到角色目录下。

    只在该角色目录还没有对应日期文件时迁移，返回迁移的文件数。
    """
    base = _config_dir(config_name)
    if not base.exists():
        return 0

    migrated = 0
    for legacy in _day_files(base):
        target = _file_of(config_name, role_key, date.fromisoformat(legacy.stem))
        if target.exists():
            continue
        data = _read(legacy)
        if not data:
            continue
        data["role_key"] = sanitize_role_key(role_key)
        _write(target, data)
        migrated += 1

    if migrated:
        logger.info(f"[ResourceStore] 迁移 {migrated} 个旧文件到 {config_name}/{role_key}")
    return migrated
