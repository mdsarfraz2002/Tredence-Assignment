from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

from app.observability import bind_trace_context
from app.models.graph import (
    END_NODE_ID,
    START_NODE_ID,
    ExecutionEvent,
    GraphCreateRequest,
)
from app.tools import Tools

logger = logging.getLogger("app.engine")


@dataclass(slots=True, frozen=True)
class _CondSpec:
    path: tuple[str, ...]
    op: str
    value: Any


@dataclass(slots=True, frozen=True)
class _EdgeSpec:
    to_idx: int
    cond: _CondSpec | None
    priority: int


@dataclass(slots=True, frozen=True)
class _NodeSpec:
    node_id: str
    label: str
    tool_id: str | None


@dataclass(slots=True, frozen=True)
class CompiledGraph:
    graph_id: str
    nodes: tuple[_NodeSpec, ...]
    edges: tuple[tuple[_EdgeSpec, ...], ...]
    start_idx: int
    end_idx: int


@dataclass(slots=True)
class _RunRecord:
    run_id: str
    graph_id: str
    status: Literal["running", "succeeded", "failed"]
    state: dict[str, Any]
    log: deque[ExecutionEvent]
    error: str | None
    task: asyncio.Task[None] | None
    subscribers: set[asyncio.Queue[dict[str, Any]]]


