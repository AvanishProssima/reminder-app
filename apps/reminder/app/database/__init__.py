from __future__ import annotations

import datetime

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Reminder-owned schema root. Other owners' tables never live here (ADR 0004)."""


def make_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(database_url, pool_pre_ping=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


def as_utc(value: datetime.datetime) -> datetime.datetime:
    """Normalise a possibly-naive DB datetime to aware UTC (sqlite drops tzinfo)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value
