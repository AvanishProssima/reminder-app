# AGENTS.md

Guidance for AI coding agents (and new contributors) working in this repository. Read this before making changes.

## Project overview

This is the **Reminder App** — one independently deployable microservice in a governed
workspace platform. It owns reminder *meaning*: immutable Reminder Policies, a pure
deterministic evaluator, idempotent reconciliation, schedule materialization, the
recipient-occurrence lifecycle, the acknowledgement nonce ledger, governance, and
escalation.

It is **one of four cooperating Apps** (the others — ERP, Contact, WhatsApp — plus the
App Gateway, Evidence Store, and Event Backbone) that this service consumes through
**frozen, versioned contracts**. Those neighbors are not in this repo; they are
represented by contracts in `contracts/v1/` and by in-process contract fakes until the
real services exist. **Never import another App's internals or open its database** —
hold `ResourceReference`/`PersonReference` + digests only.

The authoritative architecture (the source of truth for any normative question) lives
in the **sibling repo `Reminder-Agent/docs/`**: `CONTEXT.md` (glossary),
`docs/architecture/` (Target Architecture, Domain Model & Lifecycles, App Platform
Contracts), and ADRs `0001`–`0112`. Where this code and those docs disagree, the docs
win — raise it, don't silently code around it. The build roadmap is `docs/PLAN.md`.

## Current state (read this carefully)

This `master` is the **merge of two parallel delivery lines** — the M6 Temporal
orchestration line and the M8 vertical-slices line — sharing one private schema.
Both test suites run green together.

**From the M6 line:**
- Pure deterministic `evaluate` → content-addressed `DesiredReminderPlan`
  (`evaluator/`); policy-release registry (`policies.py`).
- Idempotent `reconcile` + occurrence scheduling (`reconcile.py`, `scheduling.py`) →
  `Reminder`, `RecipientObligation`, persisted `Occurrence` rows (`recipient_occurrence`).
- `materialize` (IANA tz, DST gap/overlap, Business Calendar) → UTC fire instant +
  provenance.
- **`RecipientOccurrenceWorkflow`** (`workflows/`) — one Temporal workflow per
  occurrence: waits, live-revalidates, prepares, crosses the Effect Boundary, releases
  once under a stable invocation id, waits for provider/business evidence, closes or
  escalates. A validating transition table (`workflows/activities.py:_TRANSITIONS`)
  enforces the lifecycle and the fence in the persistence layer.
- Orchestration + Delivery Correlation adapters (`adapters/__init__.py`) over a
  deduplicating Consumer Inbox; idempotent-start gateway (`worker.py`).
- Token-guarded capability routes (`api/capabilities.py`); `/demo` console (opt-in);
  `video/reminder-app-demo.mp4` records a full live cycle.
- 130 tests including an 18-test chaos suite on the real Temporal test server.

**From the M8 line:**
- `orchestration/` — parallel workflow/adapter/projection/fan-out implementation over
  its own tables (`recipient_occurrence_m8`, `work_outbox`, `event_inbox`,
  `aggregate_event_cursor`, `invocation_fence`).
- `governance.py` + governance tables — owner-local tombstone/hold/purge with receipts.
- `automation.py`, `catalog.py`, `publication.py`, `occurrence_service.py`,
  `event_intake.py`, `channel_event_intake.py`, `lifecycle_events.py`,
  `api/business.py`, `adapters/http.py` — policy publication, automation intake,
  business API, HTTP transports.
- `dependencies.py` — injectable fakes for every neighboring App.
- Certification suites: `test_m8_certification.py`, `test_governance.py`,
  `test_orchestration_*`, and more.
