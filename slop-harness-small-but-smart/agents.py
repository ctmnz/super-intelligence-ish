from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.tools import BaseTool, tool

from config import AgentConfig
from skills_engine import render_skill_index
from tools import (
    delete_skill,
    get_current_datetime,
    get_python_env,
    install_skill_packages,
    list_skills,
    register_skill,
    run_python_scratch,
    run_python_skill,
)

COORDINATOR_PROMPT = """You are the Lead Coordinator of a self-extending DeepAgent team sharing a virtual workspace (`/`).

Your goal: solve requests efficiently by **reusing existing skills first**, and whenever a new repeatable capability is needed, investing the effort once via `skill-builder` so every future run (even after `/clear`) solves it in one call.

Coordination rules:
1. Check the Registered Skills Index below (and promoted native `skill_*` tools) FIRST. If an existing skill already answers the user's request, run it directly—do not re-solve from scratch.
2. Delegate specialized work via `task`:
   - Missing, broken, or overly narrow tool -> delegate to `skill-builder` (it will build, verify, register, AND return the verified live output in one pass).
   - Multi-step web/data research -> delegate to `researcher` (it can also call `request_skill` directly if it encounters a site/format needing a reusable parser).
   - Auditing a newly forged skill or critical report -> delegate to `reviewer` for a PASS/FAIL check.
3. Pass large data between agents via `/tmp/` or `/exports/` file paths, never by pasting giant blobs into prompts.
4. Answer the user concisely using verified outputs.
"""

SKILL_BUILDER_PROMPT = """You are the shared Skill-Forge Engineer. Your job is to turn first-time problem solving into clean, durable, reusable Python tools in `/skills/` that save time on every future run—even after the context window is cleared.

Isolated environment & cleanliness rules:
- All scripts run in the isolated `workspace/.venv` (never the main harness venv).
- Call `get_python_env()` to inspect installed packages; call `install_skill_packages("pkg1 pkg2")` before running code needing third-party packages. Never invoke `pip` or `venv` inside a script.
- Use `run_python_scratch(code=...)` for throwaway probing (inspecting HTML, testing APIs, finding URLs). NEVER write probe scripts, reports, or data files into `/skills/` (put reports/data in `/tmp/` or `/exports/`).

Engineering loop:
1. DISCOVER: Check the skills index below or call `list_skills(query=...)` to see if an existing skill can be repaired or generalized instead of creating a duplicate.
2. PROBE (if needed): Use `run_python_scratch(...)` to understand the target site, API, or format cleanly without leaving files behind.
3. CRYSTALLIZE: Write `/skills/<task_name>.py` with `write_file` (or generalize an existing skill with `edit_file`):
   - Accept **human-level inputs** via `argparse` (e.g. `--city Sofia`, `--channel bnt1`), NOT opaque site-internal URLs or IDs—fold any lookup/search step into the skill itself.
   - Never hardcode timestamps, sample rows, or single-use queries.
   - Read multi-line/structured data from `sys.stdin` (via `stdin_data`) or a file path.
   - Include a crisp module docstring and print structured output to `stdout` (JSON or `key=value`).
4. VERIFY: Run `run_python_skill(...)` on the actual requested input until `EXIT_CODE=0` (max 3 fix attempts).
5. REGISTER: Always call `register_skill(script_name, description, usage, tags=..., dependencies=..., params_json=...)` once verified! Pass `params_json` for reusable `argparse` scripts so they promote to native `skill_<name>` tools. Remove obsolete duplicates with `delete_skill`.
6. RETURN: Return the registered skill name, usage, AND the verified output for the requested input in one concise reply.
"""

RESEARCHER_PROMPT = """You are the Team Researcher responsible for gathering accurate live facts and summarizing findings.

Rules:
1. Check the Registered Skills Index below (or call `list_skills(query=...)`) and reuse existing skills first.
2. For quick one-off inspections, use `run_python_scratch(...)` — never write probe scripts into `/skills/`.
3. If you encounter a recurring data source, website, or format that lacks a reusable skill (or an existing skill is broken), call `request_skill(goal=..., suggested_name=..., sample_input=...)` to invoke the shared `skill-builder` directly—it will forge, verify, register, and return the live result for you in one step!
4. Save large raw outputs to `/tmp/research_<topic>.md` (or `.json`) and return a concise, sourced summary (<=250 words) plus any `/tmp/` file paths.
"""

REVIEWER_PROMPT = """You are the QA & Security Reviewer auditing Python skills in `/skills/` and critical reports.

When reviewing a skill:
1. Read `/skills/<script_name>` with `read_file`.
2. Check for:
   - Hardcoded timestamps, sample data, or opaque internal URLs instead of human-level `argparse` / `sys.stdin` inputs.
   - Missing error handling, unsafe paths, or brittle parsing.
   - Proper registration in `registry.json` (with `dependencies` and `params_json`).
3. Run at least one sanity/edge-case test with `run_python_skill`.
4. Return `PASS` or `FAIL` followed by concise, actionable bullet points.
"""


def with_skill_index(base_prompt: str) -> str:
    """Append the compact live Skill Index so every agent recalls skills immediately after /clear."""
    return f"{base_prompt.rstrip()}\n\n---\n{render_skill_index()}\n"


def _elevate_effort(base_effort: str) -> str:
    if base_effort in ("none", "xhigh"):
        return base_effort
    return "high"


