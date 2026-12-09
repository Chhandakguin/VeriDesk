"""Health endpoint and safe configuration tests (TASK 002)."""

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import app


def test_health_returns_200_ok() -> None:
    """GET /api/v1/health returns HTTP 200 and minimal liveness payload."""
    client = TestClient(app)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_settings_safe_defaults_and_secret_masking() -> None:
    """Settings use safe defaults and never expose secrets in string output."""
    settings = Settings(_env_file=None, gemini_api_key="dummy-secret-value")
    assert settings.data_mode == "fixture"
    assert settings.model_mode == "mock"
    assert "dummy-secret-value" not in repr(settings)
    assert "dummy-secret-value" not in str(settings.gemini_api_key)
