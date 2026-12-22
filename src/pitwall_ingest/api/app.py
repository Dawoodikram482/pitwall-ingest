"""FastAPI application factory."""

import hmac
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any

from agent_core import correlation_scope
from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.encoders import jsonable_encoder
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.exc import SQLAlchemyError

from pitwall_ingest import __version__
from pitwall_ingest.adapters.clock import SystemClock
from pitwall_ingest.config import get_settings
from pitwall_ingest.domain.health import HealthStatus
from pitwall_ingest.domain.schedule import ScheduledLoad
from pitwall_ingest.services.health import HealthService
from pitwall_ingest.services.schedule import TickReport
from pitwall_ingest.wiring import LoaderFactory, SchedulerFactory, open_loader, open_scheduler

RequestHandler = Callable[[Request], Awaitable[Response]]


class LoadAccepted(BaseModel):
    """Reply to a load request: the run to poll for the outcome."""

    run_id: int
    session_key: int
    status: str = "running"
    run_url: str


class TickRequest(BaseModel):
    """Body of ``POST /schedule/tick``; usually empty."""

    now: AwareDatetime | None = None
    """Pretend it is this time (only with ``SCHEDULE_ALLOW_CLOCK_OVERRIDE=true``): for demos."""


def schedule_json(load: ScheduledLoad) -> dict[str, Any]:
    """One schedule row as the API returns it."""
    encoded: dict[str, Any] = jsonable_encoder(
        {
            **asdict(load.entry),
            "state": load.state,
            "attempts": load.attempts,
            "next_attempt_at": load.next_attempt_at,
            "last_run_id": load.last_run_id,
            "last_status": load.last_status,
        }
    )
    return encoded


def tick_json(report: TickReport) -> dict[str, Any]:
    """A tick's report, with the alerts listed separately for the workflow."""
    body = asdict(report)
    body["alerts"] = [asdict(alert) for alert in report.alerts]
    encoded: dict[str, Any] = jsonable_encoder(body)
    return encoded


def create_app(
    health_service: HealthService | None = None,
    loader_factory: LoaderFactory | None = None,
    api_token: str | None = None,
    scheduler_factory: SchedulerFactory | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    allow_clock_override: bool | None = None,
) -> FastAPI:
    """Build the FastAPI app.

    Args:
        health_service: Service behind ``GET /health``. Tests pass one with a fake clock;
            by default it uses the system clock and the package version.
        loader_factory: Opens a session loader; by default the real one (OpenF1 and
            Postgres, from the settings). Tests pass a fake.
        api_token: Required as a bearer token on the load endpoint. By default
            ``INGEST_API_TOKEN`` from the settings; no token means the endpoint is open,
            which is only meant for local development.
        scheduler_factory: Opens the scheduler behind ``/schedule``; by default the real one.
        clock: The current time for the scheduler; tests pass a fixed one.
        allow_clock_override: Accept a ``now`` in ``POST /schedule/tick``; by default
            ``SCHEDULE_ALLOW_CLOCK_OVERRIDE`` from the settings.
    """
    service = health_service or HealthService(SystemClock(), __version__)
    factory = loader_factory or open_loader
    open_schedule = scheduler_factory or open_scheduler
    if allow_clock_override is None:
        allow_clock_override = get_settings().schedule_allow_clock_override
    if api_token is None and (configured := get_settings().ingest_api_token):
        api_token = configured.get_secret_value()
    app = FastAPI(title="pitwall-ingest", version=__version__)

    @app.middleware("http")
    async def correlate(request: Request, call_next: RequestHandler) -> Response:
        """Give every request a correlation id (from ``X-Request-ID`` or a new one) for its logs."""
        with correlation_scope(request.headers.get("x-request-id")) as correlation_id:
            response = await call_next(request)
        response.headers["X-Request-ID"] = correlation_id
        return response

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        if api_token is None:
            return
        supplied = (authorization or "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), api_token.encode()):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or wrong bearer token")

    @app.get("/health", tags=["ops"])
    def health() -> HealthStatus:
        """Report that the service is up, with its version and uptime."""
        return service.check()

    @app.post(
        "/sessions/{session_key}/load",
        status_code=status.HTTP_202_ACCEPTED,
        tags=["ingest"],
        dependencies=[Depends(require_token)],
    )
    async def load_session(session_key: int, background: BackgroundTasks) -> LoadAccepted:
        """Start loading a session in the background; poll the returned run for the outcome."""
        try:
            async with factory() as loader:
                run_id = loader.start(session_key)
        except SQLAlchemyError as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "database unavailable or not migrated (run: alembic upgrade head)",
            ) from exc

        async def run() -> None:
            async with factory() as loader:
                await loader.load_session(session_key, run_id=run_id)

        background.add_task(run)
        return LoadAccepted(run_id=run_id, session_key=session_key, run_url=f"/ingestion-runs/{run_id}")

    @app.get("/ingestion-runs/{run_id}", tags=["ingest"])
    async def ingestion_run(run_id: int) -> dict[str, Any]:
        """One ingestion run: status, rows written, requests, warnings, error."""
        async with factory() as loader:
            run = loader.get_run(run_id)
        if run is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no ingestion run {run_id}")
        return run

    @app.get("/schedule", tags=["schedule"])
    async def schedule(
        year: Annotated[int | None, Query(ge=2018, le=2100)] = None,
    ) -> dict[str, Any]:
        """The race calendar with each session's load state: when it loads, attempts, outcome.

        Filled in by ``POST /schedule/tick``; this endpoint only reads.
        """
        season = year or clock().year
        try:
            async with open_schedule() as scheduler:
                loads = scheduler.season(season)
        except SQLAlchemyError as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable or not migrated"
            ) from exc
        return {"year": season, "sessions": [schedule_json(load) for load in loads]}

    @app.post("/schedule/tick", tags=["schedule"], dependencies=[Depends(require_token)])
    async def tick(request: Annotated[TickRequest | None, Body()] = None) -> dict[str, Any]:
        """Refresh the calendar and load the sessions that are due; n8n calls this every 15 minutes.

        The reply lists every attempt, the sessions given up (``alerts``) and the races ready
        for a debrief (``debriefs``). ``busy`` means another tick was already running.
        """
        now = clock()
        if request is not None and request.now is not None:
            if not allow_clock_override:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, "now is only accepted with SCHEDULE_ALLOW_CLOCK_OVERRIDE=true"
                )
            now = request.now
        try:
            async with open_schedule() as scheduler:
                report = await scheduler.tick(now)
        except SQLAlchemyError as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable or not migrated"
            ) from exc
        return tick_json(report)

    @app.post("/schedule/{session_key}/reset", tags=["schedule"], dependencies=[Depends(require_token)])
    async def reset(session_key: int) -> dict[str, Any]:
        """Plan a session again from scratch, due at the next tick (manual retry, demos)."""
        async with open_schedule() as scheduler:
            try:
                load = scheduler.reset(session_key, clock())
            except LookupError as exc:
                raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return schedule_json(load)

    return app
