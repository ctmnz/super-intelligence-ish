"""LangGraph workflow orchestrating a LangChain Deep Agent for each Kanban task."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional, TypedDict

from deepagents import create_deep_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from app.agents.backends import NormalizedFilesystemBackend, NormalizedLocalShellBackend
from app.agents.tools import build_board_tools
from app.config import (
    AGENT_DEFAULT_MAX_STEPS,
    AGENT_LOOP_REPEAT_THRESHOLD,
    AGENT_MAX_AUTO_CONTINUATIONS,
    AGENT_MIN_RECURSION_LIMIT,
    AGENT_STEP_TIMEOUT,
    SHELL_EXEC_TIMEOUT,
)
from app.database import Database
from app.events import EventBus
from app.models import CIConfig, TaskLane
from app.services import git_service
from app.services.inference import build_chat_model

logger = logging.getLogger(__name__)

ModelFactory = Callable[[dict[str, Any]], BaseChatModel]


class FactoryTaskState(TypedDict, total=False):
    task_id: str
    agent_id: str
    project_id: str
    repo_path: str
    branch_name: str
    current_lane: str
    agent_summary: str
    diff_summary: str
    test_passed: bool
    test_output: str
    error: str
    succeeded: bool


DEFAULT_SYSTEM_PROMPT = """You are an autonomous Software Factory engineering agent working on a real Git repository.

Workflow rules:
1. REQUIRED FIRST STEP: After briefly inspecting the repository (or immediately if clear), call `create_task_plan(steps=[...])` with a clear, concise step-by-step plan of 3-6 subtasks so the user can track your progress on the Kanban card.
2. As you complete each subtask, call `update_plan_step(step_number=N, status='completed')` so the Kanban card stays accurately updated in real time.
3. TOOL EFFICIENCY (CRITICAL — avoid hitting step limits):
   - Do NOT call `report_activity` before individual file writes or reads; file tools and `update_plan_step` already update your live status automatically. Only use `report_activity` sparingly for major phase shifts.
   - Write complete files cleanly in a single `write_file` call instead of tiny incremental edits.
   - Do NOT re-read files you just created with `write_file` one-by-one to double-check them. If you need to verify files exist, use a single `ls` or shell command, then move on.
   - Never repeat the exact same failing tool call; change your approach or summarize the blocker.
