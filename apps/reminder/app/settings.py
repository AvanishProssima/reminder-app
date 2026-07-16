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


settings = Settings()
