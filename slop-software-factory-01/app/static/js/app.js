/* Software Factory Kanban & Multi-Agent Live UI */

const LANES = ["backlog", "todo", "processing", "testing", "done", "failed"];

const state = {
  view: "board",
  selectedProjectId: "all",
  projects: [],
  tasks: [],
  agents: [],
  teams: [],
  orchestrator: { running: true, paused: false, active_runs: 0, free_agents: 0, busy_agents: 0, queued_tasks: 0 },
  providerDefaults: {
    ollama: { base_url: "http://localhost:11434", default_model: "qwen3:8b" },
    "llama.cpp": { base_url: "http://localhost:8080/v1", default_model: "local-model" },
    vllm: { base_url: "http://localhost:8000/v1", default_model: "Qwen/Qwen2.5-Coder-7B-Instruct" },
    "mlx-lm": { base_url: "http://localhost:11434/v1", default_model: "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit" },
  },
  openTaskId: null,
  openTaskLogs: [],
  openTaskTeamMessages: [],
  teamComposerRows: [],
  teamComposerLeadId: null,
  draggedTaskId: null,
};

// ==================== API HELPERS ====================

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const err = await res.json();
      msg = err.detail || msg;
    } catch (_) {}
    throw new Error(msg);
  }
  if (res.status === 204) return null;
  return res.json();
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString([], { hour12: false });
}

function formatElapsed(iso) {
  if (!iso) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  const mins = Math.floor(diffSec / 60);
  const secs = diffSec % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function formatAgo(iso) {
  if (!iso) return "never";
  const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (diffSec < 5) return "just now";
  if (diffSec < 60) return `${diffSec}s ago`;
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  return `${Math.floor(mins / 60)}h ago`;
}

function getPulseThresholds() {
  const meta = state.orchestrator?.metadata || {};
  return {
    quietSec: Number(meta.quiet_seconds || 45),
    stallSec: Number(meta.stall_seconds || 120),
  };
}

function computePulseInfo(lastHeartbeatIso, pulseCount = 0) {
  const { quietSec, stallSec } = getPulseThresholds();
  let idleSec = 0;
  if (lastHeartbeatIso) {
    const t = new Date(lastHeartbeatIso).getTime();
    if (!Number.isNaN(t)) {
      idleSec = Math.max(0, Math.floor((Date.now() - t) / 1000));
    }
  }
  let level = "pulsing";
  let label = "Pulsing";
  if (idleSec >= stallSec) {
    level = "stalled";
    label = "Stalled";
  } else if (idleSec >= quietSec) {
    level = "slow";
    label = "Quiet";
  }
  return {
    idleSec,
    level,
    label,
    agoText: formatAgo(lastHeartbeatIso),
    pulseCount: Number(pulseCount || 0),
  };
}

function renderPlanChecklistHtml(plan) {
  if (!Array.isArray(plan) || plan.length === 0) return "";
  const total = plan.length;
  const done = plan.filter((s) => s.status === "completed").length;
  const pct = Math.round((done / total) * 100);
  const iconFor = (status) => {
    if (status === "completed") return "&#10003;";
    if (status === "in_progress") return "&#9679;";
    if (status === "failed") return "!";
    return "";
  };
  const itemsHtml = plan
    .map(
      (s) => `
      <li class="plan-item status-${escapeHtml(s.status || "pending")}" title="${escapeHtml(s.note || s.title)}">
        <span class="plan-icon">${iconFor(s.status)}</span>
        <span class="plan-title">${s.assignee ? `<span class="plan-assignee-tag">${escapeHtml(s.assignee)}</span>` : ""}${escapeHtml(s.title)}</span>
      </li>
    `
    )
    .join("");
  return `
    <div class="task-plan-box">
      <div class="task-plan-header">
        <span>Subtasks Plan</span>
        <span>${done} / ${total} done</span>
      </div>
      <div class="plan-progress-track">
        <div class="plan-progress-fill" style="width:${pct}%"></div>
      </div>
      <ul class="task-plan-list">${itemsHtml}</ul>
    </div>
  `;
}

function renderPulseStripHtml(lastHeartbeatIso, pulseCount) {
  const info = computePulseInfo(lastHeartbeatIso, pulseCount);
  return `
    <div class="pulse-strip pulse-${info.level}" data-pulse-heartbeat="${escapeHtml(lastHeartbeatIso || "")}" data-pulse-count="${info.pulseCount}">
      <span class="pulse-strip-left">
        <span class="pulse-bars"><i></i><i></i><i></i></span>
        <span class="pulse-state-text">${info.label} · <span class="pulse-ago">${info.agoText}</span></span>
      </span>
      <span class="pulse-count-text">${info.pulseCount} pulse${info.pulseCount === 1 ? "" : "s"}</span>
    </div>
  `;
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type === "error" ? "toast-error" : type === "success" ? "toast-success" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

// ==================== INITIAL DATA LOAD ====================

async function loadInitialData() {
  try {
    const [providers, projects, tasks, agents, teams, orch] = await Promise.all([
      api("/api/agents/providers"),
      api("/api/projects"),
      api("/api/tasks"),
      api("/api/agents"),
      api("/api/teams"),
      api("/api/orchestrator/status"),
    ]);
    state.providerDefaults = providers;
    state.projects = projects;
    state.tasks = tasks;
    state.agents = agents;
    state.teams = teams;
    state.orchestrator = orch;
    renderAll();
  } catch (err) {
    showToast(`Failed to load factory state: ${err.message}`, "error");
  }
}

// ==================== LIVE SSE STREAM ====================

let sseSource = null;
let sseConnected = false;
let hasConnectedOnce = false;

function connectSSE() {
  if (sseSource) sseSource.close();
  const statusEl = document.getElementById("sse-status");
  const labelEl = statusEl.querySelector(".sse-label");

  sseSource = new EventSource("/api/stream");

  sseSource.onopen = () => {
    const wasDisconnected = !sseConnected && hasConnectedOnce;
    sseConnected = true;
    hasConnectedOnce = true;
    statusEl.classList.add("connected");
    statusEl.classList.remove("disconnected");
    labelEl.textContent = "Live";
    // Re-sync full state after any reconnect so no lane transitions are ever missed
    if (wasDisconnected) {
      loadInitialData();
    }
  };

  sseSource.onerror = () => {
    sseConnected = false;
    statusEl.classList.remove("connected");
    statusEl.classList.add("disconnected");
    labelEl.textContent = "Reconnecting...";
  };

  sseSource.onmessage = (evt) => {
    if (!evt.data) return;
    let payload;
    try {
      payload = JSON.parse(evt.data);
    } catch (_) {
      return;
    }
    handleLiveEvent(payload.type, payload.data);
  };
}

function upsertById(list, item) {
  if (!item || !item.id) return;
  const idx = list.findIndex((x) => x.id === item.id);
  if (idx >= 0) {
    const existing = list[idx];
    // Prevent a slower HTTP response from overwriting a newer SSE state transition
    if (existing.updated_at && item.updated_at && item.updated_at < existing.updated_at) {
      return;
    }
    list[idx] = item;
  } else {
    list.push(item);
  }
}

function handleLiveEvent(type, data) {
  switch (type) {
    case "project_created":
    case "project_updated":
      upsertById(state.projects, data);
      renderHeaderCounts();
      renderProjectSelects();
      renderProjectsView();
      renderBoardProjectGitBar();
      break;
    case "project_deleted":
      state.projects = state.projects.filter((p) => p.id !== data.id);
      state.tasks = state.tasks.filter((t) => t.project_id !== data.id);
      if (state.selectedProjectId === data.id) state.selectedProjectId = "all";
      renderAll();
      break;
    case "task_created":
    case "task_updated":
      upsertById(state.tasks, data);
      renderHeaderCounts();
      renderBoard();
      renderAgentStats();
      if (state.openTaskId === data.id) {
        renderTaskDetailModal(data);
      }
      break;
    case "task_deleted":
      state.tasks = state.tasks.filter((t) => t.id !== data.id);
      if (state.openTaskId === data.id) closeModal("modal-task-detail");
      renderHeaderCounts();
      renderBoard();
      renderAgentStats();
      break;
    case "task_log":
      if (state.openTaskId === data.task_id) {
        if (!state.openTaskLogs.some((l) => l.id === data.id)) {
          state.openTaskLogs.push(data);
          renderTaskDetailLogs();
        }
      }
      break;
    case "agent_created":
    case "agent_updated":
      upsertById(state.agents, data);
      // Also refresh live activity & pulse shown on any active task card assigned to this agent
      state.tasks.forEach((t) => {
        if (t.assigned_agent_id === data.id) {
          t.assigned_agent_name = data.name;
          t.assigned_agent_activity = data.current_activity;
          t.assigned_agent_heartbeat = data.last_heartbeat;
          t.assigned_agent_pulse_count = data.pulse_count;
          t.assigned_agent_pulse_state = data.pulse_state;
        }
      });
      // Sync live member status inside any Agent Teams
      state.teams.forEach((tm) => {
        if (Array.isArray(tm.members)) {
          tm.members.forEach((m) => {
            if (m.agent_id === data.id) {
              m.agent_name = data.name;
              m.status = data.status;
              m.is_free = data.is_free;
              m.enabled = data.enabled;
              m.current_activity = data.current_activity;
            }
          });
          tm.free_member_count = tm.members.filter((m) => m.is_free).length;
          tm.working_member_count = tm.members.filter((m) => m.status === "working").length;
          tm.is_ready = tm.enabled && tm.status === "idle" && tm.free_member_count > 0;
        }
      });
      renderHeaderCounts();
      renderMiniAgentStrip();
      renderBoard();
      renderTeamsView();
      renderAgentsView();
      if (state.openTaskId) {
        const openTask = state.tasks.find((t) => t.id === state.openTaskId);
        if (openTask && openTask.assigned_agent_id === data.id) {
          renderTaskDetailModal(openTask);
        }
      }
      break;
    case "agent_deleted":
      state.agents = state.agents.filter((a) => a.id !== data.id);
      renderHeaderCounts();
      renderMiniAgentStrip();
      renderTeamsView();
      renderAgentsView();
      break;
    case "team_created":
    case "team_updated":
      upsertById(state.teams, data);
      renderHeaderCounts();
      renderTeamSelects();
      renderTeamsView();
      renderBoard();
      break;
    case "team_deleted":
      state.teams = state.teams.filter((tm) => tm.id !== data.id);
      renderHeaderCounts();
      renderTeamSelects();
      renderTeamsView();
      break;
    case "team_message":
      if (state.openTaskId === data.task_id) {
        if (!state.openTaskTeamMessages.some((m) => m.id === data.id)) {
          state.openTaskTeamMessages.push(data);
          renderTaskDetailTeamMessages();
        }
      }
      break;
    case "orchestrator_updated":
      state.orchestrator = data;
      renderOrchestratorButton();
      renderAgentStats();
      break;
    default:
      break;
  }
}

// ==================== RENDERING ====================

function renderAll() {
  renderHeaderCounts();
  renderOrchestratorButton();
  renderProjectSelects();
  renderTeamSelects();
  renderBoardProjectGitBar();
  renderMiniAgentStrip();
  renderBoard();
  renderProjectsView();
  renderTeamsView();
  renderAgentsView();
}

function renderTeamSelects() {
  const sel = document.getElementById("task-preferred-team");
  if (!sel) return;
  const prev = sel.value;
  sel.innerHTML =
    `<option value="">Auto (Free Agent Team or Single Agent)</option>` +
    state.teams
      .map(
        (tm) =>
          `<option value="${escapeHtml(tm.id)}">Team: ${escapeHtml(tm.name)} (${(tm.members || []).length} agent${(tm.members || []).length === 1 ? "" : "s"}${tm.enabled ? "" : " · Paused"})</option>`
      )
      .join("");
  if (prev && state.teams.some((tm) => tm.id === prev)) {
    sel.value = prev;
  }
}

function renderHeaderCounts() {
  document.getElementById("nav-task-count").textContent = state.tasks.length;
  document.getElementById("nav-project-count").textContent = state.projects.length;

  const teamPill = document.getElementById("nav-team-pill");
  if (teamPill) {
    const workingTeams = state.teams.filter((tm) => tm.status === "working").length;
    const readyTeams = state.teams.filter((tm) => tm.is_ready).length;
    teamPill.classList.remove("has-free", "all-busy");
    if (workingTeams > 0) {
      teamPill.textContent = `${workingTeams} working · ${readyTeams} ready`;
      teamPill.classList.add(readyTeams > 0 ? "has-free" : "all-busy");
    } else if (state.teams.length > 0) {
      teamPill.textContent = `${readyTeams} ready`;
      if (readyTeams > 0) teamPill.classList.add("has-free");
    } else {
      teamPill.textContent = "0";
    }
  }

  const freeCount = state.agents.filter((a) => a.is_free).length;
  const workingCount = state.agents.filter((a) => a.status === "working").length;
  const pill = document.getElementById("nav-agent-pill");
  pill.classList.remove("has-free", "all-busy");
  if (workingCount > 0) {
    pill.textContent = `${workingCount} busy · ${freeCount} free`;
    pill.classList.add(freeCount > 0 ? "has-free" : "all-busy");
  } else {
    pill.textContent = `${freeCount} free`;
    if (freeCount > 0) pill.classList.add("has-free");
  }
}

function renderOrchestratorButton() {
  const dot = document.getElementById("orch-dot");
  const label = document.getElementById("orch-label");
  if (state.orchestrator.paused) {
    dot.className = "dot dot-amber";
    label.textContent = "Auto-Dispatch PAUSED";
  } else {
    dot.className = "dot dot-green";
    label.textContent = "Auto-Dispatch ON";
  }
}

function renderProjectSelects() {
  const boardSel = document.getElementById("board-project-select");
  const prevBoard = state.selectedProjectId;
  boardSel.innerHTML =
    `<option value="all">All Projects (${state.projects.length})</option>` +
    state.projects
      .map(
        (p) =>
          `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}${p.active === false ? " [Benched]" : ""}</option>`
      )
      .join("");
  if (prevBoard === "all" || state.projects.some((p) => p.id === prevBoard)) {
    boardSel.value = prevBoard;
  } else {
    state.selectedProjectId = "all";
    boardSel.value = "all";
  }

  const taskSel = document.getElementById("task-project-id");
  const prevTaskProj = taskSel.value;
  taskSel.innerHTML = state.projects
    .map(
      (p) =>
        `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}${p.active === false ? " [Benched]" : ""}</option>`
    )
    .join("");
  if (prevTaskProj && state.projects.some((p) => p.id === prevTaskProj)) {
    taskSel.value = prevTaskProj;
  } else if (state.selectedProjectId !== "all") {
    taskSel.value = state.selectedProjectId;
  }
}

function renderBoardProjectGitBar() {
  const bar = document.getElementById("board-project-git-bar");
  const emptyBanner = document.getElementById("board-empty-projects");
  emptyBanner.classList.toggle("hidden", state.projects.length > 0 && state.agents.length > 0);

  if (state.selectedProjectId === "all") {
    const activeCnt = state.projects.filter((p) => p.active !== false).length;
    const benchedCnt = state.projects.length - activeCnt;
    bar.innerHTML = `<span class="chip">${activeCnt} active${benchedCnt > 0 ? ` · ${benchedCnt} benched` : ""}</span>`;
    return;
  }
  const proj = state.projects.find((p) => p.id === state.selectedProjectId);
  if (!proj) {
    bar.innerHTML = "";
    return;
  }
  const git = proj.git_status || {};
  const isActiveProj = proj.active !== false;
  const chips = [
    `<span class="project-status-pill ${isActiveProj ? "active" : "benched"}">${isActiveProj ? "Active" : "On Bench"}</span>`,
  ];
  if (git.current_branch) {
    chips.push(`<span class="chip chip-branch">git:${escapeHtml(git.current_branch)}</span>`);
  }
  if (git.head_commit) {
    chips.push(`<span class="chip">#${escapeHtml(git.head_commit)}</span>`);
  }
  if (git.dirty_files && git.dirty_files.length > 0) {
    chips.push(`<span class="chip chip-dirty">${git.dirty_files.length} changed</span>`);
  }
  if (proj.test_command) {
    chips.push(`<span class="chip chip-test">test: ${escapeHtml(proj.test_command)}</span>`);
  }
  chips.push(
    `<button class="btn btn-ghost btn-xs" id="btn-board-toggle-project" data-toggle-project="${escapeHtml(proj.id)}">${isActiveProj ? "Bench Project" : "Activate Project"}</button>`
  );
  bar.innerHTML = chips.join("");
  const toggleBtn = document.getElementById("btn-board-toggle-project");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => toggleProjectActive(proj.id));
  }
}

