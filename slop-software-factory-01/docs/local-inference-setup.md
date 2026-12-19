# Local Inference Setup Guide (Ollama, llama.cpp, vLLM, MLX-LM)

Because Deep Agents relies on multi-step tool calling (`create_task_plan`, `update_plan_step`, `ls`, `read_file`, `write_file`, `edit_file`, `execute`), your local LLM **must support structured function/tool calling** and should run with an adequate context window (**16k–32k+ tokens recommended**).

---

## Provider Overview

| Provider | Default Base URL | LangChain Adapter | Model Discovery Endpoint |
|---|---|---|---|
| **Ollama** | `http://localhost:11434` | `ChatOllama` (or `ChatOpenAI` if URL ends in `/v1`) | `GET /api/tags` |
| **llama.cpp** | `http://localhost:8080/v1` | `ChatOpenAI` (OpenAI-compatible) | `GET /v1/models` |
| **vLLM** | `http://localhost:8000/v1` | `ChatOpenAI` (OpenAI-compatible) | `GET /v1/models` |
| **MLX-LM** | `http://localhost:11434/v1` | `ChatOpenAI` (OpenAI-compatible) | `GET /v1/models` |

> **Automatic URL normalization**: For `llama.cpp`, `vLLM`, and `mlx-lm`, if you omit `/v1` (e.g. `http://localhost:8080`), `app/services/inference.py` appends `/v1` automatically.

---

## 1. Ollama Setup (Easiest for macOS & Linux)

### Step 1: Install and Start Ollama
```bash
# macOS (Homebrew)
brew install ollama

# Start the Ollama server
ollama serve
```

### Step 2: Pull a Tool-Capable Coding Model
Recommended local models with strong tool-calling reliability:
```bash
# Fast & capable general coding models
ollama pull qwen3:8b
ollama pull qwen2.5-coder:7b
ollama pull qwen2.5-coder:14b

# Larger / higher-accuracy models (if you have 24GB+ RAM/VRAM)
ollama pull qwen3:14b
ollama pull qwen2.5-coder:32b
```

### Step 3: Increase Context Length (Strongly Recommended)
Ollama's default context length can be small (`4096` tokens) on some setups, which causes models to forget earlier tool outputs on multi-file tasks. Increase it before starting `ollama serve`:
```bash
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
```

### Step 4: Configure the Agent in Software Factory
1. Open the **Agents** tab and click **+ Add Local Agent**.
2. Set **Provider** to `Ollama (Local)` (auto-fills `http://localhost:11434`).
3. Click **Test Connection & Discover Models** — your pulled Ollama models appear as clickable chips.
4. Click a model chip, set **Temperature** (`0.1–0.2` recommended for coding), **Max Deep Agent Steps** (`60`), and click **Save Agent**.

---

## 2. llama.cpp Server Setup

### Step 1: Build or Install `llama-server`
```bash
# macOS (Homebrew)
brew install llama.cpp
```
Download a GGUF quantized instruct/coding model that supports tool calling (e.g., Qwen2.5-Coder, Qwen3, Llama-3.3, Devstral).

### Step 2: Launch `llama-server` with Tool Calling Enabled
You **must** pass `--jinja` so `llama-server` parses OpenAI tool-call templates properly:
```bash
llama-server \
  -m /path/to/Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf \
  --host 127.0.0.1 \
  --port 8080 \
  --ctx-size 32768 \
  --jinja \
  -ngl 99
```

Key flags:
- `--jinja`: Required for native OpenAI tool calling (`tool_calls`).
- `--ctx-size 32768`: Gives enough room for multi-file reads, plans, and diffs.
- `-ngl 99`: Offloads layers to GPU / Apple Silicon Metal.
- `--parallel 2` (optional): Allows two agents pointing at the same `llama-server` to run concurrently (splits KV cache across slots, so double `--ctx-size` accordingly).

### Step 3: Configure the Agent in Software Factory
1. **Provider**: `llama.cpp Server (OpenAI-compatible)`
2. **Endpoint Base URL**: `http://localhost:8080/v1`
3. Click **Test Connection & Discover Models**, pick the advertised model ID, and save.

---

## 3. vLLM Server Setup (Best for Multi-Agent Parallelism on GPUs)

