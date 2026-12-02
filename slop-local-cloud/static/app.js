/* LocalCloud EC2 Frontend */

const state = {
  systemInfo: null,
  instances: [],
  images: [],
  keyPairs: [],
  securityGroups: [],
  selectedInstanceId: null,
  activeView: "instances",
  activeDetailTab: "overview",
  consoleWs: null,
  consoleInstanceId: null,
  lastCreatedKey: null,
};

// ---------------- API Helper ----------------

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : `HTTP ${res.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function toast(message, type = "info") {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatBytes(bytes) {
  if (!bytes) return "--";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function formatDate(iso) {
  if (!iso) return "--";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

function parseTagsText(text) {
  const tags = {};
  for (const rawLine of (text || "").split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;
    const idx = line.indexOf("=");
    if (idx === -1) {
      tags[line] = "";
    } else {
      const k = line.slice(0, idx).trim();
      const v = line.slice(idx + 1).trim();
      if (k) tags[k] = v;
    }
  }
  return tags;
}

function formatTagsText(tags) {
  return Object.entries(tags || {})
    .map(([k, v]) => `${k}=${v}`)
    .join("\n");
}

function stripAnsi(text) {
  // Strip common ANSI CSI/OSC escape sequences for clean display in <pre>
  return text
    .replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b\][^\x07]*\x07/g, "")
    .replace(/\r/g, "");
}

// ---------------- Data Refresh ----------------

async function refreshAll() {
  try {
    const includeTerminated = document.getElementById("showTerminatedToggle").checked;
    const [sysInfo, instances, images, keyPairs, sgs] = await Promise.all([
      api("/api/system/info"),
      api(`/api/instances?include_terminated=${includeTerminated}`),
      api("/api/images"),
      api("/api/key-pairs"),
      api("/api/security-groups"),
    ]);

    state.systemInfo = sysInfo;
    state.instances = instances;
    state.images = images;
    state.keyPairs = keyPairs;
    state.securityGroups = sgs;

    renderSystemInfo();
    renderInstancesTable();
    renderImagesTable();
    renderKeyPairsTable();
    renderSecurityGroups();

    if (state.selectedInstanceId) {
      const stillExists = state.instances.find((i) => i.id === state.selectedInstanceId);
      if (stillExists) {
        renderInstanceDetail(stillExists, { preserveEditForm: true });
      } else {
        closeInstanceDetail();
      }
    }
  } catch (err) {
    console.error("Refresh error:", err);
  }
}

function renderSystemInfo() {
  const info = state.systemInfo;
  if (!info) return;

  const kvmBadge = document.getElementById("kvmBadge");
  if (info.host.kvm_available) {
    kvmBadge.textContent = "KVM Accelerated";
    kvmBadge.className = "pill ok";
  } else {
    kvmBadge.textContent = "TCG Emulation (No KVM)";
    kvmBadge.className = "pill warn";
  }

  const bridgeBadge = document.getElementById("bridgeBadge");
  const bridges = info.host.bridges || [];
  if (bridges.length > 0) {
    const br = bridges.find((b) => b.name === info.host.default_bridge) || bridges[0];
    bridgeBadge.textContent = `Bridge: ${br.name} (${br.cidr || "no IPv4"})`;
    bridgeBadge.className = "pill ok";
  } else {
    bridgeBadge.textContent = "Network: User NAT";
    bridgeBadge.className = "pill";
  }

  document.getElementById("hostCpuRam").textContent =
    `Host: ${info.host.cpu_count} CPU / ${(info.host.memory_total_mb / 1024).toFixed(1)} GiB RAM`;
  document.getElementById("hostDisk").textContent = `Disk Free: ${info.host.disk_free_gb} GB`;

  document.getElementById("navInstancesCount").textContent = info.counts.total_active;
  document.getElementById("navImagesCount").textContent = info.counts.images_available;
  document.getElementById("navSgCount").textContent = info.counts.security_groups;
  document.getElementById("navKeysCount").textContent = info.counts.key_pairs;

  document.getElementById("kpiRunning").textContent = info.counts.running;
  document.getElementById("kpiStopped").textContent = info.counts.stopped;
  document.getElementById("kpiVcpus").textContent = info.running_allocation.vcpus;
  document.getElementById("kpiRam").textContent = `${info.running_allocation.memory_mb} MiB`;
}

// ---------------- Instances Table & Detail ----------------

function renderInstancesTable() {
  const tbody = document.getElementById("instancesTableBody");
  const q = (document.getElementById("instanceSearchInput").value || "").trim().toLowerCase();

  const filtered = state.instances.filter((inst) => {
    if (!q) return true;
    const hay = [
      inst.name,
      inst.id,
      inst.state,
      inst.image_name || inst.image_id,
      inst.instance_type,
      ...Object.entries(inst.tags || {}).map(([k, v]) => `${k}=${v}`),
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">No instances found. Click <strong>+ Launch Instance</strong> to create your first local VM.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((inst) => {
      const selectedClass = inst.id === state.selectedInstanceId ? "selected-row" : "";
      let netHtml = "";
      if (inst.network_mode === "bridge") {
        const ipLabel = inst.private_ip
          ? `<span class="mono" style="color:#7dd3fc;font-weight:600">${escapeHtml(inst.private_ip)}</span>`
          : inst.state === "running"
          ? `<span class="muted small">Waiting for DHCP...</span>`
          : `<span class="muted small">DHCP on start</span>`;
        netHtml = `<div>${ipLabel}</div><div class="muted small">bridge: ${escapeHtml(inst.bridge_name || "virbr0")}</div>`;
      } else {
        const portsHtml =
          (inst.port_mappings || [])
            .map(
              (p) =>
                `<span class="port-chip" title="${escapeHtml(p.description || "")}">:${p.host_port}&rarr;${p.guest_port}/${p.protocol}</span>`
            )
            .join("") || `<span class="muted small">None</span>`;
        netHtml = `<div>${portsHtml}</div><div class="muted small">user NAT</div>`;
      }

      const isRunning = inst.state === "running";
      const isStopped = inst.state === "stopped" || inst.state === "error";
      const isTerminated = inst.state === "terminated";

      return `
        <tr class="clickable ${selectedClass}" data-instance-id="${escapeHtml(inst.id)}">
          <td><strong>${escapeHtml(inst.name)}</strong></td>
          <td class="mono small">${escapeHtml(inst.id)}</td>
          <td><span class="state-badge state-${escapeHtml(inst.state)}">${escapeHtml(inst.state)}</span></td>
          <td class="small">
            <strong>${escapeHtml(inst.instance_type)}</strong>
            <div class="muted">${inst.vcpus} vCPU &middot; ${inst.memory_mb} MiB &middot; ${inst.disk_gb} GB</div>
          </td>
          <td class="small">${escapeHtml(inst.image_name || inst.image_id)}</td>
          <td>${netHtml}</td>
          <td onclick="event.stopPropagation()">
            <div class="action-group">
              ${
                !isTerminated && isStopped
                  ? `<button class="btn btn-success btn-sm" onclick="instanceAction('${inst.id}', 'start')">Start</button>`
                  : ""
              }
              ${
                isRunning
                  ? `<button class="btn btn-secondary btn-sm" onclick="instanceAction('${inst.id}', 'stop')">Stop</button>`
                  : ""
              }
              ${
                !isTerminated
                  ? `<button class="btn btn-danger btn-sm" onclick="terminateInstancePrompt('${inst.id}', '${escapeHtml(inst.name)}')">Terminate</button>`
                  : `<button class="btn btn-ghost btn-sm" onclick="purgeInstance('${inst.id}')">Remove</button>`
              }
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-instance-id]").forEach((row) => {
    row.addEventListener("click", () => {
      const id = row.getAttribute("data-instance-id");
      selectInstance(id);
    });
  });
}

