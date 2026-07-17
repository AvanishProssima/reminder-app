from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.adapters import build_http_adapters
from apps.reminder.app.api import router as health_router
from apps.reminder.app.api.business import router as business_router
from apps.reminder.app.automation import AutomationCoordinator
from apps.reminder.app.dependencies import EvidenceAssembler, EvidenceStore
from apps.reminder.app.governance import GovernanceAccessDenied
from apps.reminder.app.observability import configure_logging
from apps.reminder.app.settings import settings


def create_app(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    evidence_store: EvidenceStore | None = None,
    automation_coordinator: object | None = None,
) -> FastAPI:
    settings.validate_production()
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
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        if adapter_bundle is not None:
            await adapter_bundle.aclose()

    configure_logging(settings.log_level)
    app = FastAPI(title="Reminder App", version="0.1.0", lifespan=lifespan)
    app.state.session_factory = session_factory
    app.state.evidence_store = evidence_store
    app.state.automation_coordinator = automation_coordinator
    app.state.adapters = adapter_bundle
    app.include_router(health_router)
    app.include_router(business_router)

    @app.exception_handler(GovernanceAccessDenied)
    async def governance_denied(_request: Request, _exc: GovernanceAccessDenied) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": {"code": "access_withdrawn"}})

    return app


app = create_app()
