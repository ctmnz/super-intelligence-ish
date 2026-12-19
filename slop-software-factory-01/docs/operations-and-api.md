# Operations, Configuration & API Reference

This reference covers environment configuration, the complete REST & SSE API surface, Git/CI-CD settings, automated testing, and troubleshooting.

---

## 1. Environment Variables (`app/config.py`)

All runtime behavior can be tuned with environment variables before starting `python run.py`:

| Variable | Default | Description |
|---|---|---|
| `FACTORY_DATA_DIR` | `./data` | Directory holding SQLite storage. |
| `FACTORY_DB_PATH` | `./data/factory.db` | Path to the SQLite database file. |
| `FACTORY_WORKSPACES_DIR` | `./workspaces` | Default parent directory for auto-created project Git repositories. |
| `FACTORY_POLL_INTERVAL` | `1.5` | Orchestrator background loop interval (seconds) when idle. |
| `FACTORY_AGENT_TIMEOUT` | `300` | Max seconds an agent may wait with zero streamed output from the local LLM before timing out. |
| `FACTORY_SHELL_TIMEOUT` | `120` | Max seconds for a single shell tool command or project `test_command`. |
| `FACTORY_QUIET_SECONDS` | `45` | Silence threshold (seconds since last pulse) before status turns `slow` / Quiet. |
| `FACTORY_STALL_SECONDS` | `120` | Silence threshold (seconds since last pulse) before status turns `stalled` / Hung. |
| `FACTORY_DEFAULT_MAX_STEPS` | `60` | Default `max_steps` for newly created agents. |
| `FACTORY_MIN_RECURSION_LIMIT` | `120` | Minimum LangGraph `recursion_limit` per execution round (actual limit is `max(120, max_steps * 4 + 20)`). |
| `FACTORY_MAX_AUTO_CONTINUATIONS` | `2` | Number of automatic fresh-context continuation rounds after `GraphRecursionError` (total rounds = `1 + value`). |
| `FACTORY_LOOP_REPEAT_THRESHOLD` | `4` | Consecutive identical `(tool_name, args)` calls before the loop detector stops the run early. |

Example launch with custom thresholds for a slower large local model:
```bash
FACTORY_QUIET_SECONDS=90 FACTORY_STALL_SECONDS=240 FACTORY_AGENT_TIMEOUT=600 python run.py
```

---

## 2. REST API Reference

Interactive OpenAPI documentation is also served live at **http://127.0.0.1:8000/docs**.

### Health & UI
| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Serves the single-page Kanban & Agent Management UI. |
| `GET` | `/health` | Returns `{"status": "ok"}`. |

### Projects (`/api/projects`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/projects` | List all projects with live `git_status`, `active` state, and per-lane `task_counts`. |
| `POST` | `/api/projects` | Create a project and initialize or clone its local Git repository. |
| `GET` | `/api/projects/{project_id}` | Fetch a single project with live Git status. |
| `PATCH` | `/api/projects/{project_id}` | Update project metadata, `test_command`, `active` state, or `ci_config`. |
| `POST` | `/api/projects/{project_id}/toggle` | Toggle a project between **Active** (`active=true`) and **On Bench** (`active=false`). |
| `DELETE` | `/api/projects/{project_id}` | Delete project and its tasks from SQLite (preserves local files on disk). |
| `GET` | `/api/projects/{project_id}/git-status` | Return current branch, HEAD commit SHA/message, dirty files, and remote URL. |
| `POST` | `/api/projects/{project_id}/init-repo` | Re-run Git initialization / verification on the project workspace. |

### Tasks (`/api/tasks`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/tasks?project_id=&lane=` | List tasks (optionally filtered by project and/or lane), including live agent pulse & `plan` subtasks. |
| `POST` | `/api/tasks` | Create a task; wakes orchestrator immediately if `lane == "todo"`. |
| `GET` | `/api/tasks/{task_id}` | Fetch full task details, subtask plan, and summary/error. |
| `PATCH` | `/api/tasks/{task_id}` | Update title, description, priority, position, or move lane manually. |
| `POST` | `/api/tasks/{task_id}/retry` | Move a non-active (`failed` / `done` / `backlog`) task back to `todo` for agent pickup. |
| `POST` | `/api/tasks/{task_id}/resume` | Cancel a hung/active run and resume from existing workspace files & subtask checklist. |
| `POST` | `/api/tasks/{task_id}/restart` | Cancel a hung/active run, clear the subtask plan, and restart fresh. |
| `DELETE` | `/api/tasks/{task_id}` | Delete a task and its execution logs. |
| `GET` | `/api/tasks/{task_id}/logs` | Fetch ordered execution logs (`info`, `action`, `tool`, `lane`, `test`, `error`, `success`). |

