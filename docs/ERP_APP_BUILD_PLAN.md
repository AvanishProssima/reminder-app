# ERP App + Contact App — Build Plan

> **Status:** decided blueprint, ready to build. Output of an 8-branch grilling session.
> **Scope:** stand up two new independently deployable microservices — `erp-app` and
> `contact-app` — that satisfy the frozen neighboring-App contracts in `contracts/v1/` so the
> Reminder App can run end-to-end against real data instead of fakes. The Reminder App itself
> is **not** modified; only its deployment-time `*_BASE_URL` settings change.
> **Origin:** grilling session `2026-07-22`; supersedes the Sheets-only framing in
> `docs/SHEET_ERP_INTEGRATION.md` (Sheets is now scoped to the Contact App only).
> **Normative references:** `AGENTS.md`, `contracts/v1/dependencies.py`,
> `contracts/v1/identifiers.py`, ADRs `0004`, `0029`, `0080`.

## One-line summary

`erp-app` reads the Emprise database read-only, owns a thin versioning + transition
bookkeeping store, and serves the three `/v1/projections/*` endpoints plus PO transition
events. `contact-app` is backed by Google Sheets and serves audience resolution, channel
eligibility, and identity proof. Both consume `contracts/v1/` directly so the wire shape
cannot drift from what the Reminder App calls.

## Locked decisions

| # | Branch | Decision |
|---|--------|----------|
| A | Ownership | ERP owns business records and emits `PersonReference` only. A separate Contact App resolves `person_id → channel address`. Reminder never sees a phone digit. |
| B | Data source | Hybrid: business data read live from Emprise; ERP-owned bookkeeping store holds version + transition state only (not a copy of tender/PO/LOA fields). |
| C | Versioning | Content-digest of the translated projection; 60s poller bumps `source_version` when the digest changes. |
| D | Freshness | `/v1/projections/read` serves truthfully and returns `failure.code="stale"` when `observed_at + maximum_age_seconds < now`; `/v1/projections/revalidate` performs a live Emprise re-read and compares to `expected_source_version`. |
| E | PO transition | ERP's poller detects `status → PENDING_APPROVAL` by diffing `last_seen_status`, freezes `approvalRequestedAt = updatedAt` at first detection, and publishes an `EventEnvelope` (`event_type="approval_pending"`) to the Event Backbone. |
| F | PII routing | Phone book + `subject → person_id` mapping live inside the Contact App, backed by Google Sheets. ERP and Reminder never read the Sheet. |
| G1 | Repo | Separate repositories: `erp-app` and `contact-app`. Neither imports `apps/reminder/` internals. |
| G2 | Storage | New Postgres with an `erp_app` schema for ERP bookkeeping; Contact App on Google Sheets; Emprise RDS strictly read-only to ERP. |
| H | Acceptance | Contract-conformance tests in each new repo **plus** Reminder `apps/reminder/tests/test_m8_certification.py` run against the real services. |

## Service boundary (do not cross)

- ERP serves only the three projection endpoints + PO event publication. It never holds raw
  phone/email/address, never imports Reminder internals, never writes to Emprise.
- Contact serves only `/v1/audiences/resolve`, `/v1/channels/eligibility`,
  `/v1/acknowledgements/identity-proof`. Phones live only in its Sheet + short-lived
  `address_grant_ref` values.
- The Reminder App repository stays unchanged; swap is deployment-time only.

## Contract surface each App must implement

`erp-app` (matches `apps/reminder/app/adapters/http.py:79` `HttpERPAdapter`):
- `POST /v1/projections/read` → `ERPProjectionReadResult`
- `POST /v1/projections/authoritative` → `ERPAuthoritativeProjectionReadResult`
- `POST /v1/projections/revalidate` → `ERPLiveRevalidationResult`
- Outbound: `POST /v1/events/publish` to the Event Backbone on PO transition.

