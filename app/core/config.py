"""Environment-based configuration.

Secrets are read from the environment only. In production the environment is
populated from AWS Secrets Manager / SSM Parameter Store by the task definition;
nothing secret is ever committed or sent to the dashboard frontend.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="RCP_", extra="ignore")

    environment: Literal["local", "test", "staging", "production"] = "local"
    log_level: str = "INFO"

    # Three DB roles: owner (migrations), app (RLS enforced), system (BYPASSRLS; worker/routing/admin only)
    database_url_owner: str = "postgresql+psycopg://rcp_owner:rcp_owner_dev@localhost:5432/receptionist"
    database_url_app: str = "postgresql+psycopg://rcp_app:rcp_app_dev@localhost:5432/receptionist"
    database_url_system: str = "postgresql+psycopg://rcp_system:rcp_system_dev@localhost:5432/receptionist"
    db_app_role: str = "rcp_app"
    db_system_role: str = "rcp_system"

    jwt_secret: SecretStr = SecretStr("dev-only-change-me-0123456789abcdef0123456789")
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30

    # Signing key for local-storage recording URLs (S3 uses native presigning)
    url_signing_secret: SecretStr = SecretStr("dev-only-url-signing-secret-change-me")
    recording_url_ttl_seconds: int = 300

    storage_backend: Literal["local", "s3"] = "local"
    local_storage_path: str = "./var/storage"
    s3_bucket: str | None = None
    s3_region: str = "ap-south-1"
    s3_endpoint_url: str | None = None
    s3_kms_key_id: str | None = None

    # Providers. Only "mock" is implemented in milestone 1.
    telephony_provider: Literal["mock", "twilio"] = "mock"
    telephony_webhook_secret: SecretStr = SecretStr("dev-only-telephony-webhook-secret")
    whatsapp_provider: Literal["mock"] = "mock"
    sms_provider: Literal["mock", "twilio"] = "mock"

    # Twilio (voice + SMS). The public base URL is what Twilio calls back on and is part of every
    # request signature, so it must be exactly the externally visible scheme://host[:port].
    public_base_url: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    twilio_sms_from: str | None = None  # E.164 number or Messaging Service SID (MG...)
    twilio_voice: str = "Polly.Raveena"  # Indian-English voice for <Say>
    twilio_speech_language: str = "en-IN"

    # NLU: deterministic rule-based (default, offline) or Anthropic Claude
    # Default for businesses that don't choose; each business can override in its agent settings.
    nlu_provider: Literal["rule_based", "anthropic", "hybrid"] = "rule_based"
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "low"  # latency-sensitive voice turns

    rate_limit_login_per_minute: int = 10
    rate_limit_api_per_minute: int = 300

    notification_max_attempts: int = 5
    notification_base_backoff_seconds: int = 30

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:8501"])

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if settings.environment in ("staging", "production"):
        # Any internet-reachable deployment must have its own secrets, not the checked-in defaults.
        for name in ("jwt_secret", "url_signing_secret", "telephony_webhook_secret"):
            if getattr(settings, name).get_secret_value().startswith("dev-only"):
                raise RuntimeError(f"RCP_{name.upper()} must be set in {settings.environment}")
        if settings.database_url_app.split("@")[0].rsplit(":", 1)[-1].endswith("_dev"):
            raise RuntimeError("RCP_DATABASE_URL_APP still uses a development password")
    return settings
