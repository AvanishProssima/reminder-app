"""The HTTP surface the App Manifest declares, guarded by the Invocation Token.

Only ``/healthz``, ``/readyz``, and ``/metrics`` are open. Every capability route
requires a Gateway-issued token bound to this App's audience; a wrong-audience or
expired token is refused before any work is done.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import jwt
import pytest
from fastapi.testclient import TestClient

from apps.reminder.app.sdk import AUDIENCE
from apps.reminder.app.settings import settings
from apps.reminder.tests.scenarios import JAVED, tender_release

SECRET = settings.token_signing_key


def _token(capability: str = "reminder.reconcile/v1", **over) -> str:
    claims: dict[str, object] = {
        "iss": "gateway",
        "aud": AUDIENCE,
        "installation_id": "install_01J",
        "capability_id": capability,
        "app_release_id": "apprel_reminder_0001",
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
    }
    claims.update(over)
    return jwt.encode(claims, SECRET, algorithm="HS256")


@pytest.fixture
def client(tmp_path) -> Iterator[TestClient]:
    from apps.reminder.app.main import create_app

    database_url = f"sqlite+aiosqlite:///{tmp_path / 'api.db'}"
    app = create_app(database_url=database_url, create_schema=True)
    with TestClient(app) as client:
        yield client


def _auth(**over) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(**over)}"}


def _register(client: TestClient, release=None) -> None:
    response = client.post(
        "/v1/policies",
        json=(release or tender_release()).model_dump(mode="json"),
        headers=_auth(capability="reminder.policy.register/v1"),
    )
    assert response.status_code == 201, response.text


def _subject(**over):
    from apps.reminder.tests.scenarios import tender

    return tender("tender_A", **over)


def _bundle(subjects):
    from apps.reminder.tests.scenarios import evidence_for

    return evidence_for(tender_release(), subjects)


# -- authentication ----------------------------------------------------------------


def test_health_is_open_and_business_routes_are_not(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200

    response = client.post("/v1/reconcile", json={})
    assert response.status_code == 401


def test_a_wrong_audience_token_is_refused(client: TestClient) -> None:
    _register(client)
    response = client.post(
        "/v1/reconcile", json={}, headers=_auth(aud="app://other")
    )
    assert response.status_code == 401


def test_an_expired_token_is_refused(client: TestClient) -> None:
    response = client.post(
        "/v1/reconcile", json={}, headers=_auth(exp=int(time.time()) - 10)
    )
    assert response.status_code == 401


def test_a_token_for_another_capability_is_refused(client: TestClient) -> None:
    """A token is capability-bound: it cannot be used to call a different capability."""
    _register(client)
    response = client.post(
        "/v1/reconcile", json={}, headers=_auth(capability="reminder.evaluate/v1")
    )
    assert response.status_code == 403


# -- policy releases ------------------------------------------------------------------


def test_a_policy_release_can_be_registered_then_read(client: TestClient) -> None:
    release = tender_release()
    _register(client, release)

    response = client.get(
        "/v1/policies/tender-due-date/1",
        headers=_auth(capability="reminder.policy.get/v1"),
    )
    assert response.status_code == 200
    assert response.json()["policy"]["policy_id"] == "tender-due-date"


def test_registering_the_same_release_again_is_idempotent(client: TestClient) -> None:
    _register(client)
    response = client.post(
        "/v1/policies",
        json=tender_release().model_dump(mode="json"),
        headers=_auth(capability="reminder.policy.register/v1"),
    )
    assert response.status_code == 200


def test_the_same_version_with_different_content_is_rejected(client: TestClient) -> None:
    _register(client)
    changed = tender_release().model_copy(deep=True)
    changed.template.version = 99
    response = client.post(
        "/v1/policies", json=changed.model_dump(mode="json"),
        headers=_auth(capability="reminder.policy.register/v1"),
    )
    assert response.status_code == 409


# -- reconcile ------------------------------------------------------------------------


def test_reconcile_creates_occurrences_that_can_be_read(client: TestClient) -> None:
    from apps.reminder.app.evaluator import evaluate

    _register(client)
    bundle = _bundle([_subject(audience=(JAVED,))])
    plan = evaluate(tender_release().policy, bundle).plan

    response = client.post(
        "/v1/reconcile",
        json={"plan": plan.model_dump(mode="json"), "evidence": bundle.model_dump(mode="json")},
        headers=_auth(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["created"] == 1
    assert len(body["occurrences"]) == 1

    occurrence_id = body["occurrences"][0]["id"]
    read = client.get(
        f"/v1/occurrences/{occurrence_id}",
        headers=_auth(capability="reminder.recipient-occurrence.get/v1"),
    )
    assert read.status_code == 200
    assert read.json()["state"] == "scheduled"


def test_reconcile_is_idempotent_over_http(client: TestClient) -> None:
    from apps.reminder.app.evaluator import evaluate

    _register(client)
    bundle = _bundle([_subject(audience=(JAVED,))])
    plan = evaluate(tender_release().policy, bundle).plan
    payload = {"plan": plan.model_dump(mode="json"), "evidence": bundle.model_dump(mode="json")}

    first = client.post("/v1/reconcile", json=payload, headers=_auth()).json()
    second = client.post("/v1/reconcile", json=payload, headers=_auth()).json()

    assert first["created"] == 1 and second["created"] == 0
    assert second["unchanged"] == 1
    assert len(second["occurrences"]) == 1


def test_reconcile_rejects_a_plan_whose_digest_does_not_match(client: TestClient) -> None:
    from apps.reminder.app.evaluator import evaluate

    _register(client)
    bundle = _bundle([_subject(audience=(JAVED,))])
    plan = evaluate(tender_release().policy, bundle).plan
    tampered = plan.model_dump(mode="json")
    tampered["desired"][0]["schedule"]["offset_days"] = 0

    response = client.post(
        "/v1/reconcile",
        json={"plan": tampered, "evidence": bundle.model_dump(mode="json")},
        headers=_auth(),
    )
    assert response.status_code == 422


def test_reconcile_rejects_a_plan_from_other_evidence(client: TestClient) -> None:
    from apps.reminder.app.evaluator import evaluate

    _register(client)
    bundle = _bundle([_subject(audience=(JAVED,))])
    plan = evaluate(tender_release().policy, bundle).plan
    other = _bundle([_subject(audience=(JAVED,), source_version=8)])

    response = client.post(
        "/v1/reconcile",
        json={"plan": plan.model_dump(mode="json"), "evidence": other.model_dump(mode="json")},
        headers=_auth(),
    )
    assert response.status_code == 422
