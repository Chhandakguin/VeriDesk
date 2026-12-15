"""Trusted application settings with safe defaults and secret masking."""

from decimal import Decimal
from functools import lru_cache
import hmac
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS: frozenset[str] = frozenset(
    {
        "",
        "change_me_random_hex_secret",
        "change_me_local_demo_passcode",
        "changeme",
        "secret",
        "dev",
        "test",
    }
)


class Settings(BaseSettings):
    """Server-only configuration loaded from process environment and optional .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "PromptWaves 2026 Research Desk"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "production"] = "development"
    data_mode: Literal["fixture", "real"] = "fixture"
    model_mode: Literal["mock", "live"] = "mock"
    gemini_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    gemini_model: str = ""
    gemini_destination: Literal["gemini_unpaid", "gemini_paid"] = "gemini_unpaid"
    groq_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    groq_model: str = "openai/gpt-oss-20b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_destination: Literal["groq_standard", "groq_zdr"] = "groq_standard"
    database_path: str = "promptwaves.db"
    daily_usd_cap: Decimal = Decimal("0")
    demo_passcode: SecretStr = Field(default=SecretStr(""), repr=False)
    session_secret: SecretStr = Field(default=SecretStr(""), repr=False)
    v2_session_secret: SecretStr = Field(default=SecretStr(""), repr=False)
    allow_guest_sessions: bool = True
    allow_guest_real_mode: bool = False
    session_ttl_seconds: int = Field(default=8 * 3600, ge=1, le=24 * 3600)
    guest_session_ttl_seconds: int = Field(default=2 * 3600, ge=1, le=24 * 3600)
    session_rate_limit_per_minute: int = Field(default=10, ge=1, le=10_000)
    max_active_sessions: int = Field(default=200, ge=1, le=100_000)
    secure_cookies: bool | None = None
    trusted_origins: list[str] = Field(default_factory=list)
    trusted_proxies: list[str] = Field(default_factory=list)
    allow_real_mode: bool = True
    sec_user_agent: str = ""
    enable_real_ai_transfer: bool = False
    enable_url_fetch: bool = False
    enable_real_market_data: bool = False

    def resolve_v2_session_secret(self) -> str:
        """Resolve signing secret while failing closed on weak, reused, or missing prod secrets."""
        v2 = self.v2_session_secret.get_secret_value().strip()
        legacy = self.session_secret.get_secret_value().strip()
        if v2 and legacy and hmac.compare_digest(v2.encode("utf-8"), legacy.encode("utf-8")):
            raise ValueError("V2_SESSION_SECRET must not reuse V1 SESSION_SECRET.")

        if self.environment == "production":
            if self.secure_cookies is False:
                raise ValueError("SECURE_COOKIES cannot be false in production.")
            if any(isinstance(item, str) and item.strip() == "*" for item in self.trusted_origins):
                raise ValueError("Wildcard TRUSTED_ORIGINS entries are forbidden in production.")
            if any(isinstance(item, str) and item.strip() == "*" for item in self.trusted_proxies):
                raise ValueError("Wildcard TRUSTED_PROXIES entries are forbidden in production.")
            demo = self.demo_passcode.get_secret_value().strip()
            if demo and demo.lower() in _PLACEHOLDER_SECRETS:
                raise ValueError("Production DEMO_PASSCODE cannot be a placeholder.")
            if not v2 or len(v2) < 16 or v2.lower() in _PLACEHOLDER_SECRETS:
                raise ValueError(
                    "Production requires a dedicated non-placeholder V2_SESSION_SECRET (>= 16 chars)."
                )
            return v2

        if self.secure_cookies is True:
            candidate = v2 or legacy
            if not candidate or len(candidate) < 16 or candidate.lower() in _PLACEHOLDER_SECRETS:
                raise ValueError(
                    "Explicit non-placeholder session secret (>= 16 chars) is required when secure_cookies=True."
                )
            return candidate

        if v2:
            if len(v2) < 16 or v2.lower() in _PLACEHOLDER_SECRETS:
                raise ValueError("V2_SESSION_SECRET must be >= 16 non-placeholder chars when configured.")
            return v2
        return legacy


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
