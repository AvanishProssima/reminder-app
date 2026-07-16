from __future__ import annotations

from fastapi.testclient import TestClient

from apps.reminder.app.main import app


def test_healthz_is_ok() -> None:
    response = TestClient(app).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readyz_returns_200() -> None:
    response = TestClient(app).get("/readyz")
    assert response.status_code == 200


def test_metrics_exposes_prometheus() -> None:
    response = TestClient(app).get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
