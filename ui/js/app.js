// PrintGuard Studio — Application Bootstrap, Preflight, Actions & Event Bindings

function applyRuntimeModeUi(info) {
  if (!info) return;
  if (typeof info.standalone === "boolean") state.standalone = info.standalone;
  if (typeof info.platform === "string" && info.platform) state.platform = info.platform;
  if (typeof info.acrobat_installed === "boolean") state.acrobatInstalled = info.acrobat_installed;
  if (info.external_viewer_name) state.externalViewerName = info.external_viewer_name;
  if (info.file_manager_name) state.fileManagerName = info.file_manager_name;

  const isWin = state.platform === "windows";
  const hasAcrobat = state.acrobatInstalled;
  const fallbackViewer = isWin ? "Lecteur PDF" : "Aperçu";

  if ($("app-mode-label")) {
    if (state.standalone) {
      $("app-mode-label").textContent = isWin ? "Windows 64 bits" : "Application Standalone";
    } else {
      $("app-mode-label").textContent = "Acrobat Pro 26.1";
    }
  }

  if ($("btn-open-acrobat")) {
    $("btn-open-acrobat").textContent = hasAcrobat
      ? "↗️ Ouvrir dans Acrobat"
      : (isWin ? "👁️ Ouvrir le PDF" : "👁️ Ouvrir dans Aperçu");
    $("btn-open-acrobat").title = hasAcrobat
      ? "Ouvrir le PDF actif dans Adobe Acrobat Pro"
      : `Ouvrir le PDF actif dans ${fallbackViewer}`;
  }
  if ($("btn-annotate-acrobat")) {
    $("btn-annotate-acrobat").textContent = hasAcrobat
      ? "💬 Annoter & Ouvrir dans Acrobat"
      : (isWin ? "💬 PDF annoté & Ouvrir" : "💬 PDF annoté & Ouvrir dans Aperçu");
  }
  if ($("btn-reveal-finder")) {
    $("btn-reveal-finder").textContent = isWin
      ? "📂 Afficher dans l'Explorateur"
      : "📂 Afficher dans le Finder";
  }
  if ($("hf-opt-acrobat-label")) {
    $("hf-opt-acrobat-label").textContent = hasAcrobat
      ? "Ouvrir Acrobat"
      : (isWin ? "Ouvrir PDF" : "Ouvrir Aperçu");
  }
  if ($("upd-pin-notice") && state.standalone) {
    $("upd-pin-notice").innerHTML = isWin
      ? "ℹ️ <strong>Mise à jour Windows :</strong> téléchargez puis lancez l'installeur (ou extrayez le ZIP). Votre code PIN et vos Hotfolders restent conservés."
      : "ℹ️ <strong>Mise à jour Standalone :</strong> ouvrez le <code>.dmg</code> téléchargé puis glissez <code>PrintGuard Pro.app</code> dans <code>/Applications</code>. Votre code PIN et vos Hotfolders restent conservés.";
  }
  if ($("btn-lock-app")) {
    $("btn-lock-app").textContent = isWin ? "🔒 Verrouiller ce PC" : "🔒 Verrouiller ce Mac";
  }
}

function showPinLockOverlay(authStatus) {
  const overlay = $("pin-lock-overlay");
  const unconf = $("pin-unconfigured-box");
  const unconfCli = $("pin-unconfigured-cli");
  const setupForm = $("pin-setup-form");
  const setupErr = $("pin-setup-error");
  const form = $("pin-unlock-form");
  const errEl = $("pin-error");
  overlay.classList.remove("hidden");
  if (authStatus && typeof authStatus.standalone === "boolean") {
    state.standalone = authStatus.standalone;
  }
  if (authStatus && typeof authStatus.platform === "string" && authStatus.platform) {
    state.platform = authStatus.platform;
  }
  const machineLabel = state.platform === "windows" ? "PC" : "Mac";
  if ($("pin-lock-subtitle")) $("pin-lock-subtitle").textContent = `Activation requise sur ce ${machineLabel}`;
  if ($("pin-setup-desc")) {
    $("pin-setup-desc").textContent = `Premier lancement : créez votre code PIN secret pour protéger et activer PrintGuard Pro sur ce ${machineLabel}.`;
  }
  if ($("pin-unlock-desc")) {
    $("pin-unlock-desc").textContent = `Saisissez votre code PIN pour activer PrintGuard Pro sur ce poste (lié à l'identifiant matériel du ${machineLabel}).`;
  }
  if ($("btn-unlock-pin")) {
    $("btn-unlock-pin").textContent = `🔓 Activer sur ce ${machineLabel}`;
  }

  if (authStatus && authStatus.pin_configured === false) {
    unconf.classList.remove("hidden");
    form.classList.add("hidden");
    if (state.standalone && setupForm && unconfCli) {
      unconfCli.classList.add("hidden");
      setupForm.classList.remove("hidden");
      if (setupErr) setupErr.classList.add("hidden");
      setTimeout(() => $("pin-setup-input")?.focus(), 50);
    } else if (setupForm && unconfCli) {
      unconfCli.classList.remove("hidden");
      setupForm.classList.add("hidden");
    }
  } else {
    unconf.classList.add("hidden");
    form.classList.remove("hidden");
    if (authStatus && authStatus.cooldown_seconds > 0) {
      errEl.textContent = `Verrouillage temporaire (${authStatus.cooldown_seconds} s).`;
      errEl.classList.remove("hidden");
    } else if (authStatus && authStatus.error) {
      errEl.textContent = authStatus.error;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }
    setTimeout(() => $("pin-input")?.focus(), 50);
  }
}

function hidePinLockOverlay() {
  $("pin-lock-overlay").classList.add("hidden");
  $("pin-input").value = "";
  $("pin-error").classList.add("hidden");
  if ($("pin-setup-input")) $("pin-setup-input").value = "";
  if ($("pin-setup-confirm")) $("pin-setup-confirm").value = "";
  if ($("pin-setup-error")) $("pin-setup-error").classList.add("hidden");
}


async function bootstrap() {
  const auth = await api("/api/auth/status");
  if (auth.locked) {
    showPinLockOverlay(auth);
    return;
  }
  hidePinLockOverlay();

  const [profData, alData, stData, hfData, healthData] = await Promise.all([
    api("/api/profiles"),
    api("/api/action-lists"),
    api("/api/state"),
    api("/api/hotfolder/status").catch(() => null),
    api("/api/health").catch(() => null),
  ]);
  if (healthData?.version && $("app-version-label")) {
    $("app-version-label").textContent = `v${healthData.version}`;
  }
  if (healthData) {
    applyRuntimeModeUi(healthData);
  }
  state.profiles = profData.profiles;
  state.actionLists = alData.action_lists;
  state.catalog = alData.catalog;
  if (hfData) {
    state.hotfolder = hfData;
    state.lastHotfolderTs = hfData.last_event_ts || 0;
    state.lastHotfolderJobId = hfData.history?.[0]?.id || null;
  }

  renderProfiles();
  renderActionLists();
  renderCatalog();
  renderHotfolder();
  updateStepper(1);

  checkForUpdates({ force: false, openModalIfAvailable: false, showUpToDateToast: false });

  if (stData.active_pdf) {
    state.pdfPath = stData.active_pdf;
    state.lastAcrobatSyncTs = stData.acrobat_sync_ts || 0;
    state.currentPage = stData.acrobat_page || 1;
    if (stData.last_analysis && stData.last_analysis.document?.file_path === stData.active_pdf) {
      applyAnalysis(stData.last_analysis, stData.acrobat_page || 1, true);
    } else {
      await runPreflight();
    }
  }

  state.bootstrapped = true;
  if (!state.pollerStarted) {
    state.pollerStarted = true;
    setInterval(pollAcrobatSync, 2500);
  }
  if (state.pendingExternalPdf) {
    const queuedPath = state.pendingExternalPdf;
    state.pendingExternalPdf = null;
    await window.printguardHandleExternalPdf(queuedPath);
  }
}

