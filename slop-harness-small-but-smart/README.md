# DeepAgent Inspector & Self-Extending Skill Harness

An interactive async CLI harness for using and inspecting LangChain **DeepAgents** (`deepagents`) against a local OpenAI-compatible server (such as `mlx-lm`, `llama.cpp`, or Ollama), featuring an autonomous **Python skill self-creation engine**.

The agent can discover what Python libraries are available, write and iteratively debug new Python scripts in `/skills/`, verify them in a sanitized subprocess, register them with health metadata, and automatically promote schema-annotated skills into first-class native LangChain tools (`skill_*`).

---

## Architecture

```text
simple-agent-02-async/
├── main.py             # Entrypoint, DeepAgent lifecycle, checkpointer, REPL dispatch
├── agents.py           # Multi-agent team roles (coordinator, skill-builder, researcher, reviewer)
├── config.py           # .env loader, CLI flags, AgentConfig dataclass
├── ui.py               # ANSI styling, async spinner, streaming renderer, completer, /inspect, /graph
├── tools.py            # LangChain @tool bindings & dynamic StructuredTool promotion
├── skills_engine.py    # AST validation, SHA-256 verification, sanitized execution, registry CRUD
├── prompt.py           # System prompt governing the self-forging skill loop
├── pyproject.toml      # Project metadata & optional extras (search, sqlite)
├── requirements.txt    # Portable pip requirements for setting up on another PC
├── .env.example        # Environment configuration template
└── workspace/          # Virtual filesystem root ('/') exposed to DeepAgent
    ├── .venv/          # Isolated Python venv dedicated to agent-created skills
    ├── skills/         # Agent-created Python scripts, registry.json, requirements.txt
    ├── tmp/            # Subprocess TMPDIR scratch space
    ├── exports/        # Markdown transcripts created by /export
    ├── checkpoints.db  # SQLite checkpointer (when langgraph-checkpoint-sqlite is installed)
    ├── conversation_history/ # Offloaded history from SummarizationMiddleware
    └── large_tool_results/   # Offloaded large tool outputs
```

### Self-Creation Lifecycle

```mermaid
flowchart LR
    A["1. Discover<br/>list_skills / get_python_env"] --> B["2. Forge or Morph<br/>write_file / edit_file in /skills/"]
    B --> C["3. Execute & Verify<br/>run_python_skill (sanitized env)"]
    C -->|Error / STDERR| B
    C -->|EXIT_CODE=0<br/>SHA-256 verified| D["4. Register & Promote<br/>register_skill + params_json"]
    D -->|Hot-reload on next turn| E["5. Native Tool Ready<br/>skill_&lt;name&gt; StructuredTool"]
```

---

## Quick Start (Running on Another PC)

### Prerequisites
- **Python 3.11+** (with the standard `venv` module — on Debian/Ubuntu install `python3-venv` if needed)
- A local OpenAI-compatible LLM server (e.g. `mlx-lm`, `llama.cpp`, Ollama, LM Studio, or vLLM) — or any remote OpenAI-compatible endpoint

### 1. Clone & Create the Harness Virtual Environment

This project uses **two separate virtual environments** by design:
- **`.venv/` (project root)** — runs the harness (`main.py`, `deepagents`, `langgraph`, `prompt-toolkit`).
- **`workspace/.venv/` (auto-created)** — isolated sandbox venv used exclusively by agent-written Python skills and packages installed via `install_skill_packages`. Agent-installed packages never touch your main `.venv/`.

#### macOS / Linux (standard `venv` + `pip`)
```bash
git clone <your-repo-url>
cd simple-agent-02-async

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# Optional extras:
pip install langchain-community ddgs          # enables --web-search
pip install langgraph-checkpoint-sqlite       # persists threads in workspace/checkpoints.db
```

#### Windows (PowerShell)
```powershell
git clone <your-repo-url>
cd simple-agent-02-async

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

#### Alternative: Using `uv` or `pyproject.toml`
```bash
# With uv
uv venv .venv && source .venv/bin/activate
uv pip install -r requirements.txt

