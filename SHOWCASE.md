# The Reminder App — Project Summary

**Built by Avanish Upadhyay as an intern at Prossima Technologies · June–July 2026, taken live December 2026–January 2027**

> I designed and built the **Reminder App**: a governed, production-shaped notification microservice for an enterprise "governed workspace" platform. The project ran end-to-end — from a working autonomous-agent prototype, through 112 written Architecture Decision Records, to a rigorously tested microservice with frozen versioned contracts, a pure deterministic domain engine, and a hard security boundary around message delivery — and then I took it **live on a real Temporal server**, where a reminder now fires, delivers, and completes end-to-end. Every claim below is verifiable in the repositories: ~28,000 lines of code and documentation, 657 passing tests (130 in the microservice + 527 in the prototype), lint and type-check clean throughout, and a recorded demo at [video/reminder-app-demo.mp4](video/reminder-app-demo.mp4).

---

## 1. The problem

Enterprise teams (this deployment: an Accounts-Receivable operation tracking tenders, LOAs, purchase orders, FDRs, and warranties) lose money to missed deadlines. The naive fix — "send a WhatsApp message when a date is near" — hides a surprising number of hard problems:

- **Multi-recipient reminders**: if a reminder goes to 5 people and 1 delivery fails, you must not silently mark all 5 done — each recipient needs independent lifecycle state.
- **Time is a trap**: "7 days before the due date at 09:00 Asia/Kolkata" must survive DST gaps and overlaps, non-working-day business calendars, and be reproducible months later for audit.
- **Compliance**: a reminder is only *complete* when there is provable evidence — not because someone replied "ok 👍" in chat.
- **Safety**: one buggy automation must never be able to message the wrong audience, resend after a state change, or leak phone numbers into logs, events, or other services.
- **Coordination**: four services (ERP, Contact, WhatsApp, Reminder) must cooperate without any of them reading each other's databases.

The Reminder App is the service that owns *reminder meaning*: policies, evaluation, scheduling, per-recipient delivery lifecycle, acknowledgement, and escalation — with all of those constraints enforced in code.

---

## 2. The journey (what the 2+ months actually look like)

The project progressed through three deliberate phases, each visible in git history.

### Phase 1 — Prove it can work: the autonomous reminder agent *(19 June – 6 July)*

I started by shipping a working system, not slides. **AR Reminder Agent v1.0** (~17,000 lines of Python + TypeScript, 527 passing tests):

- **Natural language → deterministic automation.** Users type *"remind me about tenders due in 7 days via WhatsApp every 30 minutes"*. A deterministic regex intent-planner extracts condition, cadence, and channels; a skill compiler turns NL conditions into Python expressions executed by an AST-walking safe evaluator — **no `eval`, no LLM at runtime**. The LLM is used once, at write-time; every evaluation afterwards costs zero tokens and is fully reproducible.
- **Skill → Monitor → Engine → Dispatcher pipeline.** A 2-minute heartbeat engine evaluates only self-gating monitors that are due; dispatch decisions go through an **outbox pattern** so a notification is never lost between "decided" and "delivered".
- **Real delivery.** WhatsApp via the Meta Cloud API, with real sends on record (13 messages delivered from the local outbox on 6 July 2026), wrapped in circuit breakers, rate limiting, and outbox idempotency. Email and portal-push channel handlers exist as well; only WhatsApp is proven end-to-end.
- **An agent layer** (Node.js, NVIDIA Nemotron) with a deterministic operation router classifying user messages into 14 operation types in under a millisecond — no LLM in the hot path.
- A Next.js conversation UI (~3,900 lines) and 17 Mermaid architecture diagrams.

This phase proved the product idea end-to-end: natural language in, governed deterministic reminders out, real WhatsApp messages delivered.

### Phase 2 — Prove it can be *trusted*: the governed architecture *(6 – 16 July)*

