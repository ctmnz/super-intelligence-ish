"""Parallel Multi-Agent Team execution runner built on LangGraph + Deep Agents."""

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
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from app.agents.backends import NormalizedFilesystemBackend, NormalizedLocalShellBackend
from app.agents.runner import (
    ModelFactory,
    _extract_text_content,
    _summarize_tool_call,
)
from app.agents.team_tools import (
    _resolve_teammate,
    build_team_collaboration_tools,
    build_team_planning_tools,
)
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
from app.models import CIConfig, TaskLane, TeamCoordinationMode
from app.services import git_service
from app.services.inference import build_chat_model

logger = logging.getLogger(__name__)


class TeamTaskState(TypedDict, total=False):
    task_id: str
    team_id: str
    project_id: str
    repo_path: str
    branch_name: str
    current_lane: str
    member_summaries: dict[str, str]
    team_summary: str
    diff_summary: str
    test_passed: bool
    test_output: str
    error: str
    succeeded: bool


LEAD_PLANNING_SYSTEM_PROMPT = """You are the Team Lead of a collaborative Software Factory engineering team.

Your job in this planning phase:
1. Briefly inspect the workspace if needed (1 quick `ls` call max) so you know what already exists.
2. Call `create_team_plan(subtasks=[...])` to break the task into 2 to 6 clear, concrete, NON-OVERLAPPING subtasks assigned across the available teammates according to their roles.
   - Make sure different teammates own different files/directories so they can work in parallel without overwriting each other!
3. Once `create_team_plan` succeeds, immediately stop calling tools and reply with a 2-sentence kickoff summary. Do NOT implement the code yourself during this planning step.
"""

TEAMMATE_SYSTEM_PROMPT = """You are an autonomous engineer collaborating inside a Software Factory Agent Team on a shared Git repository.

Team Collaboration & Execution Rules:
1. Focus on YOUR assigned subtasks and file ownership so you do not overwrite files owned by teammates working in parallel.
2. As you start and complete each of your subtasks, call `update_my_subtask(step_number=N, status='in_progress' | 'completed', note=...)` so the Kanban board reflects live team progress.
3. Coordinate with teammates using:
   - `read_team_board()` to see interfaces, file paths, or notes shared by teammates.
   - `post_team_message(...)` when you create key interfaces, APIs, or shared files your teammates should know about.
   - `ask_teammate_for_help(teammate_name, question)` whenever you need advice, interface details, or a quick review from a peer!
4. PATH RULE: File tools (`ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep`) operate inside the project root (`/`). Always pass clean project-relative paths like `/index.html` or `/src/app.py` — NEVER repeat the host directory path.
5. TOOL EFFICIENCY: Write complete files in one `write_file` call; do NOT re-read files you just wrote one-by-one. Stop calling tools once your assigned subtasks are complete and summarize your changes concisely.
"""


