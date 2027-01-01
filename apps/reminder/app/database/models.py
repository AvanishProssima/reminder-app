from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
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


class ConsumerInbox(Base, TimestampMixin):
    """A consumer's durable receipt for one event it has handled (ADR 0024/0090).

    Uniqueness on ``(consumer_id, event_id)`` only says an event was seen; ``status``
    says whether the work was applied. A relay that crashes between the two leaves
    ``work_pending`` for the next pass to reclaim.
    """

    __tablename__ = "consumer_inbox"
    __table_args__ = (
        UniqueConstraint("consumer_id", "event_id", name="uq_inbox_consumer_event"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    consumer_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    event_id: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="received")
    applied_version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class PolicyRelease(Base, TimestampMixin):
    """An immutable Reminder Policy release, keyed by policy id and version.

    A version is written once and never edited; a change is a new version
    (DOMAIN_MODEL_AND_LIFECYCLES.md §Reminder Policy).
    """

    __tablename__ = "reminder_policy_release"
    __table_args__ = (
        UniqueConstraint("policy_id", "policy_version", name="uq_policy_release_version"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    policy_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    release_digest: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)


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


class Occurrence(Base, TimestampMixin):
    """The persisted, independently scheduled part of a Reminder owed to one Person.

    One row per (obligation, schedule version); one Temporal workflow per row under the
    stable workflow id ``occurrence-<id>`` (ADR 0026/0027/0030). The Effect Boundary is
    the ``effect_boundary_at`` column: once set, the row can never be rescheduled,
    replaced, or cancelled (ADR 0092).
    """

    __tablename__ = "recipient_occurrence"
    __table_args__ = (
        # One scheduled occurrence per (obligation, schedule version). Escalations are
        # exempt: several recipients who miss their window may all escalate to the same
        # manager, who holds a single obligation of their own. A partial unique index
        # expresses this on both Postgres and sqlite.
        Index(
            "uq_occurrence_obligation_version",
            "obligation_id",
            "schedule_version",
            unique=True,
            sqlite_where=text("escalated_from IS NULL"),
            postgresql_where=text("escalated_from IS NULL"),
        ),
        # An escalation is one per source occurrence, and a source never escalates
        # twice (ADR 0094).
        UniqueConstraint("escalated_from", name="uq_occurrence_escalated_from"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    reminder_id: Mapped[str] = mapped_column(
        ForeignKey("reminder.id", ondelete="CASCADE"), nullable=False, index=True
    )
    obligation_id: Mapped[str] = mapped_column(
        ForeignKey("recipient_obligation.id", ondelete="CASCADE"), nullable=False
    )
    reminder_key: Mapped[str] = mapped_column(String, nullable=False, index=True)
    policy_id: Mapped[str] = mapped_column(String, nullable=False)
    subject_installation_id: Mapped[str] = mapped_column(String, nullable=False)
    subject_resource_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    person_installation_id: Mapped[str] = mapped_column(String, nullable=False)
    person_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    schedule_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    schedule_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    fire_at_utc: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    materialization: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, default="scheduled")
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    rendered_intent_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    rendered_intent_digest: Mapped[str | None] = mapped_column(String, nullable=True)
    delivery_invocation_id: Mapped[str | None] = mapped_column(String, nullable=True)
    channel_message_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    effect_boundary_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    escalated_from: Mapped[str | None] = mapped_column(String, nullable=True)
    escalation_of: Mapped[str | None] = mapped_column(String, nullable=True)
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
