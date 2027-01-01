from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.catalog import (
    LOA_WARRANTY_EXPIRY_BINDING,
    LOA_WARRANTY_EXPIRY_RELEASE,
    PO_APPROVAL_PENDING_BINDING,
    PO_APPROVAL_PENDING_RELEASE,
    TENDER_DUE_DATE_BINDING,
    TENDER_DUE_DATE_RELEASE,
)
from apps.reminder.app.database.models import (
    AutomationBindingPublication,
    PolicyReleasePublication,
)
from apps.reminder.app.publication import (
    PublicationConflict,
    ReleaseNotPublished,
    publish_binding,
    publish_release,
)
from contracts.v1.release import FieldScheduleTrigger


async def test_release_and_binding_publication_is_idempotent(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        first_release = await publish_release(session, TENDER_DUE_DATE_RELEASE)
        second_release = await publish_release(session, TENDER_DUE_DATE_RELEASE)
        first_binding = await publish_binding(
            session, TENDER_DUE_DATE_BINDING, TENDER_DUE_DATE_RELEASE
        )
        second_binding = await publish_binding(
            session, TENDER_DUE_DATE_BINDING, TENDER_DUE_DATE_RELEASE
        )
        await session.commit()

    assert first_release.created is True and second_release.created is False
    assert first_release.record_id == second_release.record_id
    assert first_binding.created is True and second_binding.created is False
    assert first_binding.record_id == second_binding.record_id

    async with sessions() as session:
        release_count = await session.scalar(select(func.count(PolicyReleasePublication.id)))
        binding_count = await session.scalar(select(func.count(AutomationBindingPublication.id)))
        release_row = (await session.execute(select(PolicyReleasePublication))).scalar_one()
        binding_row = (await session.execute(select(AutomationBindingPublication))).scalar_one()
    assert (release_count, binding_count) == (1, 1)
    assert release_row.canonical_payload == TENDER_DUE_DATE_RELEASE.canonical_bytes()
    assert binding_row.release_digest == release_row.release_digest


async def test_data_only_loa_release_publishes_idempotently(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        release = await publish_release(session, LOA_WARRANTY_EXPIRY_RELEASE)
        binding = await publish_binding(
            session, LOA_WARRANTY_EXPIRY_BINDING, LOA_WARRANTY_EXPIRY_RELEASE
        )
        replay = await publish_release(session, LOA_WARRANTY_EXPIRY_RELEASE)
        await session.commit()
    assert release.created and binding.created
    assert not replay.created


async def test_binding_requires_exact_existing_release_without_duplicating_it(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        with pytest.raises(ReleaseNotPublished):
            await publish_binding(session, PO_APPROVAL_PENDING_BINDING, PO_APPROVAL_PENDING_RELEASE)

        await publish_release(session, TENDER_DUE_DATE_RELEASE)
        with pytest.raises(PublicationConflict):
            await publish_binding(
                session, PO_APPROVAL_PENDING_BINDING, TENDER_DUE_DATE_RELEASE
            )

        count = await session.scalar(select(func.count(PolicyReleasePublication.id)))
    assert count == 1


async def test_release_and_binding_identity_conflicts_fail_closed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    changed_release = TENDER_DUE_DATE_RELEASE.model_copy(
        update={"message_template_ref": PO_APPROVAL_PENDING_RELEASE.message_template_ref}
    )
    tender_trigger = TENDER_DUE_DATE_BINDING.trigger
    assert isinstance(tender_trigger, FieldScheduleTrigger)
    changed_trigger = tender_trigger.model_copy(
        update={
            "business_calendar_ref": tender_trigger.business_calendar_ref.model_copy(
                update={"resource_id": "different-calendar"}
            ),
        }
    )
    changed_binding = TENDER_DUE_DATE_BINDING.model_copy(update={"trigger": changed_trigger})

    async with sessions() as session:
        await publish_release(session, TENDER_DUE_DATE_RELEASE)
        await publish_binding(session, TENDER_DUE_DATE_BINDING, TENDER_DUE_DATE_RELEASE)
        with pytest.raises(PublicationConflict, match="release identity"):
            await publish_release(session, changed_release)
        with pytest.raises(PublicationConflict, match="binding identity"):
            await publish_binding(session, changed_binding, TENDER_DUE_DATE_RELEASE)
