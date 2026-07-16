"""Schedule Materialization (ADR 0091, CONTEXT "Schedule Materialization").

Deterministic conversion of a Reminder Schedule Rule and exact source/calendar
evidence into a recipient occurrence's UTC fire instant plus provenance. It reads no
wall clock, no server/container/database time — only the rule, the source anchor, an
optional Business Calendar resolver, and the IANA timezone database (whose version is
recorded so the result is reproducible).
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections.abc import Callable
from zoneinfo import ZoneInfo

from contracts.v1.occurrence import (
    CalendarAdjustment,
    DstDecision,
    MaterializationProvenance,
    MaterializedFire,
)
from contracts.v1.plan import ScheduleIntent

#: A Business Calendar resolver bound by the policy to one installed App. Given a
#: candidate date it returns (is_working_day, adjusted_date, calendar_version). The
#: default (no resolver) treats every day as a working day — no hardcoded holidays.
CalendarResolver = Callable[[datetime.date], tuple[bool, datetime.date, str]]


def tz_database_version() -> str:
    return str(getattr(zoneinfo, "TZDATA_VERSION", "system"))


def materialize(
    schedule: ScheduleIntent,
    *,
    source_resource_version: int,
    rule_version: str,
    calendar: CalendarResolver | None = None,
) -> MaterializedFire:
    anchor_date = datetime.date.fromisoformat(schedule.anchor_value[:10])
    sign = 1 if schedule.direction == "after" else -1
    target_date = anchor_date + datetime.timedelta(days=sign * schedule.offset_days)

    if calendar is not None:
        _is_working, adjusted_date, calendar_version = calendar(target_date)
        adjustment: CalendarAdjustment = (
            "none" if adjusted_date == target_date else "shifted_to_working_day"
        )
    else:
        adjusted_date, calendar_version, adjustment = target_date, "none", "none"

    hour_str, minute_str = schedule.fire_local_time.split(":")[:2]
    naive = datetime.datetime.combine(
        adjusted_date, datetime.time(int(hour_str), int(minute_str))
    )
    aware, dst_decision = _localize(naive, ZoneInfo(schedule.timezone))
    fire_utc = aware.astimezone(datetime.UTC)

    provenance = MaterializationProvenance(
        rule_version=rule_version,
        source_resource_version=source_resource_version,
        observed_anchor=schedule.anchor_value,
        calendar_ref=schedule.business_calendar_ref,
        calendar_version=calendar_version,
        tz_database_version=tz_database_version(),
        dst_decision=dst_decision,
        calendar_adjustment=adjustment,
    )
    return MaterializedFire(fire_at_utc=fire_utc, provenance=provenance)


def _localize(naive: datetime.datetime, tz: ZoneInfo) -> tuple[datetime.datetime, DstDecision]:
    aware0 = naive.replace(tzinfo=tz, fold=0)
    aware1 = naive.replace(tzinfo=tz, fold=1)
    if aware0.utcoffset() == aware1.utcoffset():
        return aware0, "none"

    utc0 = aware0.astimezone(datetime.UTC)
    utc1 = aware1.astimezone(datetime.UTC)
    if utc0 < utc1:
        # wall clock occurs twice (fall-back overlap): keep the earlier instant
        return aware0, "overlap_first"

    # wall clock is skipped (spring-forward gap): forward-skip past the gap
    off0 = aware0.utcoffset()
    off1 = aware1.utcoffset()
    assert off0 is not None and off1 is not None
    shifted = naive + abs(off0 - off1)
    return shifted.replace(tzinfo=tz, fold=0), "gap_forward_skip"
