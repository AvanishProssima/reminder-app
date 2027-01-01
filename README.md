# Reminder App

@@1@@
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
Governed **Reminder App** microservice. Production-shaped from the first commit:
pure deterministic evaluation, idempotent reconciliation, schedule materialization,
and per-recipient-occurrence Temporal orchestration behind an explicit Effect
Boundary. It records delivery evidence and completes reminders only through explicit,
verified acknowledgement, cooperating with ERP, Contact, WhatsApp, Evidence Store,
Event Backbone, and Gateway services exclusively through frozen contracts — never
their internals or their databases.

> **Status:** M0–M6 delivered, integrated with the parallel M8 slice line — both test
> suites green (see `docs/PLAN.md`). A reminder fires end-to-end against a real
> Temporal server; delivery and source data go through in-process contract fakes until
> the real Apps exist behind the Gateway. `SETUP.md` has the full setup guide from the
> M8 line.
```

Activate it in PowerShell:

- One authoritative owner per fact/effect. Private DB. No cross-App joins.
- `evaluate` is pure; `reconcile` is idempotent; one Temporal workflow per occurrence.
- No reschedule/cancel after the Occurrence Effect Boundary.
- No free-text acknowledgement; explicit action + nonce only.
- No raw phone/email anywhere outside the owning App.
- Provider evidence (delivered/read) never satisfies a business-acknowledgement criterion.

<!-- from the M8 line -->
- [`docs/M8_ADAPTER_RUNBOOK.md`](docs/M8_ADAPTER_RUNBOOK.md): production adapter rollout,
  rollback, and incident handling.

## License

This repository is proprietary. See `pyproject.toml` for package metadata.
