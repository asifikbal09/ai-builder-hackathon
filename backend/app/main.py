import time
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select, text

from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.exceptions.handlers import register_exception_handlers
from app.core.observability import platform_metrics
from app.db.session import SessionDep
from app.modules.ops.models import AgentTrajectory, OutboxEvent

settings = get_settings()

app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Instance-ID"],
)


@app.middleware("http")
async def _self_observability_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    start = time.monotonic()
    response = await call_next(request)
    duration_s = time.monotonic() - start
    platform_metrics.record_http_request(
        request.method, request.url.path, response.status_code, duration_s
    )
    override = app.dependency_overrides.get(get_settings)
    cfg = override() if override is not None else get_settings()
    response.headers["X-Instance-ID"] = cfg.INSTANCE_ID
    return response


register_exception_handlers(app)
app.include_router(router=api_router)


@app.get("/health", tags=["health"])
async def health(cfg: Annotated[Settings, Depends(get_settings)]) -> dict[str, str]:
    return {
        "status": "ok",
        "app_name": cfg.APP_NAME,
        "instance_id": cfg.INSTANCE_ID,
    }


@app.get("/metrics", tags=["observability"], response_class=PlainTextResponse)
async def prometheus_metrics(
    session: SessionDep,
    cfg: Annotated[Settings, Depends(get_settings)],
) -> PlainTextResponse:
    """Prometheus text-format platform self-observability metrics (R13)."""
    pending = (
        await session.execute(
            select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "pending")
        )
    ).scalar_one()
    failed = (
        await session.execute(
            select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "failed")
        )
    ).scalar_one()
    block_rows = (
        await session.execute(
            select(AgentTrajectory.guardrail_decision, func.count())
            .where(AgentTrajectory.guardrail_decision != "allow")
            .group_by(AgentTrajectory.guardrail_decision)
        )
    ).all()
    blocks = {str(dec): int(cnt) for dec, cnt in block_rows}
    body = platform_metrics.render_prometheus(
        instance_id=cfg.INSTANCE_ID,
        outbox_pending=int(pending or 0),
        outbox_failed=int(failed or 0),
        guardrail_blocks=blocks,
    )
    return PlainTextResponse(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get("/health/db", tags=["health"])
async def health_db(session: SessionDep) -> dict[str, str]:
    result = await session.execute(text("SELECT version();"))
    version = result.scalar_one()

    ext = await session.execute(
        text("SELECT extname FROM pg_extension WHERE extname = 'vector';")
    )
    has_vector = ext.scalar_one_or_none() is not None

    return {
        "status": "ready",
        "database": "connected",
        "version": version,
        "has_vector": "yes" if has_vector else "no",
    }
