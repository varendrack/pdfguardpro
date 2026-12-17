// PrintGuard Studio — Hotfolder & Multi-Hotfolder Management

function renderHotfolder() {
  const hf = state.hotfolder;
  if (!hf) return;
  const cfg = hf.config || {};
  const dot = $("hf-status-dot");
  const titleEl = $("hf-status-title");
  const subEl = $("hf-status-sub");

  dot.classList.remove("is-paused", "is-busy");
  if (hf.current_job) {
    dot.classList.add("is-busy");
    titleEl.textContent = `Traitement : ${hf.current_job.file_name}`;
    subEl.textContent = "Correction prépresse en cours…";
  } else if (cfg.enabled) {
    titleEl.textContent = hf.running ? "Hotfolder actif" : "Hotfolder prêt";
    subEl.textContent = "PrintGuard - Dépôt → PrintGuard - Sortie";
  } else {
    dot.classList.add("is-paused");
    titleEl.textContent = "Hotfolder en pause";
    subEl.textContent = "Réactivez pour surveiller le dossier Dépôt";
  }

  $("chk-hotfolder-enabled").checked = Boolean(cfg.enabled);
  if (cfg.action_list_id && $("hf-action-list").querySelector(`option[value="${CSS.escape(cfg.action_list_id)}"]`)) {
    $("hf-action-list").value = cfg.action_list_id;
  }
  if (cfg.profile_id && $("hf-profile").querySelector(`option[value="${CSS.escape(cfg.profile_id)}"]`)) {
    $("hf-profile").value = cfg.profile_id;
  }
  $("hf-opt-html").checked = Boolean(cfg.generate_html_report);
  $("hf-opt-annotated").checked = Boolean(cfg.generate_annotated_pdf);
  $("hf-opt-acrobat").checked = Boolean(cfg.open_in_acrobat);
  $("hf-opt-notify").checked = cfg.notify_macos !== false;
  if ($("hf-opt-route")) $("hf-opt-route").checked = Boolean(cfg.route_by_status);

  renderCustomHotfolders(hf.folders || []);

  const warnEl = $("hf-desktop-warn");
  if (!hf.desktop_links_ok) {
    warnEl.textContent = "Les raccourcis Bureau sont absents ou incomplets. Cliquez sur « 🖥️ Icônes » pour les recréer.";
    warnEl.classList.remove("hidden");
  } else {
    warnEl.classList.add("hidden");
  }

  const listEl = $("hf-history-list");
  const history = hf.history || [];
  if (!history.length) {
    listEl.innerHTML = `<div class="empty-hint">Déposez un PDF dans « PrintGuard - Dépôt » sur votre Bureau.</div>`;
    return;
  }

  listEl.innerHTML = history
    .map((job) => {
      const st = String(job.status || "").toLowerCase();
      const badgeCls = st === "passed" ? "passed" : st === "warning" ? "warning" : "error";
      const badgeText =
        job.status === "PASSED"
          ? "Conforme"
          : job.status === "WARNING"
            ? `${job.warnings} alert.`
            : job.status === "ERROR"
              ? "Erreur"
              : `${job.errors} err.`;
      const routePill = job.route_folder ? ` · <span class="hf-route-badge">${escapeHtml(job.route_folder)}</span>` : "";
      const folderPart = job.folder_name && job.folder_id !== "default" ? `${escapeHtml(job.folder_name)} · ` : "";
      return `
        <div class="hf-job-item ${escapeHtml(st)}">
          <div class="row-between">
            <span class="hf-job-name">${escapeHtml(job.output_name || job.source_name)}</span>
            <span class="badge-${badgeCls === "warning" ? "warn" : badgeCls === "passed" ? "ok" : "err"}">${escapeHtml(badgeText)}</span>
          </div>
          <div class="hf-job-meta">${folderPart}${escapeHtml(job.timestamp || "")}${job.duration_sec ? ` · ${escapeHtml(job.duration_sec)} s` : ""}${routePill}</div>
          ${job.error_message ? `<div class="hf-job-meta" style="color:#fca5a5;">${escapeHtml(job.error_message)}</div>` : ""}
          ${
            job.output_path
              ? `<div class="hf-job-actions">
                  ${
                    job.status !== "ERROR"
                      ? `<button class="btn btn-secondary btn-compact flex-1 hf-inspect-btn" data-path="${escapeHtml(job.output_path)}">🔍 Inspecter</button>`
                      : ""
                  }
                  <button class="btn btn-ghost btn-compact hf-finder-btn" data-path="${escapeHtml(job.output_path)}">📂 Finder</button>
                </div>`
              : ""
          }
        </div>`;
    })
    .join("");

  listEl.querySelectorAll(".hf-inspect-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const p = btn.dataset.path;
      if (!p) return;
      state.editHistory = [];
      state.compareBeforePath = null;
      setCompareEnabled(false);
      state.pdfPath = p;
      state.currentPage = 1;
      await runPreflight({ fileName: p.split("/").pop() });
    });
  });

  listEl.querySelectorAll(".hf-finder-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const p = btn.dataset.path;
      if (!p) return;
      try {
        await api("/api/hotfolder/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: "file", path: p }),
        });
      } catch (err) {
        showToast(err.message);
      }
    });
  });
}