function renderMiniAgentStrip() {
  const strip = document.getElementById("mini-agent-strip");
  if (state.agents.length === 0) {
    strip.innerHTML = `<span class="mini-agent-chip">No agents configured</span>`;
    return;
  }
  strip.innerHTML = state.agents
    .slice(0, 4)
    .map((a) => {
      const cls = a.status === "working" ? "working" : a.is_free ? "idle" : "";
      const dot = a.status === "working" ? `<span class="pulse-dot"></span>` : `<span class="dot ${a.is_free ? "dot-green" : ""}"></span>`;
      const label =
        a.status === "working"
          ? `${escapeHtml(a.name)}: ${escapeHtml(a.current_activity)}`
          : `${escapeHtml(a.name)} (${a.is_free ? "free" : a.status})`;
      return `<span class="mini-agent-chip ${cls}">${dot}<span class="ellipsis">${label}</span></span>`;
    })
    .join("");
}

const LANE_STATUS_META = {
  backlog:    { label: "Backlog",    cls: "st-backlog",    pulse: false },
  todo:       { label: "Queued",     cls: "st-todo",       pulse: false },
  processing: { label: "Working",    cls: "st-processing", pulse: true },
  testing:    { label: "Testing",    cls: "st-testing",    pulse: true },
  done:       { label: "Completed",  cls: "st-done",       pulse: false },
  failed:     { label: "Failed",     cls: "st-failed",     pulse: false },
};