The prototype worked, but it was a single app with a SQLite file — it could never pass an enterprise security review: no tenant isolation, no audit trail, no ownership boundaries, free-text acknowledgement, delivery state that could silently overwrite siblings. Rather than patch it, I did the harder thing: **wrote the target architecture first**.

- **112 Architecture Decision Records** (~12,800 words) — each stating context, decision, and consequences. The load-bearing ones: each App exclusively owns its data with no cross-App joins (ADR 0004); Temporal is the sole durable executor — one workflow per recipient occurrence (0002, 0027); reminders evaluate from immutable, content-addressed evidence bundles (0087); evaluation is separated from reconciliation (0089); reschedule/cancel is legal only *before* the Effect Boundary (0092); acknowledgement requires an explicit action with a single-use nonce and verified sender identity — **free text never satisfies a completion criterion** (0095, 0096); escalations are new linked occurrences, never mutations of the original (0094).
- **~43,000 words of architecture documents** in total: the Governed Workspace Target Architecture, Domain Model & Lifecycles, App Platform Contracts, an implementation roadmap, a gap analysis, plus validation/beta-readiness/performance frameworks defining 19+ numbered system-validation scenarios with explicit evidence rules (a test only counts as passed when bound to an immutable release candidate).

This is the phase I'd point any senior engineer at: the discipline to stop coding and write down *why*, so the next ten services on the platform inherit the same rules.

### Phase 3 — Build it properly: the reminder-app microservice *(16 – 17 July, milestones M0–M5)*

Then I rebuilt the reminder domain as **one independently deployable microservice**, production-shaped from the first commit — migrations, idempotency, audit, observability and governance were day-one requirements, not "later hardening". Delivered in six milestone commits (M0–M5), each with its own exit gate:

| Milestone | What landed |
|---|---|
| **M0** | Repository bootstrap, **frozen versioned contracts**, RFC 8785 canonicalization + SHA-256 content addressing, green CI from a fresh clone |
| **M1** | FastAPI app skeleton, signed **App Manifest** (resource types, capabilities, events, governance control), atomic **Audit/Event Outbox**, **Invocation Token** (JWT) validation |
| **M2** | The heart: **pure deterministic `evaluate()`** producing content-addressed Desired Reminder Plans with pinned golden digests |
| **M3** | **Idempotent `reconcile()`**, Reminder + Recipient Obligation persistence (SQLAlchemy 2 async), atomic Lifecycle Events, Alembic migrations |
| **M4** | **Schedule Materialization** (IANA timezones, DST gap/overlap, business calendars) + **Recipient Occurrence state machine** with the Effect Boundary fence |
| **M5** | Audience-drift measurement, completion criteria, **single-use acknowledgement nonce ledger**, **escalation as linked occurrence** |

### Phase 4 — Make it fire: Temporal orchestration, end-to-end *(December – January, milestone M6)*

Five months later I came back and built the executing system. **A reminder now fires for real**: `temporal server start-dev`, one command to run the worker and API, and the demo console shows an occurrence wait for its fire instant, revalidate against live ERP data, render through the WhatsApp seam, cross the Effect Boundary, get delivered, and complete on a business acknowledgement — recorded in [video/reminder-app-demo.mp4](video/reminder-app-demo.mp4).

