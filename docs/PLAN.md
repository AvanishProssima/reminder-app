# Reminder App Microservice — Focused Implementation Plan

> **Status:** accepted blueprint. **M0–M5 delivered; M6–M7 certified locally; M8.0-M8.9
> implemented and tested locally.** Live neighboring-App conformance remains environment-
> dependent.
> **Scope:** deliver the **Reminder App** as a production-shaped, independently deployable microservice. The broader governed platform (Identity, Workspace, App Gateway, ERP/Contact/WhatsApp Apps) is consumed through **frozen versioned contracts backed by test doubles**, not built first.
> **Normative references:** the authoritative architecture lives in the sibling repo `Reminder-Agent/docs/` — `CONTEXT.md`, `docs/architecture/*` (Target Architecture, Domain Model & Lifecycles, App Platform Contracts), and ADRs `0001`–`0112`. Where this plan simplifies, those docs win.
> **Origin:** `Reminder-Agent/docs/superpowers/plans/2026-07-16-reminder-app-microservice.md`.

## Progress

| Milestone | Status | Commit | Summary |
|---|---|---|---|
| **M0** | ✅ done | `ac2f136` | repo, frozen contracts, RFC 8785 digest, CI |
| **M1** | ✅ done | `98cff11` | FastAPI app, App Manifest, atomic Audit/Event outbox, Invocation Token validation |
| **M2** | ✅ done | `c2d2b70` | pure deterministic `evaluate` + plan/evidence contracts (golden digests pinned) |
| **M3** | ✅ done | `18e7a8d` | idempotent `reconcile` + Reminder/Obligation persistence + Lifecycle Events + Alembic |
| **M4** | ✅ done | `8af285f` | Schedule Materialization (IANA tz, DST gap/overlap, calendar) + Occurrence FSM + Effect Boundary |
| **M5** | ✅ done | `77c7e2e` | audience drift, completion criterion, acknowledgement nonce, escalation |
| **M6** | ✅ certified locally | — | Temporal occurrence workflow, durable Work Outbox adapter, fan-out, projections, and provider fakes |
| **M7** | ✅ certified locally | — | Governance tombstone/purge, ordered commands, digest-only audit, and rejection paths |
| **M8** | ✅ implemented locally | — | Delivery/ack loop, APIs, SLO telemetry, PO/Tender certification, LOA expansion, and HTTP adapters |

**Current shape:** a rigorously-tested domain engine + frozen contracts (150 tests). The
pure/idempotent core, immutable policy catalog, dependency fakes, persisted occurrences,
durable start work, Effect Boundary, Temporal workflow, fan-out, and governance fence are
implemented and connected locally by a complete
trigger → evidence → evaluate → reconcile → persisted occurrence → Lifecycle Event →
Temporal → delivery → acknowledgement path. Live neighboring-App conformance remains
environment-dependent. See `AGENTS.md` for working in this repo.

**Local verification:** `python -m ruff check .`, `python -m mypy contracts apps`, and
`python -m pytest` pass. The local suite contains 150 tests and includes real Temporal test
server certification, four PO/Tender cycles, and a 100-recipient start-skew cohort.

The detailed M8 execution sequence, status, deliverables, and exit gates are maintained in
`docs/M8_PLAN.md`. M8.0-M8.9 are implemented locally; live adapter conformance remains an
external deployment gate.

---

## 0. Why this plan (and not the platform-first one)

The accepted Foundation Plan builds the *entire* platform kernel before any reminder code. That is the correct program-level order, but it delays the Reminder App — the thing we are actually delivering — behind weeks of identity/workspace/gateway work.

This plan inverts the focus: **the Reminder App is the deliverable**, and every platform dependency is a **versioned contract** (`schema://…/v1`) with a **test double** behind it. The contracts and ownership seams are *real* (production-shaped); only the *other services* are simulated. When those services are built later, they implement the same contracts and the doubles are deleted — no Reminder App rewrite.

This is explicitly permitted by the roadmap rule *"frozen contracts before parallel work."*

---

## 1. What the Reminder App owns vs. depends on

### 1.1 Owned (we build, private DB, exclusive writer)

