"""Live end-to-end run against a real Temporal dev server.

Seeds the ERP seam so revalidation passes, then runs the production-shaped worker:
temporal orchestration, adapters, and the real activity chain. Delivery goes to the
in-process fake. (This script was superseded by demo/server.py, which adds the HTTP
app and console; it is kept as the minimal worker-only example.)
"""

import asyncio
import warnings

warnings.filterwarnings("ignore")

from apps.reminder.app import worker  # noqa: E402
from apps.reminder.test_support import FakeErp, FakeWhatsApp  # noqa: E402
from contracts.v1.delivery import RevalidatedSubject  # noqa: E402
from contracts.v1.identifiers import ResourceReference  # noqa: E402


async def main() -> None:
    delivery, source = FakeWhatsApp(), FakeErp()
    source.put(
        RevalidatedSubject(
            subject=ResourceReference(
                installation_id="erp", resource_type="erp.tender/v1", resource_id="Tender-101"
            ),
            source_version=7,
            fields={"dueDate": "2026-09-15", "status": "ACTIVE"},
        )
    )
    await worker.run(source=source, delivery=delivery)


if __name__ == "__main__":
    asyncio.run(main())
