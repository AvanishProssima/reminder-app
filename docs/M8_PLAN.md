# M8 Implementation Plan

> **Status:** M8.0-M8.4 completed; M8.5-M8.9 incomplete.
> **Initial business scope:** event/SLA-driven `po-approval-pending` and scheduled
> `tender-due-date`, both completed through explicit acknowledgement.
> **Normative references:** `AGENTS.md`, `docs/PLAN.md`, and the authoritative
> `Reminder-Agent/docs/` architecture and ADRs. Those sources win if this plan drifts.

## Goal

Deliver two production-shaped Reminder Policy vertical slices against deterministic
neighboring-App fakes before replacing those fakes with real adapters:

- PO Project: consume a PO transition to `PENDING_APPROVAL`, apply its SLA, deliver the
  reminder, and satisfy it through explicit acknowledgement.
- Tender Project: schedule from `dueDate`, deliver the reminder, and satisfy it through
  explicit acknowledgement.
- Preserve pure deterministic evaluation, idempotent reconciliation, one Temporal
  workflow per Recipient Occurrence, the Effect Boundary, opaque recipient references,
  and owner-local governance throughout.

## Status

| Slice | Status | Outcome |
|---|---|---|
| M8.0 | [x] Completed | Baseline, authoritative scope, gaps, and SLOs recorded |
| M8.1 | [x] Completed | Immutable policy releases and Automation bindings |
| M8.2 | [x] Completed | Consumed dependency protocols and deterministic fakes |
| M8.3 | [x] Completed | Recipient Occurrence persistence and durable orchestration work |
| M8.4 | [x] Completed | Scheduled and event-triggered Automation intake |
| M8.5 | [ ] Incomplete | Delivery events and explicit acknowledgement loop |
| M8.6 | [ ] Incomplete | APIs, authorization, governance checks, and SLO telemetry |
| M8.7 | [ ] Incomplete | End-to-end PO and Tender certification |
| M8.8 | [ ] Incomplete | Data-only policy expansion proof |
| M8.9 | [ ] Incomplete | Incremental replacement of fakes with real App adapters |

## M8.0 - Baseline And Architecture Gate

**Status: [x] Completed**

Completed work:

- Confirmed M0-M5 are delivered and M6-M7 are implemented in the current working tree,
  with final certification gaps still open.
- Confirmed the initial M8 projects are PO and Tender rather than the ambiguous
  LOA/Tender wording previously present in `docs/PLAN.md`.
- Confirmed `po-approval-pending` is driven by an ERP status-transition Event plus an
  SLA timer; `tender-due-date` is driven by a materialized schedule.
- Confirmed ADR 0090 requires typed Lifecycle Events, a deduplicating adapter Inbox,
  event-version ordering, gap detection, and governed reconciliation reads.
- Confirmed the standard Reminder start objective is 99.9% within 60 seconds from the
  eligible scheduled UTC instant to Temporal start acceptance.
- Confirmed fan-out start-skew objectives are p95 at most 5 seconds and p99 at most
  15 seconds for eligible cohorts of at most 100 recipients.
- Ran Ruff and mypy successfully.
- Executed all 98 pytest cases locally. The unsupported Python 3.14 process hung during
  shutdown after a third-party compatibility warning, so a clean Python 3.11 run remains
  a certification prerequisite rather than a completed local test gate.

Baseline gaps carried into M8:

- No persisted Reminder-owned Recipient Occurrence aggregate.
- No occurrence-level Lifecycle Event emission.
- No ADR 0090 Event Inbox, ordering fence, gap recovery, or governed reconciliation read.
- Work Outbox start command bodies depend on in-process memory and are not crash-durable.
- No durable Temporal signals for channel events, cancellation, escalation, or business
  acknowledgement.
- PO and Tender policies exist as evaluator test fixtures rather than immutable releases
  bound to Automations.
- No complete trigger-to-acknowledgement application coordinator exists.
- No real neighboring-App adapters exist; the current provider seams are partial fakes.
- No Reminder timeliness or fan-out SLO instrumentation is emitted.

## M8.1 - Policy Releases And Automation Bindings