`contact-app` (matches `apps/reminder/app/adapters/http.py:99` `HttpContactAdapter`):
- `POST /v1/audiences/resolve` → `ContactAudienceResult`
- `POST /v1/channels/eligibility` → `ContactChannelEligibilityResult`
- `POST /v1/acknowledgements/identity-proof` → `ContactIdentityProofResult`

Shared: every request extends `FingerprintedRequest`; `request_fingerprint` must equal
`expected_fingerprint()` or the consumer rejects it. All datetimes are timezone-aware UTC.

## Facts established from the Emprise schema (read-only inspection)

- `public.Tender` (235 rows, all with `dueDate`): `status` enum `TenderStatus` has
  `AWARDED / CANCELLED / NOT_AWARDED / RETENDERED` — matches the Tender suppression set.
- `public.LOA` (1173 rows; 33 with `warrantyEndDate`): `status` enum `LOAStatus` has `CLOSED`
  but **no `CANCELLED`** — the LOA suppression `(CLOSED, CANCELLED)` is partially inapplicable.
- `public.PurchaseOrder` (1 row, status `DELETED`): `status` enum `POStatus` has
  `PENDING_APPROVAL / APPROVED / REJECTED / DELETED` — matches the PO suppression set.
  **No `approvalRequestedAt` column exists**; `approvalHistory` is `jsonb[]` but unused
  (0 of 1 rows populated). `approvalRequestedAt` must be synthesized (Decision E).
- No integer version column anywhere; `updatedAt` (naive `timestamp without time zone`) is the
  only change signal and is app-managed/nullable.
- `wal_level = replica` (not `logical`) — no CDC via logical replication; **polling is the v1
  change signal.** Dataset is small enough that 60s polling is trivial.
- Audience references are inconsistent: `LOA.pocId → pocs.id`, `PurchaseOrder.approverId` and
  `createdById → User.id`, `Tender.poc` is freeform text. `pocs` has `name` only — no phone.
- PII present in Emprise: `Vendor.mobile/email`, `auth.users.phone`, `public.User.email`.
  ERP must strip all of it before returning projections.

## Build plan — each phase independently testable

### Phase 0 — Shared foundation
- Make `contracts/v1/` consumable by both new repos (git submodule of `reminder-app`, or an
  editable install). Add a digest-golden test that fails if the frozen contract changes.
- Document the **ERP↔Contact `person_id` contract**: the id space ERP emits (`pocs.id`,
  `User.id`, normalized freeform `poc`) must be the key Contact's Sheet rows are indexed by.

### Phase 1 — ERP skeleton + contract conformance
- Repo scaffold: Python 3.11, FastAPI, Pydantic 2, SQLAlchemy 2 async, asyncpg, httpx.
- Implement the three projection endpoints returning hardcoded fixtures; validate
  `FingerprintedRequest.fingerprint_is_valid()`.
- Contract-conformance tests: every request/result round-trips through
  `contracts/v1/dependencies.py` models and every `DependencyFailureCode` path is exercised.

### Phase 2 — ERP reads Emprise (live projections)
- Read-only Emprise connection (dedicated role with `SELECT` only on `public`/`auth`).
- Map Tender/PO/LOA rows → projection `fields`: the policy `anchor_field`
  (`dueDate`, `warrantyEndDate`, synthesized `approvalRequestedAt`), the suppression `status`,
  and the audience `person_id`s.
- Normalize every naive timestamp to aware UTC at the read boundary.
- Emit `PersonReference`s from the normalized audience fields; strip all PII.

### Phase 3 — ERP bookkeeping (versioning + shadow)
- Provision the `erp_app` schema in the new Postgres. Shadow table columns:
  `(resource_type, resource_id, source_version, content_digest, last_seen_status,
  approval_requested_at, observed_at)`.
- 60s background poller: recompute each resource's translated-projection digest; on change,
  bump `source_version`, update `observed_at`, and persist `last_seen_status`.
- `/v1/projections/read` returns version + `observed_at` from the shadow and applies the
  stale check; `/v1/projections/revalidate` re-reads Emprise live and compares the digest.

