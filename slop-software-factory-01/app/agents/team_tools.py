"""LangChain tools enabling Agent Team planning, shared Team Board messaging, peer help, and delegation."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine, Optional

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool

from app.database import Database
from app.events import EventBus


def _resolve_teammate(name_hint: str, members: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    needle = (name_hint or "").strip().lower()
    if not needle:
        return None
    for m in members:
        if m["agent_name"].lower() == needle or m["team_role"].lower() == needle:
            return m
    for m in members:
        if needle in m["agent_name"].lower() or needle in m["team_role"].lower():
            return m
    return None


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts).strip()
    return str(content).strip() if content else ""


def build_team_planning_tools(
    *,
    database: Database,
    bus: EventBus,
    task_id: str,
    team_id: str,
    lead_agent_id: str,
    members: list[dict[str, Any]],
    plan_lock: asyncio.Lock,
    on_plan_created: Callable[[], None] | None = None,
) -> list[Any]:
    """Tools given to the Team Lead to create a parallel subtask plan assigned across teammates."""

    @tool
    async def create_team_plan(subtasks: list[dict[str, str]]) -> str:
        """Create a step-by-step team execution plan assigning concrete, non-overlapping subtasks to teammates.
        Each item in `subtasks` must be an object with:
          - title: concise description of the subtask (include target files/directories so teammates don't conflict)
          - assignee: teammate agent name from the team roster
          - note: optional implementation hint or file ownership scope
        Example:
          create_team_plan(subtasks=[
            {"title": "Build backend API in /api.py", "assignee": "BackendBot", "note": "Owns /api.py"},
            {"title": "Build UI in /index.html and /style.css", "assignee": "FrontendBot", "note": "Owns /index.html, /style.css"}
          ])
        """
        if not subtasks:
            return "Please provide at least one subtask."

        plan_items: list[dict[str, Any]] = []
        for idx, raw in enumerate(subtasks[:20], start=1):
            if isinstance(raw, str):
                title = raw.strip()
                assignee_hint = ""
                note = ""
            elif isinstance(raw, dict):
                title = str(raw.get("title") or raw.get("step") or raw.get("content") or "").strip()
                assignee_hint = str(raw.get("assignee") or raw.get("agent") or raw.get("owner") or "").strip()
                note = str(raw.get("note") or raw.get("files") or "").strip()
            else:
                continue
            if not title:
                continue

            matched = _resolve_teammate(assignee_hint, members) if assignee_hint else None
            if matched is None and members:
                matched = members[(idx - 1) % len(members)]

            plan_items.append(
                {
                    "step": idx,
                    "title": title[:200],
                    "status": "pending",
                    "note": note[:200],
                    "assignee": matched["agent_name"] if matched else "",
                    "assignee_id": matched["agent_id"] if matched else None,
                }
            )

        if not plan_items:
            return "No valid subtasks found."

        async with plan_lock:
            updated_task = await database.set_task_plan(task_id, plan_items)
        if on_plan_created:
            on_plan_created()
        if updated_task:
            await bus.publish("task_updated", updated_task)

        lines = [
            f"{p['step']}. [{p['assignee'] or 'Unassigned'}] {p['title']}"
            + (f" — {p['note']}" if p["note"] else "")
            for p in plan_items
        ]
        summary_text = f"Team execution plan ({len(plan_items)} subtasks):\n" + "\n".join(lines)
        msg = await database.add_team_message(
            task_id,
            team_id,
            lead_agent_id,
            summary_text,
            message_type="plan",
        )
        await bus.publish("team_message", msg)
        log = await database.add_task_log(task_id, lead_agent_id, "action", summary_text)
        await bus.publish("task_log", log)
        return summary_text

    return [create_team_plan]


def build_team_collaboration_tools(
    *,
    database: Database,
    bus: EventBus,
    task_id: str,
    team_id: str,
    agent_id: str,
    agent_name: str,
    members: list[dict[str, Any]],
    model_builder: Callable[[str], Coroutine[Any, Any, BaseChatModel]],
    plan_lock: asyncio.Lock,
) -> list[Any]:
    """Tools allowing teammates to collaborate, share contracts, update their subtasks, and ask peers for help."""

    @tool
    async def update_my_subtask(step_number: int, status: str, note: str = "") -> str:
        """Update the status of a subtask in the shared team plan.
        Args:
            step_number: 1-based step number from the team plan.
            status: 'pending', 'in_progress', 'completed', or 'failed'.
            note: short summary of what was completed or discovered.
        """
        norm = status.strip().lower()
        if norm == "done":
            norm = "completed"
        if norm not in {"pending", "in_progress", "completed", "failed"}:
            return f"Invalid status '{status}'. Use pending, in_progress, completed, or failed."

        async with plan_lock:
            task = await database.get_task(task_id)
            if not task:
                return "Task not found."
            plan = list(task.get("plan") or [])
            if step_number < 1 or step_number > len(plan):
                return f"Invalid step_number {step_number} (valid 1..{len(plan)})."
            item = dict(plan[step_number - 1])
            item["status"] = norm
            if note.strip():
                item["note"] = note.strip()[:200]
            plan[step_number - 1] = item
            updated_task = await database.set_task_plan(task_id, plan)

        if updated_task:
            await bus.publish("task_updated", updated_task)

        agent = await database.update_agent_activity(
            agent_id, f"Subtask #{step_number} [{norm}]: {item['title'][:120]}"
        )
        if agent:
            await bus.publish("agent_updated", agent)

        log_msg = f"[{agent_name}] Subtask {step_number}/{len(plan)} [{norm}]: {item['title']}"
        if note.strip():
            log_msg += f" — {note.strip()[:160]}"
        log = await database.add_task_log(
            task_id,
            agent_id,
            "success" if norm == "completed" else ("error" if norm == "failed" else "action"),
            log_msg,
        )
        await bus.publish("task_log", log)
        return f"Updated subtask #{step_number} to '{norm}'."

    @tool
    async def post_team_message(
        message: str,
        message_type: str = "update",
        target_teammate: str = "",
    ) -> str:
        """Post a message to the shared Team Collaboration Board so your teammates can coordinate with you.
        Use this to share file paths, API endpoints, CSS class names, or status updates.
        Args:
            message: Clear, concise info for teammates.
            message_type: 'update', 'handoff', 'help_request', or 'review'.
            target_teammate: Optional teammate name to address directly (empty = broadcast to whole team).
        """
        cleaned = message.strip()
        if not cleaned:
            return "Empty message ignored."
        mtype = message_type.strip().lower()
        if mtype not in {"plan", "update", "help_request", "help_response", "handoff", "review"}:
            mtype = "update"
        target = _resolve_teammate(target_teammate, members) if target_teammate else None
        msg = await database.add_team_message(
            task_id,
            team_id,
            agent_id,
            cleaned,
            to_agent_id=target["agent_id"] if target else None,
            message_type=mtype,
        )
        await bus.publish("team_message", msg)
        log = await database.add_task_log(
            task_id,
            agent_id,
            "action",
            f"Team board ({mtype}" + (f" -> {target['agent_name']}" if target else "") + f"): {cleaned[:200]}",
        )
        await bus.publish("task_log", log)
        return "Message posted to the Team Collaboration Board."

    @tool
    async def read_team_board() -> str:
        """Read recent messages posted by your teammates on this task's shared Team Collaboration Board."""
        messages = await database.list_team_messages(task_id, limit=30)
        if not messages:
            return "Team Collaboration Board is currently empty."
        lines = []
        for m in messages[-20:]:
            target_str = f" -> {m['to_agent_name']}" if m.get("to_agent_name") else ""
            lines.append(f"[{m['message_type'].upper()}] {m['from_agent_name']}{target_str}: {m['content']}")
        return "\n".join(lines)

    @tool
    async def ask_teammate_for_help(teammate_name: str, question: str) -> str:
        """Ask a specific teammate for concrete technical help, code review, or interface clarification.
        The teammate's model will respond directly and both the question and answer are posted on the Team Board.
        """
        peer = _resolve_teammate(teammate_name, [m for m in members if m["agent_id"] != agent_id])
        if not peer:
            available = ", ".join(m["agent_name"] for m in members if m["agent_id"] != agent_id) or "none"
            return f"Teammate '{teammate_name}' not found. Available teammates: {available}."

        q = question.strip()
        if not q:
            return "Question cannot be empty."

        req_msg = await database.add_team_message(
            task_id,
            team_id,
            agent_id,
            q,
            to_agent_id=peer["agent_id"],
            message_type="help_request",
        )
        await bus.publish("team_message", req_msg)

        helper_agent = await database.update_agent_activity(
            peer["agent_id"], f"Helping {agent_name}: {q[:120]}"
        )
        if helper_agent:
            await bus.publish("agent_updated", helper_agent)

        try:
            recent = await database.list_team_messages(task_id, limit=15)
            board_ctx = "\n".join(
                f"- {m['from_agent_name']} ({m['message_type']}): {m['content'][:300]}"
                for m in recent[-10:]
            )
            peer_llm = await model_builder(peer["agent_id"])
            reply_msg = await peer_llm.ainvoke(
                [
                    SystemMessage(
                        content=(
                            f"You are {peer['agent_name']} (Role: {peer['team_role']}) on an autonomous "
                            "Software Factory engineering team. Your teammate is asking for your help. "
                            "Give a concise, concrete, directly actionable technical answer."
                        )
                    ),
                    HumanMessage(
                        content=(
                            f"Recent Team Board context:\n{board_ctx}\n\n"
                            f"Question from {agent_name}:\n{q}"
                        )
                    ),
                ]
            )
            answer = _extract_text(reply_msg.content) or "Acknowledged."
        except Exception as exc:
            answer = f"Could not reach {peer['agent_name']} right now: {exc}"

        resp_msg = await database.add_team_message(
            task_id,
            team_id,
            peer["agent_id"],
            answer,
            to_agent_id=agent_id,
            message_type="help_response",
        )
        await bus.publish("team_message", resp_msg)
        log = await database.add_task_log(
            task_id,
            peer["agent_id"],
            "action",
            f"Helped {agent_name}: {answer[:200]}",
        )
        await bus.publish("task_log", log)
        return f"Reply from {peer['agent_name']} ({peer['team_role']}):\n{answer}"

    return [update_my_subtask, post_team_message, read_team_board, ask_teammate_for_help]