- **One Temporal workflow per Recipient Occurrence** (ADR 0027): the workflow is orchestration only — every effect lives in a retry-safe activity; every signal wakes it instantly (a condition raced against a real timer, not a polled sleep).
- **The Effect Boundary in production code** (ADR 0092): `begin_delivery` freezes the rendered-intent digest under a stable invocation id derived from the occurrence; a crash after the boundary replays the *same* send and the WhatsApp Effect Receipt proves exactly-once. A test proves the workflow history never carries message content or recipient identity — only opaque references and digests.
- **The Orchestration Adapter** (ADR 0090): reconcile never calls Temporal. Lifecycle Events go to the outbox; an adapter consumes them through a deduplicating Consumer Inbox and idempotently starts, reschedules, or cancels workflows; the Delivery Correlation Adapter signals provider outcomes back (ADR 0100).
- **Chaos tests on the real test server** — 18 of them: a lost send response resolved from the Effect Receipt (ADR 0049), provider rejection, cancel-before-fire vs. cancel-after-boundary (cannot unsend), reschedule fences, stale signals, a suppressed subject, escalation after the 48-hour window, shared-manager escalation races, and a **100-recipient fan-out where every recipient gets exactly one message**.
- **Token-guarded HTTP capability routes**: register policy release, reconcile, read occurrence, acknowledge — each rejecting wrong-audience, expired, and wrong-capability tokens before any work happens.
- The debugging alone was education: the suite caught five real bugs unit tests never would — terminal outcomes that were never persisted, a signal-wait that could idle for an hour, a concurrent-escalation insert race, and a test database whose single shared connection made one activity's commit race another's statement under load.

---

## 3. What the Reminder App is

One microservice in a four-App platform. It never imports ERP/Contact/WhatsApp internals, never opens their databases, and never sees a raw phone number or email — only opaque `ResourceReference`/`PersonReference` identifiers and SHA-256 digests. Everything immutable is content-addressed with **RFC 8785 (JSON Canonicalization Scheme)**, so identical logical content always produces identical bytes and digests — the foundation for reproducible plans and tamper-evident audit.

```
ERP App ─┐                                                    ┌─> WhatsApp App (delivery)
Contact ─┼─> [frozen versioned contracts] ─> REMINDER APP ────┼─> Event Backbone (outbox)
Gateway ─┘         (contracts defined,                      └─> Evidence Store
                    real services tomorrow)

REMINDER APP internals:
  Policy ──> evaluate()  [PURE, deterministic] ──> DesiredReminderPlan (digest-pinned)
                 │
                 ▼
           reconcile() [idempotent by Reminder Key] ──> Reminder + RecipientObligation rows
                 │                                        + Lifecycle Events (atomic outbox)
                 ▼
           materialize() [PURE] ──> UTC fire instant + full provenance
                 │                   (tz db version, DST decision, calendar version)
                 ▼
           Occurrence FSM ──> planned → scheduled → revalidating → ready
                 │                              │
                 │                    EFFECT BOUNDARY (point of no return)
                 ▼                              ▼
           cancel/suppress/reschedule    effect_releasing → delivery → evidence
                 (pre-boundary only)           │
                                               ▼
                          completion criterion met? ── satisfied
                          unmet? ──> escalation: a NEW linked occurrence
```

### The pieces I built, and the decision behind each

**Frozen versioned contracts (`contracts/v1/`, 11 modules).** The public surface of the App — identifiers, policy, evidence, plan, reconcile, occurrence, audience, completion, acknowledgement, escalation — as immutable Pydantic 2 models. Published versions are never edited; a change means a `/v2`. This is what lets the platform teams build against a fixed surface and drop in real ERP/Contact/WhatsApp services later with zero rewrite of this App.

**Pure deterministic `evaluate()`.** Given an immutable policy version and an immutable evidence bundle, it produces a Desired Reminder Plan whose SHA-256 digest is stable byte-for-byte. It performs no I/O, reads no clock, and queries no other App — and there is a test that *proves* it by patching `open` and `socket.socket` to explode if the evaluator touches them. Subject ordering, whitespace, and key order can't change the digest. Suppressions, missing anchors, invalid dates, and empty audiences all produce *typed deficiencies*, not exceptions — evidence-bearing, not silent.

**Idempotent `reconcile()`.** Converges database state to match the desired plan, keyed by a stable Reminder Key. Run it once or fifty times: identical outcome, no duplicate rows, no duplicate events. A subject that disappears from the plan gets its reminder *cancelled*, not deleted. Audience changes add/remove per-person obligations without ever overwriting a sibling — one recipient's failure can never corrupt another's state. Every state change and its Lifecycle Event commit in **one transaction** via the outbox (with a test that forces a rollback and proves both the row *and* the event vanish together).

