from __future__ import annotations

import datetime
import uuid

from sqlalchemy import BigInteger, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from apps.reminder.app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OutboxRecord(Base, TimestampMixin):
    """Audit/Event Outbox row committed atomically with the business state change.

    The payload itself is stored in the Evidence Store; this row carries only the
    content digest, so Temporal, logs, and projections never hold raw content
    (DOMAIN_MODEL_AND_LIFECYCLES.md §modeling conventions).
    """

    __tablename__ = "audit_outbox"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    aggregate_type: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    payload_digest: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