**Status: [x] Completed**

Completed work:

- Added recursively immutable release and Automation-binding contracts without changing
  the existing evaluator policy contract.
- Authored and pinned content-addressed PO and Tender releases, approved artifact
  references, triggers, SLA/schedule rules, and Tender Business Calendar configuration.
- Added exact canonical-byte publication records and idempotent, fail-closed publication.
- Replaced evaluator-local policies with the shared release catalog while preserving both
  evaluator golden plan digests.

Deliverables:

- Add versioned contracts for immutable policy releases and Automation bindings without
  modifying published `contracts/v1` fields in place.
- Author content-addressed `po-approval-pending` and `tender-due-date` releases.
- Keep immutable policy data separate from workspace, project, installation, and enablement
  configuration.
- Bind PO to the ERP `PENDING_APPROVAL` transition and SLA timing.
- Bind Tender to `dueDate - 7 days` at `09:00 Asia/Kolkata` and its Business Calendar.
- Bind both policies to approved message-template references, explicit acknowledgement,
  Effect Envelope constraints, suppression rules, and escalation rules.
- Replace policy constants in evaluator tests with shared immutable release fixtures.

Exit gate:

- Release bytes and RFC 8785 digests are stable and pinned.
- Repeated publication of the same release is idempotent.
- Bindings select releases by immutable reference and never duplicate or mutate releases.
- PO and Tender evaluation golden digests remain deterministic.

## M8.2 - Dependency Protocols And Deterministic Fakes

**Status: [x] Completed**

Completed work:

- Added typed Reminder-side ERP, Contact, WhatsApp, Evidence Store, Event Backbone, and
  Gateway protocols with deterministic fakes and request/invocation fences.
- Added typed missing, stale, invalid, unavailable, and conflict outcomes with explicit
  logical times and opaque references only.
- Added metadata-only Evidence Assembly and content-addressed in-memory and restart-safe
  file-backed Evidence Store fakes.
- Contract-tested deterministic provider replay, normalized channel events, explicit
  actions, at-least-once event delivery, and sensitive-field rejection.

Deliverables:

- Define Reminder-side protocols for ERP projection reads and live revalidation.
- Define Contact protocols for audience resolution, channel eligibility, and verified
  acknowledgement identity proof.
- Complete WhatsApp fake support for prepare, send-prepared, reconciliation, normalized
  channel events, and explicit acknowledgement actions.
- Add a content-addressed Evidence Store protocol and deterministic fake.
- Add Event Backbone envelope, publisher, consumer, and deterministic at-least-once fake.
- Add a Gateway invocation harness for token, capability, and invocation-fence behavior.
- Build an Evidence Assembler that stores source versions, observation times, opaque
  references, and evidence digests without copying operational ERP truth into Reminder.

Exit gate:

- No Reminder code imports another App's internals or database models.
- No raw email, phone number, address, message body, JWT, or secret enters Reminder state,
  Temporal state, logs, traces, or metric labels.
- Fake responses are deterministic and contract-tested.
- Missing, stale, invalid, and unavailable evidence returns typed deficiencies or errors.

## M8.3 - Occurrence Persistence And Durable Work

**Status: [x] Completed**

Completed work:

- Added the durable Recipient Occurrence aggregate and migration with stable identity,
  materialization, policy/evidence digests, explicit completion criterion, lifecycle state,
  Effect Boundary fields, delivery invocation, and terminal timestamp.
- Added a transactional occurrence service that stages occurrence state, typed Lifecycle
  Events, and durable start work atomically and enforces the governance access fence.
- Replaced process-local start bodies with verified content-addressed Evidence Store
  payloads; missing, unavailable, invalid, and digest-mismatched bodies remain retryable.
- Added replay, rollback, restart reconstruction, pre/post-boundary mutation, governance
  inventory/purge, and sqlite migration coverage.

Deliverables:

- Add a `RecipientOccurrenceRecord` model and Alembic migration.
- Persist stable identity, Reminder and Obligation references, schedule materialization,
  fire instant, policy/evidence digests, state, version, Effect Boundary fields, delivery
  invocation reference, and terminal timestamps.
