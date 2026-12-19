"""LangChain tools bound to the Kanban board so Deep Agents can plan subtasks, report live status, and move lanes."""

from __future__ import annotations

from typing import Any, Callable

from langchain_core.tools import tool

from app.database import Database
from app.events import EventBus
from app.models import TaskLane

ALLOWED_AGENT_LANES = {TaskLane.PROCESSING.value, TaskLane.TESTING.value, TaskLane.DONE.value}
ALLOWED_STEP_STATUSES = {"pending", "in_progress", "completed", "failed"}


def _format_plan_summary(plan: list[dict[str, Any]]) -> str:
    icons = {"completed": "x", "in_progress": ">", "failed": "!", "pending": " "}
    lines = []
    for item in plan:
        mark = icons.get(item.get("status", "pending"), " ")
        note = f" ({item['note']})" if item.get("note") else ""
        lines.append(f"{item['step']}. [{mark}] {item['title']}{note}")
    return "\n".join(lines)


def build_board_tools(
    *,
    database: Database,
    bus: EventBus,
    task_id: str,
    agent_id: str,
    on_lane_change: Callable[[str], None] | None = None,
    on_plan_created: Callable[[], None] | None = None,
) -> list[Any]:
    """Create task-scoped LangChain tools for a Deep Agent worker."""

    @tool
    async def create_task_plan(steps: list[str]) -> str:
        """Create a clear step-by-step execution plan (checklist of subtasks) for the current Kanban task.
        Call this FIRST before editing files so the user can see all planned subtasks on the Kanban card.
        Example: create_task_plan(steps=['Inspect repository', 'Create stylesheet', 'Build pages', 'Verify output'])
        """
        cleaned_steps = [str(s).strip() for s in steps if str(s).strip()]
        if not cleaned_steps:
            return "Plan must contain at least one non-empty step."

        plan_items = [
            {
                "step": idx,
                "title": title[:200],
                "status": "in_progress" if idx == 1 else "pending",
                "note": "",
            }
            for idx, title in enumerate(cleaned_steps[:20], start=1)
        ]
        updated_task = await database.set_task_plan(task_id, plan_items)
        if on_plan_created:
            on_plan_created()
        if updated_task:
            await bus.publish("task_updated", updated_task)
        first_title = plan_items[0]["title"]
        agent = await database.update_agent_activity(
            agent_id, f"Step 1/{len(plan_items)}: {first_title[:140]}"
        )
        if agent:
            await bus.publish("agent_updated", agent)
        log = await database.add_task_log(
            task_id,
            agent_id,
            "action",
            f"Created step-by-step plan ({len(plan_items)} subtasks):\n{_format_plan_summary(plan_items)}",
        )
        await bus.publish("task_log", log)
        return f"Task plan saved ({len(plan_items)} steps):\n{_format_plan_summary(plan_items)}"

    @tool
    async def update_plan_step(step_number: int, status: str, note: str = "") -> str:
        """Update the status of a subtask in your step-by-step plan.
        Args:
            step_number: 1-based step number from create_task_plan.
            status: One of 'pending', 'in_progress', 'completed', 'failed'.
            note: Optional short note about what was accomplished or encountered.
        """
        normalized = status.strip().lower()
        if normalized == "done":
            normalized = "completed"
        if normalized not in ALLOWED_STEP_STATUSES:
            return f"Invalid status '{status}'. Use one of: pending, in_progress, completed, failed."

        task = await database.get_task(task_id)
        if not task:
            return "Task no longer exists."
        plan = list(task.get("plan") or [])
        if not plan:
            return "No plan exists yet. Call create_task_plan first."
        if step_number < 1 or step_number > len(plan):
            return f"Invalid step_number {step_number}. Valid range is 1..{len(plan)}."

        target = dict(plan[step_number - 1])
        target["status"] = normalized
        if note.strip():
            target["note"] = note.strip()[:200]
        plan[step_number - 1] = target

        # Auto-advance next pending step to in_progress when completing a step
        active_step = target if normalized == "in_progress" else None
        if normalized == "completed" and not any(p.get("status") == "in_progress" for p in plan):
            for idx, item in enumerate(plan):
                if item.get("status") == "pending":
                    nxt = dict(item)
                    nxt["status"] = "in_progress"
                    plan[idx] = nxt
                    active_step = nxt
                    break

        updated_task = await database.set_task_plan(task_id, plan)
        if updated_task:
            await bus.publish("task_updated", updated_task)

        done_count = sum(1 for p in plan if p.get("status") == "completed")
        if active_step:
            activity_text = (
                f"Step {active_step['step']}/{len(plan)}: {active_step['title'][:140]}"
            )
        else:
            activity_text = f"Plan progress: {done_count}/{len(plan)} subtasks done"

        agent = await database.update_agent_activity(agent_id, activity_text)
        if agent:
            await bus.publish("agent_updated", agent)

        log_msg = f"Subtask {step_number}/{len(plan)} [{normalized}]: {target['title']}"
        if note.strip():
            log_msg += f" — {note.strip()[:160]}"
        log = await database.add_task_log(
            task_id,
            agent_id,
            "success" if normalized == "completed" else ("error" if normalized == "failed" else "action"),
            log_msg,
        )
        await bus.publish("task_log", log)
        return (
            f"Updated step {step_number} to '{normalized}' ({done_count}/{len(plan)} done):\n"
            f"{_format_plan_summary(plan)}"
        )

    @tool
    async def report_activity(status_text: str) -> str:
        """Update your live status indicator on the Agent Management dashboard.
        Call this with a short phrase describing what you are currently doing
        (e.g. 'Inspecting router files', 'Implementing login endpoint', 'Running pytest').
        """
        cleaned = status_text.strip()[:200] or "Working on task"
        agent = await database.update_agent_activity(agent_id, cleaned)
        log = await database.add_task_log(task_id, agent_id, "action", cleaned)
        if agent:
            await bus.publish("agent_updated", agent)
        await bus.publish("task_log", log)
        return f"Activity updated: {cleaned}"

    @tool
    async def move_task_lane(lane: str, reason: str = "") -> str:
        """Move the current Kanban task to another lane.
        Valid lanes: 'processing', 'testing', 'done'.
        """
        normalized = lane.strip().lower()
        if normalized not in ALLOWED_AGENT_LANES:
            return (
                f"Invalid lane '{lane}'. Allowed lanes are: "
                f"{', '.join(sorted(ALLOWED_AGENT_LANES))}."
            )
        target_lane = TaskLane(normalized)
        task = await database.transition_task(
            task_id,
            target_lane,
            agent_id=agent_id,
            note=reason.strip() or f"Moved to {normalized} by agent",
        )
        if on_lane_change:
            on_lane_change(normalized)
        if task:
            await bus.publish("task_updated", task)
        agent = await database.update_agent_activity(
            agent_id, f"Moved task to '{normalized}'" + (f": {reason[:120]}" if reason else "")
        )
        if agent:
            await bus.publish("agent_updated", agent)
        return f"Task moved to '{normalized}' lane."

    @tool
    async def record_task_note(note: str) -> str:
        """Append a detailed progress note or engineering finding to the task's execution log."""
        cleaned = note.strip()
        if not cleaned:
            return "Empty note ignored."
        log = await database.add_task_log(task_id, agent_id, "info", cleaned[:1500])
        await bus.publish("task_log", log)
        return "Progress note recorded."

    return [
        create_task_plan,
        update_plan_step,
        report_activity,
        move_task_lane,
        record_task_note,
    ]