# Or editable install via pyproject.toml (with optional extras)
pip install -e ".[search,sqlite]"
```

### 2. Start Your Model Server & Configure `.env`

Start your local OpenAI-compatible server (for example `mlx_lm.server`, `llama-server`, or `ollama serve`), then copy `.env.example` to `.env` and point it at your server and model:

```bash
cp .env.example .env
```

```dotenv
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_API_KEY=okok
MODEL_NAME=Neutrino-2
MODEL_TEMPERATURE=0.2
REPETITION_PENALTY=1.1
REPETITION_CONTEXT_SIZE=64
FREQUENCY_PENALTY=0.1
REASONING_EFFORT=medium
THINKING_BUDGET=63000
THINKING_DISPLAY=summary
AGENT_BACKEND=filesystem
AGENT_TEAM=true
CONFIRM_SKILLS=false
PROMOTE_SKILLS=true
```

### 3. Run the Harness

```bash
# Standard launch (uses .env or defaults)
python main.py

# Stream model thinking live and require human approval for new skills & pip installs
python main.py --thinking-display stream --confirm-skills

# Override model and reasoning effort for a single run
python main.py --model Qwen3-32B --reasoning-effort high --thinking-budget 32000

# Enable DuckDuckGo search tool
python main.py --web-search

# Opt into host shell execution (LocalShellBackend)
python main.py --backend shell
```

### Note on Migrating Existing Skills to Another PC
If you copy `workspace/skills/` (including `registry.json` and `workspace/skills/requirements.txt`) to another machine, `workspace/.venv/` is recreated automatically on first skill run. To pre-install the skills' recorded dependencies into the isolated skills venv:
```bash
# Inside the CLI:
❯ /venv install beautifulsoup4 lxml requests

# Or directly from your shell once workspace/.venv exists:
workspace/.venv/bin/pip install -r workspace/skills/requirements.txt
```

---

## Configuration Reference

CLI flags take precedence over environment variables and `.env` values.

| CLI Flag | Env Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `--base-url` | `OPENAI_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible API endpoint |
| `--api-key` | `OPENAI_API_KEY` | `okok` | API key (never leaked into skill subprocesses) |
| `--model` | `MODEL_NAME` | `Neutrino-2` | Model identifier served by the endpoint |
| `--temperature` | `MODEL_TEMPERATURE` | `0.2` | Sampling temperature (`0.2` avoids deterministic greedy loops) |
| `--repetition-penalty` | `REPETITION_PENALTY` | `1.1` | Multiplicative penalty via `extra_body` (`1.0` disables; `1.08–1.15` recommended) |
| `--repetition-context-size` | `REPETITION_CONTEXT_SIZE` | `64` | Trailing token window checked by `repetition_penalty` |
| `--frequency-penalty` | `FREQUENCY_PENALTY` | `0.1` | OpenAI-standard frequency penalty (`0.0` disables) |
| `--presence-penalty` | `PRESENCE_PENALTY` | `0.0` | OpenAI-standard presence penalty (`0.0` disables) |
| `--max-repeat-lines` | `MAX_REPEAT_LINES` | `5` | Client-side stream guard: abort after N identical consecutive lines (`0` disables) |
| `--stream-chunk-timeout` | `LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S` | `300` | Seconds to wait between streaming chunks (`0` disables timeout) |
| `--reasoning-effort` | `REASONING_EFFORT` | `medium` | `none`, `low`, `medium`, `high`, or `xhigh` |
| `--thinking-budget` | `THINKING_BUDGET` | `63000` | Token budget for internal reasoning |
| `--thinking-display` | `THINKING_DISPLAY` | `summary` | How to render thinking: `off`, `summary`, or `stream` |
| `--backend` | `AGENT_BACKEND` | `filesystem` | `filesystem` (safer, forces skill loop) or `shell` (`LocalShellBackend`) |
| `--summarize-trigger` | `SUMMARIZE_TRIGGER_TOKENS` | `100000` | Token threshold to trigger `SummarizationMiddleware` |
| `--summarize-keep` | `SUMMARIZE_KEEP_TOKENS` | `10000` | Recent tokens preserved verbatim during compaction |
| `--web-search` | `ENABLE_WEB_SEARCH` | `false` | Enable optional DuckDuckGo `web_search` tool |
| `--confirm-skills` | `CONFIRM_SKILLS` | `false` | Prompt `[y/N]` once per SHA-256 hash before running a skill |
| `--no-promote-skills` | `PROMOTE_SKILLS` | `true` | Disable automatic promotion of skills into native `skill_*` tools |
| `--max-promoted-skills` | `MAX_PROMOTED_SKILLS` | `8` | Cap native promoted `skill_*` tools (prioritizes pinned + most-reused skills) |
| `--no-team` | `AGENT_TEAM` | `true` | Run as a single agent instead of Coordinator + subagents |
| `--recursion-limit` | `RECURSION_LIMIT` | `50` | Max LangGraph step recursion limit per turn |
| `--skills-dir` | `DEEPAGENT_SKILLS_DIR` | *(none)* | Virtual path (e.g. `/agent_skills/`) for native DeepAgents `SKILL.md` folders |
| `--debug` | `AGENT_DEBUG` | `false` | Show verbose LangGraph debug output and silent middleware steps |
| `--no-stream` | — | *(streaming on)* | Use blocking `agent.ainvoke` instead of live streaming |
| — | `SKILL_TIMEOUT_SECONDS` | `30` | Default subprocess timeout per skill invocation |
| — | `SKILL_MAX_TIMEOUT_SECONDS` | `120` | Upper clamp for per-call `timeout` requests |
| — | `PIP_INSTALL_TIMEOUT_SECONDS` | `180` | Timeout for `install_skill_packages` pip installs into `workspace/.venv` |
| — | `SKILL_MAX_OUTPUT_CHARS` | `12000` | Max stdout/stderr characters returned per call |
| — | `NO_COLOR` | *(unset)* | Disable ANSI colors when set |

