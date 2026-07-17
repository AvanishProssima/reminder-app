# AGENTS.md

Guidance for AI coding agents (and new contributors) working in this repository. Read this before making changes.

## Project overview

This is the **Reminder App** — one independently deployable microservice in a governed
workspace platform. It owns reminder *meaning*: immutable Reminder Policies, a pure
deterministic evaluator, idempotent reconciliation, schedule materialization, the
recipient-occurrence lifecycle, the acknowledgement nonce ledger, escalation, and the
owner-local governance fence for Reminder-owned copies.

It is **one of four cooperating Apps** (the others — ERP, Contact, WhatsApp — plus the
App Gateway, Evidence Store, and Event Backbone) that this service consumes through
**frozen, versioned contracts**. Those neighbors are not in this repo; they are
represented by contracts in `contracts/v1/` and will be backed by real services or test
doubles later. **Never import another App's internals or open its database** — hold
`ResourceReference`/`PersonReference` + digests only.

The authoritative architecture (the source of truth for any normative question) lives
in the **sibling repo `Reminder-Agent/docs/`**: `CONTEXT.md` (glossary),
`docs/architecture/` (Target Architecture, Domain Model & Lifecycles, App Platform
Contracts), and ADRs `0001`–`0112`. Where this code and those docs disagree, the docs
win — raise it, don't silently code around it. The build roadmap is `docs/PLAN.md`.

## Current state (read this carefully)

**Implemented and tested (milestones M0-M8.9 locally):**
- `contracts/v1/` — identifiers, RFC 8785 canonicalization/digest, policy, evidence,
  plan, reconcile, occurrence/materialization, audience, completion, acknowledgement,
  escalation, channel/orchestration, governance, immutable releases, Automation bindings,
  and dependency protocols.
- Pure deterministic `evaluate` → content-addressed `DesiredReminderPlan`.
- Idempotent `reconcile` → `Reminder` + `RecipientObligation`, atomic Lifecycle Events
  via the outbox.
- `materialize` (IANA tz, DST gap/overlap, Business Calendar resolver) → UTC fire
  instant + provenance.
- Recipient-occurrence state machine with the **Effect Boundary** fence.
- Acknowledgement: single-use nonce ledger, atomic Business Acknowledgement.
- Escalation as a new linked occurrence (source left immutable).
- Temporal workflow per Recipient Occurrence with stable workflow IDs.
- Orchestration Adapter with idempotent Work Outbox delivery to Temporal.
- Revalidation, message preparation, envelope checks, send, reconciliation, and
  channel-event handling through injected provider seams.
- Coordinated recipient fan-out with start-skew measurement and deterministic fakes.
- Owner-local governance tombstone/access fence with strictly ordered, idempotent
  `withdraw_access`, hold, inventory, and purge commands.
- Hold-gated two-phase purge with signed Owner Purge Receipts and retryable
  indeterminate reconciliation.
- Governance mutations and command rejections recorded atomically through the Audit
  Outbox using digest-only payloads.
- Content-addressed PO and Tender policy releases with idempotent publication.
- Content-addressed `loa-warranty-expiry` data-only policy expansion.
- Deterministic ERP, Contact, WhatsApp, Evidence Store, Event Backbone, and Gateway fakes.
- Persisted Recipient Occurrences with atomic Lifecycle Events and durable orchestration
  work payloads.
- Shared scheduled/Event-triggered Automation coordinator with authoritative ERP reads.
- Persistent Event Inbox ordering, stale/gap fences, recovery, and Lifecycle Event-driven
  orchestration intake.
- FastAPI app, App Manifest, Audit/Event outbox, Invocation Token validation.
- Authenticated capability routes for evaluation, reconciliation, retrieval, acknowledgement,
  Automation invocation, and channel Events.
- Production-shaped HTTP adapters for Gateway, ERP, Contact, WhatsApp, Evidence Store, and
  Event Backbone, with typed transport failures and production configuration validation.