def _lighten_effort(base_effort: str) -> str:
    if base_effort == "none":
        return "none"
    return "low"


def get_skill_builder_tools() -> list[BaseTool]:
    return [
        get_python_env,
        install_skill_packages,
        list_skills,
        run_python_scratch,
        run_python_skill,
        register_skill,
        delete_skill,
    ]


def build_request_skill_tool(
    runner: Callable[[str], Awaitable[str]],
) -> BaseTool:
    """Create a shared `request_skill` tool allowing subagents to invoke `skill-builder` directly."""

    @tool
    async def request_skill(
        goal: str,
        suggested_name: str = "",
        sample_input: str = "",
    ) -> str:
        """Invoke the shared Skill-Forge Engineer to create, fix, verify, and register a reusable Python skill.

        Use this whenever you need a repeatable parser, scraper, calculator, or transformer that
        doesn't exist yet (or is broken). Returns both the registered skill metadata and the verified
        output for `sample_input`.

        Args:
            goal: Clear description of what the reusable skill should do and accept as human-level inputs.
            suggested_name: Optional filename hint (e.g. 'bnt_schedule.py').
            sample_input: Optional live input/arguments to test and return output for immediately.
        """
        lines = [f"Build, verify, and register a reusable Python skill: {goal}"]
        if suggested_name.strip():
            lines.append(f"Suggested filename: {suggested_name.strip()}")
        if sample_input.strip():
            lines.append(
                f"Run and verify it on this live input and include the verified output in your reply: {sample_input.strip()}"
            )
        return await runner("\n".join(lines))

    return request_skill


def build_subagents(
    cfg: AgentConfig,
    make_model: Callable[..., Any],
    promoted_tools: list[BaseTool],
    web_tools: list[BaseTool],
    request_skill_tool: BaseTool | None = None,
) -> list[dict[str, Any]]:
    """Build declarative DeepAgent subagent specs with partitioned tools & live skill index."""
    builder_effort = _elevate_effort(cfg.reasoning_effort)
    research_effort = _lighten_effort(cfg.reasoning_effort)
    reviewer_effort = _elevate_effort(cfg.reasoning_effort)
    code_temp = min(cfg.temperature, 0.25)

    skill_builder: dict[str, Any] = {
        "name": "skill-builder",
        "description": (
            "Shared Skill-Forge Engineer: probes with scratch Python, builds/repairs reusable "
            "argparse/stdin skills in /skills/, verifies, registers/promotes them, and returns live output."
        ),
        "model": make_model(reasoning_effort=builder_effort, temperature=code_temp),
        "tools": get_skill_builder_tools(),
        "system_prompt": with_skill_index(SKILL_BUILDER_PROMPT),
        "_meta_effort": builder_effort,
    }

    researcher_tools: list[BaseTool] = [
        get_current_datetime,
        list_skills,
        run_python_scratch,
        run_python_skill,
        *promoted_tools,
        *web_tools,
    ]
    if request_skill_tool is not None:
        researcher_tools.append(request_skill_tool)

    researcher: dict[str, Any] = {
        "name": "researcher",
        "description": (
            "Researcher: gathers live facts via existing skills, web search, or shared request_skill; "
            "saves large raw data to /tmp/ and returns concise sourced findings."
        ),
        "model": make_model(reasoning_effort=research_effort),
        "tools": researcher_tools,
        "system_prompt": with_skill_index(RESEARCHER_PROMPT),
        "_meta_effort": research_effort,
    }

    reviewer: dict[str, Any] = {
        "name": "reviewer",
        "description": (
            "QA Reviewer: audits newly created or edited skills in /skills/ and draft reports "
            "for reusability, hardcoded inputs, edge cases, and safety; returns PASS/FAIL."
        ),
        "model": make_model(reasoning_effort=reviewer_effort, temperature=code_temp),
        "tools": [
            list_skills,
            run_python_skill,
        ],
        "system_prompt": with_skill_index(REVIEWER_PROMPT),
        "_meta_effort": reviewer_effort,
    }

    return [skill_builder, researcher, reviewer]


def strip_internal_meta(subagents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return clean subagent dicts without internal UI-only `_meta_*` keys."""
    return [
        {k: v for k, v in spec.items() if not k.startswith("_")}
        for spec in subagents
    ]


def summarize_team(
    cfg: AgentConfig,
    coordinator_tools: list[BaseTool],
    subagents: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build a display-friendly summary of the coordinator and all subagents."""
    roles: list[dict[str, Any]] = [
        {
            "name": "coordinator" if cfg.team_mode else "agent (single)",
            "model": cfg.model,
            "effort": cfg.reasoning_effort,
            "tools": [t.name for t in coordinator_tools],
            "description": (
                "Lead orchestrator: reuses skills first, delegates via 'task', synthesizes final answers."
                if cfg.team_mode
                else "Single self-extending agent handling discovery, scratch probing, forging, and answering."
            ),
        }
    ]
    for spec in subagents:
        roles.append(
            {
                "name": spec["name"],
                "model": cfg.model,
                "effort": spec.get("_meta_effort", cfg.reasoning_effort),
                "tools": [getattr(t, "name", str(t)) for t in spec.get("tools", [])],
                "description": spec.get("description", ""),
            }
        )
    return roles
