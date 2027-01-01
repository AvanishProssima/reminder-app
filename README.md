# reminder-app

Governed **Reminder App** microservice. Production-shaped from the first commit:
pure deterministic evaluation, idempotent reconciliation, and per-recipient-occurrence
Temporal orchestration behind an explicit Effect Boundary.

> **Status:** M0–M6 delivered — a reminder fires end-to-end against a real Temporal
> server. Delivery and source data go through in-process contract fakes until the
> WhatsApp/ERP Apps exist behind the Gateway. See `docs/PLAN.md` for the roadmap.

## Quick start

```bash
pip install -e ".[dev]"
pytest            # 125 tests: contracts, engine, workflow chaos suite, adapters, API
ruff check .
mypy contracts apps
```

The workflow tests use Temporal's time-skipping test server — no services needed.

### Run it live

```bash
temporal server start-dev            # Temporal + Web UI (http://localhost:8233)
python -m apps.reminder.demo.server  # app + worker + console
```

Open the demo console at **http://127.0.0.1:8100/demo**: schedule a reminder, watch it
wait, fire, cross the Effect Boundary, and land in the WhatsApp panel; then deliver
provider events and acknowledge it. Delivery goes to the contract fake — nothing real
is ever sent. A recorded run is in [`video/reminder-app-demo.mp4`](video/reminder-app-demo.mp4).

## Layout

```
contracts/v1/           versioned, frozen schemas (identifiers, evidence, plan, policy
                        release, occurrence, acknowledgement, delivery, workflow signals)
apps/reminder/app/      the microservice
  evaluator/            pure deterministic evaluate()
  reconcile/scheduling  idempotent convergence + occurrence scheduling
  materialize           schedule -> UTC fire instant + provenance
  workflows/            RecipientOccurrenceWorkflow + activities (Temporal)
  adapters/             Orchestration + Delivery Correlation adapters (Consumer Inbox)
  policies.py           immutable policy-release registry
  occurrence.py         lifecycle FSM + Effect Boundary fence
  acknowledgement.py    single-use nonce ledger
  api/                  token-guarded capability routes + health/metrics
  worker.py             production-shaped worker (Temporal + both relays)
  demo.py               /demo console (opt-in only)
apps/reminder/test_support/   contract fakes (Effect Receipts, scripted faults)
apps/reminder/tests/    125 tests incl. the 18-test workflow chaos suite
apps/reminder/demo/     demo server, console page, browser recorder
migrations/             Alembic (0001_initial … 0003_orchestration)
video/                  recorded end-to-end demo
```

## Principles (non-negotiable)

- One authoritative owner per fact/effect. Private DB. No cross-App joins.
- `evaluate` is pure; `reconcile` is idempotent; one Temporal workflow per occurrence.
- No reschedule/cancel after the Occurrence Effect Boundary.
- No free-text acknowledgement; explicit action + nonce only.
- No raw phone/email anywhere outside the owning App.
- Provider evidence (delivered/read) never satisfies a business-acknowledgement criterion.