async function saveHotfolderConfig(patch) {
  try {
    const res = await api("/api/hotfolder/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    state.hotfolder = res;
    state.lastHotfolderTs = res.last_event_ts || state.lastHotfolderTs;
    renderHotfolder();
    showToast("Configuration Hotfolder mise à jour");
  } catch (err) {
    showToast(err.message);
  }
}

function renderCustomHotfolders(folders) {
  const wrap = $("hf-custom-list");
  if (!wrap) return;
  const custom = (folders || []).filter((f) => !f.is_default);
  if (!custom.length) {
    wrap.innerHTML = `<div class="empty-hint">Aucun hotfolder secondaire configuré.</div>`;
    return;
  }
  wrap.innerHTML = custom
    .map((f) => {
      const al = state.actionLists.find((a) => a.id === f.action_list_id);
      const prof = state.profiles.find((p) => p.id === f.profile_id);
      return `
        <div class="hf-custom-item">
          <div class="row-between">
            <span class="hf-custom-title">${escapeHtml(f.name)}</span>
            <label class="toggle" style="font-size:10.5px;">
              <input type="checkbox" class="hf-custom-enable" data-id="${escapeHtml(f.id)}" ${f.enabled ? "checked" : ""} /> Actif
            </label>
          </div>
          <div class="hf-custom-meta">${escapeHtml(al ? al.name : f.action_list_id)} · ${escapeHtml(prof ? prof.name : f.profile_id)}</div>
          <div class="row-gap" style="flex-wrap:wrap;">
            ${f.route_by_status ? `<span class="hf-route-badge">Routage auto</span>` : ""}
            <button type="button" class="btn btn-secondary btn-compact hf-custom-open" data-id="${escapeHtml(f.id)}" data-target="input">📥 Dépôt</button>
            <button type="button" class="btn btn-secondary btn-compact hf-custom-open" data-id="${escapeHtml(f.id)}" data-target="output">📤 Sortie</button>
            <button type="button" class="btn btn-danger btn-compact hf-custom-del" data-id="${escapeHtml(f.id)}" title="Supprimer">✕</button>
          </div>
        </div>`;
    })
    .join("");

  wrap.querySelectorAll(".hf-custom-enable").forEach((chk) => {
    chk.addEventListener("change", async () => {
      try {
        const res = await api(`/api/hotfolder/folders/${encodeURIComponent(chk.dataset.id)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: chk.checked }),
        });
        state.hotfolder = res;
        renderHotfolder();
      } catch (err) {
        showToast(err.message);
      }
    });
  });

  wrap.querySelectorAll(".hf-custom-open").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api("/api/hotfolder/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: btn.dataset.target, folder_id: btn.dataset.id }),
        });
      } catch (err) {
        showToast(err.message);
      }
    });
  });

  wrap.querySelectorAll(".hf-custom-del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api(`/api/hotfolder/folders/${encodeURIComponent(btn.dataset.id)}`, {
          method: "DELETE",
        });
        state.hotfolder = res;
        renderHotfolder();
        showToast("Hotfolder supprimé");
      } catch (err) {
        showToast(err.message);
      }
    });
  });
}

