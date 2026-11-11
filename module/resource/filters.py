# This Python file uses the following encoding: utf-8
"""资源采集的排除规则。

## 为什么需要排除

`player1.currency` 里有大量**版本相关内容**：活动挑战次数、限时加成、
抽卡进度等。它们：

* 不属于"日常资产"，用户不关心；
* 会随版本更新失效（ID 变了或直接消失），留着是噪声；
* 往往和其他资源**共用同一个图标**，因此无法靠图标过滤掉。

典型例子：`900272`（自动小纸人体力）与 `900003`（体力）都用 `icon_tili`，
删图标会把体力一起删掉。所以必须按 **ID** 排除。

## 如何调整

* 临时增删：改下面的 `DEFAULT_EXCLUDED_IDS`；
* 不改代码：在 `config/deploy.yaml` 里配 `ResourceExcludeIds`（逗号分隔），
  会**追加**到默认列表之上。

## 当前排除项

| ID | 名称 | 排除原因 |
|---|---|---|
| 900272 | 自动小纸人体力 | 版本相关的自动恢复体力，非日常资产 |
| 902562 | 抽卡成长头像框经验 | 抽卡活动进度，随活动失效 |
| 1482517 | 十周年十周年LBS上海挑战次数 | 限定活动次数 |
| 1440186 | 逢魔演武挑战次数 | 活动挑战次数 |
"""
from module.logger import logger

# 默认排除的资源 ID。不做采集、不入库、不展示。
DEFAULT_EXCLUDED_IDS: frozenset[int] = frozenset({
    900272,    # 自动小纸人体力
    902562,    # 抽卡成长头像框经验
    1482517,   # 十周年十周年LBS上海挑战次数
    1440186,   # 逢魔演武挑战次数
})

# 名称，仅用于日志可读性
NAMES: dict[int, str] = {
    900272: "自动小纸人体力",
    902562: "抽卡成长头像框经验",
    1482517: "十周年LBS上海挑战次数",
    1440186: "逢魔演武挑战次数",
}


def _parse_ids(value) -> set[int]:
    """把 '900272,902562' 或 [900272, 902562] 解析成 set。"""
    if not value:
        return set()
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = str(value).split(",")

    out = set()
    for raw in items:
        text = str(raw).strip().strip("'\"[] ")
        if not text:
            continue
        try:
            out.add(int(text))
        except ValueError:
            logger.warning(f"[ResourceFilter] 忽略无效的排除 ID: {text!r}")
    return out


def excluded_ids(deploy_config=None) -> frozenset[int]:
    """返回当前生效的排除集合（默认 + 配置追加）。"""
    ids = set(DEFAULT_EXCLUDED_IDS)
    if deploy_config is not None:
        try:
            ids |= _parse_ids(getattr(deploy_config, "ResourceExcludeIds", None))
        except Exception as e:
            logger.warning(f"[ResourceFilter] 读取 ResourceExcludeIds 失败: {e}")
    return frozenset(ids)


def filter_snapshot(snapshot: dict, exclude: frozenset[int]) -> tuple[dict, int]:
    """从快照的 items 里剔除被排除的 ID。

    Args:
        snapshot: `ResourceReader.snapshot()` 的结果
        exclude: 要剔除的 ID 集合

    Returns:
        (过滤后的快照, 剔除数量)
    """
    items = snapshot.get("items") or {}
    if not items or not exclude:
        return snapshot, 0

    kept = {}
    dropped = 0
    for key, value in items.items():
        try:
            item_id = int(key)
        except (TypeError, ValueError):
            kept[key] = value
            continue
        if item_id in exclude:
            dropped += 1
            continue
        kept[key] = value

    if dropped:
        snapshot = dict(snapshot)
        snapshot["items"] = kept
    return snapshot, dropped