function selectInstance(instanceId) {
  const prevId = state.selectedInstanceId;
  state.selectedInstanceId = instanceId;
  if (prevId !== instanceId) {
    disconnectConsole();
    document.getElementById("consoleOutput").textContent = "";
  }
  const inst = state.instances.find((i) => i.id === instanceId);
  if (inst) {
    renderInstancesTable();
    renderInstanceDetail(inst, { preserveEditForm: false });
    if (state.activeDetailTab === "console") {
      loadBootLogs(instanceId);
    }
  }
}

function closeInstanceDetail() {
  state.selectedInstanceId = null;
  disconnectConsole();
  document.getElementById("instanceDetailPanel").classList.add("hidden");
  renderInstancesTable();
}

function renderInstanceDetail(inst, { preserveEditForm = false } = {}) {
  const panel = document.getElementById("instanceDetailPanel");
  panel.classList.remove("hidden");

  document.getElementById("detailName").textContent = inst.name;
  document.getElementById("detailId").textContent = inst.id;
  document.getElementById("detailStateBadge").innerHTML =
    `<span class="state-badge state-${escapeHtml(inst.state)}">${escapeHtml(inst.state)}</span>`;
  document.getElementById("detailSub").textContent =
    `${inst.instance_type} (${inst.vcpus} vCPU, ${inst.memory_mb} MiB RAM, ${inst.disk_gb} GB Disk) • AMI: ${inst.image_name || inst.image_id}`;

  const isRunning = inst.state === "running";
  const isStopped = inst.state === "stopped" || inst.state === "error";
  const isTerminated = inst.state === "terminated";

  document.getElementById("detailStartBtn").disabled = !isStopped || isTerminated;
  document.getElementById("detailStopBtn").disabled = !isRunning;
  document.getElementById("detailForceStopBtn").disabled = !isRunning;
  document.getElementById("detailRebootBtn").disabled = !isRunning;
  document.getElementById("detailTerminateBtn").disabled = isTerminated;

  const errBanner = document.getElementById("detailErrorBanner");
  if (inst.error_message) {
    errBanner.textContent = inst.error_message;
    errBanner.classList.remove("hidden");
  } else {
    errBanner.classList.add("hidden");
  }

  // Overview grid
  const netLabel =
    inst.network_mode === "bridge"
      ? `Bridge (${inst.bridge_name || "virbr0"})`
      : "User NAT (localhost)";
  const ipDisplay =
    inst.private_ip ||
    (inst.network_mode === "bridge" && inst.state === "running"
      ? "Waiting for DHCP lease..."
      : "--");

  const overviewItems = [
    ["Instance ID", inst.id],
    ["State", inst.state],
    ["Private IP", ipDisplay],
    ["Network Mode", netLabel],
    ["MAC Address", inst.mac_address || "--"],
    ["PID", inst.pid ?? "--"],
    ["Instance Type", inst.instance_type],
    ["Compute", `${inst.vcpus} vCPU / ${inst.memory_mb} MiB RAM`],
    ["Root Volume", `${inst.disk_gb} GB (qcow2 CoW)`],
    ["AMI", inst.image_name || inst.image_id],
    ["Default User", inst.default_user || "ubuntu"],
    ["Key Pair", inst.key_pair_name || "None"],
    ["Created", formatDate(inst.created_at)],
    ["Last Launched", formatDate(inst.launched_at)],
  ];
  document.getElementById("detailOverviewGrid").innerHTML = overviewItems
    .map(
      ([label, val]) => `
        <div class="info-item">
          <div class="info-label">${escapeHtml(label)}</div>
          <div class="info-val">${escapeHtml(val)}</div>
        </div>
      `
    )
    .join("");

  // SSH box
  const sshBox = document.getElementById("detailSshBox");
  if (inst.ssh_command && !isTerminated) {
    document.getElementById("detailSshCmd").textContent = inst.ssh_command;
    sshBox.classList.remove("hidden");
  } else if (inst.network_mode === "bridge" && isRunning && !inst.private_ip) {
    document.getElementById("detailSshCmd").textContent =
      "Waiting for VM to obtain an IP via DHCP (auto-refreshes every 3s)...";
    sshBox.classList.remove("hidden");
  } else {
    sshBox.classList.add("hidden");
  }

  // Tags
  const tagsEl = document.getElementById("detailTagsList");
  const tagEntries = Object.entries(inst.tags || {});
  tagsEl.innerHTML = tagEntries.length
    ? tagEntries
        .map(([k, v]) => `<span class="chip"><strong>${escapeHtml(k)}</strong>: ${escapeHtml(v)}</span>`)
        .join("")
    : `<span class="muted small">No tags</span>`;

  // Networking table
  const netSummary = document.getElementById("detailNetworkSummary");
  const portsBody = document.getElementById("detailPortsTableBody");
  if (inst.network_mode === "bridge") {
    netSummary.textContent = `Direct virtual bridge networking on ${inst.bridge_name || "virbr0"} (MAC ${inst.mac_address || "--"}). All VM ports are directly reachable at its Private IP from the host and other bridged VMs without localhost port forwarding.`;
    if (inst.private_ip) {
      portsBody.innerHTML = `
        <tr>
          <td class="mono">TCP</td>
          <td class="mono">${escapeHtml(inst.private_ip)}:22</td>
          <td class="mono">22</td>
          <td>Direct SSH (standard port 22)</td>
        </tr>
        <tr>
          <td class="mono">ALL</td>
          <td class="mono">${escapeHtml(inst.private_ip)}:&lt;port&gt;</td>
          <td class="mono">&lt;port&gt;</td>
          <td>Any listening guest service is directly reachable on the internal bridge network</td>
        </tr>
      `;
    } else {
      portsBody.innerHTML = `<tr><td colspan="4" class="empty-cell">Private IP will appear automatically once the VM acquires a DHCP lease on ${escapeHtml(inst.bridge_name || "virbr0")}.</td></tr>`;
    }
  } else {
    netSummary.textContent =
      "QEMU user-mode SLIRP networking forwards these host localhost ports into the guest VM (guest internal IP 10.0.2.15).";
    portsBody.innerHTML = (inst.port_mappings || []).length
      ? inst.port_mappings
          .map(
            (p) => `
            <tr>
              <td class="mono">${escapeHtml(p.protocol.toUpperCase())}</td>
              <td class="mono">127.0.0.1:${p.host_port}</td>
              <td class="mono">${p.guest_port}</td>
              <td>${escapeHtml(p.description || "--")}</td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="4" class="empty-cell">No forwarded ports configured.</td></tr>`;
  }

  // Populate Edit form only if not actively editing (or when first selected)
  if (!preserveEditForm) {
    populateEditForm(inst);
  }
  updateEditHardwareLock(inst);
}

function populateEditForm(inst) {
  document.getElementById("editName").value = inst.name;

  const typeSel = document.getElementById("editInstanceType");
  const types = state.systemInfo ? state.systemInfo.instance_types : [];
  typeSel.innerHTML = types
    .map((t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)} (${t.vcpus} vCPU, ${t.memory_mb} MiB)</option>`)
    .join("");
  typeSel.value = inst.instance_type;

  document.getElementById("editVcpus").value = inst.vcpus;
  document.getElementById("editMemory").value = inst.memory_mb;
  document.getElementById("editDisk").value = inst.disk_gb;
  document.getElementById("editDisk").min = inst.disk_gb;
  document.getElementById("editNetworkMode").value = inst.network_mode || "user";
  document.getElementById("editStaticIp").value = inst.static_ip || "";

  const sgSel = document.getElementById("editSecurityGroup");
  sgSel.innerHTML =
    `<option value="">None</option>` +
    state.securityGroups
      .map((sg) => `<option value="${escapeHtml(sg.id)}">${escapeHtml(sg.name)} (${sg.id})</option>`)
      .join("");
  sgSel.value = inst.security_group_id || "";

  document.getElementById("editTags").value = formatTagsText(inst.tags);
  document.getElementById("editUserData").value = inst.user_data || "";
}

function updateEditHardwareLock(inst) {
  const locked = inst.state !== "stopped";
  const notice = document.getElementById("editHardwareNotice");
  if (locked && inst.state !== "terminated") {
    notice.classList.remove("hidden");
  } else {
    notice.classList.add("hidden");
  }
  for (const id of [
    "editInstanceType",
    "editVcpus",
    "editMemory",
    "editDisk",
    "editNetworkMode",
    "editStaticIp",
    "editSecurityGroup",
    "editUserData",
  ]) {
    document.getElementById(id).disabled = locked;
  }
  document.getElementById("editName").disabled = inst.state === "terminated";
  document.getElementById("editTags").disabled = inst.state === "terminated";
}

// ---------------- Instance Actions ----------------

async function instanceAction(instanceId, action, query = "") {
  try {
    toast(`${action.toUpperCase()} requested for ${instanceId}...`, "info");
    await api(`/api/instances/${instanceId}/${action}${query}`, { method: "POST" });
    toast(`Instance ${instanceId}: ${action} complete`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
    await refreshAll();
  }
}

async function terminateInstancePrompt(instanceId, name) {
  if (!confirm(`Terminate instance "${name}" (${instanceId})?\n\nThis will stop the VM and permanently delete its root disk.`)) {
    return;
  }
  try {
    disconnectConsole();
    await api(`/api/instances/${instanceId}`, { method: "DELETE" });
    toast(`Instance ${name} (${instanceId}) terminated`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function purgeInstance(instanceId) {
  try {
    await api(`/api/instances/${instanceId}?purge=true`, { method: "DELETE" });
    toast(`Removed terminated record ${instanceId}`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ---------------- Serial Console & Logs ----------------

async function loadBootLogs(instanceId) {
  if (!instanceId) return;
  try {
    const data = await api(`/api/instances/${instanceId}/logs`);
    const out = document.getElementById("consoleOutput");
    out.textContent = stripAnsi(data.logs || "[No serial boot log output yet]");
    out.scrollTop = out.scrollHeight;
  } catch (err) {
    toast(err.message, "error");
  }
}

function connectConsole() {
  const id = state.selectedInstanceId;
  if (!id) return;
  disconnectConsole();

  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/api/instances/${id}/console`);
  state.consoleWs = ws;
  state.consoleInstanceId = id;

  const out = document.getElementById("consoleOutput");
  out.textContent = "";

  ws.onopen = () => {
    document.getElementById("consoleDot").classList.add("connected");
    document.getElementById("consoleStatusText").textContent = `Connected to ${id}`;
    document.getElementById("consoleConnectBtn").classList.add("hidden");
    document.getElementById("consoleDisconnectBtn").classList.remove("hidden");
    // Send a newline so login prompt appears immediately if VM already finished booting
    ws.send("\r");
  };

  ws.onmessage = (ev) => {
    out.textContent += stripAnsi(ev.data);
    if (out.textContent.length > 120000) {
      out.textContent = out.textContent.slice(-100000);
    }
    out.scrollTop = out.scrollHeight;
  };

  ws.onclose = () => {
    document.getElementById("consoleDot").classList.remove("connected");
    document.getElementById("consoleStatusText").textContent = "Disconnected";
    document.getElementById("consoleConnectBtn").classList.remove("hidden");
    document.getElementById("consoleDisconnectBtn").classList.add("hidden");
    state.consoleWs = null;
  };

  ws.onerror = () => {
    toast("Serial console WebSocket error", "error");
  };
}

