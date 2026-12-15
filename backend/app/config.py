"""Trusted application settings with safe defaults and secret masking."""

from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Server-only configuration loaded from process environment and optional .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "PromptWaves 2026 Research Desk"
    app_version: str = "0.1.0"
    data_mode: Literal["fixture", "real"] = "fixture"
    model_mode: Literal["mock", "live"] = "mock"
    gemini_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    gemini_model: str = ""
    database_path: str = "promptwaves.db"
    daily_usd_cap: Decimal = Decimal("0")
    demo_passcode: SecretStr = Field(default=SecretStr(""), repr=False)
    session_secret: SecretStr = Field(default=SecretStr(""), repr=False)
    secure_cookies: bool | None = None
    trusted_origins: list[str] = Field(default_factory=list)
    allow_real_mode: bool = True
    sec_user_agent: str = ""
    enable_real_ai_transfer: bool = False
    enable_url_fetch: bool = False
    enable_real_market_data: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