### Agents (`/api/agents`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/agents/providers` | Return default URLs and labels for `ollama`, `llama.cpp`, and `vllm`. |
| `POST` | `/api/agents/probe` | Probe a local inference endpoint (`provider`, `base_url`, `api_key`) and return latency + discovered models. |
| `GET` | `/api/agents` | List all agents with live `status`, `is_free`, `current_activity`, `pulse_count`, `idle_seconds`, and `pulse_state`. |
| `POST` | `/api/agents` | Add a local inference agent to the pool. |
| `GET` | `/api/agents/{agent_id}` | Get live telemetry for a single agent. |
| `PATCH` | `/api/agents/{agent_id}` | Update agent configuration (model, URL, prompt, `max_steps`, `allow_shell`, `enabled`, etc.). |
| `POST` | `/api/agents/{agent_id}/toggle` | Pause or enable an agent in the pool. |
| `POST` | `/api/agents/{agent_id}/resume` | Cancel the agent's hung run and resume its current task from existing progress. |
| `POST` | `/api/agents/{agent_id}/restart` | Cancel the agent's hung run and restart its current task from scratch. |
| `DELETE` | `/api/agents/{agent_id}` | Delete an agent (returns `409 Conflict` if actively `working`). |

### Orchestrator & Live Stream
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/orchestrator/status` | Live counts (`free_agents`, `busy_agents`, `queued_tasks`, `active_runs`, `stalled_agents`, thresholds). |
| `POST` | `/api/orchestrator/pause` | Pause automatic task claiming globally. |
| `POST` | `/api/orchestrator/resume` | Resume automatic task claiming and trigger immediate dispatch. |
| `POST` | `/api/orchestrator/dispatch` | Manually trigger a single dispatch cycle. |
| `GET` | `/api/stream` | Server-Sent Events (`text/event-stream`) pushing live updates with 15s keepalive heartbeats. |

### SSE Event Types
- `connected`
- `project_created`, `project_updated`, `project_deleted`
- `task_created`, `task_updated`, `task_deleted`, `task_log`
- `agent_created`, `agent_updated`, `agent_deleted`
- `orchestrator_updated`

---

## 3. Git & Future CI/CD Configuration (`CIConfig`)

Each project stores a `ci_config` JSON object:

```json
{
  "create_task_branch": true,
  "auto_commit": false,
  "ci_provider": "none",
  "webhook_url": ""
}
```

- **`create_task_branch`**: When `true` and the working tree is clean, creates `agent/<task-slug>-<id>` before the Deep Agent edits files. If uncommitted files are already present (e.g., from a concurrent task on the same repo), stays safely on the current branch to avoid clobbering edits.
- **`auto_commit`**: When `true`, stages and commits changes (`git add -A && git commit`) upon passing verification in `finalize_task`.
- **`ci_provider` / `webhook_url`**: Ready-to-extend configuration fields for triggering external CI pipelines (GitHub Actions, GitLab CI, Jenkins) in the next iteration.

---

## 4. Running the Automated Test Suite

The test suite in `tests/test_factory.py` uses temporary SQLite databases, real temporary Git repositories, and deterministic tool-calling test models — no running Ollama/vLLM server is required to run tests:

```bash
.venv/bin/pytest -v
```

Covered scenarios:
- Local provider adapters (`ChatOllama`, `ChatOpenAI` URL normalization for `llama.cpp` and `vLLM`)
- Full autonomous loop (`To Do → Processing → Testing → Done`) with real Git branching, `write_file`, test command execution, and auto-commit
- Failed test verification handling and `POST /api/tasks/{id}/retry`
- SSE `EventBus` survival across multiple keepalive heartbeats
- Hung-agent stall detection, `Resume` (preserving workspace + injecting `RESUMED EXECUTION`), and `Restart` (fresh run)
- Project benching (`active=false` skipped by orchestrator) and reactivation
- Live step-by-step subtask planning (`create_task_plan` / `update_plan_step`) and intermediate state broadcasts
- Workspace path normalization preventing nested duplicate host paths and blocking `..` traversal
- Automatic continuation across `GraphRecursionError` rounds
- Repetitive tool-call loop detector

---

## 5. Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| **Agent fails with connection error** | Local inference server is stopped or wrong port/URL. | Start Ollama/llama.cpp/vLLM and click **Ping** or **Test Connection & Discover Models** in the Agents tab. |
| **Agent loops or ignores tools** | Selected local model does not support tool calling, or `llama-server` / `vllm` was started without tool flags. | Switch to a tool-capable model (`qwen3:8b`, `qwen2.5-coder:7b+`), pass `--jinja` on `llama-server`, or `--enable-auto-tool-choice` on `vllm`. |
| **Agent turns `Quiet` / `Stalled` frequently** | Large prompt prefill on slow hardware, or multiple agents competing for one GPU. | Click **Resume Work** to continue from existing files; increase `OLLAMA_CONTEXT_LENGTH`, raise `FACTORY_STALL_SECONDS`, or reduce concurrent agents. |
| **Task stays in `To Do` and isn't picked up** | Check: (1) Parent project is **On Bench**, (2) **Auto-Dispatch PAUSED** in top bar, (3) No agent is **Free (Idle)** / enabled. | Activate the project, resume Auto-Dispatch, or enable/add an agent. |
| **Server crashed while an agent was working** | Process killed mid-run. | Restart `python run.py` — startup `recover_interrupted_runs()` automatically frees stuck agents and requeues interrupted tasks to `To Do`. |
| **UI changes don't appear after an upgrade** | Browser cached old static JS/CSS or `run.py` was not restarted. | Restart `python run.py` and refresh the browser tab (`Cmd+Shift+R` / `Ctrl+Shift+R`). |
