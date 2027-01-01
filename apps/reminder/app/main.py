from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from apps.reminder.app.adapters import build_http_adapters
from apps.reminder.app.api import router as health_router
from apps.reminder.app.api.business import router as business_router
from apps.reminder.app.api.capabilities import router as capabilities_router
from apps.reminder.app.automation import AutomationCoordinator
from apps.reminder.app.database import make_engine, make_session_factory
from apps.reminder.app.dependencies import EvidenceAssembler, EvidenceStore
from apps.reminder.app.governance import GovernanceAccessDenied
from apps.reminder.app.observability import configure_logging
from apps.reminder.app.settings import settings


def create_app(
    database_url: str | None = None,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    evidence_store: EvidenceStore | None = None,
    automation_coordinator: object | None = None,
    create_schema: bool = False,
    demo: bool = False,
) -> FastAPI:
    """Build the Reminder App, M6 and M8 surfaces together.

    Two caller styles coexist: the M6 line passes ``database_url`` (the app owns its
    engine) and the M8 line injects a ``session_factory`` plus optional seams. Both
    names are published on ``app.state`` (``sessions`` and ``session_factory`` point
    at the same factory) so either suite's tests find what they expect. Production
    schema is migration-managed (Alembic); ``create_schema`` exists only so tests and
    the local demo can stand up a throwaway database.
    """
    settings.validate_production()
    configure_logging(settings.log_level)

    engine: AsyncEngine | None = None
    if session_factory is None:
        engine = make_engine(database_url or settings.database_url)
        session_factory = make_session_factory(engine)

    adapter_bundle = None
    endpoint_values = (
        settings.erp_base_url,
        settings.contact_base_url,
        settings.whatsapp_base_url,
        settings.evidence_store_base_url,
        settings.event_backbone_base_url,
        settings.gateway_base_url,
    )
    if all(value is not None for value in endpoint_values):
        adapter_bundle = build_http_adapters(settings)
        evidence_store = evidence_store or adapter_bundle.evidence_store
        automation_coordinator = automation_coordinator or AutomationCoordinator(
            adapter_bundle.erp,
            adapter_bundle.contact,
            EvidenceAssembler(adapter_bundle.evidence_store),
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if create_schema and engine is not None:
            from apps.reminder.app.database import (
                Base,
                models,  # noqa: F401 (register tables)
            )

            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        yield
        if adapter_bundle is not None:
            await adapter_bundle.aclose()
        if engine is not None:
            await engine.dispose()

    app = FastAPI(title="Reminder App", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.sessions = session_factory
    app.state.session_factory = session_factory  # the M8 name for the same factory
    app.state.evidence_store = evidence_store
    app.state.automation_coordinator = automation_coordinator
    app.state.adapters = adapter_bundle
    app.include_router(health_router)
    app.include_router(capabilities_router)
    app.include_router(business_router)

    @app.exception_handler(GovernanceAccessDenied)
    async def governance_denied(_request: Request, _exc: GovernanceAccessDenied) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": {"code": "access_withdrawn"}})

    if demo:
        from apps.reminder.app.demo import router as demo_router

        app.include_router(demo_router)
    return app


app = create_app()
