# Agent Teams Guide (Composition, Parallel Execution & Collaboration)

**Agent Teams** sit one abstraction level above individual agents, letting you group multiple local inference agents into a coordinated squad that splits tasks into subtasks, works **in parallel**, shares a live **Team Collaboration Board**, and actively **helps each other**.

---

## 1. Coordination Modes

When creating or editing an Agent Team in the **Teams** tab, choose one of three coordination modes:

| Mode | How Teammates Work Together | Best For |
|---|---|---|
| **`parallel_swarm`** *(Default)* | The Team Lead breaks the task into non-overlapping subtasks assigned to teammates via `create_team_plan`. Teammates then run **concurrently** (`asyncio.gather`, bounded by `max_parallel`) inside the shared Git workspace, sharing progress and asking each other for help via the Team Board. | Multi-file features (e.g. Frontend + Backend + Tests built simultaneously). |
| **`lead_delegate`** | The Team Lead drives the overall plan and dynamically calls `delegate_subtask_to_teammate(teammate_name, instructions)` to dispatch isolated workstreams to specific specialists and integrate their outputs. | Complex tasks needing dynamic orchestration and iterative review by a lead. |
| **`pipeline`** | Teammates execute in their configured roster order (`0 → 1 → 2...`), each reading the previous teammate's Team Board handoff and building on or reviewing their work. | Staged workflows (e.g. Architect → Implementer → QA/Reviewer). |

---

## 2. Step-by-Step: Creating and Using an Agent Team in the Web Console

1. **Create at least 2 local agents** in the **Agents** tab (e.g., `BackendBot` and `FrontendBot` — they can use the same Ollama/vLLM server or different local models/endpoints).
2. Switch to the **Teams** tab and click **+ Create Agent Team**.
3. Configure the team:
   - **Team Name**: e.g. `Full-Stack Squad`
   - **Max Parallel Agents**: e.g. `2` or `3` (controls how many teammates execute simultaneously — tune to your GPU/RAM capacity).
   - **Coordination Mode**: `Parallel Swarm` (recommended), `Lead Delegate`, or `Pipeline`.
   - **Team Composition**:
     - Check each agent you want in the team.
     - Customize each member's **Team Role** (e.g. `Backend Lead`, `Frontend Specialist`, `QA Engineer`).
     - Pick one member as the **Lead** (`★ Lead`) using the radio button.
     - Use **↑ / ↓** buttons to order members (used as stage order in `Pipeline` mode).
   - **Shared Team Instructions**: Optional coding standards or collaboration conventions injected into every member's prompt.
   - Keep **Team Enabled** checked and click **Save Team**.
4. **Assign a Task to the Team**:
   - Click **+ New Task** on the Kanban Board.
   - Under **Execution Target**, either pick your specific team (`Team: Full-Stack Squad (2 agents)`) or leave **Auto** (the orchestrator automatically dispatches ready teams first, falling back to single free agents when teams are busy).
5. **Watch Parallel Collaboration Live**:
   - On the **Kanban card**: see the cyan `Team: Full-Stack Squad` badge and the **Subtasks Plan** with per-subtask teammate tags (`[BackendBot]`, `[FrontendBot]`) updating live as they work in parallel.
   - On the **Teams** tab: watch every teammate's live status dot and current activity snippet inside the team card.
   - Inside the **Task Inspector modal**: watch the live **Team Collaboration Board** showing every `plan`, `update`, `help_request`, `help_response`, `handoff`, and `review` message exchanged between teammates.

---

## 3. Team Collaboration Tools (`app/agents/team_tools.py`)

| Tool | Who Uses It | What It Does |
|---|---|---|
| `create_team_plan(subtasks)` | Team Lead | Breaks the task into subtasks with explicit `assignee` ownership and posts the plan to the Team Board & Kanban card. |
| `update_my_subtask(step_number, status, note)` | All Members | Concurrency-safe update of a subtask (`in_progress`, `completed`, `failed`) synchronized across parallel workers with an `asyncio.Lock`. |
| `post_team_message(message, message_type, target_teammate)` | All Members | Posts contracts, created file paths, or handoff notes to the shared Team Board (broadcast or targeted). |
| `read_team_board()` | All Members | Reads the latest 20 messages from teammates on the current task. |
| `ask_teammate_for_help(teammate_name, question)` | All Members | Posts a `help_request`, invokes the named teammate's local LLM with their role & Team Board context, posts their `help_response` back to the Team Board, and returns the concrete answer. |
| `delegate_subtask_to_teammate(teammate_name, instructions)` | Team Lead (`lead_delegate` mode) | Spawns a live Deep Agent run on the chosen teammate and returns their output to the Lead. |

---

## 4. Team REST API & SSE Events

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/teams` | List all configured Agent Teams with live member statuses & readiness. |
| `POST` | `/api/teams` | Create a new Agent Team with member composition, roles, and lead. |
| `GET` | `/api/teams/{team_id}` | Get live telemetry and member roster for a team. |
| `PATCH` | `/api/teams/{team_id}` | Update team config, mode, `max_parallel`, or replace member composition. |
| `POST` | `/api/teams/{team_id}/toggle` | Pause or enable a team in the pool. |
| `DELETE` | `/api/teams/{team_id}` | Delete a team (preserves individual agents; returns `409` if working). |
| `GET` | `/api/tasks/{task_id}/team-messages` | Retrieve all Team Collaboration Board messages for a task. |

SSE events: `team_created`, `team_updated`, `team_deleted`, and `team_message`.