---

## Interactive CLI & Slash Commands

### Keybindings
- **`Enter`**: Submit prompt
- **`Alt+Enter`** (or **`Ctrl+J`**): Insert a newline (multi-line input)
- **`Tab`** / typing `/`: Context-aware autocomplete for slash commands and sub-arguments
- **`Esc` ×2** *(while agent is running)*: Cancel the active turn and any running skill subprocess immediately
- **`Ctrl+C`**: Interrupt the current turn or clear current input without exiting
- **`Ctrl+D`**: Exit cleanly
- **`//message`**: Escape a leading `/` to send `/message` literally to the LLM

### Slash Commands

| Command | Description |
| :--- | :--- |
| `/help` | List all slash commands and usage hints |
| `/clear` (`/clean`, `/new`) | Start a fresh conversation thread (new `thread_id`) |
| `/model [name]` | Show active model or switch models live without losing thread state |
| `/reasoning [level]` | Show or change reasoning effort (`none`, `low`, `medium`, `high`, `xhigh`) |
| `/penalty [rep [freq [pres]]]` | Show or update repetition/frequency/presence penalties live |
| `/thinking [mode]` | Cycle or set thinking display (`off`, `summary`, `stream`) |
| `/backend [kind]` | Show or switch backend (`filesystem` or `shell`) live |
| `/team` | Toggle between multi-agent team mode and single-agent mode live |
| `/agents` | Inspect configured roles, reasoning efforts, and partitioned tool sets |
| `/confirm` | Toggle the per-hash human approval gate for skill execution |
| `/tools` | Introspect and list all tools bound to DeepAgent (built-in, core, and promoted `skill_*`) |
| `/skills [list [query]]` | List registered (with health/status badges) and unregistered scripts |
| `/skills inspect <name>` | Print registry metadata, health stats, and line-numbered source of a skill |
| `/skills register <name>` | Interactively test, verify, and register (optionally promote) an unregistered script |
| `/skills unregister <name>` | Remove a skill from `registry.json` while keeping its `.py` file on disk |
| `/skills adopt` | Interactive wizard to review unregistered scripts (`[r]egister`, `[d]elete`, `[s]kip`) |
| `/skills pin\|unpin <name>` | Pin/unpin a registered skill so it stays prioritized in native tool promotion |
| `/skills delete <name>` | Delete a skill script and remove its `registry.json` entry |
| `/skills prune` | Remove orphaned entries from `registry.json` whose files were deleted |
| `/venv [status\|install\|reset]` | Inspect installed packages in `workspace/.venv`, install PyPI packages, or wipe & recreate the isolated skills venv |
| `/reload` | Manually rebuild the agent to pick up changes in `registry.json` |
| `/graph` | Print DeepAgent's compiled LangGraph nodes and edges |
| `/state` | Inspect current checkpointer state: thread ID, turn/token counts, message breakdown, todos |
| `/history [n]` | Display the last `n` messages in the current thread (default `10`) |
| `/workflow` | Show a compact visual agent/role timeline of the last turn |
| `/inspect` | Dump the full, untruncated trace (reasoning, tool calls, tool outputs, token usage) of the last turn |
| `/export [filename]` | Save the current session transcript to Markdown in `workspace/exports/` |
| `/debug` | Toggle verbose LangGraph & middleware tracing |
| `/exit` (`/quit`) | Exit the CLI |

