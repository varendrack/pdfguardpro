// PrintGuard Studio — Global State, Utilities, Loaders & Color Math

const state = {
  pdfPath: null,
  analysis: null,
  profiles: [],
  actionLists: [],
  catalog: [],
  builderSteps: [],
  currentPage: 1,
  zoom: 1.0,
  autoFitPending: false,
  issueFilter: "all",
  currentPageOnly: false,
  expandedGroups: new Set(),
  showAllGroups: new Set(),
  highlightBbox: null,
  lastAcrobatSyncTs: 0,
  hotfolder: null,
  lastHotfolderTs: 0,
  lastHotfolderJobId: null,
  updateInfo: null,
  busy: false,
  bootstrapped: false,
  pollerStarted: false,
  standalone: false,
  platform: "macos",
  acrobatInstalled: true,
  externalViewerName: "Adobe Acrobat",
  fileManagerName: "Finder",
  pendingExternalPdf: null,
  renderToken: 0,
  activeLoader: null,
  loaderTimer: null,
  loaderStartedAt: 0,
  progressPoller: null,
  pendingLoaderCloseOnRender: false,
  toolMode: "select",
  selectTypeFilter: "all",
  pageElements: [],
  pageSpotColors: [],
  elementsCacheKey: null,
  selectedIds: [],
  overlappingIds: [],
  hoveredId: null,
  marquee: null,
  editHistory: [],
  editorDraft: null,
  livePreviewEnabled: true,
  previewActive: false,
  previewLoading: false,
  previewTimer: null,
  previewAbort: null,
  previewObjectUrl: null,
  basePageImageUrl: null,
  separations: [],
  enabledPlates: null,
  plateGray: false,
  separationsCacheKey: null,
  probeTimer: null,
  probeAbort: null,
  compareBeforePath: null,
  compareEnabled: false,
  compareSplitPct: 50,
};

const ACTION_LABELS = {
  set_page_boxes: "Définir TrimBox & BleedBox",
  add_bleed_mirror: "Générer fond perdu (Miroir 3 mm)",
  add_crop_marks: "Ajouter traits de coupe (Hirondelles)",
  convert_rgb_to_cmyk: "Convertir RVB → CMJN",
  convert_to_icc_profile: "Convertir profil CMJN (FOGRA51 / FOGRA52)",
  enforce_black_text: "Forcer texte noir 100% K + Surimpression",
  overprint_black: "Surimpression du noir 100% K",
  downsample_images: "Rééchantillonner images (DPI)",
  clamp_tac: "Limiter taux d'encrage (TAC)",
  scale_or_center_page: "Mettre à l'échelle / Centrer",
  remove_hidden_layers: "Supprimer calques masqués (OCG)",
  convert_spots_to_cmyk: "Convertir Tons directs → CMJN",
  rename_spot_color: "Renommer un Ton direct",
  flatten_transparencies: "Aplatir transparences (CMJN)",
};

