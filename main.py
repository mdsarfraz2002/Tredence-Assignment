from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

import uvicorn
from fastapi import FastAPI, Request, Response

from app.observability import (
    bind_trace_context,
    configure_logging,
    new_request_id,
    uvicorn_log_config,
)
from app.routes.graph import router as graph_router
from app.settings import get_settings

settings = get_settings()
configure_logging(level=settings.log_level)

http_logger = logging.getLogger("app.http")


def _extract_run_id_from_path(path: str) -> str | None:
    parts = [p for p in path.split("/") if p]
    if len(parts) == 3 and parts[0] == "graph" and parts[1] == "state":
        return parts[2]
    return None


def create_app() -> FastAPI:
    app = FastAPI(title="workflow-engine", version="0.1.0")
    app.include_router(graph_router, prefix="/graph", tags=["graph"])

    @app.middleware("http")
    async def tracing_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or new_request_id()
        graph_id = request.headers.get("x-graph-id")
        run_id = request.headers.get("x-run-id") or _extract_run_id_from_path(
            request.url.path
        )

        start = time.perf_counter()
        with bind_trace_context(
            request_id=request_id,
            graph_id=graph_id,
            run_id=run_id,
        ):
            http_logger.info(
                "http.request.start",
                extra={
                    "event": "http.request.start",
                    "method": request.method,
                    "path": request.url.path,
                    "query": request.url.query,
                    "client": request.client.host if request.client else None,
                },
            )
            try:
                response: Response = await call_next(request)
            except Exception:
                duration_ms = round((time.perf_counter() - start) * 1000, 3)
                http_logger.exception(
                    "http.request.error",
                    extra={
                        "event": "http.request.error",
                        "method": request.method,
                        "path": request.url.path,
                        "duration_ms": duration_ms,
                    },
                )
                raise
            duration_ms = round((time.perf_counter() - start) * 1000, 3)

            http_logger.info(
                "http.request.end",
                extra={
                    "event": "http.request.end",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
            response.headers["X-Request-ID"] = request_id
            return response

    return app


app = create_app()


if __name__ == "__main__":
    uvicorn_kwargs: dict[str, object] = {}
    if settings.uvicorn_workers is not None:
        uvicorn_kwargs["workers"] = settings.uvicorn_workers
    uvicorn.run(
        "main:app",
        host=settings.uvicorn_host,
        port=settings.uvicorn_port,
        reload=settings.uvicorn_reload,
        log_config=uvicorn_log_config(level=settings.log_level),
        **uvicorn_kwargs,  # type: ignore
    )