---

## Practical Examples

### Example 1: Self-Creating & Auto-Promoting a Native Tool

Ask the agent to solve a task requiring a reusable tool:

```text
❯ Create a reusable skill that converts temperatures between Celsius, Fahrenheit, and Kelvin, then convert 36.6 C to F and K.
```

What happens under the hood:
1. The agent calls `list_skills(query="temp")` → none found.
2. It writes `/skills/temp_convert.py` using `argparse` (`--value`, `--from-unit`, `--to-unit`).
3. It runs `run_python_skill(script_name="temp_convert.py", script_args="--value 36.6 --from-unit C --to-unit F")` → succeeds with `EXIT_CODE=0`, recording the file's SHA-256 as verified.
4. It calls `register_skill(...)` with `tags="math,units"` and `params_json`:
   ```json
   [
     {"name": "value", "type": "float", "description": "Temperature value", "required": true},
     {"name": "from_unit", "type": "string", "description": "C, F, or K", "required": true},
     {"name": "to_unit", "type": "string", "description": "C, F, or K", "required": true}
   ]
   ```
5. At the end of the turn, the harness detects the updated registry and hot-reloads the agent automatically:
   ```text
   ↻ Hot-reloaded agent: 1 promoted native skill tool(s) now active.
   ```
6. Run `/tools` to verify `skill_temp_convert` is now a native LangChain tool with typed parameters:
   ```text
   ❯ /tools
   Bound tools (...)
     • skill_temp_convert: Convert temperatures between C, F, and K [promoted from /skills/temp_convert.py]
   ```
7. On the next turn, the agent can call `skill_temp_convert(value=100, from_unit="C", to_unit="F")` directly!

---

### Example 2: Processing Multi-Line / Structured Data via `stdin_data`

Instead of hardcoding data inside a Python script or struggling with shell escaping, the agent can write a stdin-driven tool and pipe data into `run_python_skill`:

```text
❯ Analyze these HTTP logs and rank IPs by 5xx error rate:
  10.0.0.1 200
  10.0.0.2 500
  10.0.0.2 502
  10.0.0.1 500
  10.0.0.2 200
```

The agent creates `/skills/http_error_stats.py` reading from `sys.stdin`, then invokes:

```python
run_python_skill(
    script_name="http_error_stats.py",
    script_args="--top 5",
    stdin_data="10.0.0.1 200\n10.0.0.2 500\n10.0.0.2 502\n10.0.0.1 500\n10.0.0.2 200\n",
)
```

Because inputs come from `stdin_data`, the same script works unchanged on any future log snippet.

---

### Example 3: Verification Gate, Modification Detection & Flaky Skill Healing

The skill engine enforces quality automatically:

- **Syntax check**: Scripts with syntax errors fail immediately with line/column diagnostics before running or registering.
- **Verification required**: Calling `register_skill` on an untested or newly edited script is rejected unless:
  1. The exact current file SHA-256 already exited `0` via `run_python_skill`, **or**
  2. The agent passes `test_args` / `test_stdin` to `register_skill` and that smoke test passes.
- **Drift & health badges**: Editing a registered file without re-registering marks it `[MODIFIED — re-verify]`. Two or more consecutive failures mark it `[FLAKY: N recent failures]`, prompting the agent to inspect `last_error` and repair the script.

Inspecting a skill from the CLI:

```text
❯ /skills list weather
Registered skills:
- weather.py (5/5 ok) [native tool: skill_weather] tags=[forecast, weather]: Fetch 7-day forecast | Usage: run_python_skill(script_name="weather.py", script_args="--city Sofia --days 7")

❯ /skills inspect weather.py
Skill: weather.py
  Registry metadata:
    description: Fetch 7-day forecast
    usage:       --city Sofia --days 7
    tags:        forecast, weather
    health:      5/5 ok (consecutive failures: 0)
    sha256:      a81c4f920b1e
    promoted:    skill_weather (2 params)

  Source:
      1 │ """Fetch weather forecast for a city."""
      ...
```

Cleaning up obsolete or duplicate scripts:

