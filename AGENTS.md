# Contributor Guide

This file is the working contract for contributors and coding agents in the Reminder App
repository. Keep it short and operational. Normative architecture lives in the sibling
`Reminder-Agent/docs/` repository; this repository's roadmap is `docs/PLAN.md`.

## Service Boundary

Reminder App is an independently deployable microservice. It owns:

- Immutable Reminder Policy releases and Automation bindings.
- Pure policy evaluation and schedule materialization.
- Idempotent reconciliation and Reminder-owned persistence.
- Recipient Occurrence lifecycle and the Effect Boundary.
- Acknowledgement nonce consumption, escalation, and governance fencing.
- Lifecycle Events, Audit Outbox records, and durable Temporal work.

ERP, Contact, WhatsApp, Gateway, Evidence Store, Event Backbone, and Temporal are external
dependencies. Consume them through frozen contracts in `contracts/v1/` or injected protocols.
Never import another App's internals, open its database, or copy its operational truth.
Store only opaque `ResourceReference`/`PersonReference` values, source versions, and digests.

## Current Status

M0-M8.9 are implemented and locally tested. The local suite includes deterministic fakes,
Temporal certification, API authorization, governance checks, data-only policy expansion, and
production-shaped HTTP adapters.

Live neighboring-App conformance is still environment-dependent. It requires deployed
services, credentials, grants, workload identity, and platform transport certification.

Deferred by the current M8 scope:

- Recurrence and rolling horizon.
- Rejection audit-evidence rows.

## Repository Map

```text
contracts/v1/                    Frozen public and consumed contracts
contracts/tests/                 Contract tests and digest goldens
apps/reminder/app/evaluator/     Pure deterministic evaluate()
apps/reminder/app/materialize.py Pure schedule materialization
apps/reminder/app/reconcile.py  Idempotent desired-state convergence
apps/reminder/app/occurrence.py Pure occurrence state machine
apps/reminder/app/occurrence_service.py Transactional occurrence persistence
apps/reminder/app/orchestration/ Temporal workflow, adapter, projections, fan-out
apps/reminder/app/automation.py Shared scheduled/Event coordinator
apps/reminder/app/event_intake.py Persistent Event Inbox and ordering fences
apps/reminder/app/governance.py Owner-local access, hold, inventory, and purge
apps/reminder/app/api/            FastAPI health and capability routes
apps/reminder/app/adapters/       Production-shaped HTTP adapters
apps/reminder/tests/              Unit, integration, and certification tests
migrations/                       Alembic migrations
docs/                             Roadmaps and operational runbooks
```

## Invariants

These rules are mandatory:

- `evaluate` and `materialize` are pure: no I/O, wall clock, randomness, or mutation.
- `reconcile` is idempotent by stable Reminder Key.
- One Temporal workflow exists per Recipient Occurrence under a stable workflow ID.
- The Effect Boundary is `ready -> effect_releasing`; post-boundary mutation fails closed.
- Reschedule, suppress, and cancel are pre-boundary operations only.
- Acknowledgement requires an explicit action, single-use nonce, exact binding, and verified
  Contact identity. Free text never completes a reminder.
- Published `contracts/v1` fields are immutable. Breaking changes require `v2`.
- Lifecycle, audit, business state, and durable work must commit atomically where specified.
- Governance commands are ordered, idempotent, and fail closed.
- Never place raw phone numbers, email addresses, physical addresses, message bodies, JWTs,
  secrets, or provider payloads in Reminder state, Temporal state, logs, traces, or metric
  labels.
- Do not persist operational ERP fields in Reminder state. Keep references, versions, and
  evidence digests only.

## Development Rules

- Python 3.11 is the supported version; CI runs Python 3.11.
- Use Pydantic 2 and SQLAlchemy 2 async patterns already established in the repository.
- Keep lines at 100 characters. Ruff uses `E, F, I, UP, B`.
- Keep mypy clean for `contracts apps`.
- Prefer the smallest correct change. Do not add compatibility code without a concrete need.
- Add or update tests for every behavior change, including rejection and conflict paths.
- Use `apply_patch` for manual edits.
- Do not revert unrelated worktree changes.
- Do not use destructive Git commands such as `git reset --hard` or `git checkout --`.

## Verification

Run the complete gate before committing:

```bash
python -m ruff check .
python -m mypy contracts apps
python -m pytest
```

Run a focused suite when iterating:

```bash
python -m pytest apps/reminder/tests/test_acknowledgement.py
python -m pytest apps/reminder/tests/test_orchestration_workflow.py
python -m pytest apps/reminder/tests/test_m8_certification.py
```

Temporal certification tests must fail if the Temporal test server is unavailable. Do not
silently skip required certification.

## Database And Migrations

- Production schema changes require a new file under `migrations/versions/`.
- Maintain the Alembic `down_revision` chain.
- Tests use the shared SQLite fixture and never run Alembic.
- Never call `Base.metadata.create_all()` against production.
- Verify a migration with a throwaway database, then remove it:

```bash
REMINDER_DATABASE_URL=sqlite+aiosqlite:///./_migration_check.db python -m alembic upgrade head
```

Datetimes are timezone-aware. SQLite may return naive values; normalize them at persistence
boundaries as existing services do.

## Security And Observability

- Invocation Tokens always enforce audience, issuer, expiry, issued-at, and capability.
- Production requires signature verification and all configured neighboring-App endpoints.
- Nonces reject reuse, expiry, exact-binding mismatch, wrong sender, and unauthorized delegate.
- Audit and telemetry store digests or bounded classifications, not sensitive payloads.
- Provider acceptance and delivery latency are separate from Reminder workflow start latency.

## Change Workflow

1. Read this file and the relevant section of `docs/PLAN.md`.
2. Inspect the existing implementation and tests before editing.
3. Follow frozen contract and ownership rules.
4. Add migrations and tests for model or behavior changes.
5. Run Ruff, mypy, pytest, and the migration smoke test when applicable.
6. Inspect `git status`, `git diff`, and recent history before committing.

Commit messages follow the repository convention:

```text
M8: concise change description
```

Do not commit secrets, tokens, generated databases, or temporary artifacts.
