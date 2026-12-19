# Software Factory Documentation

Welcome to the documentation for **Kanban Agents Board** — a local-first Software Factory combining a real-time Kanban board with autonomous multi-agent execution powered by **FastAPI**, **SQLite**, **LangChain**, **LangGraph**, and **Deep Agents** (`deepagents`).

## Documentation Map

| Guide | What You'll Learn |
|---|---|
| **[1. Getting Started Tutorial](tutorial-getting-started.md)** | End-to-end step-by-step walkthrough: installing dependencies, starting the server, creating a Git-backed project, setting up a local agent, watching live subtasks & work pulse, benching projects, and recovering stalled runs. |
| **[2. System Architecture & Infrastructure](architecture.md)** | Full technical architecture, component diagrams, directory map, SQLite data model & idempotent migrations, real-time SSE event pipeline, and frontend state synchronization. |
| **[3. Agent Orchestration & Execution Processes](orchestration-process.md)** | How the background agent pool claims tasks atomically, how the LangGraph `StateGraph` + Deep Agents worker executes tasks, step-by-step subtask planning, workspace path normalization, work pulse & stall detection, race-safe Resume/Restart, and recursion-limit / loop prevention. |
| **[4. Agent Teams & Parallel Collaboration](agent-teams.md)** | How to compose Agent Teams from the web console, coordination modes (`Parallel Swarm`, `Lead Delegate`, `Pipeline`), Team Collaboration Board, peer help (`ask_teammate_for_help`), and the Teams API. |
| **[5. Local Inference Setup (Ollama, llama.cpp, vLLM)](local-inference-setup.md)** | Step-by-step installation, launch flags, tool-calling configuration, context sizing, model selection, and server probing for all three supported local inference engines. |
| **[6. Operations, Configuration & API Reference](operations-and-api.md)** | Environment variables, full REST API and SSE event reference, Git/CI-CD hook configuration, startup crash recovery, testing, and troubleshooting common issues. |

## Quick Mental Model

```
Projects (Git Repos, Active or Benched)
   └── Tasks (Backlog -> To Do -> Processing -> Testing -> Done / Failed)
          │
          ▼  (Atomic claim when Project is Active & Agent is Free)
Agent Pool (Ollama / llama.cpp / vLLM)
   └── LangGraph StateGraph + Deep Agent Worker
          ├── Step-by-step Subtask Plan (live checklist on card)
          ├── Normalized Workspace Filesystem / Shell Backend
          ├── Token & Step Pulse Heartbeat (Pulsing -> Quiet -> Stalled)
          └── Automated Verification (git diff + project test_command)
```

If you are new to the project, start with the **[Getting Started Tutorial](tutorial-getting-started.md)**.
