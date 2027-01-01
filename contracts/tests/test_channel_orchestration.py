from __future__ import annotations

import datetime

from contracts.v1.canonical import digest
from contracts.v1.channel import (
    ChannelMessageEvent,
    EffectReceipt,
    PreparedSendRequest,
    RenderedMessageIntent,
)
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import MaterializationProvenance
from contracts.v1.orchestration import (
    FanOutBatch,
    FanOutResult,
    RecipientOccurrenceRef,
    StartOccurrenceRequest,
    workflow_id_for,
)
from contracts.v1.plan import ScheduleIntent

NOW = datetime.datetime(2026, 7, 17, 9, 0, tzinfo=datetime.UTC)
SUBJECT = ResourceReference(
    installation_id="erp", resource_type="erp.tender/v1", resource_id="t_1"
)
PERSON = PersonReference(installation_id="contact", resource_id="person_a")
SCHEDULE = ScheduleIntent(
    anchor_field="dueDate",
    anchor_value="2026-09-15",
    offset_days=7,
    direction="before",
    fire_local_time="09:00",
    timezone="Asia/Kolkata",
)


def _ref(occ_id: str = "ro_1") -> RecipientOccurrenceRef:
    return RecipientOccurrenceRef(
        occurrence_id=occ_id,
        reminder_key="tender:t_1:due_date",
        obligation_id="ob_1",
        subject=SUBJECT,
        recipient=PERSON,
        schedule=SCHEDULE,
    )


def _prov() -> MaterializationProvenance:
    return MaterializationProvenance(
        rule_version="r/v1",
        source_resource_version=7,
        observed_anchor="2026-09-15",
        tz_database_version="2026a",
    )


# -- channel seam ----------------------------------------------------------- #


def test_rendered_message_intent_roundtrip_preserves_digest() -> None:
    intent = RenderedMessageIntent(
        intent_digest="sha256:abc",
        prepared_message_ref="prepared:ro_1",
        envelope_check_digest="sha256:env",
    )
    payload = intent.model_dump(mode="json")
    restored = RenderedMessageIntent.model_validate(payload).model_dump(mode="json")
    assert digest(payload) == digest(restored)


def test_effect_receipt_roundtrips() -> None:
    receipt = EffectReceipt(
        provider_invocation_id="send:ro_1:sha256:abc",
        outcome="provider_accepted",
        accepted_at=NOW,
    )
    restored = EffectReceipt.model_validate(receipt.model_dump(mode="json"))
    assert restored == receipt
    assert restored.outcome == "provider_accepted"


def test_prepared_send_request_carries_no_raw_address() -> None:
    req = PreparedSendRequest(
        occurrence_id="ro_1",
        recipient=PERSON,
        intent_digest="sha256:abc",
        prepared_message_ref="prepared:ro_1",
        invocation_id="send:ro_1:sha256:abc",
    )
    dumped = req.model_dump(mode="json")
    # Only opaque refs + digests ever cross this seam (ADR 0029).
    text = str(dumped)
    assert "@" not in text and "+" not in text


def test_channel_message_event_roundtrips() -> None:
    ev = ChannelMessageEvent(
        occurrence_id="ro_1", kind="delivered", observed_at=NOW, provider_message_ref="m_1"
    )
    restored = ChannelMessageEvent.model_validate(ev.model_dump(mode="json"))
    assert restored == ev


# -- orchestration ---------------------------------------------------------- #


def test_workflow_id_is_stable_and_namespaced() -> None:
    assert workflow_id_for("ro_1") == "reminder.recipient-occurrence:ro_1"
    assert workflow_id_for("ro_1") == workflow_id_for("ro_1")


def test_start_occurrence_request_roundtrip_preserves_digest() -> None:
    req = StartOccurrenceRequest(
        occurrence=_ref(),
        fire_at_utc=NOW,
        provenance=_prov(),
        completion_criterion="read",
        deadline_utc=NOW,
    )
    payload = req.model_dump(mode="json")
    restored = StartOccurrenceRequest.model_validate(payload)
    assert digest(restored.model_dump(mode="json")) == digest(payload)


def test_fanout_result_serializes_with_skew() -> None:
    result = FanOutResult(
        batch_id="b1",
        started=3,
        skipped_already_running=0,
        failed=0,
        started_at=[NOW, NOW, NOW],
        start_skew_ms=12,
    )
    payload = result.model_dump(mode="json")
    restored = FanOutResult.model_validate(payload)
    assert restored.started == 3
    assert restored.start_skew_ms == 12


def test_fanout_batch_roundtrips() -> None:
    requests = [
        StartOccurrenceRequest(
            occurrence=_ref(f"ro_{i}"), fire_at_utc=NOW, provenance=_prov()
        )
        for i in range(3)
    ]
    batch = FanOutBatch(batch_id="b1", requests=requests)
    restored = FanOutBatch.model_validate(batch.model_dump(mode="json"))
    assert len(restored.requests) == 3
    assert restored.requests[0].occurrence.occurrence_id == "ro_0"
