"""Application configuration."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("FACTORY_DATA_DIR", str(BASE_DIR / "data")))
WORKSPACES_DIR = Path(os.getenv("FACTORY_WORKSPACES_DIR", str(BASE_DIR / "workspaces")))
DATABASE_PATH = Path(os.getenv("FACTORY_DB_PATH", str(DATA_DIR / "factory.db")))

ORCHESTRATOR_POLL_INTERVAL = float(os.getenv("FACTORY_POLL_INTERVAL", "1.5"))
AGENT_STEP_TIMEOUT = int(os.getenv("FACTORY_AGENT_TIMEOUT", "300"))
SHELL_EXEC_TIMEOUT = int(os.getenv("FACTORY_SHELL_TIMEOUT", "120"))
AGENT_QUIET_SECONDS = int(os.getenv("FACTORY_QUIET_SECONDS", "45"))
AGENT_STALL_SECONDS = int(os.getenv("FACTORY_STALL_SECONDS", "120"))
AGENT_DEFAULT_MAX_STEPS = int(os.getenv("FACTORY_DEFAULT_MAX_STEPS", "60"))
AGENT_MIN_RECURSION_LIMIT = int(os.getenv("FACTORY_MIN_RECURSION_LIMIT", "120"))
AGENT_MAX_AUTO_CONTINUATIONS = int(os.getenv("FACTORY_MAX_AUTO_CONTINUATIONS", "2"))
AGENT_LOOP_REPEAT_THRESHOLD = int(os.getenv("FACTORY_LOOP_REPEAT_THRESHOLD", "4"))

PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "ollama": {
        "base_url": "http://localhost:11434",
        "default_model": "qwen3:8b",
        "label": "Ollama (Local)",
    },
    "llama.cpp": {
        "base_url": "http://localhost:8080/v1",
        "default_model": "local-model",
        "label": "llama.cpp Server",
    },
    "vllm": {
        "base_url": "http://localhost:8000/v1",
        "default_model": "Qwen/Qwen2.5-Coder-7B-Instruct",
        "label": "vLLM Server",
    },
    "mlx-lm": {
        "base_url": "http://localhost:11434/v1",
        "default_model": "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit",
        "label": "MLX-LM Server (Apple Silicon)",
    },
}