async function pollAcrobatSync() {
  if (state.busy) return;
  try {
    const st = await api("/api/health");
    if (st.locked) {
      showPinLockOverlay(st);
      return;
    }
    const hfTs = st.hotfolder_last_ts || 0;
    const hfJobFile = st.hotfolder_current_job?.file_name || null;
    const curHfFile = state.hotfolder?.current_job?.file_name || null;
    if (hfTs > state.lastHotfolderTs || hfJobFile !== curHfFile) {
      state.lastHotfolderTs = hfTs;
      try {
        const hfData = await api("/api/hotfolder/status");
        const prevTopId = state.lastHotfolderJobId;
        state.hotfolder = hfData;
        renderHotfolder();
        const topJob = hfData.history?.[0];
        if (topJob && topJob.id !== prevTopId) {
          state.lastHotfolderJobId = topJob.id;
          if (topJob.status === "ERROR") {
            showToast(`Hotfolder : erreur sur ${topJob.source_name}`);
          } else {
            showToast(`Hotfolder : ${topJob.output_name} prêt dans Sortie`);
          }
        }
      } catch {
        // Ignore transient hotfolder polling errors
      }
    }
    const syncTs = st.acrobat_sync_ts || 0;
    if (syncTs > state.lastAcrobatSyncTs && st.active_pdf) {
      state.lastAcrobatSyncTs = syncTs;
      state.pdfPath = st.active_pdf;
      state.currentPage = st.acrobat_page || 1;
      const full = await api("/api/state");
      if (full.last_analysis && full.last_analysis.document?.file_path === st.active_pdf) {
        applyAnalysis(full.last_analysis, full.acrobat_page || 1, true);
        showToast(state.standalone ? "Document PDF mis à jour" : "Synchronisé avec Adobe Acrobat Pro 26.1");
      } else {
        await runPreflight();
        showToast(state.standalone ? "Document PDF mis à jour" : "Synchronisé avec Adobe Acrobat Pro 26.1");
      }
    }
  } catch {
    // Ignore transient polling errors
  }
}

