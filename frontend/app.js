import { LiquidGlassSystem } from "./liquid-glass.js";

const SESSION_STORAGE_KEY = "utility_workspace_session_token";
const API_BASE_STORAGE_KEY = "utility_workspace_api_base";
const DEFAULT_API_BASE = "http://127.0.0.1:8000/api/v1";
const ACTIVE_POLL_INTERVAL_MS = 850;
const SENSITIVE_PARAM_NAMES = new Set(["password", "user_password", "owner_password"]);

const state = {
  apiBase: localStorage.getItem(API_BASE_STORAGE_KEY) || DEFAULT_API_BASE,
  sessionToken: sessionStorage.getItem(SESSION_STORAGE_KEY) || "",
  stage: "upload", // 'upload' | 'workspace' | 'ready'
  activeFile: null,
  availableOperations: [],
  unavailableOperations: [],
  sessionFiles: [],
  jobs: [],
  activeJob: null,
  selectedOperation: null,
  selectedExtraIds: new Set(),
  opFilter: "",
  activeUploadXhr: null,
  pollTimer: null,
  healthData: null,
  catalogData: null,
};

const glass = new LiquidGlassSystem(document.getElementById("liquid-backdrop"));

const el = {
  navUpload: document.getElementById("nav-stage-upload"),
  navWorkspace: document.getElementById("nav-stage-workspace"),
  navReady: document.getElementById("nav-stage-ready"),
  openFilesBtn: document.getElementById("open-files-btn"),
  openJobsBtn: document.getElementById("open-jobs-btn"),
  openCatalogBtn: document.getElementById("open-catalog-btn"),
  openStatusBtn: document.getElementById("open-status-btn"),
  openDocsLink: document.getElementById("open-docs-link"),
  navFilesCount: document.getElementById("nav-files-count"),
  navJobsCount: document.getElementById("nav-jobs-count"),
  healthDot: document.getElementById("health-dot"),

  errorToastWrap: document.getElementById("error-toast-wrap"),
  errorToastTitle: document.getElementById("error-toast-title"),
  errorToastMsg: document.getElementById("error-toast-msg"),
  errorToastDetails: document.getElementById("error-toast-details"),
  dismissErrorBtn: document.getElementById("dismiss-error-btn"),

  stageUpload: document.getElementById("stage-upload"),
  stageWorkspace: document.getElementById("stage-workspace"),
  stageReady: document.getElementById("stage-ready"),

  uploadCard: document.getElementById("upload-card"),
  uploadIdleView: document.getElementById("upload-idle-view"),
  uploadProgressView: document.getElementById("upload-progress-view"),
  dropWell: document.getElementById("drop-well"),
  browseFileBtn: document.getElementById("browse-file-btn"),
  fileInput: document.getElementById("file-input"),
  extraFileInput: document.getElementById("extra-file-input"),
  cancelUploadBtn: document.getElementById("cancel-upload-btn"),
  uploadingExtBadge: document.getElementById("uploading-ext-badge"),
  uploadingFilename: document.getElementById("uploading-filename"),
  uploadingFilesize: document.getElementById("uploading-filesize"),
  uploadingStatusText: document.getElementById("uploading-status-text"),
  uploadingPercentText: document.getElementById("uploading-percent-text"),
  uploadProgressFill: document.getElementById("upload-progress-fill"),
  resumeSessionStrip: document.getElementById("resume-session-strip"),
  resumeFileLabel: document.getElementById("resume-file-label"),
  resumeFileBtn: document.getElementById("resume-file-btn"),

  opFilterInput: document.getElementById("op-filter-input"),
  toggleUnavailableBtn: document.getElementById("toggle-unavailable-btn"),
  unavailableCount: document.getElementById("unavailable-count"),
  workspaceNewUploadBtn: document.getElementById("workspace-new-upload-btn"),
  orbitArena: document.getElementById("orbit-arena"),
  orbitLinesGroup: document.getElementById("orbit-lines-group"),
  orbitPillsLayer: document.getElementById("orbit-pills-layer"),
  fileHubCard: document.getElementById("file-hub-card"),
  hubExtTag: document.getElementById("hub-ext-tag"),
  hubFilename: document.getElementById("hub-filename"),
  hubSubinfo: document.getElementById("hub-subinfo"),
  hubChips: document.getElementById("hub-chips"),
  hubUnsupportedBanner: document.getElementById("hub-unsupported-banner"),
  inspectMetadataBtn: document.getElementById("inspect-metadata-btn"),
  deleteActiveFileBtn: document.getElementById("delete-active-file-btn"),

  readyStatusPill: document.getElementById("ready-status-pill"),
  readyHeading: document.getElementById("ready-heading"),
  readySubtitle: document.getElementById("ready-subtitle"),
  readyExtTag: document.getElementById("ready-ext-tag"),
  readyFilename: document.getElementById("ready-filename"),
  readyFilemeta: document.getElementById("ready-filemeta"),
  readyProgressWell: document.getElementById("ready-progress-well"),
  readySpinner: document.getElementById("ready-spinner"),
  readyProgressMsg: document.getElementById("ready-progress-msg"),
  readyProgressPct: document.getElementById("ready-progress-pct"),
  readyProgressFill: document.getElementById("ready-progress-fill"),
  readyStatsGrid: document.getElementById("ready-stats-grid"),
  readyErrorBox: document.getElementById("ready-error-box"),
  readyDownloadBtn: document.getElementById("ready-download-btn"),
  readyCancelBtn: document.getElementById("ready-cancel-btn"),
  readyRetryBtn: document.getElementById("ready-retry-btn"),
  readyMoreOpsBtn: document.getElementById("ready-more-ops-btn"),
  readyNewUploadBtn: document.getElementById("ready-new-upload-btn"),

  modalBackdrop: document.getElementById("modal-backdrop"),
  drawerTitle: document.getElementById("drawer-title"),
  drawerBody: document.getElementById("drawer-body"),
  closeDrawerBtn: document.getElementById("close-drawer-btn"),
};

/* ==========================================================================
   Utilities & Formatting
   ========================================================================== */
function normalizeApiBase(raw) {
  return (raw || DEFAULT_API_BASE).trim().replace(/\/+$/, "");
}

function syncDocsLink() {
  try {
    const u = new URL(state.apiBase);
    el.openDocsLink.href = `${u.origin}/docs`;
  } catch (_) {
    el.openDocsLink.href = "http://127.0.0.1:8000/docs";
  }
}

function formatBytes(bytes) {
  if (typeof bytes !== "number" || Number.isNaN(bytes)) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let val = bytes / 1024;
  let u = 0;
  while (val >= 1024 && u < units.length - 1) {
    val /= 1024;
    u += 1;
  }
  return `${val.toFixed(val >= 100 ? 1 : 2)} ${units[u]}`;
}

