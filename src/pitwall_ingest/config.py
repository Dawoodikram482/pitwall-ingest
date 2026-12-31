"""Service settings, read from environment variables and an optional `.env` file."""

from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from agent_core import AgentSettings
from pydantic import Field, PostgresDsn, SecretStr, field_validator
from pydantic_settings import NoDecode

from pitwall_ingest.domain.schedule import DEFAULT_SESSIONS, Policy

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
    """When set, every ``POST`` endpoint requires ``Authorization: Bearer <token>``."""

    schedule_first_delay_minutes: int = Field(default=120, ge=0)
    """A session is first loaded this long after it ends."""
    schedule_retry_minutes: Annotated[tuple[int, ...], NoDecode] = (30, 60, 120, 240)
    """Waits before each retry; after the last one a failed session is given up."""
    schedule_sessions: Annotated[tuple[str, ...], NoDecode] = tuple(sorted(DEFAULT_SESSIONS))
    """Session names loaded automatically; the rest (practice, testing) are skipped."""
    schedule_catch_up_hours: int = Field(default=72, ge=0)
    """Sessions that had ended longer ago than this when first seen are history: skipped."""
    schedule_loads_per_tick: int = Field(default=3, ge=1)
    """At most this many loads per scheduler tick, so one tick stays short."""
    debrief_webhook_url: str = "http://localhost:5678/webhook/pitwall-debrief"
    """n8n's *race debrief* webhook, for ``pitwall-ingest debrief request`` (PW-30)."""
    debrief_wait_minutes: float = Field(default=15.0, gt=0)
    """How long ``debrief request`` waits for one debrief before moving on."""

    schedule_allow_clock_override: bool = False
    """Let ``POST /schedule/tick`` take a ``now`` (demos and tests); keep off in real use."""

    @field_validator("schedule_retry_minutes", mode="before")
    @classmethod
    def _comma_separated(cls, value: object) -> object:
        """``SCHEDULE_RETRY_MINUTES=30,60,120,240``."""
        if isinstance(value, str):
            return tuple(int(part) for part in value.replace(" ", "").split(",") if part)
        return value

    @field_validator("schedule_sessions", mode="before")
    @classmethod
    def _session_names(cls, value: object) -> object:
        """``SCHEDULE_SESSIONS=Race,Qualifying`` (names as OpenF1 writes them)."""
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("schedule_retry_minutes")
    @classmethod
    def _positive_waits(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(minutes <= 0 for minutes in value):
            raise ValueError("every retry wait must be at least one minute")
        return value

    def schedule_policy(self) -> Policy:
        """The retry rules these settings describe."""
        return Policy(
            first_delay=timedelta(minutes=self.schedule_first_delay_minutes),
            retry_delays=tuple(timedelta(minutes=m) for m in self.schedule_retry_minutes),
            sessions=frozenset(self.schedule_sessions),
            catch_up=timedelta(hours=self.schedule_catch_up_hours),
        )

    @field_validator("openf1_cache_dir", mode="before")
    @classmethod
    def _empty_disables_cache(cls, value: object) -> object:
        """``OPENF1_CACHE_DIR=`` means no cache, not the current folder."""
        return None if value in ("", None) else value


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loaded once per process."""
    return Settings()
