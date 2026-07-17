# Reminder App

Reminder App is a governed, independently deployable Python microservice that owns the
meaning and lifecycle of business reminders. It evaluates immutable policies, reconciles
desired state, materializes schedules, orchestrates one Temporal workflow per recipient
occurrence, records delivery evidence, and completes reminders only through explicit,
verified acknowledgement.

The service cooperates with ERP, Contact, WhatsApp, Evidence Store, Event Backbone, and
Gateway services exclusively through frozen contracts. It never imports their internals or
opens their databases.

## Current Capabilities

- Immutable, content-addressed PO, Tender, and LOA policy releases.
- Pure deterministic policy evaluation.
- Idempotent reconciliation by stable Reminder Key.
- IANA timezone and Business Calendar schedule materialization.
- Durable Recipient Occurrences and typed Lifecycle Events.
- One Temporal workflow per recipient occurrence.
- Effect Boundary fencing for irreversible delivery.
- Durable Work Outbox starts and workflow signals.
- Forward-only Channel Message Event processing through a deduplicating Inbox.
- Single-use acknowledgement nonces with Contact-verified identity proofs.
- Atomic occurrence, obligation, audit, lifecycle, and Temporal-signal convergence.
- Ordered owner-local governance withdrawal, hold, inventory, and purge controls.
- Authenticated FastAPI capabilities with authorization and invocation replay fencing.
- Prometheus metrics for start latency, fan-out skew, provider outcomes, Inbox/Outbox
  health, reconciliation, and acknowledgement results.
- Deterministic neighboring-App fakes and configurable production HTTP adapters.
- End-to-end PO and Tender certification against a real Temporal test server.

See [`docs/PLAN.md`](docs/PLAN.md) and [`docs/M8_PLAN.md`](docs/M8_PLAN.md) for the roadmap
and milestone details.

## Quick Start

Python 3.11 is the supported development and CI version.

```bash
python -m venv .venv
```

Activate the environment on Linux or macOS:

```bash
source .venv/bin/activate
```

Activate it in PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install and verify the project:

```bash
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
python -m ruff check .
python -m mypy contracts apps
python -m pytest
```

The complete setup, database, API, Temporal, and troubleshooting instructions are in
[`SETUP.md`](SETUP.md).

## How It Works

The main business path is:

```text
scheduled invocation or ERP Event
    -> authoritative evidence and audience resolution
    -> pure evaluate
    -> idempotent reconcile
    -> schedule materialization
    -> persisted Recipient Occurrence + Lifecycle Event
    -> Event Outbox / Inbox
    -> Work Outbox
    -> Temporal workflow
    -> revalidation and message preparation
    -> Effect Boundary
    -> send-prepared
    -> Channel Message Events
    -> explicit acknowledgement
    -> satisfied occurrence and obligation
```

### Core Ownership Rules

- Reminder owns policy meaning, reminder state, occurrence state, and acknowledgement
  consumption.
- ERP owns operational source truth.
- Contact owns people, channel eligibility, address grants, and identity proofs.
- WhatsApp owns message preparation, provider delivery, reconciliation, and webhooks.
- Temporal executes workflows but is not the owner of Reminder business truth.
- The private Reminder database contains only opaque references, versions, and digests for
  neighboring-App data.

## Repository Map

```text
contracts/v1/                    Frozen public and consumed contracts
contracts/tests/                 Contract and canonicalization tests
apps/reminder/app/
  adapters/                      Production HTTP neighboring-App adapters
  api/                           FastAPI health and business capability handlers
  audit/                         Digest-only Audit/Event Outbox helper
  database/                      SQLAlchemy models and session helpers
  evaluator/                     Pure deterministic evaluate()
  orchestration/                 Temporal workflow, adapter, fan-out, projections
  acknowledgement.py            Nonce issuance and atomic acknowledgement
  automation.py                 Scheduled and Event-triggered coordinator
  catalog.py                    Immutable policy releases and bindings
  event_intake.py               Persistent Event Inbox and ordering fences
  governance.py                 Access withdrawal, hold, inventory, and purge
  lifecycle_events.py           Lifecycle publication and orchestration intake
  materialize.py                Pure schedule-to-UTC materialization
  occurrence.py                 Pure Recipient Occurrence state machine
  occurrence_service.py         Transactional occurrence persistence
  reconcile.py                  Idempotent state convergence
apps/reminder/tests/             Unit, integration, Temporal, and certification tests
migrations/                      Alembic migrations
docs/                            Plans and adapter runbook
```

