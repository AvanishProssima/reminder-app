from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.database.models import (
    AutomationBindingPublication,
    PolicyReleasePublication,
)
from contracts.v1.release import AutomationBinding, PolicyRelease, validate_binding_release


class PublicationConflict(Exception):
    """An immutable publication identity was reused for different canonical bytes."""


class ReleaseNotPublished(Exception):
    """A binding selected a release that has not been published exactly."""


@dataclass(frozen=True)
class PublicationOutcome:
    record_id: str
    digest: str
    created: bool


async def publish_release(session: AsyncSession, release: PolicyRelease) -> PublicationOutcome:
    payload = release.canonical_bytes()
    release_digest = release.content_digest()
    existing = (
        await session.execute(
            select(PolicyReleasePublication).where(
                PolicyReleasePublication.policy_id == release.policy_id,
                PolicyReleasePublication.release_version == release.release_version,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.release_digest != release_digest or existing.canonical_payload != payload:
            raise PublicationConflict("policy release identity already has different content")
        return PublicationOutcome(existing.id, existing.release_digest, False)

    record = PolicyReleasePublication(
        policy_id=release.policy_id,
        release_version=release.release_version,
        release_digest=release_digest,
        canonical_payload=payload,
        schema_version=release.schema_version,
    )
    session.add(record)
    await session.flush()
    return PublicationOutcome(record.id, release_digest, True)


async def publish_binding(
    session: AsyncSession,
    binding: AutomationBinding,
    release: PolicyRelease,
) -> PublicationOutcome:
    try:
        validate_binding_release(binding, release)
    except ValueError as exc:
        raise PublicationConflict(str(exc)) from exc

    release_record = (
        await session.execute(
            select(PolicyReleasePublication).where(
                PolicyReleasePublication.policy_id == binding.release_ref.policy_id,
                PolicyReleasePublication.release_version == binding.release_ref.release_version,
            )
        )
    ).scalar_one_or_none()
    if (
        release_record is None
        or release_record.release_digest != binding.release_ref.release_digest
    ):
        raise ReleaseNotPublished("binding requires the exact immutable release publication")

    payload = binding.canonical_bytes()
    binding_digest = binding.content_digest()
    existing = (
        await session.execute(
            select(AutomationBindingPublication).where(
                AutomationBindingPublication.binding_id == binding.binding_id,
                AutomationBindingPublication.binding_version == binding.binding_version,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.binding_digest != binding_digest or existing.canonical_payload != payload:
            raise PublicationConflict("automation binding identity already has different content")
        return PublicationOutcome(existing.id, existing.binding_digest, False)

    record = AutomationBindingPublication(
        binding_id=binding.binding_id,
        binding_version=binding.binding_version,
        binding_digest=binding_digest,
        canonical_payload=payload,
        policy_id=binding.release_ref.policy_id,
        release_version=binding.release_ref.release_version,
        release_digest=binding.release_ref.release_digest,
        schema_version=binding.schema_version,
    )
    session.add(record)
    await session.flush()
    return PublicationOutcome(record.id, binding_digest, True)
