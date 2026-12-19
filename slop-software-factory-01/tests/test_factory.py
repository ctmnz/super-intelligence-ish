"""End-to-end and unit tests for the Software Factory Kanban & Multi-Agent Orchestrator."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator, Optional

import httpx
import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from app.database import Database
from app.events import EventBus
from app.main import create_app
from app.models import AgentProvider, TaskLane
from app.services.inference import build_chat_model


class ScriptedToolCallingModel(BaseChatModel):
    """Deterministic tool-calling ChatModel for testing the real Deep Agent + LangGraph loop."""

    scripted_responses: list[AIMessage]
    call_index: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedToolCallingModel":
        # Return self so Deep Agents can invoke tool calls cleanly
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        idx = min(self.call_index, len(self.scripted_responses) - 1)
        self.call_index += 1
        msg = self.scripted_responses[idx]
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_build_chat_model_local_providers() -> None:
    ollama_llm = build_chat_model(AgentProvider.OLLAMA, "http://localhost:11434", "qwen3:8b")
    assert isinstance(ollama_llm, ChatOllama)

    llama_llm = build_chat_model(AgentProvider.LLAMA_CPP, "http://localhost:8080", "local-gguf")
    assert isinstance(llama_llm, ChatOpenAI)
    assert str(llama_llm.openai_api_base).rstrip("/") == "http://localhost:8080/v1"

    vllm_llm = build_chat_model(AgentProvider.VLLM, "http://localhost:8000/v1", "Qwen/Qwen2.5-Coder-7B-Instruct")
    assert isinstance(vllm_llm, ChatOpenAI)
    assert str(vllm_llm.openai_api_base).rstrip("/") == "http://localhost:8000/v1"

    mlx_llm = build_chat_model(
        AgentProvider.MLX_LM,
        "http://localhost:8080",
        "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit",
    )
    assert isinstance(mlx_llm, ChatOpenAI)
    assert str(mlx_llm.openai_api_base).rstrip("/") == "http://localhost:8080/v1"


@pytest.mark.asyncio
async def test_end_to_end_autonomous_kanban_loop(tmp_path: Path) -> None:
    """Verify full loop: Project (git repo) + Local Agent + Task -> Processing -> Testing -> Done."""
    db_path = tmp_path / "test_factory.db"
    repo_dir = tmp_path / "demo-service"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    scripted_turns = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "report_activity",
                    "args": {"status_text": "Creating hello.py module in workspace"},
                    "id": "call_1",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "write_file",
                    "args": {
                        "file_path": "/hello.py",
                        "content": "def greet() -> str:\n    return 'Hello Factory'\n",
                    },
                    "id": "call_2",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(
            content="Created hello.py implementing greet() -> 'Hello Factory'. Ready for testing.",
        ),
    ]

    def fake_model_factory(_agent_raw: dict[str, Any]) -> BaseChatModel:
        return ScriptedToolCallingModel(scripted_responses=list(scripted_turns))

    app = create_app(
        database=test_db,
        bus=test_bus,
        model_factory=fake_model_factory,
        start_orchestrator=True,
    )

    received_events: list[str] = []

    async def collect_events() -> None:
        async for raw in test_bus.subscribe():
            received_events.append(raw)

    listener = asyncio.create_task(collect_events())

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Serve UI shell & health
            health = await client.get("/health")
            assert health.status_code == 200
            home = await client.get("/")
            assert home.status_code == 200
            assert "Software Factory" in home.text

            # 2. Create Project backed by real local Git repo + Python test command
            proj_resp = await client.post(
                "/api/projects",
                json={
                    "name": "demo-service",
                    "description": "Demo software factory repository",
                    "repo_path": str(repo_dir),
                    "default_branch": "main",
                    "test_command": "python3 -c \"import hello; assert hello.greet() == 'Hello Factory'\"",
                    "ci_config": {"create_task_branch": True, "auto_commit": True, "ci_provider": "github_actions"},
                },
            )
            assert proj_resp.status_code == 201, proj_resp.text
            project = proj_resp.json()
            assert project["git_status"]["is_git_repo"] is True
            assert (repo_dir / ".git").exists()

            # 3. Create Local Inference Agent (Ollama)
            agent_resp = await client.post(
                "/api/agents",
                json={
                    "name": "Forge-1",
                    "role": "Backend Engineer",
                    "provider": "ollama",
                    "base_url": "http://localhost:11434",
                    "model_name": "qwen3:8b",
                    "allow_shell": True,
                    "enabled": True,
                },
            )
            assert agent_resp.status_code == 201, agent_resp.text
            agent = agent_resp.json()
            assert agent["is_free"] is True
            assert agent["status"] == "idle"

            # 4. Create Task in 'todo' lane -> Orchestrator picks it up automatically!
            task_resp = await client.post(
                "/api/tasks",
                json={
                    "project_id": project["id"],
                    "title": "Add greeting module",
                    "description": "Create hello.py with a greet() function returning 'Hello Factory'.",
                    "lane": "todo",
                    "priority": "high",
                },
            )
            assert task_resp.status_code == 201, task_resp.text
            task_id = task_resp.json()["id"]

            # 5. Wait for orchestrator + LangGraph + Deep Agent to complete the task
            final_task: dict[str, Any] = {}
            for _ in range(80):
                t_res = await client.get(f"/api/tasks/{task_id}")
                final_task = t_res.json()
                if final_task["lane"] in (TaskLane.DONE.value, TaskLane.FAILED.value):
                    break
                await asyncio.sleep(0.1)

            assert final_task["lane"] == TaskLane.DONE.value, f"Task did not finish in done: {final_task}"
            assert final_task["assigned_agent_id"] == agent["id"]
            assert final_task["branch_name"].startswith("agent/")
            assert "Hello Factory" in final_task["result_summary"]
            assert (repo_dir / "hello.py").exists()
            assert "Hello Factory" in (repo_dir / "hello.py").read_text(encoding="utf-8")

            # Wait briefly for agent release in finally block
            agent_after: dict[str, Any] = {}
            for _ in range(30):
                a_res = await client.get(f"/api/agents/{agent['id']}")
                agent_after = a_res.json()
                if agent_after["is_free"]:
                    break
                await asyncio.sleep(0.05)

            assert agent_after["is_free"] is True
            assert agent_after["status"] == "idle"
            assert agent_after["tasks_completed"] == 1
            assert agent_after["tasks_failed"] == 0
            assert agent_after["current_task_id"] is None

            # Verify execution logs captured lane transitions, tool calls, and test verification
            logs_res = await client.get(f"/api/tasks/{task_id}/logs")
            logs = logs_res.json()
            messages = "\n".join(l["message"] for l in logs)
            assert "processing" in messages
            assert "testing" in messages
            assert "PASSED" in messages
            assert "done" in messages

    listener.cancel()
    with pytest.raises(asyncio.CancelledError):
        await listener
    assert any("task_updated" in e for e in received_events)
    assert any("agent_updated" in e for e in received_events)


@pytest.mark.asyncio
async def test_failed_verification_and_retry_flow(tmp_path: Path) -> None:
    """When verification tests fail, task lands in 'failed', agent frees up, and retry requeues to 'todo'."""
    db_path = tmp_path / "test_fail.db"
    repo_dir = tmp_path / "failing-repo"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    def noop_model_factory(_agent_raw: dict[str, Any]) -> BaseChatModel:
        return ScriptedToolCallingModel(
            scripted_responses=[AIMessage(content="Finished without creating expected file.")]
        )

    app = create_app(
        database=test_db,
        bus=test_bus,
        model_factory=noop_model_factory,
        start_orchestrator=True,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            proj = (
                await client.post(
                    "/api/projects",
                    json={
                        "name": "failing-repo",
                        "repo_path": str(repo_dir),
                        "test_command": "python3 -c \"raise SystemExit(1)\"",
                    },
                )
            ).json()

            agent = (
                await client.post(
                    "/api/agents",
                    json={
                        "name": "QA-Bot",
                        "role": "QA Engineer",
                        "provider": "vllm",
                        "base_url": "http://localhost:8000/v1",
                        "model_name": "Qwen/Qwen2.5-Coder-7B-Instruct",
                        "enabled": True,
                    },
                )
            ).json()

            task = (
                await client.post(
                    "/api/tasks",
                    json={
                        "project_id": proj["id"],
                        "title": "Trigger failing test",
                        "lane": "todo",
                    },
                )
            ).json()

            final_task: dict[str, Any] = {}
            for _ in range(80):
                final_task = (await client.get(f"/api/tasks/{task['id']}")).json()
                if final_task["lane"] == TaskLane.FAILED.value:
                    break
                await asyncio.sleep(0.1)

            assert final_task["lane"] == TaskLane.FAILED.value
            assert "Verification test command failed" in final_task["error_message"]

            # Pause orchestrator so we can verify retry cleanly moves task back to 'todo'
            await client.post("/api/orchestrator/pause")

            # Wait for agent release
            agent_after: dict[str, Any] = {}
            for _ in range(30):
                agent_after = (await client.get(f"/api/agents/{agent['id']}")).json()
                if agent_after["is_free"]:
                    break
                await asyncio.sleep(0.05)

            assert agent_after["is_free"] is True
            assert agent_after["tasks_failed"] == 1

            retry_resp = await client.post(f"/api/tasks/{task['id']}/retry")
            assert retry_resp.status_code == 200
            retried = retry_resp.json()
            assert retried["lane"] == TaskLane.TODO.value
            assert retried["assigned_agent_id"] is None
            assert retried["error_message"] == ""


@pytest.mark.asyncio
async def test_event_bus_survives_keepalive_heartbeats() -> None:
    """SSE subscription must remain alive across keepalive timeouts and keep delivering events."""
    bus = EventBus()
    gen = bus.subscribe(heartbeat_seconds=0.03)

    # Trigger two keepalive timeouts with no events published
    first = await gen.__anext__()
    second = await gen.__anext__()
    assert first is None
    assert second is None
    assert bus.subscriber_count == 1

    # Now publish a task_updated event and ensure the same subscriber still receives it
    await bus.publish("task_updated", {"id": "t-1", "lane": "processing"})
    delivered = await gen.__anext__()
    assert delivered is not None
    assert '"task_updated"' in delivered
    assert '"processing"' in delivered

    await gen.aclose()
    assert bus.subscriber_count == 0


class HangingThenCompletingModel(BaseChatModel):
    """First invocation hangs indefinitely; subsequent invocations capture prompt and complete."""

    hang_on_call: bool = True
    on_prompt: Any = None

    @property
    def _llm_type(self) -> str:
        return "hanging-test-model"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "HangingThenCompletingModel":
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Completed after recovery."))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[Any] = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.on_prompt is not None:
            self.on_prompt("\n".join(str(m.content) for m in messages))
        if self.hang_on_call:
            await asyncio.Event().wait()
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content="Recovered and finished task cleanly."))]
        )


@pytest.mark.asyncio
async def test_hung_agent_pulse_detection_and_resume_restart(tmp_path: Path) -> None:
    """Verify stalled pulse state detection and race-safe manual Resume and Restart of a hung run."""
    from datetime import datetime, timedelta, timezone
    from app.database import compute_pulse_telemetry

    old_hb = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    idle_sec, pstate = compute_pulse_telemetry("working", old_hb)
    assert idle_sec >= 179
    assert pstate == "stalled"

    db_path = tmp_path / "test_resume.db"
    repo_dir = tmp_path / "resume-repo"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    attempt = {"count": 0}
    captured_prompts: list[str] = []

    def factory(_agent_raw: dict[str, Any]) -> BaseChatModel:
        attempt["count"] += 1
        # Attempt 1 hangs forever; Attempt 2 (Resume/Restart) completes!
        return HangingThenCompletingModel(
            hang_on_call=(attempt["count"] == 1),
            on_prompt=captured_prompts.append,
        )

    app = create_app(
        database=test_db,
        bus=test_bus,
        model_factory=factory,
        start_orchestrator=True,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            proj = (
                await client.post(
                    "/api/projects",
                    json={"name": "resume-repo", "repo_path": str(repo_dir)},
                )
            ).json()

            agent = (
                await client.post(
                    "/api/agents",
                    json={
                        "name": "StallTestAgent",
                        "provider": "ollama",
                        "base_url": "http://localhost:11434",
                        "model_name": "qwen3:8b",
                    },
                )
            ).json()

            task = (
                await client.post(
                    "/api/tasks",
                    json={
                        "project_id": proj["id"],
                        "title": "Build landing page",
                        "lane": "todo",
                    },
                )
            ).json()

            # Wait until attempt 1 is actively hanging inside the LLM call
            for _ in range(50):
                if attempt["count"] == 1 and len(captured_prompts) >= 1:
                    break
                await asyncio.sleep(0.05)
            assert attempt["count"] == 1

            working_agent = (await client.get(f"/api/agents/{agent['id']}")).json()
            assert working_agent["status"] == "working"
            assert working_agent["pulse_count"] >= 1

            # Trigger manual RESUME on the hung agent!
            resume_resp = await client.post(f"/api/agents/{agent['id']}/resume")
            assert resume_resp.status_code == 200, resume_resp.text

            # Wait for resumed attempt to complete in 'done'
            final_task: dict[str, Any] = {}
            for _ in range(60):
                final_task = (await client.get(f"/api/tasks/{task['id']}")).json()
                if final_task["lane"] == TaskLane.DONE.value:
                    break
                await asyncio.sleep(0.05)

            assert final_task["lane"] == TaskLane.DONE.value
            assert attempt["count"] == 2
            assert any("RESUMED EXECUTION" in p for p in captured_prompts[1:])

            # Ensure agent released cleanly with 1 completed and 0 failed (cancelled hang not counted as failure)
            agent_after: dict[str, Any] = {}
            for _ in range(30):
                agent_after = (await client.get(f"/api/agents/{agent['id']}")).json()
                if agent_after["is_free"]:
                    break
                await asyncio.sleep(0.05)
            assert agent_after["is_free"] is True
            assert agent_after["tasks_completed"] == 1
            assert agent_after["tasks_failed"] == 0

            # Now also test RESTART on a second task that hangs
            attempt["count"] = 0
            captured_prompts.clear()
            task2 = (
                await client.post(
                    "/api/tasks",
                    json={
                        "project_id": proj["id"],
                        "title": "Second hung task",
                        "lane": "todo",
                    },
                )
            ).json()

            for _ in range(50):
                if attempt["count"] == 1 and len(captured_prompts) >= 1:
                    break
                await asyncio.sleep(0.05)

            restart_resp = await client.post(f"/api/tasks/{task2['id']}/restart")
            assert restart_resp.status_code == 200, restart_resp.text

            final_task2: dict[str, Any] = {}
            for _ in range(60):
                final_task2 = (await client.get(f"/api/tasks/{task2['id']}")).json()
                if final_task2["lane"] == TaskLane.DONE.value:
                    break
                await asyncio.sleep(0.05)

            assert final_task2["lane"] == TaskLane.DONE.value
            assert attempt["count"] == 2
            assert all("RESUMED EXECUTION" not in p for p in captured_prompts[1:])


@pytest.mark.asyncio
async def test_benched_project_skipped_until_activated(tmp_path: Path) -> None:
    """Tasks in a benched/deactivated project must not be picked up until the project is reactivated."""
    db_path = tmp_path / "test_bench.db"
    repo_dir = tmp_path / "benched-repo"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    def fast_model_factory(_agent_raw: dict[str, Any]) -> BaseChatModel:
        return ScriptedToolCallingModel(
            scripted_responses=[AIMessage(content="Finished once project activated.")]
        )

    app = create_app(
        database=test_db,
        bus=test_bus,
        model_factory=fast_model_factory,
        start_orchestrator=True,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            proj = (
                await client.post(
                    "/api/projects",
                    json={"name": "benched-repo", "repo_path": str(repo_dir), "active": True},
                )
            ).json()
            assert proj["active"] is True

            # Bench the project
            benched = (await client.post(f"/api/projects/{proj['id']}/toggle")).json()
            assert benched["active"] is False

            # Add a free agent and a To Do task in the benched project
            agent = (
                await client.post(
                    "/api/agents",
                    json={
                        "name": "BenchWatcher",
                        "provider": "ollama",
                        "base_url": "http://localhost:11434",
                        "model_name": "qwen3:8b",
                    },
                )
            ).json()

            task = (
                await client.post(
                    "/api/tasks",
                    json={
                        "project_id": proj["id"],
                        "title": "Should wait while benched",
                        "lane": "todo",
                    },
                )
            ).json()
            assert task["project_active"] is False

            # Explicitly trigger dispatch and wait briefly: task must remain untouched in 'todo'
            await client.post("/api/orchestrator/dispatch")
            await asyncio.sleep(0.25)

            still_todo = (await client.get(f"/api/tasks/{task['id']}")).json()
            assert still_todo["lane"] == TaskLane.TODO.value
            assert still_todo["assigned_agent_id"] is None

            orch_status = (await client.get("/api/orchestrator/status")).json()
            assert orch_status["queued_tasks"] == 0

            still_free = (await client.get(f"/api/agents/{agent['id']}")).json()
            assert still_free["is_free"] is True

            # Now reactivate the project -> agent picks it up and completes it!
            activated = (await client.post(f"/api/projects/{proj['id']}/toggle")).json()
            assert activated["active"] is True

            final_task: dict[str, Any] = {}
            for _ in range(60):
                final_task = (await client.get(f"/api/tasks/{task['id']}")).json()
                if final_task["lane"] == TaskLane.DONE.value:
                    break
                await asyncio.sleep(0.05)
            assert final_task["lane"] == TaskLane.DONE.value
            assert final_task["project_active"] is True


@pytest.mark.asyncio
async def test_agent_step_by_step_plan_and_subtasks(tmp_path: Path) -> None:
    """Verify agent creates a step-by-step plan and updates subtask completion live on the task card."""
    db_path = tmp_path / "test_plan.db"
    repo_dir = tmp_path / "plan-repo"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    scripted_turns = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "create_task_plan",
                    "args": {
                        "steps": [
                            "Inspect repository layout",
                            "Write calculator.py module",
                            "Review implementation",
                        ]
                    },
                    "id": "plan_1",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "update_plan_step",
                    "args": {"step_number": 1, "status": "completed", "note": "Checked README"},
                    "id": "plan_2",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "write_file",
                    "args": {
                        "file_path": "/calculator.py",
                        "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                    },
                    "id": "plan_3",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "update_plan_step",
                    "args": {"step_number": 2, "status": "completed", "note": "Wrote calculator.py"},
                    "id": "plan_4",
                    "type": "tool_call",
                }
            ],
        ),
        AIMessage(content="Completed all planned subtasks and verified calculator.py."),
    ]

    def plan_model_factory(_agent_raw: dict[str, Any]) -> BaseChatModel:
        return ScriptedToolCallingModel(scripted_responses=list(scripted_turns))

    app = create_app(
        database=test_db,
        bus=test_bus,
        model_factory=plan_model_factory,
        start_orchestrator=True,
    )

    observed_plans: list[list[dict[str, Any]]] = []

    async def watch_plans() -> None:
        import json

        async for raw in test_bus.subscribe():
            if not raw:
                continue
            evt = json.loads(raw)
            if evt.get("type") == "task_updated" and evt["data"].get("plan"):
                observed_plans.append(evt["data"]["plan"])

    watcher = asyncio.create_task(watch_plans())

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            proj = (
                await client.post(
                    "/api/projects",
                    json={"name": "plan-repo", "repo_path": str(repo_dir)},
                )
            ).json()
            await client.post(
                "/api/agents",
                json={
                    "name": "PlannerAgent",
                    "provider": "ollama",
                    "base_url": "http://localhost:11434",
                    "model_name": "qwen3:8b",
                },
            )
            task = (
                await client.post(
                    "/api/tasks",
                    json={
                        "project_id": proj["id"],
                        "title": "Create calculator module",
                        "lane": "todo",
                    },
                )
            ).json()

            final_task: dict[str, Any] = {}
            for _ in range(80):
                final_task = (await client.get(f"/api/tasks/{task['id']}")).json()
                if final_task["lane"] == TaskLane.DONE.value:
                    break
                await asyncio.sleep(0.05)

            assert final_task["lane"] == TaskLane.DONE.value
            plan = final_task["plan"]
            assert len(plan) == 3
            assert [s["title"] for s in plan] == [
                "Inspect repository layout",
                "Write calculator.py module",
                "Review implementation",
            ]
            assert all(s["status"] == "completed" for s in plan)
            assert plan[0]["note"] == "Checked README"

    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher
    # Confirm intermediate plan state showed mix of completed + in_progress + pending subtasks!
    assert any(
        len(p) == 3
        and p[0]["status"] == "completed"
        and p[1]["status"] == "in_progress"
        and p[2]["status"] == "pending"
        for p in observed_plans
    )


def test_normalized_backend_prevents_nested_root_paths(tmp_path: Path) -> None:
    """Passing full host root_dir (or doubled root_dir) to file tools must not nest inside root_dir."""
    from app.agents.backends import NormalizedFilesystemBackend, NormalizedLocalShellBackend

    work_dir = tmp_path / "my_project" / "working_dir"
    work_dir.mkdir(parents=True)
    raw_root = str(work_dir)
    resolved_root = str(work_dir.resolve())

    for backend in (
        NormalizedFilesystemBackend(root_dir=work_dir, virtual_mode=True),
        NormalizedLocalShellBackend(root_dir=work_dir, virtual_mode=True),
    ):
        cases = [
            f"{raw_root}/task_dir/a.txt",
            f"{resolved_root}/task_dir/b.txt",
            f"{raw_root.lstrip('/')}/task_dir/c.txt",
            f"./{raw_root.lstrip('/')}/task_dir/d.txt",
            f"{resolved_root}/{resolved_root.lstrip('/')}/task_dir/e.txt",
            "/task_dir/f.txt",
            "task_dir/g.txt",
        ]
        for idx, candidate in enumerate(cases):
            res = backend.write(candidate, f"content-{idx}")
            assert not res.error, f"Failed writing {candidate}: {res.error}"

        # Every file must land directly under work_dir/task_dir, never nested under work_dir/private/...
        expected_files = {"a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt", "g.txt"}
        actual_files = {p.name for p in (work_dir / "task_dir").iterdir()}
        assert actual_files == expected_files
        assert {p.name for p in work_dir.iterdir()} == {"task_dir"}

        # Root itself resolves to work_dir
        assert backend._resolve_path(resolved_root) == work_dir.resolve()
        assert backend._resolve_path("/") == work_dir.resolve()

        # Security: traversal outside workspace is still blocked
        with pytest.raises(ValueError):
            backend._resolve_path("../outside.txt")


@pytest.mark.asyncio
async def test_auto_continuation_on_recursion_limit(tmp_path: Path) -> None:
    """When a multi-file task hits GraphRecursionError, runner auto-continues from workspace progress."""
    from app.agents.runner import TaskExecutionRunner
    from app.models import AgentCreate, ProjectCreate, TaskCreate
    from app.services import git_service

    db_path = tmp_path / "test_autocont.db"
    repo_dir = tmp_path / "autocont-repo"
    test_db = Database(db_path=db_path)
    await test_db.initialize()
    test_bus = EventBus()

    await git_service.ensure_project_repo(repo_dir, project_name="autocont-repo")
    proj = await test_db.create_project(
        ProjectCreate(name="autocont-repo", repo_path=str(repo_dir)),
        resolved_repo_path=str(repo_dir),
    )
    agent = await test_db.create_agent(
        AgentCreate(
            name="AutoContAgent",
            provider=AgentProvider.OLLAMA,
            base_url="http://localhost:11434",
            model_name="gemma4:e4b",
        )
    )
    task = await test_db.create_task(
        TaskCreate(
            project_id=proj["id"],
            title="Create two files across continuation",
            description="Create /part1.txt and /part2.txt",
        )
    )

    # Round 1 writes part1 then keeps issuing tool calls so recursion_limit=4 triggers GraphRecursionError.
    # Round 2 sees part1.txt already on disk, writes part2.txt, and finishes!
    captured_prompts: list[str] = []

    class RoundAwareModel(BaseChatModel):
        turn: int = 0
        on_prompt: Any = None

        @property
        def _llm_type(self) -> str:
            return "round-aware-test"

        def bind_tools(self, tools: Any, **kwargs: Any) -> "RoundAwareModel":
            return self

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: Optional[list[str]] = None,
            run_manager: Optional[CallbackManagerForLLMRun] = None,
            **kwargs: Any,
        ) -> ChatResult:
            self.turn += 1
            joined = "\n".join(str(m.content) for m in messages)
            if self.on_prompt is not None:
                self.on_prompt(joined)
            if "AUTOMATIC CONTINUATION" not in joined:
                # Round 1: write part1, then call ls repeatedly until tight recursion_limit=4 trips
                if self.turn == 1:
                    msg = AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "write_file",
                                "args": {"file_path": "/part1.txt", "content": "hello part 1"},
                                "id": "r1_1",
                                "type": "tool_call",
                            }
                        ],
                    )
                else:
                    msg = AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "write_file",
                                "args": {"file_path": f"/extra_{self.turn}.txt", "content": "extra"},
                                "id": f"r1_{self.turn}",
                                "type": "tool_call",
                            }
                        ],
                    )
                return ChatResult(generations=[ChatGeneration(message=msg)])

            # Round 2 (continuation): finish cleanly by writing part2.txt and returning summary!
            if not (repo_dir / "part2.txt").exists():
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "write_file",
                            "args": {"file_path": "/part2.txt", "content": "hello part 2"},
                            "id": "r2_1",
                            "type": "tool_call",
                        }
                    ],
                )
            else:
                msg = AIMessage(content="Finished both part1.txt and part2.txt after auto-continuation.")
            return ChatResult(generations=[ChatGeneration(message=msg)])

    runner = TaskExecutionRunner(
        database=test_db,
        bus=test_bus,
        model_factory=lambda _a: RoundAwareModel(on_prompt=captured_prompts.append),
        recursion_limit_override=4,
    )
    result = await runner.run(agent["id"], task["id"])
    assert result["succeeded"] is True, result
    assert (repo_dir / "part1.txt").exists()
    assert (repo_dir / "part2.txt").exists()
    assert any("AUTOMATIC CONTINUATION (Round 2/3)" in p and "part1.txt" in p for p in captured_prompts)

    final_task = await test_db.get_task(task["id"])
    assert final_task is not None
    assert final_task["lane"] == TaskLane.DONE.value


@pytest.mark.asyncio
async def test_loop_detector_stops_repeated_identical_tool_calls(tmp_path: Path) -> None:
    """Repeating the exact same tool call 4 times in a row breaks early with a clear loop error."""
    from app.agents.runner import TaskExecutionRunner
    from app.models import AgentCreate, ProjectCreate, TaskCreate
    from app.services import git_service

    db_path = tmp_path / "test_loop.db"
    repo_dir = tmp_path / "loop-repo"
    test_db = Database(db_path=db_path)
    await test_db.initialize()
    test_bus = EventBus()

    await git_service.ensure_project_repo(repo_dir, project_name="loop-repo")
    proj = await test_db.create_project(
        ProjectCreate(name="loop-repo", repo_path=str(repo_dir)),
        resolved_repo_path=str(repo_dir),
    )
    agent = await test_db.create_agent(
        AgentCreate(
            name="LooperAgent",
            provider=AgentProvider.OLLAMA,
            base_url="http://localhost:11434",
            model_name="gemma4:e4b",
        )
    )
    task = await test_db.create_task(
        TaskCreate(project_id=proj["id"], title="Stuck reading README")
    )

    repeated = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "read_file",
                    "args": {"file_path": "/README.md"},
                    "id": f"loop_{i}",
                    "type": "tool_call",
                }
            ],
        )
        for i in range(10)
    ]
    runner = TaskExecutionRunner(
        database=test_db,
        bus=test_bus,
        model_factory=lambda _a: ScriptedToolCallingModel(scripted_responses=repeated),
    )
    result = await runner.run(agent["id"], task["id"])
    assert result["succeeded"] is False
    assert "Detected repetitive tool-call loop" in result["error"]

    final_task = await test_db.get_task(task["id"])
    assert final_task is not None
    assert final_task["lane"] == TaskLane.FAILED.value
    assert "Detected repetitive tool-call loop" in final_task["error_message"]


@pytest.mark.asyncio
async def test_agent_team_parallel_collaboration_and_peer_help(tmp_path: Path) -> None:
    """Verify full Agent Team flow: compose team -> parallel swarm -> peer help -> Team Board -> Done."""
    db_path = tmp_path / "test_team.db"
    repo_dir = tmp_path / "team-app"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    parallel_tracker = {"in_flight": 0, "max_concurrent": 0}

    class TeamRoleScriptedModel(BaseChatModel):
        agent_name: str
        turn: int = 0

        @property
        def _llm_type(self) -> str:
            return f"team-scripted-{self.agent_name}"

        def bind_tools(self, tools: Any, **kwargs: Any) -> "TeamRoleScriptedModel":
            return self

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: Optional[list[str]] = None,
            run_manager: Optional[CallbackManagerForLLMRun] = None,
            **kwargs: Any,
        ) -> ChatResult:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Use GET /api/status"))])

        async def _agenerate(
            self,
            messages: list[BaseMessage],
            stop: Optional[list[str]] = None,
            run_manager: Optional[Any] = None,
            **kwargs: Any,
        ) -> ChatResult:
            self.turn += 1
            joined = "\n".join(str(m.content) for m in messages)

            # Peer-help direct invocation (plain System + Human prompt from ask_teammate_for_help)
            if "Your teammate is asking for your help" in joined:
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(content="Backend exposes GET /api/status returning {'ok': true}.")
                        )
                    ]
                )

            # Lead Planning Phase
            if "Create a clear parallel subtask plan using `create_team_plan" in joined:
                if self.turn == 1:
                    return ChatResult(
                        generations=[
                            ChatGeneration(
                                message=AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "create_team_plan",
                                            "args": {
                                                "subtasks": [
                                                    {
                                                        "title": "Create /backend.py endpoint module",
                                                        "assignee": "BackendBot",
                                                        "note": "Owns /backend.py",
                                                    },
                                                    {
                                                        "title": "Create /frontend.html dashboard",
                                                        "assignee": "FrontendBot",
                                                        "note": "Owns /frontend.html",
                                                    },
                                                ]
                                            },
                                            "id": "lead_plan_1",
                                            "type": "tool_call",
                                        }
                                    ],
                                )
                            )
                        ]
                    )
                return ChatResult(
                    generations=[ChatGeneration(message=AIMessage(content="Plan created for BackendBot and FrontendBot."))]
                )

            # Parallel Execution Phase — track overlap to prove concurrent execution!
            parallel_tracker["in_flight"] += 1
            parallel_tracker["max_concurrent"] = max(
                parallel_tracker["max_concurrent"], parallel_tracker["in_flight"]
            )
            try:
                await asyncio.sleep(0.08)
                if self.agent_name == "BackendBot":
                    if self.turn == 1:
                        return ChatResult(
                            generations=[
                                ChatGeneration(
                                    message=AIMessage(
                                        content="",
                                        tool_calls=[
                                            {
                                                "name": "write_file",
                                                "args": {
                                                    "file_path": "/backend.py",
                                                    "content": "ENDPOINT = '/api/status'\n",
                                                },
                                                "id": "be_1",
                                                "type": "tool_call",
                                            }
                                        ],
                                    )
                                )
                            ]
                        )
                    if self.turn == 2:
                        return ChatResult(
                            generations=[
                                ChatGeneration(
                                    message=AIMessage(
                                        content="",
                                        tool_calls=[
                                            {
                                                "name": "post_team_message",
                                                "args": {
                                                    "message": "Created /backend.py exposing /api/status",
                                                    "message_type": "update",
                                                },
                                                "id": "be_2",
                                                "type": "tool_call",
                                            }
                                        ],
                                    )
                                )
                            ]
                        )
                    return ChatResult(
                        generations=[ChatGeneration(message=AIMessage(content="BackendBot finished /backend.py."))]
                    )

                # FrontendBot asks BackendBot for help, then writes /frontend.html!
                if self.turn == 1:
                    return ChatResult(
                        generations=[
                            ChatGeneration(
                                message=AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "ask_teammate_for_help",
                                            "args": {
                                                "teammate_name": "BackendBot",
                                                "question": "Which API path should frontend call?",
                                            },
                                            "id": "fe_1",
                                            "type": "tool_call",
                                        }
                                    ],
                                )
                            )
                        ]
                    )
                if self.turn == 2:
                    return ChatResult(
                        generations=[
                            ChatGeneration(
                                message=AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "write_file",
                                            "args": {
                                                "file_path": "/frontend.html",
                                                "content": "<h1>Calls /api/status</h1>\n",
                                            },
                                            "id": "fe_2",
                                            "type": "tool_call",
                                        }
                                    ],
                                )
                            )
                        ]
                    )
                return ChatResult(
                    generations=[ChatGeneration(message=AIMessage(content="FrontendBot finished /frontend.html."))]
                )
            finally:
                parallel_tracker["in_flight"] -= 1

    def team_model_factory(agent_raw: dict[str, Any]) -> BaseChatModel:
        return TeamRoleScriptedModel(agent_name=agent_raw["name"])

    app = create_app(
        database=test_db,
        bus=test_bus,
        model_factory=team_model_factory,
        start_orchestrator=True,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            proj = (
                await client.post(
                    "/api/projects",
                    json={
                        "name": "team-app",
                        "repo_path": str(repo_dir),
                        "test_command": "python3 -c \"import pathlib; assert pathlib.Path('backend.py').exists() and pathlib.Path('frontend.html').exists()\"",
                    },
                )
            ).json()

            be_agent = (
                await client.post(
                    "/api/agents",
                    json={
                        "name": "BackendBot",
                        "role": "Backend Engineer",
                        "provider": "ollama",
                        "base_url": "http://localhost:11434",
                        "model_name": "qwen3:8b",
                    },
                )
            ).json()

            fe_agent = (
                await client.post(
                    "/api/agents",
                    json={
                        "name": "FrontendBot",
                        "role": "Frontend Engineer",
                        "provider": "ollama",
                        "base_url": "http://localhost:11434",
                        "model_name": "qwen3:8b",
                    },
                )
            ).json()

            # Create Agent Team via API (same as Web Console)
            team_resp = await client.post(
                "/api/teams",
                json={
                    "name": "Full-Stack Squad",
                    "description": "Parallel backend + frontend builders",
                    "coordination_mode": "parallel_swarm",
                    "lead_agent_id": be_agent["id"],
                    "max_parallel": 2,
                    "shared_instructions": "Coordinate endpoint contracts via Team Board.",
                    "enabled": True,
                    "members": [
                        {"agent_id": be_agent["id"], "team_role": "Backend Lead", "position": 0},
                        {"agent_id": fe_agent["id"], "team_role": "Frontend Specialist", "position": 1},
                    ],
                },
            )
            assert team_resp.status_code == 201, team_resp.text
            team = team_resp.json()
            assert team["is_ready"] is True
            assert len(team["members"]) == 2
            assert team["lead_agent_name"] == "BackendBot"

            # Create Task targeted to the team
            task = (
                await client.post(
                    "/api/tasks",
                    json={
                        "project_id": proj["id"],
                        "title": "Build status API and frontend view",
                        "description": "Backend creates /backend.py and frontend creates /frontend.html",
                        "lane": "todo",
                        "preferred_team_id": team["id"],
                    },
                )
            ).json()

            # Wait for parallel team run to complete
            final_task: dict[str, Any] = {}
            for _ in range(100):
                final_task = (await client.get(f"/api/tasks/{task['id']}")).json()
                if final_task["lane"] in (TaskLane.DONE.value, TaskLane.FAILED.value):
                    break
                await asyncio.sleep(0.05)

            assert final_task["lane"] == TaskLane.DONE.value, final_task
            assert final_task["assigned_team_id"] == team["id"]
            assert final_task["assigned_team_name"] == "Full-Stack Squad"
            assert (repo_dir / "backend.py").exists()
            assert (repo_dir / "frontend.html").exists()

            # Confirm BOTH teammates ran concurrently in parallel!
            assert parallel_tracker["max_concurrent"] >= 2

            # Confirm subtasks carry assignee badges and completed status
            plan = final_task["plan"]
            assert len(plan) == 2
            assert {s["assignee"] for s in plan} == {"BackendBot", "FrontendBot"}
            assert all(s["status"] == "completed" for s in plan)

            # Confirm Team Collaboration Board recorded plan, peer help request + response, and review
            msgs = (await client.get(f"/api/tasks/{task['id']}/team-messages")).json()
            msg_types = {m["message_type"] for m in msgs}
            assert "plan" in msg_types
            assert "help_request" in msg_types
            assert "help_response" in msg_types
            assert "review" in msg_types
            assert any("GET /api/status" in m["content"] for m in msgs if m["message_type"] == "help_response")

            # Confirm team and both member agents released back to ready/free!
            team_after: dict[str, Any] = {}
            for _ in range(40):
                team_after = (await client.get(f"/api/teams/{team['id']}")).json()
                if team_after["is_ready"]:
                    break
                await asyncio.sleep(0.05)
            assert team_after["is_ready"] is True
            assert team_after["tasks_completed"] == 1
            assert all(m["is_free"] for m in team_after["members"])

            # Verify team update, toggle, and delete endpoints
            upd = (
                await client.patch(
                    f"/api/teams/{team['id']}",
                    json={"name": "Squad Prime", "coordination_mode": "pipeline", "max_parallel": 4},
                )
            ).json()
            assert upd["name"] == "Squad Prime"
            assert upd["coordination_mode"] == "pipeline"

            toggled = (await client.post(f"/api/teams/{team['id']}/toggle")).json()
            assert toggled["enabled"] is False
            assert toggled["status"] == "paused"

            del_res = await client.delete(f"/api/teams/{team['id']}")
            assert del_res.status_code == 204


@pytest.mark.asyncio
async def test_mlx_lm_provider_agent_and_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify mlx-lm provider defaults, agent creation, and /v1/models discovery probe."""
    from app.services.inference import probe_provider

    db_path = tmp_path / "test_mlx.db"
    test_db = Database(db_path=db_path)
    test_bus = EventBus()

    app = create_app(database=test_db, bus=test_bus, start_orchestrator=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            providers = (await client.get("/api/agents/providers")).json()
            assert "mlx-lm" in providers
            assert providers["mlx-lm"]["base_url"] == "http://localhost:11434/v1"

            created = await client.post(
                "/api/agents",
                json={
                    "name": "AppleSilicon-MLX",
                    "role": "Full-Stack Engineer",
                    "provider": "mlx-lm",
                    "base_url": "http://localhost:8081",
                    "model_name": "mlx-community/Qwen3-8B-4bit",
                },
            )
            assert created.status_code == 201, created.text
            agent = created.json()
            assert agent["provider"] == "mlx-lm"
            assert agent["model_name"] == "mlx-community/Qwen3-8B-4bit"

    # Mock httpx.AsyncClient for probe_provider to verify /v1/models parsing for mlx-lm
    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "object": "list",
                "data": [
                    {"id": "mlx-community/Qwen3-8B-4bit", "object": "model"},
                    {"id": "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit", "object": "model"},
                ],
            }

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.requested_urls: list[str] = []

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, headers: Any = None) -> _FakeResp:
            assert url == "http://localhost:8081/v1/models"
            return _FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    probe = await probe_provider(AgentProvider.MLX_LM, "http://localhost:8081")
    assert probe.reachable is True
    assert probe.provider == AgentProvider.MLX_LM
    assert probe.base_url == "http://localhost:8081/v1"
    assert "mlx-community/Qwen3-8B-4bit" in probe.models







