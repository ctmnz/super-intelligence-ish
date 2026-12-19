# System Architecture & Infrastructure

This document explains the runtime infrastructure, codebase layout, persistence layer, real-time event streaming, and frontend architecture of the **Kanban Agents Software Factory**.

---

## 1. High-Level Architecture

The application runs as a single self-contained async Python process (FastAPI + Uvicorn) with zero external message broker or frontend build step required.

```mermaid
flowchart LR
    Browser["Browser UI (HTML / CSS / Vanilla JS)"]
    API["FastAPI REST Routers (/api/*)"]
    SSE["SSE Stream (/api/stream)"]
    Bus["In-Process EventBus (asyncio.Queue)"]
    DB[("SQLite WAL (data/factory.db)")]
    Orch["AgentOrchestrator (Background Pool Loop)"]
    Runner["TaskExecutionRunner (LangGraph StateGraph)"]
    Deep["Deep Agent (create_deep_agent)"]
    Backend["NormalizedLocalShell / Filesystem Backend"]
    Git["Git Repository Workspace"]
    LLM["Local Inference Server (Ollama / llama.cpp / vLLM)"]

    Browser -- "REST JSON" --> API
    SSE -- "Server-Sent Events" --> Browser
    API --> DB
    API --> Bus
    API -- "notify()" --> Orch
    Bus --> SSE
    Orch -- "Atomic BEGIN IMMEDIATE claim" --> DB
    Orch -- "asyncio.Task per agent" --> Runner
    Runner --> Deep
    Deep --> Backend
    Backend --> Git
    Deep -- "Tool-calling chat completions" --> LLM
    Runner -- "Activity, Pulse, Plan, Logs" --> DB
    Runner -- "Live updates" --> Bus
```

---

## 2. Technology Stack

| Layer | Technology | Role |
|---|---|---|
| **Web Server & API** | Python 3.11+, FastAPI, Uvicorn | Async REST API, SSE streaming, static asset serving, lifespan management |
| **Database** | SQLite 3 (`aiosqlite`, WAL mode) | Durable storage for projects, tasks, subtask plans, agents, and execution logs |
| **Agent Orchestration** | LangGraph (`StateGraph`) | Deterministic multi-phase task pipeline (`prepare_workspace → execute_deep_agent → run_verification → finalize_task / handle_failure`) |
| **Autonomous Worker** | LangChain + Deep Agents (`deepagents`) | Tool-calling autonomous coding worker with filesystem and shell access |
| **Local Inference** | `langchain-ollama`, `langchain-openai`, `httpx` | Native Ollama adapter + OpenAI-compatible adapters for `llama.cpp` and `vLLM` + health/model probing |
| **Version Control** | Local `git` CLI via `asyncio.create_subprocess_exec` | Repo init/clone, status inspection, isolated `agent/*` branches, diffs, optional auto-commit, test execution |
| **Frontend** | Vanilla HTML5, CSS3, ES2020 JavaScript | Zero-build single-page Kanban board, drag-and-drop lanes, project manager, live agent telemetry & pulse monitors |

---

## 3. Repository Structure

```text
kanban-agents-board/
├── run.py                       # Uvicorn launcher (127.0.0.1:8000)
├── pyproject.toml               # Project metadata, dependencies, pytest config
├── requirements.txt             # Flat pip dependency list
├── data/                        # Runtime SQLite database (auto-created)
│   └── factory.db               # SQLite WAL database
├── workspaces/                  # Default root for auto-created project Git repos
├── docs/                        # Project documentation and tutorials
├── tests/
│   └── test_factory.py          # End-to-end, orchestration, pulse, bench, plan & loop tests
└── app/
    ├── main.py                  # FastAPI factory (create_app), lifespan startup/shutdown
    ├── config.py                # Environment-driven timeouts, thresholds, provider defaults
    ├── models.py                # Pydantic schemas and domain enums
    ├── database.py              # Async SQLite repository, migrations, atomic task claiming
    ├── events.py                # Async EventBus for SSE fan-out with safe heartbeats
    ├── services/
    │   ├── git_service.py       # Git clone/init/status/branch/diff/commit & test runner
    │   └── inference.py         # Ollama / llama.cpp / vLLM model builders & server prober
    ├── agents/
    │   ├── backends.py          # Path-normalizing Deep Agents filesystem & shell backends
    │   ├── tools.py             # Task-bound LangChain tools (plan, step, activity, lane, note)
    │   ├── runner.py            # LangGraph StateGraph + Deep Agent streaming & continuation
    │   └── orchestrator.py      # Async pool coordinator, stall watchdog, resume/restart control
    ├── routers/
    │   ├── projects.py          # Project CRUD, bench toggle, Git status/re-init
    │   ├── tasks.py             # Task CRUD, retry, resume, restart, execution logs
    │   ├── agents.py            # Agent CRUD, provider defaults, probe, toggle, resume, restart
    │   └── stream.py            # /api/stream SSE endpoint & /api/orchestrator/* controls
    ├── templates/
    │   └── index.html           # Single-page UI shell & modals
    └── static/
        ├── css/style.css        # Industrial dark-slate theme, pulse bars, plan checklists
        └── js/app.js            # Reactive frontend state, SSE client, drag-and-drop, tickers
```

