from __future__ import annotations

import datetime

import pytest

from apps.reminder.app.policies import (
    PolicyReleaseConflict,
    get_release,
    list_releases,
    register_release,
)
from contracts.v1.policy import ReminderPolicy
from contracts.v1.policy_release import MessageTemplateRef, ReminderPolicyRelease

_POLICY = ReminderPolicy(
    policy_id="tender-due-date",
    version=1,
    subject_resource_type="erp.tender/v1",
    event_type="due_date",
    reminder_key_namespace="tender",
    anchor_field="dueDate",
    offset_days=7,
)


def _release(template_version: int = 3) -> ReminderPolicyRelease:
    return ReminderPolicyRelease(
        policy=_POLICY,
        completion_criterion="business_acknowledgement",
        acknowledgement_window=datetime.timedelta(hours=48),
        template=MessageTemplateRef(template_id="tender_due_reminder", version=template_version),
    )


async def test_registered_release_is_retrievable_by_policy_and_version(sessions) -> None:
    release = _release()
    async with sessions() as session:
        await register_release(session, release)
        await session.commit()

    async with sessions() as session:
        stored = await get_release(session, "tender-due-date", 1)

    assert stored is not None
    assert ReminderPolicyRelease.model_validate(stored.payload) == release
    assert stored.release_digest.startswith("sha256:")


async def test_registering_an_identical_release_again_does_not_duplicate(sessions) -> None:
    async with sessions() as session:
        await register_release(session, _release())
        await register_release(session, _release())
        await session.commit()

    async with sessions() as session:
        releases = await list_releases(session, "tender-due-date")

    assert [r.policy_version for r in releases] == [1]


async def test_same_version_with_different_content_is_rejected(sessions) -> None:
    async with sessions() as session:
        await register_release(session, _release(template_version=3))
        with pytest.raises(PolicyReleaseConflict):
            await register_release(session, _release(template_version=4))


async def test_unregistered_version_is_not_found(sessions) -> None:
    async with sessions() as session:
        assert await get_release(session, "tender-due-date", 99) is None
