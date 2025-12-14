from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

START_NODE_ID: str = "$start"
END_NODE_ID: str = "$end"


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, description="Dot-path in state, e.g. summary_len")
    op: Literal["eq", "ne", "gt", "ge", "lt", "le", "contains", "exists", "truthy"]
    value: Any | None = None

    @field_validator("path")
    @classmethod
    def _path_not_reserved(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("cond.path must be non-empty")
        if v.startswith("$"):
            raise ValueError("cond.path cannot start with '$'")
        return v


class GraphEdgeIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    from_: str = Field(alias="from", min_length=1)
    to: str = Field(min_length=1)
    cond: Condition | None = None
    priority: int = 0

    @field_validator("from_", "to")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("node id cannot be empty")
        return v


class GraphNodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    tool_id: str = Field(min_length=1)

    @field_validator("id", "label", "tool_id")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("value cannot be empty")
        return v

    @field_validator("id")
    @classmethod
    def _no_reserved_ids(cls, v: str) -> str:
        if v in (START_NODE_ID, END_NODE_ID):
            raise ValueError(f"'{v}' is reserved")
        return v


class GraphCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[GraphNodeIn] = Field(min_length=1)
    edges: list[GraphEdgeIn] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_all(self, info: ValidationInfo) -> "GraphCreateRequest":
        tool_ids: set[str] = (
            set(info.context.get("tool_ids", set())) if info.context else set()
        )
        if not tool_ids:
            raise ValueError("tool registry is empty")

        node_ids = [n.id for n in self.nodes]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("nodes.id must be unique")

        missing_tools = sorted({n.tool_id for n in self.nodes} - tool_ids)
        if missing_tools:
            raise ValueError(f"unknown tool_id(s): {', '.join(missing_tools)}")

        known = set(node_ids) | {START_NODE_ID, END_NODE_ID}
        has_start_edge = any(e.from_ == START_NODE_ID for e in self.edges)
        has_end_edge = any(e.to == END_NODE_ID for e in self.edges)
        if not has_start_edge or not has_end_edge:
            raise ValueError(
                "edges must include '$start' as a from-node and '$end' as a to-node"
            )

        for e in self.edges:
            if e.from_ not in known:
                raise ValueError(f"edge.from '{e.from_}' is not a known node id")
            if e.to not in known:
                raise ValueError(f"edge.to '{e.to}' is not a known node id")
            if e.from_ == END_NODE_ID:
                raise ValueError("no outgoing edges allowed from '$end'")
            if e.to == START_NODE_ID:
                raise ValueError("no incoming edges allowed to '$start'")

        by_from: dict[str, list[GraphEdgeIn]] = {}
        for e in self.edges:
            by_from.setdefault(e.from_, []).append(e)

        for frm, outs in by_from.items():
            defaults = sum(1 for e in outs if e.cond is None)
            if defaults > 1:
                raise ValueError(f"multiple default edges from '{frm}'")

        # Reachability: every node reachable from start must be able to reach end (ignoring conditions).
        adj: dict[str, set[str]] = {nid: set() for nid in known}
        for e in self.edges:
            adj[e.from_].add(e.to)

        reachable = _reachable_from(adj, START_NODE_ID)
        rev_adj = _reverse_adj(adj)
        can_reach_end = _reachable_from(rev_adj, END_NODE_ID)

        bad = sorted([n for n in reachable if n not in can_reach_end])
        if bad:
            raise ValueError(
                f"these nodes can be entered but can never reach '$end': {', '.join(bad)}"
            )

        return self


class GraphCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graph_id: str


class GraphRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graph_id: str = Field(min_length=1)
    state: dict[str, Any] = Field(default_factory=dict)
    max_steps: int = Field(default=200, ge=1, le=10_000)


class GraphRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str


class ExecutionEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: int
    node_id: str
    tool_id: str | None


class GraphStateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: Literal["running", "succeeded", "failed"]
    state: dict[str, Any]
    log: list[ExecutionEvent]
    error: str | None = None


def _reverse_adj(adj: dict[str, set[str]]) -> dict[str, set[str]]:
    r: dict[str, set[str]] = {k: set() for k in adj}
    for a, outs in adj.items():
        for b in outs:
            r[b].add(a)
    return r


def _reachable_from(adj: dict[str, set[str]], src: str) -> set[str]:
    seen: set[str] = set()
    stack: list[str] = [src]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(adj.get(n, ()))
    return seen