- Define deterministic occurrence identity so reconciliation replay cannot duplicate an
  occurrence or workflow.
- Extend the application transaction to persist occurrences, append typed occurrence
  Lifecycle Events, and stage durable orchestration work atomically.
- Replace in-process Work Outbox command bodies with content-addressed durable payloads.
- Treat missing or digest-mismatched command evidence as retryable failure, never success.
- Include occurrence-owned copies in governance inventory and purge behavior.

Exit gate:

- Replaying an unchanged plan creates no duplicate occurrence, event, or workflow start.
- State, Lifecycle Event, and orchestration work commit or roll back together.
- A process restart cannot lose or falsely deliver pending orchestration work.
- Pre-boundary cancellation and rescheduling work; post-boundary mutation fails closed.
- The migration applies cleanly and the model behavior passes sqlite integration tests.

## M8.4 - Scheduled And Event-Triggered Intake

**Status: [x] Completed**

Completed work:

- Added one Automation coordinator for authoritative evidence reads, audience resolution,
  pure evaluation, subject-scoped reconciliation, materialization, and occurrence creation.
- Added Temporal-logical-time scheduled Tender invocation and version-fenced PO Event intake.
- Added a persistent deduplicating Inbox and aggregate cursor with stale rejection, durable
  gap visibility, and governed authoritative ERP recovery reads.
- Moved orchestration start staging behind published Recipient Occurrence Lifecycle Events;
  adapter outages now leave durable Event Outbox, Inbox, or Work Outbox backlog.
- Added replay, stale, gap-recovery, calendar-materialization, and Lifecycle Event adapter
  integration coverage.

Deliverables:

- Add a shared Automation application coordinator for evidence assembly, pure evaluation,
  reconciliation, materialization, occurrence creation, and event publication.
- Add scheduled Tender invocation with explicit logical time supplied by Temporal.
- Add PO Event intake through a persistent deduplicating Inbox.
- Enforce aggregate event-version ordering, reject stale Events, detect gaps, and recover
  gaps through the governed Reminder/ERP read capability required by the contract.
- Fetch authoritative ERP projections after an Event rather than treating Event payloads
  as current operational truth.
- Ensure reconciliation emits Lifecycle Events and never calls Temporal directly.
- Have the Orchestration Adapter consume Lifecycle Events and start or signal workflows
  idempotently under stable occurrence workflow IDs.

Exit gate:

- Duplicate scheduled invocations and duplicate Events produce no duplicate effects.
- Stale Events are harmless and gaps become visible, durable, and recoverable.
- PO and Tender trigger paths converge through the same application coordinator.
- Adapter outage leaves durable backlog rather than losing eligible work.

## M8.5 - Delivery Events And Explicit Acknowledgement

**Status: [ ] Incomplete**

Deliverables:

- Support durable Work Outbox signals for cancellation, channel events, business
  acknowledgement, and escalation.
- Deduplicate normalized Channel Message Events through the Inbox.
- Issue a single-use nonce before message preparation and bind its action digest to the
  exact occurrence, expected Person, action, and expiry.
- Validate Contact-owned sender identity proof before consuming the nonce.
- Atomically persist Business Acknowledgement, update Reminder-owned state, append audit
  and lifecycle records, and stage the Temporal acknowledgement signal.
- Project workflow state changes into the persisted occurrence without making Temporal
  or the channel provider a second owner of Reminder business truth.

Exit gate:

- Provider accepted, delivered, and read Events are idempotent and forward-only.
- Unknown, expired, reused, mismatched, wrong-sender, and free-text acknowledgements fail
  closed through typed outcomes.
- A crash after acknowledgement commit but before Temporal signalling recovers from the
  Work Outbox.
- Workflow, persisted occurrence, and obligation converge to `satisfied`.

## M8.6 - APIs, Governance, And Observability

**Status: [ ] Incomplete**

Deliverables:

- Implement the required evaluate, reconcile/Automation invocation, policy retrieval,
  occurrence retrieval, acknowledgement, and event-consumer handlers.
- Enforce Invocation Token audience and expiry, capability authorization, Gateway
  invocation fences, typed errors, and idempotent outcomes.
