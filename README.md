# reminder-app

Governed **Reminder App** microservice. Production-shaped from the first commit:
pure deterministic evaluation, idempotent reconciliation, per-recipient-occurrence
Temporal orchestration, and explicit ownership boundaries.

> **Status:** M0 — repository bootstrap + versioned contracts. Business services land in later milestones.
> See `docs/superpowers/plans/2026-07-16-reminder-app-microservice.md` (carried over) for the full plan.

## Quick start

```bash
pip install -e ".[dev]"
pytest            # contract round-trip + canonicalization tests
ruff check .
mypy contracts
```

## Layout

```
contracts/    versioned, frozen schemas (identifiers, evidence, plan, policy, events, errors)
apps/reminder/  the microservice (lands in M1+)
test-support/   frozen-contract test doubles (lands in M1+)
infra/          docker compose for postgres + temporal (lands in M1+)
```

## Principles (non-negotiable)

- One authoritative owner per fact/effect. Private DB. No cross-App joins.
- `evaluate` is pure; `reconcile` is idempotent; one Temporal workflow per occurrence.
- No reschedule/cancel after the Occurrence Effect Boundary.
- No free-text acknowledgement; explicit action + nonce only.
- No raw phone/email anywhere outside the owning App.
