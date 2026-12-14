"""FastAPI application factory."""

import hmac
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from agent_core import correlation_scope
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from pitwall_ingest import __version__
from pitwall_ingest.adapters.clock import SystemClock
from pitwall_ingest.config import get_settings
from pitwall_ingest.domain.health import HealthStatus
from pitwall_ingest.services.health import HealthService
from pitwall_ingest.wiring import LoaderFactory, open_loader

RequestHandler = Callable[[Request], Awaitable[Response]]


class LoadAccepted(BaseModel):
    """Reply to a load request: the run to poll for the outcome."""

    run_id: int
    session_key: int
    status: str = "running"
    run_url: str


def create_app(
    health_service: HealthService | None = None,
    loader_factory: LoaderFactory | None = None,
    api_token: str | None = None,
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
    """
    service = health_service or HealthService(SystemClock(), __version__)
    factory = loader_factory or open_loader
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

    return app
