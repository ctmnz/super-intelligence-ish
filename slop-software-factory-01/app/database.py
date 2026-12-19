"""Async SQLite database layer for projects, tasks, agents, and execution logs."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from app.config import (
    AGENT_QUIET_SECONDS,
    AGENT_STALL_SECONDS,
    DATABASE_PATH,
    PROVIDER_DEFAULTS,
)
from app.models import (
    AgentCreate,
    AgentProvider,
    AgentStatus,
    AgentUpdate,
    CIConfig,
    ProjectCreate,
    ProjectUpdate,
    TaskCreate,
    TaskLane,
    TaskPriority,
    TaskUpdate,
    TeamCreate,
    TeamStatus,
    TeamUpdate,
)

PRIORITY_ORDER_SQL = """
CASE priority
    WHEN 'critical' THEN 0
    WHEN 'high' THEN 1
    WHEN 'medium' THEN 2
    WHEN 'low' THEN 3
    ELSE 4
END
"""

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    repo_url TEXT NOT NULL DEFAULT '',
    repo_path TEXT NOT NULL,
    default_branch TEXT NOT NULL DEFAULT 'main',
    test_command TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    ci_config TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'Software Engineer',
    provider TEXT NOT NULL DEFAULT 'ollama',
    base_url TEXT NOT NULL,
    model_name TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',
    system_prompt TEXT NOT NULL DEFAULT '',
    temperature REAL NOT NULL DEFAULT 0.2,
    max_steps INTEGER NOT NULL DEFAULT 60,
    allow_shell INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'idle',
    current_task_id TEXT DEFAULT NULL,
    current_project_id TEXT DEFAULT NULL,
    current_activity TEXT NOT NULL DEFAULT 'Waiting for tasks',
    last_error TEXT NOT NULL DEFAULT '',
    tasks_completed INTEGER NOT NULL DEFAULT 0,
    tasks_failed INTEGER NOT NULL DEFAULT 0,
    total_runs INTEGER NOT NULL DEFAULT 0,
    pulse_count INTEGER NOT NULL DEFAULT 0,
    current_run_started_at TEXT DEFAULT NULL,
    last_heartbeat TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL DEFAULT 'todo',
    priority TEXT NOT NULL DEFAULT 'medium',
    assigned_agent_id TEXT DEFAULT NULL REFERENCES agents(id) ON DELETE SET NULL,
    branch_name TEXT NOT NULL DEFAULT '',
    plan_json TEXT NOT NULL DEFAULT '[]',
    result_summary TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    preferred_team_id TEXT DEFAULT NULL REFERENCES agent_teams(id) ON DELETE SET NULL,
    assigned_team_id TEXT DEFAULT NULL REFERENCES agent_teams(id) ON DELETE SET NULL,
    position INTEGER NOT NULL DEFAULT 0,
    started_at TEXT DEFAULT NULL,
    completed_at TEXT DEFAULT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_teams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    coordination_mode TEXT NOT NULL DEFAULT 'parallel_swarm',
    lead_agent_id TEXT DEFAULT NULL REFERENCES agents(id) ON DELETE SET NULL,
    max_parallel INTEGER NOT NULL DEFAULT 3,
    shared_instructions TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'idle',
    current_task_id TEXT DEFAULT NULL,
    current_project_id TEXT DEFAULT NULL,
    current_activity TEXT NOT NULL DEFAULT 'Waiting for tasks',
    tasks_completed INTEGER NOT NULL DEFAULT 0,
    tasks_failed INTEGER NOT NULL DEFAULT 0,
    total_runs INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS team_members (
    team_id TEXT NOT NULL REFERENCES agent_teams(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    team_role TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (team_id, agent_id)
);

CREATE TABLE IF NOT EXISTS team_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    team_id TEXT NOT NULL REFERENCES agent_teams(id) ON DELETE CASCADE,
    from_agent_id TEXT DEFAULT NULL REFERENCES agents(id) ON DELETE SET NULL,
    to_agent_id TEXT DEFAULT NULL REFERENCES agents(id) ON DELETE SET NULL,
    message_type TEXT NOT NULL DEFAULT 'update',
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    agent_id TEXT DEFAULT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_project_lane ON tasks(project_id, lane);
CREATE INDEX IF NOT EXISTS idx_task_logs_task_id ON task_logs(task_id, id);
CREATE INDEX IF NOT EXISTS idx_agents_status ON agents(status, enabled);
CREATE INDEX IF NOT EXISTS idx_team_members_team ON team_members(team_id, position);
CREATE INDEX IF NOT EXISTS idx_team_messages_task ON team_messages(task_id, id);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_pulse_telemetry(status: str, last_heartbeat: Optional[str]) -> tuple[int, str]:
    """Return (idle_seconds_since_last_pulse, pulse_state) for an agent."""
    if status != AgentStatus.WORKING.value:
        return 0, status or AgentStatus.IDLE.value
    if not last_heartbeat:
        return 0, "pulsing"
    try:
        dt = datetime.fromisoformat(last_heartbeat)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        idle_sec = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except Exception:
        idle_sec = 0
    if idle_sec >= AGENT_STALL_SECONDS:
        return idle_sec, "stalled"
    if idle_sec >= AGENT_QUIET_SECONDS:
        return idle_sec, "slow"
    return idle_sec, "pulsing"


class Database:
    """Async SQLite repository wrapper."""

    def __init__(self, db_path: Path | str = DATABASE_PATH) -> None:
        self.db_path = Path(db_path)

    async def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript(SCHEMA_SQL)
            # Lightweight idempotent migrations for existing databases
            async with conn.execute("PRAGMA table_info(agents)") as cur:
                agent_cols = {row[1] for row in await cur.fetchall()}
            if "pulse_count" not in agent_cols:
                await conn.execute(
                    "ALTER TABLE agents ADD COLUMN pulse_count INTEGER NOT NULL DEFAULT 0"
                )
            async with conn.execute("PRAGMA table_info(projects)") as cur:
                proj_cols = {row[1] for row in await cur.fetchall()}
            if "active" not in proj_cols:
                await conn.execute(
                    "ALTER TABLE projects ADD COLUMN active INTEGER NOT NULL DEFAULT 1"
                )
            async with conn.execute("PRAGMA table_info(tasks)") as cur:
                task_cols = {row[1] for row in await cur.fetchall()}
            if "plan_json" not in task_cols:
                await conn.execute(
                    "ALTER TABLE tasks ADD COLUMN plan_json TEXT NOT NULL DEFAULT '[]'"
                )
            if "preferred_team_id" not in task_cols:
                await conn.execute(
                    "ALTER TABLE tasks ADD COLUMN preferred_team_id TEXT DEFAULT NULL"
                )
            if "assigned_team_id" not in task_cols:
                await conn.execute(
                    "ALTER TABLE tasks ADD COLUMN assigned_team_id TEXT DEFAULT NULL"
                )
            await conn.commit()

    def _connect(self) -> aiosqlite.Connection:
        return aiosqlite.connect(self.db_path)

    async def recover_interrupted_runs(self) -> int:
        """Reset any agents/tasks left mid-run after an abrupt server restart."""
        now = utcnow()
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            cur = await conn.execute(
                """
                UPDATE agents
                SET status = CASE WHEN enabled = 1 THEN 'idle' ELSE 'paused' END,
                    current_task_id = NULL,
                    current_project_id = NULL,
                    current_activity = CASE WHEN enabled = 1 THEN 'Waiting for tasks' ELSE 'Paused' END,
                    current_run_started_at = NULL,
                    last_heartbeat = ?,
                    updated_at = ?
                WHERE status = 'working'
                """,
                (now, now),
            )
            recovered = cur.rowcount or 0
            await conn.execute(
                """
                UPDATE agent_teams
                SET status = CASE WHEN enabled = 1 THEN 'idle' ELSE 'paused' END,
                    current_task_id = NULL,
                    current_project_id = NULL,
                    current_activity = CASE WHEN enabled = 1 THEN 'Waiting for tasks' ELSE 'Paused' END,
                    updated_at = ?
                WHERE status = 'working'
                """,
                (now,),
            )
            await conn.execute(
                """
                UPDATE tasks
                SET lane = 'todo',
                    assigned_agent_id = NULL,
                    assigned_team_id = NULL,
                    error_message = 'Interrupted by server restart; requeued automatically.',
                    updated_at = ?
                WHERE lane IN ('processing', 'testing')
                """,
                (now,),
            )
            await conn.commit()
            return recovered

    # ==================== PROJECTS ====================

    async def create_project(self, data: ProjectCreate, resolved_repo_path: str) -> dict[str, Any]:
        pid = str(uuid.uuid4())
        now = utcnow()
        ci_json = data.ci_config.model_dump_json()
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            await conn.execute(
                """
                INSERT INTO projects
                    (id, name, description, repo_url, repo_path, default_branch, test_command, active, ci_config, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    data.name.strip(),
                    data.description.strip(),
                    data.repo_url.strip(),
                    resolved_repo_path,
                    data.default_branch.strip() or "main",
                    data.test_command.strip(),
                    1 if data.active else 0,
                    ci_json,
                    now,
                    now,
                ),
            )
            await conn.commit()
        proj = await self.get_project(pid)
        assert proj is not None
        return proj

    async def list_projects(self) -> list[dict[str, Any]]:
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM projects ORDER BY active DESC, created_at DESC") as cur:
                rows = [dict(r) for r in await cur.fetchall()]
            counts_map = await self._task_counts_by_project(conn)
        for row in rows:
            row["active"] = bool(row.get("active", 1))
            row["ci_config"] = _parse_ci_config(row.get("ci_config"))
            row["task_counts"] = counts_map.get(row["id"], {})
        return rows

    async def get_project(self, project_id: str) -> Optional[dict[str, Any]]:
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)) as cur:
                row = await cur.fetchone()
            if not row:
                return None
            result = dict(row)
            counts_map = await self._task_counts_by_project(conn, project_id)
        result["active"] = bool(result.get("active", 1))
        result["ci_config"] = _parse_ci_config(result.get("ci_config"))
        result["task_counts"] = counts_map.get(project_id, {})
        return result

    async def update_project(self, project_id: str, data: ProjectUpdate) -> Optional[dict[str, Any]]:
        existing = await self.get_project(project_id)
        if not existing:
            return None
        updates: dict[str, Any] = {"updated_at": utcnow()}
        if data.name is not None:
            updates["name"] = data.name.strip()
        if data.description is not None:
            updates["description"] = data.description.strip()
        if data.repo_url is not None:
            updates["repo_url"] = data.repo_url.strip()
        if data.default_branch is not None:
            updates["default_branch"] = data.default_branch.strip() or "main"
        if data.test_command is not None:
            updates["test_command"] = data.test_command.strip()
        if data.active is not None:
            updates["active"] = 1 if data.active else 0
        if data.ci_config is not None:
            updates["ci_config"] = data.ci_config.model_dump_json()

        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [project_id]
        async with self._connect() as conn:
            await conn.execute(f"UPDATE projects SET {cols} WHERE id = ?", vals)
            await conn.commit()
        return await self.get_project(project_id)

    async def delete_project(self, project_id: str) -> bool:
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            cur = await conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            await conn.commit()
            return (cur.rowcount or 0) > 0

    async def _task_counts_by_project(
        self, conn: aiosqlite.Connection, project_id: Optional[str] = None
    ) -> dict[str, dict[str, int]]:
        query = "SELECT project_id, lane, COUNT(*) as cnt FROM tasks"
        params: list[Any] = []
        if project_id:
            query += " WHERE project_id = ?"
            params.append(project_id)
        query += " GROUP BY project_id, lane"
        counts: dict[str, dict[str, int]] = {}
        async with conn.execute(query, params) as cur:
            for row in await cur.fetchall():
                pid, lane, cnt = row[0], row[1], row[2]
                counts.setdefault(pid, {})[lane] = cnt
        return counts

    # ==================== AGENTS ====================

    async def create_agent(self, data: AgentCreate) -> dict[str, Any]:
        aid = str(uuid.uuid4())
        now = utcnow()
        default_url = PROVIDER_DEFAULTS[data.provider.value]["base_url"]
        base_url = data.base_url.strip() or default_url
        status = AgentStatus.IDLE.value if data.enabled else AgentStatus.PAUSED.value
        activity = "Waiting for tasks" if data.enabled else "Paused"

        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO agents (
                    id, name, role, provider, base_url, model_name, api_key, system_prompt,
                    temperature, max_steps, allow_shell, enabled, status, current_activity,
                    last_heartbeat, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    data.name.strip(),
                    data.role.strip() or "Software Engineer",
                    data.provider.value,
                    base_url,
                    data.model_name.strip(),
                    data.api_key.strip(),
                    data.system_prompt.strip(),
                    data.temperature,
                    data.max_steps,
                    1 if data.allow_shell else 0,
                    1 if data.enabled else 0,
                    status,
                    activity,
                    now,
                    now,
                    now,
                ),
            )
            await conn.commit()
        agent = await self.get_agent(aid)
        assert agent is not None
        return agent

    async def list_agents(self) -> list[dict[str, Any]]:
        query = """
        SELECT
            a.*,
            t.title AS current_task_title,
            t.lane AS current_task_lane,
            p.name AS current_project_name
        FROM agents a
        LEFT JOIN tasks t ON a.current_task_id = t.id
        LEFT JOIN projects p ON a.current_project_id = p.id
        ORDER BY a.created_at ASC
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query) as cur:
                rows = [self._hydrate_agent(dict(r)) for r in await cur.fetchall()]
        return rows

    async def get_agent(self, agent_id: str) -> Optional[dict[str, Any]]:
        query = """
        SELECT
            a.*,
            t.title AS current_task_title,
            t.lane AS current_task_lane,
            p.name AS current_project_name
        FROM agents a
        LEFT JOIN tasks t ON a.current_task_id = t.id
        LEFT JOIN projects p ON a.current_project_id = p.id
        WHERE a.id = ?
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, (agent_id,)) as cur:
                row = await cur.fetchone()
        return self._hydrate_agent(dict(row)) if row else None

    async def get_agent_raw(self, agent_id: str) -> Optional[dict[str, Any]]:
        """Includes api_key for internal LLM client construction."""
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)) as cur:
                row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["allow_shell"] = bool(d["allow_shell"])
        d["enabled"] = bool(d["enabled"])
        return d

    async def update_agent(self, agent_id: str, data: AgentUpdate) -> Optional[dict[str, Any]]:
        existing = await self.get_agent(agent_id)
        if not existing:
            return None
        updates: dict[str, Any] = {"updated_at": utcnow()}
        if data.name is not None:
            updates["name"] = data.name.strip()
        if data.role is not None:
            updates["role"] = data.role.strip()
        if data.provider is not None:
            updates["provider"] = data.provider.value
        if data.base_url is not None:
            updates["base_url"] = data.base_url.strip()
        if data.model_name is not None:
            updates["model_name"] = data.model_name.strip()
        if data.api_key is not None:
            updates["api_key"] = data.api_key.strip()
        if data.system_prompt is not None:
            updates["system_prompt"] = data.system_prompt.strip()
        if data.temperature is not None:
            updates["temperature"] = data.temperature
        if data.max_steps is not None:
            updates["max_steps"] = data.max_steps
        if data.allow_shell is not None:
            updates["allow_shell"] = 1 if data.allow_shell else 0
        if data.enabled is not None:
            updates["enabled"] = 1 if data.enabled else 0
            if existing["status"] != AgentStatus.WORKING.value:
                updates["status"] = AgentStatus.IDLE.value if data.enabled else AgentStatus.PAUSED.value
                updates["current_activity"] = "Waiting for tasks" if data.enabled else "Paused"

        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [agent_id]
        async with self._connect() as conn:
            await conn.execute(f"UPDATE agents SET {cols} WHERE id = ?", vals)
            await conn.commit()
        return await self.get_agent(agent_id)

    async def delete_agent(self, agent_id: str) -> bool:
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            cur = await conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
            await conn.commit()
            return (cur.rowcount or 0) > 0

    async def update_agent_activity(self, agent_id: str, activity: str) -> Optional[dict[str, Any]]:
        now = utcnow()
        async with self._connect() as conn:
            await conn.execute(
                """
                UPDATE agents
                SET current_activity = ?,
                    pulse_count = pulse_count + 1,
                    last_heartbeat = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (activity[:240], now, now, agent_id),
            )
            await conn.commit()
        return await self.get_agent(agent_id)

    async def record_agent_pulse(
        self,
        agent_id: str,
        activity: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Record a live work heartbeat/pulse (e.g. streamed tokens or tool progress)."""
        now = utcnow()
        async with self._connect() as conn:
            if activity is not None:
                await conn.execute(
                    """
                    UPDATE agents
                    SET current_activity = ?,
                        pulse_count = pulse_count + 1,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (activity[:240], now, now, agent_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE agents
                    SET pulse_count = pulse_count + 1,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, agent_id),
                )
            await conn.commit()
        return await self.get_agent(agent_id)

    async def release_agent(
        self,
        agent_id: str,
        *,
        succeeded: bool,
        error_message: str = "",
        count_outcome: bool = True,
    ) -> Optional[dict[str, Any]]:
        now = utcnow()
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT enabled FROM agents WHERE id = ?", (agent_id,)) as cur:
                row = await cur.fetchone()
            if not row:
                return None
            enabled = bool(row["enabled"])
            next_status = AgentStatus.IDLE.value if enabled else AgentStatus.PAUSED.value
            next_activity = "Waiting for tasks" if enabled else "Paused"
            if not count_outcome:
                await conn.execute(
                    """
                    UPDATE agents
                    SET status = ?,
                        current_task_id = NULL,
                        current_project_id = NULL,
                        current_activity = ?,
                        pulse_count = 0,
                        current_run_started_at = NULL,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_status, next_activity, now, now, agent_id),
                )
            elif succeeded:
                await conn.execute(
                    """
                    UPDATE agents
                    SET status = ?,
                        current_task_id = NULL,
                        current_project_id = NULL,
                        current_activity = ?,
                        last_error = '',
                        tasks_completed = tasks_completed + 1,
                        pulse_count = 0,
                        current_run_started_at = NULL,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_status, next_activity, now, now, agent_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE agents
                    SET status = ?,
                        current_task_id = NULL,
                        current_project_id = NULL,
                        current_activity = ?,
                        last_error = ?,
                        tasks_failed = tasks_failed + 1,
                        pulse_count = 0,
                        current_run_started_at = NULL,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_status, next_activity, error_message[:500], now, now, agent_id),
                )
            await conn.commit()
        return await self.get_agent(agent_id)

    @staticmethod
    def _hydrate_agent(row: dict[str, Any]) -> dict[str, Any]:
        row.pop("api_key", None)
        row["allow_shell"] = bool(row["allow_shell"])
        row["enabled"] = bool(row["enabled"])
        row["is_free"] = row["enabled"] and row["status"] == AgentStatus.IDLE.value
        row["pulse_count"] = int(row.get("pulse_count") or 0)
        idle_sec, pulse_state = compute_pulse_telemetry(row["status"], row.get("last_heartbeat"))
        row["idle_seconds"] = idle_sec
        row["pulse_state"] = pulse_state
        return row

    # ==================== TASKS ====================

    async def create_task(self, data: TaskCreate) -> dict[str, Any]:
        tid = str(uuid.uuid4())
        now = utcnow()
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            async with conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM tasks WHERE project_id = ? AND lane = ?",
                (data.project_id, data.lane.value),
            ) as cur:
                pos_row = await cur.fetchone()
                position = pos_row[0] if pos_row else 0

            await conn.execute(
                """
                INSERT INTO tasks (
                    id, project_id, title, description, lane, priority, preferred_team_id, position, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    data.project_id,
                    data.title.strip(),
                    data.description.strip(),
                    data.lane.value,
                    data.priority.value,
                    data.preferred_team_id or None,
                    position,
                    now,
                    now,
                ),
            )
            await conn.commit()
        await self.add_task_log(tid, None, "info", f"Task created in '{data.lane.value}' lane.")
        task = await self.get_task(tid)
        assert task is not None
        return task

    async def list_tasks(
        self,
        project_id: Optional[str] = None,
        lane: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("t.project_id = ?")
            params.append(project_id)
        if lane:
            clauses.append("t.lane = ?")
            params.append(lane)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
        SELECT
            t.*,
            p.name AS project_name,
            p.active AS project_active,
            a.name AS assigned_agent_name,
            a.current_activity AS assigned_agent_activity,
            a.last_heartbeat AS assigned_agent_heartbeat,
            a.pulse_count AS assigned_agent_pulse_count,
            a.status AS _assigned_agent_status,
            pt.name AS preferred_team_name,
            at.name AS assigned_team_name
        FROM tasks t
        JOIN projects p ON t.project_id = p.id
        LEFT JOIN agents a ON t.assigned_agent_id = a.id
        LEFT JOIN agent_teams pt ON t.preferred_team_id = pt.id
        LEFT JOIN agent_teams at ON t.assigned_team_id = at.id
        {where}
        ORDER BY {PRIORITY_ORDER_SQL.replace('priority', 't.priority')}, t.position ASC, t.created_at ASC
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, params) as cur:
                rows = [self._hydrate_task(dict(r)) for r in await cur.fetchall()]
        return rows

    async def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        query = """
        SELECT
            t.*,
            p.name AS project_name,
            p.active AS project_active,
            a.name AS assigned_agent_name,
            a.current_activity AS assigned_agent_activity,
            a.last_heartbeat AS assigned_agent_heartbeat,
            a.pulse_count AS assigned_agent_pulse_count,
            a.status AS _assigned_agent_status,
            pt.name AS preferred_team_name,
            at.name AS assigned_team_name
        FROM tasks t
        JOIN projects p ON t.project_id = p.id
        LEFT JOIN agents a ON t.assigned_agent_id = a.id
        LEFT JOIN agent_teams pt ON t.preferred_team_id = pt.id
        LEFT JOIN agent_teams at ON t.assigned_team_id = at.id
        WHERE t.id = ?
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, (task_id,)) as cur:
                row = await cur.fetchone()
        return self._hydrate_task(dict(row)) if row else None

    @staticmethod
    def _hydrate_task(row: dict[str, Any]) -> dict[str, Any]:
        agent_status = row.pop("_assigned_agent_status", None) or "idle"
        row["project_active"] = bool(row.get("project_active", 1))
        row["plan"] = _parse_plan(row.pop("plan_json", "[]"))
        row["assigned_agent_pulse_count"] = int(row.get("assigned_agent_pulse_count") or 0)
        if row.get("assigned_agent_id") and row["lane"] in (TaskLane.PROCESSING.value, TaskLane.TESTING.value):
            _, pulse_state = compute_pulse_telemetry(agent_status, row.get("assigned_agent_heartbeat"))
            row["assigned_agent_pulse_state"] = pulse_state
        else:
            row["assigned_agent_pulse_state"] = "idle"
        return row

    async def set_task_plan(
        self,
        task_id: str,
        plan: list[dict[str, Any]],
    ) -> Optional[dict[str, Any]]:
        """Persist a structured step-by-step subtask plan for a task."""
        normalized: list[dict[str, Any]] = []
        valid_statuses = {"pending", "in_progress", "completed", "failed"}
        for idx, item in enumerate(plan, start=1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or item.get("content") or "").strip()
            if not title:
                continue
            status = str(item.get("status") or "pending").strip().lower()
            if status == "done":
                status = "completed"
            elif status not in valid_statuses:
                status = "pending"
            normalized.append(
                {
                    "step": idx,
                    "title": title[:200],
                    "status": status,
                    "note": str(item.get("note") or "").strip()[:240],
                    "assignee": str(item.get("assignee") or "").strip()[:100],
                    "assignee_id": item.get("assignee_id") or None,
                }
            )
        now = utcnow()
        async with self._connect() as conn:
            await conn.execute(
                "UPDATE tasks SET plan_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(normalized), now, task_id),
            )
            await conn.commit()
        return await self.get_task(task_id)

    async def update_task(self, task_id: str, data: TaskUpdate) -> Optional[dict[str, Any]]:
        existing = await self.get_task(task_id)
        if not existing:
            return None
        updates: dict[str, Any] = {"updated_at": utcnow()}
        if data.title is not None:
            updates["title"] = data.title.strip()
        if data.description is not None:
            updates["description"] = data.description.strip()
        if data.priority is not None:
            updates["priority"] = data.priority.value
        if data.position is not None:
            updates["position"] = data.position
        if data.preferred_team_id is not None:
            updates["preferred_team_id"] = data.preferred_team_id or None
        if data.lane is not None:
            updates["lane"] = data.lane.value
            if data.lane == TaskLane.TODO:
                updates["assigned_agent_id"] = None
                updates["assigned_team_id"] = None
                updates["error_message"] = ""
            elif data.lane == TaskLane.DONE and not existing.get("completed_at"):
                updates["completed_at"] = utcnow()

        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [task_id]
        async with self._connect() as conn:
            await conn.execute(f"UPDATE tasks SET {cols} WHERE id = ?", vals)
            await conn.commit()
        if data.lane is not None and data.lane.value != existing["lane"]:
            await self.add_task_log(
                task_id,
                None,
                "lane",
                f"Moved manually from '{existing['lane']}' to '{data.lane.value}'.",
            )
        return await self.get_task(task_id)

    async def transition_task(
        self,
        task_id: str,
        lane: TaskLane,
        *,
        agent_id: Optional[str] = None,
        note: str = "",
        branch_name: Optional[str] = None,
        result_summary: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        now = utcnow()
        updates: dict[str, Any] = {"lane": lane.value, "updated_at": now}
        if branch_name is not None:
            updates["branch_name"] = branch_name
        if result_summary is not None:
            updates["result_summary"] = result_summary
        if error_message is not None:
            updates["error_message"] = error_message
        if lane == TaskLane.PROCESSING:
            updates["started_at"] = now
        elif lane in (TaskLane.DONE, TaskLane.FAILED):
            updates["completed_at"] = now

        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [task_id]
        async with self._connect() as conn:
            await conn.execute(f"UPDATE tasks SET {cols} WHERE id = ?", vals)
            await conn.commit()

        log_msg = f"Transitioned task to '{lane.value}'"
        if note:
            log_msg += f": {note}"
        level = "success" if lane == TaskLane.DONE else ("error" if lane == TaskLane.FAILED else "lane")
        await self.add_task_log(task_id, agent_id, level, log_msg)
        return await self.get_task(task_id)

    async def delete_task(self, task_id: str) -> bool:
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            cur = await conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            await conn.commit()
            return (cur.rowcount or 0) > 0

    # ==================== ATOMIC ORCHESTRATION CLAIM ====================

    async def claim_next_assignment(self) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
        """Atomically pair one free enabled agent with the highest-priority unassigned 'todo' task."""
        now = utcnow()
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    """
                    SELECT id FROM agents
                    WHERE enabled = 1 AND status = 'idle'
                    ORDER BY total_runs ASC, updated_at ASC
                    LIMIT 1
                    """
                ) as cur:
                    agent_row = await cur.fetchone()
                if not agent_row:
                    await conn.rollback()
                    return None
                agent_id = agent_row["id"]

                async with conn.execute(
                    f"""
                    SELECT t.id, t.project_id, t.title
                    FROM tasks t
                    JOIN projects p ON t.project_id = p.id
                    WHERE t.lane = 'todo'
                      AND t.assigned_agent_id IS NULL
                      AND t.assigned_team_id IS NULL
                      AND t.preferred_team_id IS NULL
                      AND p.active = 1
                    ORDER BY {PRIORITY_ORDER_SQL.replace('priority', 't.priority')}, t.position ASC, t.created_at ASC
                    LIMIT 1
                    """
                ) as cur:
                    task_row = await cur.fetchone()
                if not task_row:
                    await conn.rollback()
                    return None
                task_id = task_row["id"]
                project_id = task_row["project_id"]
                task_title = task_row["title"]

                await conn.execute(
                    """
                    UPDATE agents
                    SET status = 'working',
                        current_task_id = ?,
                        current_project_id = ?,
                        current_activity = ?,
                        last_error = '',
                        total_runs = total_runs + 1,
                        pulse_count = 1,
                        current_run_started_at = ?,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        task_id,
                        project_id,
                        f"Claimed task: {task_title[:120]}",
                        now,
                        now,
                        now,
                        agent_id,
                    ),
                )
                await conn.execute(
                    """
                    UPDATE tasks
                    SET assigned_agent_id = ?,
                        lane = 'processing',
                        error_message = '',
                        started_at = ?,
                        completed_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (agent_id, now, now, task_id),
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

        agent = await self.get_agent(agent_id)
        task = await self.get_task(task_id)
        assert agent is not None and task is not None
        await self.add_task_log(
            task_id,
            agent_id,
            "lane",
            f"Agent '{agent['name']}' claimed task and moved it to 'processing'.",
        )
        return agent, task

    async def prepare_resume_assignment(
        self,
        agent_id: str,
        task_id: str,
        *,
        mode: str = "resume",
    ) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
        """Re-bind a specific agent and task for an immediate resume or fresh restart."""
        now = utcnow()
        task = await self.get_task(task_id)
        agent = await self.get_agent(agent_id)
        if not task or not agent:
            return None

        activity = (
            f"Resuming task: {task['title'][:110]}"
            if mode == "resume"
            else f"Restarting task from scratch: {task['title'][:100]}"
        )
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            await conn.execute(
                """
                UPDATE agents
                SET status = 'working',
                    enabled = 1,
                    current_task_id = ?,
                    current_project_id = ?,
                    current_activity = ?,
                    last_error = '',
                    total_runs = total_runs + 1,
                    pulse_count = 1,
                    current_run_started_at = ?,
                    last_heartbeat = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (task_id, task["project_id"], activity, now, now, now, agent_id),
            )
            if mode == "restart":
                await conn.execute(
                    """
                    UPDATE tasks
                    SET assigned_agent_id = ?,
                        lane = 'processing',
                        plan_json = '[]',
                        error_message = '',
                        started_at = ?,
                        completed_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (agent_id, now, now, task_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE tasks
                    SET assigned_agent_id = ?,
                        lane = 'processing',
                        error_message = '',
                        started_at = ?,
                        completed_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (agent_id, now, now, task_id),
                )
            await conn.commit()

        refreshed_agent = await self.get_agent(agent_id)
        refreshed_task = await self.get_task(task_id)
        assert refreshed_agent is not None and refreshed_task is not None
        return refreshed_agent, refreshed_task

    # ==================== AGENT TEAMS ====================

    async def create_team(self, data: TeamCreate) -> dict[str, Any]:
        tid = str(uuid.uuid4())
        now = utcnow()
        status = TeamStatus.IDLE.value if data.enabled else TeamStatus.PAUSED.value
        activity = "Waiting for tasks" if data.enabled else "Paused"

        member_ids = [m.agent_id for m in data.members]
        lead_id = data.lead_agent_id if data.lead_agent_id in member_ids else (member_ids[0] if member_ids else None)

        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            await conn.execute(
                """
                INSERT INTO agent_teams (
                    id, name, description, coordination_mode, lead_agent_id,
                    max_parallel, shared_instructions, enabled, status,
                    current_activity, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    data.name.strip(),
                    data.description.strip(),
                    data.coordination_mode.value,
                    lead_id,
                    data.max_parallel,
                    data.shared_instructions.strip(),
                    1 if data.enabled else 0,
                    status,
                    activity,
                    now,
                    now,
                ),
            )
            for idx, m in enumerate(data.members):
                await conn.execute(
                    """
                    INSERT OR REPLACE INTO team_members (team_id, agent_id, team_role, position)
                    VALUES (?, ?, ?, ?)
                    """,
                    (tid, m.agent_id, m.team_role.strip(), m.position if m.position else idx),
                )
            await conn.commit()
        team = await self.get_team(tid)
        assert team is not None
        return team

    async def _fetch_team_members(
        self, conn: aiosqlite.Connection, team_id: str, lead_agent_id: Optional[str]
    ) -> list[dict[str, Any]]:
        query = """
        SELECT
            tm.agent_id,
            tm.team_role,
            tm.position,
            a.name AS agent_name,
            a.role AS agent_role,
            a.provider,
            a.model_name,
            a.status,
            a.enabled,
            a.current_activity
        FROM team_members tm
        JOIN agents a ON tm.agent_id = a.id
        WHERE tm.team_id = ?
        ORDER BY tm.position ASC, a.name ASC
        """
        async with conn.execute(query, (team_id,)) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        members: list[dict[str, Any]] = []
        for r in rows:
            enabled = bool(r["enabled"])
            r["enabled"] = enabled
            r["is_free"] = enabled and r["status"] == AgentStatus.IDLE.value
            r["team_role"] = r["team_role"] or r["agent_role"]
            r["is_lead"] = bool(lead_agent_id and r["agent_id"] == lead_agent_id)
            members.append(r)
        return members

    async def _hydrate_team(self, conn: aiosqlite.Connection, row: dict[str, Any]) -> dict[str, Any]:
        row["enabled"] = bool(row["enabled"])
        members = await self._fetch_team_members(conn, row["id"], row.get("lead_agent_id"))
        row["members"] = members
        free_members = [m for m in members if m["is_free"]]
        working_members = [m for m in members if m["status"] == AgentStatus.WORKING.value]
        row["free_member_count"] = len(free_members)
        row["working_member_count"] = len(working_members)
        row["is_ready"] = (
            row["enabled"]
            and row["status"] == TeamStatus.IDLE.value
            and len(free_members) > 0
        )
        lead = next((m for m in members if m["is_lead"]), members[0] if members else None)
        row["lead_agent_name"] = lead["agent_name"] if lead else None
        return row

    async def list_teams(self) -> list[dict[str, Any]]:
        query = """
        SELECT
            tm.*,
            t.title AS current_task_title,
            t.lane AS current_task_lane,
            p.name AS current_project_name
        FROM agent_teams tm
        LEFT JOIN tasks t ON tm.current_task_id = t.id
        LEFT JOIN projects p ON tm.current_project_id = p.id
        ORDER BY tm.created_at ASC
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
            return [await self._hydrate_team(conn, r) for r in rows]

    async def get_team(self, team_id: str) -> Optional[dict[str, Any]]:
        query = """
        SELECT
            tm.*,
            t.title AS current_task_title,
            t.lane AS current_task_lane,
            p.name AS current_project_name
        FROM agent_teams tm
        LEFT JOIN tasks t ON tm.current_task_id = t.id
        LEFT JOIN projects p ON tm.current_project_id = p.id
        WHERE tm.id = ?
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, (team_id,)) as cur:
                row = await cur.fetchone()
            if not row:
                return None
            return await self._hydrate_team(conn, dict(row))

    async def update_team(self, team_id: str, data: TeamUpdate) -> Optional[dict[str, Any]]:
        existing = await self.get_team(team_id)
        if not existing:
            return None

        updates: dict[str, Any] = {"updated_at": utcnow()}
        if data.name is not None:
            updates["name"] = data.name.strip()
        if data.description is not None:
            updates["description"] = data.description.strip()
        if data.coordination_mode is not None:
            updates["coordination_mode"] = data.coordination_mode.value
        if data.max_parallel is not None:
            updates["max_parallel"] = data.max_parallel
        if data.shared_instructions is not None:
            updates["shared_instructions"] = data.shared_instructions.strip()
        if data.enabled is not None:
            updates["enabled"] = 1 if data.enabled else 0
            if existing["status"] != TeamStatus.WORKING.value:
                updates["status"] = TeamStatus.IDLE.value if data.enabled else TeamStatus.PAUSED.value
                updates["current_activity"] = "Waiting for tasks" if data.enabled else "Paused"

        if data.members is not None:
            member_ids = [m.agent_id for m in data.members]
            desired_lead = data.lead_agent_id if data.lead_agent_id is not None else existing.get("lead_agent_id")
            updates["lead_agent_id"] = desired_lead if desired_lead in member_ids else (member_ids[0] if member_ids else None)
        elif data.lead_agent_id is not None:
            updates["lead_agent_id"] = data.lead_agent_id or None

        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [team_id]
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            await conn.execute(f"UPDATE agent_teams SET {cols} WHERE id = ?", vals)
            if data.members is not None:
                await conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
                for idx, m in enumerate(data.members):
                    await conn.execute(
                        """
                        INSERT OR REPLACE INTO team_members (team_id, agent_id, team_role, position)
                        VALUES (?, ?, ?, ?)
                        """,
                        (team_id, m.agent_id, m.team_role.strip(), m.position if m.position else idx),
                    )
            await conn.commit()
        return await self.get_team(team_id)

    async def delete_team(self, team_id: str) -> bool:
        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            cur = await conn.execute("DELETE FROM agent_teams WHERE id = ?", (team_id,))
            await conn.commit()
            return (cur.rowcount or 0) > 0

    async def update_team_activity(self, team_id: str, activity: str) -> Optional[dict[str, Any]]:
        now = utcnow()
        async with self._connect() as conn:
            await conn.execute(
                "UPDATE agent_teams SET current_activity = ?, updated_at = ? WHERE id = ?",
                (activity[:240], now, team_id),
            )
            await conn.commit()
        return await self.get_team(team_id)

    async def release_team(
        self,
        team_id: str,
        member_agent_ids: list[str],
        *,
        succeeded: bool,
        error_message: str = "",
        count_outcome: bool = True,
    ) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
        """Release a team and all participating member agents back to idle/paused."""
        now = utcnow()
        released_agents: list[dict[str, Any]] = []
        for aid in member_agent_ids:
            ag = await self.release_agent(
                aid,
                succeeded=succeeded,
                error_message=error_message,
                count_outcome=count_outcome,
            )
            if ag:
                released_agents.append(ag)

        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT enabled FROM agent_teams WHERE id = ?", (team_id,)) as cur:
                row = await cur.fetchone()
            if row:
                enabled = bool(row["enabled"])
                next_status = TeamStatus.IDLE.value if enabled else TeamStatus.PAUSED.value
                next_activity = "Waiting for tasks" if enabled else "Paused"
                if not count_outcome:
                    await conn.execute(
                        """
                        UPDATE agent_teams
                        SET status = ?, current_task_id = NULL, current_project_id = NULL,
                            current_activity = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (next_status, next_activity, now, team_id),
                    )
                elif succeeded:
                    await conn.execute(
                        """
                        UPDATE agent_teams
                        SET status = ?, current_task_id = NULL, current_project_id = NULL,
                            current_activity = ?, tasks_completed = tasks_completed + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (next_status, next_activity, now, team_id),
                    )
                else:
                    await conn.execute(
                        """
                        UPDATE agent_teams
                        SET status = ?, current_task_id = NULL, current_project_id = NULL,
                            current_activity = ?, tasks_failed = tasks_failed + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (next_status, next_activity, now, team_id),
                    )
                await conn.commit()
        return await self.get_team(team_id), released_agents

    async def claim_next_team_assignment(
        self,
    ) -> Optional[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]]:
        """Atomically pair an enabled idle Team (and its free members) with an unassigned 'todo' task."""
        now = utcnow()
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("BEGIN IMMEDIATE")
            try:
                async with conn.execute(
                    """
                    SELECT id, name, lead_agent_id, max_parallel
                    FROM agent_teams
                    WHERE enabled = 1 AND status = 'idle'
                    ORDER BY total_runs ASC, updated_at ASC
                    """
                ) as cur:
                    candidate_teams = [dict(r) for r in await cur.fetchall()]
                if not candidate_teams:
                    await conn.rollback()
                    return None

                chosen_team: Optional[dict[str, Any]] = None
                chosen_task: Optional[dict[str, Any]] = None
                chosen_member_ids: list[str] = []

                for team_row in candidate_teams:
                    tid = team_row["id"]
                    async with conn.execute(
                        """
                        SELECT tm.agent_id, a.status, a.enabled
                        FROM team_members tm
                        JOIN agents a ON tm.agent_id = a.id
                        WHERE tm.team_id = ?
                        ORDER BY tm.position ASC
                        """,
                        (tid,),
                    ) as mcur:
                        m_rows = [dict(r) for r in await mcur.fetchall()]
                    free_ids = [
                        r["agent_id"]
                        for r in m_rows
                        if r["enabled"] == 1 and r["status"] == AgentStatus.IDLE.value
                    ]
                    if not free_ids:
                        continue

                    # Prefer tasks explicitly targeting this team, then general unassigned tasks
                    async with conn.execute(
                        f"""
                        SELECT t.id, t.project_id, t.title, t.preferred_team_id
                        FROM tasks t
                        JOIN projects p ON t.project_id = p.id
                        WHERE t.lane = 'todo'
                          AND t.assigned_agent_id IS NULL
                          AND t.assigned_team_id IS NULL
                          AND p.active = 1
                          AND (t.preferred_team_id = ? OR t.preferred_team_id IS NULL)
                        ORDER BY
                            CASE WHEN t.preferred_team_id = ? THEN 0 ELSE 1 END,
                            {PRIORITY_ORDER_SQL.replace('priority', 't.priority')},
                            t.position ASC,
                            t.created_at ASC
                        LIMIT 1
                        """,
                        (tid, tid),
                    ) as tcur:
                        task_row = await tcur.fetchone()
                    if not task_row:
                        continue

                    chosen_team = team_row
                    chosen_task = dict(task_row)
                    chosen_member_ids = free_ids
                    break

                if not chosen_team or not chosen_task or not chosen_member_ids:
                    await conn.rollback()
                    return None

                team_id = chosen_team["id"]
                task_id = chosen_task["id"]
                project_id = chosen_task["project_id"]
                task_title = chosen_task["title"]
                lead_id = (
                    chosen_team["lead_agent_id"]
                    if chosen_team["lead_agent_id"] in chosen_member_ids
                    else chosen_member_ids[0]
                )

                await conn.execute(
                    """
                    UPDATE agent_teams
                    SET status = 'working',
                        current_task_id = ?,
                        current_project_id = ?,
                        current_activity = ?,
                        total_runs = total_runs + 1,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        task_id,
                        project_id,
                        f"Team claimed task ({len(chosen_member_ids)} member(s)): {task_title[:100]}",
                        now,
                        team_id,
                    ),
                )
                for aid in chosen_member_ids:
                    role_activity = (
                        f"[Team: {chosen_team['name']}] Leading & planning: {task_title[:90]}"
                        if aid == lead_id
                        else f"[Team: {chosen_team['name']}] Joined team for: {task_title[:90]}"
                    )
                    await conn.execute(
                        """
                        UPDATE agents
                        SET status = 'working',
                            current_task_id = ?,
                            current_project_id = ?,
                            current_activity = ?,
                            last_error = '',
                            total_runs = total_runs + 1,
                            pulse_count = 1,
                            current_run_started_at = ?,
                            last_heartbeat = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (task_id, project_id, role_activity, now, now, now, aid),
                    )
                await conn.execute(
                    """
                    UPDATE tasks
                    SET assigned_agent_id = ?,
                        assigned_team_id = ?,
                        lane = 'processing',
                        error_message = '',
                        started_at = ?,
                        completed_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (lead_id, team_id, now, now, task_id),
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

        team = await self.get_team(team_id)
        task = await self.get_task(task_id)
        members = [ag for aid in chosen_member_ids if (ag := await self.get_agent(aid)) is not None]
        assert team is not None and task is not None
        member_names = ", ".join(m["name"] for m in members)
        await self.add_task_log(
            task_id,
            lead_id,
            "lane",
            f"Agent Team '{team['name']}' ({member_names}) claimed task and moved it to 'processing'.",
        )
        return team, task, members

    async def prepare_team_resume_assignment(
        self,
        team_id: str,
        task_id: str,
        *,
        mode: str = "resume",
    ) -> Optional[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]]:
        """Re-bind a team and its available members for immediate resume or fresh restart."""
        now = utcnow()
        team = await self.get_team(team_id)
        task = await self.get_task(task_id)
        if not team or not task:
            return None

        eligible_ids = [
            m["agent_id"]
            for m in team["members"]
            if m["enabled"] and (m["is_free"] or m["agent_id"] == task.get("assigned_agent_id") or m["status"] == AgentStatus.WORKING.value)
        ]
        if not eligible_ids:
            return None
        lead_id = team["lead_agent_id"] if team.get("lead_agent_id") in eligible_ids else eligible_ids[0]
        verb = "Resuming" if mode == "resume" else "Restarting"

        async with self._connect() as conn:
            await conn.execute("PRAGMA foreign_keys = ON")
            await conn.execute(
                """
                UPDATE agent_teams
                SET status = 'working',
                    enabled = 1,
                    current_task_id = ?,
                    current_project_id = ?,
                    current_activity = ?,
                    total_runs = total_runs + 1,
                    updated_at = ?
                WHERE id = ?
                """,
                (task_id, task["project_id"], f"{verb} team task: {task['title'][:100]}", now, team_id),
            )
            for aid in eligible_ids:
                await conn.execute(
                    """
                    UPDATE agents
                    SET status = 'working',
                        enabled = 1,
                        current_task_id = ?,
                        current_project_id = ?,
                        current_activity = ?,
                        last_error = '',
                        total_runs = total_runs + 1,
                        pulse_count = 1,
                        current_run_started_at = ?,
                        last_heartbeat = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        task_id,
                        task["project_id"],
                        f"[Team: {team['name']}] {verb}: {task['title'][:90]}",
                        now,
                        now,
                        now,
                        aid,
                    ),
                )
            if mode == "restart":
                await conn.execute(
                    """
                    UPDATE tasks
                    SET assigned_agent_id = ?,
                        assigned_team_id = ?,
                        lane = 'processing',
                        plan_json = '[]',
                        error_message = '',
                        started_at = ?,
                        completed_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (lead_id, team_id, now, now, task_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE tasks
                    SET assigned_agent_id = ?,
                        assigned_team_id = ?,
                        lane = 'processing',
                        error_message = '',
                        started_at = ?,
                        completed_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (lead_id, team_id, now, now, task_id),
                )
            await conn.commit()

        refreshed_team = await self.get_team(team_id)
        refreshed_task = await self.get_task(task_id)
        members = [ag for aid in eligible_ids if (ag := await self.get_agent(aid)) is not None]
        assert refreshed_team is not None and refreshed_task is not None
        return refreshed_team, refreshed_task, members

    # ==================== TEAM COLLABORATION MESSAGES ====================

    async def add_team_message(
        self,
        task_id: str,
        team_id: str,
        from_agent_id: Optional[str],
        content: str,
        *,
        to_agent_id: Optional[str] = None,
        message_type: str = "update",
    ) -> dict[str, Any]:
        now = utcnow()
        async with self._connect() as conn:
            cur = await conn.execute(
                """
                INSERT INTO team_messages
                    (task_id, team_id, from_agent_id, to_agent_id, message_type, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, team_id, from_agent_id, to_agent_id, message_type, content[:2500], now),
            )
            msg_id = cur.lastrowid
            await conn.commit()
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT
                    m.*,
                    COALESCE(fa.name, 'Team') AS from_agent_name,
                    ta.name AS to_agent_name
                FROM team_messages m
                LEFT JOIN agents fa ON m.from_agent_id = fa.id
                LEFT JOIN agents ta ON m.to_agent_id = ta.id
                WHERE m.id = ?
                """,
                (msg_id,),
            ) as fcur:
                row = await fcur.fetchone()
        return dict(row) if row else {
            "id": msg_id,
            "task_id": task_id,
            "team_id": team_id,
            "from_agent_id": from_agent_id,
            "from_agent_name": "Team",
            "to_agent_id": to_agent_id,
            "to_agent_name": None,
            "message_type": message_type,
            "content": content[:2500],
            "created_at": now,
        }

    async def list_team_messages(self, task_id: str, limit: int = 200) -> list[dict[str, Any]]:
        query = """
        SELECT
            m.*,
            COALESCE(fa.name, 'Team') AS from_agent_name,
            ta.name AS to_agent_name
        FROM team_messages m
        LEFT JOIN agents fa ON m.from_agent_id = fa.id
        LEFT JOIN agents ta ON m.to_agent_id = ta.id
        WHERE m.task_id = ?
        ORDER BY m.id ASC
        LIMIT ?
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, (task_id, limit)) as cur:
                return [dict(r) for r in await cur.fetchall()]

    # ==================== TASK LOGS ====================

    async def add_task_log(
        self,
        task_id: str,
        agent_id: Optional[str],
        level: str,
        message: str,
    ) -> dict[str, Any]:
        now = utcnow()
        async with self._connect() as conn:
            cur = await conn.execute(
                """
                INSERT INTO task_logs (task_id, agent_id, level, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (task_id, agent_id, level, message, now),
            )
            log_id = cur.lastrowid
            await conn.commit()
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT l.*, a.name AS agent_name
                FROM task_logs l
                LEFT JOIN agents a ON l.agent_id = a.id
                WHERE l.id = ?
                """,
                (log_id,),
            ) as fetch_cur:
                row = await fetch_cur.fetchone()
        return dict(row) if row else {
            "id": log_id,
            "task_id": task_id,
            "agent_id": agent_id,
            "agent_name": None,
            "level": level,
            "message": message,
            "created_at": now,
        }

    async def list_task_logs(self, task_id: str, limit: int = 200) -> list[dict[str, Any]]:
        query = """
        SELECT l.*, a.name AS agent_name
        FROM task_logs l
        LEFT JOIN agents a ON l.agent_id = a.id
        WHERE l.task_id = ?
        ORDER BY l.id ASC
        LIMIT ?
        """
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, (task_id, limit)) as cur:
                return [dict(r) for r in await cur.fetchall()]


def _parse_ci_config(raw: Any) -> CIConfig:
    if isinstance(raw, CIConfig):
        return raw
    if isinstance(raw, dict):
        return CIConfig(**raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return CIConfig(**json.loads(raw))
        except Exception:
            pass
    return CIConfig()


def _parse_plan(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass
    return []


db = Database()
