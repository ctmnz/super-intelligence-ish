# Tutorial: Getting Started Step-by-Step

This step-by-step tutorial walks you through setting up the Software Factory, creating your first Git-backed project, connecting a local inference agent, watching live subtask execution on the Kanban board, and using operational controls (Benching, Pulse Monitoring, Resume, and Restart).

---

## Prerequisites

- **Python 3.11+** and `git` installed.
- At least one local LLM inference server running (**Ollama**, **llama.cpp**, or **vLLM**) with a tool-calling model. See the [Local Inference Setup Guide](local-inference-setup.md) if you haven't set one up yet.

---

## Step 1: Install Dependencies and Launch the Server

From the repository root:

```bash
# Activate the virtual environment (or create one with: python3 -m venv .venv)
source .venv/bin/activate

# Install all required packages
pip install -r requirements.txt

# Launch the Software Factory web server
python run.py
```

Open **http://127.0.0.1:8000** in your browser. Look at the top-right status bar:
- You should see a green **Live** indicator (SSE connected) and **Auto-Dispatch ON**.

---

## Step 2: Create Your First Project (Git Repository)

Projects represent Git repositories where agents read, create, edit, branch, and test code.

1. Click the **Projects** tab (or **+ Project** on the Kanban Board toolbar) and click **+ New Project**.
2. Fill in the project form:
   - **Project Name**: `hello-factory`
   - **Description**: `Sample Python utility managed by local agents`
   - **Local Repository Path**: Leave blank to auto-create under `./workspaces/hello-factory`, or paste an existing local folder path.
   - **Git Clone URL**: Optional — leave blank for a fresh local Git repo, or paste an existing repository URL to clone.
   - **Default Branch**: `main`
   - **Verification / Test Command**: `pytest -q` (runs automatically when tasks enter the **Testing** lane; leave blank if your project has no automated test suite yet).
   - **Git & CI/CD Automation Settings**:
     - Keep **Project Active** checked so agents are allowed to pick up tasks from this project.
     - Keep **Create an isolated `agent/*` branch per task** checked.
     - Optionally check **Auto-commit changes when task passes verification**.
3. Click **Save Project**.

Behind the scenes, `git_service` initializes a real Git repository (with an initial `README.md` commit), and the project card now displays its live branch, HEAD commit SHA, and task counts.

---

## Step 3: Configure a Local Inference Agent

1. Switch to the **Agents** tab and click **+ Add Local Agent**.
2. Configure your worker:
   - **Agent Name**: `Forge-1`
   - **Role / Specialization**: `Software Engineer`
   - **Provider**: Select `Ollama (Local)`, `llama.cpp Server`, or `vLLM Server`.
   - **Endpoint Base URL**: Verify the auto-filled URL (e.g. `http://localhost:11434` for Ollama).
3. Click **Test Connection & Discover Models**.
   - Green confirmation with latency (e.g., `Connected to Ollama (3 model(s) found) (14.2ms)`) confirms connectivity.
   - Click one of the discovered model chips (e.g. `qwen3:8b` or `qwen2.5-coder:7b`) to populate **Model Name**.
4. Review execution settings:
   - **Temperature**: `0.2`
   - **Max Deep Agent Steps**: `60` (automatically scales LangGraph recursion limits and continuation rounds).
   - **Allow Shell Execution**: Checked (`NormalizedLocalShellBackend` gives file tools + shell `execute`; uncheck for read/write-only `NormalizedFilesystemBackend`).
   - **Enabled in Agent Pool**: Checked.
5. Click **Save Agent**.

Your agent card immediately appears with a green **Free (Idle)** badge and updates the top navigation pill (`1 free`).

---

## Step 4: Create a Task and Watch the Autonomous Loop

1. Return to the **Kanban Board** tab and click **+ New Task**.
2. Fill in the task details:
   - **Project**: `hello-factory`
   - **Task Title**: `Add greeting module with unit tests`
   - **Task Instructions**:
     ```text
     Create a Python module `greeter.py` with a function `greet(name: str) -> str`
     returning "Hello, <name>!". Add pytest unit tests in `test_greeter.py` covering
     normal names and whitespace trimming.
     ```
   - **Initial Lane**: `To Do (Ready for Agent Pickup)`
   - **Priority**: `High`
