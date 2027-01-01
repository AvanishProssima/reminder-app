from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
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


class PolicyReleasePublication(Base, TimestampMixin):
    """Exact canonical bytes and digest of one immutable policy release."""

    __tablename__ = "policy_release_publication"
    __table_args__ = (
        UniqueConstraint("policy_id", "release_version", name="uq_policy_release_identity"),
        UniqueConstraint("release_digest", name="uq_policy_release_digest"),
        UniqueConstraint(
            "policy_id",
            "release_version",
            "release_digest",
            name="uq_policy_release_exact_reference",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    policy_id: Mapped[str] = mapped_column(String, nullable=False)
    release_version: Mapped[int] = mapped_column(Integer, nullable=False)
    release_digest: Mapped[str] = mapped_column(String, nullable=False)
    canonical_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)


class AutomationBindingPublication(Base, TimestampMixin):
    """Published binding that selects an existing release by immutable identity."""

    __tablename__ = "automation_binding_publication"
    __table_args__ = (
        UniqueConstraint("binding_id", "binding_version", name="uq_automation_binding_identity"),
        UniqueConstraint("binding_digest", name="uq_automation_binding_digest"),
        ForeignKeyConstraint(
            ["policy_id", "release_version", "release_digest"],
            [
                "policy_release_publication.policy_id",
                "policy_release_publication.release_version",
                "policy_release_publication.release_digest",
            ],
            name="fk_automation_binding_release",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    binding_id: Mapped[str] = mapped_column(String, nullable=False)
    binding_version: Mapped[int] = mapped_column(Integer, nullable=False)
    binding_digest: Mapped[str] = mapped_column(String, nullable=False)
    canonical_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    policy_id: Mapped[str] = mapped_column(String, nullable=False)
    release_version: Mapped[int] = mapped_column(Integer, nullable=False)
    release_digest: Mapped[str] = mapped_column(String, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)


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
    publication_status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    publication_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    published_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class EventInboxRecord(Base, TimestampMixin):
    """Persistent deduplication and processing ledger for at-least-once Events."""

    __tablename__ = "event_inbox"
    __table_args__ = (UniqueConstraint("event_id", name="uq_event_inbox_event_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(String, nullable=False)
    envelope_digest: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_installation_id: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_resource_type: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payload_evidence_digest: Mapped[str] = mapped_column(String, nullable=False)
    delivery_id: Mapped[str] = mapped_column(String, nullable=False)
    delivery_attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="received", index=True)
    gap_from_version: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    gap_to_version: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    applied_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AggregateEventCursor(Base, TimestampMixin):
    """Ordering fence for one source aggregate's Lifecycle Event stream."""

    __tablename__ = "aggregate_event_cursor"
    __table_args__ = (
        UniqueConstraint(
            "aggregate_installation_id",
            "aggregate_resource_type",
            "aggregate_resource_id",
            name="uq_aggregate_event_cursor",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    aggregate_installation_id: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_resource_type: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_resource_id: Mapped[str] = mapped_column(String, nullable=False)
    last_applied_version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class InvocationFenceRecord(Base, TimestampMixin):
    """Durable Gateway invocation replay/conflict fence."""

    __tablename__ = "invocation_fence"
    __table_args__ = (UniqueConstraint("invocation_id", name="uq_invocation_fence_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    invocation_id: Mapped[str] = mapped_column(String, nullable=False)
    installation_id: Mapped[str] = mapped_column(String, nullable=False)
    capability_id: Mapped[str] = mapped_column(String, nullable=False)
    request_digest: Mapped[str] = mapped_column(String, nullable=False)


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


class RecipientOccurrenceRecord(Base, TimestampMixin):
    """Durable Reminder-owned projection of one recipient occurrence."""

    # their engine's table; M6's Occurrence keeps the original name
    __tablename__ = "recipient_occurrence_m8"
    __table_args__ = (
        UniqueConstraint("occurrence_id", name="uq_recipient_occurrence_identity"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    occurrence_id: Mapped[str] = mapped_column(String, nullable=False)
    reminder_id: Mapped[str] = mapped_column(
        ForeignKey("reminder.id", ondelete="CASCADE"), nullable=False, index=True
    )
    obligation_id: Mapped[str] = mapped_column(
        ForeignKey("recipient_obligation.id", ondelete="CASCADE"), nullable=False, index=True
    )
    schedule_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    materialization_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    fire_at_utc: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    policy_digest: Mapped[str] = mapped_column(String, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String, nullable=False)
    completion_criterion: Mapped[str] = mapped_column(
        String, nullable=False, default="business_acknowledgement"
    )
    state: Mapped[str] = mapped_column(String, nullable=False, default="planned")
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    rendered_intent_digest: Mapped[str | None] = mapped_column(String, nullable=True)
    effect_boundary_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivery_invocation_id: Mapped[str | None] = mapped_column(String, nullable=True)
    terminal_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )




# -- from the Temporal-orchestration line (M6): policy releases, occurrences,
# and the orchestration consumer inbox. Coexists with the M8 publication and
# governance records above; both engines run against one private schema.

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
    aggregate_id: Mapped[str] = mapped_column(String, nullable=False, default="")
    status: Mapped[str] = mapped_column(String, nullable=False, default="received")
    applied_version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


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
    permitted_person_installation_id: Mapped[str] = mapped_column(
        String, nullable=False, default="contact"
    )
    delegate_authorized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    action_digest: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    issued_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)


class WorkOutboxRecord(Base, TimestampMixin):
    """Consumer-side Work Outbox row (ADR 0027).

    Every start/signal command for a Recipient Occurrence is staged here,
    committed atomically with the business state that produced it. The
    Orchestration Adapter drains pending rows and delivers each to Temporal
    exactly-once under a stable workflow id; a unique constraint over
    (occurrence_id, command_type) makes enqueue idempotent.
    """

    __tablename__ = "work_outbox"
    __table_args__ = (
        UniqueConstraint("command_id", name="uq_work_outbox_command_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    occurrence_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    command_id: Mapped[str] = mapped_column(String, nullable=False, default=_uuid)
    command_type: Mapped[str] = mapped_column(String, nullable=False)
    payload_digest: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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


class GovernanceState(Base, TimestampMixin):
    """Owner-local access fence and ordered governance state for one resource."""

    __tablename__ = "governance_state"
    __table_args__ = (
        UniqueConstraint(
            "installation_id", "resource_type", "resource_id", name="uq_governance_target"
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    installation_id: Mapped[str] = mapped_column(String, nullable=False)
    resource_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_id: Mapped[str] = mapped_column(String, nullable=False)
    last_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    access_withdrawn: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    hold_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    purge_status: Mapped[str] = mapped_column(String, nullable=False, default="none")
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)


class GovernanceCommandRecord(Base, TimestampMixin):
    """Idempotency ledger for accepted governance commands."""

    __tablename__ = "governance_command"
    __table_args__ = (
        UniqueConstraint("command_id", name="uq_governance_command_id"),
        UniqueConstraint("governance_state_id", "sequence", name="uq_governance_state_sequence"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    governance_state_id: Mapped[str] = mapped_column(
        ForeignKey("governance_state.id", ondelete="CASCADE"), nullable=False, index=True
    )
    command_id: Mapped[str] = mapped_column(String, nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    command_type: Mapped[str] = mapped_column(String, nullable=False)
    command_digest: Mapped[str] = mapped_column(String, nullable=False)
    outcome_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)


class OwnerPurgeReceiptRecord(Base, TimestampMixin):
    """Verified signed purge receipt retained by digest and signature metadata."""

    __tablename__ = "owner_purge_receipt"
    __table_args__ = (UniqueConstraint("command_id", name="uq_purge_receipt_command"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    governance_state_id: Mapped[str] = mapped_column(
        ForeignKey("governance_state.id", ondelete="CASCADE"), nullable=False, index=True
    )
    command_id: Mapped[str] = mapped_column(String, nullable=False)
    receipt_digest: Mapped[str] = mapped_column(String, nullable=False)
    key_id: Mapped[str] = mapped_column(String, nullable=False)
    signature: Mapped[str] = mapped_column(String, nullable=False)
    purged_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
