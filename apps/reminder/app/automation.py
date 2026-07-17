"""Shared application coordinator for scheduled and Event-triggered Automations."""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.database.models import (
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
)
from apps.reminder.app.dependencies import (
    ContactAudienceResolver,
    ERPAuthoritativeProjectionReader,
    EvidenceAssembler,
)
from apps.reminder.app.evaluator import EVALUATOR_RELEASE, evaluate
from apps.reminder.app.materialize import CalendarResolver, materialize
from apps.reminder.app.occurrence_service import (
    create_scheduled_occurrence,
    occurrence_id_for,
    reschedule_occurrence,
)
from apps.reminder.app.reconcile import reconcile
from contracts.v1.canonical import digest
from contracts.v1.dependencies import (
    AssembleEvidenceRequest,
    ContactAudienceRequest,
    DependencyFailure,
    ERPAuthoritativeProjectionReadRequest,
)
from contracts.v1.evidence import EvaluationEvidenceBundle, EvidenceDeficiency, SubjectProjection
from contracts.v1.identifiers import ResourceReference
from contracts.v1.plan import compute_plan_digest
from contracts.v1.reconcile import ReconciliationOutcome
from contracts.v1.release import (
    AutomationBinding,
    EventTransitionTrigger,
    PolicyRelease,
    validate_binding_release,
)

CalendarLookup = Callable[[ResourceReference], CalendarResolver | None]