function formatDuration(sec) {
  if (typeof sec !== "number" || Number.isNaN(sec)) return null;
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}m ${s}s`;
}

function updateSessionToken(token) {
  state.sessionToken = token || "";
  if (state.sessionToken) {
    sessionStorage.setItem(SESSION_STORAGE_KEY, state.sessionToken);
  } else {
    sessionStorage.removeItem(SESSION_STORAGE_KEY);
  }
}

function showError(message, details = null, code = "ERROR") {
  el.errorToastTitle.textContent = code;
  el.errorToastMsg.textContent = message;
  if (details) {
    el.errorToastDetails.textContent =
      typeof details === "string" ? details : JSON.stringify(details, null, 2);
    el.errorToastDetails.classList.remove("hidden");
  } else {
    el.errorToastDetails.classList.add("hidden");
    el.errorToastDetails.textContent = "";
  }
  el.errorToastWrap.classList.remove("hidden");
}

function clearError() {
  el.errorToastWrap.classList.add("hidden");
}

function createEl(tag, className, textContent = null) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (textContent !== null && textContent !== undefined) node.textContent = String(textContent);
  return node;
}

async function apiRequest(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.sessionToken) {
    headers.set("X-Session-Token", state.sessionToken);
  }

  const response = await fetch(`${normalizeApiBase(state.apiBase)}${path}`, {
    ...options,
    headers,
  });

  const returnedToken = response.headers.get("X-Session-Token");
  if (returnedToken) {
    updateSessionToken(returnedToken);
  }

  let payload = null;
  const contentType = response.headers.get("Content-Type") || "";
  if (contentType.includes("application/json")) {
    payload = await response.json();
  }

  if (!response.ok) {
    const errObj =
      payload && payload.error
        ? payload.error
        : { code: `HTTP_${response.status}`, message: response.statusText || "Request failed" };
    const err = new Error(errObj.message || "Request failed");
    err.code = errObj.code || `HTTP_${response.status}`;
    err.details = errObj.details || null;
    throw err;
  }

  return payload;
}

/* ==========================================================================
   3-Stage Navigation State Machine (Wireframe Screens 1, 2, 3)
   ========================================================================== */
function setStage(stage) {
  state.stage = stage;
  el.stageUpload.classList.toggle("hidden", stage !== "upload");
  el.stageWorkspace.classList.toggle("hidden", stage !== "workspace");
  el.stageReady.classList.toggle("hidden", stage !== "ready");

  el.navUpload.classList.toggle("is-active", stage === "upload");
  el.navWorkspace.classList.toggle("is-active", stage === "workspace");
  el.navReady.classList.toggle("is-active", stage === "ready");

  el.navWorkspace.disabled = !state.activeFile;
  el.navReady.disabled = !state.activeJob;

  if (stage === "workspace") {
    requestAnimationFrame(() => layoutRadialOperations());
  }
}

function updateNavCounters() {
  el.navFilesCount.textContent = String(state.sessionFiles.length);
  el.navJobsCount.textContent = String(state.jobs.length);
  el.navWorkspace.disabled = !state.activeFile;
  el.navReady.disabled = !state.activeJob;

  if (state.sessionFiles.length > 0 && !state.activeFile) {
    const latest = state.sessionFiles[0];
    el.resumeFileLabel.textContent = `Recent: ${latest.original_filename}`;
    el.resumeSessionStrip.classList.remove("hidden");
  } else {
    el.resumeSessionStrip.classList.add("hidden");
  }
}

/* ==========================================================================
   Health & Session Hydration
   ========================================================================== */
async function checkHealth(silent = false) {
  try {
    const res = await apiRequest("/health");
    state.healthData = res.data;
    const ok = res.data.status === "healthy";
    el.healthDot.className = `status-dot ${ok ? "healthy" : "degraded"}`;
    return res.data;
  } catch (err) {
    el.healthDot.className = "status-dot degraded";
    if (!silent) {
      showError(`Backend unreachable: ${err.message}`, err.details, err.code || "HEALTH_ERROR");
    }
    return null;
  }
}

async function refreshSessionFiles() {
  if (!state.sessionToken) {
    state.sessionFiles = [];
    updateNavCounters();
    return [];
  }
  try {
    const res = await apiRequest("/files?role=upload");
    state.sessionFiles = res.data || [];
    updateNavCounters();
    return state.sessionFiles;
  } catch (err) {
    if (err.code === "UNAUTHORIZED") {
      resetLocalStateOnly();
    }
    return [];
  }
}

async function refreshJobs() {
  if (!state.sessionToken) {
    state.jobs = [];
    updateNavCounters();
    return [];
  }
  try {
    const res = await apiRequest("/jobs");
    state.jobs = res.data?.jobs || [];
    if (state.activeJob) {
      const updated = state.jobs.find((j) => j.job_id === state.activeJob.job_id);
      if (updated) {
        state.activeJob = updated;
        renderReadyCard();
      }
    }
    updateNavCounters();
    schedulePollingIfNeeded();
    return state.jobs;
  } catch (err) {
    if (err.code === "UNAUTHORIZED") {
      resetLocalStateOnly();
    } else {
      showError(err.message, err.details, err.code || "JOBS_ERROR");
    }
    return [];
  }
}

function schedulePollingIfNeeded() {
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  const hasActive = state.jobs.some((j) => j.status === "QUEUED" || j.status === "PROCESSING");
  if (hasActive) {
    state.pollTimer = setTimeout(refreshJobs, ACTIVE_POLL_INTERVAL_MS);
  }
}

/* ==========================================================================
   STAGE 1: Real XHR Upload Streaming & File Ingestion
   ========================================================================== */
function setUploadCardProgressMode(active, file = null) {
  el.uploadIdleView.classList.toggle("hidden", active);
  el.uploadProgressView.classList.toggle("hidden", !active);
  if (active && file) {
    const ext = file.name.includes(".") ? file.name.split(".").pop().slice(0, 6).toUpperCase() : "FILE";
    el.uploadingExtBadge.textContent = ext;
    el.uploadingFilename.textContent = file.name;
    el.uploadingFilesize.textContent = formatBytes(file.size);
    el.uploadingStatusText.textContent = "Uploading...";
    el.uploadingPercentText.textContent = "0%";
    el.uploadProgressFill.style.width = "0%";
  }
}

function xhrUploadFile(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    state.activeUploadXhr = xhr;
    xhr.open("POST", `${normalizeApiBase(state.apiBase)}/uploads`);
    if (state.sessionToken) {
      xhr.setRequestHeader("X-Session-Token", state.sessionToken);
    }

    xhr.upload.addEventListener("progress", (evt) => {
      if (evt.lengthComputable && evt.total > 0) {
        const pct = Math.min(99, Math.round((evt.loaded / evt.total) * 100));
        onProgress(pct, pct >= 99 ? "Inspecting file signature..." : "Uploading...");
      }
    });

    xhr.addEventListener("load", () => {
      state.activeUploadXhr = null;
      const newToken = xhr.getResponseHeader("X-Session-Token");
      if (newToken) updateSessionToken(newToken);

      let parsed = null;
      try {
        parsed = JSON.parse(xhr.responseText || "{}");
      } catch (_) {}

      if (xhr.status >= 200 && xhr.status < 300 && parsed?.success) {
        onProgress(100, "Ready");
        resolve(parsed);
      } else {
        const errObj = parsed?.error || {
          code: `HTTP_${xhr.status}`,
          message: xhr.statusText || "Upload failed",
        };
        const err = new Error(errObj.message);
        err.code = errObj.code;
        err.details = errObj.details || null;
        reject(err);
      }
    });

    xhr.addEventListener("error", () => {
      state.activeUploadXhr = null;
      const err = new Error("Network connection failed while uploading file.");
      err.code = "NETWORK_ERROR";
      reject(err);
    });

    xhr.addEventListener("abort", () => {
      state.activeUploadXhr = null;
      const err = new Error("Upload cancelled.");
      err.code = "UPLOAD_CANCELLED";
      reject(err);
    });

    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

async function uploadSelectedFile(file) {
  if (!file) return;
  clearError();
  setStage("upload");
  setUploadCardProgressMode(true, file);
  glass.pulseAtElement(el.uploadCard);

  try {
    const res = await xhrUploadFile(file, (pct, label) => {
      el.uploadingPercentText.textContent = `${pct}%`;
      el.uploadProgressFill.style.width = `${pct}%`;
      el.uploadingStatusText.textContent = label;
    });
    const data = res.data;
    setUploadCardProgressMode(false);
    setActiveFileView(data.file, data.available_operations, data.unavailable_operations);
    await refreshSessionFiles();
    await refreshJobs();
    setStage("workspace");
  } catch (err) {
    setUploadCardProgressMode(false);
    if (err.code !== "UPLOAD_CANCELLED") {
      showError(err.message, err.details, err.code || "UPLOAD_ERROR");
    }
  } finally {
    el.fileInput.value = "";
  }
}

/* ==========================================================================
   STAGE 2: File Hub & Radial Constellation Operations
   ========================================================================== */
function extractSummaryChips(fileInfo) {
  const chips = [
    fileInfo.category.toUpperCase(),
    fileInfo.is_supported ? "Supported" : "Inspect Only",
  ];
  const m = fileInfo.metadata || {};
  if (typeof m.page_count === "number") chips.push(`${m.page_count} page${m.page_count === 1 ? "" : "s"}`);
  if (m.encrypted) chips.push("Encrypted");
  if (m.has_encrypted_entries) chips.push(`${m.encrypted_entry_count || 1} encrypted entry`);
  if (Array.isArray(m.sheet_names)) chips.push(`${m.sheet_names.length} sheets`);
  if (typeof m.slide_count === "number") chips.push(`${m.slide_count} slides`);
  if (typeof m.width === "number" && typeof m.height === "number") chips.push(`${m.width}×${m.height}`);
  if (typeof m.duration_seconds === "number") {
    const d = formatDuration(m.duration_seconds);
    if (d) chips.push(d);
  }
  if (typeof m.entry_count === "number") chips.push(`${m.entry_count} entries`);
  return chips;
}

function setActiveFileView(fileInfo, availableOps, unavailableOps) {
  state.activeFile = fileInfo;
  state.availableOperations = availableOps || [];
  state.unavailableOperations = unavailableOps || [];
  state.opFilter = "";
  el.opFilterInput.value = "";

  el.hubExtTag.textContent = (fileInfo.detected_format || "FILE").slice(0, 6).toUpperCase();
  el.hubFilename.textContent = fileInfo.original_filename;
  el.hubSubinfo.textContent = `${fileInfo.detected_mime} · ${formatBytes(fileInfo.size_bytes)}`;

  el.hubChips.innerHTML = "";
  for (const label of extractSummaryChips(fileInfo)) {
    el.hubChips.appendChild(createEl("span", "chip-aqua", label));
  }

  if (!fileInfo.is_supported) {
    el.hubUnsupportedBanner.textContent =
      fileInfo.support_note || `Detected ${fileInfo.detected_format.toUpperCase()} for inspection only.`;
    el.hubUnsupportedBanner.classList.remove("hidden");
  } else {
    el.hubUnsupportedBanner.classList.add("hidden");
  }

  const unavailCount = state.unavailableOperations.length;
  el.unavailableCount.textContent = String(unavailCount);
  el.toggleUnavailableBtn.classList.toggle("hidden", unavailCount === 0);

  updateNavCounters();
  renderOrbitPills();
}

function getFilteredOrbitOperations() {
  const q = state.opFilter.trim().toLowerCase();
  if (!q) return state.availableOperations;
  return state.availableOperations.filter(
    (op) =>
      op.label.toLowerCase().includes(q) ||
      op.operation.toLowerCase().includes(q) ||
      op.output_format.toLowerCase().includes(q)
  );
}

function renderOrbitPills() {
  el.orbitPillsLayer.innerHTML = "";
  el.orbitLinesGroup.innerHTML = "";
  const ops = getFilteredOrbitOperations();

  if (ops.length === 0) {
    const emptyMsg = createEl(
      "div",
      "mini-chip",
      state.availableOperations.length === 0
        ? "No runnable operations available for this file."
        : `No operations match "${state.opFilter}".`
    );
    emptyMsg.style.pointerEvents = "auto";
    emptyMsg.style.marginTop = "20px";
    el.orbitPillsLayer.appendChild(emptyMsg);
    return;
  }

  ops.forEach((op) => {
    const btn = createEl("button", "orbit-op-pill lg-surface lg-pill lg-interactive");
    btn.type = "button";
    btn.dataset.operation = op.operation;
    btn.title = op.description;

    const labelSpan = createEl("span", "op-pill-label", op.label);
    const extSpan = createEl(
      "span",
      "op-ext-badge",
      op.output_format === "same_as_input"
        ? (state.activeFile?.detected_format || "OUT").toUpperCase()
        : op.output_format.toUpperCase()
    );
    btn.append(labelSpan, extSpan);

    btn.addEventListener("click", () => {
      glass.pulseAtElement(btn);
      openOperationModal(op);
    });

    btn.addEventListener("pointerenter", () => highlightConnector(op.operation, true));
    btn.addEventListener("pointerleave", () => highlightConnector(op.operation, false));

    el.orbitPillsLayer.appendChild(btn);
  });

  if (state.stage === "workspace") {
    requestAnimationFrame(() => layoutRadialOperations());
  }
}

function highlightConnector(operationId, active) {
  const path = el.orbitLinesGroup.querySelector(`[data-connector-for="${CSS.escape(operationId)}"]`);
  if (!path) return;
  path.classList.toggle("is-highlighted", active);
  path.setAttribute("marker-end", active ? "url(#orbit-arrowhead-active)" : "url(#orbit-arrowhead)");
}

function layoutRadialOperations() {
  if (state.stage !== "workspace") return;
  const isDesktop = window.innerWidth >= 980;
  const pills = Array.from(el.orbitPillsLayer.querySelectorAll(".orbit-op-pill"));
  el.orbitLinesGroup.innerHTML = "";

  if (!isDesktop || pills.length === 0) {
    el.orbitArena.style.minHeight = "";
    pills.forEach((pill) => {
      pill.style.left = "";
      pill.style.top = "";
    });
    return;
  }

  const n = pills.length;
  const dualRing = n > 10;
  const targetHeight = dualRing ? 680 : n > 6 ? 590 : 520;
  el.orbitArena.style.minHeight = `${targetHeight}px`;

  const arenaRect = el.orbitArena.getBoundingClientRect();
  const hubRect = el.fileHubCard.getBoundingClientRect();
  const cx = arenaRect.width * 0.5;
  const cy = arenaRect.height * 0.5;
  const hubHalfW = hubRect.width * 0.5;
  const hubHalfH = hubRect.height * 0.5;

  // Measure natural pill boxes prior to collision-free dual-ring placement
  const boxes = pills.map((pill) => {
    const rect = pill.getBoundingClientRect();
    return {
      pill,
      w: Math.max(96, rect.width || 140),
      h: Math.max(34, rect.height || 36),
      px: cx,
      py: cy,
    };
  });

  if (dualRing) {
    const innerCount = Math.min(8, Math.floor(n * 0.44));
    const outerCount = n - innerCount;
    const rx1 = Math.max(hubHalfW + 132, Math.min(arenaRect.width * 0.31, 355));
    const ry1 = Math.max(hubHalfH + 74, Math.min(arenaRect.height * 0.28, 195));
    const rx2 = Math.max(hubHalfW + 255, Math.min(arenaRect.width * 0.44, 485));
    const ry2 = Math.max(hubHalfH + 148, Math.min(arenaRect.height * 0.43, 275));

    for (let i = 0; i < n; i++) {
      if (i < innerCount) {
        const angle = -Math.PI * 0.5 + (2 * Math.PI * i) / innerCount;
        boxes[i].px = cx + Math.cos(angle) * rx1;
        boxes[i].py = cy + Math.sin(angle) * ry1;
      } else {
        const j = i - innerCount;
        const angle = -Math.PI * 0.5 + Math.PI / outerCount + (2 * Math.PI * j) / outerCount;
        boxes[i].px = cx + Math.cos(angle) * rx2;
        boxes[i].py = cy + Math.sin(angle) * ry2;
      }
    }
  } else {
    const rx = Math.max(hubHalfW + 130, Math.min(arenaRect.width * 0.38, 390));
    const ry = Math.max(hubHalfH + 76, Math.min(arenaRect.height * 0.38, 220));
    for (let i = 0; i < n; i++) {
      const angle = n === 1 ? Math.PI * 0.5 : -Math.PI * 0.5 + (2 * Math.PI * i) / n;
      boxes[i].px = cx + Math.cos(angle) * rx;
      boxes[i].py = cy + Math.sin(angle) * ry;
    }
  }

  // Iterative AABB overlap resolution + central hub exclusion + arena edge clamping
  const padX = 12;
  const padY = 10;
  for (let pass = 0; pass < 18; pass++) {
    for (let i = 0; i < n; i++) {
      const a = boxes[i];
      // Enforce clearance outside central File Hub card
      const hubOverlapX = hubHalfW + 18 + a.w * 0.5 - Math.abs(a.px - cx);
      const hubOverlapY = hubHalfH + 18 + a.h * 0.5 - Math.abs(a.py - cy);
      if (hubOverlapX > 0 && hubOverlapY > 0) {
        const dx = a.px - cx || 1;
        const dy = a.py - cy || 1;
        if (hubOverlapX < hubOverlapY) a.px += Math.sign(dx) * hubOverlapX;
        else a.py += Math.sign(dy) * hubOverlapY;
      }

      for (let j = i + 1; j < n; j++) {
        const b = boxes[j];
        const minW = (a.w + b.w) * 0.5 + padX;
        const minH = (a.h + b.h) * 0.5 + padY;
        const ox = minW - Math.abs(a.px - b.px);
        const oy = minH - Math.abs(a.py - b.py);
        if (ox > 0 && oy > 0) {
          if (ox < oy) {
            const sign = a.px <= b.px ? -1 : 1;
            a.px += sign * ox * 0.5;
            b.px -= sign * ox * 0.5;
          } else {
            const sign = a.py <= b.py ? -1 : 1;
            a.py += sign * oy * 0.5;
            b.py -= sign * oy * 0.5;
          }
        }
      }

      a.px = Math.max(a.w * 0.5 + 8, Math.min(arenaRect.width - a.w * 0.5 - 8, a.px));
      a.py = Math.max(a.h * 0.5 + 8, Math.min(arenaRect.height - a.h * 0.5 - 8, a.py));
    }
  }

  const pillMetrics = boxes.map((box) => {
    box.pill.style.left = `${box.px.toFixed(1)}px`;
    box.pill.style.top = `${box.py.toFixed(1)}px`;
    return { pill: box.pill, px: box.px, py: box.py, w: box.w, h: box.h };
  });

  // Draw crisp SVG arrow rays from central hub rim to each orbiting pill border
  pillMetrics.forEach(({ pill, px, py, w, h }) => {
    const dx = px - cx;
    const dy = py - cy;
    const dist = Math.hypot(dx, dy) || 1;
    const ux = dx / dist;
    const uy = dy / dist;

    // Exit point on central hub perimeter
    const tHub = Math.min(
      Math.abs(ux) > 1e-4 ? (hubHalfW + 8) / Math.abs(ux) : 1e9,
      Math.abs(uy) > 1e-4 ? (hubHalfH + 8) / Math.abs(uy) : 1e9
    );

    // Entry point outside target pill border
    const pillHalfW = w * 0.5 + 8;
    const pillHalfH = h * 0.5 + 8;
    const tPill = Math.min(
      Math.abs(ux) > 1e-4 ? pillHalfW / Math.abs(ux) : 1e9,
      Math.abs(uy) > 1e-4 ? pillHalfH / Math.abs(uy) : 1e9
    );

    const x1 = cx + ux * tHub;
    const y1 = cy + uy * tHub;
    const x2 = px - ux * tPill;
    const y2 = py - uy * tPill;

    if (Math.hypot(x2 - x1, y2 - y1) < 12) return;

    const svgNS = "http://www.w3.org/2000/svg";
    const path = document.createElementNS(svgNS, "path");
    const mx = (x1 + x2) * 0.5;
    const my = (y1 + y2) * 0.5;
    path.setAttribute("d", `M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}`);
    path.setAttribute("class", "orbit-arrow-path");
    path.setAttribute("data-connector-for", pill.dataset.operation || "");
    path.setAttribute("marker-end", "url(#orbit-arrowhead)");
    el.orbitLinesGroup.appendChild(path);
  });
}

/* ==========================================================================
   STAGE 3: Processing Progress & File Ready Download View
   ========================================================================== */
function renderReadyCard() {
  const job = state.activeJob;
  if (!job) return;

  const isQueued = job.status === "QUEUED";
  const isProcessing = job.status === "PROCESSING";
  const isActive = isQueued || isProcessing;
  const isCompleted = job.status === "COMPLETED";
  const isFailed = job.status === "FAILED";

  el.readyExtTag.textContent = (job.output_format || "OUT").slice(0, 6).toUpperCase();
  el.readyFilename.textContent =
    job.output_metadata?.filename ||
    `${state.activeFile?.original_filename || "file"} -> .${job.output_format}`;
  el.readyFilemeta.textContent = `Operation: ${job.operation} · Attempt ${job.attempt_count || 1}/${job.max_attempts || 3}`;

  if (isActive) {
    el.readyStatusPill.className = "ready-status-pill is-run";
    el.readyStatusPill.textContent = job.status;
    el.readyHeading.textContent = isQueued ? "Queued for worker" : "Processing your file";
    el.readySubtitle.textContent = "Your output will unlock cleanly here as soon as validation passes.";
    el.readyProgressWell.classList.remove("hidden");
    el.readySpinner.classList.remove("hidden");
    el.readyProgressMsg.textContent = job.progress_message || (isQueued ? "Waiting for background worker..." : "Working...");
    const pct = Math.max(0, Math.min(100, job.progress_percent || 0));
    el.readyProgressPct.textContent = `${pct}%`;
    el.readyProgressFill.style.width = `${pct}%`;
  } else if (isCompleted) {
    el.readyStatusPill.className = "ready-status-pill is-ok";
    el.readyStatusPill.textContent = "File Ready";
    el.readyHeading.textContent = "Your file is ready";
    el.readySubtitle.textContent = "Validated and stored safely under your session.";
    el.readyProgressWell.classList.add("hidden");
  } else {
    el.readyStatusPill.className = "ready-status-pill is-fail";
    el.readyStatusPill.textContent = job.status;
    el.readyHeading.textContent = job.status === "CANCELLED" ? "Job cancelled" : "Processing failed";
    el.readySubtitle.textContent = "Inspect the error summary below or retry with updated inputs.";
    el.readyProgressWell.classList.add("hidden");
  }

  // Output Stats Chips on Completion
  el.readyStatsGrid.innerHTML = "";
  if (isCompleted && job.output_metadata) {
    const meta = job.output_metadata;
    const stats = [];
    if (typeof meta.size_bytes === "number") stats.push(`Size: ${formatBytes(meta.size_bytes)}`);
    if (typeof meta.output_size_bytes === "number") stats.push(`Size: ${formatBytes(meta.output_size_bytes)}`);
    if (typeof meta.savings_percent === "number") stats.push(`Saved: ${meta.savings_percent.toFixed(1)}%`);
    if (typeof meta.page_count === "number") stats.push(`Pages: ${meta.page_count}`);
    if (typeof meta.width === "number" && typeof meta.height === "number") stats.push(`${meta.width}×${meta.height}`);
    if (typeof meta.duration_seconds === "number") {
      const d = formatDuration(meta.duration_seconds);
      if (d) stats.push(`Duration: ${d}`);
    }
    if (typeof meta.entry_count === "number") stats.push(`Entries: ${meta.entry_count}`);

    if (stats.length > 0) {
      for (const s of stats) {
        el.readyStatsGrid.appendChild(createEl("span", "chip-aqua", s));
      }
      el.readyStatsGrid.classList.remove("hidden");
    } else {
      el.readyStatsGrid.classList.add("hidden");
    }
  } else {
    el.readyStatsGrid.classList.add("hidden");
  }

  // Error Box when Failed
  if (isFailed || job.status === "EXPIRED") {
    el.readyErrorBox.textContent = `[${job.error_code || job.status}] ${job.error_message || "An error occurred during execution."}`;
    el.readyErrorBox.classList.remove("hidden");
  } else {
    el.readyErrorBox.classList.add("hidden");
  }

  // Primary Action CTA visibility
  el.readyDownloadBtn.classList.toggle("hidden", !(isCompleted && job.output_file_id));
  el.readyCancelBtn.classList.toggle("hidden", !isActive);
  el.readyRetryBtn.classList.toggle(
    "hidden",
    !(isFailed && (job.attempt_count || 0) < (job.max_attempts || 3))
  );
}

async function downloadOutput(fileId) {
  if (!fileId) return;
  clearError();
  try {
    const response = await fetch(`${normalizeApiBase(state.apiBase)}/downloads/${fileId}`, {
      headers: { "X-Session-Token": state.sessionToken },
    });
    if (!response.ok) {
      let msg = response.statusText || "Download failed";
      let code = `HTTP_${response.status}`;
      try {
        const errPayload = await response.json();
        msg = errPayload.error?.message || msg;
        code = errPayload.error?.code || code;
      } catch (_) {}
      const err = new Error(msg);
      err.code = code;
      throw err;
    }

    const blob = await response.blob();
    const disp = response.headers.get("Content-Disposition") || "";
    let filename = `result_${fileId.slice(0, 8)}`;
    const utfMatch = disp.match(/filename\*=UTF-8''([^;]+)/i);
    const asciiMatch = disp.match(/filename="([^"]+)"/i);
    if (utfMatch) filename = decodeURIComponent(utfMatch[1]);
    else if (asciiMatch) filename = asciiMatch[1];

    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    showError(err.message, null, err.code || "DOWNLOAD_ERROR");
  }
}

/* ==========================================================================
   Floating Glass Modals: Operation Config, Metadata, Files, Jobs, Catalog, Status
   ========================================================================== */
function openModal(title, renderFn) {
  el.drawerTitle.textContent = title;
  el.drawerBody.innerHTML = "";
  renderFn(el.drawerBody);
  el.modalBackdrop.classList.remove("hidden");
}

function closeModal() {
  el.modalBackdrop.classList.add("hidden");
  el.drawerBody.innerHTML = "";
}

function getCompatibleAdditionalCandidates(op) {
  const accepted = new Set(op.input_formats || []);
  return state.sessionFiles.filter(
    (f) =>
      f.file_id !== state.activeFile?.file_id &&
      f.is_supported &&
      accepted.has(f.detected_format) &&
      !(f.detected_format === "pdf" && f.metadata?.encrypted)
  );
}

function openOperationModal(op) {
  state.selectedOperation = op;
  state.selectedExtraIds = new Set();

  openModal(op.label, (body) => {
    const topMeta = createEl("div", "drawer-row-between");
    const targetFmt =
      op.output_format === "same_as_input"
        ? (state.activeFile?.detected_format || "").toUpperCase()
        : op.output_format.toUpperCase();
    topMeta.append(
      createEl("span", "chip-aqua", `${op.operation} -> .${targetFmt}`),
      createEl("span", "mini-chip", `Engine: ${op.engine}`)
    );
    body.appendChild(topMeta);

    body.appendChild(createEl("p", "stage-subtitle", op.description));

    if (op.caveats) {
      body.appendChild(createEl("div", "caveat-box", `Note: ${op.caveats}`));
    }

    // Multi-input file picker when operation accepts 2+ or optional extra files
    let extraCheckContainer = null;
    if (op.supports_multiple_inputs) {
      const minExtra = Math.max(0, (op.min_inputs || 1) - 1);
      const maxExtra = Math.max(1, (op.max_inputs || 20) - 1);

      const multiBlock = createEl("div", "drawer-list-card");
      const multiHeader = createEl("div", "drawer-row-between");
      multiHeader.appendChild(
        createEl(
          "strong",
          "param-label",
          minExtra > 0
            ? `Additional Files (${minExtra} to ${maxExtra} required)`
            : `Optional Additional Files (up to ${maxExtra})`
        )
      );

      const addMoreBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-interactive", "+ Add File(s)");
      addMoreBtn.type = "button";
      addMoreBtn.addEventListener("click", () => el.extraFileInput.click());
      multiHeader.appendChild(addMoreBtn);
      multiBlock.appendChild(multiHeader);

      extraCheckContainer = createEl("div", "multi-file-list");
      const populateExtraList = () => {
        extraCheckContainer.innerHTML = "";
        const candidates = getCompatibleAdditionalCandidates(op);
        if (candidates.length === 0) {
          extraCheckContainer.appendChild(
            createEl(
              "span",
              "param-hint",
              `No other compatible (${(op.input_formats || []).join(", ").toUpperCase()}) files in session yet — use "+ Add File(s)".`
            )
          );
          return;
        }
        for (const f of candidates) {
          const item = createEl("label", "multi-file-item");
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.value = f.file_id;
          cb.checked = state.selectedExtraIds.has(f.file_id);
          cb.addEventListener("change", () => {
            if (cb.checked) state.selectedExtraIds.add(f.file_id);
            else state.selectedExtraIds.delete(f.file_id);
          });
          item.append(cb, document.createTextNode(`${f.original_filename} [${f.detected_format.toUpperCase()}]`));
          extraCheckContainer.appendChild(item);
        }
      };

      populateExtraList();
      multiBlock.dataset.refreshExtras = "true";
      multiBlock._refreshFn = populateExtraList;
      multiBlock.appendChild(extraCheckContainer);
      body.appendChild(multiBlock);
    }

    // Dynamic parameter fields
    const formInputs = [];
    for (const param of op.parameters || []) {
      if (param.type === "boolean") {
        const row = createEl("label", "toggle-row");
        const left = createEl("div");
        left.appendChild(createEl("div", "param-label", `${param.name}${param.required ? " *" : ""}`));
        left.appendChild(createEl("div", "param-hint", param.description));
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = Boolean(param.default);
        cb.dataset.paramName = param.name;
        cb.dataset.paramType = "boolean";
        row.append(left, cb);
        body.appendChild(row);
        formInputs.push(cb);
        continue;
      }

      const field = createEl("div", "param-field");
      const label = createEl("label", "param-label");
      label.setAttribute("for", `modal-param-${param.name}`);
      label.textContent = `${param.name}${param.required ? " *" : ""}`;
      field.appendChild(label);

      let control;
      if (param.options && param.options.length > 0) {
        control = document.createElement("select");
        control.className = "param-select";
        for (const optVal of param.options) {
          const opt = document.createElement("option");
          opt.value = String(optVal);
          opt.textContent = optVal === "" ? "(Auto-detect)" : String(optVal);
          control.appendChild(opt);
        }
      } else {
        control = document.createElement("input");
        control.className = "param-input";
        if (SENSITIVE_PARAM_NAMES.has(param.name)) {
          control.type = "password";
          control.autocomplete = "new-password";
        } else if (param.type === "integer") {
          control.type = "number";
          control.step = "1";
        } else if (param.type === "number") {
          control.type = "number";
          control.step = "any";
        } else {
          control.type = "text";
        }
      }

      control.id = `modal-param-${param.name}`;
      control.dataset.paramName = param.name;
      control.dataset.paramType = param.type;
      if (param.default !== null && param.default !== undefined) {
        control.value = String(param.default);
      }

      field.appendChild(control);
      field.appendChild(createEl("span", "param-hint", param.description));
      body.appendChild(field);
      formInputs.push(control);
    }

    const submitBtn = createEl(
      "button",
      "download-cta-btn lg-surface lg-pill lg-cta lg-interactive",
      `Run ${op.label}`
    );
    submitBtn.type = "button";
    submitBtn.style.marginTop = "6px";

    submitBtn.addEventListener("click", async () => {
      clearError();
      const params = {};
      for (const inp of formInputs) {
        const name = inp.dataset.paramName;
        const ptype = inp.dataset.paramType;
        if (ptype === "boolean") {
          params[name] = Boolean(inp.checked);
        } else {
          const raw = inp.value;
          if (raw === "") continue;
          if (ptype === "integer") {
            const parsed = Number.parseInt(raw, 10);
            if (Number.isNaN(parsed)) {
              showError(`Parameter '${name}' must be a valid integer.`, null, "INVALID_PARAMETERS");
              return;
            }
            params[name] = parsed;
          } else if (ptype === "number") {
            const parsed = Number(raw);
            if (Number.isNaN(parsed)) {
              showError(`Parameter '${name}' must be a valid number.`, null, "INVALID_PARAMETERS");
              return;
            }
            params[name] = parsed;
          } else {
            params[name] = raw;
          }
        }
      }

      const additionalIds = Array.from(state.selectedExtraIds);
      const minExtra = Math.max(0, (op.min_inputs || 1) - 1);
      if (additionalIds.length < minExtra) {
        showError(
          `${op.label} requires at least ${op.min_inputs} files total. Select or upload ${minExtra - additionalIds.length} more file(s).`,
          null,
          "INVALID_PARAMETERS"
        );
        return;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Submitting...";
      try {
        const res = await apiRequest("/jobs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            input_file_id: state.activeFile.file_id,
            additional_file_ids: additionalIds,
            operation: op.operation,
            parameters: params,
          }),
        });
        state.activeJob = res.data;
        closeModal();
        await refreshJobs();
        renderReadyCard();
        setStage("ready");
      } catch (err) {
        submitBtn.disabled = false;
        submitBtn.textContent = `Run ${op.label}`;
        showError(err.message, err.details, err.code || "JOB_ERROR");
      }
    });

    body.appendChild(submitBtn);
  });
}

async function handleExtraFilesUpload(fileList) {
  if (!fileList || fileList.length === 0) return;
  clearError();
  for (const file of fileList) {
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await apiRequest("/uploads", { method: "POST", body: form });
      const uploaded = res.data?.file;
      if (uploaded) {
        state.selectedExtraIds.add(uploaded.file_id);
      }
    } catch (err) {
      showError(`Extra file upload failed (${file.name}): ${err.message}`, err.details, err.code);
    }
  }
  await refreshSessionFiles();
  const multiBlock = el.drawerBody.querySelector('[data-refresh-extras="true"]');
  if (multiBlock && typeof multiBlock._refreshFn === "function") {
    multiBlock._refreshFn();
  }
  el.extraFileInput.value = "";
}

function openMetadataModal() {
  if (!state.activeFile) return;
  const f = state.activeFile;
  openModal("Detected File Metadata", (body) => {
    const infoCard = createEl("div", "drawer-list-card");
    const pairs = [
      ["Filename", f.original_filename],
      ["File ID", f.file_id],
      ["Format / MIME", `${f.detected_format.toUpperCase()} (${f.detected_mime})`],
      ["Category", f.category],
      ["Signature", f.file_signature || "-"],
      ["Size", `${formatBytes(f.size_bytes)} (${f.size_bytes.toLocaleString()} bytes)`],
      ["SHA-256", f.sha256_hash],
      ["Expires", new Date(f.expires_at).toLocaleString()],
    ];
    for (const [k, v] of pairs) {
      const row = createEl("div", "drawer-row-between");
      row.append(createEl("span", "param-hint", k), createEl("span", "op-pill-label", v));
      infoCard.appendChild(row);
    }
    body.appendChild(infoCard);

    body.appendChild(createEl("strong", "param-label", "Extracted Structural Metadata"));
    body.appendChild(createEl("pre", "mono-pre", JSON.stringify(f.metadata || {}, null, 2)));
  });
}

function openUnavailableModal() {
  openModal("Unavailable & Planned Operations", (body) => {
    if (state.unavailableOperations.length === 0) {
      body.appendChild(createEl("p", "stage-subtitle", "Every operation for this format is currently available."));
      return;
    }
    for (const op of state.unavailableOperations) {
      const card = createEl("div", "drawer-list-card");
      const head = createEl("div", "drawer-row-between");
      head.append(
        createEl("strong", null, `${op.label} (${op.operation})`),
        createEl(
          "span",
          "mini-chip",
          op.missing_dependencies?.length
            ? `Missing: ${op.missing_dependencies.join(", ")}`
            : op.availability_status
        )
      );
      card.append(head, createEl("span", "param-hint", op.description));
      body.appendChild(card);
    }
  });
}

async function openFilesModal() {
  await refreshSessionFiles();
  openModal("Session Files", (body) => {
    if (state.sessionFiles.length === 0) {
      body.appendChild(createEl("p", "stage-subtitle", "No files uploaded in this session yet."));
      return;
    }
    for (const f of state.sessionFiles) {
      const card = createEl("div", "drawer-list-card");
      const top = createEl("div", "drawer-row-between");
      const left = createEl("div");
      left.append(
        createEl("strong", null, f.original_filename),
        createEl("div", "param-hint", `${f.detected_format.toUpperCase()} · ${formatBytes(f.size_bytes)}`)
      );
      const btns = createEl("div", "file-hub-actions");
      const openBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-interactive", "Open");
      openBtn.type = "button";
      openBtn.addEventListener("click", async () => {
        try {
          const detail = await apiRequest(`/files/${f.file_id}`);
          setActiveFileView(
            detail.data.file,
            detail.data.available_operations,
            detail.data.unavailable_operations
          );
          closeModal();
          setStage("workspace");
        } catch (err) {
          showError(err.message, err.details, err.code);
        }
      });

      const delBtn = createEl(
        "button",
        "small-pill-btn lg-surface lg-pill lg-interactive danger-pill-btn",
        "Delete"
      );
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/files/${f.file_id}`, { method: "DELETE" });
          if (state.activeFile?.file_id === f.file_id) {
            state.activeFile = null;
            state.availableOperations = [];
            state.unavailableOperations = [];
            setStage("upload");
          }
          await openFilesModal();
        } catch (err) {
          showError(err.message, err.details, err.code);
        }
      });

      btns.append(openBtn, delBtn);
      top.append(left, btns);
      card.appendChild(top);
      body.appendChild(card);
    }
  });
}

