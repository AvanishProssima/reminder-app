from __future__ import annotations

from fastapi import FastAPI

from apps.reminder.app.api import router as health_router
from apps.reminder.app.api.capabilities import router as capabilities_router
from apps.reminder.app.database import make_engine, make_session_factory
from apps.reminder.app.observability import configure_logging
from apps.reminder.app.settings import settings


def create_app(
    database_url: str | None = None, *, create_schema: bool = False, demo: bool = False
) -> FastAPI:
    """Build the Reminder App. ``database_url`` defaults to the deployment setting.

    Production schema is migration-managed (Alembic); ``create_schema`` exists only so
    tests and the local demo can stand up a throwaway database without a migration run.
    """
    configure_logging(settings.log_level)
    app = FastAPI(title="Reminder App", version="0.1.0")
    url = database_url or settings.database_url
    engine = make_engine(url)
    app.state.engine = engine
    app.state.sessions = make_session_factory(engine)

    @app.on_event("startup")
    async def _prepare_schema() -> None:
        if create_schema:
            from apps.reminder.app.database import (
                Base,
                models,  # noqa: F401 (register tables)
            )

            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

    @app.on_event("shutdown")
    async def _dispose_engine() -> None:
        await engine.dispose()

    app.include_router(health_router)
    app.include_router(capabilities_router)
    if demo:
        from apps.reminder.app.demo import router as demo_router

        app.include_router(demo_router)
    return app


app = create_app()