---

## 4. Database Infrastructure (`SQLite`)

The database lives at `data/factory.db` (override via `FACTORY_DB_PATH`). It runs in **WAL mode** (`PRAGMA journal_mode = WAL`) with foreign keys enforced (`PRAGMA foreign_keys = ON`) so concurrent async reads from the API and writes from multiple parallel agents never block each other.

### Entity Relationship Diagram

```mermaid
erDiagram
    projects ||--o{ tasks : "contains"
    agents ||--o{ tasks : "assigned to"
    tasks ||--o{ task_logs : "records"

    projects {
        text id PK
        text name
        text description
        text repo_url
        text repo_path
        text default_branch
        text test_command
        int active "1=active, 0=benched"
        text ci_config "JSON CIConfig"
        text created_at
        text updated_at
    }

    agents {
        text id PK
        text name
        text role
        text provider "ollama | llama.cpp | vllm"
        text base_url
        text model_name
        text api_key
        text system_prompt
        real temperature
        int max_steps
        int allow_shell
        int enabled
        text status "idle | working | paused | error"
        text current_task_id
        text current_project_id
        text current_activity
        text last_error
        int tasks_completed
        int tasks_failed
        int total_runs
        int pulse_count
        text current_run_started_at
        text last_heartbeat
    }

    tasks {
        text id PK
        text project_id FK
        text title
        text description
        text lane "backlog | todo | processing | testing | done | failed"
        text priority "low | medium | high | critical"
        text assigned_agent_id FK
        text branch_name
        text plan_json "JSON list of TaskSubtask"
        text result_summary
        text error_message
        int position
        text started_at
        text completed_at
    }

    task_logs {
        int id PK
        text task_id FK
        text agent_id
        text level "info | action | tool | lane | test | error | success"
        text message
        text created_at
    }
```

### Automatic Schema Migrations
When `Database.initialize()` runs during FastAPI startup, it creates tables with `CREATE TABLE IF NOT EXISTS` and inspects `PRAGMA table_info(...)` to apply idempotent `ALTER TABLE` upgrades (such as `agents.pulse_count`, `projects.active`, and `tasks.plan_json`). Existing user databases upgrade cleanly with zero data loss.

### Atomic Task Claiming
To prevent two free agents from claiming the same task simultaneously, `Database.claim_next_assignment()` executes inside a SQLite `BEGIN IMMEDIATE` write transaction:
1. Selects one agent where `enabled = 1 AND status = 'idle'`, ordered by `total_runs ASC, updated_at ASC` (fair round-robin load balancing).
2. Selects one task joined to `projects` where `t.lane = 'todo' AND t.assigned_agent_id IS NULL AND p.active = 1`, ordered by priority (`critical > high > medium > low`), `position ASC`, `created_at ASC`.
3. Atomically transitions the agent to `working` (resetting `pulse_count = 1`) and the task to `processing` before committing.

---

## 5. Real-Time Event Streaming (SSE) & UI Sync

All state mutations publish structured JSON envelopes through `app/events.py` (`EventBus`):

```json
{
  "type": "task_updated",
  "timestamp": "2026-12-17T12:00:00.123456+00:00",
  "data": { "...full serialized TaskOut object..." }
}
```

### Key Reliability Guarantees
1. **Heartbeat-Safe Subscription**: `EventBus.subscribe(heartbeat_seconds=15.0)` handles timeouts internally around `queue.get()`, yielding `None` so `/api/stream` emits `: keepalive\n\n` without ever cancelling or closing the subscriber queue.
2. **Immediate Optimistic Rendering**: All browser mutations (`POST`/`PATCH`/`DELETE`) immediately merge the HTTP response into client `state` and re-render, rather than waiting solely on SSE.
3. **Timestamp Race Guard**: `upsertById()` checks `updated_at` timestamps so a slower HTTP creation response (`lane: "todo"`) can never overwrite a faster SSE claim event (`lane: "processing"`).
4. **Auto-Resync**: Reconnecting SSE (`onopen` after disconnect), returning to the browser tab (`visibilitychange`), or a 3-second fallback while disconnected triggers a full `loadInitialData()` refresh.

---

## 6. Startup Lifespan & Crash Recovery

In `app/main.py`, the FastAPI `lifespan` context manager guarantees clean bootstrapping and teardown:
1. **Startup**:
   - Initializes and migrates SQLite (`await active_db.initialize()`).
   - Starts `AgentOrchestrator`, which first runs `recover_interrupted_runs()` — any agent left in `working` and any task left in `processing`/`testing` from a prior abrupt kill/restart is safely reset (`agent → idle/paused`, `task → todo`) so work resumes cleanly.
2. **Shutdown**:
   - Stops the orchestrator dispatch loop and cancels/awaits all active agent `asyncio.Task` runs cleanly.
