import re
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, tool

from skills_engine import (
    REGISTRY_FILE,
    ROOT_DIR,
    SKILLS_DIR,
    SKILL_VENV_DIR,
    WORKSPACE_DIR,
    delete_skill_by_name,
    execute_scratch,
    execute_skill,
    format_skill_list,
    get_python_env_summary,
    install_skill_packages_impl,
    load_registry,
    register_verified_skill,
    resolve_skill_path,
)

__all__ = [
    "AGENT_TOOLS",
    "REGISTRY_FILE",
    "ROOT_DIR",
    "SKILLS_DIR",
    "SKILL_VENV_DIR",
    "WORKSPACE_DIR",
    "build_promoted_skill_tools",
    "delete_skill",
    "get_agent_tools",
    "get_current_datetime",
    "get_python_env",
    "install_skill_packages",
    "list_skills",
    "register_skill",
    "resolve_skill_path",
    "run_python_scratch",
    "run_python_skill",
]


@tool
def get_current_datetime() -> str:
    """Return the current local date, time, and UTC offset."""
    now = datetime.now().astimezone()
    return now.strftime("%A, %B %d, %Y at %H:%M:%S %Z (%z)")


@tool
def get_python_env() -> str:
    """Inspect the isolated skills venv (workspace/.venv): Python version, timeouts, and installed PyPI packages."""
    return get_python_env_summary()


@tool
async def install_skill_packages(packages: str) -> str:
    """Install one or more PyPI packages into the isolated skills virtual environment (workspace/.venv).

    Use this before writing or running a skill that requires third-party packages
    (e.g. 'beautifulsoup4 lxml' or 'httpx>=0.27'). Never run pip from inside a skill script.

    Args:
        packages: Space- or comma-separated PyPI package specifiers (no flags or URLs).
    """
    return await install_skill_packages_impl(packages)


@tool
def list_skills(query: str = "") -> str:
    """List registered and unregistered Python skills in /skills/.

    Args:
        query: Optional keyword or tag substring to filter results.
    """
    return format_skill_list(query=query)


@tool
async def run_python_scratch(
    code: str,
    stdin_data: str = "",
    timeout: int | None = None,
) -> str:
    """Run ephemeral exploratory Python code inside workspace/.venv without creating a file in /skills/.

    Use this to probe HTML structures, inspect APIs, test regexes, or do one-off checks before
    writing a clean, reusable script in /skills/. The temporary file is deleted immediately after execution.

    Args:
        code: Complete Python source code to execute.
        stdin_data: Optional text/JSON/CSV payload piped to stdin.
        timeout: Optional execution timeout in seconds (clamped to configured max).
    """
    res = await execute_scratch(code=code, stdin_data=stdin_data, timeout=timeout)
    return res.format_output()


@tool
async def run_python_skill(
    script_name: str,
    script_args: str = "",
    stdin_data: str = "",
    timeout: int | None = None,
) -> str:
    """Execute a Python skill script from /skills/ in a sanitized subprocess and return stdout/stderr.

    Args:
        script_name: Filename in /skills/ (e.g. 'parse_logs.py').
        script_args: CLI flags/arguments (quoted args with spaces are supported).
        stdin_data: Optional multi-line text, CSV, or JSON payload piped to stdin.
        timeout: Optional execution timeout in seconds (clamped to configured max).
    """
    res = await execute_skill(
        script_name=script_name,
        script_args=script_args,
        stdin_data=stdin_data,
        timeout=timeout,
    )
    return res.format_output()


@tool
async def register_skill(
    script_name: str,
    description: str,
    usage: str = "",
    tags: str = "",
    dependencies: str = "",
    test_args: str = "",
    test_stdin: str = "",
    params_json: str = "",
) -> str:
    """Verify and register a Python skill in registry.json so it persists across sessions.

    The script must pass syntax validation AND either already have succeeded via
    run_python_skill at its current content hash, or pass a smoke test using test_args/test_stdin.

    Args:
        script_name: Filename inside /skills/ (e.g. 'weather.py').
        description: Concise description of what the skill does.
        usage: Example script_args string (e.g. '--city Sofia --days 7').
        tags: Comma-separated discovery tags (e.g. 'weather,web,forecast').
        dependencies: Optional comma- or space-separated third-party PyPI packages required in workspace/.venv.
        test_args: Optional CLI args to run a verification smoke test if not already run.
        test_stdin: Optional stdin payload for the verification smoke test.
        params_json: Optional JSON list of typed parameter specs to promote this skill into
            a native LangChain tool (e.g. '[{"name": "city", "type": "string", "description": "City name", "required": true}]').
    """
    return await register_verified_skill(
        script_name=script_name,
        description=description,
        usage=usage,
        tags=tags,
        dependencies=dependencies,
        test_args=test_args,
        test_stdin=test_stdin,
        params_json=params_json,
    )


@tool
def delete_skill(script_name: str) -> str:
    """Delete an obsolete or duplicate Python skill script and remove its registry.json entry."""
    return delete_skill_by_name(script_name)


