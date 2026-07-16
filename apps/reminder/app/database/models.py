from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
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


class Reminder(Base, TimestampMixin):
    """A governed notification obligation over a Recipient Set, keyed by stable business id.

    Reconcile converges this row by :attr:`reminder_key`; the row never stores raw
    contact data or provider state — only digests and references (ADR 0025/0026).
    """

    __tablename__ = "reminder"
    __table_args__ = (
        UniqueConstraint("policy_id", "reminder_key", name="uq_reminder_policy_key"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    policy_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    reminder_key: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_installation_id: Mapped[str] = mapped_column(String, nullable=False)
    subject_resource_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    schedule_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    desired_digest: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)


class RecipientObligation(Base, TimestampMixin):
    """The independently tracked part of a Reminder owed to one Person Reference.

    Each person gets its own row so delivery success/failure of one never overwrites
    a sibling (ADR 0030).
    """

    __tablename__ = "recipient_obligation"
    __table_args__ = (
        UniqueConstraint("reminder_id", "person_resource_id", name="uq_obligation_reminder_person"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    reminder_id: Mapped[str] = mapped_column(
        ForeignKey("reminder.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_installation_id: Mapped[str] = mapped_column(String, nullable=False)
    person_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)


class AcknowledgementNonce(Base, TimestampMixin):
    """Single-use, replay-protected nonce for an Explicit Acknowledgement Action.

    Reminder owns this consumption record and atomically applies the Business
    Acknowledgement; a duplicated event or used/expired nonce cannot ack again
    (DOMAIN §WhatsApp model; ADR 0095/0096).
    """

    __tablename__ = "acknowledgement_nonce"
    __table_args__ = (UniqueConstraint("nonce", name="uq_ack_nonce"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    occurrence_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    obligation_id: Mapped[str] = mapped_column(String, nullable=False)
    nonce: Mapped[str] = mapped_column(String, nullable=False)
    permitted_person_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    delegate_authorized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    action_digest: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    issued_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)


class BusinessAcknowledgement(Base, TimestampMixin):
    """Domain evidence that a verified Person completed the acknowledgement."""

    __tablename__ = "business_acknowledgement"
    __table_args__ = (
        UniqueConstraint("occurrence_id", name="uq_business_ack_occurrence"),
        UniqueConstraint("nonce", name="uq_business_ack_nonce"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    occurrence_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    obligation_id: Mapped[str] = mapped_column(String, nullable=False)
    person_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    action_digest: Mapped[str] = mapped_column(String, nullable=False)
    nonce: Mapped[str] = mapped_column(String, nullable=False)
    acknowledged_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
