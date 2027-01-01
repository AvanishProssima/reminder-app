"""The fakes must keep the promises the real Apps are specified to keep.

If a stand-in drifts from its contract, every workflow test built on it is proving
nothing. Expected values here come from the platform contracts, not from the fakes.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.reminder.test_support import FakeErp, FakeWhatsApp
from apps.reminder.test_support.fake_whatsapp import (
    IntentUnknown,
    InvocationConflict,
    ProviderRejected,
    ResponseLost,
)
from contracts.v1.delivery import EffectReceipt, PrepareRequest, SendPreparedRequest
from contracts.v1.identifiers import PersonReference, ResourceReference

PERSON = PersonReference(installation_id="contact", resource_id="person_javed")
TEMPLATE = PrepareRequest(
    template_id="tender_due_reminder",
    template_version=3,
    variables={"tender": "T-101", "due": "2026-09-15"},
)


def _send(intent, **over) -> SendPreparedRequest:
    fields = dict(
        intent_ref=intent.intent_ref,
        intent_digest=intent.intent_digest,
        person=PERSON,
        business_reference="occ_1",
        invocation_id="inv_1",
    )
    fields.update(over)
    return SendPreparedRequest(**fields)


async def test_prepare_is_deterministic_for_the_same_template_and_values() -> None:
    whatsapp = FakeWhatsApp()
    first = await whatsapp.prepare(TEMPLATE)
    second = await whatsapp.prepare(TEMPLATE)
    moved = await whatsapp.prepare(
        TEMPLATE.model_copy(update={"variables": {"tender": "T-102", "due": "2026-09-15"}})
    )

    assert first == second
    assert moved.intent_digest != first.intent_digest


async def test_an_exact_send_replay_returns_the_original_receipt_and_sends_nothing_new() -> None:
    whatsapp = FakeWhatsApp()
    intent = await whatsapp.prepare(TEMPLATE)
    first = await whatsapp.send_prepared(_send(intent))
    replay = await whatsapp.send_prepared(_send(intent))

    assert replay.effect_receipt == first.effect_receipt
    assert len(whatsapp.sends) == 1


async def test_reusing_an_invocation_id_with_a_different_request_is_a_conflict() -> None:
    whatsapp = FakeWhatsApp()
    intent = await whatsapp.prepare(TEMPLATE)
    await whatsapp.send_prepared(_send(intent))
    other_person = PersonReference(installation_id="contact", resource_id="person_meera")

    with pytest.raises(InvocationConflict):
        await whatsapp.send_prepared(_send(intent, person=other_person))


async def test_sending_an_intent_that_was_never_prepared_is_rejected() -> None:
    whatsapp = FakeWhatsApp()

    with pytest.raises(IntentUnknown):
        never_rendered = SimpleNamespace(
            intent_ref="whatsapp-rendered://nope", intent_digest="sha256:nope"
        )
        await whatsapp.send_prepared(_send(never_rendered))


async def test_a_lost_response_leaves_a_committed_receipt_for_reconciliation() -> None:
    whatsapp = FakeWhatsApp()
    intent = await whatsapp.prepare(TEMPLATE)
    whatsapp.on_send(whatsapp.release_without_response)

    with pytest.raises(ResponseLost):
        await whatsapp.send_prepared(_send(intent))

    receipt = await whatsapp.reconcile_invocation("inv_1")
    assert receipt.effect == "committed"
    assert len(whatsapp.sends) == 1


async def test_an_invocation_that_never_happened_reconciles_as_absent() -> None:
    whatsapp = FakeWhatsApp()

    assert await whatsapp.reconcile_invocation("inv_never") == EffectReceipt(
        invocation_id="inv_never", effect="absent"
    )


async def test_a_provider_rejection_releases_no_effect() -> None:
    whatsapp = FakeWhatsApp()
    intent = await whatsapp.prepare(TEMPLATE)

    async def reject(_request: SendPreparedRequest) -> None:
        raise ProviderRejected("template not approved for this locale")

    whatsapp.on_send(reject)
    with pytest.raises(ProviderRejected):
        await whatsapp.send_prepared(_send(intent))

    assert whatsapp.sends == []
    assert (await whatsapp.reconcile_invocation("inv_1")).effect == "absent"


async def test_published_events_carry_the_invocation_and_business_reference() -> None:
    whatsapp = FakeWhatsApp()
    intent = await whatsapp.prepare(TEMPLATE)
    await whatsapp.send_prepared(_send(intent))
    whatsapp.emit("inv_1", "delivered")

    event = whatsapp.outbox[0]
    assert event.invocation_id == "inv_1"
    assert event.business_reference == "occ_1"
    assert event.channel_message_ref.startswith("wamsg_")


async def test_erp_revalidation_returns_a_fresh_copy_and_notices_deletion() -> None:
    erp = FakeErp()
    subject = ResourceReference(
        installation_id="erp", resource_type="erp.tender/v1", resource_id="tender_A"
    )
    from contracts.v1.delivery import RevalidatedSubject

    erp.put(
        RevalidatedSubject(subject=subject, source_version=7, fields={"status": "ACTIVE"})
    )
    first = await erp.revalidate(subject)
    first.fields["status"] = "TAMPERED"

    assert (await erp.revalidate(subject)).fields == {"status": "ACTIVE"}

    erp.remove(subject)
    with pytest.raises(Exception, match="gone"):
        await erp.revalidate(subject)
