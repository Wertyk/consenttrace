"""Runtime settings for the composition root."""

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    SENTRY_DSN: SecretStr | None = None
    SENTRY_URL: str | None = None
    SENTRY_AUTH_TOKEN: SecretStr | None = None
    SENTRY_ORG: str | None = None
    SENTRY_PROJECT: str | None = None
    SENTRY_ENVIRONMENT: str | None = None
    OLLAMA_API_KEY: SecretStr | None = None
    OLLAMA_API_BASE: str | None = None
    AGENT_MODEL: str | None = None
    USER_MODEL: str | None = None
    SENTRY_ADMIN_EMAIL: str | None = None
    SENTRY_ADMIN_PASSWORD: SecretStr | None = None

    @field_validator("*", mode="before")
    @classmethod
    def empty_as_none(cls, value: object) -> object:
        return None if value == "" else value