async function openJobsModal() {
  await refreshJobs();
  openModal("Background Jobs", (body) => {
    if (state.jobs.length === 0) {
      body.appendChild(createEl("p", "stage-subtitle", "No processing jobs submitted in this session yet."));
      return;
    }
    for (const job of state.jobs) {
      const card = createEl("div", "drawer-list-card");
      const top = createEl("div", "drawer-row-between");
      top.append(
        createEl("strong", null, `${job.operation} -> .${job.output_format}`),
        createEl("span", "chip-aqua", `${job.status} (${job.progress_percent}%)`)
      );
      card.appendChild(top);
      card.appendChild(createEl("span", "param-hint", `Job ${job.job_id.slice(0, 8)} · ${job.progress_message || "-"}`));
      if (job.error_message) {
        card.appendChild(createEl("div", "caveat-box", `[${job.error_code}] ${job.error_message}`));
      }

      const actions = createEl("div", "file-hub-actions");
      const inspectBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-interactive", "View");
      inspectBtn.type = "button";
      inspectBtn.addEventListener("click", () => {
        state.activeJob = job;
        renderReadyCard();
        closeModal();
        setStage("ready");
      });
      actions.appendChild(inspectBtn);

      if (job.status === "COMPLETED" && job.output_file_id) {
        const dlBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-cta lg-interactive", "Download");
        dlBtn.type = "button";
        dlBtn.addEventListener("click", () => downloadOutput(job.output_file_id));
        actions.appendChild(dlBtn);
      }
      if (job.status === "QUEUED" || job.status === "PROCESSING") {
        const cBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-interactive danger-pill-btn", "Cancel");
        cBtn.type = "button";
        cBtn.addEventListener("click", async () => {
          await cancelJobById(job.job_id);
          await openJobsModal();
        });
        actions.appendChild(cBtn);
      }
      if (job.status === "FAILED" && job.attempt_count < job.max_attempts) {
        const rBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-interactive", "Retry");
        rBtn.type = "button";
        rBtn.addEventListener("click", async () => {
          await retryJobById(job.job_id);
          await openJobsModal();
        });
        actions.appendChild(rBtn);
      }

      card.appendChild(actions);
      body.appendChild(card);
    }
  });
}