- Apply owner-local governance access checks before every governed read or mutation.
- Emit atomic Audit Outbox records for required mutations and rejected commands.
- Add bounded-cardinality metrics for eligibility, workflow-start latency, fan-out skew,
  evidence deficiencies, reconciliation outcomes, Work Outbox age, Inbox lag/gaps,
  provider outcomes, indeterminate reconciliation, and acknowledgement rejection reasons.
- Keep provider acceptance and delivery latency separate from the Reminder start SLO.

Exit gate:

- Manifest capabilities match implemented handlers and contracts.
- Tests prove authorization and governance failures fail closed.
- Tests prove forbidden sensitive fields are absent from telemetry.
- Metric definitions expose the buckets and eligibility classifications needed for the
  60-second start and fan-out skew objectives.

## M8.7 - End-To-End Certification

**Status: [ ] Incomplete**

Deliverables:

- Build a production-shaped harness with SQLAlchemy persistence, a real Temporal test
  server, deterministic dependency fakes, Event Inbox/Outbox drainers, and explicit clocks.
- Run two complete PO cycles from ERP Event through explicit acknowledgement.
- Run two complete Tender cycles from schedule through explicit acknowledgement.
- Cover replay, source-state change, suppression, rescheduling, and cancellation.
- Cover crashes before and after the Effect Boundary, provider timeout, indeterminate
  reconciliation, duplicate channel Events, duplicate acknowledgement, audience drift,
  governance withdrawal, and independent multi-recipient outcomes.
- Run an eligible 100-recipient cohort and measure workflow-start skew.
- Make the certification suite fail rather than skip if the Temporal test server is absent.

Exit gate:

- Both projects pass `trigger -> evidence -> evaluate -> reconcile -> occurrence ->
  Lifecycle Event -> Temporal -> fake delivery -> explicit acknowledgement -> satisfied`.
- Two full schedule/event-triggered cycles pass per project.
- All required SLO metrics emit with correct boundaries and classifications.
- `ruff check .`, `mypy contracts apps`, and the complete Python 3.11 pytest suite pass.

## M8.8 - Data-Only Policy Expansion

**Status: [ ] Incomplete**

Deliverables:

- Add the next approved PO, Tender, or LOA policy as a new immutable release, Automation
  binding, and dependency fixture.
- Do not add policy-specific branches to evaluation, reconciliation, materialization, or
  orchestration.
- Document any genuinely unsupported policy primitive before changing an engine contract.

Exit gate:

- The additional policy passes end to end without an engine code change.
- Existing release bytes and golden digests remain unchanged.
- The test demonstrates policy expansion is data-driven.

## M8.9 - Real App Adapters

**Status: [ ] Incomplete**

Deliverables:

- Replace fakes incrementally with real Evidence Store and Event Backbone adapters.
- Add real Gateway invocation and authorization integration.
- Add real ERP projection, Event, and live-revalidation integration.
- Add real Contact audience, address-grant, eligibility, and identity-proof integration.
- Add real WhatsApp prepare, send-prepared, reconciliation, and webhook-event integration.
- Reuse each fake's contract suite against the corresponding real adapter.

Exit gate:

- Adapter replacement requires no domain evaluator, reconciliation, occurrence FSM, or
  workflow-policy branching changes.
- Every real adapter passes the frozen contract suite and failure-path tests.
- Production readiness, rollback, telemetry, and runbooks are certified per adapter.

## Required Sequence

The critical path is:

`M8.0 -> M8.1 -> M8.2 -> M8.3 -> M8.4 -> M8.5 -> M8.6 -> M8.7 -> M8.8 -> M8.9`

Do not start real App adapters before the fake-backed M8.7 exit gate. Do not bypass M8.3
durability or ADR 0090 event intake to produce an end-to-end demo.

## Verification Gate

Every M8 slice must include tests and leave these commands green on Python 3.11:

```bash
python -m ruff check .
python -m mypy contracts apps
python -m pytest
```

Any model change also requires an Alembic migration and a verified upgrade from the
previous head. Published contract fields are never edited in place; incompatible changes
require a new version.
