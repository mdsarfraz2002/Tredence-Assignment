from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.engine import engine
from app.models.graph import (
    GraphCreateRequest,
    GraphCreateResponse,
    GraphRunRequest,
    GraphRunResponse,
    GraphStateResponse,
)
from app.observability import bind_trace_context, new_request_id
from app.tools import Tools

router = APIRouter()
logger = logging.getLogger("app.routes.graph")


@router.post("/create", response_model=GraphCreateResponse)
async def create_graph(payload: dict) -> GraphCreateResponse:
    try:
        req = GraphCreateRequest.model_validate(
            payload, context={"tool_ids": Tools.tool_ids()}
        )
        graph_id = await engine.create_graph(req)
        logger.info(
            "graph.create.completed",
            extra={"event": "graph.create.completed", "graph_id": graph_id},
        )
        return GraphCreateResponse(graph_id=graph_id)
    except ValidationError as e:
        logger.warning(
            "graph.create.validation_error",
            extra={
                "event": "graph.create.validation_error",
                "error_count": len(e.errors()),
            },
        )
        raise HTTPException(status_code=422, detail=e.errors())
    except ValueError as e:
        logger.warning(
            "graph.create.value_error",
            extra={"event": "graph.create.value_error", "error": str(e)},
        )
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/run", response_model=GraphRunResponse)
async def run_graph(req: GraphRunRequest) -> GraphRunResponse:
    try:
        with bind_trace_context(graph_id=req.graph_id):
            run_id = await engine.run_graph(
                req.graph_id, req.state, max_steps=req.max_steps
            )
            logger.info(
                "graph.run.accepted",
                extra={
                    "event": "graph.run.accepted",
                    "graph_id": req.graph_id,
                    "run_id": run_id,
                },
            )
            return GraphRunResponse(run_id=run_id)
    except KeyError as e:
        logger.warning(
            "graph.run.unknown_graph",
            extra={"event": "graph.run.unknown_graph", "graph_id": req.graph_id},
        )
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/state/{run_id}", response_model=GraphStateResponse)
async def get_state(run_id: str) -> GraphStateResponse:
    try:
        with bind_trace_context(run_id=run_id):
            rec = await engine.get_run(run_id)
        with bind_trace_context(run_id=run_id, graph_id=rec.graph_id):
            logger.info(
                "graph.state.fetched",
                extra={
                    "event": "graph.state.fetched",
                    "status": rec.status,
                    "log_len": len(rec.log),
                },
            )
        return GraphStateResponse(
            run_id=rec.run_id,
            status=rec.status,
            state=rec.state,
            log=list(rec.log),
            error=rec.error,
        )
    except KeyError as e:
        logger.warning(
            "graph.state.unknown_run",
            extra={"event": "graph.state.unknown_run", "run_id": run_id},
        )
        raise HTTPException(status_code=404, detail=str(e))


@router.websocket("/ws/{run_id}")
async def ws_logs(ws: WebSocket, run_id: str) -> None:
    request_id = ws.headers.get("x-request-id") or new_request_id()
    await ws.accept()
    q = None
    try:
        with bind_trace_context(run_id=run_id, request_id=request_id):
            rec = await engine.get_run(run_id)
            q = await engine.subscribe(run_id)
        with bind_trace_context(run_id=run_id, graph_id=rec.graph_id):
            logger.info("ws.connected", extra={"event": "ws.connected"})

        await ws.send_json(
            {
                "type": "snapshot",
                "run_id": rec.run_id,
                "status": rec.status,
                "state": rec.state,
                "log": [e.model_dump() for e in rec.log],
                "error": rec.error,
            }
        )

        if rec.status in ("succeeded", "failed"):
            return

        while True:
            msg = await q.get()
            await ws.send_json(msg)
            if msg.get("type") == "status" and msg.get("status") in (
                "succeeded",
                "failed",
            ):
                return

    except WebSocketDisconnect:
        logger.info("ws.disconnected", extra={"event": "ws.disconnected"})
        return
    except KeyError:
        logger.warning(
            "ws.unknown_run", extra={"event": "ws.unknown_run", "run_id": run_id}
        )
        await ws.send_json({"type": "error", "error": f"unknown run_id: {run_id}"})
        return
    finally:
        if q is not None:
            await engine.unsubscribe(run_id, q)
        logger.info("ws.closed", extra={"event": "ws.closed"})
        await ws.close()