- 15 tables, Alembic migrations, CI on Python 3.11.

**Not yet built (do not assume it exists):**
- Live conformance against deployed neighboring Apps remains environment-dependent; local HTTP
  adapters and mocked contract tests are present.
- Recurrence / rolling horizon and rejection audit-evidence rows remain out of the current M8
  scope.

> ⚠️ Green tests certify the local implementation and deterministic fakes. Live neighboring-App
> conformance still requires deployed services, credentials, grants, and platform-level
> transport certification.

**M8 initial scope:** the PO Project starts with event/SLA-driven
`po-approval-pending`; the Tender Project starts with scheduled `tender-due-date`.
Both use explicit acknowledgement and deterministic neighboring-App fakes before real
adapters. Eligible occurrences must start Temporal within 60 seconds at 99.9%; fan-out
cohorts up to 100 target start skew of 5 seconds at p95 and 15 seconds at p99.

**M8 status:** M8.0-M8.9 are implemented and tested locally. Live adapter certification is
dependent on the neighboring platform services. The detailed execution plan and per-slice
exit gates are in `docs/M8_PLAN.md`.

## Setup commands

```bash
pip install -e ".[dev]"          # install runtime + dev deps (Python >=3.11)
pytest                           # run all tests (150 locally certified)
ruff check .                     # lint
mypy contracts apps              # typecheck
```

If `ruff`/`mypy`/`pytest` are not on your PATH, invoke them as `python -m ruff`,
`python -m mypy`, `python -m pytest`.

CI (`.github/workflows/ci.yml`) runs `ruff check .`, `mypy contracts apps`, `pytest` on
Python 3.11 and must stay green on every commit.

## Repository layout

```
contracts/v1/        frozen, versioned schemas (the public contract surface)
  identifiers.py     ResourceReference, PersonReference (opaque, no raw addresses)
  canonical.py       RFC 8785 canonicalization + sha256 digest (content-addressing)
  policy.py evidence.py plan.py reconcile.py occurrence.py
  audience.py completion.py acknowledgement.py escalation.py channel.py orchestration.py
  governance.py      ordered governance commands, inventory, signed purge receipts
apps/reminder/app/   the microservice
  evaluator/         PURE deterministic evaluate() — no I/O, no clock
  reconcile.py       idempotent convergence by stable Reminder Key
  materialize.py     PURE schedule -> UTC fire instant + provenance
  occurrence.py      occurrence state machine + Effect Boundary fence
  orchestration/     Temporal workflow, Work Outbox adapter, provider seams, fan-out
  acknowledgement.py single-use nonce consume -> Business Acknowledgement
  escalation.py      new linked escalation occurrence
  governance.py      tombstone/hold fence, owned-copy inventory and purge reconciliation
  database/          SQLAlchemy 2 async Base + models (private DB only)
  models.py          OutboxRecord, Reminder, RecipientObligation, WorkOutboxRecord,
                     AcknowledgementNonce, BusinessAcknowledgement, GovernanceState,
                     GovernanceCommandRecord, OwnerPurgeReceiptRecord
  audit/             append_outbox (commits atomically with business state)
  api/               health/readiness/metrics routes
  sdk/               Invocation Token validation (audience + expiry enforced)
  manifest.py        App Manifest payload (resource types, capabilities, events)
  main.py settings.py observability/
apps/reminder/tests/ unit + integration tests (sqlite in-memory via conftest)
migrations/          Alembic (env.py async); versions/0001_initial through
                     0009_api_invocation_fence
.github/workflows/   CI
```

## Architecture & ownership rules (non-negotiable)

These come straight from the ADRs and are enforced by tests where possible:

- **One authoritative owner per fact/effect.** Private Postgres schema; no foreign keys
  into another owner's tables; no cross-App joins (ADR 0004).
- **`evaluate` and `materialize` are pure and deterministic** — no I/O, no wall clock,
  no randomness. There is an I/O-free guard test on `evaluate`; keep it that way. Same
  inputs ⇒ same digest, byte-for-byte.