**Schedule Materialization.** "T-7 days at 09:00 Asia/Kolkata" becomes a UTC instant plus a full provenance record: which rule version, which source-data version, which tz database version, what the DST decision was (`gap_forward_skip` / `overlap_first`), which calendar version shifted the date. Spring-forward gaps are forward-skipped; fall-back overlaps take the earlier instant; business calendars move non-working days. No wall clock, no hardcoded holidays — deterministic and auditable forever.

**The Recipient Occurrence state machine and the Effect Boundary.** Fifteen states and a legal-transition table. The `ready → effect_releasing` transition is the **point of no return** — the moment a message is being released to a provider. It is idempotent *only* for the same rendered-intent digest + invocation id (a crash-and-retry replays safely); any other replay raises `EffectBoundaryConflict`. Reschedule, suppress, and cancel are enforced pre-boundary only — you cannot unsend. This one fence kills an entire class of "the system texted our client twice / after cancellation" production incidents.

**Explicit acknowledgement with a single-use nonce ledger.** A reminder completes only through a structured action (provider-native button / signed reply) bound to the exact occurrence, action digest, expiry, and a single-use nonce, plus a Contact-verified identity proof. The consume path is atomic and fails closed: unknown nonce, replay, expiry, wrong sender, unauthorized delegate, and action mismatch are six distinct typed rejections — each with a test. Free text is *explicitly* modeled as a non-authoritative proposal that can never satisfy a completion criterion. When a business rule says "compliance acknowledged it", that claim is cryptographically defensible.

**Escalation as a linked occurrence.** A missed deadline creates a *new* occurrence (own identity, own target, own lifecycle) linked back via `escalated_from`; the source occurrence is only ever marked `escalation_evaluated` — its delivery evidence stays immutable history. A satisfied occurrence can never be escalated, and neither can one twice.

**Platform seams.** A signed **App Manifest** declaring the App's resource types, capabilities (with effect classes and schema refs), and published events; **Invocation Token** validation enforcing audience and expiry even when signature verification is off in dev; structured JSON logging that redacts tokens, secrets, phones, and emails by field name; Prometheus `/metrics`, health and readiness endpoints; nine-table private schema behind Alembic migrations verified to apply cleanly with zero drift from the models. The execution layer — the Recipient Occurrence workflow, its activities, both event adapters, and the token-guarded capability routes — is described in Phase 4 above.

---

## 4. How I verified it (the part most portfolios skip)

- **130 tests** in the microservice — and the engine suite still runs in seconds; `ruff` + `mypy` clean across all 72 source files; CI (GitHub Actions, Python 3.11) runs all three on every push and PR. The Alembic migrations apply cleanly and produce a schema identical to the ORM models (zero drift).
- **An 18-test chaos suite against the real Temporal test server** — not mocks: lost send responses resolved from Effect Receipts, boundary-crossing cancels that cannot unsend, conflicting boundary replays, stale reschedules ignored, suppression on live revalidation, escalation after the 48-hour window, shared-manager escalation races, provider-evidence ordering, and a 100-recipient fan-out with exactly-once delivery.
- **9 contract tests on the fakes themselves** — a stand-in that drifted from its contract would prove nothing, so the fakes' own promises (exact-replay returns the original receipt; a lost response leaves a committed receipt to reconcile) are pinned by tests.
- **Pinned golden digests** (`test_evaluator.py`): real tender and purchase-order policy scenarios whose plan digests are committed to the repo — any unintended evaluator change breaks the build, and intentional changes must bump `EVALUATOR_RELEASE` in the same commit.
- **An I/O-free guard test**: the evaluator runs with `open()` and sockets replaced by assertion bombs.
- **Rejection-path testing as a first-class habit**: DST gap *and* overlap, nonce replay/expiry/wrong-sender/unauthorized-delegate, outbox rollback atomicity, multi-recipient sibling isolation, token wrong-audience/expiry/wrong-capability. The unhappy paths are the product.
- **A recorded live run** ([video/reminder-app-demo.mp4](video/reminder-app-demo.mp4)): a real browser driving the demo console through the complete cycle on a real Temporal server.
- The earlier prototype carries **527 passing tests** (529 collected, 2 skipped) across unit, e2e, reliability, and performance suites.

