"""FastAPI application entry for the BDIL proposal application shell."""

from __future__ import annotations

import logging
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[3] / ".env")
from contextlib import asynccontextmanager
from starlette.concurrency import run_in_threadpool
from proposal_ai_agent.application.background_jobs import shutdown_jobs

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from proposal_ai_agent.api.auth_middleware import AuthGateMiddleware
from proposal_ai_agent.api.routes import clients as clients_routes
from proposal_ai_agent.api.routes import operations as operations_routes
from proposal_ai_agent.api.routes import proposals as proposals_routes
from proposal_ai_agent.api.routes import templates as templates_routes
from proposal_ai_agent.application.persistence.db import ensure_database
from proposal_ai_agent.application.services.exceptions import ApplicationException
from proposal_ai_agent.application.services.ownership_service import ensure_ownership_schema
from proposal_ai_agent.application.services.usage_service import ensure_usage_schema

logger = logging.getLogger(__name__)



@asynccontextmanager
async def _lifespan(app: FastAPI):
    try:
        yield
    finally:
        await run_in_threadpool(shutdown_jobs)


def create_app() -> FastAPI:
    ensure_database()
    ensure_ownership_schema()
    ensure_usage_schema()

    app = FastAPI(
        lifespan=_lifespan,
        title="BDIL Proposal Application",
        description="Thin application shell around the existing proposal generation engine.",
        version="0.1.0",
    )

    app.add_middleware(AuthGateMiddleware)

    @app.exception_handler(ApplicationException)
    async def application_exception_handler(
        _request: Request, exc: ApplicationException
    ) -> JSONResponse:
        logger.info("application error %s: %s", exc.error.code, exc.error.message)
        status = 400
        if exc.error.code in {"JOB_NOT_FOUND", "TEMPLATE_NOT_FOUND"}:
            status = 404
        elif exc.error.code in {"ARTIFACT_UNAVAILABLE", "JOB_ALREADY_EXISTS", "IDEMPOTENCY_CONFLICT"}:
            status = 409
        elif exc.error.code in {"QUOTA_EXCEEDED", "PROVIDER_FAILURE", "SERVICE_UNAVAILABLE"}:
            status = 503
        return JSONResponse(status_code=status, content=exc.error.model_dump(mode="json"))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(templates_routes.router)
    app.include_router(proposals_routes.router)
    app.include_router(operations_routes.router)
    app.include_router(clients_routes.router)

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "proposal_ai_agent.api.app:app",
        host="127.0.0.1",
        port=8000,
        reload=False,
    )


if __name__ == "__main__":
    main()
