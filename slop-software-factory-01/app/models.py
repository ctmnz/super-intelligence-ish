"""Pydantic schemas and domain enums."""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class TaskLane(str, Enum):
    BACKLOG = "backlog"
    TODO = "todo"
    PROCESSING = "processing"
    TESTING = "testing"
    DONE = "done"
    FAILED = "failed"


class TaskPriority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AgentProvider(str, Enum):
    OLLAMA = "ollama"
    LLAMA_CPP = "llama.cpp"
    VLLM = "vllm"
    MLX_LM = "mlx-lm"


class AgentStatus(str, Enum):
    IDLE = "idle"
    WORKING = "working"
    PAUSED = "paused"
    ERROR = "error"


# ---------- Projects ----------

class CIConfig(BaseModel):
    auto_commit: bool = False
    create_task_branch: bool = True
    webhook_url: str = ""
    ci_provider: str = "none"  # placeholder for github_actions, gitlab_ci, etc.


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    repo_url: str = ""
    repo_path: str = ""
    default_branch: str = "main"
    test_command: str = ""
    active: bool = True
    ci_config: CIConfig = Field(default_factory=CIConfig)


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    description: Optional[str] = None
    repo_url: Optional[str] = None
    default_branch: Optional[str] = None
    test_command: Optional[str] = None
    active: Optional[bool] = None
    ci_config: Optional[CIConfig] = None


class GitStatusInfo(BaseModel):
    exists: bool = False
    is_git_repo: bool = False
    current_branch: str = ""
    head_commit: str = ""
    head_message: str = ""
    dirty_files: list[str] = Field(default_factory=list)
    remote_url: str = ""


class ProjectOut(BaseModel):
    id: str
    name: str
    description: str
    repo_url: str
    repo_path: str
    default_branch: str
    test_command: str
    active: bool = True
    ci_config: CIConfig
    git_status: Optional[GitStatusInfo] = None
    task_counts: dict[str, int] = Field(default_factory=dict)
    created_at: str
    updated_at: str


# ---------- Tasks ----------

class SubtaskStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class TeamCoordinationMode(str, Enum):
    PARALLEL_SWARM = "parallel_swarm"
    LEAD_DELEGATE = "lead_delegate"
    PIPELINE = "pipeline"


class TeamStatus(str, Enum):
    IDLE = "idle"
    WORKING = "working"
    PAUSED = "paused"


class TaskSubtask(BaseModel):
    step: int
    title: str
    status: SubtaskStatus = SubtaskStatus.PENDING
    note: str = ""
    assignee: str = ""
    assignee_id: Optional[str] = None

class TaskCreate(BaseModel):
    project_id: str
    title: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    lane: TaskLane = TaskLane.TODO
    priority: TaskPriority = TaskPriority.MEDIUM
    preferred_team_id: Optional[str] = None


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    lane: Optional[TaskLane] = None
    priority: Optional[TaskPriority] = None
    position: Optional[int] = None
    preferred_team_id: Optional[str] = None


class TaskLogOut(BaseModel):
    id: int
    task_id: str
    agent_id: Optional[str] = None
    agent_name: Optional[str] = None
    level: str
    message: str
    created_at: str


class TaskOut(BaseModel):
    id: str
    project_id: str
    project_name: str = ""
    project_active: bool = True
    title: str
    description: str
    lane: TaskLane
    priority: TaskPriority
    assigned_agent_id: Optional[str] = None
    assigned_agent_name: Optional[str] = None
    assigned_agent_activity: Optional[str] = None
    assigned_agent_heartbeat: Optional[str] = None
    assigned_agent_pulse_count: int = 0
    assigned_agent_pulse_state: str = "idle"
    preferred_team_id: Optional[str] = None
    preferred_team_name: Optional[str] = None
    assigned_team_id: Optional[str] = None
    assigned_team_name: Optional[str] = None
    plan: list[TaskSubtask] = Field(default_factory=list)
    branch_name: str = ""
    result_summary: str = ""
    error_message: str = ""
    position: int = 0
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    created_at: str
    updated_at: str


# ---------- Agents ----------

class AgentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    role: str = Field(default="Software Engineer", max_length=100)
    provider: AgentProvider = AgentProvider.OLLAMA
    base_url: str = ""
    model_name: str = Field(..., min_length=1, max_length=200)
    api_key: str = ""
    system_prompt: str = ""
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_steps: int = Field(default=60, ge=1, le=300)
    allow_shell: bool = True
    enabled: bool = True


class AgentUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    role: Optional[str] = Field(None, max_length=100)
    provider: Optional[AgentProvider] = None
    base_url: Optional[str] = None
    model_name: Optional[str] = Field(None, min_length=1, max_length=200)
    api_key: Optional[str] = None
    system_prompt: Optional[str] = None
    temperature: Optional[float] = Field(None, ge=0.0, le=2.0)
    max_steps: Optional[int] = Field(None, ge=1, le=300)
    allow_shell: Optional[bool] = None
    enabled: Optional[bool] = None


class AgentOut(BaseModel):
    id: str
    name: str
    role: str
    provider: AgentProvider
    base_url: str
    model_name: str
    system_prompt: str
    temperature: float
    max_steps: int
    allow_shell: bool
    enabled: bool
    status: AgentStatus
    is_free: bool
    current_task_id: Optional[str] = None
    current_task_title: Optional[str] = None
    current_task_lane: Optional[str] = None
    current_project_id: Optional[str] = None
    current_project_name: Optional[str] = None
    current_activity: str
    last_error: str
    tasks_completed: int
    tasks_failed: int
    total_runs: int
    pulse_count: int = 0
    idle_seconds: int = 0
    pulse_state: str = "idle"
    current_run_started_at: Optional[str] = None
    last_heartbeat: str
    created_at: str
    updated_at: str


# ---------- Agent Teams ----------

class TeamMemberIn(BaseModel):
    agent_id: str
    team_role: str = ""
    position: int = 0


class TeamMemberOut(BaseModel):
    agent_id: str
    agent_name: str
    agent_role: str
    team_role: str
    provider: str
    model_name: str
    status: str
    is_free: bool
    enabled: bool
    current_activity: str = ""
    is_lead: bool = False
    position: int = 0


class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    coordination_mode: TeamCoordinationMode = TeamCoordinationMode.PARALLEL_SWARM
    lead_agent_id: Optional[str] = None
    max_parallel: int = Field(default=3, ge=1, le=10)
    shared_instructions: str = ""
    enabled: bool = True
    members: list[TeamMemberIn] = Field(default_factory=list)


class TeamUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    description: Optional[str] = None
    coordination_mode: Optional[TeamCoordinationMode] = None
    lead_agent_id: Optional[str] = None
    max_parallel: Optional[int] = Field(None, ge=1, le=10)
    shared_instructions: Optional[str] = None
    enabled: Optional[bool] = None
    members: Optional[list[TeamMemberIn]] = None


class TeamOut(BaseModel):
    id: str
    name: str
    description: str
    coordination_mode: TeamCoordinationMode
    lead_agent_id: Optional[str] = None
    lead_agent_name: Optional[str] = None
    max_parallel: int
    shared_instructions: str
    enabled: bool
    status: TeamStatus
    is_ready: bool = False
    free_member_count: int = 0
    working_member_count: int = 0
    current_task_id: Optional[str] = None
    current_task_title: Optional[str] = None
    current_task_lane: Optional[str] = None
    current_project_id: Optional[str] = None
    current_project_name: Optional[str] = None
    current_activity: str = "Waiting for tasks"
    tasks_completed: int = 0
    tasks_failed: int = 0
    total_runs: int = 0
    members: list[TeamMemberOut] = Field(default_factory=list)
    created_at: str
    updated_at: str


class TeamMessageOut(BaseModel):
    id: int
    task_id: str
    team_id: str
    from_agent_id: Optional[str] = None
    from_agent_name: str = "Team"
    to_agent_id: Optional[str] = None
    to_agent_name: Optional[str] = None
    message_type: str = "update"
    content: str
    created_at: str


class ProviderProbeRequest(BaseModel):
    provider: AgentProvider
    base_url: str = ""
    api_key: str = ""


class ProviderProbeResponse(BaseModel):
    reachable: bool
    provider: AgentProvider
    base_url: str
    models: list[str] = Field(default_factory=list)
    latency_ms: Optional[float] = None
    detail: str = ""


class OrchestratorStatus(BaseModel):
    running: bool
    paused: bool
    active_runs: int
    poll_interval: float
    free_agents: int
    busy_agents: int
    queued_tasks: int
    metadata: dict[str, Any] = Field(default_factory=dict)
