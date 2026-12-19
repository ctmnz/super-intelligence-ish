# Agent Orchestration & Execution Processes

This document explains every process inside the multi-agent orchestration engine — from how tasks wait in Kanban lanes to how LangGraph, Deep Agents, Git workspaces, live pulse monitors, and recovery controls work together.

---

## 1. Kanban Lane Lifecycle

Every task belongs to a **Project** and moves through six Kanban lanes:

```mermaid
stateDiagram-v2
    [*] --> backlog : Created in Backlog
    [*] --> todo : Created in To Do
    backlog --> todo : User drags card to To Do
    todo --> processing : Free agent claims task (only if Project is Active)
    processing --> testing : Deep Agent completes implementation
    testing --> done : Verification & test_command pass
    processing --> failed : Error / Timeout / Loop detected
    testing --> failed : test_command failed
    failed --> todo : User clicks Retry or drags to To Do
    processing --> processing : User clicks Resume / Restart
    testing --> processing : User clicks Resume / Restart
```

| Lane | Auto-Picked by Agents? | Purpose |
|---|---|---|
| **Backlog** | No | Staging area for ideas and unrefined tasks. |
| **To Do** | Yes (if parent Project is **Active**) | Agent pickup queue, ordered by priority (`critical → high → medium → low`) then position/creation time. |
| **Processing** | Active run | Assigned agent is preparing the Git branch, planning subtasks, and implementing code. |
| **Testing** | Active run | Agent is inspecting `git diff` and running the project's configured `test_command`. |
| **Done** | Terminal | Completed, verified, and optionally auto-committed. |
| **Failed** | Terminal (retryable) | Execution, inference, loop detection, or tests failed; error details are visible on the card and inspector. |

### Project Benching (Deactivating a Project)
Each Project has an `active` flag (`true` = **Active**, `false` = **On Bench**):
- **Benched projects are skipped** by `claim_next_assignment()` (`WHERE p.active = 1`). Tasks in `To Do` under a benched project display an `On Bench` / `Paused (Benched)` indicator and are excluded from the dispatchable queue count.
- **Reactivating a project** immediately calls `orchestrator.notify()`, waking free agents to claim its queued `To Do` tasks.
- Benching a project does not delete its repository or tasks; any agent already mid-run finishes or can be manually controlled.

---

## 2. Background Orchestrator Loop (`app/agents/orchestrator.py`)

`AgentOrchestrator` runs an asynchronous background loop (`_dispatch_loop`) that wakes either immediately via `orchestrator.notify()` (when a task is created/moved to `To Do`, an agent is added/enabled, or a project is reactivated) or on a periodic poll (`FACTORY_POLL_INTERVAL`, default `1.5s`).

On every cycle:
1. **`dispatch_once()`**: While the orchestrator is not paused, loops `db.claim_next_assignment()` until either no free agents or no active-project `To Do` tasks remain.
2. **Concurrent execution**: Each claimed `(agent, task)` spawns its own independent `asyncio.Task` keyed by `(task_id → (run_id, asyncio.Task))`, allowing **multiple agents to work in parallel** across projects.
3. **`_check_pulse_health()`**: Watchdog checks all `working` agents; whenever an agent crosses a pulse threshold (`pulsing → slow → stalled`), broadcasts `agent_updated` + `task_updated` and logs a stall alert to `task_logs`.
4. **Guaranteed release**: When an execution task ends (success, failure, or unhandled exception), its `finally:` block releases the agent back to `idle` (or `paused` if disabled while working), updates `tasks_completed` / `tasks_failed`, broadcasts SSE updates, and calls `notify()` so the freed agent immediately picks up the next queued task.

---

## 3. LangGraph Execution State Machine (`app/agents/runner.py`)

Each claimed task executes a compiled LangGraph `StateGraph(FactoryTaskState)`:

```mermaid
flowchart TD
    START([START]) --> PREP[prepare_workspace]
    PREP -- "ok" --> EXEC[execute_deep_agent]
    PREP -- "error" --> FAIL[handle_failure]
    EXEC -- "ok" --> VERIFY[run_verification]
    EXEC -- "error" --> FAIL
    VERIFY -- "tests pass" --> FINAL[finalize_task]
    VERIFY -- "tests fail / error" --> FAIL
    FINAL --> END([END])
    FAIL --> END
```

