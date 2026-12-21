# This Python file uses the following encoding: utf-8
"""防风控作息看守器: 睡眠窗 / 每日活跃上限 / 强制长休息, 由 Script 持有。"""
import math
from datetime import datetime, timedelta


def pending_due(next_runs, wake, now) -> bool:
    """任一 pending 任务在 antiban 推迟后是否已到期。
    effective = max(next_run, wake)（wake 为 None 时即 next_run）；
    任一 effective <= now 返回 True。纯函数，不读时钟、不改状态。
    """
    for next_run in next_runs:
        effective = max(next_run, wake) if wake is not None else next_run
        if effective <= now:
            return True
    return False


class AntiBanGuard:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._active_date = None
        self._active_seconds_today = 0.0
        self._rest_until = None

    @staticmethod
    def _in_sleep_window(t, start, end) -> bool:
        if start == end:
            return False
        if start < end:
            return start <= t < end
        return t >= start or t < end

    @staticmethod
    def _next_time_point(now: datetime, end) -> datetime:
        candidate = now.replace(hour=end.hour, minute=end.minute, second=end.second, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate

    def _roll_day(self, today) -> None:
        if self._active_date != today:
            self._active_date = today
            self._active_seconds_today = 0.0

    def record_active(self, seconds: float) -> None:
        try:
            seconds = float(seconds)
        except (TypeError, ValueError, OverflowError) as e:
            raise ValueError("活跃时长必须是有限非负数") from e
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("活跃时长必须是有限非负数")
        self._roll_day(datetime.now().date())
        self._active_seconds_today += seconds

    def wake_time(self, now: datetime, config):
        if not config.enable:
            return None
        wake = None
        if self._in_sleep_window(now.time(), config.sleep_start, config.sleep_end):
            wake = self._next_time_point(now, config.sleep_end)
        limit = config.daily_active_limit.total_seconds()
        if limit > 0:
            self._roll_day(now.date())
            if self._rest_until and now < self._rest_until:
                wake = max(wake, self._rest_until) if wake else self._rest_until
            elif self._active_seconds_today >= limit:
                duration = config.long_rest_duration
                if duration.total_seconds() <= 0:
                    # 非正休息时长回退为一小时，避免立即重复触发
                    duration = timedelta(hours=1)
                self._rest_until = now + duration
                self._active_seconds_today = 0.0
                wake = max(wake, self._rest_until) if wake else self._rest_until
        return wake
