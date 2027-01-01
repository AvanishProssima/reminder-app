from __future__ import annotations

import json
import logging
import time

import jwt
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.database.models import GovernanceState
from apps.reminder.app.main import create_app
from apps.reminder.app.observability import JsonFormatter
from apps.reminder.app.sdk import AUDIENCE
from apps.reminder.app.settings import settings


def _token(capability: str) -> str:
    return jwt.encode(
        {
            "iss": settings.token_issuer,
            "aud": AUDIENCE,
            "installation_id": "install-1",
            "capability_id": capability,
            "app_release_id": "apprel_reminder_0001",
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
        },
        settings.token_signing_key,
        algorithm="HS256",
    )


def test_policy_api_requires_exact_capability_and_governance(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    client = TestClient(create_app(session_factory=sessions))
    path = "/v1/policies/tender-due-date/1"

    assert client.get(path).status_code == 401
    denied = client.get(
        path, headers={"Authorization": f"Bearer {_token('reminder.evaluate/v1')}"}
    )
    assert denied.status_code == 403
    allowed = client.get(
        path, headers={"Authorization": f"Bearer {_token('reminder.policy.get/v1')}"}
    )
    assert allowed.status_code == 200
    assert allowed.json()["policy_id"] == "tender-due-date"


async def test_policy_api_fails_closed_after_access_withdrawal(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        session.add(
            GovernanceState(
                installation_id="install-1",
                resource_type="reminder.policy/v1",
                resource_id="tender-due-date",
                access_withdrawn=True,
            )
        )
        await session.commit()
    client = TestClient(create_app(session_factory=sessions))
    response = client.get(
        "/v1/policies/tender-due-date/1",
        headers={"Authorization": f"Bearer {_token('reminder.policy.get/v1')}"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "access_withdrawn"


def test_slo_metrics_have_required_boundaries_and_separate_provider_latency() -> None:
    response = TestClient(create_app()).get("/metrics")
    text = response.text
    assert 'reminder_workflow_start_latency_seconds_bucket{eligibility_class="' in text
    assert 'le="60.0"' in text
    assert 'reminder_fanout_start_skew_seconds_bucket{cohort_class="' in text
    assert 'le="5.0"' in text and 'le="15.0"' in text
    assert "reminder_provider_acceptance_latency_seconds" in text
    assert "reminder_provider_delivery_latency_seconds" in text


def test_structured_logging_recursively_redacts_sensitive_fields() -> None:
    record = logging.LogRecord("test", logging.INFO, "", 1, "safe", (), None)
    record.context = {
        "nested": {"phone_number": "+10000000000", "email_address": "x@example.test"},
        "authorization": "Bearer secret",
    }
    payload = JsonFormatter().format(record)
    parsed = json.loads(payload)
    assert "+10000000000" not in payload
    assert "x@example.test" not in payload
    assert "Bearer secret" not in payload
    assert parsed["context"]["authorization"] == "<redacted>"