def _utc(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


class AutomationDependencyError(RuntimeError):
    def __init__(self, failure: DependencyFailure) -> None:
        super().__init__(failure.reason)
        self.failure = failure


@dataclass(frozen=True)
class AutomationOutcome:
    reconciliation: ReconciliationOutcome
    deficiencies: tuple[EvidenceDeficiency, ...]
    occurrence_ids: tuple[str, ...]
    source_version: int


def audience_selector_digest(binding: AutomationBinding) -> str:
    return digest({"binding_digest": binding.content_digest(), "selector": "default"})


class AutomationCoordinator:
    def __init__(
        self,
        erp: ERPAuthoritativeProjectionReader,
        audience: ContactAudienceResolver,
        evidence_assembler: EvidenceAssembler,
        *,
        calendar_lookup: CalendarLookup | None = None,
        maximum_age_seconds: int = 3600,
    ) -> None:
        self.erp = erp
        self.audience = audience
        self.evidence_assembler = evidence_assembler
        self.calendar_lookup = calendar_lookup
        self.maximum_age_seconds = maximum_age_seconds

    async def invoke_scheduled(
        self,
        session: AsyncSession,
        *,
        invocation_id: str,
        release: PolicyRelease,
        binding: AutomationBinding,
        subject: ResourceReference,
        logical_time: datetime.datetime,
    ) -> AutomationOutcome:
        """Apply a scheduled invocation using only Temporal-supplied logical time."""
        return await self._apply(
            session,
            invocation_id=invocation_id,
            release=release,
            binding=binding,
            subject=subject,
            logical_time=logical_time,
            minimum_source_version=None,
        )

    async def invoke_event(
        self,
        session: AsyncSession,
        *,
        invocation_id: str,
        release: PolicyRelease,
        binding: AutomationBinding,
        subject: ResourceReference,
        logical_time: datetime.datetime,
        minimum_source_version: int,
    ) -> AutomationOutcome:
        """Apply an Event only after a version-fenced authoritative ERP read."""
        if not isinstance(binding.trigger, EventTransitionTrigger):
            raise ValueError("event invocation requires an event-transition binding")
        return await self._apply(
            session,
            invocation_id=invocation_id,
            release=release,
            binding=binding,
            subject=subject,
            logical_time=logical_time,
            minimum_source_version=minimum_source_version,
        )

    async def _apply(
        self,
        session: AsyncSession,
        *,
        invocation_id: str,
        release: PolicyRelease,
        binding: AutomationBinding,
        subject: ResourceReference,
        logical_time: datetime.datetime,
        minimum_source_version: int | None,
    ) -> AutomationOutcome:
        validate_binding_release(binding, release)
        if subject.resource_type != binding.trigger.source_resource_type:
            raise ValueError("subject resource type does not match Automation binding")

        policy = release.evaluator_policy.evaluator_input()
        required_fields = {policy.anchor_field}
        required_fields.update(condition.field for condition in policy.suppressions)
        if isinstance(binding.trigger, EventTransitionTrigger):
            required_fields.add(binding.trigger.status_field)
        read_request = ERPAuthoritativeProjectionReadRequest(
            request_id=f"automation:{invocation_id}:erp",
            request_fingerprint="",
            subject=subject,
            required_fields=tuple(sorted(required_fields)),
            logical_time=logical_time,
            maximum_age_seconds=self.maximum_age_seconds,
            minimum_source_version=minimum_source_version,
        )
        read_request = read_request.model_copy(
            update={"request_fingerprint": read_request.expected_fingerprint()}
        )
        projection_result = await self.erp.read_authoritative_projection(read_request)
        if projection_result.failure is not None:
            raise AutomationDependencyError(projection_result.failure)
        if projection_result.projection is None:
            raise RuntimeError("ERP projection result is incomplete")
        projection = projection_result.projection

        selector = audience_selector_digest(binding)
        audience_request = ContactAudienceRequest(
            request_id=f"automation:{invocation_id}:audience",
            request_fingerprint="",
            subject=subject,
            selector_digest=selector,
            logical_time=logical_time,
            maximum_age_seconds=self.maximum_age_seconds,
        )
        audience_request = audience_request.model_copy(
            update={"request_fingerprint": audience_request.expected_fingerprint()}
        )
        audience_result = await self.audience.resolve_audience(audience_request)
        if audience_result.failure is not None:
            raise AutomationDependencyError(audience_result.failure)

        assemble_request = AssembleEvidenceRequest(
            request_id=f"automation:{invocation_id}:evidence",
            request_fingerprint="",
            projection=projection.evidence,
            audience=audience_result,
            logical_time=logical_time,
            maximum_age_seconds=self.maximum_age_seconds,
        )
        assemble_request = assemble_request.model_copy(
            update={"request_fingerprint": assemble_request.expected_fingerprint()}
        )
        assembled = await self.evidence_assembler.assemble(assemble_request)
        if assembled.deficiencies:
            raise AutomationDependencyError(assembled.deficiencies[0])
        if assembled.manifest is None or assembled.artifact is None:
            raise RuntimeError("assembled evidence result is incomplete")

        bundle = EvaluationEvidenceBundle(
            policy_id=policy.policy_id,
            policy_version=policy.version,
            evaluator_release=EVALUATOR_RELEASE,
            assembled_at=logical_time,
            subjects=[
                SubjectProjection(
                    installation_id=subject.installation_id,
                    resource_type=subject.resource_type,
                    resource_id=subject.resource_id,
                    source_version=projection.evidence.source_version,
                    observed_at=projection.evidence.observed_at,
                    fields=projection.fields,
                    audience_refs=list(audience_result.people),
                )
            ],
            provenance_digest=assembled.manifest.content_digest(),
        )
        evaluated = evaluate(policy, bundle)
        if isinstance(binding.trigger, EventTransitionTrigger) and (
            projection.fields.get(binding.trigger.status_field) != binding.trigger.to_value
        ):
            evaluated.plan.desired = []
            evaluated.plan.plan_digest = ""
            evaluated.plan.plan_digest = compute_plan_digest(evaluated.plan)

        reconciliation = await reconcile(session, evaluated.plan, scope_subject=subject)
        await session.flush()
        occurrence_ids: list[str] = []
        for desired in evaluated.plan.desired:
            reminder = (
                await session.execute(
                    select(Reminder).where(
                        Reminder.policy_id == desired.policy_id,
                        Reminder.reminder_key == desired.reminder_key,
                    )
                )
            ).scalar_one()
            obligations = (
                await session.execute(
                    select(RecipientObligation).where(
                        RecipientObligation.reminder_id == reminder.id,
                        RecipientObligation.status == "active",
                    )
                )
            ).scalars().all()
            calendar = None
            if desired.schedule.business_calendar_ref is not None and self.calendar_lookup:
                calendar = self.calendar_lookup(desired.schedule.business_calendar_ref)
            materialized = materialize(
                desired.schedule,
                source_resource_version=projection.evidence.source_version,
                rule_version=f"{release.policy_id}/v{release.release_version}",
                calendar=calendar,
            )
            for obligation in obligations:
                occurrence_id = occurrence_id_for(reminder.reminder_key, obligation.id)
                existing = (
                    await session.execute(
                        select(RecipientOccurrenceRecord).where(
                            RecipientOccurrenceRecord.occurrence_id == occurrence_id
                        )
                    )
                ).scalar_one_or_none()
                if existing is None:
                    await create_scheduled_occurrence(
                        session,
                        reminder_id=reminder.id,
                        obligation_id=obligation.id,
                        materialized=materialized,
                        policy_digest=release.content_digest(),
                        evidence_digest=desired.evidence_digest,
                        evidence_store=self.evidence_assembler.store,
                    )
                elif (
                    existing.evidence_digest != desired.evidence_digest
                    or existing.materialization_payload
                    != materialized.provenance.model_dump(mode="json")
                    or _utc(existing.fire_at_utc) != _utc(materialized.fire_at_utc)
                ):
                    existing = await reschedule_occurrence(
                        session,
                        occurrence_id,
                        materialized,
                        evidence_digest=desired.evidence_digest,
                        evidence_store=self.evidence_assembler.store,
                    )
                    existing.policy_digest = release.content_digest()
                occurrence_ids.append(occurrence_id)
        return AutomationOutcome(
            reconciliation=reconciliation,
            deficiencies=tuple(evaluated.deficiencies),
            occurrence_ids=tuple(sorted(occurrence_ids)),
            source_version=projection.evidence.source_version,
        )