3. Click **Create Task**.

### What happens automatically:
1. **Claim & Branch**: Within ~1 second, `Forge-1` claims the task, creates branch `agent/add-greeting-module-...`, and moves the card into **Processing**.
2. **Step-by-Step Subtask Plan**: The agent calls `create_task_plan(...)`, and a **Subtasks Plan (`0 / 4 done`)** progress bar and checklist immediately appear on the Kanban card. As each subtask finishes, done items turn green with a checkmark (`✓`) while the active step glows amber (`●`) and pending steps remain clearly visible (`○`).
3. **Live Work Pulse**: The card and Agent Management view display an animated pulse bar (`Pulsing · 2s ago · 18 pulses`) that beats every ~1.5 seconds as tokens stream and tools execute.
4. **Testing & Verification**: Once implementation finishes, the runner moves the card to **Testing**, captures `git status` / `git diff`, and runs `pytest -q`.
5. **Done & Agent Release**: When verification passes, the card moves to **Done** (with branch badge and completed checklist) and `Forge-1` immediately returns to **Free (Idle)** ready for the next task.

> **Tip**: Click any Kanban card at any time to open the **Task Inspector** modal and watch the live-streaming Execution Log terminal, full subtask checklist with notes, and final result summary.

---

## Step 5: Staging Tasks in Backlog & Drag-and-Drop

If you want to draft several tasks before agents start working on them:
1. Create tasks with **Initial Lane = Backlog** (agents never pick up Backlog tasks).
2. When you are ready for an agent to start one, **drag and drop** the card from **Backlog** into **To Do** (or change its lane inside the Task Inspector).
3. As soon as it lands in **To Do**, the next free agent claims it automatically.

You can also click **Auto-Dispatch ON** in the top bar at any time to pause global task assignment while reorganizing the board.

---

## Step 6: Benching (Deactivating) a Project

When you have multiple configured projects and want agents to focus only on specific repositories:

1. Go to the **Projects** tab and click **Bench** on any project card (or click **Bench Project** directly in the Kanban Board toolbar when viewing that project).
2. The project switches to **On Bench**:
   - All of its `To Do` cards display an `On Bench` / `Paused (Benched)` status.
   - Free agents ignore tasks in benched projects and work exclusively on **Active** projects.
3. When you are ready to resume that project, click **Activate** (or **Activate Project**). Free agents immediately start picking up its queued `To Do` tasks.

---

## Step 7: Monitoring Work Pulse & Recovering a Hung Agent

Local models occasionally stall due to VRAM pressure, slow context prefill, or dropped connections.

1. Watch the **Pulse Bar** on the active Kanban card or on the **Agents** tab:
   - **Green (`Pulsing · 3s ago`)**: Healthy — tokens or tools are actively arriving.
   - **Amber (`Quiet · 52s ago`)**: No heartbeat for 45+ seconds; inline recovery buttons appear.
   - **Red (`Stalled · 2m ago`)**: No heartbeat for 120+ seconds; card highlights red.
2. Choose how to recover:
   - Click **Resume** (**Resume Work**): Cancels the stuck call cleanly, preserves all files already created in the repo and all completed subtasks (`[x]`), injects the recent log & remaining subtasks into the prompt, and continues from where the agent left off.
   - Click **Restart** (**Restart Task**): Cancels the stuck call, clears the plan, and restarts the task fresh from step 1.

Both controls are also available at any time inside the **Task Inspector** modal for any task in **Processing** or **Testing**.

---

## Step 8: Retrying a Failed Task

If a task lands in the **Failed** lane (for example, a unit test failed or your local Ollama server was stopped):
1. Click the failed card to inspect the **Error Details** and **Live Execution Log**.
2. Fix the underlying issue (e.g. start Ollama, refine the task description, or adjust the project test command).
3. Click **Retry** on the card (or **Requeue to To Do** in the modal) to return the task to **To Do** for automatic pickup.
