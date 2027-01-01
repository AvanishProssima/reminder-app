from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Deployment-local settings.

    All values come from the environment (prefix ``REMINDER_``) or a ``.env`` file.
    No secret value is ever logged.
    """

    model_config = SettingsConfigDict(env_prefix="REMINDER_", env_file=".env", extra="ignore")

    app_name: str = "reminder"
    environment: str = "dev"
    log_level: str = "INFO"

    # Reminder-owned Postgres. Production uses Alembic; create_all is test-only.
    database_url: str = "postgresql+asyncpg://reminder:reminder@localhost:5432/reminder"

    # Invocation Token verification. Dev defaults are permissive; production flips
    # token_verify_signature=True and supplies a real signing key / JWKS.
    token_verify_signature: bool = False
    token_signing_key: str = "dev-insecure-key-rotate-before-production"
    token_issuer: str = "gateway"

    # Temporal: where the Recipient Occurrence worker polls, and which workflows it owns.
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "reminder-recipient-occurrence"

    # Neighboring-App endpoints. None in dev, where the in-process contract fakes
    # stand in for them; production requires every one (validate_production).
    erp_base_url: str | None = None
    contact_base_url: str | None = None
    whatsapp_base_url: str | None = None
    evidence_store_base_url: str | None = None
    event_backbone_base_url: str | None = None
    gateway_base_url: str | None = None

    def validate_production(self) -> None:
        if self.environment != "production":
            return
        if not self.token_verify_signature:
            raise ValueError("production requires Invocation Token signature verification")
        endpoints = (
            self.erp_base_url,
            self.contact_base_url,
            self.whatsapp_base_url,
            self.evidence_store_base_url,
            self.event_backbone_base_url,
            self.gateway_base_url,
        )
        if any(endpoint is None for endpoint in endpoints):
            raise ValueError("production requires every neighboring-App endpoint")


settings = Settings()