### Node-by-Node Breakdown

1. **`prepare_workspace`**:
   - Ensures the project's Git repository exists (clones `repo_url` or runs `git init` with initial `README.md` commit).
   - If `ci_config.create_task_branch` is enabled and the working tree is clean, creates/checks out an isolated branch `agent/<slug>-<short_id>`.
   - Transitions the task into `processing` with `branch_name` recorded.
   - On fresh runs (empty plan), seeds a baseline plan step (`"Inspect repository & create step-by-step plan"`) so the Kanban card shows immediate checklist visibility.
2. **`execute_deep_agent`**:
   - Instantiates the local inference `BaseChatModel` (`ChatOllama` or `ChatOpenAI`) via `app/services/inference.py`.
   - Creates a **Deep Agent** (`create_deep_agent`) wired with:
     - **Path-normalized workspace backend**: `NormalizedLocalShellBackend` (if `allow_shell=True`) or `NormalizedFilesystemBackend` (read/write only, no shell).
     - **Board-bound LangChain tools** (`app/agents/tools.py`).
     - **System prompt**: Agent name/role + Software Factory workflow rules (mandatory planning, tool efficiency, path rules) + custom agent prompt.
   - Streams execution using `stream_mode=["messages", "updates"]` with per-step timeouts, live token pulses, loop detection, and automatic continuation on `GraphRecursionError`.
3. **`run_verification`**:
   - Moves the task into the `testing` lane (if not already there).
   - Collects `git status --short` and `git diff --stat` into the task log.
   - If the project defines a `test_command` (e.g. `pytest -q`, `npm test`), runs it inside `repo_path` with `SHELL_EXEC_TIMEOUT`. A non-zero exit code routes to `handle_failure`.
4. **`finalize_task`**:
   - Finalizes the subtask checklist (marks any active `in_progress` step `completed`, or synthesizes a 3-step lifecycle summary if the model skipped calling `create_task_plan`).
   - If `ci_config.auto_commit` is enabled, stages and commits all workspace changes with message `[Agent: <name>] <task title>`.
   - Writes `result_summary` (agent summary + diff + commit info), transitions the task to `done`, and refreshes project counts.
5. **`handle_failure`**:
   - Marks any currently `in_progress` subtask as `failed` so the user can see which step broke.
   - Transitions the task to `failed` with full `error_message` and logs the error.

---

## 4. Deep Agent Tools & Step-by-Step Subtask Plans

Every Deep Agent worker receives both its built-in workspace tools (`ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep`, plus `execute` when `allow_shell=True`) and five board-bound tools from `app/agents/tools.py`:

| Tool | Purpose | Live Side Effects |
|---|---|---|
| `create_task_plan(steps: list[str])` | Registers a 3–6 step execution plan before coding. Sets step 1 to `in_progress` and the rest to `pending`. | Persists `tasks.plan_json`, updates agent activity to `Step 1/N`, pushes `task_updated` & `agent_updated` via SSE. |
| `update_plan_step(step_number, status, note)` | Marks a subtask `pending`, `in_progress`, `completed`, or `failed`. Automatically advances the next `pending` step to `in_progress` upon completion. | Persists `tasks.plan_json`, updates Kanban card progress bar & checklist live, logs subtask progress. |
| `report_activity(status_text)` | Updates the agent's short live status banner for major phase changes. | Updates `agents.current_activity`, increments pulse count, logs action. |
| `move_task_lane(lane, reason)` | Explicitly moves the task across `processing`, `testing`, or `done`. | Transitions lane in SQLite, logs transition, pushes `task_updated`. |
| `record_task_note(note)` | Appends engineering notes to the task's execution log. | Persists to `task_logs`, streams to open Task Inspector. |

---

## 5. Workspace Path Normalization (`app/agents/backends.py`)

Deep Agents runs filesystem backends in `virtual_mode=True`, where `/` maps to the project's `repo_path`. Local LLMs occasionally pass the full host path (e.g. after running `pwd` in shell), which in standard `FilesystemBackend` would create duplicated nested directories like `/path/to/repo/path/to/repo/file.html`.

