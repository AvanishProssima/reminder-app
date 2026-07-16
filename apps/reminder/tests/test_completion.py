from __future__ import annotations

from contracts.v1.completion import completion_satisfied
from contracts.v1.occurrence import RecipientOccurrenceState as S


def test_delivered_criterion_requires_delivery_evidence() -> None:
    assert completion_satisfied("delivered", S.delivered, False)
    assert not completion_satisfied("delivered", S.provider_accepted, False)


def test_business_acknowledgement_always_satisfies() -> None:
    assert completion_satisfied("delivered", S.provider_accepted, True)
    assert completion_satisfied("business_acknowledgement", S.planned, True)


def test_business_acknowledgement_criterion_requires_ack() -> None:
    assert not completion_satisfied("business_acknowledgement", S.delivered, False)


def test_read_criterion() -> None:
    assert completion_satisfied("read", S.read, False)
    assert not completion_satisfied("read", S.delivered, False)