And just as important — what I *document as not working yet*. Delivery and source data flow through **in-process contract fakes**: the real Gateway/ERP/Contact/WhatsApp Apps don't exist, so nothing real is ever sent (the seams are ports; `worker.run` accepts real implementations unchanged). Inbox `work_pending` reclaim is the next relay tick rather than a dedicated worker, and M7 (governance tombstone/purge) is pending. The honesty gate moved from "nothing fires" to "nothing fires *at a real provider*" — stated in `AGENTS.md` so nobody assumes otherwise.

---

## 5. Tech stack

Python 3.11 · FastAPI · Pydantic 2 · SQLAlchemy 2 (async) · PostgreSQL + asyncpg · Alembic · Temporal (designed in, landing M6) · Prometheus · PyJWT · RFC 8785 JCS (`jcs`) · pytest / pytest-asyncio · ruff + mypy · GitHub Actions · Docker Compose · Next.js/TypeScript (agent UI) · Node.js agent runtime · Meta WhatsApp Cloud API.

---

## 6. By the numbers

| Artifact | Size |
|---|---|
| Prototype (working v1.0, June–July) | ~17,000 LOC (Python + TS), 527 passing tests, real WhatsApp delivery |
| Architecture foundation | 112 ADRs + 5 architecture documents ≈ 43,000 words, 17 diagrams |
| reminder-app microservice (M0–M6) | ~8,100 LOC, 14 frozen contract modules, 9 tables, 3 migrations, 130 tests |
| Verification | ruff + mypy + pytest green locally in both repos; 18-test Temporal chaos suite; CI configured on 3.11 |
| Live demo | `temporal server start-dev` + one command; recorded at `video/reminder-app-demo.mp4` |
| Git history | Jun 19 – Jul 17 2026 (phases 1–3), Dec 31 2026 – Jan 1 2027 (M6): milestone-tagged commits (`M0:` … `M6:`), each with a written exit gate |

---

## 7. What this demonstrates

- **System design under regulation-shaped constraints**: ownership boundaries, content addressing, event sourcing via outbox, idempotent convergence, and a distributed-systems "point of no return" fence — each traceable to a written ADR and each *enforced in running code*, not just diagrams.
- **Durable execution**: one Temporal workflow per occurrence, retry-safe activities, exactly-once delivery under a stable invocation id, at-least-once event consumption with a deduplicating inbox — with the chaos tests to prove the failure modes, not just the happy path.
- **Correctness as a habit**: pure functions where purity is possible, typed deficiencies over exceptions, idempotency by construction, and tests that try to break the fence, not just walk the happy path.
- **Production maturity early**: migrations, atomic audit events, token auth, redacted structured logs, health/metrics endpoints, and CI from commit one — with an honest public roadmap for what isn't built yet.
- **Range**: from LLM-integrated agent tooling and a Next.js UI, to formal architecture authorship, to rigorous backend domain engineering and distributed-systems debugging.

**Repos:** `Reminder-Agent` (prototype + architecture pack) · `reminder-app` (the microservice — this repository).

**Run it:** `pip install -e ".[dev]" && pytest` — 125 green tests, no services required. To see it fire for real: `temporal server start-dev` then `python -m apps.reminder.demo.server`, and open http://127.0.0.1:8100/demo — or just watch [video/reminder-app-demo.mp4](video/reminder-app-demo.mp4). The verification loop is `ruff check . && mypy contracts apps && pytest`, exactly what CI runs.
