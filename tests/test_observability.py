"""agent-core wiring: settings, structured logs with run context, request correlation ids."""

import io
import json
from collections.abc import Iterator

import pytest
from agent_core import AgentSettings, configure_logging
from fastapi.testclient import TestClient

from pitwall_ingest.api.app import create_app
from pitwall_ingest.cli import main
from pitwall_ingest.config import Settings
from pitwall_ingest.services.loader import SessionLoader
from tests.fakes import RACE_KEY, FixtureSource, MemoryStore


@pytest.fixture
def json_logs() -> Iterator[io.StringIO]:
    """Send every log line, as JSON, to a buffer for the duration of a test."""
    buffer = io.StringIO()
    configure_logging(Settings(_env_file=None, log_format="json", log_level="DEBUG"), stream=buffer)
    yield buffer
    configure_logging(Settings(_env_file=None))


def records(buffer: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.startswith("{")]


def test_settings_extend_agent_core(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SERVICE_NAME", raising=False)

    settings = Settings(_env_file=None)

    assert isinstance(settings, AgentSettings)
    assert settings.service_name == "pitwall-ingest"
    assert settings.tracing_configured is False


async def test_every_load_log_line_carries_the_run_and_session(json_logs: io.StringIO) -> None:
    report = await SessionLoader(FixtureSource(), MemoryStore()).load_session(RACE_KEY)

    finished = next(r for r in records(json_logs) if r["event"] == "session load finished")
    assert finished["run_id"] == report.run_id
    assert finished["session_key"] == RACE_KEY
    assert finished["correlation_id"] == f"load-{report.run_id}"
    assert finished["service"] == "pitwall-ingest"
    assert (finished["status"], finished["rows"], finished["requests"]) == ("ok", 467, 13)


async def test_a_failed_load_logs_the_error_with_context(json_logs: io.StringIO) -> None:
    await SessionLoader(FixtureSource(fail_on="laps"), MemoryStore()).load_session(RACE_KEY)

    failed = next(r for r in records(json_logs) if r["event"] == "session load failed")
    assert failed["level"] == "error"
    assert failed["session_key"] == RACE_KEY
    assert "laps is down" in str(failed["exception"])


async def test_context_does_not_leak_after_a_load(json_logs: io.StringIO) -> None:
    import structlog

    await SessionLoader(FixtureSource(), MemoryStore()).load_session(RACE_KEY)

    assert structlog.contextvars.get_contextvars() == {}


def test_requests_get_a_correlation_id_or_keep_theirs() -> None:
    client = TestClient(create_app())

    generated = client.get("/health").headers["X-Request-ID"]
    kept = client.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"]

    assert len(generated) >= 8
    assert kept == "abc-123"


def test_invalid_settings_exit_2_with_a_readable_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")

    code = main(["load", "--session-key", "1"])

    assert code == 2
    assert "LOG_LEVEL" in capsys.readouterr().err
