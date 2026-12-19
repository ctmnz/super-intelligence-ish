# Software Factory — Kanban Board & Multi-Agent Orchestrator

A local-first **Software Factory** web application combining a live **Kanban board** (Projects → Tasks) with autonomous multi-agent execution powered by **LangChain**, **LangGraph**, and **Deep Agents** (`deepagents`) running on local LLM inference (**Ollama**, **llama.cpp**, **vLLM**, **MLX-LM**).

## Tech Stack

- **Backend**: Python, FastAPI, SQLite (`aiosqlite`), Server-Sent Events (SSE)
- **Agents & Orchestration**: LangChain, LangGraph (`StateGraph`), Deep Agents (`create_deep_agent`, `LocalShellBackend`, `FilesystemBackend`), `langchain-ollama`, `langchain-openai`
- **Frontend**: Vanilla HTML, CSS, JavaScript (zero build step)

## Features

1. **Projects as Git Repositories (Active / On Bench)**:
   - Create projects backed by local Git repos (auto-initialized under `./workspaces/`, attached to an existing local directory, or cloned via Git URL).
   - Put projects **On Bench** (deactivate) so free agents skip their queued tasks until reactivated.
   - Inspect live Git status (current branch, HEAD commit, modified files) and configure per-project test commands, per-task `agent/*` branching, optional auto-commit, and CI/CD hooks.
2. **Autonomous Kanban Orchestration Loop & Step-by-Step Subtasks**:
   - Create tasks in `To Do` (or drag cards from `Backlog` → `To Do`).
   - Free enabled agents atomically claim unassigned `To Do` tasks from active projects in priority order.
   - Each run executes a LangGraph workflow (`prepare_workspace → execute_deep_agent → run_verification → finalize_task`) with live **step-by-step subtask plans** rendered directly on each Kanban card, path-normalized workspace backends, loop detection, and automatic continuation across step budgets.
3. **Local Inference Agent Pool, Live Pulse & Recovery**:
   - Configure agents targeting **Ollama** (`http://localhost:11434`), **llama.cpp** (`http://localhost:8080/v1`), or **vLLM** (`http://localhost:8000/v1`) with built-in **Test Connection & Discover Models** probing.
   - Live **Work Pulse Monitor** (`Pulsing → Quiet → Stalled`) ticking every second on both Kanban cards and Agent cards, with one-click **Resume Work** (continues from existing files & remaining subtasks) and **Restart** controls.

## Documentation

Full guides, diagrams, tutorials, and API references live in [`docs/`](docs/README.md):

- **[Documentation Hub](docs/README.md)**
- **[Getting Started Tutorial (Step-by-Step)](docs/tutorial-getting-started.md)**
- **[System Architecture & Infrastructure](docs/architecture.md)**
- **[Agent Orchestration & Execution Processes](docs/orchestration-process.md)**
- **[Agent Teams & Parallel Collaboration](docs/agent-teams.md)**
- **[Local Inference Setup (Ollama, llama.cpp, vLLM)](docs/local-inference-setup.md)**
- **[Operations, Configuration & API Reference](docs/operations-and-api.md)**

## Quick Start

```bash
# 1. Activate the virtual environment
source .venv/bin/activate

# 2. Install dependencies (if not already installed)
pip install -r requirements.txt

# 3. Start the server
python run.py
```

Then open **http://127.0.0.1:8000** in your browser.

### Local Inference Examples

- **Ollama**: `ollama serve` and pull a tool-calling model (e.g. `ollama pull qwen3:8b` or `qwen2.5-coder:7b`).
- **llama.cpp**: `llama-server -m model.gguf --port 8080 --jinja` (endpoint: `http://localhost:8080/v1`).
- **vLLM**: `vllm serve Qwen/Qwen2.5-Coder-7B-Instruct --enable-auto-tool-choice --tool-call-parser hermes --port 8000` (endpoint: `http://localhost:8000/v1`).

## Running Tests

```bash
.venv/bin/pytest -v
```