`NormalizedFilesystemBackend` and `NormalizedLocalShellBackend` override `_resolve_path(key)` using `normalize_workspace_key()`:
- Collects both raw and symlink-resolved `root_dir` prefixes (handling macOS `/var → /private/var`).
- Repeatedly strips any redundant host prefix (with or without leading `/` or `./`, even if doubled).
- Delegates to `super()._resolve_path(...)` so all built-in security guards (blocking `..`, `~`, symlink loops, and escapes outside `root_dir`) remain strictly enforced.

---

## 6. Work Pulse, Stall Detection & Manual Resume / Restart

### Live Pulse Mechanism
1. **Token-level streaming pulses**: While the local LLM streams chunks (`mode == "messages"`), the runner throttles heartbeat updates to every `1.5s`, calling `db.record_agent_pulse()` (incrementing `pulse_count` and refreshing `last_heartbeat`) and pushing `agent_updated` over SSE.
2. **Tool-level pulses**: Every tool invocation and tool completion also increments `pulse_count` and refreshes `last_heartbeat`.
3. **Pulse health states** (evaluated both server-side in `compute_pulse_telemetry` and client-side every second):
   - **Pulsing** (green animated bars): `< 45s` since last heartbeat (`FACTORY_QUIET_SECONDS`).
   - **Quiet / Slow** (amber slow bars): `45s – 119s` since last heartbeat.
   - **Stalled / Hung** (red static alert): `>= 120s` since last heartbeat (`FACTORY_STALL_SECONDS`).

### Race-Safe Resume vs. Restart
When an agent appears hung or slow, the user can intervene from the Kanban card, Task Inspector modal, or Agent Management card:

- **Resume Work** (`POST /api/agents/{id}/resume` or `POST /api/tasks/{id}/resume`):
  1. Records the current `run_id` in `_controlled_cancels` so the cancelled task's `finally:` block will NOT falsely release the agent or increment `tasks_failed`.
  2. Cancels and awaits the hung `asyncio.Task`.
  3. Preserves all files already written on disk AND the task's `plan_json` checklist.
  4. Re-launches the LangGraph runner with `resume_mode=True`, injecting the existing subtask checklist (`[x]` done vs `[ ]` remaining) and the last 12 task log lines into the prompt so the agent continues where it stopped.
- **Restart Task** (`POST /api/agents/{id}/restart` or `POST /api/tasks/{id}/restart`):
  1. Cleanly cancels the hung `asyncio.Task` without counting a failure.
  2. Clears `plan_json = '[]'` and `error_message = ''`.
  3. Starts a completely fresh run from step 1.

---

## 7. Preventing Recursion Limits & Tool Loops

Multi-file coding tasks on local models can require dozens of tool calls, and each Deep Agent tool turn uses 2–4 LangGraph graph supersteps. Three layered protections prevent unexpected `GraphRecursionError` failures:

1. **Generous Step Scaling**:
   - `recursion_limit = max(FACTORY_MIN_RECURSION_LIMIT, max_steps * 4 + 20)` (minimum `120` supersteps; default `max_steps=60` gives `260` supersteps per round).
   - System prompt explicitly discourages unnecessary `report_activity` calls before individual file writes and discourages re-reading freshly written files one by one.
2. **Automatic Continuation Rounds** (`FACTORY_MAX_AUTO_CONTINUATIONS`, default `2` → up to 3 rounds total):
   - If a round hits `GraphRecursionError` while making genuine progress, the runner catches it, builds a fresh continuation prompt containing `git status` + the current subtask checklist, and automatically continues in a clean context window.
   - If the final round still reaches the budget after modifying workspace files, it gracefully proceeds to `run_verification` instead of discarding completed work.
3. **Repetitive Tool-Call Loop Detector** (`FACTORY_LOOP_REPEAT_THRESHOLD`, default `4`):
   - Tracks a sliding window of canonical `(tool_name, json_args)` signatures.
   - If an agent invokes the exact same tool with identical arguments 4 consecutive times, execution halts immediately with `"Detected repetitive tool-call loop..."` instead of burning through all continuation rounds.