function renderBoard() {
  const visibleTasks =
    state.selectedProjectId === "all"
      ? state.tasks
      : state.tasks.filter((t) => t.project_id === state.selectedProjectId);

  for (const lane of LANES) {
    const laneTasks = visibleTasks.filter((t) => t.lane === lane);
    const laneEl = document.querySelector(`.kanban-lane[data-lane="${lane}"]`);
    const countEl = document.querySelector(`[data-count-lane="${lane}"]`);
    const container = document.querySelector(`[data-cards-lane="${lane}"]`);
    if (countEl) countEl.textContent = laneTasks.length;
    if (laneEl) {
      const hasActive = (lane === "processing" || lane === "testing") && laneTasks.length > 0;
      laneEl.classList.toggle("lane-active", hasActive);
    }
    if (!container) continue;

    if (laneTasks.length === 0) {
      container.innerHTML = `<div class="muted" style="font-size:12px;text-align:center;padding:18px 6px;opacity:.55;">No tasks</div>`;
      continue;
    }

    container.innerHTML = laneTasks.map((t) => renderTaskCardHtml(t)).join("");
  }

  // Bind card clicks and drag events
  document.querySelectorAll(".task-card").forEach((card) => {
    const tid = card.dataset.taskId;
    card.addEventListener("click", (e) => {
      if (e.target.closest("[data-retry-task], [data-resume-task], [data-restart-task]")) return;
      openTaskDetail(tid);
    });
    card.addEventListener("dragstart", () => {
      state.draggedTaskId = tid;
      card.classList.add("dragging");
    });
    card.addEventListener("dragend", () => {
      state.draggedTaskId = null;
      card.classList.remove("dragging");
      document.querySelectorAll(".kanban-lane.drag-over").forEach((l) => l.classList.remove("drag-over"));
    });
  });

  document.querySelectorAll("[data-retry-task]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await retryTask(btn.dataset.retryTask);
    });
  });

  document.querySelectorAll("[data-resume-task]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await controlTaskRun(btn.dataset.resumeTask, "resume");
    });
  });

  document.querySelectorAll("[data-restart-task]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await controlTaskRun(btn.dataset.restartTask, "restart");
    });
  });
}

function renderTaskCardHtml(t) {
  const isActive = t.lane === "processing" || t.lane === "testing";
  const isProjectBenched = t.project_active === false;
  const statusMeta = LANE_STATUS_META[t.lane] || { label: t.lane, cls: "st-backlog", pulse: false };
  const elapsed = isActive && t.started_at ? formatElapsed(t.started_at) : "";
  const pulseInfo = isActive
    ? computePulseInfo(t.assigned_agent_heartbeat || t.started_at, t.assigned_agent_pulse_count)
    : null;
  const isStalled = pulseInfo && pulseInfo.level === "stalled";
  const isSlow = pulseInfo && pulseInfo.level === "slow";

  const agentHtml = t.assigned_team_name
    ? `<span class="team-pill">${isActive ? '<span class="pulse-dot"></span>' : ""}Team: ${escapeHtml(t.assigned_team_name)}</span>`
    : t.assigned_agent_name
    ? `<span class="agent-pill">${isActive ? '<span class="pulse-dot"></span>' : ""}${escapeHtml(t.assigned_agent_name)}</span>`
    : t.preferred_team_name
    ? `<span class="team-pill" style="opacity:.75;">Target: ${escapeHtml(t.preferred_team_name)}</span>`
    : `<span class="unassigned-tag">${isProjectBenched && t.lane === "todo" ? "Paused (Benched)" : "Unassigned"}</span>`;

  const statusPillLabel = isStalled
    ? "Stalled"
    : isProjectBenched && t.lane === "todo"
    ? "On Bench"
    : statusMeta.label;
  const statusPillCls = isStalled
    ? "st-failed"
    : isProjectBenched && t.lane === "todo"
    ? "st-backlog"
    : statusMeta.cls;

  const statusPillHtml = `
    <span class="task-status-badge ${statusPillCls}">
      ${statusMeta.pulse ? '<span class="pulse-dot"></span>' : ""}
      ${escapeHtml(statusPillLabel)}${elapsed ? ` · <span data-elapsed-start="${escapeHtml(t.started_at)}">${elapsed}</span>` : ""}
    </span>
  `;

  const liveActivityText =
    t.assigned_agent_activity ||
    (t.lane === "testing" ? "Running verification & tests..." : "Agent working on task...");

  const pulseStripHtml = isActive
    ? renderPulseStripHtml(t.assigned_agent_heartbeat || t.started_at, t.assigned_agent_pulse_count)
    : "";

  const planHtml = renderPlanChecklistHtml(t.plan);

  const liveActivityHtml = isActive
    ? `<div class="task-live-activity ${t.lane === "testing" ? "is-testing" : ""}"><span class="pulse-dot" style="margin-top:4px;flex-shrink:0;"></span><span>${escapeHtml(liveActivityText)}</span></div>`
    : "";

  const recoveryBarHtml =
    isActive && (isStalled || isSlow)
      ? `
        <div class="recovery-bar ${isSlow ? "is-quiet" : ""}">
          <span style="font-size:11px;font-weight:600;color:${isStalled ? "#fecaca" : "#fde68a"};">
            ${isStalled ? "Agent idle too long" : "Quiet for a while"}
          </span>
          <div class="recovery-bar-actions">
            <button class="btn btn-warn btn-xs" data-resume-task="${escapeHtml(t.id)}" title="Continue from existing files">Resume</button>
            <button class="btn btn-danger btn-xs" data-restart-task="${escapeHtml(t.id)}" title="Restart from scratch">Restart</button>
          </div>
        </div>
      `
      : "";

  const errHtml =
    t.lane === "failed" && t.error_message
      ? `<div class="task-card-error">${escapeHtml(t.error_message)}</div>`
      : "";

  const retryBtn =
    t.lane === "failed"
      ? `<button class="btn btn-secondary btn-xs" data-retry-task="${escapeHtml(t.id)}">Retry</button>`
      : t.branch_name
      ? `<span class="chip" style="padding:1px 6px;font-size:10px;max-width:110px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(t.branch_name)}">${escapeHtml(t.branch_name)}</span>`
      : "";

  return `
    <article class="task-card ${isActive ? `is-active is-${escapeHtml(t.lane)}` : ""} ${isStalled ? "is-stalled" : ""} ${isProjectBenched && !isActive ? "is-benched" : ""}" draggable="true" data-task-id="${escapeHtml(t.id)}">
      <div class="task-card-top">
        ${statusPillHtml}
        <span class="priority-badge prio-${escapeHtml(t.priority)}">${escapeHtml(t.priority)}</span>
      </div>
      <div class="task-title">${escapeHtml(t.title)}</div>
      <div class="task-project-line" title="${escapeHtml(t.project_name)}">${escapeHtml(t.project_name)}${isProjectBenched ? " · Benched" : ""}</div>
      ${t.description ? `<div class="task-desc">${escapeHtml(t.description)}</div>` : ""}
      ${pulseStripHtml}
      ${planHtml}
      ${liveActivityHtml}
      ${recoveryBarHtml}
      ${errHtml}
      <div class="task-card-footer">
        ${agentHtml}
        ${retryBtn}
      </div>
    </article>
  `;
}

// ==================== PROJECTS VIEW ====================