class Engine:
    def __init__(self) -> None:
        self._graphs: dict[str, CompiledGraph] = {}
        self._runs: dict[str, _RunRecord] = {}
        self._lock = asyncio.Lock()

    async def create_graph(self, req: GraphCreateRequest) -> str:
        graph_id = uuid.uuid4().hex
        compiled = _compile_graph(graph_id, req)
        async with self._lock:
            self._graphs[graph_id] = compiled
        logger.info(
            "graph.created",
            extra={
                "event": "graph.created",
                "graph_id": graph_id,
                "nodes": len(req.nodes),
                "edges": len(req.edges),
            },
        )
        return graph_id

    async def run_graph(
        self, graph_id: str, initial_state: dict[str, Any], max_steps: int
    ) -> str:
        async with self._lock:
            g = self._graphs.get(graph_id)
        if g is None:
            raise KeyError(f"unknown graph_id: {graph_id}")

        run_id = uuid.uuid4().hex
        rec = _RunRecord(
            run_id=run_id,
            graph_id=graph_id,
            status="running",
            state=dict(initial_state),
            log=deque(maxlen=2000),
            error=None,
            task=None,
            subscribers=set(),
        )

        async with self._lock:
            self._runs[run_id] = rec
            with bind_trace_context(graph_id=graph_id, run_id=run_id, request_id=None):
                rec.task = asyncio.create_task(
                    self._exec_run(g, rec, max_steps=max_steps)
                )

        logger.info(
            "run.started",
            extra={
                "event": "run.started",
                "graph_id": graph_id,
                "run_id": run_id,
                "max_steps": max_steps,
                "initial_state_keys": sorted(initial_state.keys()),
            },
        )

        return run_id

    async def get_run(self, run_id: str) -> _RunRecord:
        async with self._lock:
            rec = self._runs.get(run_id)
            if rec is None:
                raise KeyError(f"unknown run_id: {run_id}")
            return rec

    async def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        async with self._lock:
            rec = self._runs.get(run_id)
            if rec is None:
                raise KeyError(f"unknown run_id: {run_id}")
            rec.subscribers.add(q)
        return q

    async def unsubscribe(self, run_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        async with self._lock:
            rec = self._runs.get(run_id)
            if rec is None:
                return
            rec.subscribers.discard(q)

    def _broadcast(self, rec: _RunRecord, payload: dict[str, Any]) -> None:
        for q in tuple(rec.subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def _exec_run(
        self, g: CompiledGraph, rec: _RunRecord, max_steps: int
    ) -> None:
        with bind_trace_context(graph_id=rec.graph_id, run_id=rec.run_id, request_id=None):
            try:
                logger.info(
                    "run.exec.start",
                    extra={"event": "run.exec.start", "max_steps": max_steps},
                )

                node_idx = g.start_idx
                step = 0

                while step < max_steps:
                    if node_idx == g.end_idx:
                        rec.status = "succeeded"
                        self._broadcast(
                            rec,
                            {
                                "type": "status",
                                "run_id": rec.run_id,
                                "status": rec.status,
                            },
                        )
                        logger.info(
                            "run.succeeded",
                            extra={"event": "run.succeeded", "steps": step},
                        )
                        return

                    if node_idx == g.start_idx:
                        nxt = _select_next(g, node_idx, rec.state)
                        if nxt is None:
                            raise RuntimeError("'$start' has no valid outgoing edge")
                        node_idx = nxt
                        continue

                    node = g.nodes[node_idx]
                    tool_id = node.tool_id
                    if not tool_id:
                        raise RuntimeError(f"missing tool_id for node '{node.node_id}'")

                    tool = Tools.get(tool_id)
                    t0 = time.perf_counter()
                    patch = await tool(rec.state)
                    duration_ms = (time.perf_counter() - t0) * 1000
                    if patch:
                        rec.state.update(patch)

                    logger.info(
                        "node.executed",
                        extra={
                            "event": "node.executed",
                            "step": step,
                            "node_id": node.node_id,
                            "tool_id": tool_id,
                            "duration_ms": round(duration_ms, 3),
                            "patch_keys": sorted(patch.keys()) if patch else [],
                        },
                    )

                    evt = ExecutionEvent(
                        step=step, node_id=node.node_id, tool_id=tool_id
                    )
                    rec.log.append(evt)
                    self._broadcast(
                        rec,
                        {
                            "type": "event",
                            "run_id": rec.run_id,
                            "event": evt.model_dump(),
                        },
                    )

                    step += 1

                    nxt = _select_next(g, node_idx, rec.state)
                    if nxt is None:
                        raise RuntimeError(
                            f"no outgoing edge matched from '{node.node_id}'"
                        )
                    node_idx = nxt

                raise RuntimeError(f"max_steps exceeded ({max_steps})")

            except Exception as e:
                rec.status = "failed"
                rec.error = str(e)
                self._broadcast(
                    rec,
                    {
                        "type": "status",
                        "run_id": rec.run_id,
                        "status": rec.status,
                        "error": rec.error,
                    },
                )
                logger.exception(
                    "run.failed", extra={"event": "run.failed", "error": rec.error}
                )


def _compile_graph(graph_id: str, req: GraphCreateRequest) -> CompiledGraph:
    node_specs: list[_NodeSpec] = [
        _NodeSpec(node_id=START_NODE_ID, label=START_NODE_ID, tool_id=None),
        *[_NodeSpec(node_id=n.id, label=n.label, tool_id=n.tool_id) for n in req.nodes],
        _NodeSpec(node_id=END_NODE_ID, label=END_NODE_ID, tool_id=None),
    ]

    idx_of: dict[str, int] = {n.node_id: i for i, n in enumerate(node_specs)}
    start_idx = idx_of[START_NODE_ID]
    end_idx = idx_of[END_NODE_ID]

    outs: list[list[_EdgeSpec]] = [[] for _ in range(len(node_specs))]
    for e in req.edges:
        frm = idx_of[e.from_]
        to = idx_of[e.to]

        cond = None
        if e.cond is not None:
            cond = _CondSpec(
                path=tuple(p for p in e.cond.path.split(".") if p),
                op=e.cond.op,
                value=e.cond.value,
            )

        outs[frm].append(_EdgeSpec(to_idx=to, cond=cond, priority=int(e.priority)))

    edges: tuple[tuple[_EdgeSpec, ...], ...] = tuple(
        tuple(sorted(lst, key=lambda x: (-x.priority, 0 if x.cond is not None else 1)))
        for lst in outs
    )

    return CompiledGraph(
        graph_id=graph_id,
        nodes=tuple(node_specs),
        edges=edges,
        start_idx=start_idx,
        end_idx=end_idx,
    )


def _get_path(state: dict[str, Any], path: tuple[str, ...]) -> Any:
    cur: Any = state
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def _eval_cond(state: dict[str, Any], cond: _CondSpec) -> bool:
    v = _get_path(state, cond.path)
    op = cond.op

    if op == "exists":
        return v is not None
    if op == "truthy":
        return bool(v)

    rhs = cond.value
    if op == "eq":
        return v == rhs
    if op == "ne":
        return v != rhs

    if op in ("gt", "ge", "lt", "le"):
        if v is None:
            return False
        try:
            if op == "gt":
                return v > rhs
            if op == "ge":
                return v >= rhs
            if op == "lt":
                return v < rhs
            if op == "le":
                return v <= rhs
        except TypeError:
            return False

    if op == "contains":
        try:
            return rhs in v
        except TypeError:
            return False

    return False


def _select_next(g: CompiledGraph, from_idx: int, state: dict[str, Any]) -> int | None:
    candidates = g.edges[from_idx]

    default_to: int | None = None
    for e in candidates:
        if e.cond is None:
            default_to = e.to_idx
            continue
        if _eval_cond(state, e.cond):
            return e.to_idx

    return default_to


engine = Engine()
