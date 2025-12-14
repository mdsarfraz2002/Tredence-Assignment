## Workflow engine (tiny + practical)

This is a small FastAPI service that lets you:
- Create a directed workflow graph (nodes + edges)
- Run it with an initial `state` dict
- Watch execution events (HTTP poll or WebSocket)

It’s intentionally simple: everything runs in-memory and the “tools” are just Python async functions.

## How to run

### 1) Install deps

This repo uses `uv` (there’s a `uv.lock` here).

```bash
uv sync
```

If you don’t use `uv`, install from `pyproject.toml` with your usual tooling.

### 2) Set env vars

Required:
- `APP_ENV`: `development` or `production` (defaults to `development`)
- `OLLAMA_BASE_URL`: must end with `/v1` (example: `http://localhost:11434/v1`)
- `OLLAMA_API_KEY`: any non-empty string (Ollama commonly uses `ollama`)
- `OLLAMA_MODEL`: example: `granite4:350m`

Optional:
- `LOG_LEVEL`: `DEBUG|INFO|WARNING|ERROR|CRITICAL` (default: `INFO`)
- `PORT`: Uvicorn port (default: `8000`)

Example `.env`:

```env
APP_ENV=development
LOG_LEVEL=INFO
OLLAMA_BASE_URL=http://localhost:11434/v1
OLLAMA_API_KEY=ollama
OLLAMA_MODEL=granite4:350m
PORT=8000
```

### 3) Start the server

Development (auto reload, binds to localhost):
```bash
python3 main.py
```

Production (no reload, binds to 0.0.0.0, 4 workers):
```bash
APP_ENV=production python3 main.py
```

## What this workflow engine supports

### Graph model

- Nodes have: `id`, `label`, `tool_id`
- Edges have: `from`, `to`, optional `cond`, and `priority`
- Reserved node ids: `$start`, `$end`
- Validation catches common mistakes (unknown node ids, missing start/end edges, duplicate default edges, etc.)

Condition operators:
- `eq`, `ne`, `gt`, `ge`, `lt`, `le`
- `contains`
- `exists`
- `truthy`

### Execution model

- Each node calls a registered tool: `tool(state) -> patch`
- Returned `patch` is merged into `state`
- Execution emits events like: `step`, `node_id`, `tool_id`
- Runs stop when they reach `$end` or hit `max_steps`
- Runs and graphs are stored in memory (restart = everything gone)

### Built-in tools

In `app/tools.py`:
- `split_text`
- `summarize_chunks`
- `merge_summaries`
- `refine_summary`

### API surface

- `POST /graph/create` → returns `graph_id`
- `POST /graph/run` → returns `run_id`
- `GET /graph/state/{run_id}` → current status + state + event log
- `WS /graph/ws/{run_id}` → snapshot + live stream of events/status

### Logging + tracing

Logs are plain text and include:
- `ts` (IST timestamp)
- `graph_id`, `run_id`, `request_id` (when available)

They go to:
- stdout for `DEBUG`/`INFO`
- stderr for `WARNING`/`ERROR`/`CRITICAL`

You can pass these headers to help correlate logs end-to-end:
- `X-Request-ID`
- `X-Graph-ID`
- `X-Run-ID`

## What I’d improve with more time

- Persistence: store graphs/runs in SQLite or Postgres instead of RAM.
- Concurrency controls: per-run cancellation, pause/resume, backpressure for WebSocket subscribers.
- Better tool system: timeouts, retries, structured tool errors, and a safer “sandbox” boundary.
- Observability: metrics (Prometheus), OpenTelemetry traces, better event schemas, sampling.
- Security: auth, rate limiting, request size limits, and CORS policy depending on use case.
- UI/dev experience: a small web page to build graphs, run them, and watch logs without writing curl calls.