- **`reconcile` is idempotent** by stable Reminder Key — repeated runs are a no-op and
  must never duplicate state or events.
- **One Temporal workflow per Recipient Occurrence** (ADR 0027) — enforced by stable IDs.
- **Occurrence Effect Boundary is the point of no return** (`ready → effect_releasing`).
  It is idempotent only for the same intent digest + invocation id; any other replay is
  a conflict. Reschedule/suppress/cancel are **pre-boundary only** (ADR 0092).
- **Acknowledgement is explicit only** — verified sender + single-use nonce. Free text,
  keywords, regex, emojis **never** satisfy a Completion Criterion (ADR 0095; free-text
  interpretation is explicitly deferred).
- **No raw phone/email/addresses** in models, logs, events, or Temporal state — only
  opaque references and digests (ADR 0029). Structured logging already redacts these.
- **No operational ERP truth copied into state/memory** — references + source versions
  only (ADR 0080).
- **Content-addressing is RFC 8785** (`canonical.digest`) for every immutable artifact.
- **Governance commands are strictly ordered and fail closed** — stale, gapped, and
  contradictory commands are rejected; access is fenced locally before acknowledgement;
  an active hold blocks purge; indeterminate purge results remain retryable (ADR 0111).

## Coding conventions

- Python >=3.11 (CI pins 3.11). Pydantic 2 models; SQLAlchemy 2 async `Mapped`.
- Line length **100**; `ruff` selects `E, F, I, UP, B` (imports must be sorted; modern
  type syntax). Keep `mypy contracts apps` clean (currently non-strict).
- **Contracts are immutable per version.** Editing a published `contracts/v1/*` field is
  a breaking change — create a `v2` instead. Never mutate a model that represents an
  immutable record (Artifact/Evidence/Plan/Template/Release).
- Pure functions live in `evaluator/`, `materialize.py`, and the `contracts/v1`
  predicates. Anything that touches the DB or a clock is a service/action, not pure.
- Tests use the shared async sqlite fixture in `apps/reminder/tests/conftest.py`
  (`sessions`). Tests **never** run Alembic and **never** call `Base.metadata.create_all`
  against a production database.

## Testing instructions

- Add or update tests for anything you change, even if not asked.
- Keep golden digests in `test_evaluator.py` in sync with intentional evaluator changes
  (bump `EVALUATOR_RELEASE` and update the pinned digest together).
- For DST/calendar/Effect-Boundary/nonce behavior, exercise the rejection and conflict
  paths, not only the happy path.
- Before committing, the whole suite must pass: `ruff check . && mypy contracts apps &&
  pytest`.

## Database & migrations

- Production schema is migration-managed (Alembic). Add a new file under
  `migrations/versions/` for any model change; `down_revision` chains correctly.
- Verify a migration applies: `REMINDER_DATABASE_URL=sqlite+aiosqlite:///./_c.db python
  -m alembic upgrade head`, then delete the throwaway db.
- Datetimes are timezone-aware; on sqlite they round-trip naive, so comparisons must
  normalize (see `_aware` in `acknowledgement.py`).

## Security considerations

- Invocation Tokens: audience + expiry are enforced regardless of signature-verification
  mode (`settings.token_verify_signature` off in dev, on in production with a real key).
- Acknowledgement nonces are single-use and replay-protected; reuse, expiry, sender
  mismatch, and unauthorized delegation all fail closed.
- Never log JWTs, secrets, raw addresses, or audit/event payload bodies.

## Working in this repo

- Run the verification loop before every commit: `ruff check .`, `mypy contracts apps`,
  `pytest`. CI runs exactly these.
- When implementing a milestone, follow `docs/PLAN.md` and the cited ADRs; re-read the
  relevant ADR in `Reminder-Agent/docs/adr/` first to avoid drift.
- Commit messages: `Mn: <summary>` matching the existing milestone history.
