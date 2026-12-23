"""5 字段 cron 解析与下次执行时间计算（无第三方依赖）。

字段：``分 时 日 月 周``；支持 ``*``、列表 ``,``、区间 ``-``、步进 ``/``；
周字段 ``0/7=周日``。日与周同时受限时按标准 cron 语义取 **或**。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: 字段顺序与取值范围（周 0-7，7 归一为 0）
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


class CronError(ValueError):
    """cron 表达式非法。"""


@dataclass(frozen=True)
class CronSpec:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    day_restricted: bool
    weekday_restricted: bool


def _parse_field(expr: str, low: int, high: int) -> tuple[frozenset[int], bool]:
    expr = expr.strip()
    if not expr:
        raise CronError("cron 字段为空")
    values: set[int] = set()
    restricted = expr != "*"
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise CronError(f"cron 字段非法: {expr!r}")
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            try:
                step = int(raw_step)
            except ValueError as exc:
                raise CronError(f"cron 步进非法: {expr!r}") from exc
            if step <= 0:
                raise CronError(f"cron 步进必须大于 0: {expr!r}")
        if part == "*":
            start, end = low, high
        elif "-" in part:
            raw_start, raw_end = part.split("-", 1)
            try:
                start, end = int(raw_start), int(raw_end)
            except ValueError as exc:
                raise CronError(f"cron 区间非法: {expr!r}") from exc
        else:
            try:
                start = end = int(part)
            except ValueError as exc:
                raise CronError(f"cron 数值非法: {expr!r}") from exc
        if start < low or end > high or start > end:
            raise CronError(f"cron 取值越界（{low}-{high}）: {expr!r}")
        values.update(range(start, end + 1, step))
    return frozenset(values), restricted


def parse_cron(expr: str) -> CronSpec:
    fields = str(expr or "").split()
    if len(fields) != 5:
        raise CronError("cron 需要 5 个字段：分 时 日 月 周")
    minutes, _ = _parse_field(fields[0], *_RANGES[0])
    hours, _ = _parse_field(fields[1], *_RANGES[1])
    days, day_restricted = _parse_field(fields[2], *_RANGES[2])
    months, _ = _parse_field(fields[3], *_RANGES[3])
    weekdays, weekday_restricted = _parse_field(fields[4], *_RANGES[4])
    # 7 与 0 都是周日
    weekdays = frozenset(0 if value == 7 else value for value in weekdays)
    return CronSpec(minutes, hours, days, months, weekdays,
                    day_restricted, weekday_restricted)


def validate_cron(expr: str) -> str:
    parse_cron(expr)
    return " ".join(str(expr or "").split())


def parse_timezone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "Asia/Shanghai"))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CronError(f"时区非法: {name!r}") from exc


def _matches(spec: CronSpec, moment: datetime) -> bool:
    if moment.minute not in spec.minutes or moment.hour not in spec.hours:
        return False
    if moment.month not in spec.months:
        return False
    day_ok = moment.day in spec.days
    # Python: 周一=0 … 周日=6；cron: 周日=0、周一=1 … 周六=6
    weekday = (moment.isoweekday() % 7)
    weekday_ok = weekday in spec.weekdays
    if spec.day_restricted and spec.weekday_restricted:
        return day_ok or weekday_ok
    return day_ok and weekday_ok


def next_run(expr: str, after: datetime, timezone: str = "Asia/Shanghai") -> datetime | None:
    """返回严格晚于 ``after`` 的下一个触发时间（带时区）；一年内无解返回 None。"""
    spec = parse_cron(expr)
    tz = parse_timezone(timezone)
    moment = after.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        if _matches(spec, moment):
            return moment
        moment += timedelta(minutes=1)
    return None


def describe_cron(expr: str) -> str:
    """人类可读描述（控制台列表用；无法识别时原样返回）。"""
    fields = str(expr or "").split()
    if len(fields) != 5:
        return str(expr or "")
    minute, hour, day, month, weekday = fields
    if minute.startswith("*/") and hour == "*" and day == "*" and month == "*" and weekday == "*":
        return f"每 {minute[2:]} 分钟"
    if minute == "0" and hour == "*" and day == "*" and month == "*" and weekday == "*":
        return "每小时整点"
    if minute == "0" and hour.startswith("*/") and day == "*" and month == "*" and weekday == "*":
        return f"每 {hour[2:]} 小时"
    if minute.isdigit() and hour.isdigit():
        clock = f"{int(hour):02d}:{int(minute):02d}"
        if day == "*" and month == "*" and weekday == "*":
            return f"每天 {clock}"
        if day == "*" and month == "*" and weekday.isdigit():
            names = ("周日", "周一", "周二", "周三", "周四", "周五", "周六")
            index = int(weekday) % 7
            return f"每{names[index]} {clock}"
        if month == "*" and weekday == "*" and day.isdigit():
            return f"每月 {int(day)} 日 {clock}"
    return str(expr)