class TeamExecutionRunner:
    """Orchestrates an Agent Team working collaboratively in parallel via LangGraph + Deep Agents."""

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

    async def _set_agent_activity(self, agent_id: str, text: str) -> None:
        agent = await self.db.update_agent_activity(agent_id, text)
        if agent:
            await self.bus.publish("agent_updated", agent)

    async def _pulse_agent(self, agent_id: str, activity: Optional[str] = None) -> None:
        agent = await self.db.record_agent_pulse(agent_id, activity=activity)
        if agent:
            await self.bus.publish("agent_updated", agent)

    async def _set_team_activity(self, team_id: str, text: str) -> None:
        team = await self.db.update_team_activity(team_id, text)
        if team:
            await self.bus.publish("team_updated", team)

    async def _log(self, task_id: str, agent_id: Optional[str], level: str, message: str) -> None:
        entry = await self.db.add_task_log(task_id, agent_id, level, message)
        await self.bus.publish("task_log", entry)

    def _build_model_from_raw(self, agent_raw: dict[str, Any]) -> BaseChatModel:
        if self.model_factory is not None:
            return self.model_factory(agent_raw)
        return build_chat_model(
            provider=agent_raw["provider"],
            base_url=agent_raw["base_url"],
            model_name=agent_raw["model_name"],
            api_key=agent_raw.get("api_key", ""),
            temperature=float(agent_raw.get("temperature", 0.2)),
        )

    async def _build_model_by_id(self, agent_id: str) -> BaseChatModel:
        raw = await self.db.get_agent_raw(agent_id)
        if not raw:
            raise ValueError(f"Agent {agent_id} no longer exists.")
        return self._build_model_from_raw(raw)

    async def _run_member_deep_agent(
        self,
        *,
        task_id: str,
        team_name: str,
        member: dict[str, Any],
        repo_path: Path,
        system_prompt: str,
        user_prompt: str,
        tools: list[Any],
        allow_auto_continue: bool = True,
    ) -> tuple[bool, str]:
        """Run a single teammate's Deep Agent with pulse streaming, loop detection, and continuation."""
        agent_id = member["agent_id"]
        agent_raw = await self.db.get_agent_raw(agent_id)
        if not agent_raw:
            return False, f"Agent '{member['agent_name']}' no longer exists."

        llm = self._build_model_from_raw(agent_raw)
        if agent_raw.get("allow_shell", True):
            backend = NormalizedLocalShellBackend(
                root_dir=repo_path,
                virtual_mode=True,
                timeout=SHELL_EXEC_TIMEOUT,
                inherit_env=True,
            )
        else:
            backend = NormalizedFilesystemBackend(root_dir=repo_path, virtual_mode=True)

        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", agent_raw["name"]).strip("_") or "teammate"
        deep_agent = create_deep_agent(
            model=llm,
            tools=tools,
            system_prompt=system_prompt,
            backend=backend,
            name=safe_name,
        )

        max_steps = max(5, int(agent_raw.get("max_steps", AGENT_DEFAULT_MAX_STEPS)))
        recursion_limit = (
            self.recursion_limit_override
            if self.recursion_limit_override is not None
            else max(AGENT_MIN_RECURSION_LIMIT, max_steps * 4 + 20)
        )
        max_rounds = (1 + max(0, AGENT_MAX_AUTO_CONTINUATIONS)) if allow_auto_continue else 1

        final_text = ""
        token_chunks = 0
        last_token_pulse_ts = 0.0
        files_touched = 0
        current_prompt = user_prompt

        for round_idx in range(1, max_rounds + 1):
            recent_signatures: list[str] = []
            loop_error = ""
            hit_recursion_limit = False

            stream = deep_agent.astream(
                {"messages": [{"role": "user", "content": current_prompt}]},
                stream_mode=["messages", "updates"],
                config={"recursion_limit": recursion_limit},
            )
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
                            f"[{member['agent_name']}] No output for {AGENT_STEP_TIMEOUT}s."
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
                                await self._pulse_agent(
                                    agent_id,
                                    f"[{team_name}] Streaming output ({token_chunks} chunks)...",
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
                            if isinstance(msg, AIMessage):
                                tool_calls = getattr(msg, "tool_calls", None) or []
                                for tc in tool_calls:
                                    t_name = tc.get("name", "tool") if isinstance(tc, dict) else getattr(tc, "name", "tool")
                                    t_args = tc.get("args", {}) if isinstance(tc, dict) else getattr(tc, "args", {})
                                    if t_name in ("write_file", "edit_file", "delete"):
                                        files_touched += 1
                                    summary = _summarize_tool_call(t_name, t_args)
                                    await self._set_agent_activity(agent_id, f"[{team_name}] {summary}")
                                    await self._log(task_id, agent_id, "tool", f"[{member['agent_name']}] {summary}")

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
                                            f"[{member['agent_name']}] Repetitive tool-call loop detected: '{summary}'"
                                        )
                                        break
                                if loop_error:
                                    break
                                text = _extract_text_content(msg.content)
                                if text:
                                    final_text = text
                            elif isinstance(msg, ToolMessage):
                                t_name = getattr(msg, "name", "tool") or "tool"
                                out_preview = _extract_text_content(msg.content)[:180].replace("\n", " ")
                                await self._pulse_agent(agent_id, f"[{team_name}] Completed {t_name}...")
                                await self._log(
                                    task_id,
                                    agent_id,
                                    "info",
                                    f"[{member['agent_name']}] Tool '{t_name}' completed: {out_preview}",
                                )
                        if loop_error:
                            break
                    if loop_error:
                        break
            finally:
                await stream.aclose()

            if loop_error:
                await self._log(task_id, agent_id, "error", loop_error)
                return False, loop_error

            if not hit_recursion_limit:
                break

            if round_idx < max_rounds:
                diff_now = await git_service.get_diff_summary(repo_path)
                await self._log(
                    task_id,
                    agent_id,
                    "action",
                    f"[{member['agent_name']}] Reached step budget; auto-continuing (round {round_idx + 1}/{max_rounds})...",
                )
                current_prompt = (
                    f"{user_prompt}\n\n"
                    f"AUTOMATIC CONTINUATION (Round {round_idx + 1}/{max_rounds}):\n"
                    f"Workspace changes so far:\n{diff_now}\n"
                    "Do NOT rewrite completed files. Finish only your remaining subtasks, mark them completed, and summarize."
                )
                continue

            if files_touched > 0:
                final_text = (final_text + "\n" if final_text else "") + "Reached step budget after creating workspace changes."
                break
            return False, f"[{member['agent_name']}] Reached recursion limit without completing work."

        return True, final_text or f"{member['agent_name']} completed assigned work."

    async def run(
        self,
        team_id: str,
        task_id: str,
        participating_agent_ids: list[str],
        *,
        resume_mode: bool = False,
    ) -> TeamTaskState:
        """Execute a task collaboratively using an Agent Team via LangGraph."""
        team = await self.db.get_team(team_id)
        task = await self.db.get_task(task_id)
        if not team or not task:
            return {"succeeded": False, "error": "Team or task no longer exists."}

        project = await self.db.get_project(task["project_id"])
        if not project:
            return {"succeeded": False, "error": "Parent project no longer exists."}

        ci_config: CIConfig = project["ci_config"]
        id_set = set(participating_agent_ids)
        members = [m for m in team["members"] if m["agent_id"] in id_set]
        if not members:
            return {"succeeded": False, "error": "No participating agents available for team run."}

        lead_member = next((m for m in members if m["is_lead"]), members[0])
        mode = TeamCoordinationMode(team["coordination_mode"])
        plan_lock = asyncio.Lock()

        roster_lines = [
            f"- {m['agent_name']} (Role: {m['team_role']}"
            + (", Team Lead" if m["agent_id"] == lead_member["agent_id"] else "")
            + f", Model: {m['provider']}/{m['model_name']})"
            for m in members
        ]
        roster_text = "\n".join(roster_lines)

        # ---------------- Graph Nodes ----------------

        async def prepare_workspace(state: TeamTaskState) -> TeamTaskState:
            try:
                repo_path = Path(project["repo_path"]).resolve()
                await self._set_team_activity(team_id, f"Preparing workspace for {project['name']}...")
                await self._set_agent_activity(
                    lead_member["agent_id"], f"[{team['name']}] Preparing git workspace..."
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
                    agent_id=lead_member["agent_id"],
                    branch_name=branch,
                    note=f"Team '{team['name']}' ready on branch '{branch or 'default'}' ({len(members)} agents).",
                )
                if updated_task:
                    await self.bus.publish("task_updated", updated_task)
                return {
                    "repo_path": str(repo_path),
                    "branch_name": branch,
                    "current_lane": TaskLane.PROCESSING.value,
                }
            except Exception as exc:
                logger.exception("Team workspace preparation failed for task %s", task_id)
                return {"error": f"Workspace preparation failed: {exc}"}

        async def lead_plan_and_assign(state: TeamTaskState) -> TeamTaskState:
            repo_path = Path(state["repo_path"])
            try:
                # On resume, keep existing plan if it already has assigned subtasks!
                cur_task = await self.db.get_task(task_id)
                existing_plan = list((cur_task or {}).get("plan") or [])
                if resume_mode and existing_plan and any(p.get("assignee") for p in existing_plan):
                    await self._log(
                        task_id,
                        lead_member["agent_id"],
                        "action",
                        f"Resuming team '{team['name']}' with existing {len(existing_plan)}-subtask plan.",
                    )
                    return {}

                await self._set_team_activity(
                    team_id, f"Team Lead '{lead_member['agent_name']}' planning parallel subtasks..."
                )
                plan_created_flag = {"done": False}
                planning_tools = build_team_planning_tools(
                    database=self.db,
                    bus=self.bus,
                    task_id=task_id,
                    team_id=team_id,
                    lead_agent_id=lead_member["agent_id"],
                    members=members,
                    plan_lock=plan_lock,
                    on_plan_created=lambda: plan_created_flag.__setitem__("done", True),
                )

                shared_instr = (
                    f"\nShared Team Guidelines:\n{team['shared_instructions']}\n"
                    if team.get("shared_instructions")
                    else ""
                )
                plan_prompt = (
                    f"Team: {team['name']} (Mode: {mode.value})\n"
                    f"Team Roster:\n{roster_text}\n"
                    f"{shared_instr}\n"
                    f"Project: {project['name']}\n"
                    f"Task Title: {task['title']}\n"
                    f"Task Description:\n{task['description'] or '(No additional description provided.)'}\n\n"
                    "Create a clear parallel subtask plan using `create_team_plan(subtasks=[...])` "
                    "assigning work cleanly across the team members above."
                )

                ok, _summary = await self._run_member_deep_agent(
                    task_id=task_id,
                    team_name=team["name"],
                    member=lead_member,
                    repo_path=repo_path,
                    system_prompt=LEAD_PLANNING_SYSTEM_PROMPT,
                    user_prompt=plan_prompt,
                    tools=planning_tools,
                    allow_auto_continue=False,
                )
                if not ok:
                    logger.warning("Lead planning returned non-ok (%s); synthesizing balanced team plan.", _summary)

                # Ensure every task has a concrete team-assigned plan even if a small local model skipped create_team_plan
                refreshed = await self.db.get_task(task_id)
                plan_now = list((refreshed or {}).get("plan") or [])
                if not plan_created_flag["done"] or not plan_now:
                    fallback_plan = [
                        {
                            "step": idx,
                            "title": f"[{m['team_role']}] Contribute to: {task['title'][:120]}",
                            "status": "pending",
                            "note": f"Assigned to {m['agent_name']}",
                            "assignee": m["agent_name"],
                            "assignee_id": m["agent_id"],
                        }
                        for idx, m in enumerate(members, start=1)
                    ]
                    updated_task = await self.db.set_task_plan(task_id, fallback_plan)
                    if updated_task:
                        await self.bus.publish("task_updated", updated_task)
                    msg = await self.db.add_team_message(
                        task_id,
                        team_id,
                        lead_member["agent_id"],
                        f"Auto-assigned {len(fallback_plan)} parallel role workstream(s) across the team.",
                        message_type="plan",
                    )
                    await self.bus.publish("team_message", msg)

                return {}
            except Exception as exc:
                logger.exception("Team planning failed for task %s", task_id)
                return {"error": f"Team planning failed: {exc}"}

        async def execute_team_work(state: TeamTaskState) -> TeamTaskState:
            repo_path = Path(state["repo_path"])
            cur_task = await self.db.get_task(task_id)
            plan = list((cur_task or {}).get("plan") or [])
            shared_instr = (
                f"\nShared Team Guidelines:\n{team['shared_instructions']}\n"
                if team.get("shared_instructions")
                else ""
            )

            async def _run_one_teammate(member: dict[str, Any], my_steps: list[dict[str, Any]]) -> tuple[str, bool, str]:
                aid = member["agent_id"]
                aname = member["agent_name"]
                # Mark member's first pending step as in_progress
                async with plan_lock:
                    t_now = await self.db.get_task(task_id)
                    p_now = list((t_now or {}).get("plan") or [])
                    changed = False
                    for step_obj in my_steps:
                        idx = step_obj["step"] - 1
                        if 0 <= idx < len(p_now) and p_now[idx].get("status") == "pending":
                            item = dict(p_now[idx])
                            item["status"] = "in_progress"
                            p_now[idx] = item
                            changed = True
                            break
                    if changed:
                        ut = await self.db.set_task_plan(task_id, p_now)
                        if ut:
                            await self.bus.publish("task_updated", ut)

                collab_tools = build_team_collaboration_tools(
                    database=self.db,
                    bus=self.bus,
                    task_id=task_id,
                    team_id=team_id,
                    agent_id=aid,
                    agent_name=aname,
                    members=members,
                    model_builder=self._build_model_by_id,
                    plan_lock=plan_lock,
                )

                custom_prompt = ((await self.db.get_agent_raw(aid)) or {}).get("system_prompt", "").strip()
                sys_prompt = (
                    f"Agent Name: {aname}\nTeam: {team['name']}\nYour Team Role: {member['team_role']}\n"
                    f"Team Roster:\n{roster_text}\n"
                    f"{shared_instr}\n"
                    f"{TEAMMATE_SYSTEM_PROMPT}"
                    + (f"\nAdditional Agent Instructions:\n{custom_prompt}" if custom_prompt else "")
                )

                steps_text = "\n".join(
                    f"- Step {s['step']} [{s.get('status', 'pending')}]: {s['title']}"
                    + (f" ({s['note']})" if s.get("note") else "")
                    for s in my_steps
                )
                other_steps = [s for s in plan if s.get("assignee_id") != aid]
                others_text = "\n".join(
                    f"- Step {s['step']} ({s.get('assignee', 'Teammate')}): {s['title']}"
                    for s in other_steps
                ) or "(No other teammates assigned)"

                board_msgs = await self.db.list_team_messages(task_id, limit=15)
                board_text = "\n".join(
                    f"- [{m['message_type'].upper()}] {m['from_agent_name']}: {m['content'][:300]}"
                    for m in board_msgs[-10:]
                ) or "(No messages yet)"

                member_prompt = (
                    f"Project: {project['name']}\n"
                    f"Workspace Virtual Root: / (use project-relative paths like '/index.html')\n"
                    f"Task Title: {task['title']}\n"
                    f"Overall Task Description:\n{task['description'] or '(No additional description.)'}\n\n"
                    f"YOUR ASSIGNED SUBTASKS:\n{steps_text}\n\n"
                    f"Teammates' Subtasks (for context — avoid clobbering their files):\n{others_text}\n\n"
                    f"Recent Team Collaboration Board:\n{board_text}\n\n"
                    "Complete your assigned subtasks, share key outputs on the Team Board if helpful, "
                    "ask a teammate via `ask_teammate_for_help` if you need assistance, mark your subtasks completed "
                    "via `update_my_subtask`, and return a concise summary of what you built."
                )

                await self._set_agent_activity(aid, f"[{team['name']}] Working on {len(my_steps)} subtask(s)...")
                ok, result_text = await self._run_member_deep_agent(
                    task_id=task_id,
                    team_name=team["name"],
                    member=member,
                    repo_path=repo_path,
                    system_prompt=sys_prompt,
                    user_prompt=member_prompt,
                    tools=collab_tools,
                )

                # Post completion handoff to Team Board & mark active step done if succeeded
                if ok:
                    async with plan_lock:
                        t_after = await self.db.get_task(task_id)
                        p_after = list((t_after or {}).get("plan") or [])
                        touched = False
                        for s in my_steps:
                            idx = s["step"] - 1
                            if 0 <= idx < len(p_after) and p_after[idx].get("status") in ("in_progress", "pending"):
                                copy_item = dict(p_after[idx])
                                copy_item["status"] = "completed"
                                p_after[idx] = copy_item
                                touched = True
                        if touched:
                            ut = await self.db.set_task_plan(task_id, p_after)
                            if ut:
                                await self.bus.publish("task_updated", ut)
                    h_msg = await self.db.add_team_message(
                        task_id,
                        team_id,
                        aid,
                        f"Finished assigned subtasks: {result_text[:450]}",
                        message_type="handoff",
                    )
                    await self.bus.publish("team_message", h_msg)
                    await self._set_agent_activity(aid, f"[{team['name']}] Completed subtasks; standing by.")
                else:
                    err_msg = await self.db.add_team_message(
                        task_id,
                        team_id,
                        aid,
                        f"Encountered issue on subtasks: {result_text[:450]}",
                        message_type="help_request",
                    )
                    await self.bus.publish("team_message", err_msg)
                return aname, ok, result_text

            try:
                member_summaries: dict[str, str] = {}
                failures: list[str] = []

                if mode == TeamCoordinationMode.LEAD_DELEGATE:
                    await self._set_team_activity(
                        team_id, f"Lead '{lead_member['agent_name']}' delegating to teammates..."
                    )
                    collab_tools = build_team_collaboration_tools(
                        database=self.db,
                        bus=self.bus,
                        task_id=task_id,
                        team_id=team_id,
                        agent_id=lead_member["agent_id"],
                        agent_name=lead_member["agent_name"],
                        members=members,
                        model_builder=self._build_model_by_id,
                        plan_lock=plan_lock,
                    )

                    @tool
                    async def delegate_subtask_to_teammate(teammate_name: str, instructions: str) -> str:
                        """Delegate a concrete coding/testing subtask to a specific teammate agent and await their result."""
                        target = _resolve_teammate(
                            teammate_name, [m for m in members if m["agent_id"] != lead_member["agent_id"]]
                        ) or _resolve_teammate(teammate_name, members)
                        if not target:
                            return f"Unknown teammate '{teammate_name}'."
                        h = await self.db.add_team_message(
                            task_id,
                            team_id,
                            lead_member["agent_id"],
                            f"Delegated subtask: {instructions[:400]}",
                            to_agent_id=target["agent_id"],
                            message_type="handoff",
                        )
                        await self.bus.publish("team_message", h)
                        step_stub = [
                            s for s in plan if s.get("assignee_id") == target["agent_id"] and s.get("status") != "completed"
                        ] or [{"step": 1, "title": instructions[:180], "status": "in_progress", "note": ""}]
                        t_name, t_ok, t_out = await _run_one_teammate(target, step_stub)
                        member_summaries[t_name] = t_out
                        return f"Teammate {t_name} ({'succeeded' if t_ok else 'failed'}):\n{t_out[:1200]}"

                    lead_sys = (
                        f"You are Team Lead '{lead_member['agent_name']}' of '{team['name']}'.\n"
                        f"Team Roster:\n{roster_text}\n{shared_instr}\n"
                        "Delegate subtasks to teammates using `delegate_subtask_to_teammate(teammate_name, instructions)` "
                        "and integrate/finish any remaining pieces yourself. Mark subtasks completed with `update_my_subtask`."
                    )
                    plan_text = "\n".join(
                        f"- Step {s['step']} ({s.get('assignee', '')}): {s['title']}" for s in plan
                    )
                    lead_prompt = (
                        f"Project: {project['name']}\nTask: {task['title']}\n"
                        f"Description:\n{task['description'] or '(None)'}\n\n"
                        f"Team Plan:\n{plan_text}\n\n"
                        "Delegate work to your teammates and coordinate until all subtasks are complete."
                    )
                    ok, lead_out = await self._run_member_deep_agent(
                        task_id=task_id,
                        team_name=team["name"],
                        member=lead_member,
                        repo_path=repo_path,
                        system_prompt=lead_sys,
                        user_prompt=lead_prompt,
                        tools=[*collab_tools, delegate_subtask_to_teammate],
                    )
                    member_summaries[lead_member["agent_name"]] = lead_out
                    if not ok:
                        failures.append(lead_out)

                elif mode == TeamCoordinationMode.PIPELINE:
                    await self._set_team_activity(
                        team_id, f"Running {len(members)}-stage team pipeline..."
                    )
                    for stage_idx, member in enumerate(members, start=1):
                        my_steps = [
                            s
                            for s in plan
                            if s.get("assignee_id") == member["agent_id"] and s.get("status") != "completed"
                        ]
                        if not my_steps:
                            my_steps = [
                                s for s in plan if s.get("status") != "completed"
                            ] or [{"step": stage_idx, "title": f"Review & refine ({member['team_role']})", "status": "pending", "note": ""}]
                        await self._set_team_activity(
                            team_id, f"Pipeline stage {stage_idx}/{len(members)}: {member['agent_name']}"
                        )
                        aname, ok, out = await _run_one_teammate(member, my_steps)
                        member_summaries[aname] = out
                        if not ok:
                            failures.append(out)
                            break

                else:
                    # PARALLEL_SWARM: Run all teammates with assigned unfinished subtasks concurrently!
                    work_batches: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
                    for m in members:
                        m_steps = [
                            s
                            for s in plan
                            if s.get("assignee_id") == m["agent_id"] and s.get("status") != "completed"
                        ]
                        if m_steps:
                            work_batches.append((m, m_steps))

                    # If all remaining steps were unassigned or belonged to one member, ensure remaining exist
                    if not work_batches:
                        remaining = [s for s in plan if s.get("status") != "completed"]
                        if remaining:
                            work_batches.append((lead_member, remaining))

                    max_par = max(1, int(team.get("max_parallel", 3)))
                    sem = asyncio.Semaphore(max_par)
                    await self._set_team_activity(
                        team_id,
                        f"Executing {len(work_batches)} teammate workstream(s) in parallel (max {max_par})...",
                    )

                    async def _guarded(m: dict[str, Any], steps: list[dict[str, Any]]) -> tuple[str, bool, str]:
                        async with sem:
                            return await _run_one_teammate(m, steps)

                    results = await asyncio.gather(
                        *[_guarded(m, steps) for m, steps in work_batches],
                        return_exceptions=True,
                    )
                    for idx, res in enumerate(results):
                        m_name = work_batches[idx][0]["agent_name"]
                        if isinstance(res, BaseException):
                            if isinstance(res, asyncio.CancelledError):
                                raise res
                            failures.append(f"[{m_name}] {res}")
                            member_summaries[m_name] = f"Error: {res}"
                        else:
                            aname, ok, out = res
                            member_summaries[aname] = out
                            if not ok:
                                failures.append(out)

                if failures and len(failures) == len(member_summaries):
                    return {"error": "All team members failed:\n" + "\n".join(failures)}

                combined = "\n\n".join(
                    f"### {name}\n{text}" for name, text in member_summaries.items()
                )
                return {
                    "member_summaries": member_summaries,
                    "team_summary": combined,
                }
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Team execution failed for task %s", task_id)
                return {"error": f"Team execution failed: {exc}"}

        async def run_verification(state: TeamTaskState) -> TeamTaskState:
            repo_path = Path(state["repo_path"])
            try:
                updated = await self.db.transition_task(
                    task_id,
                    TaskLane.TESTING,
                    agent_id=lead_member["agent_id"],
                    note=f"Team '{team['name']}' finished parallel implementation; moving to testing.",
                )
                if updated:
                    await self.bus.publish("task_updated", updated)

                await self._set_team_activity(team_id, "Verifying team changes & running tests...")
                await self._set_agent_activity(
                    lead_member["agent_id"], f"[{team['name']}] Verifying integrated changes..."
                )
                diff_summary = await git_service.get_diff_summary(repo_path)
                await self._log(task_id, lead_member["agent_id"], "test", diff_summary)

                test_cmd = (project.get("test_command") or "").strip()
                if test_cmd:
                    await self._log(
                        task_id, lead_member["agent_id"], "test", f"Running project test command: {test_cmd}"
                    )
                    passed, output = await git_service.run_test_command(repo_path, test_cmd)
                    await self._log(
                        task_id,
                        lead_member["agent_id"],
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
                    return {"diff_summary": diff_summary, "test_passed": True, "test_output": output}

                return {"diff_summary": diff_summary, "test_passed": True, "test_output": ""}
            except Exception as exc:
                logger.exception("Team verification failed for task %s", task_id)
                return {"error": f"Verification failed: {exc}"}

        async def finalize_task(state: TeamTaskState) -> TeamTaskState:
            repo_path = Path(state["repo_path"])
            await self._set_team_activity(team_id, "Finalizing task and moving to Done...")

            latest_task = await self.db.get_task(task_id)
            plan_now = list((latest_task or {}).get("plan") or [])
            if plan_now:
                final_plan = []
                for item in plan_now:
                    c = dict(item)
                    if c.get("status") == "in_progress":
                        c["status"] = "completed"
                    final_plan.append(c)
                await self.db.set_task_plan(task_id, final_plan)

            commit_note = ""
            if ci_config.auto_commit:
                committed, commit_msg = await git_service.commit_changes(
                    repo_path, f"[Team: {team['name']}] {task['title']}"
                )
                commit_note = f"Auto-commit: {commit_msg}"
                await self._log(
                    task_id, lead_member["agent_id"], "action", f"Git auto-commit ({committed}): {commit_msg}"
                )

            review_msg = await self.db.add_team_message(
                task_id,
                team_id,
                lead_member["agent_id"],
                f"Integration & verification complete. Moving '{task['title']}' to Done!",
                message_type="review",
            )
            await self.bus.publish("team_message", review_msg)

            parts = [
                f"Completed by Agent Team: {team['name']} ({mode.value})",
                state.get("team_summary", ""),
                state.get("diff_summary", ""),
                commit_note,
            ]
            result_summary = "\n\n".join(p for p in parts if p)[:4000]
            updated = await self.db.transition_task(
                task_id,
                TaskLane.DONE,
                agent_id=lead_member["agent_id"],
                note=f"Team '{team['name']}' completed and verified task.",
                result_summary=result_summary,
                error_message="",
            )
            if updated:
                await self.bus.publish("task_updated", updated)
            refreshed_project = await self.db.get_project(project["id"])
            if refreshed_project:
                await self.bus.publish("project_updated", refreshed_project)
            return {"succeeded": True, "current_lane": TaskLane.DONE.value}

        async def handle_failure(state: TeamTaskState) -> TeamTaskState:
            err = state.get("error") or "Unknown team execution error."
            await self._set_team_activity(team_id, f"Task failed: {err[:140]}")
            latest_task = await self.db.get_task(task_id)
            plan_now = list((latest_task or {}).get("plan") or [])
            if plan_now:
                failed_plan = []
                for item in plan_now:
                    c = dict(item)
                    if c.get("status") == "in_progress":
                        c["status"] = "failed"
                    failed_plan.append(c)
                await self.db.set_task_plan(task_id, failed_plan)
            updated = await self.db.transition_task(
                task_id,
                TaskLane.FAILED,
                agent_id=lead_member["agent_id"],
                note=err[:300],
                error_message=err[:2000],
            )
            if updated:
                await self.bus.publish("task_updated", updated)
            refreshed_project = await self.db.get_project(project["id"])
            if refreshed_project:
                await self.bus.publish("project_updated", refreshed_project)
            return {"succeeded": False, "error": err, "current_lane": TaskLane.FAILED.value}

        def route_on_error(next_node: str) -> Callable[[TeamTaskState], str]:
            def _router(state: TeamTaskState) -> str:
                return "handle_failure" if state.get("error") else next_node
            return _router

        graph = StateGraph(TeamTaskState)
        graph.add_node("prepare_workspace", prepare_workspace)
        graph.add_node("lead_plan_and_assign", lead_plan_and_assign)
        graph.add_node("execute_team_work", execute_team_work)
        graph.add_node("run_verification", run_verification)
        graph.add_node("finalize_task", finalize_task)
        graph.add_node("handle_failure", handle_failure)

        graph.add_edge(START, "prepare_workspace")
        graph.add_conditional_edges(
            "prepare_workspace",
            route_on_error("lead_plan_and_assign"),
            {"lead_plan_and_assign": "lead_plan_and_assign", "handle_failure": "handle_failure"},
        )
        graph.add_conditional_edges(
            "lead_plan_and_assign",
            route_on_error("execute_team_work"),
            {"execute_team_work": "execute_team_work", "handle_failure": "handle_failure"},
        )
        graph.add_conditional_edges(
            "execute_team_work",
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
        return await compiled.ainvoke(
            {
                "task_id": task_id,
                "team_id": team_id,
                "project_id": project["id"],
                "current_lane": TaskLane.PROCESSING.value,
            }
        )