vLLM's continuous batching lets **multiple agents** share one GPU concurrently with high throughput.

### Step 1: Launch `vllm serve` with Tool Calling
```bash
vllm serve Qwen/Qwen2.5-Coder-7B-Instruct \
  --host 127.0.0.1 \
  --port 8000 \
  --max-model-len 32768 \
  --enable-auto-tool-choice \
  --tool-call-parser hermes
```

> Match `--tool-call-parser` to your model family (e.g., `hermes` for Qwen2.5/Qwen3, `llama3_json` for Llama 3.x, `mistral` for Mistral/Devstral).

### Step 2: Configure the Agent in Software Factory
1. **Provider**: `vLLM Server (OpenAI-compatible)`
2. **Endpoint Base URL**: `http://localhost:8000/v1`
3. **API Key**: Optional (leave empty unless you launched vLLM with `--api-key`).
4. Click **Test Connection & Discover Models** to verify connectivity and select the served model ID.

---

## 4. MLX-LM Server Setup (Apple Silicon Macs)

[MLX-LM](https://github.com/ml-explore/mlx-lm) runs natively on Apple Silicon unified memory (M1/M2/M3/M4) with very high token generation throughput and exposes an OpenAI-compatible server (`mlx_lm.server`).

### Step 1: Install `mlx-lm`
```bash
pip install mlx-lm
# or with uv:
uv pip install mlx-lm
```

### Step 2: Launch `mlx_lm.server` with a Tool-Capable MLX Model
```bash
mlx_lm.server \
  --model mlx-community/Qwen2.5-Coder-7B-Instruct-4bit \
  --host 127.0.0.1 \
  --port 11434
```

Recommended tool-capable MLX models from Hugging Face (`mlx-community`):
- `mlx-community/Qwen2.5-Coder-7B-Instruct-4bit` (fast on 16GB+ Macs)
- `mlx-community/Qwen3-8B-4bit` or `mlx-community/Qwen3-14B-4bit`
- `mlx-community/Qwen2.5-Coder-14B-Instruct-4bit` / `32B-Instruct-4bit` (for 24GB–64GB+ unified memory)

> **Port tip**: Both `mlx_lm.server` and `llama-server` default to port `8080`. If you run both at the same time, start `mlx_lm.server` on another port (e.g., `--port 8081`) and set the agent's Endpoint Base URL to `http://localhost:8081/v1`.

### Step 3: Configure the Agent in Software Factory
1. Open the **Agents** tab and click **+ Add Local Agent**.
2. Set **Provider** to `MLX-LM Server (Apple Silicon / OpenAI-compatible)` (auto-fills `http://localhost:11434/v1`).
3. Click **Test Connection & Discover Models** — `mlx_lm.server` responds via `GET /v1/models` and populates your active model chip.
4. Select the model chip, adjust **Temperature** (`0.1–0.2`) and **Max Deep Agent Steps** (`60`), and click **Save Agent**.

> Also compatible with MLX-LM wrappers such as `mlx-openai-server` or `mlx-serve` — just point the Endpoint Base URL at your server's `/v1` URL.

---

## 5. Running Multiple Agents Concurrently

You can create a pool of specialized agents (for example, `Backend-Qwen` on Ollama + `Frontend-Coder` on llama.cpp, or 3 parallel workers sharing one vLLM server):
- **Different roles & system prompts**: Customize each agent's `Role` and `Custom System Prompt` (e.g. "Focus on clean FastAPI endpoints and pytest coverage" vs. "Focus on responsive semantic HTML/CSS").
- **Shell safety per agent**: Toggle **Allow Shell Execution** (`NormalizedLocalShellBackend` vs. read/write-only `NormalizedFilesystemBackend`) individually per agent.
- **Load balancing**: The orchestrator assigns tasks fairly to whichever enabled `idle` agent has the fewest `total_runs`.
- **Single-GPU tip**: On a single consumer GPU running Ollama, running 1–2 concurrent agents usually yields the best latency per task; running too many simultaneous agents against one Ollama instance can cause request queueing and trigger `Quiet` / `Stalled` alerts. Increase `FACTORY_STALL_SECONDS` or pause extra agents when GPU memory is tight.