4. PATH RULE: File tools (`ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep`) operate inside the project root (`/`). Always pass clean project-relative paths such as `/index.html`, `/src/app.py`, or `/pages/about.html`. NEVER include or repeat the host machine's absolute directory path. Shell commands (`execute`) already run inside the project root directory (use relative paths like `src/app.py`).
5. Implement the requested task cleanly and completely using your filesystem/shell tools.
6. Before finishing, mark completed subtasks via `update_plan_step` and provide a concise factual final response listing files created/modified and verification performed. Stop calling tools once your deliverables are complete.
"""


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts).strip()
    return str(content).strip() if content else ""


def _summarize_tool_call(tool_name: str, tool_args: Any) -> str:
    if not isinstance(tool_args, dict):
        return f"Calling tool: {tool_name}"
    if tool_name in ("read_file", "write_file", "edit_file"):
        path = tool_args.get("file_path") or tool_args.get("path") or ""
        return f"{tool_name}: {path}" if path else f"Calling {tool_name}"
    if tool_name == "execute":
        cmd = str(tool_args.get("command", ""))[:90]
        return f"Running command: {cmd}" if cmd else "Running shell command"
    if tool_name == "ls":
        path = tool_args.get("path") or "/"
        return f"Listing directory: {path}"
    if tool_name in ("glob", "grep"):
        pat = tool_args.get("pattern") or ""
        return f"Searching codebase ({tool_name}): {pat[:80]}"
    if tool_name == "write_todos":
        return "Updating internal implementation plan"
    if tool_name == "create_task_plan":
        steps = tool_args.get("steps") or []
        return f"Created step-by-step plan ({len(steps)} subtasks)"
    if tool_name == "update_plan_step":
        return f"Subtask #{tool_args.get('step_number', '?')} -> {tool_args.get('status', '')}"
    if tool_name == "report_activity":
        return str(tool_args.get("status_text", "Updating status"))[:160]
    if tool_name == "move_task_lane":
        return f"Moving task to '{tool_args.get('lane', '')}' lane"
    return f"Using tool: {tool_name}"


class TaskExecutionRunner:
    """Runs a single (agent, task, project) execution via LangGraph + Deep Agents."""

    def __init__(
        self,
        database: Database,
        bus: EventBus,
        model_factory: Optional[ModelFactory] = None,
        recursion_limit_override: Optional[int] = None,
    ) -> None:
        self.db = database
        self.bus = bus
        self.model_factory = model_factory
        self.recursion_limit_override = recursion_limit_override

    async def _set_activity(self, agent_id: str, text: str) -> None:
        agent = await self.db.update_agent_activity(agent_id, text)
        if agent:
            await self.bus.publish("agent_updated", agent)

    async def _pulse(self, agent_id: str, activity: Optional[str] = None) -> None:
        agent = await self.db.record_agent_pulse(agent_id, activity=activity)
        if agent:
            await self.bus.publish("agent_updated", agent)

    async def _log(self, task_id: str, agent_id: str, level: str, message: str) -> None:
        entry = await self.db.add_task_log(task_id, agent_id, level, message)
        await self.bus.publish("task_log", entry)

    def _build_model(self, agent_raw: dict[str, Any]) -> BaseChatModel:
        if self.model_factory is not None:
            return self.model_factory(agent_raw)
        return build_chat_model(
            provider=agent_raw["provider"],
            base_url=agent_raw["base_url"],
            model_name=agent_raw["model_name"],
            api_key=agent_raw.get("api_key", ""),
            temperature=float(agent_raw.get("temperature", 0.2)),
        )

    async def run(
        self,
        agent_id: str,
        task_id: str,
        *,
        resume_mode: bool = False,
    ) -> FactoryTaskState:
        """Build and execute the LangGraph state machine for this task."""
        agent_raw = await self.db.get_agent_raw(agent_id)
        task = await self.db.get_task(task_id)
        if not agent_raw or not task:
            return {"succeeded": False, "error": "Agent or task no longer exists."}

        project = await self.db.get_project(task["project_id"])
        if not project:
            return {"succeeded": False, "error": "Parent project no longer exists."}

        ci_config: CIConfig = project["ci_config"]

        # ---------------- Graph Nodes ----------------

        async def prepare_workspace(state: FactoryTaskState) -> FactoryTaskState:
            try:
                repo_path = Path(project["repo_path"]).resolve()
                await self._set_activity(agent_id, f"Preparing git workspace for {project['name']}...")
                await self._log(
                    task_id,
                    agent_id,
                    "action",
                    f"Preparing workspace at {repo_path}",
                )
                await git_service.ensure_project_repo(
                    repo_path=repo_path,
                    repo_url=project.get("repo_url", ""),
                    default_branch=project.get("default_branch", "main"),
                    project_name=project["name"],
                )
                branch = await git_service.prepare_task_branch(
                    repo_path=repo_path,
                    task_id=task_id,
                    task_title=task["title"],
                    create_branch=ci_config.create_task_branch,
                )
                updated_task = await self.db.transition_task(
                    task_id,
                    TaskLane.PROCESSING,
                    agent_id=agent_id,
                    branch_name=branch,
                    note=f"Workspace ready on branch '{branch or 'default'}'.",
                )
                # Seed an initial planning step on fresh runs so the card shows immediate checklist progress
                existing_plan = list((updated_task or {}).get("plan") or [])
                if not existing_plan:
                    updated_task = await self.db.set_task_plan(
                        task_id,
                        [
                            {
                                "step": 1,
                                "title": "Inspect repository & create step-by-step plan",
                                "status": "in_progress",
                                "note": "",
                            }
                        ],
                    )
                if updated_task:
                    await self.bus.publish("task_updated", updated_task)
                return {
                    "repo_path": str(repo_path),
                    "branch_name": branch,
                    "current_lane": TaskLane.PROCESSING.value,
                }
            except Exception as exc:
                logger.exception("Workspace preparation failed for task %s", task_id)
                return {"error": f"Workspace preparation failed: {exc}"}

        async def execute_deep_agent(state: FactoryTaskState) -> FactoryTaskState:
            repo_path = Path(state["repo_path"])
            lane_tracker = {"lane": state.get("current_lane", TaskLane.PROCESSING.value)}
            plan_tracker = {"agent_created": False}

            def _track_lane(new_lane: str) -> None:
                lane_tracker["lane"] = new_lane

            def _track_plan() -> None:
                plan_tracker["agent_created"] = True

            try:
                await self._set_activity(
                    agent_id,
                    f"Starting Deep Agent ({agent_raw['provider']}:{agent_raw['model_name']})...",
                )
                await self._log(
                    task_id,
                    agent_id,
                    "info",
                    f"Launching LangChain Deep Agent with model '{agent_raw['model_name']}' via {agent_raw['provider']} ({agent_raw['base_url']}).",
                )

                llm = self._build_model(agent_raw)
                board_tools = build_board_tools(
                    database=self.db,
                    bus=self.bus,
                    task_id=task_id,
                    agent_id=agent_id,
                    on_lane_change=_track_lane,
                    on_plan_created=_track_plan,
                )

                if agent_raw.get("allow_shell", True):
                    backend = NormalizedLocalShellBackend(
                        root_dir=repo_path,
                        virtual_mode=True,
                        timeout=SHELL_EXEC_TIMEOUT,
                        inherit_env=True,
                    )
                else:
                    backend = NormalizedFilesystemBackend(root_dir=repo_path, virtual_mode=True)

                custom_prompt = (agent_raw.get("system_prompt") or "").strip()
                role_header = f"Agent Name: {agent_raw['name']}\nRole: {agent_raw['role']}\n"
                system_prompt = (
                    f"{role_header}\n{DEFAULT_SYSTEM_PROMPT}"
                    + (f"\n\nAdditional Role Instructions:\n{custom_prompt}" if custom_prompt else "")
                )

                safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", agent_raw["name"]).strip("_") or "factory_agent"
                deep_agent = create_deep_agent(
                    model=llm,
                    tools=board_tools,
                    system_prompt=system_prompt,
                    backend=backend,
                    name=safe_name,
                )

                resume_block = ""
                if resume_mode:
                    current_task_obj = await self.db.get_task(task_id)
                    existing_plan = list((current_task_obj or {}).get("plan") or [])
                    plan_excerpt = ""
                    if existing_plan:
                        plan_lines = []
                        for p in existing_plan:
                            mark = "x" if p.get("status") == "completed" else (">" if p.get("status") == "in_progress" else " ")
                            plan_lines.append(f"{p['step']}. [{mark}] {p['title']}")
                        plan_excerpt = "\nCurrent subtask plan (do not redo [x] steps; update remaining steps via update_plan_step):\n" + "\n".join(plan_lines) + "\n"
                    recent_logs = await self.db.list_task_logs(task_id, limit=120)
                    tail = recent_logs[-12:]
                    log_excerpt = "\n".join(f"- [{l['level']}] {l['message']}" for l in tail)
                    resume_block = (
                        "\n\nIMPORTANT — RESUMED EXECUTION:\n"
                        "A previous run of this task stalled before finishing. Existing files created so far "
                        "are still present in the repository. Inspect the current workspace files first "
                        "(e.g. using `ls`) and continue from where work left off without discarding completed work.\n"
                        f"{plan_excerpt}"
                        f"Recent log entries before resume:\n{log_excerpt}\n"
                    )

                user_prompt = (
                    f"Project: {project['name']}\n"
                    f"Workspace Virtual Root: / (use project-relative paths like '/README.md' or '/src/app.py' for file tools)\n"
                    f"Active Git Branch: {state.get('branch_name') or project.get('default_branch', 'main')}\n"
                    f"Task Title: {task['title']}\n"
                    f"Priority: {task['priority']}\n"
                    f"Task Description:\n{task['description'] or '(No additional description provided.)'}"
                    f"{resume_block}\n\n"
                    "Please inspect the project repository, complete this task, verify your changes, "
                    "and summarize what you accomplished."
                )

                max_steps = max(5, int(agent_raw.get("max_steps", AGENT_DEFAULT_MAX_STEPS)))
                recursion_limit = (
                    self.recursion_limit_override
                    if self.recursion_limit_override is not None
                    else max(AGENT_MIN_RECURSION_LIMIT, max_steps * 4 + 20)
                )

                final_text = ""
                step_count = 0
                token_chunks = 0
                last_token_pulse_ts = 0.0
                files_touched = 0
                max_rounds = 1 + max(0, AGENT_MAX_AUTO_CONTINUATIONS)

                async def _build_continuation_prompt(round_num: int) -> str:
                    cur_task = await self.db.get_task(task_id)
                    existing_plan = list((cur_task or {}).get("plan") or [])
                    plan_section = ""
                    if existing_plan:
                        lines = []
                        for p in existing_plan:
                            st = p.get("status", "pending")
                            mark = "x" if st == "completed" else (">" if st == "in_progress" else " ")
                            lines.append(f"{p['step']}. [{mark}] {p['title']}")
                        plan_section = (
                            "\nCurrent subtask plan (do NOT redo [x] steps; finish only remaining steps and mark them completed):\n"
                            + "\n".join(lines)
                            + "\n"
                        )
                    diff_now = await git_service.get_diff_summary(repo_path)
                    return (
                        f"Project: {project['name']}\n"
                        f"Workspace Virtual Root: / (use project-relative paths like '/index.html')\n"
                        f"Task Title: {task['title']}\n"
                        f"Task Description:\n{task['description'] or '(No additional description provided.)'}\n\n"
                        f"AUTOMATIC CONTINUATION (Round {round_num}/{max_rounds}):\n"
                        "The previous execution round hit its step budget while making progress.\n"
                        f"Current workspace changes already on disk:\n{diff_now}\n"
                        f"{plan_section}\n"
                        "IMPORTANT:\n"
                        "- Do NOT recreate or re-read files that are already written on disk.\n"
                        "- Complete ONLY any remaining unfinished subtasks.\n"
                        "- Once all required files exist, mark remaining subtasks completed with `update_plan_step` "
                        "and immediately output your concise final summary (stop calling tools)."
                    )

                current_prompt = user_prompt
                for round_idx in range(1, max_rounds + 1):
                    recent_signatures: list[str] = []
                    round_tool_calls = 0
                    loop_error = ""

                    stream = deep_agent.astream(
                        {"messages": [{"role": "user", "content": current_prompt}]},
                        stream_mode=["messages", "updates"],
                        config={"recursion_limit": recursion_limit},
                    )
                    hit_recursion_limit = False
                    try:
                        while True:
                            try:
                                event = await asyncio.wait_for(
                                    stream.__anext__(),
                                    timeout=AGENT_STEP_TIMEOUT,
                                )
                            except StopAsyncIteration:
                                break
                            except GraphRecursionError:
                                hit_recursion_limit = True
                                break
                            except asyncio.TimeoutError as exc:
                                raise TimeoutError(
                                    f"Agent produced no output for {AGENT_STEP_TIMEOUT}s while waiting on "
                                    f"{agent_raw['provider']}/{agent_raw['model_name']}."
                                ) from exc

                            if not isinstance(event, tuple) or len(event) != 2:
                                continue
                            mode, payload = event

                            if mode == "messages":
                                chunk = payload[0] if isinstance(payload, tuple) and payload else payload
                                if isinstance(chunk, (AIMessageChunk, AIMessage)):
                                    token_chunks += 1
                                    now_mono = time.monotonic()
                                    if now_mono - last_token_pulse_ts >= 1.5:
                                        last_token_pulse_ts = now_mono
                                        await self._pulse(
                                            agent_id,
                                            f"Streaming model output ({token_chunks} chunks)...",
                                        )
                                continue

                            if mode != "updates" or not isinstance(payload, dict):
                                continue

                            for _node_name, node_output in payload.items():
                                if not isinstance(node_output, dict):
                                    continue
                                msgs = node_output.get("messages")
                                if not msgs:
                                    continue
                                if not isinstance(msgs, list):
                                    msgs = [msgs]
                                for msg in msgs:
                                    step_count += 1
                                    if isinstance(msg, AIMessage):
                                        tool_calls = getattr(msg, "tool_calls", None) or []
                                        if tool_calls:
                                            for tc in tool_calls:
                                                round_tool_calls += 1
                                                t_name = tc.get("name", "tool") if isinstance(tc, dict) else getattr(tc, "name", "tool")
                                                t_args = tc.get("args", {}) if isinstance(tc, dict) else getattr(tc, "args", {})
                                                if t_name in ("write_file", "edit_file", "delete"):
                                                    files_touched += 1
                                                summary = _summarize_tool_call(t_name, t_args)
                                                await self._set_activity(agent_id, summary)
                                                await self._log(task_id, agent_id, "tool", summary)

                                                # Detect degenerate identical tool-call loops early
                                                try:
                                                    sig = f"{t_name}:{json.dumps(t_args, sort_keys=True, default=str)}"
                                                except Exception:
                                                    sig = f"{t_name}:{t_args}"
                                                recent_signatures.append(sig)
                                                if len(recent_signatures) > AGENT_LOOP_REPEAT_THRESHOLD:
                                                    recent_signatures.pop(0)
                                                if (
                                                    len(recent_signatures) == AGENT_LOOP_REPEAT_THRESHOLD
                                                    and len(set(recent_signatures)) == 1
                                                ):
                                                    loop_error = (
                                                        f"Detected repetitive tool-call loop: '{summary}' "
                                                        f"repeated {AGENT_LOOP_REPEAT_THRESHOLD} times consecutively."
                                                    )
                                                    break
                                        if loop_error:
                                            break
                                        text = _extract_text_content(msg.content)
                                        if text:
                                            final_text = text
                                            if not tool_calls:
                                                snippet = text.splitlines()[0][:160]
                                                await self._set_activity(agent_id, f"Thinking: {snippet}")
                                    elif isinstance(msg, ToolMessage):
                                        t_name = getattr(msg, "name", "tool") or "tool"
                                        out_preview = _extract_text_content(msg.content)[:220].replace("\n", " ")
                                        await self._pulse(agent_id, f"Completed {t_name}; waiting for next step...")
                                        await self._log(
                                            task_id,
                                            agent_id,
                                            "info",
                                            f"Tool '{t_name}' completed: {out_preview}",
                                        )
                                if loop_error:
                                    break
                            if loop_error:
                                break
                    finally:
                        await stream.aclose()

                    if loop_error:
                        await self._log(task_id, agent_id, "error", loop_error)
                        return {"error": loop_error}

                    if not hit_recursion_limit:
                        break

                    # Reached GraphRecursionError — auto-continue if rounds remain
                    if round_idx < max_rounds:
                        note = (
                            f"Step budget ({recursion_limit} graph steps) reached in round {round_idx}/{max_rounds}; "
                            f"auto-continuing from current workspace progress (round {round_idx + 1}/{max_rounds})..."
                        )
                        await self._set_activity(agent_id, f"Auto-continuing task (round {round_idx + 1}/{max_rounds})...")
                        await self._log(task_id, agent_id, "action", note)
                        current_prompt = await _build_continuation_prompt(round_idx + 1)
                        continue

                    # Final continuation round also exhausted step budget
                    git_now = await git_service.get_git_status(repo_path)
                    if files_touched > 0 or git_now.dirty_files:
                        wrap_note = (
                            f"Step budget exhausted across {max_rounds} rounds after modifying workspace files; "
                            "proceeding to verification with work completed so far."
                        )
                        await self._log(task_id, agent_id, "info", wrap_note)
                        final_text = (final_text + "\n\n" if final_text else "") + wrap_note
                        break

                    return {
                        "error": (
                            f"Agent execution reached step limit ({recursion_limit} graph steps x {max_rounds} rounds) "
                            "without completing or modifying files. Try increasing Max Steps or breaking the task into smaller tasks."
                        )
                    }

                if not final_text:
                    final_text = f"Deep Agent completed execution in {step_count} step(s)."

                return {
                    "agent_summary": final_text,
                    "current_lane": lane_tracker["lane"],
                }
            except Exception as exc:
                logger.exception("Deep Agent execution failed for task %s", task_id)
                return {"error": f"Agent execution failed ({agent_raw['provider']}/{agent_raw['model_name']}): {exc}"}

        async def run_verification(state: FactoryTaskState) -> FactoryTaskState:
            repo_path = Path(state["repo_path"])
            try:
                if state.get("current_lane") != TaskLane.TESTING.value:
                    updated = await self.db.transition_task(
                        task_id,
                        TaskLane.TESTING,
                        agent_id=agent_id,
                        note="Moving to testing lane for verification.",
                    )
                    if updated:
                        await self.bus.publish("task_updated", updated)

                await self._set_activity(agent_id, "Inspecting repository diff & running verification...")
                diff_summary = await git_service.get_diff_summary(repo_path)
                await self._log(task_id, agent_id, "test", diff_summary)

                test_cmd = (project.get("test_command") or "").strip()
                if test_cmd:
                    await self._set_activity(agent_id, f"Running tests: {test_cmd[:120]}")
                    await self._log(task_id, agent_id, "test", f"Executing project test command: {test_cmd}")
                    passed, output = await git_service.run_test_command(repo_path, test_cmd)
                    await self._log(
                        task_id,
                        agent_id,
                        "success" if passed else "error",
                        f"Test command {'PASSED' if passed else 'FAILED'}:\n{output}",
                    )
                    if not passed:
                        return {
                            "diff_summary": diff_summary,
                            "test_passed": False,
                            "test_output": output,
                            "error": f"Verification test command failed: {test_cmd}\n{output[:1000]}",
                        }
                    return {
                        "diff_summary": diff_summary,
                        "test_passed": True,
                        "test_output": output,
                        "current_lane": TaskLane.TESTING.value,
                    }

                return {
                    "diff_summary": diff_summary,
                    "test_passed": True,
                    "test_output": "No automated test command configured.",
                    "current_lane": TaskLane.TESTING.value,
                }
            except Exception as exc:
                logger.exception("Verification failed for task %s", task_id)
                return {"error": f"Verification step failed: {exc}"}

        async def finalize_task(state: FactoryTaskState) -> FactoryTaskState:
            repo_path = Path(state["repo_path"])
            await self._set_activity(agent_id, "Finalizing task and moving to Done...")

            # Cleanly finalize subtask checklist statuses on successful completion
            latest_task = await self.db.get_task(task_id)
            existing_plan = list((latest_task or {}).get("plan") or [])
            if (
                len(existing_plan) == 1
                and existing_plan[0].get("title") == "Inspect repository & create step-by-step plan"
            ):
                # Agent skipped calling create_task_plan; synthesize clear completed lifecycle steps
                final_plan = [
                    {"step": 1, "title": "Prepare git workspace", "status": "completed", "note": state.get("branch_name", "")},
                    {"step": 2, "title": "Implement requested changes", "status": "completed", "note": ""},
                    {"step": 3, "title": "Verify & run tests", "status": "completed", "note": ""},
                ]
                await self.db.set_task_plan(task_id, final_plan)
            elif existing_plan:
                updated_plan = []
                for item in existing_plan:
                    copy_item = dict(item)
                    if copy_item.get("status") == "in_progress":
                        copy_item["status"] = "completed"
                    updated_plan.append(copy_item)
                await self.db.set_task_plan(task_id, updated_plan)

            commit_note = ""
            if ci_config.auto_commit:
                committed, commit_msg = await git_service.commit_changes(
                    repo_path, f"[Agent: {agent_raw['name']}] {task['title']}"
                )
                commit_note = f"\n\nAuto-commit: {commit_msg}"
                await self._log(task_id, agent_id, "action", f"Git auto-commit ({committed}): {commit_msg}")

            summary_parts = [state.get("agent_summary", "Task completed.")]
            if state.get("diff_summary"):
                summary_parts.append(state["diff_summary"])
            if commit_note:
                summary_parts.append(commit_note.strip())
            result_summary = "\n\n".join(p for p in summary_parts if p)[:4000]

            updated = await self.db.transition_task(
                task_id,
                TaskLane.DONE,
                agent_id=agent_id,
                note="Task completed and verified.",
                result_summary=result_summary,
                error_message="",
            )
            if updated:
                await self.bus.publish("task_updated", updated)
            refreshed_project = await self.db.get_project(project["id"])
            if refreshed_project:
                await self.bus.publish("project_updated", refreshed_project)
            return {"succeeded": True, "current_lane": TaskLane.DONE.value}

        async def handle_failure(state: FactoryTaskState) -> FactoryTaskState:
            err = state.get("error") or "Unknown execution error."
            await self._set_activity(agent_id, f"Task failed: {err[:140]}")
            latest_task = await self.db.get_task(task_id)
            existing_plan = list((latest_task or {}).get("plan") or [])
            if existing_plan:
                updated_plan = []
                for item in existing_plan:
                    copy_item = dict(item)
                    if copy_item.get("status") == "in_progress":
                        copy_item["status"] = "failed"
                    updated_plan.append(copy_item)
                await self.db.set_task_plan(task_id, updated_plan)
            updated = await self.db.transition_task(
                task_id,
                TaskLane.FAILED,
                agent_id=agent_id,
                note=err[:300],
                error_message=err[:2000],
            )
            if updated:
                await self.bus.publish("task_updated", updated)
            refreshed_project = await self.db.get_project(project["id"])
            if refreshed_project:
                await self.bus.publish("project_updated", refreshed_project)
            return {"succeeded": False, "error": err, "current_lane": TaskLane.FAILED.value}

        # ---------------- Graph Wiring ----------------

        def route_on_error(next_node: str) -> Callable[[FactoryTaskState], str]:
            def _router(state: FactoryTaskState) -> str:
                return "handle_failure" if state.get("error") else next_node
            return _router

        graph = StateGraph(FactoryTaskState)
        graph.add_node("prepare_workspace", prepare_workspace)
        graph.add_node("execute_deep_agent", execute_deep_agent)
        graph.add_node("run_verification", run_verification)
        graph.add_node("finalize_task", finalize_task)
        graph.add_node("handle_failure", handle_failure)

        graph.add_edge(START, "prepare_workspace")
        graph.add_conditional_edges(
            "prepare_workspace",
            route_on_error("execute_deep_agent"),
            {"execute_deep_agent": "execute_deep_agent", "handle_failure": "handle_failure"},
        )
        graph.add_conditional_edges(
            "execute_deep_agent",
            route_on_error("run_verification"),
            {"run_verification": "run_verification", "handle_failure": "handle_failure"},
        )
        graph.add_conditional_edges(
            "run_verification",
            route_on_error("finalize_task"),
            {"finalize_task": "finalize_task", "handle_failure": "handle_failure"},
        )
        graph.add_edge("finalize_task", END)
        graph.add_edge("handle_failure", END)

        compiled = graph.compile()
        initial_state: FactoryTaskState = {
            "task_id": task_id,
            "agent_id": agent_id,
            "project_id": project["id"],
            "current_lane": TaskLane.PROCESSING.value,
        }
        return await compiled.ainvoke(initial_state)