- Alembic chain 0001…0009 (0003 is the merged union step; 0006's occurrence table is
  `recipient_occurrence_m8` to coexist with M6's `recipient_occurrence`).

**Not yet built (do not assume it exists):**
- The two orchestration engines are **not yet unified** — they coexist deliberately.
  Unifying (or retiring one) is the next architectural decision; until then, do not
  mix their tables or import across the two implementations.
- Real App seams (Gateway/ERP/Contact/WhatsApp) — interfaces + fakes only.
- Escalation effects `supplements`/`transfers`; audience-completion aggregation.
- Recurrence / rolling horizon; free-text acknowledgement proposals; Correction
  Occurrences.

## Setup commands

```bash
pip install -e ".[dev]"          # install runtime + dev deps (Python >=3.11)
pytest                           # run all tests (both suites)
ruff check .                     # lint
mypy contracts apps              # typecheck
```

If `ruff`/`mypy`/`pytest` are not on your PATH, invoke them as `python -m ruff`,
`python -m mypy`, `python -m pytest`.

CI (`.github/workflows/ci.yml`) runs `ruff check .`, `mypy contracts apps`, `pytest` on
Python 3.11 and must stay green on every commit.

To run the system for real:

```bash
temporal server start-dev                                  # Temporal + UI on :8233
python -m apps.reminder.demo.server                        # app + worker + console
# console: http://127.0.0.1:8100/demo
```

Delivery goes to the in-process contract fake — nothing real is ever sent.
`SETUP.md` carries the full setup/database/API/troubleshooting guide from the M8 line.

## Repository layout

```
contracts/v1/        frozen, versioned schemas (the public contract surface)
  identifiers.py canonical.py policy.py policy_release.py evidence.py plan.py
  reconcile.py occurrence.py audience.py completion.py acknowledgement.py
  escalation.py delivery.py workflow.py api.py channel.py
apps/reminder/app/   the microservice
  evaluator/         PURE deterministic evaluate() — no I/O, no clock
  reconcile.py       idempotent convergence by stable Reminder Key
  scheduling.py      plan verification + occurrence scheduling (M6 reconcile_plan)
  policies.py        immutable policy-release registry (M6)
  materialize.py     PURE schedule -> UTC fire instant + provenance
  occurrence.py      occurrence FSM + Effect Boundary fence + event payloads
  occurrence_service.py  M8 transactional occurrence persistence
  acknowledgement.py single-use nonce consume -> Business Acknowledgement
  escalation.py      new linked escalation occurrence (pure helper)
  workflows/         M6: RecipientOccurrenceWorkflow + activities + transition engine
  orchestration/     M8: workflow, adapter, projections, fan-out
  adapters/          M6 adapters (orchestration/correlation) + M8 HTTP transports
  automation.py event_intake.py channel_event_intake.py lifecycle_events.py
  catalog.py publication.py governance.py   M8 slices
  database/ models.py  SQLAlchemy 2 async Base + models (18 tables, both engines)
  audit/             append_outbox (commits atomically with business state)
  api/               health/metrics + M6 capability routes + M8 business routes
  sdk/ dependencies.py  Invocation Token validation; injectable fakes
  demo.py            /demo console router (mounted only when create_app(demo=True))
  worker.py          production-shaped M6 worker: Temporal polling + both relays
  manifest.py main.py settings.py observability/
apps/reminder/test_support/   M6 contract fakes (Effect Receipts, scripted faults)
apps/reminder/tests/    both suites: M6 chaos/API + M8 certification/governance
apps/reminder/demo/     demo server, console page, browser recorder
migrations/             Alembic 0001..0009 (0003 = merged union step)
video/                  recorded end-to-end demo (MP4 + key frames)
.github/workflows/      CI
```

## Architecture & ownership rules (non-negotiable)

Straight from the ADRs, enforced by tests where possible:

- **One authoritative owner per fact/effect.** Private schema; no foreign keys into
  another owner's tables; no cross-App joins (ADR 0004).
- **`evaluate` and `materialize` are pure and deterministic** — no I/O, no wall clock.
  The I/O-free guard test on `evaluate` must stay green. Same inputs ⇒ same digest.
- **`reconcile` is idempotent** by stable Reminder Key — repeats are no-ops.
- **One Temporal workflow per Recipient Occurrence** (ADR 0027) — started only by an
  Orchestration Adapter from outbox events, never by reconcile.
- **Occurrence Effect Boundary is the point of no return.** The transition table in
  `workflows/activities.py` enforces it in the persistence layer: post-boundary
  cancel/suppress is fatal, evidence only advances (ADR 0092/0100).
- **Acknowledgement is explicit only** — verified sender + single-use nonce. Free text
  never satisfies a Completion Criterion (ADR 0095).
- **No raw phone/email/addresses** in models, logs, events, or Temporal state — opaque
  references and digests only (ADR 0029).
- **No operational ERP truth copied into state/memory** — references + source versions
  only (ADR 0080).
- **Content-addressing is RFC 8785** (`canonical.digest`) for every immutable artifact.

## Coding conventions

- Python >=3.11 (CI pins 3.11). Pydantic 2 models; SQLAlchemy 2 async `Mapped`.
- Line length **100**; `ruff` selects `E, F, I, UP, B`. Keep `mypy contracts apps` clean.
- **Contracts are immutable per version.** Editing a published `contracts/v1/*` field is
  a breaking change — create a `v2` instead. Never mutate an immutable record model.
- Pure functions live in `evaluator/`, `materialize.py`, and `contracts/v1` predicates.
  Anything touching DB or a clock is a service/action, not pure.
- Tests use the shared async sqlite fixtures (`sessions` in conftest, the M6 workflow
  harness in `test_workflow.py`, the M8 fixtures in their modules). Tests never run
  Alembic against a production database.

## Testing instructions

- Add or update tests for anything you change, even if not asked.
- Keep golden digests in `test_evaluator.py` in sync with intentional evaluator changes
  (bump `EVALUATOR_RELEASE` and update pinned digests together).
- For DST/calendar/Effect-Boundary/nonce behavior, exercise rejection and conflict paths.
- Before committing, the whole loop must pass: `ruff check . && mypy contracts apps &&
  pytest`.

## Database & migrations

- The chain is 0001…0009; **0003 is the merged union step** and 0006's table is
  `recipient_occurrence_m8` (M6's `Occurrence` keeps `recipient_occurrence`).
- Add a new file under `migrations/versions/` for any model change; chain `down_revision`.
- Verify: `REMINDER_DATABASE_URL=sqlite+aiosqlite:///./_c.db python -m alembic upgrade
  head`, then delete the throwaway db.
- Datetimes are timezone-aware; on sqlite they round-trip naive, so comparisons must
  normalize (`as_utc` in `database/__init__.py`).

## Security considerations

- Invocation Tokens: audience + expiry enforced regardless of signature mode; in
  production `settings.validate_production()` also requires every neighboring endpoint.
- Acknowledgement nonces are single-use and replay-protected; every rejection path
  fails closed.
- Never log JWTs, secrets, raw addresses, or audit/event payload bodies.

## Working in this repo

- Run the verification loop before every commit: `ruff check .`, `mypy contracts apps`,
  `pytest`. CI runs exactly these.
- When implementing a milestone, follow `docs/PLAN.md` and the cited ADRs; re-read the
  relevant ADR in `Reminder-Agent/docs/adr/` first to avoid drift.
- Commit messages: `Mn: <summary>` matching the existing milestone history.
