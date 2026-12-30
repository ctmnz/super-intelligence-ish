import asyncio
import contextlib
import json
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend, LocalShellBackend
from deepagents.middleware.summarization import SummarizationMiddleware
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver

from agents import (
    COORDINATOR_PROMPT,
    SKILL_BUILDER_PROMPT,
    build_request_skill_tool,
    build_subagents,
    get_skill_builder_tools,
    strip_internal_meta,
    summarize_team,
    with_skill_index,
)
from config import (
    AgentConfig,
    VALID_BACKENDS,
    VALID_REASONING_EFFORTS,
    VALID_THINKING_MODES,
    parse_args,
)
from prompt import DYNAMIC_SKILL_PROMPT
from skills_engine import (
    SKILLS_DIR,
    configure_approval,
    delete_skill_by_name,
    execute_skill,
    format_skill_list,
    get_python_env_summary,
    get_registry_version,
    install_skill_packages_impl,
    load_registry,
    pin_skill_by_name,
    prune_registry,
    register_verified_skill,
    reset_skill_venv,
    resolve_skill_path,
    unregister_skill_by_name,
    validate_syntax,
)
from tools import (
    ROOT_DIR,
    WORKSPACE_DIR,
    build_promoted_skill_tools,
    get_agent_tools,
    get_current_datetime,
    list_skills,
    run_python_skill,
)
from ui import (
    Ansi,
    DoubleEscWatcher,
    RepetitionLoopError,
    SessionStats,
    build_prompt_session,
    flash_esc_hint,
    format_content,
    pause_active_spinner,
    pause_esc_watcher,
    preview,
    print_agents,
    print_banner,
    print_graph,
    print_help,
    print_inspect,
    print_workflow,
    resume_active_spinner,
    resume_esc_watcher,
    run_turn_invoke,
    run_turn_streaming,
    style_text,
)


@contextlib.asynccontextmanager
async def create_checkpointer():
    """Use AsyncSqliteSaver if installed, otherwise fall back to InMemorySaver."""
    try:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver  # type: ignore

        db_path = WORKSPACE_DIR / "checkpoints.db"
        async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
            yield saver, f"sqlite ({db_path.relative_to(ROOT_DIR)})"
            return
    except ImportError:
        pass

    yield InMemorySaver(), "in-memory (install langgraph-checkpoint-sqlite for persistence)"