def _build_web_search_tool() -> BaseTool:
    from langchain_community.tools import DuckDuckGoSearchResults

    ddg_search = DuckDuckGoSearchResults()

    @tool
    def web_search(query: str) -> str:
        """Search the web using DuckDuckGo for current events, facts, and URLs."""
        try:
            return str(ddg_search.invoke(query))
        except Exception as exc:
            return f"Search failed: {exc}"

    return web_search


def _sanitize_tool_name(script_name: str) -> str:
    stem = Path(script_name).stem
    safe = re.sub(r"[^a-zA-Z0-9_]+", "_", stem).strip("_").lower()
    return f"skill_{safe or 'unnamed'}"


def build_promoted_skill_tools(max_promoted: int = 8) -> list[BaseTool]:
    """Wrap top verified skills declaring `parameters` as native LangChain StructuredTools.

    Prioritizes pinned skills first, then highest reuse count, capped by `max_promoted`
    so tool JSON schemas never bloat the context window as the skill library grows.
    """
    if max_promoted <= 0:
        return []
    try:
        from pydantic import Field, create_model
    except ImportError:
        return []

    type_map: dict[str, type] = {
        "string": str,
        "str": str,
        "int": int,
        "integer": int,
        "float": float,
        "number": float,
        "bool": bool,
        "boolean": bool,
    }

    registry = load_registry()
    candidates = [
        (name, meta)
        for name, meta in registry.items()
        if isinstance(meta.get("parameters"), list)
        and meta["parameters"]
        and (SKILLS_DIR / name).exists()
    ]
    candidates.sort(
        key=lambda kv: (
            0 if kv[1].get("pinned") else 1,
            -int(kv[1].get("run_count", 0)),
            kv[0],
        )
    )

    promoted: list[BaseTool] = []
    seen_names: set[str] = set()

    for script_name, meta in candidates:
        if len(promoted) >= max_promoted:
            break
        params = meta["parameters"]

        tool_name = _sanitize_tool_name(script_name)
        if tool_name in seen_names:
            continue
        seen_names.add(tool_name)

        fields: dict[str, Any] = {}
        # param_key -> (flag, is_bool, is_positional)
        param_meta: list[tuple[str, str, bool, bool]] = []
        for p in params:
            pname = str(p["name"]).replace("-", "_")
            raw_type = str(p.get("type", "string")).lower()
            py_type = type_map.get(raw_type, str)
            desc = str(p.get("description", ""))
            required = bool(p.get("required", False))
            default = ... if required else p.get("default")
            if not required:
                py_type = py_type | None  # type: ignore[assignment]
            fields[pname] = (py_type, Field(default=default, description=desc))
            flag = str(p.get("flag", f"--{pname.replace('_', '-')}")).strip()
            is_positional = bool(p.get("positional", False)) or flag == ""
            is_bool = raw_type in ("bool", "boolean")
            param_meta.append((pname, flag, is_bool, is_positional))

        fields["stdin_data"] = (
            str,
            Field(default="", description="Optional multi-line input piped to stdin."),
        )

        args_model = create_model(f"{tool_name}_Args", **fields)

        def _make_runner(
            target_script: str,
            meta_list: list[tuple[str, str, bool, bool]],
        ):
            async def _runner(**kwargs: Any) -> str:
                import shlex

                stdin_val = str(kwargs.pop("stdin_data", "") or "")
                flag_tokens: list[str] = []
                pos_tokens: list[str] = []
                for key, flag, is_bool, is_positional in meta_list:
                    value = kwargs.get(key)
                    if value is None:
                        continue
                    if is_positional:
                        pos_tokens.append(str(value))
                    elif is_bool:
                        if value:
                            flag_tokens.append(flag)
                    else:
                        flag_tokens.extend([flag, str(value)])
                args_str = shlex.join([*flag_tokens, *pos_tokens])
                res = await execute_skill(
                    script_name=target_script,
                    script_args=args_str,
                    stdin_data=stdin_val,
                )
                return res.format_output()

            return _runner

        desc = str(meta.get("description", f"Run promoted skill {script_name}")).strip()
        promoted.append(
            StructuredTool.from_function(
                coroutine=_make_runner(script_name, param_meta),
                name=tool_name,
                description=f"{desc} [promoted from /skills/{script_name}]",
                args_schema=args_model,
            )
        )

    return promoted


def get_agent_tools(
    enable_web_search: bool = False,
    promote_skills: bool = True,
    max_promoted_skills: int = 8,
) -> list[BaseTool]:
    """Return the active tool list (core tools + optional web search + promoted skills)."""
    tools: list[BaseTool] = [
        get_current_datetime,
        get_python_env,
        install_skill_packages,
        list_skills,
        run_python_scratch,
        run_python_skill,
        register_skill,
        delete_skill,
    ]
    if enable_web_search:
        tools.append(_build_web_search_tool())
    if promote_skills:
        tools.extend(build_promoted_skill_tools(max_promoted=max_promoted_skills))
    return tools


AGENT_TOOLS = get_agent_tools(promote_skills=False)