## Study Guide

Read the code in this order:

1. `AGENTS.md` for architecture constraints and repository rules.
2. `contracts/v1/identifiers.py`, `policy.py`, `evidence.py`, and `plan.py` for core types.
3. `apps/reminder/app/catalog.py` for real policy data.
4. `apps/reminder/app/evaluator/__init__.py` for the pure evaluator.
5. `apps/reminder/app/reconcile.py` for idempotent convergence.
6. `apps/reminder/app/materialize.py` and `occurrence.py` for scheduling and lifecycle rules.
7. `apps/reminder/app/occurrence_service.py` for transactional persistence.
8. `apps/reminder/app/event_intake.py` and `lifecycle_events.py` for durable event flow.
9. `apps/reminder/app/orchestration/workflow.py` and `adapter.py` for Temporal execution.
10. `apps/reminder/app/acknowledgement.py` for explicit completion.
11. `apps/reminder/app/governance.py` for owner-local governance.
12. `apps/reminder/app/api/business.py` and `adapters/http.py` for service boundaries.
13. `apps/reminder/tests/test_m8_certification.py` for the complete vertical slices.

## Policies

The catalog currently contains:

| Policy | Trigger | Schedule | Completion |
|---|---|---|---|
| `po-approval-pending/v1` | PO transition to `PENDING_APPROVAL` | SLA after approval request | Explicit acknowledgement |
| `tender-due-date/v1` | Scheduled from `dueDate` | 7 days before at 09:00 Asia/Kolkata | Explicit acknowledgement |
| `loa-warranty-expiry/v1` | Scheduled from `warrantyEndDate` | 30 days before at 09:00 Asia/Kolkata | Explicit acknowledgement |

The LOA policy demonstrates data-only expansion: it required no evaluator, reconciliation,
materialization, occurrence, or workflow branch.

## API Surface

The FastAPI application exposes:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/healthz` | Liveness |
| `GET` | `/readyz` | Readiness payload |
| `GET` | `/metrics` | Prometheus exposition |
| `GET` | `/v1/manifest` | App Manifest |
| `POST` | `/v1/evaluate` | Pure policy evaluation |
| `POST` | `/v1/reconcile` | Desired-state reconciliation |
| `GET` | `/v1/policies/{policy_id}/{version}` | Policy retrieval |
| `GET` | `/v1/occurrences/{occurrence_id}` | Occurrence retrieval |
| `POST` | `/v1/acknowledgements` | Explicit acknowledgement |
| `POST` | `/v1/automations/invoke` | Scheduled or Event Automation invocation |
| `POST` | `/v1/events/channel` | Normalized Channel Message Event consumption |

Business routes require an Invocation Token with the exact route capability. Mutating routes
also use stable invocation IDs to reject conflicting replay.

## Non-Negotiable Invariants

- `evaluate` and `materialize` are pure: no I/O, clock, or randomness.
- `reconcile` is idempotent for an unchanged desired plan.
- Published `contracts/v1` fields are immutable; breaking changes require `v2`.
- The Effect Boundary is the point of no return.
- Reschedule, suppress, and cancel are pre-boundary operations only.
- Free text never satisfies a reminder.
- Acknowledgement requires a single-use nonce and verified sender identity.
- No raw phone number, email address, message body, JWT, or secret enters Reminder state,
  Temporal state, logs, traces, or metric labels.
- Governance commands are ordered, idempotent, and fail closed.

## Development Commands

```bash
python -m ruff check .
python -m mypy contracts apps
python -m pytest
```

Run one focused suite:

```bash
python -m pytest apps/reminder/tests/test_acknowledgement.py
python -m pytest apps/reminder/tests/test_orchestration_workflow.py
python -m pytest apps/reminder/tests/test_m8_certification.py
```

## Documentation

- [`SETUP.md`](SETUP.md): installation, database, API, configuration, and troubleshooting.
- [`AGENTS.md`](AGENTS.md): contributor and coding rules.
- [`docs/PLAN.md`](docs/PLAN.md): service implementation roadmap.
- [`docs/M8_PLAN.md`](docs/M8_PLAN.md): M8 vertical-slice plan.
- [`docs/M8_ADAPTER_RUNBOOK.md`](docs/M8_ADAPTER_RUNBOOK.md): production adapter rollout,
  rollback, and incident handling.

## License

This repository is proprietary. See `pyproject.toml` for package metadata.