function renderProfiles() {
  const opts = state.profiles
    .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`)
    .join("");
  $("profile-select").innerHTML = opts;
  if ($("hf-profile")) {
    $("hf-profile").innerHTML = opts;
    if (state.hotfolder?.config?.profile_id) {
      $("hf-profile").value = state.hotfolder.config.profile_id;
    }
  }
  if ($("hf-new-profile")) {
    $("hf-new-profile").innerHTML = opts;
  }
}

function renderActionLists() {
  const alOpts = state.actionLists
    .map((al) => `<option value="${escapeHtml(al.id)}">${escapeHtml(al.name)}</option>`)
    .join("");
  const hfSel = $("hf-action-list");
  if (hfSel) {
    hfSel.innerHTML = alOpts;
    if (state.hotfolder?.config?.action_list_id) {
      hfSel.value = state.hotfolder.config.action_list_id;
    }
  }
  if ($("hf-new-action")) {
    $("hf-new-action").innerHTML = alOpts;
  }
  const listEl = $("action-cards-list");
  listEl.innerHTML = state.actionLists
    .map(
      (al) => `
      <div class="action-card">
        <div class="action-card-title">${escapeHtml(al.name)}</div>
        <div class="action-card-desc">${escapeHtml(al.description || "")}</div>
        <div class="action-card-btns">
          <button class="btn btn-primary btn-compact flex-1 run-al-btn" data-id="${escapeHtml(al.id)}" data-acrobat="0" ${state.pdfPath ? "" : "disabled"}>⚡ Exécuter</button>
          <button class="btn btn-secondary btn-compact run-al-btn" data-id="${escapeHtml(al.id)}" data-acrobat="1" ${state.pdfPath ? "" : "disabled"} title="${escapeHtml(state.acrobatInstalled ? "Exécuter et ouvrir dans Acrobat" : (state.platform === "windows" ? "Exécuter et ouvrir le PDF" : "Exécuter et ouvrir dans Aperçu"))}">${state.acrobatInstalled ? "+ Acrobat" : (state.platform === "windows" ? "+ Ouvrir" : "+ Aperçu")}</button>
        </div>
      </div>`
    )
    .join("");

  listEl.querySelectorAll(".run-al-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const al = state.actionLists.find((a) => a.id === btn.dataset.id);
      if (al) executeSteps(al.steps, btn.dataset.acrobat === "1", { title: al.name, triggerBtn: btn });
    });
  });
}

function renderCatalog() {
  $("step-catalog-select").innerHTML = state.catalog
    .map((c) => `<option value="${escapeHtml(c.action)}">${escapeHtml(c.label)}</option>`)
    .join("");
}

function renderBuilderSteps() {
  const wrap = $("builder-steps");
  if (!state.builderSteps.length) {
    wrap.innerHTML = `<div class="empty-hint">Ajoutez des actions pour composer votre recette.</div>`;
    $("btn-run-custom-steps").disabled = true;
    return;
  }
  $("btn-run-custom-steps").disabled = !state.pdfPath;
  wrap.innerHTML = state.builderSteps
    .map((s, idx) => {
      const cat = state.catalog.find((c) => c.action === s.action);
      const paramInputs = Object.entries(s.params || {})
        .map(([k, v]) => {
          const inputType = typeof v === "number" ? "number" : typeof v === "boolean" ? "checkbox" : "text";
          if (k === "profile") {
            const allowEmpty = s.action !== "convert_to_icc_profile";
            return `<label class="muted-text">${escapeHtml(k)}
              <select class="input param-inp" style="padding:3px 5px;margin-top:2px;" data-idx="${idx}" data-key="${escapeHtml(k)}">
                ${allowEmpty ? `<option value="" ${!v ? "selected" : ""}>Standard (CMJN GCR)</option>` : ""}
                <option value="FOGRA51" ${String(v).toUpperCase() === "FOGRA51" ? "selected" : ""}>FOGRA51 — Papier couché (PSO Coated v3)</option>
                <option value="FOGRA52" ${String(v).toUpperCase() === "FOGRA52" ? "selected" : ""}>FOGRA52 — Papier offset / non couché (PSO Uncoated v3)</option>
              </select>
            </label>`;
          }
          if (inputType === "checkbox") {
            return `<label class="toggle"><input type="checkbox" class="param-inp" data-idx="${idx}" data-key="${escapeHtml(k)}" ${v ? "checked" : ""} /> ${escapeHtml(k)}</label>`;
          }
          return `<label class="muted-text">${escapeHtml(k)} <input type="${inputType}" step="any" class="input param-inp" style="padding:3px 5px;margin-top:2px;" data-idx="${idx}" data-key="${escapeHtml(k)}" value="${escapeHtml(v)}" /></label>`;
        })
        .join("");

      return `
        <div class="step-item" style="flex-direction:column;align-items:stretch;">
          <div class="row-between">
            <strong>${idx + 1}. ${escapeHtml(cat ? cat.label : s.action)}</strong>
            <div class="row-gap">
              <button class="btn btn-icon step-up" data-idx="${idx}" ${idx === 0 ? "disabled" : ""}>↑</button>
              <button class="btn btn-icon step-down" data-idx="${idx}" ${idx === state.builderSteps.length - 1 ? "disabled" : ""}>↓</button>
              <button class="btn btn-icon step-del" data-idx="${idx}">✕</button>
            </div>
          </div>
          ${paramInputs ? `<div class="grid-2" style="margin-top:4px;">${paramInputs}</div>` : ""}
        </div>`;
    })
    .join("");

  wrap.querySelectorAll(".param-inp").forEach((inp) => {
    inp.addEventListener("change", () => {
      const i = Number(inp.dataset.idx);
      const k = inp.dataset.key;
      const cur = state.builderSteps[i].params[k];
      if (typeof cur === "boolean") state.builderSteps[i].params[k] = inp.checked;
      else if (typeof cur === "number") state.builderSteps[i].params[k] = parseFloat(inp.value) || 0;
      else state.builderSteps[i].params[k] = inp.value;
    });
  });

  wrap.querySelectorAll(".step-up").forEach((btn) =>
    btn.addEventListener("click", () => {
      const i = Number(btn.dataset.idx);
      if (i > 0) {
        [state.builderSteps[i - 1], state.builderSteps[i]] = [state.builderSteps[i], state.builderSteps[i - 1]];
        renderBuilderSteps();
      }
    })
  );
  wrap.querySelectorAll(".step-down").forEach((btn) =>
    btn.addEventListener("click", () => {
      const i = Number(btn.dataset.idx);
      if (i < state.builderSteps.length - 1) {
        [state.builderSteps[i], state.builderSteps[i + 1]] = [state.builderSteps[i + 1], state.builderSteps[i]];
        renderBuilderSteps();
      }
    })
  );
  wrap.querySelectorAll(".step-del").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.builderSteps.splice(Number(btn.dataset.idx), 1);
      renderBuilderSteps();
    })
  );
}


function renderIssuesSkeleton() {
  $("issues-list").innerHTML = `
    <div class="issues-loading">
      <div class="skeleton-bar"></div>
      <div class="skeleton-bar"></div>
      <div class="skeleton-bar"></div>
    </div>`;
}

function enablePdfControls(enabled) {
  [
    "btn-run-preflight",
    "btn-annotate-acrobat",
    "btn-html-report",
    "btn-reveal-finder",
    "btn-open-acrobat",
    "btn-apply-boxes",
    "btn-zoom-fit",
    "btn-verdict-fix",
  ].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = !enabled;
  });
  $("btn-run-custom-steps").disabled = !(enabled && state.builderSteps.length);
  document.querySelectorAll(".run-al-btn, .quick-fix-btn").forEach((btn) => (btn.disabled = !enabled));
  updateToolbarButtonsState();
}

function prepareNewFileUi(fileName) {
  state.analysis = null;
  state.highlightBbox = null;
  state.pageElements = [];
  state.pageSpotColors = [];
  state.elementsCacheKey = null;
  state.selectedIds = [];
  state.overlappingIds = [];
  state.hoveredId = null;
  state.editorDraft = null;
  state.separations = [];
  state.enabledPlates = null;
  state.separationsCacheKey = null;
  hideInkProbeHud();
  setCompareEnabled(false);
  renderSeparationsPanel();
  enablePdfControls(false);
  renderSelectedObjectEditor();
  updateStepper(2);
  $("page-stage").classList.add("hidden");
  $("page-img").removeAttribute("src");
  $("page-overlay").innerHTML = "";
  $("empty-canvas").classList.remove("hidden");
  renderEmptyCanvasPrompt();
  renderIssuesSkeleton();
  $("verdict-banner").classList.add("hidden");
  if (fileName) {
    $("active-file-label").textContent = fileName;
  }
}

async function runPreflight({ fromLoadWorkflow = false, fileName = null } = {}) {
  if (!state.pdfPath) return;
  state.busy = true;
  setSyncStatus("Analyse…", "loading");
  const isNewFile = !state.analysis || state.analysis.document?.file_path !== state.pdfPath;
  const displayName = fileName || state.pdfPath.split("/").pop();
  const recheckBtn = fromLoadWorkflow ? null : $("btn-run-preflight");

  if (isNewFile && !fromLoadWorkflow) {
    prepareNewFileUi(displayName);
  }
  enablePdfControls(false);
  if (recheckBtn) {
    setButtonLoading(recheckBtn, true, "Contrôle…");
  }

  const jobId = makeJobId("analyze");
  if (fromLoadWorkflow) {
    updateOperationLoader({
      workflow: "load",
      phase: "analyze",
      badge: "Analyse prépresse",
      title: `Analyse : ${displayName}`,
      detail: "Lecture des métadonnées et contrôle des pages…",
      indeterminate: false,
      percent: 28,
      steps: ["Fichier", "Analyse", "Aperçu"],
      activeStepIndex: 1,
    });
  } else {
    showOperationLoader({
      workflow: "load",
      phase: "analyze",
      badge: "Analyse prépresse",
      title: `Analyse : ${displayName}`,
      detail: "Inspection des boîtes, polices, DPI, colorimétrie & TAC…",
      indeterminate: false,
      percent: 6,
      steps: ["Analyse", "Aperçu"],
      activeStepIndex: 0,
    });
  }

  startProgressPolling(jobId, (ev) => {
    const rawPct = Number(ev.percent || 0);
    const uiPct = fromLoadWorkflow ? 26 + Math.round((rawPct / 100) * 64) : Math.round(rawPct * 0.9);
    updateOperationLoader({
      phase: "analyze",
      badge: "Analyse prépresse",
      title: ev.label || `Analyse : ${displayName}`,
      detail: ev.detail || "Inspection prépresse en cours…",
      indeterminate: false,
      percent: Math.max(state.activeLoader?.percent || 0, uiPct),
    });
  });

  try {
    const profileId = $("profile-select").value || "offset_cmyk_300";
    const analysis = await api("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: state.pdfPath, profile_id: profileId, job_id: jobId }),
    });
    stopProgressPolling();
    const steps = fromLoadWorkflow ? ["Fichier", "Analyse", "Aperçu"] : ["Analyse", "Aperçu"];
    updateOperationLoader({
      phase: "render",
      badge: "Rendu aperçu",
      title: "Rendu de l'aperçu PDF…",
      detail: `Affichage de la page ${state.currentPage} / ${analysis.document.page_count}`,
      indeterminate: false,
      percent: 94,
      steps,
      activeStepIndex: steps.length - 1,
    });
    state.pendingLoaderCloseOnRender = true;
    applyAnalysis(analysis, state.currentPage, isNewFile);
    setSyncStatus("À jour", "ready");
  } catch (err) {
    hideOperationLoader();
    if (state.analysis) {
      enablePdfControls(true);
    } else {
      renderEmptyCanvasPrompt();
      $("issues-list").innerHTML = `<div class="empty-hint">Ouvrez un PDF ou lancez le contrôle depuis Acrobat Pro.</div>`;
    }
    setSyncStatus("Erreur", "error");
    showToast(err.message);
  } finally {
    if (recheckBtn) {
      setButtonLoading(recheckBtn, false);
    }
    enablePdfControls(Boolean(state.analysis));
    state.busy = false;
  }
}

function renderVerdictBanner(analysis) {
  const banner = $("verdict-banner");
  const titleEl = $("verdict-title");
  const subEl = $("verdict-sub");
  const fixBtn = $("btn-verdict-fix");

  banner.classList.remove("hidden", "passed", "warning", "failed");
  const errs = analysis.summary.errors || 0;
  const warns = analysis.summary.warnings || 0;
  $("sum-errors").textContent = errs;
  $("sum-warnings").textContent = warns;

  if (analysis.status === "PASSED") {
    banner.classList.add("passed");
    titleEl.textContent = "✅ Prêt pour l'impression";
    subEl.textContent = `${analysis.document.page_count} page(s) conformes au profil.`;
    fixBtn.classList.add("hidden");
    updateStepper(3);
  } else if (analysis.status === "WARNING") {
    banner.classList.add("warning");
    titleEl.textContent = "⚠️ À vérifier avant impression";
    subEl.textContent = `${warns} avertissement(s) détecté(s).`;
    const hasFixable = (analysis.issues || []).some((i) => i.fixable);
    fixBtn.classList.toggle("hidden", !hasFixable);
    updateStepper(2);
  } else {
    banner.classList.add("failed");
    titleEl.textContent = "🛑 Corrections requises";
    subEl.textContent = `${errs} erreur(s) bloquante(s) détectée(s).`;
    const hasFixable = (analysis.issues || []).some((i) => i.fixable);
    fixBtn.classList.toggle("hidden", !hasFixable);
    updateStepper(2);
  }
}

function applyAnalysis(analysis, targetPage = 1, fitToView = false) {
  const prevPath = state.analysis?.document?.file_path;
  state.analysis = analysis;
  state.pdfPath = analysis.document.file_path;
  state.currentPage = Math.max(1, Math.min(analysis.document.page_count, targetPage));
  state.highlightBbox = null;
  if (fitToView || prevPath !== state.pdfPath) {
    state.autoFitPending = true;
    state.expandedGroups.clear();
    state.showAllGroups.clear();
  }

  $("active-file-label").textContent = analysis.document.file_name;
  $("active-file-label").title = analysis.document.file_path;
  enablePdfControls(true);

  renderVerdictBanner(analysis);
  renderIssues();
  renderAssets();
  renderPage();
}

function renderIssues() {
  const list = $("issues-list");
  if (!state.analysis) return;

  const filtered = state.analysis.issues.filter((i) => {
    if (state.issueFilter !== "all" && i.severity !== state.issueFilter) return false;
    if (state.currentPageOnly && i.page !== state.currentPage) return false;
    return true;
  });

  if (!filtered.length) {
    list.innerHTML = `<div class="empty-hint">Aucune anomalie dans cette vue.</div>`;
    return;
  }

  // Group issues by category for cognitive chunking
  const groupsMap = new Map();
  for (const iss of filtered) {
    const cat = iss.category || "Autres";
    if (!groupsMap.has(cat)) groupsMap.set(cat, []);
    groupsMap.get(cat).push(iss);
  }

  // Auto-expand first group on initial load
  if (state.expandedGroups.size === 0 && groupsMap.size > 0) {
    state.expandedGroups.add(groupsMap.keys().next().value);
  }

  const MAX_PER_GROUP = 30;
  let html = "";
  for (const [cat, items] of groupsMap.entries()) {
    const isExpanded = state.expandedGroups.has(cat);
    const showAll = state.showAllGroups.has(cat);
    const errCnt = items.filter((x) => x.severity === "error").length;
    const warnCnt = items.filter((x) => x.severity === "warning").length;
    const visibleItems = showAll ? items : items.slice(0, MAX_PER_GROUP);

    html += `
      <div class="issue-group ${isExpanded ? "" : "collapsed"}" data-cat="${escapeHtml(cat)}">
        <button class="issue-group-head" type="button">
          <span>${isExpanded ? "▾" : "▸"} ${escapeHtml(cat)}</span>
          <span class="issue-group-badges">
            ${errCnt ? `<span class="badge-err">${errCnt} err</span>` : ""}
            ${warnCnt ? `<span class="badge-warn">${warnCnt} al</span>` : ""}
          </span>
        </button>
        <div class="issue-group-body">
          ${visibleItems
            .map(
              (iss) => `
              <div class="issue-card ${escapeHtml(iss.severity)}" data-id="${escapeHtml(iss.id)}">
                <div class="issue-head">
                  <span><code>${escapeHtml(iss.code)}</code></span>
                  <span>${iss.page ? "Page " + escapeHtml(iss.page) : "Document"}</span>
                </div>
                <div class="issue-msg">${escapeHtml(iss.message)}</div>
                ${
                  iss.fixable && iss.suggested_action
                    ? `<div class="issue-fix"><button class="btn btn-secondary btn-compact quick-fix-btn" data-action="${escapeHtml(iss.suggested_action)}">⚡ Corriger</button></div>`
                    : ""
                }
              </div>`
            )
            .join("")}
          ${
            !showAll && items.length > MAX_PER_GROUP
              ? `<button class="btn btn-ghost btn-compact full-width show-all-group-btn" data-cat="${escapeHtml(cat)}">Afficher tout (${items.length} au total)</button>`
              : ""
          }
        </div>
      </div>`;
  }

  list.innerHTML = html;

  list.querySelectorAll(".issue-group-head").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cat = btn.parentElement.dataset.cat;
      if (state.expandedGroups.has(cat)) state.expandedGroups.delete(cat);
      else state.expandedGroups.add(cat);
      renderIssues();
    });
  });

  list.querySelectorAll(".show-all-group-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.showAllGroups.add(btn.dataset.cat);
      renderIssues();
    });
  });

  list.querySelectorAll(".issue-card").forEach((card) => {
    card.addEventListener("click", () => {
      const iss = state.analysis.issues.find((x) => x.id === card.dataset.id);
      if (!iss) return;
      state.highlightBbox = iss.bbox_pt || null;
      if (iss.page && iss.page !== state.currentPage) {
        state.currentPage = iss.page;
      }
      renderPage();
    });
  });

  list.querySelectorAll(".quick-fix-btn").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const actionName = btn.dataset.action;
      if (!state.pdfPath || !actionName) return;
      const cat = state.catalog.find((c) => c.action === actionName);
      await executeSteps(
        [{ action: actionName, params: { ...(cat ? cat.default_params : {}) } }],
        false,
        { title: cat ? cat.label : actionName, triggerBtn: btn }
      );
    });
  });
}

function renderAssets() {
  if (!state.analysis) return;
  const spots = state.analysis.summary.spot_colors || [];
  $("spots-list").innerHTML = spots.length
    ? spots.map((s) => `<div class="inspector-card">🎨 <strong>${escapeHtml(s)}</strong></div>`).join("")
    : `<div class="empty-hint">Aucun ton direct détecté.</div>`;

  const fonts = state.analysis.summary.fonts || [];
  $("fonts-list").innerHTML = fonts.length
    ? fonts
        .map(
          (f) => `
        <div class="inspector-card">
          <div><strong>${escapeHtml(f.name)}</strong> (${escapeHtml(f.type)})</div>
          <div class="muted-text">${f.embedded ? "✅ Incorporée" : "❌ NON incorporée"} · Pages : ${escapeHtml((f.pages || []).join(", "))}</div>
        </div>`
        )
        .join("")
    : `<div class="empty-hint">Aucune police détectée.</div>`;
}


async function executeSteps(steps, openInAcrobat = false, options = {}) {
  if (!state.pdfPath || !steps || !steps.length) return;
  state.busy = true;
  const triggerBtn = options.triggerBtn || null;
  const opTitle = options.title || "Correction automatique";
  const checklistSteps = [
    ...steps.map((s) => labelForAction(s.action)),
    "Enregistrement (_fixed.pdf)",
    "Re-contrôle prépresse",
    "Rendu de l'aperçu",
  ];
  const jobId = makeJobId("fix");

  enablePdfControls(false);
  if (triggerBtn) {
    setButtonLoading(triggerBtn, true, "Correction…");
  }
  setSyncStatus("Correction…", "fixing");

  showOperationLoader({
    workflow: "fix",
    phase: "fix",
    badge: "Correction automatique",
    title: opTitle,
    detail: `Préparation de ${steps.length} étape(s) sur le document…`,
    indeterminate: false,
    percent: 5,
    steps: checklistSteps,
    activeStepIndex: 0,
  });

  startProgressPolling(jobId, (ev) => {
    const stage = ev.stage || "fixing";
    if (stage === "saving" || stage === "saved") {
      updateOperationLoader({
        phase: "save",
        badge: "Enregistrement",
        title: ev.label || "Enregistrement du PDF corrigé…",
        detail: ev.detail || "",
        percent: Math.max(state.activeLoader?.percent || 0, Number(ev.percent || 62)),
        activeStepIndex: steps.length,
      });
    } else if (stage === "reanalyzing") {
      setSyncStatus("Re-contrôle…", "recheck");
      updateOperationLoader({
        phase: "recheck",
        badge: "Re-contrôle prépresse",
        title: ev.label || "Re-contrôle prépresse du PDF corrigé…",
        detail: ev.detail || "Vérification de conformité après correction…",
        percent: Math.max(state.activeLoader?.percent || 0, Number(ev.percent || 75)),
        activeStepIndex: steps.length + 1,
      });
    } else {
      const idx = Math.max(0, Math.min(steps.length - 1, Number(ev.step_index || 0)));
      updateOperationLoader({
        phase: "fix",
        badge: "Correction automatique",
        title: ev.label || opTitle,
        detail: ev.detail || `Étape ${idx + 1} / ${steps.length}`,
        percent: Math.max(state.activeLoader?.percent || 0, Number(ev.percent || 10)),
        activeStepIndex: idx,
      });
    }
  });

  try {
    const prevPath = state.pdfPath;
    const res = await api("/api/run-action-list", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: state.pdfPath,
        steps,
        profile_id: $("profile-select").value,
        open_in_acrobat: openInAcrobat,
        job_id: jobId,
      }),
    });
    stopProgressPolling();
    const logs = $("action-logs");
    logs.classList.remove("hidden");
    logs.innerHTML =
      `<strong>Sortie : ${escapeHtml(res.output_path)}</strong><br/>` +
      res.logs.map((l) => `• ${escapeHtml(l.message)}`).join("<br/>");
    if (res.analysis) {
      updateOperationLoader({
        phase: "render",
        badge: "Rendu aperçu",
        title: "Mise à jour de l'aperçu corrigé…",
        detail: res.analysis.document?.file_name || "",
        percent: 97,
        activeStepIndex: steps.length + 2,
      });
      state.pendingLoaderCloseOnRender = true;
      if (res.output_path && res.output_path !== prevPath) {
        state.compareBeforePath = prevPath;
      }
      applyAnalysis(res.analysis, state.currentPage, false);
      updateToolbarButtonsState();
    } else {
      hideOperationLoader();
    }
    updateStepper(3);
    showToast("Liste d'actions appliquée !");
    setSyncStatus("Corrigé", "ready");
  } catch (err) {
    hideOperationLoader();
    showToast(err.message);
    setSyncStatus("Erreur", "error");
  } finally {
    if (triggerBtn) {
      setButtonLoading(triggerBtn, false);
    }
    enablePdfControls(Boolean(state.analysis));
    state.busy = false;
  }
}

// Tabs & filters
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

document.querySelectorAll(".chip").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".chip").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.issueFilter = btn.dataset.filter;
    renderIssues();
  });
});

$("chk-current-page-only").addEventListener("change", (e) => {
  state.currentPageOnly = e.target.checked;
  renderIssues();
});

// Export dropdown menu
$("btn-export-menu").addEventListener("click", (e) => {
  e.stopPropagation();
  const menu = $("export-menu");
  const isHidden = menu.classList.toggle("hidden");
  $("btn-export-menu").setAttribute("aria-expanded", String(!isHidden));
});
document.addEventListener("click", () => {
  $("export-menu").classList.add("hidden");
  $("btn-export-menu").setAttribute("aria-expanded", "false");
});

$("btn-run-preflight").addEventListener("click", () => runPreflight());
$("btn-verdict-fix").addEventListener("click", () => {
  const al = state.actionLists.find((a) => a.id === "prepare_offset_print");
  if (al) {
    executeSteps(al.steps, false, {
      title: "Correction automatique (Offset)",
      triggerBtn: $("btn-verdict-fix"),
    });
  }
});

$("btn-browse").addEventListener("click", async () => {
  if (window.webkit?.messageHandlers?.printguardNative) {
    window.webkit.messageHandlers.printguardNative.postMessage({ action: "browsePdf" });
    return;
  }
  if (window.pywebview?.api?.browse_pdf) {
    try {
      const chosenPath = await window.pywebview.api.browse_pdf();
      if (chosenPath && window.printguardHandleExternalPdf) {
        await window.printguardHandleExternalPdf(chosenPath);
      }
    } catch (err) {
      showToast(err?.message || "Impossible d'ouvrir le sélecteur de fichiers.");
    }
    return;
  }
  const btn = $("btn-browse");
  state.busy = true;
  setButtonLoading(btn, true, "Ouverture…");
  setSyncStatus("Ouverture…", "loading");
  showOperationLoader({
    workflow: "load",
    phase: "select",
    badge: state.platform === "windows" ? "Sélection Windows" : "Sélection macOS",
    title: "Sélection du fichier PDF",
    detail: state.platform === "windows" ? "Choisissez un PDF dans l'Explorateur…" : "Choisissez un PDF dans la fenêtre Finder…",
    indeterminate: true,
    steps: ["Fichier", "Analyse", "Aperçu"],
    activeStepIndex: 0,
  });
  let startedPreflight = false;
  try {
    const res = await api("/api/browse-pdf", { method: "POST" });
    if (res.path) {
      const fileName = res.path.split(/[\\/]/).pop();
      state.editHistory = [];
      state.compareBeforePath = null;
      state.pdfPath = res.path;
      state.currentPage = 1;
      prepareNewFileUi(fileName);
      startedPreflight = true;
      await runPreflight({ fromLoadWorkflow: true, fileName });
    } else {
      hideOperationLoader();
      setSyncStatus(state.analysis ? "À jour" : "Prêt", "ready");
    }
  } catch (err) {
    hideOperationLoader();
    setSyncStatus("Erreur", "error");
    showToast(err.message);
  } finally {
    setButtonLoading(btn, false);
    if (!startedPreflight) {
      state.busy = false;
    }
  }
});

async function uploadAndAnalyzeFile(file) {
  state.busy = true;
  state.editHistory = [];
  state.compareBeforePath = null;
  state.currentPage = 1;
  prepareNewFileUi(file.name);
  setSyncStatus("Import…", "loading");

  const sizeText = formatBytes(file.size);
  showOperationLoader({
    workflow: "load",
    phase: "upload",
    badge: "Importation PDF",
    title: `Import : ${file.name}`,
    detail: sizeText ? `Transfert vers le moteur local (${sizeText})…` : "Transfert vers le moteur local…",
    indeterminate: false,
    percent: 3,
    steps: ["Fichier", "Analyse", "Aperçu"],
    activeStepIndex: 0,
  });

  try {
    const res = await uploadPdfWithProgress(file, (pct) => {
      const totalPct = 3 + Math.round((pct / 100) * 23);
      updateOperationLoader({
        phase: "upload",
        badge: "Importation PDF",
        detail: sizeText ? `Envoi : ${pct}% (${sizeText})` : `Envoi : ${pct}%`,
        percent: totalPct,
      });
    });
    state.pdfPath = res.path;
    await runPreflight({ fromLoadWorkflow: true, fileName: file.name });
  } catch (err) {
    hideOperationLoader();
    if (!state.analysis) {
      renderEmptyCanvasPrompt();
      $("issues-list").innerHTML = `<div class="empty-hint">Ouvrez un PDF ou lancez le contrôle depuis Acrobat Pro.</div>`;
    } else {
      enablePdfControls(true);
    }
    setSyncStatus("Erreur", "error");
    showToast(err.message);
  } finally {
    state.busy = false;
  }
}

$("file-upload").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  await uploadAndAnalyzeFile(file);
});

const dropZoneEl = $("drop-zone");
let dragDepth = 0;
dropZoneEl.addEventListener("dragenter", (e) => {
  e.preventDefault();
  dragDepth += 1;
  dropZoneEl.classList.add("is-dragover");
});
dropZoneEl.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropZoneEl.classList.add("is-dragover");
});
dropZoneEl.addEventListener("dragleave", (e) => {
  e.preventDefault();
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) dropZoneEl.classList.remove("is-dragover");
});
dropZoneEl.addEventListener("drop", async (e) => {
  e.preventDefault();
  dragDepth = 0;
  dropZoneEl.classList.remove("is-dragover");
  const file = e.dataTransfer.files[0];
  if (!file || !file.name.toLowerCase().endsWith(".pdf")) return;
  await uploadAndAnalyzeFile(file);
});

$("btn-add-step").addEventListener("click", () => {
  const action = $("step-catalog-select").value;
  const cat = state.catalog.find((c) => c.action === action);
  state.builderSteps.push({ action, params: { ...(cat?.default_params || {}) } });
  renderBuilderSteps();
});

$("btn-clear-builder").addEventListener("click", () => {
  state.builderSteps = [];
  renderBuilderSteps();
});

$("btn-save-action-list").addEventListener("click", async () => {
  const name = $("custom-action-name").value.trim();
  if (!name || !state.builderSteps.length) {
    showToast("Saisissez un nom et au moins une étape.");
    return;
  }
  try {
    const saved = await api("/api/action-lists", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: name.toLowerCase().replace(/\s+/g, "_"), name, steps: state.builderSteps }),
    });
    state.actionLists.push(saved.action_list);
    renderActionLists();
    showToast("Liste d'actions enregistrée !");
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-run-custom-steps").addEventListener("click", () =>
  executeSteps(state.builderSteps, false, {
    title: "Recette personnalisée",
    triggerBtn: $("btn-run-custom-steps"),
  })
);

$("btn-annotate-acrobat").addEventListener("click", async () => {
  try {
    const res = await api("/api/annotate-pdf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: state.pdfPath, profile_id: $("profile-select").value, open_in_acrobat: true }),
    });
    updateStepper(3);
    showToast(`PDF annoté créé (${res.errors} err, ${res.warnings} alertes)`);
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-html-report").addEventListener("click", async () => {
  try {
    await api("/api/export-html", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: state.pdfPath, profile_id: $("profile-select").value, open_browser: true }),
    });
    updateStepper(3);
    showToast("Rapport HTML généré");
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-open-acrobat").addEventListener("click", async () => {
  try {
    const res = await api("/api/open-in-acrobat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: state.pdfPath }),
    });
    updateStepper(3);
    if (res.viewer) {
      showToast(`Ouvert dans ${res.viewer}`);
    }
  } catch (err) {
    showToast(err.message);
  }
});

if ($("btn-reveal-finder")) {
  $("btn-reveal-finder").addEventListener("click", async () => {
    if (!state.pdfPath) return;
    try {
      await api("/api/reveal-in-finder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: state.pdfPath }),
      });
    } catch (err) {
      showToast(err.message);
    }
  });
}

$("btn-apply-boxes").addEventListener("click", async () => {
  const btn = $("btn-apply-boxes");
  const jobId = makeJobId("boxes");
  const steps = ["Mise à jour TrimBox & BleedBox", "Re-contrôle prépresse", "Rendu de l'aperçu"];
  state.busy = true;
  enablePdfControls(false);
  setButtonLoading(btn, true, "Application…");
  setSyncStatus("Correction…", "fixing");
  showOperationLoader({
    workflow: "fix",
    phase: "save",
    badge: "Ajustement boîtes",
    title: `Mise à jour des boîtes (page ${state.currentPage})…`,
    detail: "Application des nouvelles dimensions PDF…",
    indeterminate: false,
    percent: 25,
    steps,
    activeStepIndex: 0,
  });

  startProgressPolling(jobId, (ev) => {
    if (ev.stage === "reanalyzing") {
      setSyncStatus("Re-contrôle…", "recheck");
      updateOperationLoader({
        phase: "recheck",
        badge: "Re-contrôle prépresse",
        title: ev.label || "Re-contrôle prépresse…",
        detail: ev.detail || "",
        percent: Math.max(state.activeLoader?.percent || 0, Number(ev.percent || 70)),
        activeStepIndex: 1,
      });
    } else {
      updateOperationLoader({
        phase: "save",
        badge: "Ajustement boîtes",
        title: ev.label || "Mise à jour des boîtes…",
        detail: ev.detail || "",
        percent: Math.max(state.activeLoader?.percent || 0, Number(ev.percent || 35)),
        activeStepIndex: 0,
      });
    }
  });

  try {
    const prevPath = state.pdfPath;
    const res = await api("/api/inspector/update-boxes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: state.pdfPath,
        page: state.currentPage,
        profile_id: $("profile-select").value,
        job_id: jobId,
        trim_mm: {
          x0: parseFloat($("box-x0").value || 0),
          y0: parseFloat($("box-y0").value || 0),
          width_mm: parseFloat($("box-w").value || 210),
          height_mm: parseFloat($("box-h").value || 297),
        },
        bleed_margin_mm: parseFloat($("box-bleed").value || 3),
      }),
    });
    stopProgressPolling();
    updateOperationLoader({
      phase: "render",
      badge: "Rendu aperçu",
      title: "Mise à jour de l'aperçu…",
      detail: `Page ${state.currentPage}`,
      percent: 96,
      activeStepIndex: 2,
    });
    state.pendingLoaderCloseOnRender = true;
    if (res.output_path && res.output_path !== prevPath) {
      state.compareBeforePath = prevPath;
    }
    applyAnalysis(res.analysis, state.currentPage, false);
    updateToolbarButtonsState();
    showToast("Boîtes mises à jour dans un nouveau PDF.");
    setSyncStatus("Corrigé", "ready");
  } catch (err) {
    hideOperationLoader();
    setSyncStatus("Erreur", "error");
    showToast(err.message);
  } finally {
    setButtonLoading(btn, false);
    enablePdfControls(Boolean(state.analysis));
    state.busy = false;
  }
});

function goPrevPage() {
  if (state.currentPage > 1) {
    state.currentPage -= 1;
    state.highlightBbox = null;
    if (state.currentPageOnly) renderIssues();
    renderPage();
  }
}
function goNextPage() {
  if (state.analysis && state.currentPage < state.analysis.document.page_count) {
    state.currentPage += 1;
    state.highlightBbox = null;
    if (state.currentPageOnly) renderIssues();
    renderPage();
  }
}

$("btn-prev-page").addEventListener("click", goPrevPage);
$("btn-next-page").addEventListener("click", goNextPage);
$("btn-zoom-fit").addEventListener("click", fitPageToViewport);

$("btn-zoom-in").addEventListener("click", () => {
  state.zoom = Math.min(2.5, state.zoom + 0.15);
  $("page-stage").style.transform = `scale(${state.zoom})`;
  $("zoom-label").textContent = `${Math.round(state.zoom * 100)}%`;
});
$("btn-zoom-out").addEventListener("click", () => {
  state.zoom = Math.max(0.25, state.zoom - 0.15);
  $("page-stage").style.transform = `scale(${state.zoom})`;
  $("zoom-label").textContent = `${Math.round(state.zoom * 100)}%`;
});

["chk-boxes", "chk-safe", "chk-issues", "chk-objects"].forEach((id) =>
  $(id)?.addEventListener("change", () => state.analysis && renderOverlay())
);
$("chk-tac").addEventListener("change", () => {
  if (!state.analysis) return;
  const wasPreview = state.previewActive;
  renderPage();
  if (wasPreview) {
    scheduleLiveColorPreview(true);
  }
});

$("chk-plate-gray")?.addEventListener("change", (e) => {
  state.plateGray = e.target.checked;
  if (state.analysis) renderPage();
});

$("btn-plates-all")?.addEventListener("click", () => {
  state.enabledPlates = null;
  state.plateGray = false;
  if ($("chk-plate-gray")) $("chk-plate-gray").checked = false;
  renderSeparationsPanel();
  if (state.analysis) renderPage();
});

// Selection toolbar handlers
document.querySelectorAll(".tool-btn").forEach((btn) => {
  btn.addEventListener("click", () => setToolMode(btn.dataset.tool));
});
document.querySelectorAll(".filter-mini").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".filter-mini").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.selectTypeFilter = btn.dataset.typeFilter;
    state.hoveredId = null;
    renderOverlay();
  });
});
$("btn-clear-selection")?.addEventListener("click", clearElementSelection);
$("btn-toolbar-delete")?.addEventListener("click", deleteSelectedElements);
$("btn-undo-edit")?.addEventListener("click", undoLastElementEdit);
$("btn-compare-toggle")?.addEventListener("click", () => setCompareEnabled(!state.compareEnabled));

// Draggable Before / After divider
$("compare-divider")?.addEventListener("mousedown", (e) => {
  e.preventDefault();
  const stage = $("page-stage");
  if (!stage) return;
  const onMove = (ev) => {
    const rect = stage.getBoundingClientRect();
    if (!rect.width) return;
    const pct = ((ev.clientX - rect.left) / rect.width) * 100;
    state.compareSplitPct = Math.max(2, Math.min(98, pct));
    updateCompareClip();
  };
  const onUp = () => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
});

// Keyboard shortcuts (ignored inside inputs or when PIN modal is open)
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    $("export-menu").classList.add("hidden");
    if (state.selectedIds.length) {
      clearElementSelection();
    }
    return;
  }
  const tag = (document.activeElement?.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
  if (!$("pin-lock-overlay").classList.contains("hidden")) return;
  if (!state.analysis) return;

  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
    e.preventDefault();
    undoLastElementEdit();
    return;
  }
  if (e.key === "Delete" || e.key === "Backspace") {
    if (state.selectedIds.length) {
      e.preventDefault();
      deleteSelectedElements();
    }
    return;
  }
  if (e.key.toLowerCase() === "v") {
    setToolMode("select");
  } else if (e.key.toLowerCase() === "m") {
    setToolMode("marquee");
  } else if (e.key.toLowerCase() === "i") {
    setToolMode("eyedropper");
  } else if (e.key === "ArrowLeft") {
    e.preventDefault();
    goPrevPage();
  } else if (e.key === "ArrowRight") {
    e.preventDefault();
    goNextPage();
  } else if (e.key === "0") {
    e.preventDefault();
    fitPageToViewport();
  } else if (e.key === "+" || e.key === "=") {
    e.preventDefault();
    $("btn-zoom-in").click();
  } else if (e.key === "-") {
    e.preventDefault();
    $("btn-zoom-out").click();
  } else if (e.key.toLowerCase() === "b") {
    $("chk-boxes").checked = !$("chk-boxes").checked;
    renderOverlay();
  } else if (e.key.toLowerCase() === "t") {
    $("chk-tac").checked = !$("chk-tac").checked;
    renderPage();
  }
});

// PIN modal handlers
$("pin-unlock-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pin = $("pin-input").value;
  const errEl = $("pin-error");
  if (!pin) return;
  try {
    const res = await fetch("/api/auth/unlock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      errEl.textContent = data.error || "Code PIN incorrect.";
      errEl.classList.remove("hidden");
      return;
    }
    hidePinLockOverlay();
    showToast("PrintGuard Pro activé sur ce Mac !");
    await bootstrap();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
});

$("btn-recheck-pin").addEventListener("click", () => bootstrap());

if ($("pin-setup-form")) {
  $("pin-setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pin1 = $("pin-setup-input").value;
    const pin2 = $("pin-setup-confirm").value;
    const errEl = $("pin-setup-error");
    if (!pin1 || pin1.length < 4 || pin1.length > 32) {
      errEl.textContent = "Le code PIN doit contenir entre 4 et 32 caractères.";
      errEl.classList.remove("hidden");
      return;
    }
    if (pin1 !== pin2) {
      errEl.textContent = "Les deux codes PIN ne correspondent pas.";
      errEl.classList.remove("hidden");
      return;
    }
    try {
      const res = await fetch("/api/auth/setup-pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: pin1 }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        errEl.textContent = data.error || "Impossible de configurer le code PIN.";
        errEl.classList.remove("hidden");
        return;
      }
      hidePinLockOverlay();
      showToast("Code PIN créé et PrintGuard Pro activé sur ce Mac !");
      await bootstrap();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });
}

window.printguardHandleExternalPdf = async function (filePath) {
  if (!filePath) return;
  const lockOverlay = $("pin-lock-overlay");
  if (!state.bootstrapped || (lockOverlay && !lockOverlay.classList.contains("hidden"))) {
    state.pendingExternalPdf = filePath;
    return;
  }
  state.busy = true;
  try {
    const res = await api("/api/open-local-pdf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: filePath }),
    });
    const resolvedPath = res.path || filePath;
    const fileName = resolvedPath.split(/[\\/]/).pop();
    state.editHistory = [];
    state.compareBeforePath = null;
    state.pdfPath = resolvedPath;
    state.currentPage = 1;
    prepareNewFileUi(fileName);
    await runPreflight({ fromLoadWorkflow: true, fileName });
  } catch (err) {
    hideOperationLoader();
    setSyncStatus("Erreur", "error");
    showToast(err.message);
  } finally {
    state.busy = false;
  }
};

window.printguardTriggerMenuAction = function (action) {
  switch (action) {
    case "checkUpdates":
      $("btn-check-updates")?.click();
      break;
    case "openDepot":
      $("btn-hf-open-in")?.click();
      break;
    case "openSortie":
      $("btn-hf-open-out")?.click();
      break;
    case "setupHotfolderDesktop":
      $("btn-hf-setup-desktop")?.click();
      break;
    case "lockApp":
      $("btn-lock-app")?.click();
      break;
    case "zoomIn":
      $("btn-zoom-in")?.click();
      break;
    case "zoomOut":
      $("btn-zoom-out")?.click();
      break;
    case "zoomFit":
      $("btn-zoom-fit")?.click();
      break;
    default:
      break;
  }
};

// Hotfolder controls
$("chk-hotfolder-enabled").addEventListener("change", (e) => saveHotfolderConfig({ enabled: e.target.checked }));
$("hf-action-list").addEventListener("change", (e) => saveHotfolderConfig({ action_list_id: e.target.value }));
$("hf-profile").addEventListener("change", (e) => saveHotfolderConfig({ profile_id: e.target.value }));
$("hf-opt-html").addEventListener("change", (e) => saveHotfolderConfig({ generate_html_report: e.target.checked }));
$("hf-opt-annotated").addEventListener("change", (e) => saveHotfolderConfig({ generate_annotated_pdf: e.target.checked }));
$("hf-opt-acrobat").addEventListener("change", (e) => saveHotfolderConfig({ open_in_acrobat: e.target.checked }));
$("hf-opt-notify").addEventListener("change", (e) => saveHotfolderConfig({ notify_macos: e.target.checked }));
$("hf-opt-route")?.addEventListener("change", (e) => saveHotfolderConfig({ route_by_status: e.target.checked }));

$("btn-hf-add-folder")?.addEventListener("click", async () => {
  const nameInput = $("hf-new-name");
  const actionSel = $("hf-new-action");
  const profSel = $("hf-new-profile");
  const routeChk = $("hf-new-route");
  const name = (nameInput?.value || "").trim() || "Nouveau dossier";
  try {
    await api("/api/hotfolder/folders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        action_list_id: actionSel?.value || "prepare_offset_print",
        profile_id: profSel?.value || "offset_cmyk_300",
        route_by_status: Boolean(routeChk?.checked),
        enabled: true,
      }),
    });
    if (nameInput) nameInput.value = "";
    const hf = await api("/api/hotfolder/status");
    state.hotfolder = hf;
    renderHotfolder();
    showToast(`Hotfolder « ${name} » créé !`);
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-hf-open-in").addEventListener("click", async () => {
  try {
    await api("/api/hotfolder/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: "input" }),
    });
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-hf-open-out").addEventListener("click", async () => {
  try {
    await api("/api/hotfolder/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: "output" }),
    });
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-hf-setup-desktop").addEventListener("click", async () => {
  try {
    const res = await api("/api/hotfolder/setup-desktop", { method: "POST" });
    const hf = await api("/api/hotfolder/status");
    state.hotfolder = hf;
    renderHotfolder();
    if (res.desktop_links_ok) {
      showToast("Icônes Hotfolder créées sur le Bureau !");
    } else {
      showToast((res.warnings && res.warnings[0]) || "Impossible de créer les liens Bureau.");
    }
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-hf-clear-history").addEventListener("click", async () => {
  try {
    await api("/api/hotfolder/clear-history", { method: "POST" });
    const hf = await api("/api/hotfolder/status");
    state.hotfolder = hf;
    renderHotfolder();
  } catch (err) {
    showToast(err.message);
  }
});

async function checkForUpdates({ force = false, openModalIfAvailable = false, showUpToDateToast = false } = {}) {
  try {
    const data = await api(`/api/update/check?force=${force ? "1" : "0"}`);
    state.updateInfo = data;
    const badge = $("btn-update-badge");
    if (data.update_available && data.latest_version) {
      badge.textContent = `⬆️ Mise à jour v${data.latest_version}`;
      badge.classList.remove("hidden");
      if (openModalIfAvailable) {
        openUpdateModal(data);
      } else if (force) {
        openUpdateModal(data);
      }
    } else {
      badge.classList.add("hidden");
      if (showUpToDateToast) {
        showToast(data.message || `Version actuelle : v${data.current_version}`);
      }
    }
  } catch (err) {
    if (showUpToDateToast) {
      showToast(err.message);
    }
  }
}

function openUpdateModal(info) {
  if (!info) return;
  $("upd-current-ver").textContent = `v${info.current_version || "1.3.0"}`;
  $("upd-latest-ver").textContent = info.latest_version ? `v${info.latest_version}` : "—";
  const datePart = info.published_at ? ` · ${String(info.published_at).slice(0, 10)}` : "";
  $("upd-release-meta").textContent = `${info.release_name || "Nouvelle version"}${datePart}`;
  $("upd-notes").textContent = (info.release_notes || "").trim() || "Consultez la page GitHub Release pour le détail des nouveautés.";
  const dlBtn = $("btn-update-download");
  dlBtn.disabled = !info.dmg_download_url;
  const isWin = state.platform === "windows";
  dlBtn.textContent = isWin ? "⬇️ Télécharger la mise à jour Windows" : "⬇️ Télécharger et ouvrir le .dmg";
  dlBtn.title = info.dmg_download_url
    ? (info.dmg_name || (isWin ? "Télécharger l'installeur Windows" : "Télécharger le .dmg"))
    : "Aucun paquet compatible attaché à cette release";
  $("update-modal").classList.remove("hidden");
}

function closeUpdateModal() {
  $("update-modal").classList.add("hidden");
}

$("btn-update-badge").addEventListener("click", () => {
  if (state.updateInfo) {
    openUpdateModal(state.updateInfo);
  } else {
    checkForUpdates({ force: true, openModalIfAvailable: true, showUpToDateToast: true });
  }
});

$("btn-check-updates").addEventListener("click", () => {
  checkForUpdates({ force: true, openModalIfAvailable: true, showUpToDateToast: true });
});

$("btn-update-close").addEventListener("click", closeUpdateModal);

$("btn-update-github").addEventListener("click", async () => {
  try {
    await api("/api/update/open-release", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: state.updateInfo?.release_url || "" }),
    });
  } catch (err) {
    showToast(err.message);
  }
});

$("btn-update-download").addEventListener("click", async () => {
  const btn = $("btn-update-download");
  setButtonLoading(btn, true, "Téléchargement…");
  try {
    const res = await api("/api/update/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ open_after: true }),
    });
    closeUpdateModal();
    if (state.platform === "windows") {
      showToast(`Mise à jour téléchargée : ${res.dmg_name}.`, 6000);
    } else if (state.standalone) {
      showToast(`DMG téléchargé et ouvert : ${res.dmg_name}. Glissez PrintGuard Pro.app dans Applications.`, 6000);
    } else {
      showToast(`DMG téléchargé et ouvert : ${res.dmg_name}. Lancez install.command puis set_pin.command.`, 6000);
    }
  } catch (err) {
    showToast(err.message);
  } finally {
    setButtonLoading(btn, false);
  }
});

$("btn-lock-app").addEventListener("click", async () => {
  const machineWord = state.platform === "windows" ? "PC" : "Mac";
  if (!window.confirm(`Verrouiller PrintGuard Pro sur ce ${machineWord} ? Il faudra ressaisir le code PIN administrateur pour le réactiver.`)) {
    return;
  }
  try {
    await fetch("/api/auth/lock", { method: "POST" });
    const st = await api("/api/auth/status");
    showPinLockOverlay(st);
  } catch (err) {
    showToast(err.message);
  }
});

renderBuilderSteps();
bootstrap();