function labelForAction(action) {
  if (ACTION_LABELS[action]) return ACTION_LABELS[action];
  const cat = state.catalog.find((c) => c.action === action);
  return cat ? cat.label : action;
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} o`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} Ko`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} Mo`;
}

function formatElapsed(ms) {
  const secs = Math.max(0, Math.floor(ms / 1000));
  const mm = String(Math.floor(secs / 60)).padStart(2, "0");
  const ss = String(secs % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

function makeJobId(prefix = "job") {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

const $ = (id) => document.getElementById(id);

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg, duration = 3500) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), duration);
}

async function api(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json();
  if (res.status === 401 && data.locked) {
    showPinLockOverlay(data);
    throw new Error(data.error || "Activation requise");
  }
  if (!res.ok) throw new Error(data.error || "Erreur API");
  return data;
}

function updateStepper(stage) {
  const steps = [$("step-1"), $("step-2"), $("step-3")];
  steps.forEach((el, idx) => {
    if (!el) return;
    el.classList.remove("active", "done");
    const num = idx + 1;
    if (num < stage) el.classList.add("done");
    else if (num === stage) el.classList.add("active");
  });
}


function getSelectedProfile() {
  const pid = $("profile-select").value || "offset_cmyk_300";
  return state.profiles.find((p) => p.id === pid) || state.profiles[0] || null;
}


function setSyncStatus(text, mode = "ready") {
  const el = $("sync-status");
  if (!el) return;
  el.textContent = text;
  el.classList.remove("is-busy", "is-loading", "is-fixing", "is-recheck", "is-error");
  if (mode === "loading") el.classList.add("is-busy", "is-loading");
  else if (mode === "fixing") el.classList.add("is-busy", "is-fixing");
  else if (mode === "recheck") el.classList.add("is-busy", "is-recheck");
  else if (mode === "error") el.classList.add("is-error");
}

function setButtonLoading(btn, loading, loadingLabel = "") {
  if (!btn) return;
  if (loading) {
    if (!btn.dataset.origHtml) {
      btn.dataset.origHtml = btn.innerHTML;
    }
    btn.disabled = true;
    btn.classList.add("is-loading");
    btn.innerHTML = `<span class="btn-spinner"></span><span>${escapeHtml(loadingLabel || btn.textContent.trim())}</span>`;
  } else {
    btn.classList.remove("is-loading");
    if (btn.dataset.origHtml) {
      btn.innerHTML = btn.dataset.origHtml;
      delete btn.dataset.origHtml;
    }
  }
}

function getPhaseVisualHtml(phase) {
  switch (phase) {
    case "select":
      return `<div class="anim-select"><span class="ripple"></span><span class="ripple r2"></span><span class="folder-glyph"></span></div>`;
    case "upload":
      return `<div class="anim-upload"><span class="orbit-ring"></span><div class="doc-box"><span class="upload-arrow">↑</span></div></div>`;
    case "fix":
      return `<div class="anim-cmyk"><div class="cmyk-rotor"><span class="ink ink-c"></span><span class="ink ink-m"></span><span class="ink ink-y"></span><span class="ink ink-k"></span></div><div class="cmyk-core">⚡</div></div>`;
    case "save":
      return `<div class="anim-save"><span class="save-ring"></span><div class="save-doc">↓</div></div>`;
    case "recheck":
      return `<div class="anim-scan is-recheck"><span class="scan-line-bar"></span><span class="scan-line-bar short"></span><span class="scan-line-bar"></span><span class="laser"></span></div>`;
    case "render":
      return `<div class="anim-render"><span></span><span></span><span></span><span></span></div>`;
    case "analyze":
    default:
      return `<div class="anim-scan"><span class="scan-line-bar"></span><span class="scan-line-bar short"></span><span class="scan-line-bar"></span><span class="laser"></span></div>`;
  }
}

function renderLoaderSteps(steps, activeStepIndex, layout) {
  const listEl = $("op-loader-steps");
  if (!listEl) return;
  listEl.className = `op-loader-steps ${layout === "checklist" ? "checklist" : "horizontal"}`;
  if (!steps || !steps.length) {
    listEl.innerHTML = "";
    return;
  }
  listEl.innerHTML = steps
    .map((label, idx) => {
      const cls = idx < activeStepIndex ? "is-done" : idx === activeStepIndex ? "is-active" : "is-pending";
      if (layout === "checklist") {
        const icon =
          cls === "is-done"
            ? "✓"
            : cls === "is-active"
              ? `<span class="mini-spinner"></span>`
              : `<span class="op-step-dot"></span>`;
        return `<li class="op-step ${cls}"><span class="op-step-icon">${icon}</span><span>${escapeHtml(label)}</span></li>`;
      }
      const prefix = cls === "is-done" ? "✓" : `${idx + 1}.`;
      return `<li class="op-step ${cls}"><span>${prefix}</span><span>${escapeHtml(label)}</span></li>`;
    })
    .join("");
}

function renderOperationLoaderState() {
  const cfg = state.activeLoader;
  if (!cfg) return;
  const overlay = $("operation-loader");
  const card = $("op-loader-card");
  const visual = $("op-loader-visual");
  const badgeEl = $("op-loader-phase-badge");
  const titleEl = $("op-loader-title");
  const detailEl = $("op-loader-detail");
  const fillEl = $("op-progress-fill");
  const pctEl = $("op-progress-percent");

  overlay.classList.remove("hidden");
  card.dataset.phase = cfg.phase || "analyze";
  if (visual.dataset.renderedPhase !== cfg.phase) {
    visual.dataset.phase = cfg.phase;
    visual.dataset.renderedPhase = cfg.phase;
    visual.innerHTML = getPhaseVisualHtml(cfg.phase);
  }

  badgeEl.textContent = cfg.badge || "Traitement";
  titleEl.textContent = cfg.title || "Chargement…";
  detailEl.textContent = cfg.detail || "";

  if (cfg.indeterminate) {
    fillEl.classList.add("indeterminate");
    fillEl.style.width = "42%";
    pctEl.textContent = "En attente…";
  } else {
    fillEl.classList.remove("indeterminate");
    const pct = Math.max(0, Math.min(100, Math.round(cfg.percent ?? 0)));
    fillEl.style.width = `${pct}%`;
    pctEl.textContent = `${pct}%`;
  }

  const layout = cfg.workflow === "fix" ? "checklist" : "horizontal";
  renderLoaderSteps(cfg.steps || [], cfg.activeStepIndex ?? 0, layout);
}

function showOperationLoader(cfg) {
  state.pendingLoaderCloseOnRender = false;
  state.activeLoader = { ...cfg };
  state.loaderStartedAt = Date.now();
  $("op-progress-elapsed").textContent = "00:00";
  clearInterval(state.loaderTimer);
  state.loaderTimer = setInterval(() => {
    if (!state.activeLoader) return;
    $("op-progress-elapsed").textContent = formatElapsed(Date.now() - state.loaderStartedAt);
  }, 1000);
  renderOperationLoaderState();
}

function updateOperationLoader(patch) {
  if (!state.activeLoader) {
    showOperationLoader(patch);
    return;
  }
  state.activeLoader = { ...state.activeLoader, ...patch };
  renderOperationLoaderState();
}

function hideOperationLoader() {
  clearInterval(state.loaderTimer);
  state.loaderTimer = null;
  stopProgressPolling();
  state.activeLoader = null;
  state.pendingLoaderCloseOnRender = false;
  const overlay = $("operation-loader");
  if (overlay) overlay.classList.add("hidden");
  const visual = $("op-loader-visual");
  if (visual) delete visual.dataset.renderedPhase;
}

function stopProgressPolling() {
  if (state.progressPoller) {
    clearInterval(state.progressPoller.timer);
    state.progressPoller.stopped = true;
    state.progressPoller = null;
  }
}

function startProgressPolling(jobId, onProgress) {
  stopProgressPolling();
  const token = { stopped: false, inFlight: false, timer: null };
  state.progressPoller = token;

  const pollOnce = async () => {
    if (token.stopped || token.inFlight) return;
    token.inFlight = true;
    try {
      const res = await fetch(`/api/progress?job_id=${encodeURIComponent(jobId)}`);
      if (!res.ok || token.stopped) return;
      const data = await res.json();
      if (!token.stopped && data && data.stage && data.stage !== "idle") {
        onProgress(data);
      }
    } catch {
      // Ignore transient poll errors
    } finally {
      token.inFlight = false;
    }
  };

  token.timer = setInterval(pollOnce, 200);
  pollOnce();
}

function uploadPdfWithProgress(file, onPercent) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload-pdf", true);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && e.total > 0) {
        onPercent(Math.round((e.loaded / e.total) * 100));
      }
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {
        data = {};
      }
      if (xhr.status === 401 && data.locked) {
        showPinLockOverlay(data);
        reject(new Error(data.error || "Activation requise"));
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new Error(data.error || "Erreur lors de l'import du PDF"));
        return;
      }
      resolve(data);
    };
    xhr.onerror = () => reject(new Error("Erreur réseau lors de l'import du PDF"));
    const fd = new FormData();
    fd.append("file", file);
    xhr.send(fd);
  });
}

function renderEmptyCanvasPrompt() {
  $("empty-canvas").innerHTML = `
    <div class="empty-card">
      <div class="empty-icon">📄</div>
      <h2>Glissez-déposez un PDF ici</h2>
      <p>Ou déposez vos PDF dans <strong>PrintGuard - Dépôt</strong> sur le Bureau, ou lancez <strong>Modules externes / Extensions → PrintGuard Pro</strong> depuis Acrobat Pro 26.1.</p>
    </div>`;
}


const STANDARD_SPOT_PRESETS = [
  { name: "CutContour", alt: [0, 100, 0, 0] },
  { name: "Crease", alt: [100, 0, 100, 0] },
  { name: "Varnish", alt: [0, 0, 35, 0] },
  { name: "White", alt: [0, 0, 0, 0] },
  { name: "PANTONE 485 C", alt: [0, 95, 100, 0] },
  { name: "PANTONE Reflex Blue C", alt: [100, 82, 0, 2] },
  { name: "PANTONE 300 C", alt: [100, 44, 0, 0] },
  { name: "PANTONE Black C", alt: [0, 0, 0, 100] },
  { name: "All", alt: [100, 100, 100, 100] },
];

function cmykPctToRgb255(cmyk) {
  const c = (cmyk[0] || 0) / 100;
  const m = (cmyk[1] || 0) / 100;
  const y = (cmyk[2] || 0) / 100;
  const k = (cmyk[3] || 0) / 100;
  return [
    Math.round(255 * (1 - c) * (1 - k)),
    Math.round(255 * (1 - m) * (1 - k)),
    Math.round(255 * (1 - y) * (1 - k)),
  ];
}

function rgb255ToCmykPct(rgb) {
  const r = Math.max(0, Math.min(255, rgb[0] || 0)) / 255;
  const g = Math.max(0, Math.min(255, rgb[1] || 0)) / 255;
  const b = Math.max(0, Math.min(255, rgb[2] || 0)) / 255;
  if (Math.abs(r - g) < 0.02 && Math.abs(g - b) < 0.02) {
    return [0, 0, 0, Math.round((1 - (r + g + b) / 3) * 100)];
  }
  const k = 1 - Math.max(r, g, b);
  if (k >= 0.999) return [0, 0, 0, 100];
  const c = ((1 - r - k) / (1 - k)) * 100;
  const m = ((1 - g - k) / (1 - k)) * 100;
  const y = ((1 - b - k) / (1 - k)) * 100;
  return [Math.round(c), Math.round(m), Math.round(y), Math.round(k)];
}

function rgb255ToHex(rgb) {
  return (
    "#" +
    [0, 1, 2]
      .map((i) => Math.max(0, Math.min(255, Math.round(rgb[i] || 0))).toString(16).padStart(2, "0"))
      .join("")
  );
}

function hexToRgb255(hex) {
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || "");
  if (!m) return [0, 0, 0];
  return [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)];
}