### Phase 4 — PO transition detection + events
- Poller diffs `last_seen_status`; on transition to `PENDING_APPROVAL`, freeze
  `approvalRequestedAt = updatedAt` (UTC) immutably in the shadow.
- Publish `EventEnvelope` to the Event Backbone: `event_type="approval_pending"`,
  `aggregate` = the PO `ResourceReference`, `aggregate_version` = `source_version` at
  transition, plus `occurred_at`, `published_at`, `payload_evidence_digest`.
- Resolve the version-gap: a non-transition edit bumps `source_version` without an event, so
  Reminder's intake marks the next event `"gapped"`; ensure `recover_gap` is driven (or seed
  events to keep the sequence contiguous).
- Insert a synthetic `PENDING_APPROVAL` PO for testing (the live PO table is effectively empty).

### Phase 5 — Contact App on Google Sheets
- Repo scaffold: FastAPI + Google Sheets API (service-account credentials).
- Sheet schema: `person_id → phone` and `subject (resource_type, resource_id) → [person_id]`.
- In-memory cache polling the Sheet ~every 60s (never hit Sheets per request).
- Implement the three Contact endpoints; `/v1/acknowledgements/identity-proof` may stub for v1.
- Contract-conformance tests; phones never leave the Contact boundary except as an
  `address_grant_ref`.

### Phase 6 — End-to-end certification
- Set `REMINDER_ERP_BASE_URL` and `REMINDER_CONTACT_BASE_URL` to the real services.
- Run `apps/reminder/tests/test_m8_certification.py` — Tender + PO vertical slices.
- Iterate to green. When this passes, the integration is complete.

## Cross-cutting concerns

- **Auth:** production requires Invocation Token verification on every endpoint (audience,
  issuer, expiry, capability); relax to a shared dev secret for local certification.
- **Observability:** logs, traces, and metrics carry digests/classifications only — never raw
  PII, message bodies, or tokens.
- **Settings per App:** Emprise DSN (read-only role), `erp_app` Postgres DSN, Event Backbone
  URL, Sheets credentials, HTTP timeouts.

## Risks to track

- PO table is nearly empty (1 row, `DELETED`) — synthetic `PENDING_APPROVAL` test data required.
- Version-gap on PO events needs a `recover_gap` driver, or events must be seeded contiguously.
- `Tender.poc` is freeform text — audience normalization may be lossy; may require manual curation.
- LOA has no `CANCELLED` status — LOA suppression only ever matches `CLOSED`.
- `approvalHistory` is unused — never depend on it as the source of `approvalRequestedAt`.

## Non-goals (explicit)

- Do **not** modify the Reminder App code or its migrations.
- Do **not** write to the Emprise database; ERP is read-only against it.
- Do **not** store tender/PO/LOA operational fields in the ERP bookkeeping store — only
  version + transition metadata.
- Do **not** change `contracts/v1/`. New needs are a `/v2` concern.
- Do **not** fold Contact responsibilities into ERP (Decision A).

## Pointers for resuming

- `AGENTS.md` — service boundary, invariants, ownership rules.
- `docs/PLAN.md` — Reminder App milestone roadmap.
- `docs/SHEET_ERP_INTEGRATION.md` — prior Sheets-as-ERP framing (Sheets now scoped to Contact).
- `contracts/v1/dependencies.py` — every request/result shape ERP and Contact must satisfy.
- `contracts/v1/identifiers.py` — `ResourceReference`, `PersonReference` (`contact.person/v1`).
- `apps/reminder/app/adapters/http.py:79` — `HttpERPAdapter` (the ERP seam).
- `apps/reminder/app/adapters/http.py:99` — `HttpContactAdapter` (the Contact seam).
- `apps/reminder/app/automation.py:112` — `invoke_event` (PO event-driven flow + revalidation).
- `apps/reminder/app/event_intake.py` — version-contiguous Event intake and gap recovery.
- `apps/reminder/app/catalog.py` — real policy `anchor_field` and suppression status values.
- `apps/reminder/tests/test_m8_certification.py` — the acceptance test.
