"""FastAPI application entrypoint with minimal liveness endpoint."""

from fastapi import FastAPI

from backend.app.config import get_settings


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
    )

    @application.get("/api/v1/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness check only; no external calls or secrets."""
        return {"status": "ok"}

    return application


app = create_app()
