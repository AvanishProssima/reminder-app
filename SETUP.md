# Reminder App Setup Guide

This guide sets up the repository for study, development, testing, database migrations, and
local API inspection. Commands are shown for both POSIX shells and PowerShell where syntax
differs.

## 1. Prerequisites

Required:

- Python 3.11.
- Git.
- Internet access during the first dependency install.

Recommended for database-backed development:

- PostgreSQL 16, installed locally or run in Docker.
- Docker only if you prefer a disposable PostgreSQL container.

Temporal does not need to be installed separately for tests. The Temporal Python SDK starts
a local test server for orchestration and certification tests. The first run may download its
test-server binary and therefore needs network access.

Verify Python:

```bash
python --version
```

Use Python 3.11 even if a newer Python is installed. CI runs 3.11, and newer unsupported
versions may produce third-party compatibility warnings.

## 2. Clone And Enter The Repository

```bash
git clone <repository-url> reminder-app
cd reminder-app
```

If the repository is already present, run all remaining commands from its root directory,
the directory containing `pyproject.toml`.

## 3. Create A Virtual Environment

Linux or macOS:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
```

PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation for the current process:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## 4. Install Dependencies

```bash
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

The editable install includes runtime dependencies plus pytest, Ruff, mypy, and SQLite test
support.

Confirm the package imports:

```bash
python -c "from apps.reminder.app.main import app; print(app.title)"
```

Expected output:

```text
Reminder App
```

## 5. Run The Verification Suite

Run the same checks as CI:

```bash
python -m ruff check .
python -m mypy contracts apps
python -m pytest
```

The suite uses isolated SQLite databases. It does not require PostgreSQL or neighboring-App
services. Temporal tests start a local test server automatically.

Useful focused commands:

```bash
python -m pytest contracts/tests
python -m pytest apps/reminder/tests/test_evaluator.py
python -m pytest apps/reminder/tests/test_automation_intake.py
python -m pytest apps/reminder/tests/test_orchestration_workflow.py
python -m pytest apps/reminder/tests/test_m8_certification.py
```

The certification suite intentionally fails if the Temporal test server cannot start.

## 6. Configure Environment Variables

Settings use the `REMINDER_` prefix and are read from environment variables or a local `.env`
file. Do not commit secrets or production credentials.

Minimal development `.env` example:

```dotenv
REMINDER_ENVIRONMENT=dev
REMINDER_LOG_LEVEL=INFO
REMINDER_DATABASE_URL=postgresql+asyncpg://reminder:reminder@localhost:5432/reminder
REMINDER_TOKEN_VERIFY_SIGNATURE=false
REMINDER_TOKEN_SIGNING_KEY=dev-insecure-key-rotate-before-production
REMINDER_TOKEN_ISSUER=gateway
```

Available neighboring-App URLs:

```dotenv
REMINDER_ERP_BASE_URL=https://erp.example.internal
REMINDER_CONTACT_BASE_URL=https://contact.example.internal
REMINDER_WHATSAPP_BASE_URL=https://whatsapp.example.internal
REMINDER_EVIDENCE_STORE_BASE_URL=https://evidence.example.internal
REMINDER_EVENT_BACKBONE_BASE_URL=https://events.example.internal
REMINDER_GATEWAY_BASE_URL=https://gateway.example.internal
```

If all six URLs are present, `create_app()` builds and wires the production HTTP adapter
bundle. If none are present, deterministic fakes or explicitly injected adapters can be used
by tests and local composition.

Production mode fails startup unless all six URLs are configured and
`REMINDER_TOKEN_VERIFY_SIGNATURE=true`.

## 7. Start PostgreSQL

Skip this section if you only want to study the code and run tests.

With an existing PostgreSQL installation, create a database and user matching your
`REMINDER_DATABASE_URL`.

For a disposable Docker database:

```bash
docker run --name reminder-postgres \
  -e POSTGRES_USER=reminder \
  -e POSTGRES_PASSWORD=reminder \
  -e POSTGRES_DB=reminder \
  -p 5432:5432 \
  -d postgres:16
```

Check container health:

```bash
docker logs reminder-postgres
```

Stop and restart it later with:

```bash
docker stop reminder-postgres
docker start reminder-postgres
```

## 8. Apply Database Migrations

Alembic reads `REMINDER_DATABASE_URL` through application settings.

Linux or macOS:

```bash
export REMINDER_DATABASE_URL="postgresql+asyncpg://reminder:reminder@localhost:5432/reminder"
python -m alembic upgrade head
```

PowerShell:

```powershell
$env:REMINDER_DATABASE_URL = "postgresql+asyncpg://reminder:reminder@localhost:5432/reminder"
python -m alembic upgrade head
```

Inspect the migration state:

```bash
python -m alembic current
python -m alembic history
```

For a migration smoke test without PostgreSQL, use a throwaway SQLite file:

Linux or macOS:

```bash
export REMINDER_DATABASE_URL="sqlite+aiosqlite:///./reminder-migration-check.db"
python -m alembic upgrade head
rm reminder-migration-check.db
```

PowerShell:

