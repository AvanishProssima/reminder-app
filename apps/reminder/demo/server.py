"""Run the complete Reminder App demo: HTTP app, Temporal worker, and both relays.

    python -m apps.reminder.demo.server

Starts the app with the demo console at ``/demo`` and runs the production-shaped
worker in the same process, sharing the in-process WhatsApp and ERP seams so the
console can show what was sent and signal running workflows. Delivery goes to the
contract fake; nothing real is ever sent.

Requires a Temporal server at ``REMINDER_TEMPORAL_ADDRESS`` (``temporal server
start-dev`` is enough).
"""

from __future__ import annotations

import asyncio
import logging
import os
import warnings

warnings.filterwarnings("ignore")

from temporalio.client import Client  # noqa: E402
from temporalio.contrib.pydantic import pydantic_data_converter  # noqa: E402
from uvicorn import Config, Server  # noqa: E402

from apps.reminder.app import demo, worker  # noqa: E402
from apps.reminder.app.main import create_app  # noqa: E402
from apps.reminder.app.settings import settings  # noqa: E402
from apps.reminder.test_support import FakeErp, FakeWhatsApp  # noqa: E402
from contracts.v1.delivery import RevalidatedSubject  # noqa: E402
from contracts.v1.identifiers import ResourceReference  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("demo")

DEMO_DB = os.environ.get("REMINDER_DEMO_DB", "demo.db")
HTTP_PORT = int(os.environ.get("REMINDER_DEMO_PORT", "8100"))


def _seed_source(source: FakeErp, subject_id: str, status: str = "ACTIVE") -> None:
    source.put(
        RevalidatedSubject(
            subject=ResourceReference(
                installation_id="erp", resource_type="erp.tender/v1", resource_id=subject_id
            ),
            source_version=7,
            fields={"dueDate": "2026-09-15", "status": status},
        )
    )


async def main() -> None:
    delivery, source = FakeWhatsApp(), FakeErp()

    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        data_converter=pydantic_data_converter,
    )
    gateway = worker.TemporalGateway(client, settings.temporal_task_queue)
    demo.bind_demo(whatsapp=delivery, temporal=gateway)
    demo.bind_client(client)

    app = create_app(settings.database_url, create_schema=True, demo=True)
    # ledger-verified acknowledgements reach the waiting workflow through the gateway
    app.state.workflow_signaler = gateway
    # Create the schema up front: the seed loop and worker poll the database as soon
    # as they start, so they cannot wait on the app's startup event to do it.
    from apps.reminder.app.database import (
        Base,
        models,  # noqa: F401 (register tables)
    )

    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    config = Config(app, host="127.0.0.1", port=HTTP_PORT, log_level="warning")
    server = Server(config)

    async def seed_demo_subject() -> None:
        """Keep the ERP seam stocked for whatever subject the console schedules."""
        while True:
            from sqlalchemy import select

            from apps.reminder.app.database.models import Occurrence

            async with app.state.sessions() as session:
                rows = (await session.execute(select(Occurrence))).scalars().all()
            for row in rows:
                _seed_source(source, row.subject_resource_id)
            await asyncio.sleep(1)

    log.info("demo console on http://127.0.0.1:%d/demo", HTTP_PORT)
    await asyncio.gather(
        server.serve(),
        worker.run(source=source, delivery=delivery),
        seed_demo_subject(),
    )


if __name__ == "__main__":
    asyncio.run(main())
