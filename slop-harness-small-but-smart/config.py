import argparse
import os
from dataclasses import dataclass
from pathlib import Path

from tools import ROOT_DIR

VALID_REASONING_EFFORTS = ("none", "low", "medium", "high", "xhigh")
VALID_BACKENDS = ("filesystem", "shell")
VALID_THINKING_MODES = ("off", "summary", "stream")


def load_dotenv(env_path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file without overwriting existing env vars."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


@dataclass
class AgentConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float
    repetition_penalty: float
    repetition_context_size: int
    frequency_penalty: float
    presence_penalty: float
    max_repeat_lines: int
    stream_chunk_timeout: float | None
    reasoning_effort: str
    thinking_budget: int
    thinking_display: str
    backend_kind: str
    summarize_trigger_tokens: int
    summarize_keep_tokens: int
    enable_web_search: bool
    confirm_skills: bool
    promote_skills: bool
    max_promoted_skills: int
    team_mode: bool
    recursion_limit: int
    skills_dir: str | None
    debug: bool
    stream: bool


def parse_args(argv: list[str] | None = None) -> AgentConfig:
    load_dotenv(ROOT_DIR / ".env")

    parser = argparse.ArgumentParser(
        description="Interactive DeepAgent CLI & inspector."
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("OPENAI_BASE_URL", "http://localhost:11434/v1"),
        help="OpenAI-compatible server base URL.",
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("OPENAI_API_KEY", "okok"),
        help="API key (local servers ignore it, ChatOpenAI requires non-empty).",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("MODEL_NAME", "Neutrino-2"),
        help="Model name served by the endpoint.",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=float(os.getenv("MODEL_TEMPERATURE", "0.2")),
        help="Sampling temperature (default 0.2 avoids greedy repetition loops).",
    )
    parser.add_argument(
        "--repetition-penalty",
        type=float,
        default=float(os.getenv("REPETITION_PENALTY", "1.1")),
        help="Multiplicative repetition penalty sent via extra_body (1.0 disables; 1.08-1.15 recommended).",
    )
    parser.add_argument(
        "--repetition-context-size",
        type=int,
        default=int(os.getenv("REPETITION_CONTEXT_SIZE", "64")),
        help="Trailing token window inspected by repetition_penalty (mlx-lm/llama.cpp).",
    )
    parser.add_argument(
        "--frequency-penalty",
        type=float,
        default=float(os.getenv("FREQUENCY_PENALTY", "0.1")),
        help="OpenAI-standard frequency penalty (0.0 disables).",
    )
    parser.add_argument(
        "--presence-penalty",
        type=float,
        default=float(os.getenv("PRESENCE_PENALTY", "0.0")),
        help="OpenAI-standard presence penalty (0.0 disables).",
    )
    parser.add_argument(
        "--max-repeat-lines",
        type=int,
        default=int(os.getenv("MAX_REPEAT_LINES", "5")),
        help="Client-side circuit breaker: stop generation after N consecutive identical lines (0 disables).",
    )
    parser.add_argument(
        "--stream-chunk-timeout",
        type=float,
        default=float(
            os.getenv(
                "LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S",
                os.getenv("STREAM_CHUNK_TIMEOUT", "600"),
            )
        ),
        help="Seconds to wait for the next streaming chunk before timing out (default 600; 0 disables).",
    )
    parser.add_argument(
        "--reasoning-effort",
        choices=VALID_REASONING_EFFORTS,
        default=os.getenv("REASONING_EFFORT", "medium"),
        help="Reasoning effort parameter passed to the model.",
    )
    parser.add_argument(
        "--thinking-budget",
        type=int,
        default=int(os.getenv("THINKING_BUDGET", "63000")),
        help="Max tokens allocated to internal reasoning.",
    )
    parser.add_argument(
        "--thinking-display",
        choices=VALID_THINKING_MODES,
        default=os.getenv("THINKING_DISPLAY", "summary"),
        help="How to display model reasoning tokens: off, summary, or stream.",
    )
    parser.add_argument(
        "--backend",
        choices=VALID_BACKENDS,
        default=os.getenv("AGENT_BACKEND", "filesystem"),
        help="'filesystem' confines execution to run_python_skill; 'shell' enables LocalShellBackend execute.",
    )
    parser.add_argument(
        "--summarize-trigger",
        type=int,
        default=int(os.getenv("SUMMARIZE_TRIGGER_TOKENS", "100000")),
        help="Token threshold to trigger SummarizationMiddleware compaction.",
    )
    parser.add_argument(
        "--summarize-keep",
        type=int,
        default=int(os.getenv("SUMMARIZE_KEEP_TOKENS", "10000")),
        help="Recent tokens kept verbatim when compacting history.",
    )
    parser.add_argument(
        "--web-search",
        action="store_true",
        default=os.getenv("ENABLE_WEB_SEARCH", "").lower() in ("1", "true", "yes"),
        help="Enable the DuckDuckGo web_search tool.",
    )
    parser.add_argument(
        "--confirm-skills",
        action="store_true",
        default=os.getenv("CONFIRM_SKILLS", "").lower() in ("1", "true", "yes"),
        help="Ask for human approval before running new or modified Python skill scripts.",
    )
    parser.add_argument(
        "--no-promote-skills",
        action="store_true",
        default=os.getenv("PROMOTE_SKILLS", "true").lower() in ("0", "false", "no"),
        help="Disable promoting schema-annotated skills into native LangChain tools.",
    )
    parser.add_argument(
        "--max-promoted-skills",
        type=int,
        default=int(os.getenv("MAX_PROMOTED_SKILLS", "8")),
        help="Max number of registered skills promoted into native skill_* tools (protects context window).",
    )
    parser.add_argument(
        "--no-team",
        action="store_true",
        default=os.getenv("AGENT_TEAM", "true").lower() in ("0", "false", "no"),
        help="Run as a single agent instead of the multi-agent team (coordinator + subagents).",
    )
    parser.add_argument(
        "--recursion-limit",
        type=int,
        default=int(os.getenv("RECURSION_LIMIT", "50")),
        help="Max LangGraph step recursion limit per turn (guards against delegation loops).",
    )
    parser.add_argument(
        "--skills-dir",
        default=os.getenv("DEEPAGENT_SKILLS_DIR") or None,
        help="Optional virtual path (e.g. '/agent_skills/') containing DeepAgents SKILL.md folders.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        default=os.getenv("AGENT_DEBUG", "").lower() in ("1", "true", "yes"),
        help="Start with verbose LangGraph debug tracing enabled.",
    )
    parser.add_argument(
        "--no-stream",
        action="store_true",
        help="Use agent.ainvoke instead of live step-by-step streaming.",
    )
    args = parser.parse_args(argv)

    return AgentConfig(
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
        temperature=args.temperature,
        repetition_penalty=args.repetition_penalty,
        repetition_context_size=max(1, args.repetition_context_size),
        frequency_penalty=args.frequency_penalty,
        presence_penalty=args.presence_penalty,
        max_repeat_lines=max(0, args.max_repeat_lines),
        stream_chunk_timeout=(
            None if args.stream_chunk_timeout <= 0 else args.stream_chunk_timeout
        ),
        reasoning_effort=args.reasoning_effort,
        thinking_budget=args.thinking_budget,
        thinking_display=args.thinking_display,
        backend_kind=args.backend,
        summarize_trigger_tokens=args.summarize_trigger,
        summarize_keep_tokens=args.summarize_keep,
        enable_web_search=args.web_search,
        confirm_skills=args.confirm_skills,
        promote_skills=not args.no_promote_skills and args.max_promoted_skills > 0,
        max_promoted_skills=max(0, args.max_promoted_skills),
        team_mode=not args.no_team,
        recursion_limit=max(5, args.recursion_limit),
        skills_dir=args.skills_dir,
        debug=args.debug,
        stream=not args.no_stream,
    )