```powershell
$env:REMINDER_DATABASE_URL = "sqlite+aiosqlite:///./reminder-migration-check.db"
python -m alembic upgrade head
Remove-Item -LiteralPath ".\reminder-migration-check.db"
```

Production schemas are migration-managed. Never use `Base.metadata.create_all()` against a
production database.

## 9. Run The FastAPI Service

Start the default application:

```bash
python -m uvicorn apps.reminder.app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open:

- `http://127.0.0.1:8000/healthz`
- `http://127.0.0.1:8000/readyz`
- `http://127.0.0.1:8000/metrics`
- `http://127.0.0.1:8000/docs`
- `http://127.0.0.1:8000/v1/manifest`

The module-level `app` is safe for health, metrics, manifest, and schema inspection. Business
handlers that access persistence require an `async_sessionmaker` passed to `create_app()`.
Deployment composition should create an engine with `make_engine()`, create a session factory
with `make_session_factory()`, and inject it into `create_app(session_factory=...)`.

This separation prevents module import from opening a database connection and lets tests
inject isolated SQLite sessions.

## 10. Invocation Tokens

Every business capability requires a bearer Invocation Token with:

- Audience `app://reminder`.
- Trusted issuer, `gateway` by default.
- Installation ID.
- Exact capability ID for the route.
- Issued-at and expiry timestamps.

Examples of capability IDs:

```text
reminder.evaluate/v1
reminder.reconcile/v1
reminder.policy.get/v1
reminder.recipient-occurrence.get/v1
reminder.acknowledge/v1
reminder.automation.invoke/v1
reminder.event.consume/v1
```

Development mode may disable signature verification, but audience, issuer, issued-at, expiry,
and capability checks remain enforced. Production must enable signature verification and use
a rotated trust key rather than the development default.

Mutating endpoints also require an `X-Invocation-ID` where defined. Reusing an invocation ID
with different content returns a conflict.

## 11. Neighboring-App Adapters

Production HTTP adapters live in `apps/reminder/app/adapters/http.py` and implement the same
contracts as deterministic fakes:

- ERP projection, authoritative read, and live revalidation.
- Contact audience resolution, channel eligibility, and identity proof.
- WhatsApp prepare, send-prepared, reconciliation, normalized events, and explicit actions.
- Evidence Store put/get.
- Event Backbone publication.
- Gateway authorization.

Transport outages return typed retryable failures. Invalid responses fail closed. For rollout,
rollback, and incident procedures, read
[`docs/M8_ADAPTER_RUNBOOK.md`](docs/M8_ADAPTER_RUNBOOK.md).

## 12. Temporal Development

Temporal workflow code lives in `apps/reminder/app/orchestration/`.

Key files:

- `workflow.py`: deterministic Recipient Occurrence workflow and activities.
- `adapter.py`: durable Work Outbox delivery to Temporal.
- `projection.py`: idempotent workflow-state projection into SQL.
- `provider.py`: injected revalidation and channel seams.
- `fanout.py`: coordinated start and start-skew measurement.

Run orchestration tests:

```bash
python -m pytest apps/reminder/tests/test_orchestration_workflow.py
python -m pytest apps/reminder/tests/test_orchestration_adapter.py
python -m pytest apps/reminder/tests/test_m8_certification.py
```

Do not place network calls, database calls, wall-clock reads, or randomness directly inside
workflow code. All nondeterministic work belongs in activities.

## 13. Common Problems

### Python version warning

Symptom: a dependency warns that its compatibility layer does not support your Python
version.

Fix: recreate `.venv` with Python 3.11 and reinstall `.[dev]`.

### Temporal test server cannot start

Check network access on the first run, endpoint security software, and temporary-directory
permissions. Then rerun only the failing Temporal suite. Certification tests do not skip this
failure.

### PostgreSQL connection refused

Confirm PostgreSQL or the Docker container is running, port 5432 is available, and
`REMINDER_DATABASE_URL` uses the `postgresql+asyncpg://` driver.

### Business API returns 503 `dependency_unavailable`

The application was started without a session factory or required adapter. Health and schema
inspection still work. Compose the app with `create_app(session_factory=...)` and inject the
required Evidence Store or Automation dependencies.

### API returns 401 or 403

Check the bearer token audience, issuer, expiry, issued-at time, installation, and exact
capability ID. Do not log or paste real tokens into issue reports.

### Evidence payload is rejected

Evidence and work payloads reject sensitive field names such as address, message, body, phone,
email, JWT, or secret. Store opaque references and digests instead.

### Alembic uses an unexpected database

`migrations/env.py` reads `REMINDER_DATABASE_URL`, not the placeholder URL in `alembic.ini`.
Print or inspect your shell environment before running migrations.

## 14. Before Submitting Changes

Run:

```bash
python -m ruff check .
python -m mypy contracts apps
python -m pytest
```

Additional rules:

- Add tests for every behavior change.
- Add an Alembic migration for every model change.
- Do not edit published `contracts/v1` fields incompatibly.
- Keep evaluator changes deterministic and update pinned golden digests only intentionally.
- Never introduce raw contact addresses, tokens, secrets, or message bodies into Reminder
  state or telemetry.

Read [`AGENTS.md`](AGENTS.md) before making code changes.
