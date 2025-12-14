from __future__ import annotations

import logging
import logging.config
import os
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, cast
from zoneinfo import ZoneInfo

try:
    _IST = ZoneInfo("Asia/Kolkata")
except Exception:
    _IST = timezone(timedelta(hours=5, minutes=30), name="IST")
_UNSET = object()

graph_id_var: ContextVar[str | None] = ContextVar("graph_id", default=None)
run_id_var: ContextVar[str | None] = ContextVar("run_id", default=None)
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def new_request_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def bind_trace_context(
    *,
    graph_id: str | None | object = _UNSET,
    run_id: str | None | object = _UNSET,
    request_id: str | None | object = _UNSET,
) -> Iterator[None]:
    tokens: list[tuple[ContextVar[str | None], Any]] = []
    try:
        if graph_id is not _UNSET:
            tokens.append(
                (graph_id_var, graph_id_var.set(cast(str | None, graph_id)))
            )
        if run_id is not _UNSET:
            tokens.append((run_id_var, run_id_var.set(cast(str | None, run_id))))
        if request_id is not _UNSET:
            tokens.append(
                (request_id_var, request_id_var.set(cast(str | None, request_id)))
            )
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class TraceContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "graph_id"):
            setattr(record, "graph_id", graph_id_var.get())
        if not hasattr(record, "run_id"):
            setattr(record, "run_id", run_id_var.get())
        if not hasattr(record, "request_id"):
            setattr(record, "request_id", request_id_var.get())
        return True


class LevelRangeFilter(logging.Filter):
    def __init__(self, *, min_level: int, max_level: int | None = None) -> None:
        super().__init__()
        self._min_level = min_level
        self._max_level = max_level

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < self._min_level:
            return False
        if self._max_level is not None and record.levelno > self._max_level:
            return False
        return True


class TextFormatter(logging.Formatter):
    _reserved = {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
    }

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=_IST).isoformat(
            timespec="milliseconds"
        )
        msg = record.getMessage()

        trace = []
        graph_id = getattr(record, "graph_id", None)
        run_id = getattr(record, "run_id", None)
        request_id = getattr(record, "request_id", None)
        if request_id:
            trace.append(f"request_id={request_id}")
        if graph_id:
            trace.append(f"graph_id={graph_id}")
        if run_id:
            trace.append(f"run_id={run_id}")

        extra_parts: list[str] = []
        for k, v in record.__dict__.items():
            if k in self._reserved or k.startswith("_"):
                continue
            if k in {"graph_id", "run_id", "request_id"}:
                continue
            extra_parts.append(f"{k}={_fmt_value(v)}")
        extra_parts.sort()

        head = f"{ts} {record.levelname} {record.name}"
        tail = " ".join([*trace, *extra_parts]).strip()
        line = f"{head} {msg}"
        if tail:
            line = f"{line} {tail}"

        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def _fmt_value(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if not s:
        return '""'
    if any(c.isspace() for c in s) or any(c in s for c in ['"', "=", "\\"]):
        return repr(s)
    return s


def configure_logging(*, level: str | None = None) -> None:
    logging.config.dictConfig(build_logging_config(level=level))


def build_logging_config(*, level: str | None = None) -> dict[str, Any]:
    lvl = (level or os.getenv("LOG_LEVEL", "INFO")).upper()
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "trace": {"()": "app.observability.TraceContextFilter"},
            "stdout_levels": {
                "()": "app.observability.LevelRangeFilter",
                "min_level": 0,
                "max_level": 29,
            },
            "stderr_levels": {
                "()": "app.observability.LevelRangeFilter",
                "min_level": 30,
            },
        },
        "formatters": {
            "text": {"()": "app.observability.TextFormatter"},
        },
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler",
                "level": lvl,
                "formatter": "text",
                "filters": ["trace", "stdout_levels"],
                "stream": "ext://sys.stdout",
            },
            "stderr": {
                "class": "logging.StreamHandler",
                "level": lvl,
                "formatter": "text",
                "filters": ["trace", "stderr_levels"],
                "stream": "ext://sys.stderr",
            }
        },
        "root": {"level": lvl, "handlers": ["stdout", "stderr"]},
        "loggers": {
            "uvicorn": {"level": lvl, "handlers": [], "propagate": True},
            "uvicorn.error": {"level": lvl, "handlers": [], "propagate": True},
            "uvicorn.access": {"level": lvl, "handlers": [], "propagate": True},
        },
    }


def uvicorn_log_config(*, level: str | None = None) -> dict[str, Any]:
    return build_logging_config(level=level)
