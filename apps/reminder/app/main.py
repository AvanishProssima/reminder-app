from __future__ import annotations

from fastapi import FastAPI

from apps.reminder.app.api import router as health_router
from apps.reminder.app.observability import configure_logging
from apps.reminder.app.settings import settings


def create_app() -> FastAPI:
    configure_logging(settings.log_level)
    app = FastAPI(title="Reminder App", version="0.1.0")
    app.include_router(health_router)
    return app


app = create_app()