class SanitizedChatOpenAI(ChatOpenAI):
    """Strip `name` from outbound assistant messages in the HTTP payload.

    Subagents in LangGraph/DeepAgents stamp `AIMessage.name` with the subagent's role
    (e.g. `researcher`). Strict local prompt templates (Harmony / Neutrino / llama.cpp)
    reject assistant messages whose `name` differs from their `tool_calls` name with:
    `400 - could not build the prompt: assistant name <role> does not match its tool call <tool>`.
    Stripping `name` here fixes the coordinator, every subagent, and summarization without
    losing role attribution in LangGraph state or the CLI workflow log.
    """

    def _get_request_payload(
        self,
        input_: Any,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        messages = payload.get("messages")
        if isinstance(messages, list):
            payload["messages"] = [
                {k: v for k, v in msg.items() if k != "name"}
                if isinstance(msg, dict) and msg.get("role") == "assistant" and "name" in msg
                else msg
                for msg in messages
            ]
        return payload


def make_model(
    cfg: AgentConfig,
    *,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
) -> SanitizedChatOpenAI:
    effort = cfg.reasoning_effort if reasoning_effort is None else reasoning_effort
    temp = cfg.temperature if temperature is None else temperature

    extra_body: dict[str, Any] = {}
    if effort != "none" and cfg.thinking_budget > 0:
        extra_body["enable_thinking"] = True
        extra_body["thinking_budget"] = cfg.thinking_budget
    if cfg.repetition_penalty != 1.0:
        extra_body["repetition_penalty"] = cfg.repetition_penalty
        extra_body["repetition_context_size"] = cfg.repetition_context_size

    model_kwargs: dict[str, Any] = {
        "base_url": cfg.base_url,
        "api_key": cfg.api_key,
        "model": cfg.model,
        "temperature": temp,
        "reasoning_effort": effort,
        "stream_chunk_timeout": cfg.stream_chunk_timeout,
    }
    if cfg.frequency_penalty != 0.0:
        model_kwargs["frequency_penalty"] = cfg.frequency_penalty
    if cfg.presence_penalty != 0.0:
        model_kwargs["presence_penalty"] = cfg.presence_penalty
    if extra_body:
        model_kwargs["extra_body"] = extra_body

    return SanitizedChatOpenAI(**model_kwargs)


def build_agent(
    cfg: AgentConfig, checkpointer: Any
) -> tuple[Any, int, list[dict[str, Any]]]:
    """Build the DeepAgent and return (agent, promoted_skill_tool_count, team_summary)."""
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

    model = make_model(cfg)

    if cfg.backend_kind == "shell":
        backend = LocalShellBackend(root_dir=WORKSPACE_DIR, virtual_mode=True)
    else:
        backend = FilesystemBackend(root_dir=WORKSPACE_DIR, virtual_mode=True)

    summarization = SummarizationMiddleware(
        model=model,
        backend=backend,
        trigger=("tokens", cfg.summarize_trigger_tokens),
        keep=("tokens", cfg.summarize_keep_tokens),
    )

    promoted_tools = (
        build_promoted_skill_tools(max_promoted=cfg.max_promoted_skills)
        if cfg.promote_skills
        else []
    )
    promoted_count = len(promoted_tools)

    all_tools = get_agent_tools(
        enable_web_search=cfg.enable_web_search,
        promote_skills=False,
    )
    web_tools = [t for t in all_tools if t.name == "web_search"]

    if cfg.team_mode:
        # Standalone shared skill-builder runnable so researcher (and other workers)
        # can invoke skill-builder directly via `request_skill` without Coordinator bounce.
        builder_effort = (
            cfg.reasoning_effort if cfg.reasoning_effort in ("none", "xhigh") else "high"
        )
        builder_model = make_model(
            cfg,
            reasoning_effort=builder_effort,
            temperature=min(cfg.temperature, 0.25),
        )
        shared_builder_agent = create_deep_agent(
            model=builder_model,
            debug=cfg.debug,
            backend=backend,
            tools=get_skill_builder_tools(),
            system_prompt=with_skill_index(SKILL_BUILDER_PROMPT),
        )

        async def _run_shared_skill_builder(task_prompt: str) -> str:
            res = await shared_builder_agent.ainvoke(
                {"messages": [{"role": "user", "content": task_prompt}]},
                config={"recursion_limit": min(cfg.recursion_limit, 30)},
            )
            msgs = res.get("messages") or []
            if not msgs:
                return "skill-builder finished with no output."
            return format_content(getattr(msgs[-1], "content", msgs[-1])).strip()

        request_skill_tool = build_request_skill_tool(_run_shared_skill_builder)

        coordinator_tools = [
            get_current_datetime,
            list_skills,
            run_python_skill,
            *promoted_tools,
            *web_tools,
        ]
        subagents_with_meta = build_subagents(
            cfg=cfg,
            make_model=lambda **kw: make_model(cfg, **kw),
            promoted_tools=promoted_tools,
            web_tools=web_tools,
            request_skill_tool=request_skill_tool,
        )
        team_summary = summarize_team(cfg, coordinator_tools, subagents_with_meta)
        agent_kwargs: dict[str, Any] = {
            "model": model,
            "debug": cfg.debug,
            "backend": backend,
            "checkpointer": checkpointer,
            "middleware": [summarization],
            "tools": coordinator_tools,
            "subagents": strip_internal_meta(subagents_with_meta),
            "system_prompt": with_skill_index(COORDINATOR_PROMPT),
        }
    else:
        single_tools = [*all_tools, *promoted_tools]
        team_summary = summarize_team(cfg, single_tools, [])
        agent_kwargs = {
            "model": model,
            "debug": cfg.debug,
            "backend": backend,
            "checkpointer": checkpointer,
            "middleware": [summarization],
            "tools": single_tools,
            "system_prompt": with_skill_index(DYNAMIC_SKILL_PROMPT),
        }

    if cfg.skills_dir:
        agent_kwargs["skills"] = [cfg.skills_dir]

    return create_deep_agent(**agent_kwargs), promoted_count, team_summary


async def prompt_skill_approval(
    rel_name: str,
    script_path: Path,
    args: list[str],
    stdin_data: str,
    sha256: str,
) -> bool:
    """Pause the spinner & Esc watcher, preview the skill source, and ask for [y/N]."""
    pause_esc_watcher()
    await pause_active_spinner()
    print(
        style_text(
            f"\n⚠ Approval requested to run skill '/skills/{rel_name}' (sha256={sha256[:10]})",
            Ansi.YELLOW,
            Ansi.BOLD,
        )
    )
    if args:
        print(style_text(f"  Args:  {' '.join(args)}", Ansi.DIM))
    if stdin_data:
        print(style_text(f"  Stdin: {preview(stdin_data, max_len=120)}", Ansi.DIM))

    try:
        source_lines = script_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        source_lines = []

    if source_lines:
        print(style_text("  Source preview:", Ansi.DIM))
        for idx, line in enumerate(source_lines[:40], start=1):
            print(style_text(f"    {idx:>3} │ {line}", Ansi.GRAY))
        if len(source_lines) > 40:
            print(style_text(f"    ... ({len(source_lines) - 40} more lines)", Ansi.GRAY))

    try:
        answer = await asyncio.to_thread(
            input,
            style_text(f"  Approve execution of {rel_name}? [y/N]: ", Ansi.YELLOW),
        )
    finally:
        resume_esc_watcher()

    approved = answer.strip().lower() in ("y", "yes")
    if approved:
        print(style_text("  ✓ Approved for this version.\n", Ansi.GREEN))
        resume_active_spinner(f"Running {rel_name}")
    else:
        print(style_text("  ✗ Declined.\n", Ansi.RED))
        resume_active_spinner("Thinking")
    return approved


async def prompt_package_approval(specs: list[str]) -> bool:
    """Pause spinner & Esc watcher and confirm before pip-installing packages into workspace/.venv."""
    pause_esc_watcher()
    await pause_active_spinner()
    pkg_list = ", ".join(specs)
    print(
        style_text(
            f"\n⚠ Approval requested to pip install into workspace/.venv: {pkg_list}",
            Ansi.YELLOW,
            Ansi.BOLD,
        )
    )
    try:
        answer = await asyncio.to_thread(
            input,
            style_text("  Approve package installation? [y/N]: ", Ansi.YELLOW),
        )
    finally:
        resume_esc_watcher()

    approved = answer.strip().lower() in ("y", "yes")
    if approved:
        print(style_text("  ✓ Approved. Installing...\n", Ansi.GREEN))
        resume_active_spinner(f"Installing {pkg_list}")
    else:
        print(style_text("  ✗ Declined.\n", Ansi.RED))
        resume_active_spinner("Thinking")
    return approved


async def prompt_scratch_approval(code: str, stdin_data: str) -> bool:
    """Pause spinner & Esc watcher and confirm before running ephemeral scratch Python."""
    pause_esc_watcher()
    await pause_active_spinner()
    lines = code.splitlines()
    print(
        style_text(
            f"\n⚠ Approval requested to run ephemeral scratch Python ({len(lines)} lines)",
            Ansi.YELLOW,
            Ansi.BOLD,
        )
    )
    if stdin_data:
        print(style_text(f"  Stdin: {preview(stdin_data, max_len=120)}", Ansi.DIM))
    for idx, line in enumerate(lines[:30], start=1):
        print(style_text(f"    {idx:>3} │ {line}", Ansi.GRAY))
    if len(lines) > 30:
        print(style_text(f"    ... ({len(lines) - 30} more lines)", Ansi.GRAY))
    try:
        answer = await asyncio.to_thread(
            input,
            style_text("  Approve scratch execution? [y/N]: ", Ansi.YELLOW),
        )
    finally:
        resume_esc_watcher()
    approved = answer.strip().lower() in ("y", "yes")
    if approved:
        print(style_text("  ✓ Approved.\n", Ansi.GREEN))
        resume_active_spinner("Running scratch Python")
    else:
        print(style_text("  ✗ Declined.\n", Ansi.RED))
        resume_active_spinner("Thinking")
    return approved


def discover_bound_tools(agent: Any) -> list[tuple[str, str]]:
    """Introspect compiled LangGraph nodes to list all bound tools."""
    found: dict[str, str] = {}
    nodes = getattr(agent, "nodes", {}) or {}
    for node in nodes.values():
        bound = getattr(node, "bound", None)
        tools_by_name = getattr(bound, "tools_by_name", None)
        if isinstance(tools_by_name, dict):
            for name, tool_obj in tools_by_name.items():
                desc = getattr(tool_obj, "description", "") or ""
                first_line = desc.strip().splitlines()[0] if desc.strip() else ""
                found[name] = first_line
    return sorted(found.items())


async def _interactive_register_skill(script_name: str) -> bool:
    """Interactively test and register an existing script from /skills/."""
    import ast
    from skills_engine import _inspect_argparse_args, _uses_argparse

    resolved_name, path_or_err = resolve_skill_path(script_name)
    if resolved_name is None:
        print(style_text(f"\n{path_or_err}\n", Ansi.RED))
        return False
    script_path = path_or_err
    assert isinstance(script_path, Path)

    if not script_path.exists():
        print(style_text(f"\nERROR: '{resolved_name}' does not exist in workspace/skills/.\n", Ansi.RED))
        return False

    tree, syntax_err = validate_syntax(script_path)
    if syntax_err or tree is None:
        print(style_text(f"\n{syntax_err}\n", Ansi.RED))
        return False

    default_doc = ((ast.get_docstring(tree) or "").strip().splitlines() or [""])[0]
    argparse_info = _inspect_argparse_args(tree) if _uses_argparse(tree) else {}

    print(f"\n{style_text(f'Registering /skills/{resolved_name}', Ansi.BOLD, Ansi.CYAN)}")
    if argparse_info:
        detected_str = ", ".join(
            f"{k} ({'positional' if v['positional'] else v['flag']})"
            for k, v in argparse_info.items()
        )
        print(style_text(f"  Detected argparse params: {detected_str}", Ansi.DIM))

    desc_prompt = f"  Description [{default_doc}]: " if default_doc else "  Description: "
    desc = (await asyncio.to_thread(input, desc_prompt)).strip() or default_doc
    if not desc:
        print(style_text("  Aborted: description is required.\n", Ansi.YELLOW))
        return False

    usage = (await asyncio.to_thread(input, "  Example usage args (optional): ")).strip()
    tags = (await asyncio.to_thread(input, "  Tags, comma-separated (optional): ")).strip()
    deps = (await asyncio.to_thread(input, "  PyPI dependencies, comma-separated (optional): ")).strip()
    test_args = (
        await asyncio.to_thread(
            input,
            f"  Verification test args [{usage or 'none'}]: ",
        )
    ).strip() or usage

    params_json = ""
    if argparse_info:
        promote_ans = (
            await asyncio.to_thread(
                input,
                f"  Promote as native tool 'skill_{script_path.stem}'? [Y/n]: ",
            )
        ).strip().lower()
        if promote_ans in ("", "y", "yes"):
            params_payload = [
                {
                    "name": pname,
                    "type": "string",
                    "description": f"Argument '{pname}'",
                    "required": bool(pinfo["positional"]),
                    "positional": bool(pinfo["positional"]),
                    "flag": str(pinfo["flag"]),
                }
                for pname, pinfo in argparse_info.items()
            ]
            params_json = json.dumps(params_payload)

    print(style_text(f"  Running verification test for {resolved_name}...", Ansi.CYAN))
    test_res = await execute_skill(resolved_name, script_args=test_args)
    if not test_res.ok:
        print(style_text(f"\nVerification failed — skill was NOT registered:\n{test_res.format_output()}\n", Ansi.RED))
        return False

    reg_msg = await register_verified_skill(
        script_name=resolved_name,
        description=desc,
        usage=usage,
        tags=tags,
        dependencies=deps,
        params_json=params_json,
    )
    color = Ansi.RED if reg_msg.startswith("ERROR:") else Ansi.GREEN
    print(style_text(f"\n{reg_msg}\n", color))
    return not reg_msg.startswith("ERROR:")


async def handle_skills_command(arg: str) -> bool:
    """Handle /skills [list [q] | inspect | register | unregister | delete | prune].
    Returns True if registry/files changed (so caller may reload promoted tools).
    """
    tokens = arg.split(maxsplit=1) if arg else []
    sub = tokens[0].lower() if tokens else "list"
    sub_arg = tokens[1].strip() if len(tokens) > 1 else ""

    if sub == "list":
        print(f"\n{format_skill_list(query=sub_arg)}\n")
        return False

    if sub == "register":
        if not sub_arg:
            print(style_text("\nUsage: /skills register <script_name>\n", Ansi.YELLOW))
            return False
        return await _interactive_register_skill(sub_arg)

    if sub == "unregister":
        if not sub_arg:
            print(style_text("\nUsage: /skills unregister <script_name>\n", Ansi.YELLOW))
            return False
        result = unregister_skill_by_name(sub_arg)
        color = Ansi.RED if result.startswith("ERROR:") else Ansi.GREEN
        print(style_text(f"\n{result}\n", color))
        return not result.startswith("ERROR:")

    if sub in ("pin", "unpin"):
        if not sub_arg:
            print(style_text(f"\nUsage: /skills {sub} <script_name>\n", Ansi.YELLOW))
            return False
        result = pin_skill_by_name(sub_arg, pinned=(sub == "pin"))
        color = Ansi.RED if result.startswith("ERROR:") else Ansi.GREEN
        print(style_text(f"\n{result}\n", color))
        return not result.startswith("ERROR:")

    if sub == "adopt":
        registry = load_registry()
        unregistered = sorted(
            p.relative_to(SKILLS_DIR).as_posix()
            for p in SKILLS_DIR.rglob("*.py")
            if p.is_file() and p.relative_to(SKILLS_DIR).as_posix() not in registry
        )
        if not unregistered:
            print(style_text("\nAll scripts in /skills/ are already registered!\n", Ansi.GREEN))
            return False

        print(
            f"\n{style_text(f'Adopting {len(unregistered)} unregistered script(s)', Ansi.BOLD, Ansi.CYAN)}"
        )
        changed_any = False
        for idx, name in enumerate(unregistered, start=1):
            script_path = SKILLS_DIR / name
            lines = script_path.read_text(encoding="utf-8", errors="replace").splitlines()
            print(f"\n{style_text(f'[{idx}/{len(unregistered)}] {name} ({len(lines)} lines)', Ansi.YELLOW, Ansi.BOLD)}")
            for lno, line in enumerate(lines[:10], start=1):
                print(f"  {style_text(f'{lno:>2} │', Ansi.GRAY)} {line}")
            if len(lines) > 10:
                print(style_text(f"  ... ({len(lines) - 10} more lines)", Ansi.GRAY))

            choice = (
                await asyncio.to_thread(
                    input,
                    style_text("  Action — [r]egister, [d]elete, [s]kip, [q]uit: ", Ansi.CYAN),
                )
            ).strip().lower()
            if choice in ("q", "quit"):
                break
            if choice in ("d", "delete"):
                print(style_text(f"  {delete_skill_by_name(name)}", Ansi.GREEN))
                changed_any = True
            elif choice in ("r", "register"):
                if await _interactive_register_skill(name):
                    changed_any = True
        print()
        return changed_any

    if sub == "inspect":
        if not sub_arg:
            print(style_text("\nUsage: /skills inspect <script_name>\n", Ansi.YELLOW))
            return False
        resolved_name, path_or_err = resolve_skill_path(sub_arg)
        if resolved_name is None:
            print(style_text(f"\n{path_or_err}\n", Ansi.RED))
            return False
        script_path = path_or_err
        assert isinstance(script_path, Path)

        registry = load_registry()
        meta = registry.get(resolved_name)
        print(f"\n{style_text(f'Skill: {resolved_name}', Ansi.BOLD, Ansi.CYAN)}")
        if meta:
            print(style_text("  Registry metadata:", Ansi.BOLD))
            print(f"    description: {meta.get('description', '')}")
            print(f"    usage:       {meta.get('usage', '')}")
            if meta.get("tags"):
                print(f"    tags:        {', '.join(meta['tags'])}")
            if meta.get("dependencies"):
                print(f"    deps:        {', '.join(meta['dependencies'])}")
            avg_ms = meta.get("avg_duration_ms")
            speed_str = f", avg {avg_ms:.0f}ms" if avg_ms else ""
            print(
                f"    health:      {meta.get('success_count', 0)}/{meta.get('run_count', 0)} ok{speed_str} "
                f"(consecutive failures: {meta.get('consecutive_failures', 0)})"
            )
            if meta.get("pinned"):
                print(f"    pinned:      yes (★ prioritized for native tool promotion)")
            print(f"    sha256:      {str(meta.get('sha256', ''))[:12]}")
            if meta.get("parameters"):
                print(f"    promoted:    skill_{Path(resolved_name).stem} ({len(meta['parameters'])} params)")
            if meta.get("last_error"):
                print(style_text(f"    last_error:  {meta['last_error']}", Ansi.RED))
        else:
            print(style_text("  (Unregistered)", Ansi.DIM))

        if script_path.exists():
            print(style_text("\n  Source:", Ansi.BOLD))
            for idx, line in enumerate(script_path.read_text(encoding="utf-8").splitlines(), start=1):
                print(f"    {style_text(f'{idx:>3} │', Ansi.GRAY)} {line}")
        else:
            print(style_text("  [File missing on disk]", Ansi.RED))
        print()
        return False

    if sub == "delete":
        if not sub_arg:
            print(style_text("\nUsage: /skills delete <script_name>\n", Ansi.YELLOW))
            return False
        result = delete_skill_by_name(sub_arg)
        color = Ansi.RED if result.startswith("ERROR:") else Ansi.GREEN
        print(style_text(f"\n{result}\n", color))
        return not result.startswith("ERROR:")

    if sub == "prune":
        orphans = prune_registry()
        if orphans:
            print(style_text(f"\nPruned {len(orphans)} missing skill(s): {', '.join(orphans)}\n", Ansi.GREEN))
            return True
        print(style_text("\nRegistry is clean — no missing files.\n", Ansi.DIM))
        return False

    # Fallback: treat unrecognized arg as a search query for list_skills
    print(f"\n{format_skill_list(query=arg)}\n")
    return False


async def print_state(agent: Any, config: dict[str, Any], stats: SessionStats) -> None:
    snapshot = await agent.aget_state(config)
    values = snapshot.values or {}
    messages = values.get("messages", [])
    counts: dict[str, int] = {}
    for msg in messages:
        kind = getattr(msg, "type", type(msg).__name__)
        counts[kind] = counts.get(kind, 0) + 1

    print(f"\n{style_text('Session State', Ansi.BOLD, Ansi.CYAN)}")
    print(f"  Thread:     {stats.thread_id}")
    print(f"  Turns:      {stats.turns} (tokens in={stats.in_tokens:,} out={stats.out_tokens:,})")
    print(f"  Next nodes: {list(snapshot.next) if snapshot.next else '[] (idle)'}")
    print(f"  Messages:   {len(messages)} {counts}")
    if "todos" in values and values["todos"]:
        print(f"  Todos ({len(values['todos'])}):")
        for item in values["todos"]:
            if isinstance(item, dict):
                print(f"    [{item.get('status', '?')}] {item.get('content', '')}")
            else:
                print(f"    {item}")
    print()


async def print_history(agent: Any, config: dict[str, Any], limit: int = 10) -> None:
    snapshot = await agent.aget_state(config)
    messages = (snapshot.values or {}).get("messages", [])
    if not messages:
        print(style_text("\n(No messages in current thread.)\n", Ansi.DIM))
        return

    print(
        f"\n{style_text(f'Last {min(limit, len(messages))} of {len(messages)} messages', Ansi.BOLD, Ansi.CYAN)}"
    )
    start_idx = max(1, len(messages) - limit + 1)
    for idx, msg in enumerate(messages[-limit:], start=start_idx):
        kind = getattr(msg, "type", type(msg).__name__)
        content = preview(format_content(getattr(msg, "content", "")), max_len=160)
        tool_calls = getattr(msg, "tool_calls", None) or []
        tc_suffix = (
            style_text(
                f" [tools: {', '.join(tc.get('name', '?') for tc in tool_calls)}]",
                Ansi.YELLOW,
            )
            if tool_calls
            else ""
        )
        color = {
            "human": Ansi.CYAN,
            "ai": Ansi.GREEN,
            "tool": Ansi.MAGENTA,
        }.get(kind, Ansi.GRAY)
        print(f"  {style_text(f'{idx:>3}.', Ansi.DIM)} {style_text(f'[{kind}]', color)} {content}{tc_suffix}")
    print()


async def export_session(
    agent: Any, config: dict[str, Any], stats: SessionStats, target: str
) -> None:
    snapshot = await agent.aget_state(config)
    messages = (snapshot.values or {}).get("messages", [])
    if not messages:
        print(style_text("\n(Nothing to export — thread is empty.)\n", Ansi.DIM))
        return

    exports_dir = WORKSPACE_DIR / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    if target:
        out_path = Path(target)
        if not out_path.is_absolute():
            out_path = exports_dir / out_path
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = exports_dir / f"session_{stats.thread_id[:8]}_{stamp}.md"

    lines = [
        f"# DeepAgent Session `{stats.thread_id}`",
        f"- Exported: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"- Turns: {stats.turns} | Tokens: in={stats.in_tokens:,}, out={stats.out_tokens:,}",
        "",
    ]
    for msg in messages:
        kind = getattr(msg, "type", type(msg).__name__).upper()
        name = getattr(msg, "name", None)
        heading = f"## {kind}" + (f" (`{name}`)" if name else "")
        lines.append(heading)
        tool_calls = getattr(msg, "tool_calls", None) or []
        if tool_calls:
            lines.append("```json")
            lines.append(json.dumps(tool_calls, indent=2, ensure_ascii=False))
            lines.append("```")
        content = format_content(getattr(msg, "content", "")).strip()
        if content:
            lines.append(content)
        lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    rel = out_path.relative_to(ROOT_DIR) if out_path.is_relative_to(ROOT_DIR) else out_path
    print(style_text(f"\nExported {len(messages)} messages to {rel}\n", Ansi.GREEN))


async def main() -> None:
    cfg = parse_args()
    stats = SessionStats(thread_id=str(uuid.uuid4()))
    configure_approval(
        cfg.confirm_skills,
        callback=prompt_skill_approval,
        package_callback=prompt_package_approval,
        scratch_callback=prompt_scratch_approval,
    )
    session = build_prompt_session(lambda: cfg, lambda: stats)

    async with create_checkpointer() as (checkpointer, checkpointer_desc):
        agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
        loaded_registry_version = get_registry_version()
        subagent_names = [r["name"] for r in team_summary[1:]]
        print_banner(
            cfg,
            checkpointer_desc,
            stats.thread_id,
            promoted_count=promoted_count,
            subagent_names=subagent_names,
        )

        while True:
            try:
                config = {
                    "configurable": {"thread_id": stats.thread_id},
                    "recursion_limit": cfg.recursion_limit,
                }
                prompt = await session.prompt_async([("class:prompt", "❯ ")])
                stripped = prompt.strip()
                if not stripped:
                    continue

                # Escape '//' to send a literal message starting with '/'
                if stripped.startswith("//"):
                    prompt = stripped[1:]
                elif stripped.startswith("/"):
                    parts = stripped.split(maxsplit=1)
                    cmd = parts[0].lower()
                    arg = parts[1].strip() if len(parts) > 1 else ""

                    if cmd in ("/exit", "/quit"):
                        break
                    if cmd == "/help":
                        print_help()
                        continue
                    if cmd in ("/clean", "/clear", "/new"):
                        stats = SessionStats(thread_id=str(uuid.uuid4()))
                        print(
                            style_text(
                                f"\n── Context cleared. New session: {stats.thread_id[:8]} ──\n",
                                Ansi.CYAN,
                            )
                        )
                        continue
                    if cmd == "/debug":
                        cfg.debug = not cfg.debug
                        agent.debug = cfg.debug
                        state_label = style_text("ON", Ansi.YELLOW, Ansi.BOLD) if cfg.debug else style_text("OFF", Ansi.DIM)
                        print(f"\nDebug tracing: {state_label}\n")
                        continue
                    if cmd == "/team":
                        cfg.team_mode = not cfg.team_mode
                        agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                        loaded_registry_version = get_registry_version()
                        if cfg.team_mode:
                            names = ", ".join(r["name"] for r in team_summary[1:])
                            print(style_text(f"\nSwitched to multi-agent team mode ({names}).\n", Ansi.MAGENTA))
                        else:
                            print(style_text("\nSwitched to single-agent mode.\n", Ansi.GREEN))
                        continue
                    if cmd == "/agents":
                        print_agents(team_summary, cfg.team_mode)
                        continue
                    if cmd == "/confirm":
                        cfg.confirm_skills = not cfg.confirm_skills
                        configure_approval(
                            cfg.confirm_skills,
                            callback=prompt_skill_approval,
                            package_callback=prompt_package_approval,
                            scratch_callback=prompt_scratch_approval,
                        )
                        state_label = style_text("ON", Ansi.YELLOW, Ansi.BOLD) if cfg.confirm_skills else style_text("OFF", Ansi.DIM)
                        print(f"\nSkill & package approval gate: {state_label}\n")
                        continue
                    if cmd == "/venv":
                        v_tokens = arg.split(maxsplit=1) if arg else []
                        v_sub = v_tokens[0].lower() if v_tokens else "status"
                        v_arg = v_tokens[1].strip() if len(v_tokens) > 1 else ""
                        if v_sub == "status":
                            print(f"\n{get_python_env_summary()}\n")
                        elif v_sub == "reset":
                            print(style_text("\nRecreating workspace/.venv...", Ansi.CYAN))
                            res = await reset_skill_venv()
                            color = Ansi.RED if res.startswith("ERROR:") else Ansi.GREEN
                            print(style_text(f"{res}\n", color))
                        elif v_sub == "install":
                            if not v_arg:
                                print(style_text("\nUsage: /venv install <pkg1> [pkg2 ...]\n", Ansi.YELLOW))
                            else:
                                print(style_text(f"\nInstalling into workspace/.venv: {v_arg}...", Ansi.CYAN))
                                res = await install_skill_packages_impl(v_arg)
                                color = Ansi.RED if res.startswith("ERROR:") else Ansi.GREEN
                                print(style_text(f"{res}\n", color))
                        else:
                            print(style_text("\nUsage: /venv [status | install <pkgs> | reset]\n", Ansi.YELLOW))
                        continue
                    if cmd == "/reload":
                        agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                        loaded_registry_version = get_registry_version()
                        print(
                            style_text(
                                f"\n↻ Reloaded agent ({promoted_count} promoted skill tool(s)).\n",
                                Ansi.GREEN,
                            )
                        )
                        continue
                    if cmd == "/model":
                        if not arg:
                            print(f"\nCurrent model: {cfg.model} @ {cfg.base_url}\n")
                        else:
                            cfg.model = arg
                            agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                            loaded_registry_version = get_registry_version()
                            print(style_text(f"\nSwitched model to: {cfg.model}\n", Ansi.GREEN))
                        continue
                    if cmd == "/reasoning":
                        if not arg:
                            print(
                                f"\nReasoning effort: {cfg.reasoning_effort} "
                                f"(budget={cfg.thinking_budget:,})\n"
                            )
                        elif arg not in VALID_REASONING_EFFORTS:
                            print(
                                style_text(
                                    f"\nChoose one of: {', '.join(VALID_REASONING_EFFORTS)}\n",
                                    Ansi.YELLOW,
                                )
                            )
                        else:
                            cfg.reasoning_effort = arg
                            agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                            loaded_registry_version = get_registry_version()
                            print(
                                style_text(
                                    f"\nSwitched reasoning effort to: {cfg.reasoning_effort}\n",
                                    Ansi.GREEN,
                                )
                            )
                        continue
                    if cmd == "/penalty":
                        if not arg:
                            print(
                                f"\nSampling & repetition guard:\n"
                                f"  temperature:             {cfg.temperature}\n"
                                f"  repetition_penalty:      {cfg.repetition_penalty} (ctx={cfg.repetition_context_size})\n"
                                f"  frequency_penalty:       {cfg.frequency_penalty}\n"
                                f"  presence_penalty:        {cfg.presence_penalty}\n"
                                f"  client max_repeat_lines: {cfg.max_repeat_lines or 'off'}\n"
                                f"  Usage: /penalty <rep> [freq] [pres]  (e.g. /penalty 1.12 0.15)\n"
                            )
                        else:
                            vals = arg.split()
                            try:
                                cfg.repetition_penalty = float(vals[0])
                                if len(vals) >= 2:
                                    cfg.frequency_penalty = float(vals[1])
                                if len(vals) >= 3:
                                    cfg.presence_penalty = float(vals[2])
                            except ValueError:
                                print(
                                    style_text(
                                        "\nUsage: /penalty <rep> [freq] [pres] (numbers, e.g. /penalty 1.12 0.15)\n",
                                        Ansi.YELLOW,
                                    )
                                )
                                continue
                            agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                            loaded_registry_version = get_registry_version()
                            print(
                                style_text(
                                    f"\nUpdated penalties: rep={cfg.repetition_penalty}, "
                                    f"freq={cfg.frequency_penalty}, pres={cfg.presence_penalty}\n",
                                    Ansi.GREEN,
                                )
                            )
                        continue
                    if cmd == "/thinking":
                        if not arg:
                            idx = VALID_THINKING_MODES.index(cfg.thinking_display)
                            cfg.thinking_display = VALID_THINKING_MODES[
                                (idx + 1) % len(VALID_THINKING_MODES)
                            ]
                            print(
                                style_text(
                                    f"\nThinking display: {cfg.thinking_display}\n",
                                    Ansi.GREEN,
                                )
                            )
                        elif arg not in VALID_THINKING_MODES:
                            print(
                                style_text(
                                    f"\nChoose one of: {', '.join(VALID_THINKING_MODES)}\n",
                                    Ansi.YELLOW,
                                )
                            )
                        else:
                            cfg.thinking_display = arg
                            print(
                                style_text(
                                    f"\nThinking display: {cfg.thinking_display}\n",
                                    Ansi.GREEN,
                                )
                            )
                        continue
                    if cmd == "/backend":
                        if not arg:
                            print(f"\nCurrent backend: {cfg.backend_kind}\n")
                        elif arg not in VALID_BACKENDS:
                            print(
                                style_text(
                                    f"\nChoose one of: {', '.join(VALID_BACKENDS)}\n",
                                    Ansi.YELLOW,
                                )
                            )
                        else:
                            cfg.backend_kind = arg
                            agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                            loaded_registry_version = get_registry_version()
                            msg = f"\nSwitched backend to: {cfg.backend_kind}"
                            if cfg.backend_kind == "shell":
                                msg += " (WARNING: host shell execute enabled)"
                            print(style_text(msg + "\n", Ansi.YELLOW if cfg.backend_kind == "shell" else Ansi.GREEN))
                        continue
                    if cmd == "/tools":
                        bound_tools = discover_bound_tools(agent)
                        if bound_tools:
                            print(f"\n{style_text(f'Bound tools ({len(bound_tools)})', Ansi.BOLD, Ansi.CYAN)}")
                            for name, desc in bound_tools:
                                color = Ansi.MAGENTA if name.startswith("skill_") else Ansi.GREEN
                                print(f"  {style_text(f'• {name}', color)}: {desc}")
                        else:
                            custom = get_agent_tools(cfg.enable_web_search, cfg.promote_skills)
                            print(f"\n{style_text(f'Custom tools ({len(custom)})', Ansi.BOLD, Ansi.CYAN)}")
                            for t in custom:
                                color = Ansi.MAGENTA if t.name.startswith("skill_") else Ansi.GREEN
                                print(f"  {style_text(f'• {t.name}', color)}: {t.description.splitlines()[0]}")
                        print()
                        continue
                    if cmd == "/skills":
                        changed = await handle_skills_command(arg)
                        if changed:
                            agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                            loaded_registry_version = get_registry_version()
                            print(
                                style_text(
                                    f"↻ Reloaded agent & skill index ({promoted_count} promoted skill tool(s)).\n",
                                    Ansi.MAGENTA,
                                )
                            )
                        continue
                    if cmd == "/graph":
                        print_graph(agent)
                        continue
                    if cmd == "/state":
                        await print_state(agent, config, stats)
                        continue
                    if cmd == "/history":
                        limit = int(arg) if arg.isdigit() else 10
                        await print_history(agent, config, limit=limit)
                        continue
                    if cmd == "/workflow":
                        print_workflow(stats)
                        continue
                    if cmd == "/inspect":
                        print_inspect(stats)
                        continue
                    if cmd == "/export":
                        await export_session(agent, config, stats, arg)
                        continue

                    print(
                        style_text(
                            f"\nUnknown command: {cmd} (type /help, or prefix with // to send literally)\n",
                            Ansi.YELLOW,
                        )
                    )
                    continue

                coro = (
                    run_turn_streaming(agent, prompt, config, cfg, stats)
                    if cfg.stream
                    else run_turn_invoke(agent, prompt, config, stats)
                )
                turn_task = asyncio.create_task(coro)
                watcher = DoubleEscWatcher(
                    on_cancel=turn_task.cancel,
                    on_first_esc=flash_esc_hint,
                )
                with watcher:
                    try:
                        await turn_task
                    except asyncio.CancelledError:
                        if watcher.triggered:
                            print(style_text("\n⏹ Stopped (Esc ×2).\n", Ansi.YELLOW))
                            continue
                        raise
                    except RepetitionLoopError as exc:
                        print(
                            style_text(
                                f"\n⚠ Repetition loop detected ({exc}) — stopped generation.\n"
                                f"  Tip: raise penalties with `/penalty 1.15 0.2` or bump `--temperature`.\n",
                                Ansi.YELLOW,
                            )
                        )
                        continue

                # Hot-reload agent if skills registry changed (updates live Skill Index + promoted tools)
                if get_registry_version() != loaded_registry_version:
                    prev_promoted = promoted_count
                    agent, promoted_count, team_summary = build_agent(cfg, checkpointer)
                    loaded_registry_version = get_registry_version()
                    if promoted_count != prev_promoted:
                        print(
                            style_text(
                                f"↻ Hot-reloaded agent & skill index ({promoted_count} promoted native skill tool(s)).\n",
                                Ansi.MAGENTA,
                            )
                        )
                    else:
                        print(
                            style_text(
                                "↻ Hot-reloaded live skill index for future turns.\n",
                                Ansi.DIM,
                            )
                        )

            except KeyboardInterrupt:
                print(style_text("\n[interrupted]\n", Ansi.YELLOW))
                continue
            except EOFError:
                break
            except Exception as exc:
                print(style_text(f"\n[ERROR] {type(exc).__name__}: {exc}\n", Ansi.RED))
                if cfg.debug:
                    traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())
