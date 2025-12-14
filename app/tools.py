from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable, ClassVar

from openai import AsyncOpenAI

from app.settings import get_settings

ToolFn = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

logger = logging.getLogger("app.tools")


class Tools:
    registry: ClassVar[dict[str, ToolFn]] = {}
    _client: ClassVar[AsyncOpenAI | None] = None

    @classmethod
    def register(cls, tool_id: str) -> Callable[[ToolFn], ToolFn]:
        tool_id = tool_id.strip()
        if not tool_id:
            raise ValueError("tool_id cannot be empty")

        def deco(fn: ToolFn) -> ToolFn:
            if tool_id in cls.registry:
                raise ValueError(f"tool already registered: {tool_id}")
            cls.registry[tool_id] = fn
            return fn

        return deco

    @classmethod
    def get(cls, tool_id: str) -> ToolFn:
        try:
            return cls.registry[tool_id]
        except KeyError as e:
            raise KeyError(f"unknown tool_id: {tool_id}") from e

    @classmethod
    def tool_ids(cls) -> set[str]:
        return set(cls.registry.keys())

    @classmethod
    def client(cls) -> AsyncOpenAI:
        if cls._client is None:
            settings = get_settings()
            cls._client = AsyncOpenAI(
                base_url=str(settings.ollama_base_url),
                api_key=settings.ollama_api_key,
            )
        return cls._client


def _split_into_chunks(text: str, max_chars: int) -> list[str]:
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paras:
        return [text.strip()] if text.strip() else []

    chunks: list[str] = []
    buf: list[str] = []
    size = 0

    for p in paras:
        add = len(p) + (2 if buf else 0)
        if buf and size + add > max_chars:
            chunks.append("\n\n".join(buf))
            buf = [p]
            size = len(p)
        else:
            if buf:
                size += 2
            buf.append(p)
            size += len(p)

    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


async def _chat(system: str, user: str) -> str:
    model = get_settings().ollama_model
    t0 = time.perf_counter()
    resp = await Tools.client().chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        temperature=0.2,
    )
    logger.debug(
        "llm.chat.completed",
        extra={
            "event": "llm.chat.completed",
            "model": model,
            "system_len": len(system),
            "user_len": len(user),
            "duration_ms": round((time.perf_counter() - t0) * 1000, 3),
        },
    )
    return (resp.choices[0].message.content or "").strip()


@Tools.register("split_text")
async def split_text(state: dict[str, Any]) -> dict[str, Any]:
    text = str(state.get("text", ""))
    max_chars = int(state.get("chunk_size_chars", 1600))
    chunks = _split_into_chunks(text, max_chars=max_chars)
    return {"chunks": chunks}


@Tools.register("summarize_chunks")
async def summarize_chunks(state: dict[str, Any]) -> dict[str, Any]:
    chunks = state.get("chunks")
    if not isinstance(chunks, list) or not all(isinstance(c, str) for c in chunks):
        raise ValueError("state.chunks must be a list[str]")

    system = "Summarize the user's text chunk in a concise, factual way."

    out: list[str] = []
    for c in chunks:
        s = await _chat(system, c)
        out.append(s)

    return {"chunk_summaries": out}


@Tools.register("merge_summaries")
async def merge_summaries(state: dict[str, Any]) -> dict[str, Any]:
    parts = state.get("chunk_summaries")
    if not isinstance(parts, list) or not all(isinstance(p, str) for p in parts):
        raise ValueError("state.chunk_summaries must be a list[str]")

    system = (
        "Merge multiple partial summaries into one coherent summary. Keep it concise."
    )
    user = "\n\n".join(f"- {p}" for p in parts)
    merged = await _chat(system, user)

    return {"summary": merged, "summary_len": len(merged)}


@Tools.register("refine_summary")
async def refine_summary(state: dict[str, Any]) -> dict[str, Any]:
    summary = state.get("summary")
    if not isinstance(summary, str):
        raise ValueError("state.summary must be a string")

    max_len = int(state.get("summary_max_len", 700))

    system = (
        "Refine the summary to be shorter and clearer while preserving all important points. "
        "If it is already short, improve clarity without adding length."
    )
    user = f"Max length target (characters): {max_len}\n\n{summary}"
    refined = await _chat(system, user)

    return {"summary": refined, "summary_len": len(refined)}
