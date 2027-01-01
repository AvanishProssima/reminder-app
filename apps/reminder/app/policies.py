"""Reminder Policy Release registry.

A release is immutable: a (policy_id, version) pair is written once. Registering the
identical release again is a no-op; the same version with different content is a
conflict, because a published policy version never changes.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.database.models import PolicyRelease
from contracts.v1.policy_release import ReminderPolicyRelease, compute_release_digest


class PolicyReleaseConflict(Exception):
    """The same policy version was registered with different content."""


async def register_release(
    session: AsyncSession, release: ReminderPolicyRelease
) -> PolicyRelease:
    policy = release.policy
    existing = await get_release(session, policy.policy_id, policy.version)
    if existing is not None:
        if existing.release_digest == compute_release_digest(release):
            return existing
        raise PolicyReleaseConflict(
            f"policy {policy.policy_id} version {policy.version} is already registered "
            "with different content"
        )

    row = PolicyRelease(
        policy_id=policy.policy_id,
        policy_version=policy.version,
        release_digest=compute_release_digest(release),
        payload=release.model_dump(mode="json"),
    )
    session.add(row)
    await session.flush()
    return row


async def get_release(
    session: AsyncSession, policy_id: str, version: int
) -> PolicyRelease | None:
    result = await session.execute(
        select(PolicyRelease).where(
            PolicyRelease.policy_id == policy_id, PolicyRelease.policy_version == version
        )
    )
    return result.scalar_one_or_none()


async def list_releases(session: AsyncSession, policy_id: str) -> list[PolicyRelease]:
    result = await session.execute(
        select(PolicyRelease)
        .where(PolicyRelease.policy_id == policy_id)
        .order_by(PolicyRelease.policy_version)
    )
    return list(result.scalars())