async function openCatalogModal() {
  openModal("Capability Catalog", (body) => {
    body.appendChild(createEl("p", "param-hint", "Loading registered engine capabilities..."));
  });

  try {
    const res = await apiRequest("/capabilities");
    const items = res.data?.capabilities || [];
    state.catalogData = items;

    openModal(`Capability Catalog (${res.data.total_count})`, (body) => {
      const search = createEl("input", "param-input");
      search.type = "search";
      search.placeholder = "Search operations, formats, or engines...";

      const listWrap = createEl("div", "drawer-body");
      const renderItems = (query) => {
        listWrap.innerHTML = "";
        const q = query.trim().toLowerCase();
        const filtered = q
          ? items.filter(
              (c) =>
                c.operation.toLowerCase().includes(q) ||
                c.label.toLowerCase().includes(q) ||
                c.category.toLowerCase().includes(q) ||
                c.input_formats.some((fmt) => fmt.includes(q))
            )
          : items;

        for (const c of filtered) {
          const card = createEl("div", "drawer-list-card");
          const top = createEl("div", "drawer-row-between");
          top.append(
            createEl("strong", null, `${c.label} (${c.operation})`),
            createEl("span", "chip-aqua", c.availability_status)
          );
          const arity =
            c.max_inputs > 1 ? ` · Inputs: ${c.min_inputs}-${c.max_inputs}` : "";
          card.append(
            top,
            createEl(
              "span",
              "param-hint",
              `[${c.category}] ${c.input_formats.join(", ").toUpperCase()} -> .${c.output_format}${arity}`
            )
          );
          listWrap.appendChild(card);
        }
      };

      search.addEventListener("input", () => renderItems(search.value));
      body.append(search, listWrap);
      renderItems("");
    });
  } catch (err) {
    closeModal();
    showError(err.message, err.details, err.code);
  }
}

