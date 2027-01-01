"""Record the live demo: a browser drives the console through a complete cycle.

    python -m apps.reminder.demo.record

Seeds a reminder that fires seconds later, records the demo console while the
workflow waits, releases, delivers, and completes, then saves the video. The browser
clicks the same buttons a person would; nothing is scripted through the back door.

Needs Playwright installed separately (it is deliberately not a project dependency):
pip install playwright && playwright install chromium
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import warnings

warnings.filterwarnings("ignore")

from playwright.sync_api import sync_playwright  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from apps.reminder.tests.scenarios import JAVED, apply_plan, tender, tender_release  # noqa: E402

DEMO = "http://127.0.0.1:8100/demo"
STATE = "http://127.0.0.1:8100/demo/state"
OUT_DIR = "video"
LEAD_SECONDS = 35


def seed() -> str:
    async def _seed() -> str:
        engine = create_async_engine(
            "sqlite+aiosqlite:///./demo.db", connect_args={"check_same_thread": False}
        )
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            applied = await apply_plan(
                session, tender_release(), [tender("Tender-101", audience=(JAVED,))]
            )
            occurrence = applied.occurrences[0]
            occurrence.fire_at_utc = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
                seconds=LEAD_SECONDS
            )
            await session.commit()
            occurrence_id = occurrence.id
        await engine.dispose()
        return occurrence_id

    return asyncio.run(_seed())


def wait_for_state(page, want: str, timeout_s: float = 90) -> None:
    script = (
        "want => fetch('" + STATE + "').then(r => r.json())"
        ".then(s => s.occurrences.some(o => o.state === want))"
    )
    page.wait_for_function(script, arg=want, timeout=timeout_s * 1000)


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    occurrence_id = seed()
    print("seeded", occurrence_id, "fires in", LEAD_SECONDS, "s")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport={"width": 1600, "height": 900},
            record_video_dir=OUT_DIR,
            record_video_size={"width": 1600, "height": 900},
        )
        page = context.new_page()
        page.goto(DEMO)
        page.wait_for_timeout(2500)  # console shows the occurrence waiting to fire

        print("waiting for the fire instant...")
        wait_for_state(page, "delivery_pending")
        page.wait_for_timeout(1500)  # watch the message land on the phone panel
        page.screenshot(path=f"{OUT_DIR}/01-message-sent.png")

        page.get_by_role("button", name="provider: delivered").first.click()
        wait_for_state(page, "delivered")
        page.wait_for_timeout(900)
        page.get_by_role("button", name="provider: read").first.click()
        wait_for_state(page, "read")
        page.wait_for_timeout(900)
        page.screenshot(path=f"{OUT_DIR}/02-evidence-not-enough.png")

        page.get_by_role("button", name="acknowledge").first.click()
        wait_for_state(page, "satisfied")
        page.wait_for_timeout(1800)
        page.screenshot(path=f"{OUT_DIR}/03-satisfied.png")

        video_path = page.video.path()  # type: ignore[union-attr]
        context.close()
        browser.close()
        print("video saved:", video_path)
        print(json.dumps({"video": video_path, "occurrence_id": occurrence_id}))


if __name__ == "__main__":
    main()