```text
❯ /skills delete hours_until_new_year.py
Skill 'hours_until_new_year.py': deleted file, removed registry entry.

❯ /skills prune
Registry is clean — no missing files.
```

---

### Example 4: Human-in-the-Loop Skill Approval (`--confirm-skills`)

Toggle the approval gate at startup (`python main.py --confirm-skills`) or mid-session (`/confirm`):

```text
❯ /confirm
Skill execution approval gate: ON

❯ Write a script to check disk usage in workspace/
```

Before executing a new or modified script, the spinner pauses and prints a numbered source preview:

```text
⚠ Approval requested to run skill '/skills/disk_usage.py' (sha256=9f2d4b71a0)
  Args:  --path .
  Source preview:
      1 │ import argparse, os
      2 │ ...
  Approve execution of disk_usage.py? [y/N]: y
  ✓ Approved for this version.
```

Approval is cached for that exact `(script_name, sha256)` hash during the session—repeated runs of unchanged code won't prompt again, while any edit to the script triggers a fresh review.

---

### Example 5: Inspecting DeepAgent Internals

Use the inspection commands to understand exactly how DeepAgent's middleware stack and graph behave:

```text
❯ /graph
Compiled Graph (7 nodes, 12 edges)
  Nodes:
    • __start__
    • model
    • tools
    ...

❯ /thinking stream
Thinking display: stream

❯ /inspect
Last Turn Full Trace
── [1] model (+2.4s) ──
  <ai>
    usage: {'input_tokens': 1420, 'output_tokens': 185}
    reasoning:
...

❯ /state
Session State
  Thread:     a4f9c210-...
  Turns:      3 (tokens in=4,812 out=742)
  Next nodes: [] (idle)
  Messages:   11 {'human': 3, 'ai': 5, 'tool': 3}

❯ /export my_run.md
Exported 11 messages to workspace/exports/my_run.md
```

---

### Example 6: Combining with DeepAgents' Native `SKILL.md` Skills

Your Python skills in `workspace/skills/` are executable tools. If you also want to experiment with DeepAgents' built-in progressive-disclosure `SKILL.md` instructions:

1. Create a folder under `workspace/`, e.g. `workspace/agent_skills/code-reviewer/SKILL.md`:
   ```markdown
   ---
   name: code-reviewer
   description: Structured checklist for reviewing Python scripts for clarity and safety.
   ---
   # Code Reviewer
   When asked to review code, check for error handling, input validation, and edge cases.
   ```
2. Launch with `--skills-dir` pointing to the virtual path:
   ```bash
   python main.py --skills-dir /agent_skills/
   ```

---

### Example 7: Multi-Agent Teamwork (`coordinator` + `skill-builder` + `researcher` + `reviewer`)

Team mode is enabled by default (toggle anytime with `/team` or disable at startup with `--no-team`). Inspect the active team and partitioned tools with `/agents`:

```text
❯ /agents
Multi-Agent Team (4 active)
  ● coordinator (model=Neutrino-2, effort=medium)
    Lead orchestrator: plans tasks, delegates via 'task', synthesizes final answers.
    tools: get_current_datetime, list_skills, run_python_skill
  ● skill-builder (model=Neutrino-2, effort=high)
    Skill-Forge Engineer: creates, morphs, debugs, verifies, and registers reusable Python skills in /skills/...
    tools: get_python_env, list_skills, run_python_skill, register_skill, delete_skill
  ● researcher (model=Neutrino-2, effort=low)
    Researcher: gathers external facts via existing skills or web search, saves large raw datasets to /tmp/...
    tools: get_current_datetime, list_skills, run_python_skill
  ● reviewer (model=Neutrino-2, effort=high)
    QA Reviewer: audits newly created or edited skills in /skills/ and draft reports...
    tools: list_skills, run_python_skill
```

During a delegated task, `subgraphs=True` streams nested worker activity cleanly indented under the Coordinator without mixing worker chatter into your final answer:

