"""夜间静默时段：北京时间 20:00 至次日 04:00 默认关闭监听。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

CN_TZ = timezone(timedelta(hours=8))
QUIET_START_HOUR = 20
QUIET_END_HOUR = 4
QUIET_WINDOW_LABEL = "20:00–04:00"


def to_cn(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(CN_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=CN_TZ)
    return now.astimezone(CN_TZ)


def now_cn() -> datetime:
    return datetime.now(CN_TZ)


def in_quiet_hours(now: datetime | None = None) -> bool:
    hour = to_cn(now).hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def quiet_period_key(now: datetime | None = None) -> str:
    """返回当前静默时段对应的结束日期，用于让手动打开只覆盖本次夜间。"""
    cn = to_cn(now)
    if cn.hour >= QUIET_START_HOUR:
        return (cn + timedelta(days=1)).date().isoformat()
    return cn.date().isoformat()


def quiet_info(now: datetime | None = None) -> dict:
    cn = to_cn(now)
    quiet = in_quiet_hours(cn)
    if quiet:
        change = cn.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
        if cn.hour >= QUIET_START_HOUR:
            change += timedelta(days=1)
    else:
        change = cn.replace(hour=QUIET_START_HOUR, minute=0, second=0, microsecond=0)
        if cn.hour >= QUIET_START_HOUR:
            change += timedelta(days=1)
    return {
        "quiet_now": quiet,
        "quiet_hours": True,
        "quiet_start": f"{QUIET_START_HOUR:02d}:00",
        "quiet_end": f"{QUIET_END_HOUR:02d}:00",
        "window": QUIET_WINDOW_LABEL,
        "timezone": "Asia/Shanghai",
        "next_change": change.isoformat(timespec="seconds"),
        "seconds_to_change": max(0, int((change - cn).total_seconds())),
    }