async function openStatusModal() {
  const health = await checkHealth(true);
  openModal("System Health & Settings", (body) => {
    // API Base Config
    const apiCard = createEl("div", "drawer-list-card");
    apiCard.appendChild(createEl("strong", "param-label", "Backend API Base URL"));
    const apiRow = createEl("div", "drawer-row-between");
    const input = createEl("input", "param-input");
    input.value = state.apiBase;
    input.style.flex = "1";
    const saveBtn = createEl("button", "small-pill-btn lg-surface lg-pill lg-cta lg-interactive", "Apply");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
      state.apiBase = normalizeApiBase(input.value);
      localStorage.setItem(API_BASE_STORAGE_KEY, state.apiBase);
      syncDocsLink();
      await openStatusModal();
    });
    apiRow.append(input, saveBtn);
    apiCard.appendChild(apiRow);
    body.appendChild(apiCard);

    // Health Summary
    const healthCard = createEl("div", "drawer-list-card");
    if (health) {
      healthCard.appendChild(
        createEl(
          "strong",
          null,
          `Status: ${health.status.toUpperCase()} · DB: ${health.database_connected ? "OK" : "DOWN"} · Storage: ${health.storage_healthy ? "OK" : "DOWN"} · Active Workers: ${health.active_workers}`
        )
      );
      const depChips = createEl("div", "file-chips");
      for (const dep of health.dependencies || []) {
        const chip = createEl(
          "span",
          dep.available ? "chip-aqua" : "mini-chip",
          `${dep.name}: ${dep.available ? "ready" : "missing"}`
        );
        chip.title = dep.details || "";
        depChips.appendChild(chip);
      }
      healthCard.appendChild(depChips);
    } else {
      healthCard.appendChild(
        createEl("div", "caveat-box", "Could not connect to backend health endpoint. Verify FastAPI is running.")
      );
    }
    body.appendChild(healthCard);

    // Session Reset Control
    const sessCard = createEl("div", "drawer-list-card");
    const sessRow = createEl("div", "drawer-row-between");
    sessRow.appendChild(
      createEl(
        "span",
        "param-hint",
        state.sessionToken ? `Active session: ${state.sessionToken.slice(0, 12)}...` : "No active anonymous session yet"
      )
    );
    const resetBtn = createEl(
      "button",
      "small-pill-btn lg-surface lg-pill lg-interactive danger-pill-btn",
      "Reset Session"
    );
    resetBtn.type = "button";
    resetBtn.addEventListener("click", () => {
      resetLocalStateOnly();
      closeModal();
      setStage("upload");
    });
    sessRow.appendChild(resetBtn);
    sessCard.appendChild(sessRow);
    body.appendChild(sessCard);
  });
}