```text
❯ Build a reusable CSV summary skill, audit it, and summarize this data...

  ┌─ ⚒ skill-builder  Create /skills/csv_summary.py reading CSV from stdin...
  │ ⚒ [skill-builder] ⚡ write_file("/skills/csv_summary.py")
  │ ⚒ [skill-builder] ✓ write_file → Updated /skills/csv_summary.py
  │ ⚒ [skill-builder] ⚡ run_python_skill(csv_summary.py +stdin)
  │ ⚒ [skill-builder] ✓ run_python_skill → STDOUT: {"rows": 3, ...}
  │ ⚒ [skill-builder] ⚡ register_skill({"script_name": "csv_summary.py", ...})
  │ ⚒ [skill-builder] ✓ register_skill → Registered verified skill 'csv_summary.py'...
  └─ ✓ ⚒ skill-builder done (4.2s · 3 tools) → Created & verified /skills/csv_summary.py

  ┌─ 🛡 reviewer  Audit /skills/csv_summary.py for edge cases and reusability...
  │ 🛡 [reviewer] ⚡ read_file("/skills/csv_summary.py")
  │ 🛡 [reviewer] ⚡ run_python_skill(csv_summary.py +stdin)
  └─ ✓ 🛡 reviewer done (2.1s · 2 tools) → PASS — clean argparse/stdin contract, no hardcoded inputs.

── 10 steps | 7.8s | flow: coordinator → skill-builder → reviewer → coordinator | ... ──
```

---

## Agent Tool Reference

Core tools bound via [tools.py](file:///Users/danielstoinov/AI-Labs/Langchain-Restart/simple-agent-02-async/tools.py):

| Tool | Signature | Purpose |
| :--- | :--- | :--- |
| `get_current_datetime` | `()` | Returns current local date, time, and UTC offset |
| `get_python_env` | `()` | Inspects the isolated `workspace/.venv` (Python version, timeouts, installed PyPI packages) |
| `install_skill_packages` | `(packages: str)` | Validates PEP 508 specs and installs PyPI packages into `workspace/.venv` (assigned to `skill-builder` & single-agent mode) |
| `list_skills` | `(query: str = "")` | Multi-token ranked search across registered & unregistered `/skills/*.py` files with health, speed (`avg ms`), and pin badges |
| `run_python_scratch` | `(code, stdin_data="", timeout=None)` | Runs ephemeral exploratory Python inside `workspace/.venv` and auto-deletes the temp file (keeps `/skills/` clean) |
| `run_python_skill` | `(script_name, script_args="", stdin_data="", timeout=None)` | Syntax-checks and runs a skill inside `workspace/.venv` (auto-restores declared `dependencies` on `ModuleNotFoundError`, nudges registration on unregistered exit-0) |
| `register_skill` | `(script_name, description, usage="", tags="", dependencies="", test_args="", test_stdin="", params_json="")` | Verifies (syntax + SHA-256 or smoke test) and registers a skill + its dependencies in `registry.json` |
| `delete_skill` | `(script_name)` | Deletes an obsolete/duplicate skill script and removes its registry entry |
| `request_skill` *(subagents)* | `(goal, suggested_name="", sample_input="")` | Shared tool on `researcher` that invokes `skill-builder` directly to forge, verify, register, and return live output in one hop |
| `web_search` *(optional)* | `(query: str)` | DuckDuckGo search (enabled via `--web-search`) |
| `skill_<name>` *(dynamic)* | *(typed from `params_json`)* | Native `StructuredTool` auto-promoted from verified `registry.json` entries |

In addition, DeepAgent provides built-in filesystem tools (`ls`, `glob`, `grep`, `read_file`, `write_file`, `edit_file`, `delete`), todo tracking, summarization, and subagent delegation (`task`) confined to `workspace/`.

---

## Security & Isolation Notes

- **Filesystem confinement**: Both `FilesystemBackend` and `LocalShellBackend` are rooted at `workspace/` with `virtual_mode=True`, keeping your harness source code (`main.py`, `tools.py`, `.env`, `.git`) outside the agent's virtual root.
- **Default to `filesystem` backend**: `LocalShellBackend` (`--backend shell`) runs shell commands directly on your host outside `virtual_mode` confinement—use it only intentionally when testing raw shell execution.
- **Secret isolation**: `run_python_skill` passes a sanitized environment dict (`PATH`, `HOME`, locale, proxy/SSL certs, `TMPDIR=workspace/tmp`), stripping `OPENAI_API_KEY` and any other secrets loaded from `.env`.
- **Path traversal protection**: All skill operations resolve paths with `Path.is_relative_to(SKILLS_DIR.resolve())` and reject non-`.py` targets.
- **Human review**: Enable `--confirm-skills` (or `/confirm`) whenever you want to inspect LLM-generated Python code before it executes.