function disconnectConsole() {
  if (state.consoleWs) {
    try {
      state.consoleWs.close();
    } catch {}
    state.consoleWs = null;
  }
  document.getElementById("consoleDot").classList.remove("connected");
  document.getElementById("consoleStatusText").textContent = "Disconnected";
  document.getElementById("consoleConnectBtn").classList.remove("hidden");
  document.getElementById("consoleDisconnectBtn").classList.add("hidden");
}

function sendConsoleData(text) {
  if (!state.consoleWs || state.consoleWs.readyState !== WebSocket.OPEN) {
    toast("Connect the live console first", "error");
    return;
  }
  state.consoleWs.send(text);
}

// ---------------- Images / AMIs ----------------

function renderImagesTable() {
  const tbody = document.getElementById("imagesTableBody");
  if (!state.images.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">No images registered.</td></tr>`;
    return;
  }

  tbody.innerHTML = state.images
    .map((img) => {
      const progressHtml =
        img.status === "downloading"
          ? `<div class="progress-bar"><div class="progress-fill" style="width:${img.download_progress}%"></div></div>
             <div class="muted small">${img.download_progress}% (${formatBytes(img.size_bytes)})</div>`
          : img.error_message
          ? `<div class="small" style="color:#fca5a5">${escapeHtml(img.error_message)}</div>`
          : "";

      return `
        <tr>
          <td>
            <strong>${escapeHtml(img.name)}</strong>
            <div class="muted small">${escapeHtml(img.description || "")}</div>
          </td>
          <td class="mono small">${escapeHtml(img.id)}</td>
          <td class="small">
            <span class="mono">${escapeHtml(img.format)}</span>
            <div class="muted">user: ${escapeHtml(img.default_user)}</div>
          </td>
          <td class="small">${formatBytes(img.size_bytes)}</td>
          <td>
            <span class="state-badge state-${escapeHtml(img.status)}">${escapeHtml(img.status.replace("_", " "))}</span>
            ${progressHtml}
          </td>
          <td>
            <div class="action-group">
              ${
                img.source_url && (img.status === "not_downloaded" || img.status === "error")
                  ? `<button class="btn btn-primary btn-sm" onclick="downloadImage('${img.id}')">Download</button>`
                  : ""
              }
              ${
                img.status === "available"
                  ? `<button class="btn btn-success btn-sm" onclick="openLaunchModal('${img.id}')">Launch VM</button>`
                  : ""
              }
              ${
                img.status === "available" || !img.is_builtin
                  ? `<button class="btn btn-danger btn-sm" onclick="deleteImage('${img.id}', ${img.is_builtin})">${img.is_builtin ? "Remove File" : "Delete"}</button>`
                  : ""
              }
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function downloadImage(imageId) {
  try {
    await api(`/api/images/${imageId}/download`, { method: "POST" });
    toast(`Started downloading ${imageId}...`, "info");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function deleteImage(imageId, isBuiltin) {
  const msg = isBuiltin
    ? `Delete the downloaded disk file for ${imageId}? You can re-download it later.`
    : `Delete image ${imageId}?`;
  if (!confirm(msg)) return;
  try {
    await api(`/api/images/${imageId}`, { method: "DELETE" });
    toast(`Removed ${imageId}`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ---------------- Key Pairs ----------------

function renderKeyPairsTable() {
  const tbody = document.getElementById("keyPairsTableBody");
  if (!state.keyPairs.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No SSH key pairs yet. Create or import one to SSH into your instances cleanly.</td></tr>`;
    return;
  }

  tbody.innerHTML = state.keyPairs
    .map(
      (kp) => `
      <tr>
        <td><strong>${escapeHtml(kp.name)}</strong></td>
        <td class="mono small">${escapeHtml(kp.id)}</td>
        <td class="mono small">${escapeHtml(kp.fingerprint)}</td>
        <td class="small muted">${formatDate(kp.created_at)}</td>
        <td>
          <button class="btn btn-danger btn-sm" onclick="deleteKeyPair('${kp.id}', '${escapeHtml(kp.name)}')">Delete</button>
        </td>
      </tr>
    `
    )
    .join("");
}

async function deleteKeyPair(keyId, name) {
  if (!confirm(`Delete key pair "${name}"? Existing running VMs keep their injected key.`)) return;
  try {
    await api(`/api/key-pairs/${keyId}`, { method: "DELETE" });
    toast(`Deleted key pair ${name}`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

function downloadPemFile(name, content) {
  const blob = new Blob([content], { type: "application/x-pem-file" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${name}.pem`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

// ---------------- Security Groups ----------------

function renderSecurityGroups() {
  const grid = document.getElementById("securityGroupsGrid");
  if (!state.securityGroups.length) {
    grid.innerHTML = `<div class="muted">No security groups found.</div>`;
    return;
  }

  grid.innerHTML = state.securityGroups
    .map((sg) => {
      const rulesHtml = (sg.rules || []).length
        ? sg.rules
            .map(
              (r) => `
              <tr>
                <td class="mono small">${escapeHtml(r.protocol.toUpperCase())}</td>
                <td class="mono small">${r.guest_port}</td>
                <td class="mono small">${r.host_port || "auto"}</td>
                <td class="small muted">${escapeHtml(r.description || "")}</td>
              </tr>
            `
            )
            .join("")
        : `<tr><td colspan="4" class="muted small">No port rules</td></tr>`;

      return `
        <div class="sg-card">
          <div class="sg-card-header">
            <div>
              <strong>${escapeHtml(sg.name)}</strong>
              <span class="mono small muted"> (${escapeHtml(sg.id)})</span>
              <div class="muted small">${escapeHtml(sg.description || "")}</div>
            </div>
            <div class="action-group">
              <button class="btn btn-secondary btn-sm" onclick="openEditSgModal('${sg.id}')">Edit</button>
              ${
                sg.id !== "sg-default"
                  ? `<button class="btn btn-danger btn-sm" onclick="deleteSecurityGroup('${sg.id}', '${escapeHtml(sg.name)}')">Delete</button>`
                  : ""
              }
            </div>
          </div>
          <table class="data-table">
            <thead>
              <tr><th>Proto</th><th>Guest</th><th>Host</th><th>Note</th></tr>
            </thead>
            <tbody>${rulesHtml}</tbody>
          </table>
        </div>
      `;
    })
    .join("");
}

function addSgRuleRow(rule = { protocol: "tcp", guest_port: 22, host_port: "", description: "" }) {
  const container = document.getElementById("sgRulesContainer");
  const row = document.createElement("div");
  row.className = "sg-rule-row";
  row.innerHTML = `
    <select class="input rule-proto">
      <option value="tcp" ${rule.protocol === "tcp" ? "selected" : ""}>TCP</option>
      <option value="udp" ${rule.protocol === "udp" ? "selected" : ""}>UDP</option>
    </select>
    <input type="number" class="input rule-guest" placeholder="Guest port" min="1" max="65535" value="${rule.guest_port ?? ""}" required />
    <input type="number" class="input rule-host" placeholder="Host (auto)" min="1024" max="65535" value="${rule.host_port ?? ""}" />
    <input type="text" class="input rule-desc" placeholder="Description" value="${escapeHtml(rule.description || "")}" />
    <button type="button" class="btn btn-ghost btn-sm" onclick="this.parentElement.remove()">&times;</button>
  `;
  container.appendChild(row);
}

function openCreateSgModal() {
  document.getElementById("sgModalTitle").textContent = "Create Security Group";
  document.getElementById("sgEditId").value = "";
  document.getElementById("sgName").value = "";
  document.getElementById("sgDesc").value = "";
  document.getElementById("sgRulesContainer").innerHTML = "";
  addSgRuleRow({ protocol: "tcp", guest_port: 22, host_port: "", description: "SSH" });
  openModal("sgModal");
}

function openEditSgModal(sgId) {
  const sg = state.securityGroups.find((s) => s.id === sgId);
  if (!sg) return;
  document.getElementById("sgModalTitle").textContent = `Edit Security Group (${sg.name})`;
  document.getElementById("sgEditId").value = sg.id;
  document.getElementById("sgName").value = sg.name;
  document.getElementById("sgDesc").value = sg.description || "";
  document.getElementById("sgRulesContainer").innerHTML = "";
  (sg.rules || []).forEach((r) => addSgRuleRow(r));
  openModal("sgModal");
}

async function deleteSecurityGroup(sgId, name) {
  if (!confirm(`Delete security group "${name}"?`)) return;
  try {
    await api(`/api/security-groups/${sgId}`, { method: "DELETE" });
    toast(`Deleted security group ${name}`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ---------------- Launch Modal ----------------

function openLaunchModal(preselectImageId = null) {
  const availableImages = state.images.filter((i) => i.status === "available");
  const imgSel = document.getElementById("launchImageId");
  const warn = document.getElementById("launchNoImagesWarning");
  const submitBtn = document.getElementById("launchSubmitBtn");

  if (!availableImages.length) {
    warn.classList.remove("hidden");
    imgSel.innerHTML = `<option value="">-- Download an AMI first --</option>`;
    submitBtn.disabled = true;
  } else {
    warn.classList.add("hidden");
    submitBtn.disabled = false;
    imgSel.innerHTML = availableImages
      .map((i) => `<option value="${escapeHtml(i.id)}">${escapeHtml(i.name)} (${i.id})</option>`)
      .join("");
    if (preselectImageId && availableImages.some((i) => i.id === preselectImageId)) {
      imgSel.value = preselectImageId;
    }
  }

  const typeSel = document.getElementById("launchInstanceType");
  const types = state.systemInfo ? state.systemInfo.instance_types : [];
  typeSel.innerHTML = types
    .map((t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)} (${t.vcpus} vCPU, ${t.memory_mb} MiB, ${t.default_disk_gb} GB)</option>`)
    .join("");
  typeSel.value = "t3.micro";
  applyLaunchPreset("t3.micro");

  const netSel = document.getElementById("launchNetworkMode");
  const bridges = (state.systemInfo && state.systemInfo.host.bridges) || [];
  let netOpts = "";
  for (const br of bridges) {
    netOpts += `<option value="bridge:${escapeHtml(br.name)}">Bridge: ${escapeHtml(br.name)} (${escapeHtml(br.cidr || "direct internal IP")})</option>`;
  }
  netOpts += `<option value="user:">User NAT (localhost port-forwarding)</option>`;
  netSel.innerHTML = netOpts;
  toggleLaunchNetworkFields();

  const kpSel = document.getElementById("launchKeyPairId");
  kpSel.innerHTML =
    `<option value="">None (use password or image default)</option>` +
    state.keyPairs.map((k) => `<option value="${escapeHtml(k.id)}">${escapeHtml(k.name)} (${k.id})</option>`).join("");

  const sgSel = document.getElementById("launchSgId");
  sgSel.innerHTML =
    `<option value="">None</option>` +
    state.securityGroups.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)} (${s.id})</option>`).join("");
  if (state.securityGroups.some((s) => s.id === "sg-default")) {
    sgSel.value = "sg-default";
  }

  document.getElementById("launchName").value = `vm-${Math.random().toString(36).slice(2, 6)}`;
  document.getElementById("launchStaticIp").value = "";
  document.getElementById("launchPassword").value = "";
  document.getElementById("launchExtraPorts").value = "";
  document.getElementById("launchUserData").value = "";
  document.getElementById("launchTags").value = "";
  document.getElementById("launchAutoStart").checked = true;

  openModal("launchModal");
}

function toggleLaunchNetworkFields() {
  const val = document.getElementById("launchNetworkMode").value || "";
  const isBridge = val.startsWith("bridge:");
  document.getElementById("launchStaticIpField").classList.toggle("hidden", !isBridge);
  document.getElementById("launchExtraPortsField").classList.toggle("hidden", isBridge);
}

function applyLaunchPreset(typeName) {
  const types = state.systemInfo ? state.systemInfo.instance_types : [];
  const preset = types.find((t) => t.name === typeName);
  if (!preset) return;
  document.getElementById("launchVcpus").value = preset.vcpus;
  document.getElementById("launchMemory").value = preset.memory_mb;
  document.getElementById("launchDisk").value = preset.default_disk_gb;
}

// ---------------- Modal Helpers ----------------

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

// ---------------- Event Wiring ----------------

function bindEvents() {
  // Sidebar navigation
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-view");
      state.activeView = target;
      document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${target}`));
    });
  });

  // Detail tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-tab");
      state.activeDetailTab = tab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".tab-content").forEach((c) => c.classList.toggle("active", c.id === `tab-${tab}`));
      if (tab === "console" && state.selectedInstanceId && !state.consoleWs) {
        loadBootLogs(state.selectedInstanceId);
      }
    });
  });

  // Close modal buttons
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
  });

  // Top controls
  document.getElementById("refreshInstancesBtn").addEventListener("click", refreshAll);
  document.getElementById("showTerminatedToggle").addEventListener("change", refreshAll);
  document.getElementById("instanceSearchInput").addEventListener("input", renderInstancesTable);
  document.getElementById("openLaunchModalBtn").addEventListener("click", () => openLaunchModal());

  // Detail panel actions
  document.getElementById("closeDetailBtn").addEventListener("click", closeInstanceDetail);
  document.getElementById("detailStartBtn").addEventListener("click", () => instanceAction(state.selectedInstanceId, "start"));
  document.getElementById("detailStopBtn").addEventListener("click", () => instanceAction(state.selectedInstanceId, "stop"));
  document.getElementById("detailForceStopBtn").addEventListener("click", () => instanceAction(state.selectedInstanceId, "stop", "?force=true"));
  document.getElementById("detailRebootBtn").addEventListener("click", () => instanceAction(state.selectedInstanceId, "reboot"));
  document.getElementById("detailTerminateBtn").addEventListener("click", () => {
    const inst = state.instances.find((i) => i.id === state.selectedInstanceId);
    if (inst) terminateInstancePrompt(inst.id, inst.name);
  });

  document.getElementById("copySshBtn").addEventListener("click", async () => {
    const cmd = document.getElementById("detailSshCmd").textContent;
    try {
      await navigator.clipboard.writeText(cmd);
      toast("SSH command copied to clipboard", "success");
    } catch {
      toast("Copy failed — select and copy manually", "error");
    }
  });

  // Instance type preset autofill
  document.getElementById("launchInstanceType").addEventListener("change", (e) => applyLaunchPreset(e.target.value));
  document.getElementById("launchNetworkMode").addEventListener("change", toggleLaunchNetworkFields);
  document.getElementById("editInstanceType").addEventListener("change", (e) => {
    const types = state.systemInfo ? state.systemInfo.instance_types : [];
    const preset = types.find((t) => t.name === e.target.value);
    if (preset) {
      document.getElementById("editVcpus").value = preset.vcpus;
      document.getElementById("editMemory").value = preset.memory_mb;
    }
  });

  // Launch Instance Submit
  document.getElementById("launchInstanceForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const netVal = document.getElementById("launchNetworkMode").value || "auto:";
    const [netMode, brName] = netVal.split(":");
    const extraPortsRaw = document.getElementById("launchExtraPorts").value.trim();
    const extraPorts =
      netMode === "user" && extraPortsRaw
        ? extraPortsRaw
            .split(",")
            .map((s) => parseInt(s.trim(), 10))
            .filter((n) => !Number.isNaN(n) && n >= 1 && n <= 65535)
            .map((gp) => ({ protocol: "tcp", guest_port: gp, host_port: null, description: "Custom port" }))
        : [];

    const payload = {
      name: document.getElementById("launchName").value.trim(),
      image_id: document.getElementById("launchImageId").value,
      instance_type: document.getElementById("launchInstanceType").value,
      vcpus: parseInt(document.getElementById("launchVcpus").value, 10),
      memory_mb: parseInt(document.getElementById("launchMemory").value, 10),
      disk_gb: parseInt(document.getElementById("launchDisk").value, 10),
      network_mode: netMode || "auto",
      bridge_name: brName || null,
      static_ip: netMode === "bridge" ? document.getElementById("launchStaticIp").value.trim() || null : null,
      key_pair_id: document.getElementById("launchKeyPairId").value || null,
      security_group_id: document.getElementById("launchSgId").value || null,
      extra_ports: extraPorts,
      user_data: document.getElementById("launchUserData").value,
      default_password: document.getElementById("launchPassword").value,
      tags: parseTagsText(document.getElementById("launchTags").value),
      auto_start: document.getElementById("launchAutoStart").checked,
    };

    const btn = document.getElementById("launchSubmitBtn");
    btn.disabled = true;
    btn.textContent = "Launching...";
    try {
      const created = await api("/api/instances", { method: "POST", body: JSON.stringify(payload) });
      closeModal("launchModal");
      toast(`Instance ${created.name} (${created.id}) created!`, "success");
      await refreshAll();
      selectInstance(created.id);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Launch Instance";
    }
  });

  // Edit Instance Submit
  document.getElementById("editInstanceForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inst = state.instances.find((i) => i.id === state.selectedInstanceId);
    if (!inst) return;

    const payload = {
      name: document.getElementById("editName").value.trim(),
      tags: parseTagsText(document.getElementById("editTags").value),
    };

    if (inst.state === "stopped") {
      payload.instance_type = document.getElementById("editInstanceType").value;
      payload.vcpus = parseInt(document.getElementById("editVcpus").value, 10);
      payload.memory_mb = parseInt(document.getElementById("editMemory").value, 10);
      payload.disk_gb = parseInt(document.getElementById("editDisk").value, 10);
      payload.network_mode = document.getElementById("editNetworkMode").value;
      if (payload.network_mode === "bridge") {
        payload.static_ip = document.getElementById("editStaticIp").value.trim();
      }
      const sgVal = document.getElementById("editSecurityGroup").value;
      if (sgVal) payload.security_group_id = sgVal;
      payload.user_data = document.getElementById("editUserData").value;
    }

    try {
      const updated = await api(`/api/instances/${inst.id}`, { method: "PATCH", body: JSON.stringify(payload) });
      toast(`Updated instance ${updated.name}`, "success");
      await refreshAll();
      renderInstanceDetail(updated, { preserveEditForm: false });
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Console controls
  document.getElementById("consoleConnectBtn").addEventListener("click", connectConsole);
  document.getElementById("consoleDisconnectBtn").addEventListener("click", disconnectConsole);
  document.getElementById("consoleSendEnterBtn").addEventListener("click", () => sendConsoleData("\r"));
  document.getElementById("consoleSendCtrlCBtn").addEventListener("click", () => sendConsoleData("\x03"));
  document.getElementById("consoleRefreshLogsBtn").addEventListener("click", () => loadBootLogs(state.selectedInstanceId));

  document.getElementById("consoleInputForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = document.getElementById("consoleCommandInput");
    sendConsoleData(input.value + "\r");
    input.value = "";
  });

  // Direct typing when terminal <pre> is focused
  document.getElementById("consoleOutput").addEventListener("keydown", (e) => {
    if (!state.consoleWs || state.consoleWs.readyState !== WebSocket.OPEN) return;
    if (e.ctrlKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      sendConsoleData("\x03");
    } else if (e.key === "Enter") {
      e.preventDefault();
      sendConsoleData("\r");
    } else if (e.key === "Backspace") {
      e.preventDefault();
      sendConsoleData("\x7f");
    } else if (e.key === "Tab") {
      e.preventDefault();
      sendConsoleData("\t");
    } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      sendConsoleData(e.key);
    }
  });

  // Key Pair modals
  document.getElementById("openCreateKeyModalBtn").addEventListener("click", () => {
    document.getElementById("newKeyName").value = "";
    openModal("createKeyModal");
  });
  document.getElementById("openImportKeyModalBtn").addEventListener("click", () => {
    document.getElementById("importKeyName").value = "";
    document.getElementById("importKeyPub").value = "";
    openModal("importKeyModal");
  });

  document.getElementById("createKeyForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = document.getElementById("newKeyName").value.trim();
    try {
      const created = await api("/api/key-pairs", { method: "POST", body: JSON.stringify({ name }) });
      closeModal("createKeyModal");
      state.lastCreatedKey = created;
      document.getElementById("generatedPrivateKeyText").value = created.private_key;
      openModal("privateKeyModal");
      downloadPemFile(created.name, created.private_key);
      toast(`Created key pair "${created.name}"`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("downloadPemBtn").addEventListener("click", () => {
    if (state.lastCreatedKey) {
      downloadPemFile(state.lastCreatedKey.name, state.lastCreatedKey.private_key);
    }
  });

  document.getElementById("importKeyForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const created = await api("/api/key-pairs/import", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("importKeyName").value.trim(),
          public_key: document.getElementById("importKeyPub").value.trim(),
        }),
      });
      closeModal("importKeyModal");
      toast(`Imported key pair "${created.name}"`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Image modals
  document.getElementById("openRegisterLocalImgBtn").addEventListener("click", () => openModal("registerLocalImgModal"));
  document.getElementById("openRegisterUrlImgBtn").addEventListener("click", () => openModal("registerUrlImgModal"));

  document.getElementById("registerLocalImgForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const img = await api("/api/images/local", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("localImgName").value.trim(),
          local_path: document.getElementById("localImgPath").value.trim(),
          format: document.getElementById("localImgFormat").value,
          default_user: document.getElementById("localImgUser").value.trim() || "ubuntu",
          description: document.getElementById("localImgDesc").value.trim(),
        }),
      });
      closeModal("registerLocalImgModal");
      toast(`Registered local image "${img.name}"`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("registerUrlImgForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const img = await api("/api/images/url", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("urlImgName").value.trim(),
          source_url: document.getElementById("urlImgSource").value.trim(),
          format: document.getElementById("urlImgFormat").value,
          default_user: document.getElementById("urlImgUser").value.trim() || "ubuntu",
          description: document.getElementById("urlImgDesc").value.trim(),
        }),
      });
      closeModal("registerUrlImgModal");
      toast(`Added image "${img.name}" to catalog`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Security Groups
  document.getElementById("openCreateSgModalBtn").addEventListener("click", openCreateSgModal);
  document.getElementById("addSgRuleRowBtn").addEventListener("click", () => addSgRuleRow());

  document.getElementById("sgForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const editId = document.getElementById("sgEditId").value;
    const rows = Array.from(document.querySelectorAll("#sgRulesContainer .sg-rule-row"));
    const rules = rows.map((r) => {
      const hostVal = r.querySelector(".rule-host").value.trim();
      return {
        protocol: r.querySelector(".rule-proto").value,
        guest_port: parseInt(r.querySelector(".rule-guest").value, 10),
        host_port: hostVal ? parseInt(hostVal, 10) : null,
        description: r.querySelector(".rule-desc").value.trim(),
      };
    });

    const payload = {
      name: document.getElementById("sgName").value.trim(),
      description: document.getElementById("sgDesc").value.trim(),
      rules,
    };

    try {
      if (editId) {
        await api(`/api/security-groups/${editId}`, { method: "PATCH", body: JSON.stringify(payload) });
        toast(`Updated security group "${payload.name}"`, "success");
      } else {
        await api("/api/security-groups", { method: "POST", body: JSON.stringify(payload) });
        toast(`Created security group "${payload.name}"`, "success");
      }
      closeModal("sgModal");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });
}

// ---------------- Init ----------------

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  refreshAll();
  setInterval(refreshAll, 3000);
});