async function cancelJobById(jobId) {
  try {
    const res = await apiRequest(`/jobs/${jobId}/cancel`, { method: "POST" });
    if (state.activeJob?.job_id === jobId) {
      state.activeJob = res.data;
      renderReadyCard();
    }
    await refreshJobs();
  } catch (err) {
    showError(err.message, err.details, err.code || "CANCEL_ERROR");
  }
}

async function retryJobById(jobId) {
  try {
    const res = await apiRequest(`/jobs/${jobId}/retry`, { method: "POST" });
    if (state.activeJob?.job_id === jobId) {
      state.activeJob = res.data;
      renderReadyCard();
    }
    await refreshJobs();
  } catch (err) {
    showError(err.message, err.details, err.code || "RETRY_ERROR");
  }
}

async function deleteActiveFile() {
  if (!state.activeFile) return;
  clearError();
  try {
    await apiRequest(`/files/${state.activeFile.file_id}`, { method: "DELETE" });
    state.activeFile = null;
    state.availableOperations = [];
    state.unavailableOperations = [];
    await refreshSessionFiles();
    setStage("upload");
  } catch (err) {
    showError(err.message, err.details, err.code || "DELETE_ERROR");
  }
}

function resetLocalStateOnly() {
  if (state.pollTimer) clearTimeout(state.pollTimer);
  updateSessionToken("");
  state.activeFile = null;
  state.availableOperations = [];
  state.unavailableOperations = [];
  state.sessionFiles = [];
  state.jobs = [];
  state.activeJob = null;
  clearError();
  updateNavCounters();
}

