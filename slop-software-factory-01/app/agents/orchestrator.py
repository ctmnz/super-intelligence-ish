"""Background multi-agent pool orchestrator with stall watchdog and resume/restart control."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Optional

from app.agents.runner import ModelFactory, TaskExecutionRunner
from app.agents.team_runner import TeamExecutionRunner
from app.config import (
    AGENT_QUIET_SECONDS,
    AGENT_STALL_SECONDS,
    ORCHESTRATOR_POLL_INTERVAL,
)
from app.database import Database, db
from app.events import EventBus, event_bus
from app.models import OrchestratorStatus, TaskLane, TaskUpdate

logger = logging.getLogger(__name__)


class AgentOrchestrator:
    """Continuously assigns pending 'todo' tasks to free agents and monitors live pulse health."""

    def __init__(
        self,
        database: Database = db,
        bus: EventBus = event_bus,
        poll_interval: float = ORCHESTRATOR_POLL_INTERVAL,
        model_factory: Optional[ModelFactory] = None,
    ) -> None:
        self.db = database
        self.bus = bus
        self.poll_interval = poll_interval
        self.runner = TaskExecutionRunner(database=database, bus=bus, model_factory=model_factory)
        self.team_runner = TeamExecutionRunner(database=database, bus=bus, model_factory=model_factory)

        self._running = False
        self._paused = False
        self._loop_task: Optional[asyncio.Task[None]] = None
        self._wakeup = asyncio.Event()
        self._active_runs: dict[str, tuple[str, asyncio.Task[None]]] = {}
        self._active_team_members: dict[str, list[str]] = {}
        self._controlled_cancels: set[str] = set()
        self._last_pulse_states: dict[str, str] = {}

    async def start(self) -> None:
        if self._running:
            return
        recovered = await self.db.recover_interrupted_runs()
        if recovered:
            logger.info("Recovered %d interrupted agent run(s) on startup.", recovered)
        self._running = True
        self._loop_task = asyncio.create_task(self._dispatch_loop(), name="agent-orchestrator")
        await self._broadcast_status()

    async def stop(self) -> None:
        self._running = False
        self._wakeup.set()
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None

        run_tasks = [t for _, t in list(self._active_runs.values())]
        for run_task in run_tasks:
            run_task.cancel()
        if run_tasks:
            await asyncio.gather(*run_tasks, return_exceptions=True)
        self._active_runs.clear()
        self._controlled_cancels.clear()

    def notify(self) -> None:
        """Wake the orchestrator immediately when tasks or agents change."""
        self._wakeup.set()

    async def pause(self) -> OrchestratorStatus:
        self._paused = True
        status = await self.get_status()
        await self.bus.publish("orchestrator_updated", status.model_dump())
        return status

    async def resume(self) -> OrchestratorStatus:
        self._paused = False
        self.notify()
        status = await self.get_status()
        await self.bus.publish("orchestrator_updated", status.model_dump())
        return status

    async def get_status(self) -> OrchestratorStatus:
        agents = await self.db.list_agents()
        tasks = await self.db.list_tasks(lane=TaskLane.TODO.value)
        free_agents = sum(1 for a in agents if a["is_free"])
        busy_agents = sum(1 for a in agents if a["status"] == "working")
        stalled_agents = sum(1 for a in agents if a.get("pulse_state") == "stalled")
        queued_tasks = sum(
            1
            for t in tasks
            if not t.get("assigned_agent_id") and t.get("project_active", True)
        )
        return OrchestratorStatus(
            running=self._running,
            paused=self._paused,
            active_runs=len(self._active_runs),
            poll_interval=self.poll_interval,
            free_agents=free_agents,
            busy_agents=busy_agents,
            queued_tasks=queued_tasks,
            metadata={
                "sse_clients": self.bus.subscriber_count,
                "stalled_agents": stalled_agents,
                "quiet_seconds": AGENT_QUIET_SECONDS,
                "stall_seconds": AGENT_STALL_SECONDS,
            },
        )

    async def broadcast_status(self) -> None:
        status = await self.get_status()
        await self.bus.publish("orchestrator_updated", status.model_dump())

    async def _broadcast_status(self) -> None:
        await self.broadcast_status()

    def _spawn_team_run(
        self,
        team_id: str,
        task_id: str,
        member_agent_ids: list[str],
        *,
        resume_mode: bool = False,
    ) -> None:
        run_id = str(uuid.uuid4())
        self._active_team_members[task_id] = list(member_agent_ids)
        run_task = asyncio.create_task(
            self._execute_team_assignment(
                team_id,
                task_id,
                list(member_agent_ids),
                run_id=run_id,
                resume_mode=resume_mode,
            ),
            name=f"team-run-{team_id[:8]}-{task_id[:8]}",
        )
        self._active_runs[task_id] = (run_id, run_task)

        def _cleanup(_t: asyncio.Task[None], tid: str = task_id, rid: str = run_id) -> None:
            current = self._active_runs.get(tid)
            if current and current[0] == rid:
                self._active_runs.pop(tid, None)
                self._active_team_members.pop(tid, None)

        run_task.add_done_callback(_cleanup)

    def _spawn_run(self, agent_id: str, task_id: str, *, resume_mode: bool = False) -> None:
        run_id = str(uuid.uuid4())
        run_task = asyncio.create_task(
            self._execute_assignment(
                agent_id,
                task_id,
                run_id=run_id,
                resume_mode=resume_mode,
            ),
            name=f"run-{agent_id[:8]}-{task_id[:8]}",
        )
        self._active_runs[task_id] = (run_id, run_task)

        def _cleanup(_t: asyncio.Task[None], tid: str = task_id, rid: str = run_id) -> None:
            current = self._active_runs.get(tid)
            if current and current[0] == rid:
                self._active_runs.pop(tid, None)

        run_task.add_done_callback(_cleanup)

    async def _cancel_active_run(self, task_id: str) -> bool:
        entry = self._active_runs.pop(task_id, None)
        if not entry:
            return False
        run_id, run_task = entry
        self._controlled_cancels.add(run_id)
        if not run_task.done():
            run_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(run_task), timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception:
                pass
        return True

    async def resume_or_restart_task(
        self,
        task_id: str,
        *,
        mode: str = "resume",
        preferred_agent_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Cancel a hung/active run and either resume from workspace state or restart cleanly."""
        if mode not in ("resume", "restart"):
            raise ValueError("mode must be 'resume' or 'restart'")

        task = await self.db.get_task(task_id)
        if not task:
            raise KeyError("Task not found.")

        assigned_team_id = task.get("assigned_team_id") or task.get("preferred_team_id")
        if assigned_team_id and task.get("assigned_team_id"):
            return await self._resume_or_restart_team_task(task_id, assigned_team_id, mode=mode)

        old_agent_id = task.get("assigned_agent_id")
        target_agent_id = preferred_agent_id or old_agent_id

        was_running = await self._cancel_active_run(task_id)

        if mode == "resume":
            if not target_agent_id:
                agents = await self.db.list_agents()
                free = next((a for a in agents if a["is_free"]), None)
                if free:
                    target_agent_id = free["id"]

            if target_agent_id:
                if old_agent_id and old_agent_id != target_agent_id:
                    old_released = await self.db.release_agent(
                        old_agent_id, succeeded=False, count_outcome=False
                    )
                    if old_released:
                        await self.bus.publish("agent_updated", old_released)

                pair = await self.db.prepare_resume_assignment(
                    target_agent_id, task_id, mode="resume"
                )
                assert pair is not None
                agent, updated_task = pair
                log = await self.db.add_task_log(
                    task_id,
                    target_agent_id,
                    "action",
                    f"Manual RESUME triggered by user{' (cancelled stalled run)' if was_running else ''}. "
                    f"Continuing work on agent '{agent['name']}' from existing workspace files.",
                )
                await self.bus.publish("task_log", log)
                await self.bus.publish("agent_updated", agent)
                await self.bus.publish("task_updated", updated_task)
                self._spawn_run(target_agent_id, task_id, resume_mode=True)
                await self._broadcast_status()
                return {"mode": "resume", "task": updated_task, "agent": agent}

            # Fallback if no agent exists to resume immediately: move to todo
            updated_task = await self.db.update_task(task_id, TaskUpdate(lane=TaskLane.TODO))
            assert updated_task is not None
            log = await self.db.add_task_log(
                task_id,
                None,
                "action",
                "Manual RESUME queued task to 'todo' (no available agent yet).",
            )
            await self.bus.publish("task_log", log)
            await self.bus.publish("task_updated", updated_task)
            self.notify()
            await self._broadcast_status()
            return {"mode": "resume", "task": updated_task, "agent": None}

        # mode == "restart"
        if old_agent_id:
            released = await self.db.release_agent(
                old_agent_id, succeeded=False, count_outcome=False
            )
            if released:
                await self.bus.publish("agent_updated", released)

        if target_agent_id and target_agent_id == old_agent_id and not self._paused:
            pair = await self.db.prepare_resume_assignment(
                target_agent_id, task_id, mode="restart"
            )
            assert pair is not None
            agent, updated_task = pair
            log = await self.db.add_task_log(
                task_id,
                target_agent_id,
                "action",
                f"Manual RESTART triggered by user{' (cancelled stalled run)' if was_running else ''}. "
                f"Starting a fresh run on agent '{agent['name']}'.",
            )
            await self.bus.publish("task_log", log)
            await self.bus.publish("agent_updated", agent)
            await self.bus.publish("task_updated", updated_task)
            self._spawn_run(target_agent_id, task_id, resume_mode=False)
            await self._broadcast_status()
            return {"mode": "restart", "task": updated_task, "agent": agent}

        updated_task = await self.db.update_task(task_id, TaskUpdate(lane=TaskLane.TODO))
        assert updated_task is not None
        log = await self.db.add_task_log(
            task_id,
            None,
            "action",
            "Manual RESTART triggered by user; task reset to 'todo' for a fresh pickup.",
        )
        await self.bus.publish("task_log", log)
        await self.bus.publish("task_updated", updated_task)
        self.notify()
        await self._broadcast_status()
        return {"mode": "restart", "task": updated_task, "agent": None}

    async def resume_or_restart_agent(
        self,
        agent_id: str,
        *,
        mode: str = "resume",
    ) -> dict[str, Any]:
        """Resume or restart whatever task the given agent is currently working on."""
        agent = await self.db.get_agent(agent_id)
        if not agent:
            raise KeyError("Agent not found.")
        task_id = agent.get("current_task_id")
        if not task_id:
            # If somehow marked working without a task, release cleanly to idle
            if agent["status"] == "working":
                released = await self.db.release_agent(
                    agent_id, succeeded=False, count_outcome=False
                )
                if released:
                    await self.bus.publish("agent_updated", released)
                await self._broadcast_status()
                return {"mode": mode, "task": None, "agent": released}
            raise ValueError("Agent is not currently assigned to a task.")

        return await self.resume_or_restart_task(
            task_id,
            mode=mode,
            preferred_agent_id=agent_id,
        )

    async def _resume_or_restart_team_task(
        self,
        task_id: str,
        team_id: str,
        *,
        mode: str = "resume",
    ) -> dict[str, Any]:
        """Cancel an active team run and either resume or restart the team cleanly."""
        tracked_members = list(self._active_team_members.pop(task_id, []))
        was_running = await self._cancel_active_run(task_id)

        team = await self.db.get_team(team_id)
        if not tracked_members and team:
            tracked_members = [
                m["agent_id"] for m in team["members"] if m["status"] == "working"
            ]

        released_team, released_agents = await self.db.release_team(
            team_id, tracked_members, succeeded=False, count_outcome=False
        )
        for ag in released_agents:
            await self.bus.publish("agent_updated", ag)
        if released_team:
            await self.bus.publish("team_updated", released_team)

        if not self._paused:
            pair = await self.db.prepare_team_resume_assignment(team_id, task_id, mode=mode)
            if pair:
                resumed_team, updated_task, members = pair
                member_ids = [m["id"] for m in members]
                log = await self.db.add_task_log(
                    task_id,
                    updated_task.get("assigned_agent_id"),
                    "action",
                    f"Manual {mode.upper()} triggered for Agent Team '{resumed_team['name']}'"
                    f"{' (cancelled active run)' if was_running else ''}.",
                )
                await self.bus.publish("task_log", log)
                await self.bus.publish("team_updated", resumed_team)
                for ag in members:
                    await self.bus.publish("agent_updated", ag)
                await self.bus.publish("task_updated", updated_task)
                self._spawn_team_run(team_id, task_id, member_ids, resume_mode=(mode == "resume"))
                await self._broadcast_status()
                return {"mode": mode, "task": updated_task, "team": resumed_team, "agent": None}

        updated_task = await self.db.update_task(task_id, TaskUpdate(lane=TaskLane.TODO))
        assert updated_task is not None
        await self.bus.publish("task_updated", updated_task)
        self.notify()
        await self._broadcast_status()
        return {"mode": mode, "task": updated_task, "team": released_team, "agent": None}

    async def dispatch_once(self) -> int:
        """Try to claim and dispatch all pairable Teams first, then individual free agents."""
        if self._paused:
            return 0
        dispatched = 0

        # 1. Dispatch ready Agent Teams first
        while True:
            team_assignment = await self.db.claim_next_team_assignment()
            if not team_assignment:
                break
            team, task, members = team_assignment
            dispatched += 1
            await self.bus.publish("team_updated", team)
            for ag in members:
                await self.bus.publish("agent_updated", ag)
            await self.bus.publish("task_updated", task)
            self._spawn_team_run(
                team["id"],
                task["id"],
                [m["id"] for m in members],
                resume_mode=False,
            )

        # 2. Dispatch remaining unassigned general tasks to free individual agents
        while True:
            assignment = await self.db.claim_next_assignment()
            if not assignment:
                break
            agent, task = assignment
            dispatched += 1
            await self.bus.publish("agent_updated", agent)
            await self.bus.publish("task_updated", task)
            self._spawn_run(agent["id"], task["id"], resume_mode=False)

        if dispatched:
            await self._broadcast_status()
        return dispatched

    async def _check_pulse_health(self) -> None:
        """Broadcast agent/task updates whenever a working agent crosses into slow or stalled."""
        agents = await self.db.list_agents()
        for ag in agents:
            aid = ag["id"]
            pstate = ag.get("pulse_state", "idle")
            prev = self._last_pulse_states.get(aid)
            self._last_pulse_states[aid] = pstate
            if ag["status"] == "working" and prev is not None and prev != pstate:
                await self.bus.publish("agent_updated", ag)
                if ag.get("current_task_id"):
                    task = await self.db.get_task(ag["current_task_id"])
                    if task:
                        await self.bus.publish("task_updated", task)
                if pstate == "stalled" and ag.get("current_task_id"):
                    log = await self.db.add_task_log(
                        ag["current_task_id"],
                        aid,
                        "error",
                        f"Agent '{ag['name']}' appears stalled (no pulse for {ag['idle_seconds']}s). "
                        "Use Resume or Restart to recover.",
                    )
                    await self.bus.publish("task_log", log)

    async def _dispatch_loop(self) -> None:
        while self._running:
            try:
                await self.dispatch_once()
                await self._check_pulse_health()
            except Exception:
                logger.exception("Error during orchestrator dispatch tick.")
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass
            self._wakeup.clear()

    async def _execute_assignment(
        self,
        agent_id: str,
        task_id: str,
        *,
        run_id: str,
        resume_mode: bool = False,
    ) -> None:
        succeeded = False
        error_msg = ""
        try:
            final_state = await self.runner.run(
                agent_id=agent_id,
                task_id=task_id,
                resume_mode=resume_mode,
            )
            succeeded = bool(final_state.get("succeeded"))
            error_msg = str(final_state.get("error") or "")
        except asyncio.CancelledError:
            error_msg = "Execution cancelled."
            raise
        except Exception as exc:
            logger.exception("Unhandled error running task %s on agent %s", task_id, agent_id)
            error_msg = str(exc)
            failed_task = await self.db.transition_task(
                task_id,
                TaskLane.FAILED,
                agent_id=agent_id,
                note=error_msg[:300],
                error_message=error_msg[:2000],
            )
            if failed_task:
                await self.bus.publish("task_updated", failed_task)
        finally:
            if run_id in self._controlled_cancels:
                self._controlled_cancels.discard(run_id)
            else:
                released = await self.db.release_agent(
                    agent_id,
                    succeeded=succeeded,
                    error_message=error_msg,
                )
                if released:
                    await self.bus.publish("agent_updated", released)
                await self._broadcast_status()
                self.notify()

    async def _execute_team_assignment(
        self,
        team_id: str,
        task_id: str,
        member_agent_ids: list[str],
        *,
        run_id: str,
        resume_mode: bool = False,
    ) -> None:
        succeeded = False
        error_msg = ""
        try:
            final_state = await self.team_runner.run(
                team_id=team_id,
                task_id=task_id,
                participating_agent_ids=member_agent_ids,
                resume_mode=resume_mode,
            )
            succeeded = bool(final_state.get("succeeded"))
            error_msg = str(final_state.get("error") or "")
        except asyncio.CancelledError:
            error_msg = "Team execution cancelled."
            raise
        except Exception as exc:
            logger.exception("Unhandled error running task %s on team %s", task_id, team_id)
            error_msg = str(exc)
            failed_task = await self.db.transition_task(
                task_id,
                TaskLane.FAILED,
                note=error_msg[:300],
                error_message=error_msg[:2000],
            )
            if failed_task:
                await self.bus.publish("task_updated", failed_task)
        finally:
            if run_id in self._controlled_cancels:
                self._controlled_cancels.discard(run_id)
            else:
                released_team, released_agents = await self.db.release_team(
                    team_id,
                    member_agent_ids,
                    succeeded=succeeded,
                    error_message=error_msg,
                )
                for ag in released_agents:
                    await self.bus.publish("agent_updated", ag)
                if released_team:
                    await self.bus.publish("team_updated", released_team)
                await self._broadcast_status()
                self.notify()


orchestrator = AgentOrchestrator()
