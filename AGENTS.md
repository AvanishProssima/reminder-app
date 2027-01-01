# AGENTS.md

Guidance for AI coding agents (and new contributors) working in this repository. Read this before making changes.

## Project overview

This is the **Reminder App** — one independently deployable microservice in a governed
workspace platform. It owns reminder *meaning*: immutable Reminder Policies, a pure
deterministic evaluator, idempotent reconciliation, schedule materialization, the
recipient-occurrence lifecycle, the acknowledgement nonce ledger, and escalation.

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

**Implemented and tested (milestones M0–M6):**
- `contracts/v1/` — identifiers, RFC 8785 canonicalization/digest, policy, policy
  release, evidence, plan, reconcile, occurrence/materialization, audience, completion,
  acknowledgement, escalation, delivery, workflow signals.
- Pure deterministic `evaluate` → content-addressed `DesiredReminderPlan`.
- Idempotent `reconcile` + occurrence scheduling → `Reminder`, `RecipientObligation`,
  persisted `Occurrence` rows; atomic Lifecycle Events via the outbox.
- `materialize` (IANA tz, DST gap/overlap, Business Calendar resolver) → UTC fire
  instant + provenance.
- Acknowledgement: single-use nonce ledger, atomic Business Acknowledgement.
- **Temporal orchestration (M6):** one `RecipientOccurrenceWorkflow` per occurrence —
  waits for the fire instant, live-revalidates, renders via the delivery seam, crosses
  the Effect Boundary, releases once under a stable invocation id, waits for provider
  and business evidence, then closes or escalates. Activities in
  `apps/reminder/app/workflows/activities.py`; 18 chaos tests on the real Temporal
  test server (`test_workflow.py`).
- **Orchestration + Delivery Correlation adapters:** outbox → workflow
  starts/signals/cancels through a deduplicating Consumer Inbox (ADR 0090/0100); 8 tests.
- **HTTP capability routes** guarded by Invocation Tokens (register policy, reconcile,
  read occurrence, acknowledge); 11 tests.
- Contract fakes for WhatsApp and ERP in `apps/reminder/test_support/` — they honour
  Effect Receipts, exact-replay idempotency, and scripted faults (`ResponseLost`,
  `ProviderRejected`); 9 contract tests of their own.
- Demo: `python -m apps.reminder.demo.server` serves a live console at `/demo`
  (opt-in only, never mounted in production); `apps/reminder/demo/record.py` records a
  browser-driven run (`video/reminder-app-demo.mp4` in the repo).
- 9 tables, Alembic migrations to `0003_orchestration`, CI on Python 3.11.
- **125 tests**; `ruff` + `mypy` clean. A reminder fires end-to-end against a real
  Temporal server (`temporal server start-dev`).

**Not yet built (do not assume it exists):**
- **Real App seams** — delivery and source go through in-process contract fakes; the
  Gateway, ERP, Contact, and WhatsApp Apps are still interfaces only (`worker.run`
  accepts real ports when they exist, and logs a loud warning when the fakes are in).
- The **Work Outbox table** of ADR 0090 is approximated, not built: relay_once
  receives durably before applying and the gateway treats an already-started id as
  success, but there is no separate consumer work-queue table yet.
- **Gap detection** quarantines a version-gapped event for operators; the governed
  WhatsApp/Reminder state read that would reconcile it is M7+.
- Escalation effects `supplements`/`transfers` (only `satisfies` and the default
  `leaves_outstanding` are applied); audience-completion aggregation (M8).
- Recurrence / rolling horizon; fan-out start-skew measurement (fan-out itself is
  bounded at 16 concurrent and tested at 100 recipients); worker-restart crash tests
  (deterministic replay is covered by the Replayer test); governance tombstone/purge
  (M7). Free-text acknowledgement proposals; Correction Occurrences.

## Setup commands

```bash
pip install -e ".[dev]"          # install runtime + dev deps (Python >=3.11)
pytest                           # run all tests (130 as of M6)
ruff check .                     # lint
mypy contracts apps              # typecheck
```

If `ruff`/`mypy`/`pytest` are not on your PATH, invoke them as `python -m ruff`,
`python -m mypy`, `python -m pytest`.

CI (`.github/workflows/ci.yml`) runs `ruff check .`, `mypy contracts apps`, `pytest` on
Python 3.11 and must stay green on every commit.

The Temporal workflow tests use the SDK's time-skipping test server and need no running
services. To run the system for real:

```bash
temporal server start-dev                                  # Temporal + UI on :8233
python -m apps.reminder.demo.server                        # app + worker + console
# console: http://127.0.0.1:8100/demo  (schedule a reminder from the console's API or
# seed one with apps/reminder/tests/scenarios.apply_plan, then watch it fire)
```

Delivery goes to the in-process contract fake — nothing real is ever sent.

## Repository layout

```
contracts/v1/        frozen, versioned schemas (the public contract surface)
  identifiers.py     ResourceReference, PersonReference (opaque, no raw addresses)
  canonical.py       RFC 8785 canonicalization + sha256 digest (content-addressing)
  policy.py policy_release.py evidence.py plan.py reconcile.py occurrence.py
  audience.py completion.py acknowledgement.py escalation.py
  delivery.py        prepare/send/Effect Receipt/Channel Message Event contracts
  workflow.py        workflow input + signal shapes (references only)
apps/reminder/app/   the microservice
  evaluator/         PURE deterministic evaluate() — no I/O, no clock
  reconcile.py       idempotent convergence by stable Reminder Key
  scheduling.py      plan verification + occurrence scheduling (this module owns
                     reconcile_plan: verify → reconcile → converge occurrences)
  policies.py        immutable policy-release registry (a version is written once)
  materialize.py     PURE schedule -> UTC fire instant + provenance
  occurrence.py      occurrence state machine + Effect Boundary fence + event payloads
  acknowledgement.py single-use nonce consume -> Business Acknowledgement
  escalation.py      new linked escalation occurrence (pure helper)
  workflows/         RecipientOccurrenceWorkflow + activities (all I/O lives here;
                     context bound once per process by the worker)
  adapters/          Orchestration Adapter + Delivery Correlation Adapter
                     (Consumer Inbox dedup; ADR 0090/0100)
  database/          SQLAlchemy 2 async Base + models (private DB only)
  models.py          OutboxRecord, Reminder, RecipientObligation, Occurrence,
                     AcknowledgementNonce, BusinessAcknowledgement, PolicyRelease,
                     ConsumerInbox
  audit/             append_outbox (commits atomically with business state)
  api/               health/readiness/metrics + capability routes (token-guarded)
  sdk/               Invocation Token validation (audience + expiry enforced)
  demo.py            /demo console router (mounted only when create_app(demo=True))
  worker.py          production-shaped worker: Temporal polling + both relays
  manifest.py        App Manifest payload (resource types, capabilities, events)
  main.py settings.py observability/
apps/reminder/test_support/   contract fakes (FakeWhatsApp with Effect Receipts and
                     scripted faults; FakeErp live-revalidation)
apps/reminder/tests/ unit + integration + workflow chaos tests (conftest fixtures)
apps/reminder/demo/  demo server, console page, browser recorder
migrations/          Alembic (env.py async); versions/0001_initial … 0003_orchestration
video/               recorded end-to-end demo (MP4 + key frames)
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
- **One Temporal workflow per Recipient Occurrence** (ADR 0027) — `workflows/__init__.py`;
  started only by the Orchestration Adapter from outbox events, never by reconcile.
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
