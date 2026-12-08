"""cron 表达式解析与下次触发时间计算（T13，P1-08）。

本模块的「cron 表达式」指的是标准 5 字段 vixie cron（分 时 日 月 周）+
``@`` 别名（@hourly/@daily/@weekly/@monthly/@yearly），不是 systemd timer
或自然语言调度。

语义口径：

- ``*`` 通配；``a-b`` 范围；``a,b`` 列表；``*/n`` 步进（含 ``a/n`` 起点步进）；
- 月/周字段支持英文名（JAN-DEC / SUN-SAT）；dow 0/7 均为周日；
- **dom/dow OR 语义**（vixie 标准）：两者均受限（非 ``*``）时任一命中即触发；
  否则为普通 AND（受限一侧必须命中）。

解析失败抛 :class:`CronParseError`，message 指明第几个字段与原因。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
DOW_NAMES = {
    "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}

FIELD_SPECS = (
    (0, 59, "分钟"),
    (0, 23, "小时"),
    (1, 31, "日"),
    (1, 12, "月"),
    (0, 7, "周"),
)

ALIASES: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}


class CronParseError(ValueError):
    """cron 表达式非法（message 含字段位置与原因明细）。"""


@dataclass(frozen=True)
class CronExpr:
    """解析后的 cron 表达式。``dom/dow`` 为 ``None`` 表示 ``*`` 通配。"""

    minutes: frozenset[int]
    hours: frozenset[int]
    doms: frozenset[int] | None
    months: frozenset[int]
    dows: frozenset[int] | None
    source: str

    @property
    def dom_restricted(self) -> bool:
        return self.doms is not None

    @property
    def dow_restricted(self) -> bool:
        return self.dows is not None


def _parse_value(
    raw: str, lo: int, hi: int, field_no: int, field_name: str, names: dict[str, int]
) -> int:
    text = raw.strip()
    resolved = names.get(text.lower(), None)
    if resolved is None:
        try:
            resolved = int(text)
        except ValueError as exc:
            raise CronParseError(
                f"第 {field_no} 字段（{field_name}）：无法解析值 {raw!r}"
            ) from exc
    if not lo <= resolved <= hi:
        raise CronParseError(
            f"第 {field_no} 字段（{field_name}）：值 {resolved} 超出范围 {lo}-{hi}"
        )
    return resolved


def _parse_field(field: str, field_no: int) -> frozenset[int]:
    """解析单字段为值集合（裸 ``*`` 的 dom/dow 通配在 parse_cron 层处理）。"""
    lo, hi, name = FIELD_SPECS[field_no - 1]
    names = MONTH_NAMES if field_no == 4 else (DOW_NAMES if field_no == 5 else {})
    values: set[int] = set()
    for part in field.split(","):
        token = part.strip()
        if not token:
            raise CronParseError(f"第 {field_no} 字段（{name}）：存在空子项")
        step = 1
        base = token
        if "/" in token:
            base, step_text = token.split("/", 1)
            try:
                step = int(step_text)
            except ValueError as exc:
                raise CronParseError(
                    f"第 {field_no} 字段（{name}）：步进 {step_text!r} 不是整数"
                ) from exc
            if step <= 0:
                raise CronParseError(f"第 {field_no} 字段（{name}）：步进必须为正整数")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            left, right = base.split("-", 1)
            start = _parse_value(left, lo, hi, field_no, name, names)
            end = _parse_value(right, lo, hi, field_no, name, names)
            if start > end:
                raise CronParseError(
                    f"第 {field_no} 字段（{name}）：范围起点 {start} 大于终点 {end}"
                )
        else:
            start = _parse_value(base, lo, hi, field_no, name, names)
            # vixie 口径：单值带步进（N/step）= N 到上限步进
            end = hi if step != 1 else start
        values.update(v for v in range(start, end + 1) if (v - start) % step == 0)
    if not values:
        raise CronParseError(f"第 {field_no} 字段（{name}）：未产生任何有效值")
    return frozenset(values)


def parse_cron(expr: str) -> CronExpr:
    """解析 5 字段 cron 表达式或 ``@`` 别名；非法抛 :class:`CronParseError`。"""
    text = expr.strip()
    if not text:
        raise CronParseError("cron 表达式为空")
    lowered = text.lower()
    if lowered in ALIASES:
        text = ALIASES[lowered]
    fields = text.split()
    if len(fields) != 5:
        raise CronParseError(
            f"cron 表达式需 5 个字段（分 时 日 月 周），实际 {len(fields)} 个：{text!r}"
        )

    minutes = _parse_field(fields[0], 1)
    hours = _parse_field(fields[1], 2)
    # dom/dow 裸 ``*`` = 通配（None），决定 vixie OR 语义是否生效
    doms = None if fields[2].strip() == "*" else _parse_field(fields[2], 3)
    months = _parse_field(fields[3], 4)
    dows = None if fields[4].strip() == "*" else _parse_field(fields[4], 5)
    # vixie 口径：dow 7 视为周日（0）
    if dows is not None and 7 in dows:
        dows = frozenset((dows - {7}) | {0})
    return CronExpr(
        minutes=minutes,
        hours=hours,
        doms=doms,
        months=months,
        dows=dows,
        source=text,
    )


def _cron_dow(dt: datetime) -> int:
    """cron 周序号（0=周日）；Python weekday() 周一=0。"""
    return (dt.weekday() + 1) % 7


def matches(expr: CronExpr, dt: datetime) -> bool:
    """判定 ``dt``（分钟精度）是否命中表达式（dom/dow 双受限时 OR）。"""
    if dt.minute not in expr.minutes:
        return False
    if dt.hour not in expr.hours:
        return False
    if dt.month not in expr.months:
        return False
    dom_ok = expr.doms is None or dt.day in expr.doms
    dow_ok = expr.dows is None or _cron_dow(dt) in expr.dows
    if expr.dom_restricted and expr.dow_restricted:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def next_run(expr: CronExpr, after: datetime) -> datetime:
    """计算严格晚于 ``after`` 的下一次触发时刻（时区随 ``after``）。"""
    dt = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    tz = after.tzinfo
    horizon = after + timedelta(days=366 * 5)
    while dt < horizon:
        if dt.month not in expr.months:
            year, month = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
            dt = datetime(year, month, 1, tzinfo=tz)
            continue
        dom_ok = expr.doms is None or dt.day in expr.doms
        dow_ok = expr.dows is None or _cron_dow(dt) in expr.dows
        if expr.dom_restricted and expr.dow_restricted:
            day_ok = dom_ok or dow_ok
        else:
            day_ok = dom_ok and dow_ok
        if not day_ok:
            dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.hour not in expr.hours:
            dt = (dt + timedelta(hours=1)).replace(minute=0)
            continue
        if dt.minute not in expr.minutes:
            dt = dt + timedelta(minutes=1)
            continue
        return dt
    raise CronParseError(f"表达式 {expr.source!r} 在 5 年窗口内无触发时刻")


def utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "ALIASES",
    "CronExpr",
    "CronParseError",
    "matches",
    "next_run",
    "parse_cron",
    "utc_now",
]
