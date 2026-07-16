from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import String, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.pool import StaticPool

from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database import Base
from apps.reminder.app.database.models import OutboxRecord


class _BusinessRow(Base):
    """Stand-in for the real Reminder/RecipientObligation tables arriving in M3."""

    __tablename__ = "_m1_probe"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield factory
    await engine.dispose()


async def test_outbox_commits_atomically_with_business_row(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        session.add(_BusinessRow(id="b1", value="hello"))
        await append_outbox(
            session,
            aggregate_type="probe",
            aggregate_id="b1",
            event_type="probe.created/v1",
            payload={"v": "hello"},
        )
        await session.commit()

    async with sessions() as session:
        biz = (
            await session.execute(select(_BusinessRow).where(_BusinessRow.id == "b1"))
        ).scalar_one()
        ob = (
            await session.execute(select(OutboxRecord).where(OutboxRecord.aggregate_id == "b1"))
        ).scalar_one()
        assert biz.value == "hello"
        assert ob.event_type == "probe.created/v1"
        assert ob.payload_digest.startswith("sha256:")


async def test_outbox_rolls_back_with_business_row_on_failure(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(RuntimeError, match="simulated"):
        async with sessions() as session:
            session.add(_BusinessRow(id="b2", value="lost"))
            await append_outbox(
                session,
                aggregate_type="probe",
                aggregate_id="b2",
                event_type="probe.created/v1",
                payload={"v": "lost"},
            )
            raise RuntimeError("simulated failure")

    async with sessions() as session:
        assert (
            await session.execute(select(_BusinessRow).where(_BusinessRow.id == "b2"))
        ).scalar_one_or_none() is None
        assert (
            await session.execute(select(OutboxRecord).where(OutboxRecord.aggregate_id == "b2"))
        ).scalar_one_or_none() is None
