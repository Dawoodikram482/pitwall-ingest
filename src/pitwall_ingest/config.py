"""Service settings, read from environment variables and an optional `.env` file."""

from functools import lru_cache
from pathlib import Path

from agent_core import AgentSettings
from pydantic import Field, PostgresDsn, SecretStr, field_validator

DEFAULT_DATABASE_URL = "postgresql+psycopg://pitwall:pitwall@localhost:5432/pitwall"


class Settings(AgentSettings):
    """Configuration for the ingest service.

    Extends agent-core's settings, so ``SERVICE_NAME``, ``ENVIRONMENT``, ``LOG_LEVEL``,
    ``LOG_FORMAT`` and the ``LANGFUSE_*`` keys work here too. Every field can be set with an
    environment variable of the same name in capitals, e.g. ``DATABASE_URL``; values are
    read from the environment first, then from ``.env``.
    """

    service_name: str = "pitwall-ingest"

    database_url: PostgresDsn = PostgresDsn(DEFAULT_DATABASE_URL)
    """SQLAlchemy URL of the Postgres database (driver: psycopg 3)."""

    openf1_base_url: str = "https://api.openf1.org/v1"
    openf1_requests_per_second: int = Field(default=2, ge=1)
    """Below OpenF1's 3/s on purpose: exactly 3/s still gets HTTP 429 (PW-4 spike)."""
    openf1_requests_per_minute: int = Field(default=28, ge=1)
    openf1_timeout_seconds: float = Field(default=30.0, gt=0)
    openf1_max_attempts: int = Field(default=4, ge=1)
    openf1_cache_dir: Path | None = Path(".cache/openf1")
    """Responses of finished sessions are kept here forever; empty disables the cache."""

    ingest_api_token: SecretStr | None = None
    """When set, ``POST /sessions/{key}/load`` requires ``Authorization: Bearer <token>``."""

    @field_validator("openf1_cache_dir", mode="before")
    @classmethod
    def _empty_disables_cache(cls, value: object) -> object:
        """``OPENF1_CACHE_DIR=`` means no cache, not the current folder."""
        return None if value in ("", None) else value


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loaded once per process."""
    return Settings()