| Aggregate / capability | Source |
|---|---|
| Reminder Policy (immutable, versioned) | `DOMAIN_MODEL_AND_LIFECYCLES.md` §Reminder |
| Reminder Policy Evaluator — **pure `evaluate`** | ADR 0086, 0089 |
| Evaluation Evidence Bundle (content-addressed input) | ADR 0087, 0088 |
| Desired Reminder Plan (content-addressed, side-effect-free output) | ADR 0089 |
| `reconcile` — idempotent state convergence by stable Reminder Key | ADR 0025 |
| Reminder, Recipient Obligation, Reminder/Recipient Occurrence | ADR 0026, 0030 |
| Audience Resolution result + drift | CONTEXT.md |
| Schedule Materialization (rule + calendar → UTC instant) | ADR 0091 |
| Completion Criterion + Business Acknowledgement (nonce) | ADR 0028, 0095, 0096 |
| Escalation Occurrence (linked, independent) | ADR 0094 |
| Reminder Lifecycle Events (outbox) | ADR 0090 |
| Owner-local tombstone fence + governance-control adapter | ADR 0111, `APP_PLATFORM_CONTRACTS.md` §governance |

### 1.2 Depended-on (frozen contract + test double)

| Dependency | Contract consumed | Effect on Reminder App |
|---|---|---|
| App Gateway | Invocation Token, invocation fence, typed outcome | We expose/accept the Gateway contract; a test Gateway harness validates tokens & fences |
| ERP App | `erp.tender/v1`, `erp.loa/v1`, `erp.purchase-order/v1` profile projections + live-revalidation | Evidence Bundle is built from these; fake ERP returns frozen fixtures + versions |
| Contact App | `PersonReference`, `audience.resolve`, Channel Address Grant | Recipients are opaque Person Refs; fake Contact resolves POC → Person |
| WhatsApp App | `message.prepare` (Rendered Message Intent), `send-prepared` (Effect Receipt), Channel Message Events | Reminder stores only intent/message digests + refs; fake WhatsApp returns Effect Receipts |
| Evidence Store | Evidence Object + Evidence Read Grant | Large bundles stored there; in-process fake for tests |
| Event Backbone | Event envelope, at-least-once | We publish via outbox; fake backbone + Inbox for tests |
| Temporal | workflow execution (Recipient Occurrence) | Real Temporal test server (already a dependency) |

> **Hard rule:** the Reminder App **never** imports ERP/Contact/WhatsApp/Gateway internals, never opens their databases, and never sees raw phone/email. It holds `ResourceReference`/`PersonReference` + digests only (ADR 0004, 0029).

---

## 2. Tech stack

Python 3.11 · FastAPI · Pydantic 2 · SQLAlchemy 2 async · PostgreSQL 16 + asyncpg · Alembic · Temporal (worker + test server) · Prometheus client · pytest/pytest-asyncio · Docker Compose · GitHub Actions. RFC 8785 (JSON Canonicalization Scheme) for all content-addressing.

---

## 3. Build milestones (vertical slices)

Each milestone meets the "Definition of done" (`CURRENT_STATE_GAP_ANALYSIS.md:239`): schema migrations, versioned events/errors, authorization, idempotency, telemetry, tests, runbook. A UI demo or happy-path test does **not** close a milestone.

### M0 — Repo bootstrap, contracts, green CI  ✅
**Exit gate (met):** `git clone … && pip install -e . && pytest` is green; every contract type round-trips and has a stable digest; CI green from a fresh clone with no services running.

### M1 — App skeleton + Manifest + App SDK seams  ✅
**Exit gate (met):** the app boots; a reconcile stub commits a row + an outbox row in one transaction or rolls back; manifest passes validation; no raw secret/payload in logs.

### M2 — Pure `evaluate` (the heart)  ✅
**Exit gate (met):** determinism + idempotency proven; `evaluate` performs zero I/O (enforced by test); golden plan digests pinned and reproducible byte-for-byte.

### M3 — Idempotent `reconcile` + persistence + Lifecycle Events  ✅
**Exit gate (met):** repeated reconcile with the same plan is a no-op; cancelling a no-longer-desired reminder works; multi-recipient partial failure never overwrites a sibling (ADR 0030); events emitted atomically; Alembic migration verified to apply.

### M4 — Schedule Materialization + Occurrence lifecycle + Effect Boundary  ✅
**Exit gate (met):** DST gap/overlap, calendar non-working-day shift, pre-boundary reschedule, and post-boundary immutability tests pass.

### M5 — Audience, Completion, Acknowledgement, Escalation  ✅
**Exit gate (met):** duplicate/expired nonce rejected; wrong-sender rejected; authorized-delegate allowed; escalation creates a new occurrence without touching the original; free-text never acknowledges.