function renderProjectsView() {
  const grid = document.getElementById("projects-grid");
  if (state.projects.length === 0) {
    grid.innerHTML = `<div class="empty-banner"><div><h3>No projects yet</h3><p>Create a project to initialize or attach a Git repository workspace.</p></div></div>`;
    return;
  }

  grid.innerHTML = state.projects
    .map((p) => {
      const git = p.git_status || {};
      const counts = p.task_counts || {};
      const total = Object.values(counts).reduce((a, b) => a + b, 0);
      const ci = p.ci_config || {};
      const isActiveProj = p.active !== false;
      return `
        <div class="project-card ${isActiveProj ? "" : "is-benched"}">
          <div class="project-card-head">
            <div>
              <h3 style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                ${escapeHtml(p.name)}
                <span class="project-status-pill ${isActiveProj ? "active" : "benched"}">
                  ${isActiveProj ? "Active" : "On Bench"}
                </span>
              </h3>
              <p class="muted">${escapeHtml(p.description || "No description")}</p>
            </div>
            <span class="chip chip-branch">${escapeHtml(git.current_branch || p.default_branch)}</span>
          </div>

          <div class="repo-box">
            <div class="repo-row"><span>Path</span><span title="${escapeHtml(p.repo_path)}">${escapeHtml(p.repo_path)}</span></div>
            <div class="repo-row"><span>HEAD</span><span>${git.head_commit ? `#${escapeHtml(git.head_commit)} — ${escapeHtml(git.head_message)}` : "No commits yet"}</span></div>
            <div class="repo-row"><span>Test Cmd</span><span>${escapeHtml(p.test_command || "Not configured")}</span></div>
            <div class="repo-row"><span>CI / Git</span><span>branch:${ci.create_task_branch ? "on" : "off"} · commit:${ci.auto_commit ? "auto" : "manual"} · ci:${escapeHtml(ci.ci_provider || "none")}</span></div>
          </div>

          <div class="task-counts-strip">
            <span class="count-pill">Total: ${total}</span>
            <span class="count-pill">To Do: ${counts.todo || 0}</span>
            <span class="count-pill">Processing: ${counts.processing || 0}</span>
            <span class="count-pill">Testing: ${counts.testing || 0}</span>
            <span class="count-pill">Done: ${counts.done || 0}</span>
          </div>

          <div class="card-actions">
            <div style="display:flex;gap:6px;">
              <button class="btn btn-primary btn-sm" data-open-project-board="${escapeHtml(p.id)}">Open Board</button>
              <button class="btn ${isActiveProj ? "btn-secondary" : "btn-warn"} btn-sm" data-toggle-project="${escapeHtml(p.id)}">
                ${isActiveProj ? "Bench" : "Activate"}
              </button>
            </div>
            <div style="display:flex;gap:6px;">
              <button class="btn btn-ghost btn-sm" data-edit-project="${escapeHtml(p.id)}">Edit</button>
              <button class="btn btn-danger btn-sm" data-delete-project="${escapeHtml(p.id)}">Delete</button>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll("[data-open-project-board]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedProjectId = btn.dataset.openProjectBoard;
      switchView("board");
      renderProjectSelects();
      renderBoardProjectGitBar();
      renderBoard();
    });
  });

  grid.querySelectorAll("[data-toggle-project]").forEach((btn) => {
    btn.addEventListener("click", () => toggleProjectActive(btn.dataset.toggleProject));
  });

  grid.querySelectorAll("[data-edit-project]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const proj = state.projects.find((p) => p.id === btn.dataset.editProject);
      if (proj) openProjectModal(proj);
    });
  });

  grid.querySelectorAll("[data-delete-project]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const proj = state.projects.find((p) => p.id === btn.dataset.deleteProject);
      if (!proj || !confirm(`Delete project "${proj.name}" and all its Kanban tasks? (Local repo files on disk will NOT be deleted.)`)) return;
      try {
        await api(`/api/projects/${proj.id}`, { method: "DELETE" });
        showToast(`Deleted project ${proj.name}`);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

// ==================== AGENT TEAMS VIEW ====================

const TEAM_MODE_LABELS = {
  parallel_swarm: "Parallel Swarm",
  lead_delegate: "Lead Delegate",
  pipeline: "Pipeline",
};

function renderTeamsView() {
  const totalEl = document.getElementById("stat-total-teams");
  if (!totalEl) return;

  const total = state.teams.length;
  const ready = state.teams.filter((tm) => tm.is_ready).length;
  const working = state.teams.filter((tm) => tm.status === "working").length;
  const completed = state.teams.reduce((acc, tm) => acc + (tm.tasks_completed || 0), 0);

  totalEl.textContent = total;
  document.getElementById("stat-ready-teams").textContent = ready;
  document.getElementById("stat-working-teams").textContent = working;
  document.getElementById("stat-team-completed").textContent = completed;

  const grid = document.getElementById("teams-grid");
  if (state.teams.length === 0) {
    grid.innerHTML = `
      <div class="empty-banner">
        <div>
          <h3>No Agent Teams configured yet</h3>
          <p>Group 2 or more local agents into an <strong>Agent Team</strong> so they break tasks into subtasks, work in parallel, share a live Team Board, and help each other.</p>
        </div>
        <button class="btn btn-primary" id="btn-empty-create-team">+ Create Agent Team</button>
      </div>
    `;
    const btn = document.getElementById("btn-empty-create-team");
    if (btn) btn.addEventListener("click", () => openTeamModal(null));
    return;
  }

  grid.innerHTML = state.teams
    .map((tm) => {
      const isWorking = tm.status === "working";
      const badgeClass = isWorking
        ? "working"
        : tm.is_ready
        ? "free"
        : !tm.enabled
        ? "paused"
        : "paused";
      const badgeLabel = isWorking
        ? "Working"
        : tm.is_ready
        ? `Ready (${tm.free_member_count} free)`
        : !tm.enabled
        ? "Paused"
        : "Waiting for Members";

      const modeLabel = TEAM_MODE_LABELS[tm.coordination_mode] || tm.coordination_mode;

      const taskRow =
        isWorking && tm.current_task_id
          ? `
            <div class="telemetry-task-link">
              <button class="telemetry-task-btn" data-inspect-team-task="${escapeHtml(tm.current_task_id)}">
                [${escapeHtml(tm.current_project_name || "Project")}] ${escapeHtml(tm.current_task_title || "Active Task")}
              </button>
              <span class="chip">${escapeHtml(tm.current_task_lane || "processing")}</span>
            </div>
          `
          : `<div class="telemetry-task-link"><span class="muted">Assigned Task: None</span><span class="chip">${escapeHtml(modeLabel)} · max ${tm.max_parallel} parallel</span></div>`;

      const members = Array.isArray(tm.members) ? tm.members : [];
      const rosterHtml =
        members.length === 0
          ? `<div class="muted" style="font-size:12px;">No agents assigned yet — click Edit to compose this team.</div>`
          : members
              .map((m) => {
                const mWorking = m.status === "working";
                const dotHtml = mWorking
                  ? `<span class="pulse-dot" style="color:var(--amber);"></span>`
                  : `<span class="dot ${m.is_free ? "dot-green" : ""}"></span>`;
                return `
                  <div class="team-member-row ${mWorking ? "is-working" : ""}">
                    <div class="team-member-main">
                      ${dotHtml}
                      <strong>${escapeHtml(m.agent_name)}</strong>
                      ${m.is_lead ? '<span class="team-lead-star" title="Team Lead">&#9733; Lead</span>' : ""}
                      <span class="role-tag">${escapeHtml(m.team_role)}</span>
                    </div>
                    <span class="team-member-activity" title="${escapeHtml(mWorking ? m.current_activity : `${m.provider}/${m.model_name}`)}">
                      ${escapeHtml(mWorking ? m.current_activity : m.model_name)}
                    </span>
                  </div>
                `;
              })
              .join("");

      return `
        <div class="agent-card status-${escapeHtml(tm.status)}">
          <div class="agent-card-head">
            <div class="agent-name-wrap">
              <h3>${escapeHtml(tm.name)}</h3>
              <span class="role-tag">${escapeHtml(tm.description || `${modeLabel} team`)}</span>
            </div>
            <span class="status-badge ${badgeClass}">
              ${isWorking ? '<span class="pulse-dot"></span>' : ""}
              ${badgeLabel}
            </span>
          </div>

          <div class="live-telemetry-box ${isWorking ? "active" : ""}">
            ${taskRow}
            <div class="telemetry-activity ${isWorking ? "" : "idle-text"}">
              ${isWorking ? "&rsaquo; " : ""}${escapeHtml(tm.current_activity || "Waiting for tasks")}
            </div>
          </div>

          <div class="team-roster">${rosterHtml}</div>

          <div class="agent-metrics-bar">
            <span>Members: <strong>${members.length}</strong></span>
            <span>Completed: <strong>${tm.tasks_completed}</strong></span>
            <span>Failed: <strong>${tm.tasks_failed}</strong></span>
            <span>Mode: <strong>${escapeHtml(modeLabel)}</strong></span>
          </div>

          <div class="card-actions">
            <button class="btn btn-secondary btn-sm" data-toggle-team="${escapeHtml(tm.id)}">
              ${tm.enabled ? "Pause Team" : "Enable Team"}
            </button>
            <div style="display:flex;gap:6px;">
              <button class="btn btn-ghost btn-sm" data-edit-team="${escapeHtml(tm.id)}">Edit Composition</button>
              <button class="btn btn-danger btn-sm" data-delete-team="${escapeHtml(tm.id)}" ${isWorking ? "disabled" : ""}>Delete</button>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll("[data-inspect-team-task]").forEach((btn) => {
    btn.addEventListener("click", () => openTaskDetail(btn.dataset.inspectTeamTask));
  });

  grid.querySelectorAll("[data-toggle-team]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const updated = await api(`/api/teams/${btn.dataset.toggleTeam}/toggle`, { method: "POST" });
        upsertById(state.teams, updated);
        renderAll();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  grid.querySelectorAll("[data-edit-team]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tm = state.teams.find((x) => x.id === btn.dataset.editTeam);
      if (tm) openTeamModal(tm);
    });
  });

  grid.querySelectorAll("[data-delete-team]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tm = state.teams.find((x) => x.id === btn.dataset.deleteTeam);
      if (!tm || !confirm(`Delete Agent Team "${tm.name}"? (Individual agents will NOT be deleted.)`)) return;
      try {
        await api(`/api/teams/${tm.id}`, { method: "DELETE" });
        state.teams = state.teams.filter((x) => x.id !== tm.id);
        renderAll();
        showToast(`Deleted team ${tm.name}`);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

function openTeamModal(team = null) {
  document.getElementById("modal-team-title").textContent = team
    ? `Edit Agent Team: ${team.name}`
    : "Create Agent Team";
  document.getElementById("team-id").value = team ? team.id : "";
  document.getElementById("team-name").value = team ? team.name : "";
  document.getElementById("team-description").value = team ? team.description : "";
  document.getElementById("team-coordination-mode").value = team ? team.coordination_mode : "parallel_swarm";
  document.getElementById("team-max-parallel").value = team ? team.max_parallel : 3;
  document.getElementById("team-shared-instructions").value = team ? team.shared_instructions : "";
  document.getElementById("team-enabled").checked = team ? team.enabled : true;

  const existingByAgent = new Map();
  if (team && Array.isArray(team.members)) {
    team.members.forEach((m, idx) => {
      existingByAgent.set(m.agent_id, { team_role: m.team_role, position: idx });
    });
  }

  // Order existing members first (preserving team order), then unselected agents
  const orderedAgents = [...state.agents].sort((a, b) => {
    const pa = existingByAgent.has(a.id) ? existingByAgent.get(a.id).position : 9999;
    const pb = existingByAgent.has(b.id) ? existingByAgent.get(b.id).position : 9999;
    return pa - pb;
  });

  state.teamComposerRows = orderedAgents.map((a) => ({
    agent_id: a.id,
    agent_name: a.name,
    model_label: `${a.provider}/${a.model_name}`,
    selected: existingByAgent.has(a.id),
    team_role: existingByAgent.has(a.id) ? existingByAgent.get(a.id).team_role : a.role,
  }));
  state.teamComposerLeadId = team?.lead_agent_id || (state.teamComposerRows.find((r) => r.selected)?.agent_id ?? null);

  renderTeamComposer();
  openModal("modal-team");
}

function renderTeamComposer() {
  const container = document.getElementById("team-member-composer");
  if (!container) return;
  if (state.teamComposerRows.length === 0) {
    container.innerHTML = `<div class="muted" style="font-size:12px;">No local agents exist yet. Create at least one agent in the <strong>Agents</strong> tab first.</div>`;
    return;
  }

  container.innerHTML = state.teamComposerRows
    .map(
      (row, idx) => `
      <div class="composer-row ${row.selected ? "selected" : ""}">
        <input type="checkbox" data-comp-toggle="${idx}" ${row.selected ? "checked" : ""} />
        <div class="composer-agent-info">
          <strong>${escapeHtml(row.agent_name)}</strong>
          <span>${escapeHtml(row.model_label)}</span>
        </div>
        <input type="text" data-comp-role="${idx}" value="${escapeHtml(row.team_role)}" placeholder="Team role (e.g. Frontend)" ${row.selected ? "" : "disabled"} />
        <label class="composer-lead-label" title="Designate as Team Lead">
          <input type="radio" name="team-lead-radio" data-comp-lead="${escapeHtml(row.agent_id)}" ${state.teamComposerLeadId === row.agent_id && row.selected ? "checked" : ""} ${row.selected ? "" : "disabled"} />
          Lead
        </label>
        <div class="composer-order-btns">
          <button type="button" class="btn btn-ghost btn-xs" data-comp-up="${idx}" ${idx === 0 ? "disabled" : ""}>&uarr;</button>
          <button type="button" class="btn btn-ghost btn-xs" data-comp-down="${idx}" ${idx === state.teamComposerRows.length - 1 ? "disabled" : ""}>&darr;</button>
        </div>
      </div>
    `
    )
    .join("");

  container.querySelectorAll("[data-comp-toggle]").forEach((cb) => {
    cb.addEventListener("change", () => {
      const i = parseInt(cb.dataset.compToggle, 10);
      state.teamComposerRows[i].selected = cb.checked;
      if (cb.checked && !state.teamComposerLeadId) {
        state.teamComposerLeadId = state.teamComposerRows[i].agent_id;
      } else if (!cb.checked && state.teamComposerLeadId === state.teamComposerRows[i].agent_id) {
        const nextSel = state.teamComposerRows.find((r) => r.selected);
        state.teamComposerLeadId = nextSel ? nextSel.agent_id : null;
      }
      renderTeamComposer();
    });
  });

  container.querySelectorAll("[data-comp-role]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const i = parseInt(inp.dataset.compRole, 10);
      state.teamComposerRows[i].team_role = inp.value;
    });
  });

  container.querySelectorAll("[data-comp-lead]").forEach((rad) => {
    rad.addEventListener("change", () => {
      if (rad.checked) state.teamComposerLeadId = rad.dataset.compLead;
    });
  });

  container.querySelectorAll("[data-comp-up]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = parseInt(btn.dataset.compUp, 10);
      if (i > 0) {
        [state.teamComposerRows[i - 1], state.teamComposerRows[i]] = [
          state.teamComposerRows[i],
          state.teamComposerRows[i - 1],
        ];
        renderTeamComposer();
      }
    });
  });

  container.querySelectorAll("[data-comp-down]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = parseInt(btn.dataset.compDown, 10);
      if (i < state.teamComposerRows.length - 1) {
        [state.teamComposerRows[i + 1], state.teamComposerRows[i]] = [
          state.teamComposerRows[i],
          state.teamComposerRows[i + 1],
        ];
        renderTeamComposer();
      }
    });
  });
}

// ==================== AGENT MANAGEMENT VIEW ====================

function renderAgentStats() {
  const total = state.agents.length;
  const free = state.agents.filter((a) => a.is_free).length;
  const working = state.agents.filter((a) => a.status === "working").length;
  const queued = state.tasks.filter(
    (t) => t.lane === "todo" && !t.assigned_agent_id && t.project_active !== false
  ).length;
  const completed = state.agents.reduce((acc, a) => acc + (a.tasks_completed || 0), 0);

  document.getElementById("stat-total-agents").textContent = total;
  document.getElementById("stat-free-agents").textContent = free;
  document.getElementById("stat-working-agents").textContent = working;
  document.getElementById("stat-queued-tasks").textContent = queued;
  document.getElementById("stat-completed-tasks").textContent = completed;
}

function renderAgentsView() {
  renderAgentStats();
  const grid = document.getElementById("agents-grid");
  if (state.agents.length === 0) {
    grid.innerHTML = `<div class="empty-banner"><div><h3>No local agents configured</h3><p>Add an agent connected to your local Ollama, llama.cpp, vLLM, or MLX-LM server so tasks in <strong>To Do</strong> are automatically picked up.</p></div><button class="btn btn-primary" id="btn-empty-add-agent">+ Add Local Agent</button></div>`;
    const btn = document.getElementById("btn-empty-add-agent");
    if (btn) btn.addEventListener("click", () => openAgentModal(null));
    return;
  }

  grid.innerHTML = state.agents
    .map((a) => {
      const isWorking = a.status === "working";
      const pulseInfo = isWorking ? computePulseInfo(a.last_heartbeat, a.pulse_count) : null;
      const isStalled = pulseInfo && pulseInfo.level === "stalled";
      const badgeClass = isStalled
        ? "error"
        : isWorking
        ? "working"
        : a.is_free
        ? "free"
        : a.status === "error"
        ? "error"
        : "paused";
      const badgeLabel = isStalled
        ? "Stalled (Hung)"
        : isWorking
        ? "Working"
        : a.is_free
        ? "Free (Idle)"
        : a.status === "paused"
        ? "Paused"
        : "Error";
      const elapsed = isWorking && a.current_run_started_at ? formatElapsed(a.current_run_started_at) : "";

      const taskRow = isWorking && a.current_task_id
        ? `
          <div class="telemetry-task-link">
            <button class="telemetry-task-btn" data-inspect-task="${escapeHtml(a.current_task_id)}">
              [${escapeHtml(a.current_project_name || "Project")}] ${escapeHtml(a.current_task_title || "Active Task")}
            </button>
            <span class="chip">${escapeHtml(a.current_task_lane || "processing")} · <span data-elapsed-start="${escapeHtml(a.current_run_started_at || "")}">${elapsed}</span></span>
          </div>
        `
        : `<div class="telemetry-task-link"><span class="muted">Assigned Task: None</span><span class="muted">Heartbeat: ${formatAgo(a.last_heartbeat)}</span></div>`;

      const pulseStripHtml = isWorking ? renderPulseStripHtml(a.last_heartbeat, a.pulse_count) : "";

      const workingControlsHtml = isWorking
        ? `
          <div class="recovery-bar ${isStalled ? "" : "is-quiet"}" style="margin-bottom:0;">
            <span style="font-size:11px;font-weight:600;color:${isStalled ? "#fecaca" : "#fde68a"};">
              ${isStalled ? "No pulse — agent appears hung" : "Active run controls"}
            </span>
            <div class="recovery-bar-actions">
              <button class="btn btn-warn btn-xs" data-resume-agent="${escapeHtml(a.id)}" title="Cancel current wait and continue from existing files">Resume Work</button>
              <button class="btn btn-danger btn-xs" data-restart-agent="${escapeHtml(a.id)}" title="Cancel run and restart task from scratch">Restart Task</button>
            </div>
          </div>
        `
        : "";

      const errBanner = a.last_error
        ? `<div class="agent-error-banner">Last error: ${escapeHtml(a.last_error)}</div>`
        : "";

      return `
        <div class="agent-card status-${escapeHtml(a.status)} ${isStalled ? "is-stalled" : ""}">
          <div class="agent-card-head">
            <div class="agent-name-wrap">
              <h3>${escapeHtml(a.name)}</h3>
              <span class="role-tag">${escapeHtml(a.role)}</span>
            </div>
            <span class="status-badge ${badgeClass}">
              ${isWorking ? '<span class="pulse-dot"></span>' : ""}
              ${badgeLabel}
            </span>
          </div>

          <div class="live-telemetry-box ${isWorking ? "active" : ""}">
            ${taskRow}
            ${pulseStripHtml}
            <div class="telemetry-activity ${isWorking ? "" : "idle-text"}">
              ${isWorking ? "&rsaquo; " : ""}${escapeHtml(a.current_activity || "Waiting for tasks")}
            </div>
            ${workingControlsHtml}
          </div>

          ${errBanner}

          <div class="agent-meta-grid">
            <div class="meta-item">
              <span>Inference Provider</span>
              <strong>${escapeHtml(a.provider)}</strong>
            </div>
            <div class="meta-item">
              <span>Model</span>
              <strong title="${escapeHtml(a.model_name)}">${escapeHtml(a.model_name)}</strong>
            </div>
            <div class="meta-item">
              <span>Endpoint</span>
              <strong title="${escapeHtml(a.base_url)}">${escapeHtml(a.base_url)}</strong>
            </div>
            <div class="meta-item">
              <span>Deep Agent Backend</span>
              <strong>${a.allow_shell ? "LocalShell + FS" : "Filesystem Only"} · max ${a.max_steps}</strong>
            </div>
          </div>

          <div class="agent-metrics-bar">
            <span>Completed: <strong>${a.tasks_completed}</strong></span>
            <span>Failed: <strong>${a.tasks_failed}</strong></span>
            <span>Total Runs: <strong>${a.total_runs}</strong></span>
            <span>Temp: <strong>${a.temperature}</strong></span>
          </div>

          <div class="card-actions">
            <button class="btn btn-secondary btn-sm" data-toggle-agent="${escapeHtml(a.id)}">
              ${a.enabled ? "Pause Agent" : "Enable Agent"}
            </button>
            <div style="display:flex;gap:6px;">
              <button class="btn btn-ghost btn-sm" data-probe-agent="${escapeHtml(a.id)}">Ping</button>
              <button class="btn btn-ghost btn-sm" data-edit-agent="${escapeHtml(a.id)}">Edit</button>
              <button class="btn btn-danger btn-sm" data-delete-agent="${escapeHtml(a.id)}" ${isWorking ? "disabled" : ""}>Delete</button>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll("[data-inspect-task]").forEach((btn) => {
    btn.addEventListener("click", () => openTaskDetail(btn.dataset.inspectTask));
  });

  grid.querySelectorAll("[data-resume-agent]").forEach((btn) => {
    btn.addEventListener("click", () => controlAgentRun(btn.dataset.resumeAgent, "resume"));
  });

  grid.querySelectorAll("[data-restart-agent]").forEach((btn) => {
    btn.addEventListener("click", () => controlAgentRun(btn.dataset.restartAgent, "restart"));
  });

  grid.querySelectorAll("[data-toggle-agent]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/agents/${btn.dataset.toggleAgent}/toggle`, { method: "POST" });
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  grid.querySelectorAll("[data-probe-agent]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ag = state.agents.find((a) => a.id === btn.dataset.probeAgent);
      if (!ag) return;
      btn.textContent = "...";
      try {
        const res = await api("/api/agents/probe", {
          method: "POST",
          body: JSON.stringify({ provider: ag.provider, base_url: ag.base_url }),
        });
        showToast(
          res.reachable
            ? `${ag.name}: ${res.detail} (${res.latency_ms}ms)`
            : `${ag.name}: ${res.detail}`,
          res.reachable ? "success" : "error"
        );
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btn.textContent = "Ping";
      }
    });
  });

  grid.querySelectorAll("[data-edit-agent]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ag = state.agents.find((a) => a.id === btn.dataset.editAgent);
      if (ag) openAgentModal(ag);
    });
  });

  grid.querySelectorAll("[data-delete-agent]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ag = state.agents.find((a) => a.id === btn.dataset.deleteAgent);
      if (!ag || !confirm(`Remove agent "${ag.name}" from the pool?`)) return;
      try {
        await api(`/api/agents/${ag.id}`, { method: "DELETE" });
        showToast(`Removed agent ${ag.name}`);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

// Live elapsed & pulse silence ticker (updates every second and promotes quiet/stalled states)
setInterval(() => {
  document.querySelectorAll("[data-elapsed-start]").forEach((el) => {
    const start = el.getAttribute("data-elapsed-start");
    if (start) el.textContent = formatElapsed(start);
  });

  let needsRerender = false;
  document.querySelectorAll("[data-pulse-heartbeat]").forEach((strip) => {
    const hb = strip.getAttribute("data-pulse-heartbeat");
    const count = strip.getAttribute("data-pulse-count");
    if (!hb) return;
    const info = computePulseInfo(hb, count);
    const agoEl = strip.querySelector(".pulse-ago");
    if (agoEl) agoEl.textContent = info.agoText;

    const expectedClass = `pulse-${info.level}`;
    if (!strip.classList.contains(expectedClass)) {
      // Crossed a threshold (pulsing -> slow -> stalled); re-render to reveal recovery buttons
      needsRerender = true;
    }
  });

  if (needsRerender) {
    renderBoard();
    renderAgentsView();
  }
}, 1000);

// ==================== MODALS & FORMS ====================

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
  if (id === "modal-task-detail") {
    state.openTaskId = null;
    state.openTaskLogs = [];
  }
}

function openProjectModal(project = null) {
  document.getElementById("modal-project-title").textContent = project
    ? `Edit Project: ${project.name}`
    : "New Project (Git Repository)";
  document.getElementById("project-id").value = project ? project.id : "";
  document.getElementById("project-name").value = project ? project.name : "";
  document.getElementById("project-description").value = project ? project.description : "";
  const pathInput = document.getElementById("project-repo-path");
  pathInput.value = project ? project.repo_path : "";
  pathInput.disabled = Boolean(project);
  document.getElementById("project-branch").value = project ? project.default_branch : "main";
  document.getElementById("project-repo-url").value = project ? project.repo_url : "";
  document.getElementById("project-test-cmd").value = project ? project.test_command : "";

  const ci = project?.ci_config || { create_task_branch: true, auto_commit: false, ci_provider: "none", webhook_url: "" };
  document.getElementById("project-active").checked = project ? project.active !== false : true;
  document.getElementById("project-create-branch").checked = ci.create_task_branch !== false;
  document.getElementById("project-auto-commit").checked = Boolean(ci.auto_commit);
  document.getElementById("project-ci-provider").value = ci.ci_provider || "none";
  document.getElementById("project-ci-webhook").value = ci.webhook_url || "";

  openModal("modal-project");
}

function openAgentModal(agent = null) {
  document.getElementById("modal-agent-title").textContent = agent
    ? `Edit Agent: ${agent.name}`
    : "Add Local Inference Agent";
  document.getElementById("agent-id").value = agent ? agent.id : "";
  document.getElementById("agent-name").value = agent ? agent.name : "";
  document.getElementById("agent-role").value = agent ? agent.role : "Software Engineer";
  const provider = agent ? agent.provider : "ollama";
  document.getElementById("agent-provider").value = provider;
  document.getElementById("agent-base-url").value =
    agent ? agent.base_url : (state.providerDefaults[provider]?.base_url || "http://localhost:11434");
  document.getElementById("agent-model-name").value =
    agent ? agent.model_name : (state.providerDefaults[provider]?.default_model || "");
  document.getElementById("agent-api-key").value = "";
  document.getElementById("agent-temperature").value = agent ? agent.temperature : 0.2;
  document.getElementById("agent-max-steps").value = agent ? agent.max_steps : 60;
  document.getElementById("agent-system-prompt").value = agent ? agent.system_prompt : "";
  document.getElementById("agent-allow-shell").checked = agent ? agent.allow_shell : true;
  document.getElementById("agent-enabled").checked = agent ? agent.enabled : true;

  const probeResult = document.getElementById("probe-result");
  probeResult.textContent = "Click to check server health and load models.";
  probeResult.className = "probe-result";
  document.getElementById("discovered-models").classList.add("hidden");
  document.getElementById("discovered-models").innerHTML = "";

  openModal("modal-agent");
}

async function openTaskDetail(taskId) {
  const task = state.tasks.find((t) => t.id === taskId);
  if (!task) return;
  state.openTaskId = taskId;
  state.openTaskTeamMessages = [];
  renderTaskDetailModal(task);
  openModal("modal-task-detail");

  try {
    const [logs, teamMsgs] = await Promise.all([
      api(`/api/tasks/${taskId}/logs`),
      api(`/api/tasks/${taskId}/team-messages`),
    ]);
    state.openTaskLogs = logs;
    state.openTaskTeamMessages = teamMsgs;
    renderTaskDetailLogs();
    renderTaskDetailTeamMessages();
  } catch (err) {
    showToast(`Failed to load task logs: ${err.message}`, "error");
  }
}

function renderTaskDetailTeamMessages() {
  const wrap = document.getElementById("detail-team-messages-wrap");
  const feed = document.getElementById("detail-team-messages");
  const countEl = document.getElementById("detail-team-msg-count");
  if (!wrap || !feed) return;

  if (!state.openTaskTeamMessages || state.openTaskTeamMessages.length === 0) {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  countEl.textContent = `${state.openTaskTeamMessages.length} message${state.openTaskTeamMessages.length === 1 ? "" : "s"}`;
  feed.innerHTML = state.openTaskTeamMessages
    .map(
      (m) => `
      <div class="team-msg-item mtype-${escapeHtml(m.message_type)}">
        <div class="team-msg-head">
          <span>
            <strong>${escapeHtml(m.from_agent_name)}</strong>${m.to_agent_name ? ` &rarr; <strong>${escapeHtml(m.to_agent_name)}</strong>` : ""}
            <span class="chip" style="margin-left:5px;padding:1px 6px;font-size:9.5px;">${escapeHtml(m.message_type.replace("_", " "))}</span>
          </span>
          <span>${formatTime(m.created_at)}</span>
        </div>
        <div class="team-msg-body">${escapeHtml(m.content)}</div>
      </div>
    `
    )
    .join("");
  feed.scrollTop = feed.scrollHeight;
}

function renderTaskDetailModal(task) {
  document.getElementById("detail-title").textContent = task.title;
  document.getElementById("detail-badges").innerHTML = `
    <span class="priority-badge prio-${escapeHtml(task.priority)}">${escapeHtml(task.priority)}</span>
    <span class="chip">${escapeHtml(task.lane.toUpperCase())}</span>
    <span class="chip">${escapeHtml(task.project_name)}</span>
  `;

  const metaItems = [];
  if (task.assigned_team_name) {
    metaItems.push(`<span class="team-pill">Team: ${escapeHtml(task.assigned_team_name)}</span>`);
  }
  if (task.assigned_agent_name) {
    metaItems.push(`<span class="agent-pill">${task.assigned_team_name ? "Lead" : "Agent"}: ${escapeHtml(task.assigned_agent_name)}</span>`);
  }
  if (task.branch_name) {
    metaItems.push(`<span class="chip chip-branch">Branch: ${escapeHtml(task.branch_name)}</span>`);
  }
  metaItems.push(`<span class="chip">Created: ${formatTime(task.created_at)}</span>`);
  if (task.started_at) metaItems.push(`<span class="chip">Started: ${formatTime(task.started_at)}</span>`);
  if (task.completed_at) metaItems.push(`<span class="chip">Finished: ${formatTime(task.completed_at)}</span>`);
  const isActive = task.lane === "processing" || task.lane === "testing";
  if (isActive) {
    const pInfo = computePulseInfo(
      task.assigned_agent_heartbeat || task.started_at,
      task.assigned_agent_pulse_count
    );
    metaItems.push(
      `<span class="chip">Pulse: ${escapeHtml(pInfo.label)} (${pInfo.agoText} · ${pInfo.pulseCount} pulses)</span>`
    );
  }
  document.getElementById("detail-meta").innerHTML = metaItems.join("");

  document.getElementById("btn-detail-resume").classList.toggle("hidden", !isActive);
  document.getElementById("btn-detail-restart").classList.toggle("hidden", !isActive);
  document.getElementById("btn-detail-retry").classList.toggle("hidden", isActive);

  document.getElementById("detail-description").textContent =
    task.description || "(No additional task description provided.)";

  const planWrap = document.getElementById("detail-plan-wrap");
  const plan = Array.isArray(task.plan) ? task.plan : [];
  if (plan.length > 0) {
    planWrap.classList.remove("hidden");
    const done = plan.filter((s) => s.status === "completed").length;
    document.getElementById("detail-plan-progress").textContent = `${done} / ${plan.length} done`;
    const iconFor = (st) => (st === "completed" ? "&#10003;" : st === "in_progress" ? "&#9679;" : st === "failed" ? "!" : "");
    document.getElementById("detail-plan-list").innerHTML = plan
      .map(
        (s) => `
        <div class="detail-plan-row plan-item status-${escapeHtml(s.status || "pending")}">
          <div style="display:flex;align-items:flex-start;gap:8px;">
            <span class="plan-icon">${iconFor(s.status)}</span>
            <div>
              <span class="plan-title">${s.step}. ${s.assignee ? `<span class="plan-assignee-tag">${escapeHtml(s.assignee)}</span>` : ""}${escapeHtml(s.title)}</span>
              ${s.note ? `<span class="detail-plan-note">${escapeHtml(s.note)}</span>` : ""}
            </div>
          </div>
          <span class="chip" style="font-size:10px;">${escapeHtml((s.status || "pending").replace("_", " "))}</span>
        </div>
      `
      )
      .join("");
  } else {
    planWrap.classList.add("hidden");
  }

  const sumWrap = document.getElementById("detail-summary-wrap");
  if (task.result_summary) {
    sumWrap.classList.remove("hidden");
    document.getElementById("detail-summary").textContent = task.result_summary;
  } else {
    sumWrap.classList.add("hidden");
  }

  const errWrap = document.getElementById("detail-error-wrap");
  if (task.error_message) {
    errWrap.classList.remove("hidden");
    document.getElementById("detail-error").textContent = task.error_message;
  } else {
    errWrap.classList.add("hidden");
  }

  document.getElementById("detail-lane-select").value = task.lane;
}

function renderTaskDetailLogs() {
  const container = document.getElementById("detail-logs");
  document.getElementById("detail-log-count").textContent = `${state.openTaskLogs.length} entries`;
  if (state.openTaskLogs.length === 0) {
    container.innerHTML = `<span class="muted">No execution logs yet.</span>`;
    return;
  }
  container.innerHTML = state.openTaskLogs
    .map(
      (l) => `
      <div class="log-line">
        <span class="log-time">${formatTime(l.created_at)}</span>
        <span class="log-lvl lvl-${escapeHtml(l.level)}">${escapeHtml(l.level)}</span>
        <span class="log-msg">${l.agent_name ? `[${escapeHtml(l.agent_name)}] ` : ""}${escapeHtml(l.message)}</span>
      </div>
    `
    )
    .join("");
  container.scrollTop = container.scrollHeight;
}

async function toggleProjectActive(projectId) {
  try {
    const updated = await api(`/api/projects/${projectId}/toggle`, { method: "POST" });
    upsertById(state.projects, updated);
    state.tasks.forEach((t) => {
      if (t.project_id === projectId) {
        t.project_active = updated.active;
      }
    });
    renderAll();
    showToast(
      updated.active
        ? `Project "${updated.name}" activated — agents can now pick up its tasks.`
        : `Project "${updated.name}" placed on bench — agents will skip its queued tasks.`,
      "success"
    );
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function retryTask(taskId) {
  try {
    const updated = await api(`/api/tasks/${taskId}/retry`, { method: "POST" });
    upsertById(state.tasks, updated);
    renderHeaderCounts();
    renderBoard();
    renderAgentStats();
    showToast("Task requeued to To Do for agent pickup.", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function controlTaskRun(taskId, mode) {
  try {
    const res = await api(`/api/tasks/${taskId}/${mode}`, { method: "POST" });
    if (res?.task) upsertById(state.tasks, res.task);
    if (res?.agent) upsertById(state.agents, res.agent);
    renderAll();
    if (state.openTaskId === taskId && res?.task) {
      renderTaskDetailModal(res.task);
    }
    showToast(
      mode === "resume"
        ? "Resuming task from existing workspace files."
        : "Restarting task from scratch.",
      "success"
    );
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function controlAgentRun(agentId, mode) {
  try {
    const res = await api(`/api/agents/${agentId}/${mode}`, { method: "POST" });
    if (res?.task) upsertById(state.tasks, res.task);
    if (res?.agent) upsertById(state.agents, res.agent);
    renderAll();
    showToast(
      mode === "resume"
        ? "Resuming agent work from existing progress."
        : "Restarting agent's task from scratch.",
      "success"
    );
  } catch (err) {
    showToast(err.message, "error");
  }
}

// ==================== NAVIGATION & EVENT BINDINGS ====================

function switchView(viewName) {
  state.view = viewName;
  document.querySelectorAll(".nav-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.view === viewName);
  });
  document.querySelectorAll(".view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${viewName}`);
  });
}

function bindEvents() {
  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });

  document.getElementById("mini-agent-strip").addEventListener("click", () => switchView("agents"));

  document.getElementById("board-project-select").addEventListener("change", (e) => {
    state.selectedProjectId = e.target.value;
    renderBoardProjectGitBar();
    renderBoard();
  });

  // Close modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal(backdrop.id);
    });
  });

  // Open modals
  const openNewTask = () => {
    if (state.projects.length === 0) {
      showToast("Create a project first before adding tasks.", "error");
      openProjectModal(null);
      return;
    }
    renderProjectSelects();
    renderTeamSelects();
    document.getElementById("form-task").reset();
    if (state.selectedProjectId !== "all") {
      document.getElementById("task-project-id").value = state.selectedProjectId;
    }
    openModal("modal-task");
  };

  document.getElementById("btn-open-new-task").addEventListener("click", openNewTask);
  document.getElementById("btn-open-new-project").addEventListener("click", () => openProjectModal(null));
  document.getElementById("btn-board-new-project").addEventListener("click", () => openProjectModal(null));
  document.getElementById("btn-cta-project").addEventListener("click", () => openProjectModal(null));
  document.getElementById("btn-cta-agent").addEventListener("click", () => {
    switchView("agents");
    openAgentModal(null);
  });
  document.getElementById("btn-open-new-agent").addEventListener("click", () => openAgentModal(null));
  document.getElementById("btn-open-new-team").addEventListener("click", () => openTeamModal(null));

  const btnTeamsDispatch = document.getElementById("btn-teams-dispatch-now");
  if (btnTeamsDispatch) {
    btnTeamsDispatch.addEventListener("click", async () => {
      try {
        state.orchestrator = await api("/api/orchestrator/dispatch", { method: "POST" });
        renderAgentStats();
        showToast("Dispatch cycle triggered.");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  // Orchestrator controls
  document.getElementById("btn-toggle-orchestrator").addEventListener("click", async () => {
    try {
      const endpoint = state.orchestrator.paused ? "/api/orchestrator/resume" : "/api/orchestrator/pause";
      state.orchestrator = await api(endpoint, { method: "POST" });
      renderOrchestratorButton();
      showToast(state.orchestrator.paused ? "Auto-dispatch paused." : "Auto-dispatch resumed.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("btn-dispatch-now").addEventListener("click", async () => {
    try {
      state.orchestrator = await api("/api/orchestrator/dispatch", { method: "POST" });
      renderAgentStats();
      showToast("Dispatch cycle triggered.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Provider change auto-fills default URL
  document.getElementById("agent-provider").addEventListener("change", (e) => {
    const prov = e.target.value;
    const def = state.providerDefaults[prov];
    if (def) {
      document.getElementById("agent-base-url").value = def.base_url;
      if (!document.getElementById("agent-id").value) {
        document.getElementById("agent-model-name").value = def.default_model;
      }
    }
  });

  // Probe local inference server
  document.getElementById("btn-probe-provider").addEventListener("click", async () => {
    const provider = document.getElementById("agent-provider").value;
    const base_url = document.getElementById("agent-base-url").value;
    const api_key = document.getElementById("agent-api-key").value;
    const resEl = document.getElementById("probe-result");
    const modelsEl = document.getElementById("discovered-models");

    resEl.textContent = "Probing local server...";
    resEl.className = "probe-result";
    modelsEl.classList.add("hidden");

    try {
      const res = await api("/api/agents/probe", {
        method: "POST",
        body: JSON.stringify({ provider, base_url, api_key }),
      });
      resEl.textContent = `${res.detail}${res.latency_ms ? ` (${res.latency_ms}ms)` : ""}`;
      resEl.classList.add(res.reachable ? "ok" : "err");
      if (res.models && res.models.length > 0) {
        modelsEl.innerHTML = res.models
          .map((m) => `<button type="button" class="model-chip" data-pick-model="${escapeHtml(m)}">${escapeHtml(m)}</button>`)
          .join("");
        modelsEl.classList.remove("hidden");
        modelsEl.querySelectorAll("[data-pick-model]").forEach((chip) => {
          chip.addEventListener("click", () => {
            document.getElementById("agent-model-name").value = chip.dataset.pickModel;
          });
        });
      }
    } catch (err) {
      resEl.textContent = err.message;
      resEl.classList.add("err");
    }
  });

  // Submit Project Form
  document.getElementById("form-project").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pid = document.getElementById("project-id").value;
    const payload = {
      name: document.getElementById("project-name").value,
      description: document.getElementById("project-description").value,
      repo_url: document.getElementById("project-repo-url").value,
      default_branch: document.getElementById("project-branch").value || "main",
      test_command: document.getElementById("project-test-cmd").value,
      active: document.getElementById("project-active").checked,
      ci_config: {
        create_task_branch: document.getElementById("project-create-branch").checked,
        auto_commit: document.getElementById("project-auto-commit").checked,
        ci_provider: document.getElementById("project-ci-provider").value,
        webhook_url: document.getElementById("project-ci-webhook").value,
      },
    };
    if (!pid) {
      payload.repo_path = document.getElementById("project-repo-path").value;
    }

    try {
      if (pid) {
        const updated = await api(`/api/projects/${pid}`, { method: "PATCH", body: JSON.stringify(payload) });
        upsertById(state.projects, updated);
        renderAll();
        showToast("Project updated.", "success");
      } else {
        const created = await api("/api/projects", { method: "POST", body: JSON.stringify(payload) });
        upsertById(state.projects, created);
        state.selectedProjectId = created.id;
        renderAll();
        showToast(`Project "${created.name}" ready.`, "success");
      }
      closeModal("modal-project");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Submit Task Form
  document.getElementById("form-task").addEventListener("submit", async (e) => {
    e.preventDefault();
    const prefTeam = document.getElementById("task-preferred-team").value;
    const payload = {
      project_id: document.getElementById("task-project-id").value,
      title: document.getElementById("task-title").value,
      description: document.getElementById("task-description").value,
      lane: document.getElementById("task-lane").value,
      priority: document.getElementById("task-priority").value,
      preferred_team_id: prefTeam || null,
    };
    try {
      const created = await api("/api/tasks", { method: "POST", body: JSON.stringify(payload) });
      // Only insert from POST response if SSE hasn't already pushed a newer state (e.g. processing)
      if (!state.tasks.some((t) => t.id === created.id)) {
        upsertById(state.tasks, created);
      }
      // Make sure the newly created task's project is visible on the board
      if (state.selectedProjectId !== "all" && state.selectedProjectId !== created.project_id) {
        state.selectedProjectId = created.project_id;
        renderProjectSelects();
        renderBoardProjectGitBar();
      }
      renderHeaderCounts();
      renderBoard();
      renderAgentStats();
      closeModal("modal-task");
      showToast(`Created task "${created.title}".`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Submit Agent Form
  document.getElementById("form-agent").addEventListener("submit", async (e) => {
    e.preventDefault();
    const aid = document.getElementById("agent-id").value;
    const payload = {
      name: document.getElementById("agent-name").value,
      role: document.getElementById("agent-role").value,
      provider: document.getElementById("agent-provider").value,
      base_url: document.getElementById("agent-base-url").value,
      model_name: document.getElementById("agent-model-name").value,
      system_prompt: document.getElementById("agent-system-prompt").value,
      temperature: parseFloat(document.getElementById("agent-temperature").value || "0.2"),
      max_steps: parseInt(document.getElementById("agent-max-steps").value || "60", 10),
      allow_shell: document.getElementById("agent-allow-shell").checked,
      enabled: document.getElementById("agent-enabled").checked,
    };
    const apiKey = document.getElementById("agent-api-key").value;
    if (apiKey || !aid) payload.api_key = apiKey;

    try {
      if (aid) {
        const updated = await api(`/api/agents/${aid}`, { method: "PATCH", body: JSON.stringify(payload) });
        upsertById(state.agents, updated);
        renderAll();
        showToast("Agent updated.", "success");
      } else {
        const created = await api("/api/agents", { method: "POST", body: JSON.stringify(payload) });
        upsertById(state.agents, created);
        renderAll();
        showToast(`Agent "${created.name}" added to pool.`, "success");
      }
      closeModal("modal-agent");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Submit Team Form
  document.getElementById("form-team").addEventListener("submit", async (e) => {
    e.preventDefault();
    const tid = document.getElementById("team-id").value;
    const selectedMembers = state.teamComposerRows
      .filter((r) => r.selected)
      .map((r, idx) => ({
        agent_id: r.agent_id,
        team_role: r.team_role,
        position: idx,
      }));

    if (selectedMembers.length === 0) {
      showToast("Select at least one agent for the team.", "error");
      return;
    }

    const payload = {
      name: document.getElementById("team-name").value,
      description: document.getElementById("team-description").value,
      coordination_mode: document.getElementById("team-coordination-mode").value,
      max_parallel: parseInt(document.getElementById("team-max-parallel").value || "3", 10),
      shared_instructions: document.getElementById("team-shared-instructions").value,
      enabled: document.getElementById("team-enabled").checked,
      lead_agent_id: state.teamComposerLeadId,
      members: selectedMembers,
    };

    try {
      if (tid) {
        const updated = await api(`/api/teams/${tid}`, { method: "PATCH", body: JSON.stringify(payload) });
        upsertById(state.teams, updated);
        renderAll();
        showToast(`Updated team "${updated.name}".`, "success");
      } else {
        const created = await api("/api/teams", { method: "POST", body: JSON.stringify(payload) });
        upsertById(state.teams, created);
        renderAll();
        showToast(`Created Agent Team "${created.name}" (${selectedMembers.length} member(s)).`, "success");
      }
      closeModal("modal-team");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Task detail actions
  document.getElementById("detail-lane-select").addEventListener("change", async (e) => {
    if (!state.openTaskId) return;
    try {
      const updated = await api(`/api/tasks/${state.openTaskId}`, {
        method: "PATCH",
        body: JSON.stringify({ lane: e.target.value }),
      });
      upsertById(state.tasks, updated);
      renderBoard();
      renderTaskDetailModal(updated);
      showToast(`Moved task to ${e.target.value}.`);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("btn-detail-resume").addEventListener("click", async () => {
    if (state.openTaskId) await controlTaskRun(state.openTaskId, "resume");
  });

  document.getElementById("btn-detail-restart").addEventListener("click", async () => {
    if (state.openTaskId) await controlTaskRun(state.openTaskId, "restart");
  });

  document.getElementById("btn-detail-retry").addEventListener("click", async () => {
    if (state.openTaskId) await retryTask(state.openTaskId);
  });

  document.getElementById("btn-detail-delete").addEventListener("click", async () => {
    if (!state.openTaskId || !confirm("Delete this task?")) return;
    try {
      const delId = state.openTaskId;
      await api(`/api/tasks/${delId}`, { method: "DELETE" });
      state.tasks = state.tasks.filter((t) => t.id !== delId);
      renderHeaderCounts();
      renderBoard();
      renderAgentStats();
      closeModal("modal-task-detail");
      showToast("Task deleted.");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Drag & drop across Kanban lanes
  document.querySelectorAll(".kanban-lane").forEach((laneEl) => {
    const targetLane = laneEl.dataset.lane;
    laneEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      laneEl.classList.add("drag-over");
    });
    laneEl.addEventListener("dragleave", () => {
      laneEl.classList.remove("drag-over");
    });
    laneEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      laneEl.classList.remove("drag-over");
      const tid = state.draggedTaskId;
      if (!tid) return;
      const existing = state.tasks.find((t) => t.id === tid);
      if (!existing || existing.lane === targetLane) return;
      try {
        const updated = await api(`/api/tasks/${tid}`, {
          method: "PATCH",
          body: JSON.stringify({ lane: targetLane }),
        });
        upsertById(state.tasks, updated);
        renderBoard();
        renderAgentStats();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  // Re-sync when user returns to browser tab
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      loadInitialData();
    }
  });

  // Safety-net sync only while SSE is disconnected
  setInterval(() => {
    if (!sseConnected) {
      loadInitialData();
    }
  }, 3000);
}

// Boot
document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  loadInitialData();
  connectSSE();
});