/* ==========================================================================
   Event Bindings & Initialization
   ========================================================================== */
el.navUpload.addEventListener("click", () => setStage("upload"));
el.navWorkspace.addEventListener("click", () => {
  if (state.activeFile) setStage("workspace");
});
el.navReady.addEventListener("click", () => {
  if (state.activeJob) setStage("ready");
});

el.openFilesBtn.addEventListener("click", openFilesModal);
el.openJobsBtn.addEventListener("click", openJobsModal);
el.openCatalogBtn.addEventListener("click", openCatalogModal);
el.openStatusBtn.addEventListener("click", openStatusModal);
el.dismissErrorBtn.addEventListener("click", clearError);

el.browseFileBtn.addEventListener("click", (evt) => {
  evt.stopPropagation();
  el.fileInput.click();
});
el.dropWell.addEventListener("click", () => el.fileInput.click());
el.dropWell.addEventListener("keydown", (evt) => {
  if (evt.key === "Enter" || evt.key === " ") {
    evt.preventDefault();
    el.fileInput.click();
  }
});

el.fileInput.addEventListener("change", () => {
  if (el.fileInput.files?.[0]) uploadSelectedFile(el.fileInput.files[0]);
});
el.extraFileInput.addEventListener("change", () => {
  if (el.extraFileInput.files?.length) handleExtraFilesUpload(el.extraFileInput.files);
});
el.cancelUploadBtn.addEventListener("click", () => {
  if (state.activeUploadXhr) state.activeUploadXhr.abort();
  setUploadCardProgressMode(false);
});