### M6 — Temporal occurrence workflow + Orchestration Adapter + Fan-out  ✅ certified locally
**Deliverables:** **Orchestration Adapter** as a Consumer (Inbox + Work Outbox) that idempotently starts/signals one Temporal workflow per Recipient Occurrence under a stable ID; the **Recipient Occurrence workflow** (wait → revalidate → `prepare` → envelope check → Effect Boundary → `send-prepared` → wait Channel Message Events → completion/escalation/correction); **Coordinated Fan-out** with Start-Skew measurement; chaos tests against the real Temporal test server.
**Exit gate:** crash before/after boundary, duplicate events, Temporal replay, provider timeout, indeterminate reconciliation, cancellation, and 100-recipient fan-out pass.

ADR 0090 requirements are covered locally by the persistent Inbox, ordering and gap fences,
governed recovery reads, Lifecycle Event adapter, and content-addressed durable Work Outbox
payloads.

### M7 — Governance, audit, certification  ✅ certified locally
**Deliverables:** owner-local tombstone fence; governance-control adapter (`withdraw_access|apply_hold|release_hold|inventory_owned_copies|purge_owned_copies`) returning signed Owner Purge Receipts; Audit Outbox on every mutation; App contract certification checklist.
**Exit gate:** access disappears before tombstone ack; hold blocks purge; stale/contradictory/gapped commands rejected; indeterminate reconciliation works.

### M8 — First business policies, end-to-end (then expand)
**Deliverables:** author immutable, versioned `po-approval-pending` and
`tender-due-date` Reminder Policy releases bound to Automations. PO is triggered by the
ERP `PENDING_APPROVAL` status-transition Event and an SLA timer; Tender is date-driven
from `dueDate`. Run both full cycles against deterministic ERP, Contact, WhatsApp,
Evidence Store, Event Backbone, and Gateway fakes, then expand with additional PO,
Tender, and LOA policy data with zero engine change.

**M8.0 prerequisites:** persist Recipient Occurrences; emit occurrence Lifecycle Events
atomically; implement ADR 0090 Inbox ordering/deduplication/gap recovery; make Work Outbox
commands crash-durable; connect explicit acknowledgement to a durable Temporal signal;
and instrument the authoritative timeliness and fan-out SLOs.

**Execution status:** M8.0-M8.9 are implemented locally. Live HTTP adapter conformance requires
the external Gateway, ERP, Contact, WhatsApp, Evidence Store, and Event Backbone deployments.

**Exit gate:** two complete schedule/event-triggered
evaluate→reconcile→orchestrate→deliver(fake)→ack cycles per project; 99.9% of eligible
occurrences are measurable from scheduled UTC instant to Temporal start acceptance within
60 seconds; fan-out cohorts up to 100 emit p95 ≤ 5 seconds and p99 ≤ 15 seconds start-skew
measurements; provider delivery latency remains a separate dependency SLI.

---

## 4. Contracts produced vs. consumed (frozen at M0, versioned forever)

**Produced:** `reminder.policy/v1`, `reminder.evidence-bundle/v1`, `reminder.desired-plan/v1`, `reminder.recipient-occurrence/v1`, Lifecycle Event types `/v1`, acknowledgement/escalation/audience/completion contracts.
**Consumed (as interfaces, satisfied by fakes now, real services later):** Gateway invocation/token/outcome, `erp.{tender,loa,purchase-order}/v1` + live-revalidation, Contact `audience.resolve` + Channel Address Grant + Acknowledgement Identity Proof, WhatsApp `message.prepare`/`send-prepared` + Effect Receipt + Channel Message Events, Evidence Object + Read Grant, Event envelope.

> Contract changes never edit a published version — they create `/v2`. This discipline starts at M0.

---

## 5. Non-negotiable guardrails
- One owner per fact/effect; private DB; no cross-App joins (ADR 0004).
- `evaluate` and `materialize` are pure/deterministic (no I/O, no wall clock); `reconcile` is idempotent; one Temporal workflow per occurrence (ADR 0027).
- No reschedule/cancel after the Effect Boundary (ADR 0092).
- No free-text acknowledgement; explicit action + nonce only (ADR 0095).
- No raw phone/email anywhere in Reminder/Temporal/logs (ADR 0029).
- No operational ERP truth in Memory/state — references + versions only (ADR 0080).
- Production-shaped from commit 1: migrations, idempotency, audit, observability, governance — not "later hardening."
