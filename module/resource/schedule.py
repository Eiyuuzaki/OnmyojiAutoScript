# This Python file uses the following encoding: utf-8
"""资源采集器的采集时机策略。

## 为什么不按固定短间隔轮询

实测开销（194 项资源）：

| 操作 | 耗时 |
|---|---:|
| 一次完整 snapshot（名称已缓存） | ~55 ms |
| 首次 snapshot（含名称表全量） | ~55 ms |
| **attach 到游戏进程 + 注入脚本** | **511 ~ 1333 ms** |

结论：**采集本身很便宜，attach 很贵**。所以策略是：

* 保持一条长连接，不要每轮重连；
* 采集时机由「事件」驱动，而不是按分钟轮询。

## 采集时机

1. **脚本启动时**——拿到初始基线；
2. **脚本结束时**——记录收尾数值；
3. **每天固定时刻**（默认 04:00，避开游戏日常刷新高峰）；
4. **手动触发**（`POST /resource/{config}/collect`）。

另外保留一条**低频兜底**：每 `heartbeat` 分钟检查一次，
但只有距上次采集超过 `interval` 才真正采——用于长时间挂机时也能留下痕迹。
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Optional

from module.logger import logger


# 默认每日固定采集时刻：04:00
# 选这个时间是因为游戏日常 05:00 刷新，卡在刷新前能记录"昨日最终值"
DEFAULT_DAILY_AT = "04:00"

# 触发类别：机器可读的稳定标识。
#
# 为什么不用展示文案做判断：心跳原因的文案里带分钟数
# （"心跳兜底（已 360 分钟）"），拿它和字面量做等值比较永远不成立，
# 去重逻辑会静默失效。语义判断一律走这些常量。
KIND_FIRST = "first"          # 首次采集（脚本刚启动）
KIND_DAILY = "daily"          # 每日固定时刻
KIND_HEARTBEAT = "heartbeat"  # 低频兜底心跳
KIND_NOT_YET = "not_yet"      # 不满足采集条件

# 哪些类别属于"事件触发"——即使是同一份数值也要落盘记录。
EVENT_KINDS = frozenset({KIND_FIRST, KIND_DAILY})


@dataclass
class CollectPlan:
    """描述「什么时候该采」。"""

    # 两次采集的最小间隔（秒），防止事件密集时反复采
    min_gap_seconds: int = 60

    # 每日固定采集时刻（None 表示关闭）
    daily_at: Optional[time] = None

    # 距上次采集超过这么久就补一次（兜底，0 表示关闭）
    heartbeat_seconds: int = 6 * 3600


def parse_time_of_day(text) -> Optional[time]:
    """把 '04:00' / '04:00:00' 解析成 time；无效返回 None。"""
    if not text:
        return None
    raw = str(text).strip().strip("'\"")
    if not raw:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    logger.warning(f"[ResourcePlan] 无法解析时刻: {raw!r}，已忽略")
    return None


class CollectSchedule:
    """决定当前时刻要不要采集。

    只做判断，不负责执行——执行仍在 `ResourceCollector`。
    """

    def __init__(self, plan: CollectPlan) -> None:
        self.plan = plan
        self._last_collected_at: datetime = None
        self._last_daily_date = None

    # ------------------------------------------------------------------ 状态
    @property
    def last_collected_at(self) -> Optional[datetime]:
        return self._last_collected_at

    def mark_collected(self, when: datetime = None) -> None:
        self._last_collected_at = when or datetime.now()

    # ------------------------------------------------------------------ 判断
    def should_collect(self, now: datetime = None) -> tuple[bool, str]:
        """返回 (是否采集, 原因)，原因用于日志。"""
        ok, _kind, reason = self.should_collect_detailed(now)
        return ok, reason

    def should_collect_detailed(
        self, now: datetime = None
    ) -> tuple[bool, str, str]:
        """返回 (是否采集, 触发类别, 展示用原因)。

        触发类别是**机器可读**的稳定标识，调用方据此判断该不该跳过写盘
        去重；展示用原因则是给人看的日志文本（含分钟数等动态内容，不能拿
        来做等值比较）。语义与展示分离，避免"改一句日志文案就悄悄改掉
        业务逻辑"。
        """
        now = now or datetime.now()

        # 1. 从未采过 → 立刻采（脚本刚启动）
        if self._last_collected_at is None:
            return True, KIND_FIRST, "首次采集"

        # 2. 最小间隔保护
        elapsed = (now - self._last_collected_at).total_seconds()
        if elapsed < self.plan.min_gap_seconds:
            return False, KIND_NOT_YET, "距上次过近"

        # 3. 每日固定时刻
        if self.plan.daily_at is not None:
            if self._hit_daily(now):
                return True, KIND_DAILY, f"每日 {self.plan.daily_at.strftime('%H:%M')}"

        # 4. 兜底心跳
        if self.plan.heartbeat_seconds > 0 and elapsed >= self.plan.heartbeat_seconds:
            return True, KIND_HEARTBEAT, f"心跳兜底（已 {int(elapsed // 60)} 分钟）"

        return False, KIND_NOT_YET, "未到时机"

    def _hit_daily(self, now: datetime) -> bool:
        """今天是否已过固定时刻、且今天还没采过。

        **这里不标记"今天已完成"**：标记要等采集真正成功之后
        （`mark_daily_done`）。原先在这里就记账，一旦 04:00 那次采集
        恰好失败（游戏在重启/加载、attach 超时），当天再无重试机会，
        「昨日最终值」的基线就丢了。
        """
        target = self.plan.daily_at
        today = now.date()

        if self._last_daily_date == today:
            return False

        scheduled = datetime.combine(today, target)
        if now < scheduled:
            return False

        # 固定时刻之后已经采过（启动/手动/心跳都算），那次采样已经覆盖日基线，
        # 不再补一次。否则脚本在 04:00 之后启动时，KIND_FIRST 采完 60s
        # （min_gap）一过就会再触发 KIND_DAILY，写入一条重复样本。
        last = self._last_collected_at
        return last is None or last < scheduled

    def mark_daily_done(self, now: datetime = None) -> None:
        """标记当日固定时刻采集已完成（由调用方在采集成功后调用）。"""
        self._last_daily_date = (now or datetime.now()).date()

    # ------------------------------------------------------------------ 事件
    def on_task_start(self, now: datetime = None) -> None:
        """脚本启动：允许立刻采（清掉最小间隔限制）。"""
        self._last_collected_at = None

    def on_task_end(self) -> None:
        """脚本结束：允许立刻采。"""
        self._last_collected_at = None


def build_plan(interval_seconds: int = 0,
               daily_at=None,
               heartbeat_seconds: int = 0) -> CollectPlan:
    """从配置构造采集计划。

    `interval_seconds` 兼容旧配置：若显式给了间隔且大于心跳，就用它当心跳，
    这样老用户升级后行为不会突变。
    """
    hb = heartbeat_seconds
    if interval_seconds and interval_seconds > 0:
        hb = max(hb, interval_seconds)

    daily = parse_time_of_day(daily_at) if daily_at else parse_time_of_day(DEFAULT_DAILY_AT)

    return CollectPlan(
        min_gap_seconds=60,
        daily_at=daily,
        heartbeat_seconds=hb,
    )