el.uploadCard.addEventListener("dragover", (evt) => {
  evt.preventDefault();
  el.uploadCard.classList.add("drag-over");
  glass.setDragReactive(true);
});
el.uploadCard.addEventListener("dragleave", (evt) => {
  if (!el.uploadCard.contains(evt.relatedTarget)) {
    el.uploadCard.classList.remove("drag-over");
    glass.setDragReactive(false);
  }
});
el.uploadCard.addEventListener("drop", (evt) => {
  evt.preventDefault();
  el.uploadCard.classList.remove("drag-over");
  glass.setDragReactive(false);
  if (evt.dataTransfer?.files?.[0]) {
    uploadSelectedFile(evt.dataTransfer.files[0]);
  }
});

el.resumeFileBtn.addEventListener("click", async () => {
  const latest = state.sessionFiles[0];
  if (!latest) return;
  try {
    const detail = await apiRequest(`/files/${latest.file_id}`);
    setActiveFileView(
      detail.data.file,
      detail.data.available_operations,
      detail.data.unavailable_operations
    );
    setStage("workspace");
  } catch (err) {
    showError(err.message, err.details, err.code);
  }
});

el.opFilterInput.addEventListener("input", () => {
  state.opFilter = el.opFilterInput.value;
  renderOrbitPills();
});
el.toggleUnavailableBtn.addEventListener("click", openUnavailableModal);
el.workspaceNewUploadBtn.addEventListener("click", () => setStage("upload"));
el.inspectMetadataBtn.addEventListener("click", openMetadataModal);
el.deleteActiveFileBtn.addEventListener("click", deleteActiveFile);

el.readyDownloadBtn.addEventListener("click", () => {
  if (state.activeJob?.output_file_id) downloadOutput(state.activeJob.output_file_id);
});
el.readyCancelBtn.addEventListener("click", () => {
  if (state.activeJob?.job_id) cancelJobById(state.activeJob.job_id);
});
el.readyRetryBtn.addEventListener("click", () => {
  if (state.activeJob?.job_id) retryJobById(state.activeJob.job_id);
});
el.readyMoreOpsBtn.addEventListener("click", () => {
  if (state.activeFile) setStage("workspace");
  else setStage("upload");
});
el.readyNewUploadBtn.addEventListener("click", () => setStage("upload"));

el.closeDrawerBtn.addEventListener("click", closeModal);
el.modalBackdrop.addEventListener("click", (evt) => {
  if (evt.target === el.modalBackdrop) closeModal();
});
window.addEventListener("keydown", (evt) => {
  if (evt.key === "Escape" && !el.modalBackdrop.classList.contains("hidden")) {
    closeModal();
  }
});

let resizeTimer = null;
window.addEventListener(
  "resize",
  () => {
    if (resizeTimer) cancelAnimationFrame(resizeTimer);
    resizeTimer = requestAnimationFrame(() => layoutRadialOperations());
  },
  { passive: true }
);

// Boot
syncDocsLink();
setStage("upload");
checkHealth(true);
if (state.sessionToken) {
  refreshSessionFiles();
  refreshJobs();
}
