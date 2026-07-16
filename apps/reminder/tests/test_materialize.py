from __future__ import annotations

import datetime

from apps.reminder.app.materialize import materialize
from contracts.v1.plan import ScheduleIntent


def _schedule(**overwrites: object) -> ScheduleIntent:
    base: dict[str, object] = {
        "anchor_field": "dueDate",
        "anchor_value": "2026-09-15",
        "offset_days": 7,
        "direction": "before",
        "fire_local_time": "09:00",
        "timezone": "Asia/Kolkata",
    }
    base.update(overwrites)
    return ScheduleIntent(**base)  # type: ignore[arg-type]


def test_before_offset_in_kolkata_is_0330_utc() -> None:
    fire = materialize(_schedule(), source_resource_version=7, rule_version="tender-due-date/v1")
    # 2026-09-15 minus 7 days = 2026-09-08; 09:00 IST (UTC+5:30, no DST) = 03:30 UTC
    assert fire.fire_at_utc == datetime.datetime(2026, 9, 8, 3, 30, tzinfo=datetime.UTC)
    assert fire.provenance.dst_decision == "none"
    assert fire.provenance.rule_version == "tender-due-date/v1"
    assert fire.provenance.source_resource_version == 7
    assert fire.provenance.tz_database_version


def test_after_offset_advances_the_anchor() -> None:
    fire = materialize(
        _schedule(anchor_value="2026-08-01", offset_days=1, direction="after"),
        source_resource_version=1,
        rule_version="r",
    )
    assert fire.fire_at_utc == datetime.datetime(2026, 8, 2, 3, 30, tzinfo=datetime.UTC)


def test_dst_gap_is_forward_skipped() -> None:
    # Berlin spring-forward 2024-03-31: 02:00 -> 03:00, so 02:30 does not exist.
    fire = materialize(
        _schedule(
            anchor_value="2024-03-31",
            offset_days=0,
            fire_local_time="02:30",
            timezone="Europe/Berlin",
        ),
        source_resource_version=1,
        rule_version="r",
    )
    assert fire.provenance.dst_decision == "gap_forward_skip"
    # forward-skipped to 03:30 CEST (UTC+2) = 01:30 UTC
    assert fire.fire_at_utc == datetime.datetime(2024, 3, 31, 1, 30, tzinfo=datetime.UTC)


def test_dst_overlap_keeps_the_earlier_instant() -> None:
    # Berlin fall-back 2024-10-27: 03:00 -> 02:00, so 02:30 occurs twice.
    fire = materialize(
        _schedule(
            anchor_value="2024-10-27",
            offset_days=0,
            fire_local_time="02:30",
            timezone="Europe/Berlin",
        ),
        source_resource_version=1,
        rule_version="r",
    )
    assert fire.provenance.dst_decision == "overlap_first"
    # earlier (CEST, UTC+2) = 00:30 UTC
    assert fire.fire_at_utc == datetime.datetime(2024, 10, 27, 0, 30, tzinfo=datetime.UTC)


def _weekend_to_monday(d: datetime.date) -> tuple[bool, datetime.date, str]:
    if d.weekday() >= 5:
        return False, d + datetime.timedelta(days=7 - d.weekday()), "fake-cal/v1"
    return True, d, "fake-cal/v1"


def test_business_calendar_shifts_non_working_day() -> None:
    # 2024-01-06 is a Saturday -> shifted to Monday 2024-01-08.
    fire = materialize(
        _schedule(anchor_value="2024-01-06", offset_days=0),
        source_resource_version=1,
        rule_version="r",
        calendar=_weekend_to_monday,
    )
    assert fire.provenance.calendar_adjustment == "shifted_to_working_day"
    assert fire.provenance.calendar_version == "fake-cal/v1"
    assert fire.fire_at_utc == datetime.datetime(2024, 1, 8, 3, 30, tzinfo=datetime.UTC)


def test_materialize_is_deterministic() -> None:
    a = materialize(_schedule(), source_resource_version=7, rule_version="r")
    b = materialize(_schedule(), source_resource_version=7, rule_version="r")
    assert a.fire_at_utc == b.fire_at_utc
    assert a.model_dump(mode="json") == b.model_dump(mode="json")
