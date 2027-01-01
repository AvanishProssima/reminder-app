"""Live end-to-end run against a real Temporal dev server.

Seeds the ERP seam so revalidation passes, runs the production-shaped worker, and
drives one occurrence through the complete cycle: scheduled -> revalidating ->
effect_releasing -> delivery_pending -> acknowledged -> satisfied. Provider evidence
and the acknowledgement are delivered the way the platform would: through the
adapters, as events.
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
