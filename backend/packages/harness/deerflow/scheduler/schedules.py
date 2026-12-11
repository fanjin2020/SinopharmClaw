from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

MAX_INTERVAL_SECONDS = 30 * 24 * 60 * 60


def should_advance_schedule_cursor(schedule_type: str, *, trigger: str) -> bool:
    """Recurring manual trials keep the scheduled cursor, even when overdue."""
    return trigger != "manual" or schedule_type == "once"


def validate_timezone(timezone_name: str) -> str:
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, OSError, ValueError):
        # 一个tzdata目录名称如"Europe"会起IsA DirectyError
        # (一种OSError)和畸形的键起 ValueError;都是未知的区域。
        raise ValueError(f"Unknown timezone: {timezone_name}") from None
    return timezone_name


def normalize_cron_expression(expr: str) -> str:
    parts = [part for part in expr.split() if part]
    if len(parts) != 5:
        raise ValueError("Cron expression must contain exactly 5 fields")
    return " ".join(parts)


def parse_interval_seconds(schedule_spec: dict[str, object]) -> int:
    raw = schedule_spec.get("every_seconds")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError("interval schedule requires every_seconds as a positive integer")
    return raw


def _is_fixed_time_cron(cron_expr: str) -> bool:
    """Return whether a cron expression specifies a single fixed minute and hour.

    Expressions with wildcards ('*'), steps ('/'), ranges ('-'), or lists (',')
    in either the minute or hour field (e.g. '0 0-23 * * *' or '*/15 2 * * *')
    fire multiple times and should preserve all occurrences across repeated hours.
    """
    parts = cron_expr.strip().split()
    if len(parts) >= 2:
        minute, hour = parts[0], parts[1]
        special = ("*", "/", "-", ",")
        return not any(ch in minute or ch in hour for ch in special)
    return False


def _is_ambiguous_datetime(dt: datetime) -> bool:
    """Return whether a local datetime is ambiguous (e.g. during a DST fall-back)."""
    return dt.replace(fold=0).utcoffset() != dt.replace(fold=1).utcoffset()


def next_run_at(
    schedule_type: str,
    schedule_spec: dict[str, object],
    timezone_name: str,
    *,
    now: datetime,
) -> datetime | None:
    validate_timezone(timezone_name)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    if schedule_type == "once":
        run_at_raw = schedule_spec.get("run_at")
        if not isinstance(run_at_raw, str):
            raise ValueError("once schedule requires run_at")
        run_at = datetime.fromisoformat(run_at_raw)
        if run_at.tzinfo is None:
            # 天真 run_at 指"任务所宣布的时区
            # 中墙上小时",与克龙时间表如何解释相匹配。
            run_at = run_at.replace(tzinfo=ZoneInfo(timezone_name))
        # 规范化为 UTC 就像树枝一样: next_run_at
        # 持续到时区丢弃列( Q)SQLite),
        # 其中非 --UTC 实际火力时间由全部火力变化。
        run_at = run_at.astimezone(UTC)
        return run_at if run_at > now else None

    if schedule_type == "cron":
        cron_expr = normalize_cron_expression(str(schedule_spec.get("cron", "")))
        zone = ZoneInfo(timezone_name)
        local_now = now.astimezone(zone)
        it = croniter(cron_expr, local_now)
        next_local = it.get_next(datetime)
        if next_local.tzinfo is None:
            next_local = next_local.replace(tzinfo=zone)

        # 在一次防日倒计时 e.g 中,03:00 - > 02:00,
        # 模糊的相壁时钟重复了两次。 croniter返回了
        # 两次出错(第一次为折叠=0,第二次为折叠=1),对于固定时
        # 间任务(无论分钟或小时均不含"*"),在同一日历日跑两次
        # 违反克龙合同(Vixie cron / POSIX ).
        # 行为。 跳过第二次发生( 倍= 1) 以保留每天一次的语义， 同时
        # 让通配符时间表 e.g. '0 * * * * *' 每小时起火。
        if next_local.fold == 1 and _is_fixed_time_cron(cron_expr) and _is_ambiguous_datetime(next_local):
            next_local = it.get_next(datetime)
            if next_local.tzinfo is None:
                next_local = next_local.replace(tzinfo=zone)

        return next_local.astimezone(UTC)
    if schedule_type == "interval":
        every_seconds = parse_interval_seconds(schedule_spec)
        return now.astimezone(UTC) + timedelta(seconds=every_seconds)

    raise ValueError(f"Unsupported schedule_type: {schedule_type}")
