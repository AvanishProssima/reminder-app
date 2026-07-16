from __future__ import annotations

import datetime

from contracts.v1.audience import AudienceResolution, measure_audience_drift
from contracts.v1.identifiers import PersonReference

_RESOLVED_AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def _res(ids: list[str]) -> AudienceResolution:
    return AudienceResolution(
        person_refs=[PersonReference(installation_id="contact", resource_id=i) for i in ids],
        resolved_at=_RESOLVED_AT,
        selector_digest="sha256:spec",
    )


def test_no_drift_when_identical() -> None:
    drift = measure_audience_drift(_res(["a", "b"]), _res(["a", "b"]))
    assert drift.added == [] and drift.removed == []
    assert drift.cardinality_within_bounds


def test_small_change_within_bounds() -> None:
    drift = measure_audience_drift(_res(["a", "b", "c", "d"]), _res(["a", "b", "c", "e"]))
    assert drift.added == ["e"] and drift.removed == ["d"]
    assert drift.cardinality_within_bounds  # 2/4 == 0.5 <= 0.5


def test_large_change_out_of_bounds() -> None:
    drift = measure_audience_drift(
        _res(["a", "b"]), _res(["a", "c", "d", "e"]), max_delta_ratio=0.5
    )
    assert not drift.cardinality_within_bounds
