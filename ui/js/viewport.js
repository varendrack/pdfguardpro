// PrintGuard Studio — Page Viewport, Eyedropper Loupe, Separations, Compare & Overlay

function fitPageToViewport() {
  const img = $("page-img");
  const vp = $("viewport");
  if (!img || !img.naturalWidth || !img.naturalHeight || !vp) return;
  const availW = Math.max(200, vp.clientWidth - 56);
  const availH = Math.max(200, vp.clientHeight - 104);
  const ratio = Math.min(availW / img.naturalWidth, availH / img.naturalHeight, 1.5);
  state.zoom = Math.max(0.25, Math.round(ratio * 100) / 100);
  $("page-stage").style.transform = `scale(${state.zoom})`;
  $("zoom-label").textContent = `${Math.round(state.zoom * 100)}%`;
}

function renderPage() {
  if (!state.analysis) return;
  cancelLiveColorPreview();
  if (state.previewObjectUrl) {
    URL.revokeObjectURL(state.previewObjectUrl);
    state.previewObjectUrl = null;
  }
  state.previewActive = false;
  state.previewLoading = false;

  const total = state.analysis.document.page_count;
  $("page-indicator").textContent = `Page ${state.currentPage} / ${total}`;
  $("btn-prev-page").disabled = state.currentPage <= 1;
  $("btn-next-page").disabled = state.currentPage >= total;

  $("empty-canvas").classList.add("hidden");
  $("page-stage").classList.remove("hidden");

  const tacOn = $("chk-tac").checked ? "1" : "0";
  const prof = getSelectedProfile();
  const tacLimit = prof?.rules?.max_tac_percent || 300;
  const img = $("page-img");
  const targetPageNum = state.currentPage;
  const token = ++state.renderToken;
  const pageLoader = $("page-render-loader");
  const pageLoaderLabel = $("page-render-label");
  const fullOverlayVisible = !$("operation-loader").classList.contains("hidden");
  if (pageLoader && !fullOverlayVisible) {
    pageLoaderLabel.textContent = tacOn === "1" ? "Calcul de la carte d'encrage TAC…" : `Rendu de la page ${targetPageNum}…`;
    pageLoader.classList.remove("hidden");
  }

  img.onload = () => {
    if (token !== state.renderToken) return;
    if (state.autoFitPending) {
      state.autoFitPending = false;
      fitPageToViewport();
    } else {
      $("page-stage").style.transform = `scale(${state.zoom})`;
      $("zoom-label").textContent = `${Math.round(state.zoom * 100)}%`;
    }
    renderOverlay();
    syncCompareBeforeImage();
    if (pageLoader) pageLoader.classList.add("hidden");
    if (state.pendingLoaderCloseOnRender) {
      hideOperationLoader();
    }
  };
  img.onerror = () => {
    if (token !== state.renderToken) return;
    if (pageLoader) pageLoader.classList.add("hidden");
    if (state.pendingLoaderCloseOnRender) {
      hideOperationLoader();
    }
    showToast("Impossible d'afficher l'aperçu de la page.");
  };
  let pageUrl = `/api/page-image?path=${encodeURIComponent(state.pdfPath)}&page=${targetPageNum}&dpi=130&tac=${tacOn}&tac_limit=${encodeURIComponent(tacLimit)}&t=${Date.now()}`;
  if (state.enabledPlates !== null || state.plateGray) {
    const platesParam = state.enabledPlates !== null ? state.enabledPlates.join(",") : "";
    pageUrl += `&plates=${encodeURIComponent(platesParam)}&plate_gray=${state.plateGray ? "1" : "0"}`;
  }
  state.basePageImageUrl = pageUrl;
  img.src = pageUrl;

  const pageData = state.analysis.pages.find((p) => p.page === targetPageNum);
  if (pageData && pageData.objects_deferred) {
    api(`/api/page-objects?path=${encodeURIComponent(state.pdfPath)}&page=${targetPageNum}`)
      .then((res) => {
        pageData.objects = res.objects || [];
        pageData.objects_deferred = false;
        if (state.currentPage === targetPageNum) {
          renderOverlay();
        }
      })
      .catch(() => {});
  }

  loadPageElements(targetPageNum);
  loadPageSeparations(targetPageNum);
  updateInspectorForPage();
}

function hideInkProbeHud() {
  if (state.probeTimer) {
    clearTimeout(state.probeTimer);
    state.probeTimer = null;
  }
  if (state.probeAbort) {
    state.probeAbort.abort();
    state.probeAbort = null;
  }
  const hud = $("ink-probe-hud");
  if (hud) hud.classList.add("hidden");
  const loupe = $("ink-loupe");
  if (loupe) loupe.classList.add("hidden");
}

function updateInkLoupe(e) {
  const loupe = $("ink-loupe");
  const canvas = $("ink-loupe-canvas");
  const img = $("page-img");
  if (!loupe || !canvas || !img || state.toolMode !== "eyedropper" || !state.pdfPath) return;

  loupe.style.left = `${e.clientX}px`;
  loupe.style.top = `${e.clientY}px`;
  loupe.classList.remove("hidden");

  const ctx = canvas.getContext("2d");
  if (!ctx || !img.naturalWidth || !img.naturalHeight) return;
  const imgRect = img.getBoundingClientRect();
  if (!imgRect.width || !imgRect.height) return;

  const nx = Math.max(0, Math.min(1, (e.clientX - imgRect.left) / imgRect.width));
  const ny = Math.max(0, Math.min(1, (e.clientY - imgRect.top) / imgRect.height));
  const cx = nx * img.naturalWidth;
  const cy = ny * img.naturalHeight;
  const srcSize = 28;
  const sx = cx - srcSize / 2;
  const sy = cy - srcSize / 2;
  const cw = canvas.width;
  const ch = canvas.height;

  ctx.save();
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, cw, ch);
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(img, sx, sy, srcSize, srcSize, 0, 0, cw, ch);

  ctx.strokeStyle = "rgba(128, 128, 128, 0.16)";
  ctx.lineWidth = 0.75;
  const step = cw / srcSize;
  for (let i = 1; i < srcSize; i++) {
    const p = Math.round(i * step) + 0.5;
    ctx.beginPath();
    ctx.moveTo(p, 0);
    ctx.lineTo(p, ch);
    ctx.moveTo(0, p);
    ctx.lineTo(cw, p);
    ctx.stroke();
  }
  ctx.restore();
}

function scheduleInkProbe(ptX, ptY, clientX, clientY) {
  const hud = $("ink-probe-hud");
  if (!hud || !state.pdfPath || state.toolMode !== "eyedropper") return;
  const hudW = 205;
  const hudH = 135;
  const left = clientX + 70 + hudW <= window.innerWidth
    ? clientX + 70
    : Math.max(8, clientX - 70 - hudW);
  const top = Math.max(8, Math.min(clientY - 24, window.innerHeight - hudH - 8));
  hud.style.left = `${left}px`;
  hud.style.top = `${top}px`;

  if (state.probeTimer) clearTimeout(state.probeTimer);
  state.probeTimer = setTimeout(async () => {
    if (state.toolMode !== "eyedropper" || !state.pdfPath) return;
    if (state.probeAbort) state.probeAbort.abort();
    const ctrl = new AbortController();
    state.probeAbort = ctrl;
    try {
      const url = `/api/inspector/ink-probe?path=${encodeURIComponent(state.pdfPath)}&page=${state.currentPage}&x_pt=${ptX.toFixed(2)}&y_pt=${ptY.toFixed(2)}`;
      const resp = await fetch(url, { signal: ctrl.signal });
      if (!resp.ok) return;
      const data = await resp.json();
      if (state.toolMode !== "eyedropper" || state.probeAbort !== ctrl) return;
      const c = data.cmyk || {};
      const spotsHtml = (data.spots || [])
        .filter((s) => (s.pct || 0) > 0.1)
        .map(
          (s) =>
            `<div class="ink-probe-row"><span><i class="ink-dot" style="background:${escapeHtml(s.swatch_hex || "#888")}"></i>${escapeHtml(s.name)}</span><strong>${Math.round(s.pct)}%</strong></div>`
        )
        .join("");
      const tac = Math.round(data.tac_pct || 0);
      const prof = getSelectedProfile();
      const maxTac = prof?.rules?.max_tac_percent || 300;
      const tacClass = tac > maxTac ? "ink-tac-warn" : "";
      hud.innerHTML = `
        <div class="ink-probe-head">
          <span class="ink-probe-swatch" style="background:${escapeHtml(data.preview_hex || "#fff")}"></span>
          <span class="ink-probe-coords">${ptX.toFixed(1)}, ${ptY.toFixed(1)} pt</span>
        </div>
        <div class="ink-probe-cmyk">
          <span>C <strong>${Math.round(c.C || 0)}%</strong></span>
          <span>M <strong>${Math.round(c.M || 0)}%</strong></span>
          <span>J <strong>${Math.round(c.Y || 0)}%</strong></span>
          <span>N <strong>${Math.round(c.K || 0)}%</strong></span>
        </div>
        ${spotsHtml}
        <div class="ink-probe-tac ${tacClass}">TAC total : <strong>${tac}%</strong></div>
      `;
      hud.classList.remove("hidden");
      const ring = $("ink-loupe-ring");
      if (ring && data.preview_hex) {
        ring.style.borderColor = data.preview_hex;
      }
    } catch {
      // ignore abort/network glitches while moving mouse
    }
  }, 45);
}

async function loadPageSeparations(pageNum) {
  if (!state.pdfPath) return;
  const cacheKey = `${state.pdfPath}::${pageNum}`;
  if (state.separationsCacheKey === cacheKey && state.separations.length) {
    renderSeparationsPanel();
    return;
  }
  try {
    const res = await api(`/api/inspector/separations?path=${encodeURIComponent(state.pdfPath)}&page=${pageNum}`);
    if (state.currentPage !== pageNum) return;
    state.separations = res.plates || [];
    state.separationsCacheKey = cacheKey;
    if (state.enabledPlates !== null) {
      const validIds = new Set(state.separations.map((p) => p.id));
      state.enabledPlates = state.enabledPlates.filter((id) => validIds.has(id));
    }
    renderSeparationsPanel();
  } catch {
    state.separations = [];
    renderSeparationsPanel();
  }
}

function renderSeparationsPanel() {
  const box = $("separations-list");
  if (!box) return;
  const plates = state.separations || [];
  if (!plates.length) {
    box.innerHTML = `<div class="muted-small">Ouvrez un PDF pour inspecter les plaques CMJN &amp; tons directs.</div>`;
    return;
  }
  const activeSet = state.enabledPlates === null ? new Set(plates.map((p) => p.id)) : new Set(state.enabledPlates);
  box.innerHTML = plates
    .map((p) => {
      const checked = activeSet.has(p.id) ? "checked" : "";
      const isSolo = state.enabledPlates !== null && state.enabledPlates.length === 1 && state.enabledPlates[0] === p.id;
      const pctText = p.max_pct > 0 ? `max ${Math.round(p.max_pct)}%` : "vide";
      return `
        <div class="sep-row ${p.used ? "" : "sep-unused"}" data-plate-id="${escapeHtml(p.id)}">
          <label class="sep-check-label">
            <input type="checkbox" class="sep-checkbox" data-plate-id="${escapeHtml(p.id)}" ${checked} />
            <span class="sep-swatch" style="background:${escapeHtml(p.swatch_hex || "#666")}"></span>
            <span class="sep-name" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</span>
          </label>
          <span class="sep-pct">${pctText}</span>
          <button type="button" class="sep-solo-btn ${isSolo ? "active" : ""}" data-plate-id="${escapeHtml(p.id)}" title="Isoler cette plaque">Solo</button>
        </div>
      `;
    })
    .join("");

  box.querySelectorAll(".sep-checkbox").forEach((cb) => {
    cb.addEventListener("change", () => {
      const id = cb.dataset.plateId;
      const allIds = plates.map((p) => p.id);
      const cur = new Set(state.enabledPlates === null ? allIds : state.enabledPlates);
      if (cb.checked) cur.add(id);
      else cur.delete(id);
      state.enabledPlates = cur.size === allIds.length ? null : Array.from(cur);
      renderSeparationsPanel();
      renderPage();
    });
  });

  box.querySelectorAll(".sep-solo-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.dataset.plateId;
      const isAlreadySolo = state.enabledPlates !== null && state.enabledPlates.length === 1 && state.enabledPlates[0] === id;
      state.enabledPlates = isAlreadySolo ? null : [id];
      renderSeparationsPanel();
      renderPage();
    });
  });
}

function updateCompareClip() {
  const wrap = $("compare-before-wrap");
  const div = $("compare-divider");
  const pct = Math.max(2, Math.min(98, state.compareSplitPct || 50));
  if (wrap) {
    wrap.style.clipPath = `inset(0 ${100 - pct}% 0 0)`;
  }
  if (div) {
    div.style.left = `${pct}%`;
  }
}

function syncCompareBeforeImage() {
  const imgBefore = $("page-img-before");
  const wrap = $("compare-before-wrap");
  const div = $("compare-divider");
  const active = Boolean(state.compareEnabled && state.compareBeforePath && state.compareBeforePath !== state.pdfPath);
  if (wrap) wrap.classList.toggle("hidden", !active);
  if (div) div.classList.toggle("hidden", !active);
  if (!active || !imgBefore) return;
  const tacOn = $("chk-tac").checked ? "1" : "0";
  const prof = getSelectedProfile();
  const tacLimit = prof?.rules?.max_tac_percent || 300;
  let beforeUrl = `/api/page-image?path=${encodeURIComponent(state.compareBeforePath)}&page=${state.currentPage}&dpi=130&tac=${tacOn}&tac_limit=${encodeURIComponent(tacLimit)}&t=${Date.now()}`;
  if (state.enabledPlates !== null || state.plateGray) {
    const platesParam = state.enabledPlates !== null ? state.enabledPlates.join(",") : "";
    beforeUrl += `&plates=${encodeURIComponent(platesParam)}&plate_gray=${state.plateGray ? "1" : "0"}`;
  }
  imgBefore.src = beforeUrl;
  updateCompareClip();
}

function setCompareEnabled(enabled) {
  const canCompare = Boolean(state.compareBeforePath && state.compareBeforePath !== state.pdfPath);
  state.compareEnabled = Boolean(enabled && canCompare);
  const btn = $("btn-compare-toggle");
  if (btn) {
    btn.classList.toggle("active", state.compareEnabled);
    btn.disabled = !canCompare || !state.analysis || state.busy;
  }
  syncCompareBeforeImage();
}


function getFilteredElements() {
  if (state.selectTypeFilter === "all") return state.pageElements || [];
  return (state.pageElements || []).filter((el) => el.type === state.selectTypeFilter);
}

function getSelectedElements() {
  const idSet = new Set(state.selectedIds);
  return (state.pageElements || []).filter((el) => idSet.has(el.id));
}

function updateToolbarButtonsState() {
  const hasPdf = Boolean(state.analysis && state.pdfPath) && !state.busy;
  const selCount = state.selectedIds.length;
  const pill = $("selection-status-pill");
  if (pill) {
    pill.classList.toggle("hidden", selCount === 0);
    if ($("selection-count-label")) {
      $("selection-count-label").textContent = selCount === 1 ? "1 élément" : `${selCount} éléments`;
    }
  }
  if ($("btn-toolbar-delete")) {
    $("btn-toolbar-delete").disabled = !hasPdf || selCount === 0;
  }
  if ($("btn-undo-edit")) {
    $("btn-undo-edit").disabled = !hasPdf || state.editHistory.length === 0;
  }
  if ($("btn-compare-toggle")) {
    const canCompare = Boolean(state.compareBeforePath && state.compareBeforePath !== state.pdfPath);
    $("btn-compare-toggle").disabled = !hasPdf || !canCompare;
    $("btn-compare-toggle").classList.toggle("active", Boolean(state.compareEnabled && canCompare));
  }
}

function setToolMode(mode) {
  state.toolMode = mode;
  state.hoveredId = null;
  state.marquee = null;
  if (mode !== "eyedropper") {
    hideInkProbeHud();
  }
  document.querySelectorAll(".tool-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tool === mode);
  });
  renderOverlay();
}

function setSelectionIds(ids, overlapping = null) {
  restoreBasePageImage();
  state.selectedIds = Array.from(new Set(ids));
  if (overlapping !== null) {
    state.overlappingIds = overlapping;
  }
  const selected = getSelectedElements();
  if (selected.length === 1) {
    state.highlightBbox = selected[0].bbox_pt;
  } else {
    state.highlightBbox = null;
  }
  initEditorDraftFromSelection();
  updateToolbarButtonsState();
  renderOverlay();
  renderSelectedObjectEditor();
}

function clearElementSelection() {
  restoreBasePageImage();
  state.selectedIds = [];
  state.overlappingIds = [];
  state.highlightBbox = null;
  state.editorDraft = null;
  updateToolbarButtonsState();
  renderOverlay();
  renderSelectedObjectEditor();
}


function hitTestPoint(ptX, ptY) {
  const slop = 2.5;
  const hits = getFilteredElements().filter((el) => {
    const b = el.bbox_pt;
    return ptX >= b[0] - slop && ptX <= b[2] + slop && ptY >= b[1] - slop && ptY <= b[3] + slop;
  });
  hits.sort((a, b) => {
    const areaA = Math.max(1, (a.bbox_pt[2] - a.bbox_pt[0]) * (a.bbox_pt[3] - a.bbox_pt[1]));
    const areaB = Math.max(1, (b.bbox_pt[2] - b.bbox_pt[0]) * (b.bbox_pt[3] - b.bbox_pt[1]));
    if (Math.abs(areaA - areaB) > 4) return areaA - areaB;
    const rank = { text: 0, vector: 1, image: 2 };
    return (rank[a.type] ?? 3) - (rank[b.type] ?? 3);
  });
  return hits;
}

function rectsIntersect(a, b) {
  return !(b[0] > a[2] || b[2] < a[0] || b[1] > a[3] || b[3] < a[1]);
}

function findMatchingElementIds(elements, targetRecords) {
  const matched = [];
  const used = new Set();
  for (const rec of targetRecords || []) {
    const tb = rec.bbox_pt;
    let bestId = null;
    let bestScore = Infinity;
    for (const el of elements || []) {
      if (used.has(el.id)) continue;
      if (rec.type && el.type !== rec.type) continue;
      const b = el.bbox_pt;
      const diff =
        Math.abs(b[0] - tb[0]) +
        Math.abs(b[1] - tb[1]) +
        Math.abs(b[2] - tb[2]) +
        Math.abs(b[3] - tb[3]);
      if (diff <= 8.0 && diff < bestScore) {
        bestScore = diff;
        bestId = el.id;
      }
    }
    if (bestId) {
      used.add(bestId);
      matched.push(bestId);
    }
  }
  return matched;
}

async function loadPageElements(targetPageNum, reselectRecords = null) {
  if (!state.pdfPath) return;
  const cacheKey = `${state.pdfPath}::${targetPageNum}`;
  if (!reselectRecords && state.elementsCacheKey === cacheKey && state.pageElements.length > 0) {
    return;
  }
  try {
    const data = await api(
      `/api/inspector/elements?path=${encodeURIComponent(state.pdfPath)}&page=${targetPageNum}`
    );
    if (state.currentPage !== targetPageNum) return;
    state.pageElements = data.elements || [];
    state.pageSpotColors = data.spot_colors || [];
    state.elementsCacheKey = cacheKey;
    if (reselectRecords && reselectRecords.length) {
      const nextIds = findMatchingElementIds(state.pageElements, reselectRecords);
      setSelectionIds(nextIds, []);
    } else {
      const validSet = new Set(state.pageElements.map((e) => e.id));
      state.selectedIds = state.selectedIds.filter((id) => validSet.has(id));
      state.overlappingIds = [];
      initEditorDraftFromSelection();
      updateToolbarButtonsState();
      renderOverlay();
      renderSelectedObjectEditor();
    }
  } catch {
    state.pageElements = [];
  }
}

function renderOverlay() {
  const svg = $("page-overlay");
  if (!state.analysis) return;
  const pageData = state.analysis.pages.find((p) => p.page === state.currentPage);
  if (!pageData) return;

  const disp = pageData.display_rect_pt || pageData.boxes_pt.MediaBox;
  const w = disp[2] - disp[0];
  const h = disp[3] - disp[1];
  svg.setAttribute("viewBox", `${disp[0]} ${disp[1]} ${w} ${h}`);
  svg.classList.remove("cursor-select", "cursor-marquee", "cursor-browse", "cursor-eyedropper");
  svg.classList.add(`cursor-${state.toolMode}`);
  svg.style.cursor = "";

  let html = "";

  if ($("chk-boxes").checked) {
    const drawBox = (pts, stroke, dash = "") =>
      `<rect x="${pts[0]}" y="${pts[1]}" width="${pts[2] - pts[0]}" height="${pts[3] - pts[1]}" fill="none" stroke="${stroke}" stroke-width="1.2" ${dash ? `stroke-dasharray="${dash}"` : ""} />`;
    html += drawBox(pageData.boxes_pt.MediaBox, "#3b82f6");
    html += drawBox(pageData.boxes_pt.BleedBox, "#ef4444", "5 3");
    html += drawBox(pageData.boxes_pt.TrimBox, "#10b981");
  }

  if ($("chk-safe")?.checked && pageData.boxes_pt?.TrimBox) {
    const prof = getSelectedProfile();
    const safeMm = Number(pageData.safe_margin_mm ?? prof?.rules?.safe_margin_mm ?? 3.0);
    if (safeMm > 0) {
      const safePt = (safeMm * 72.0) / 25.4;
      const tr = pageData.boxes_pt.TrimBox;
      const sw = tr[2] - tr[0] - 2 * safePt;
      const sh = tr[3] - tr[1] - 2 * safePt;
      if (sw > 4 && sh > 4) {
        html += `<rect x="${tr[0] + safePt}" y="${tr[1] + safePt}" width="${sw}" height="${sh}" fill="none" stroke="#14b8a6" stroke-width="1.1" stroke-dasharray="4 3" pointer-events="none" />`;
      }
    }
  }

  if ($("chk-issues").checked) {
    for (const iss of state.analysis.issues) {
      if (iss.page === state.currentPage && iss.bbox_pt) {
        const b = iss.bbox_pt;
        const color = iss.severity === "error" ? "#f43f5e" : "#f59e0b";
        html += `<rect x="${b[0]}" y="${b[1]}" width="${Math.max(4, b[2] - b[0])}" height="${Math.max(4, b[3] - b[1])}" fill="${color}" fill-opacity="0.14" stroke="${color}" stroke-width="1.6" pointer-events="none" />`;
      }
    }
  }

  const elementsForView = getFilteredElements();
  if ($("chk-objects").checked) {
    const fallbackObjs = elementsForView.length ? elementsForView : pageData.objects || [];
    for (const obj of fallbackObjs) {
      const b = obj.bbox_pt;
      html += `<rect x="${b[0]}" y="${b[1]}" width="${Math.max(4, b[2] - b[0])}" height="${Math.max(4, b[3] - b[1])}" fill="transparent" stroke="#38bdf8" stroke-opacity="0.45" stroke-width="0.8" pointer-events="none" />`;
    }
  }

  if (state.highlightBbox && state.selectedIds.length === 0) {
    const b = state.highlightBbox;
    html += `<rect x="${b[0]}" y="${b[1]}" width="${Math.max(6, b[2] - b[0])}" height="${Math.max(6, b[3] - b[1])}" fill="#f43f5e" fill-opacity="0.22" stroke="#fff" stroke-width="2" pointer-events="none" />`;
  }

  for (const el of getSelectedElements()) {
    const b = el.bbox_pt;
    const rw = Math.max(4, b[2] - b[0]);
    const rh = Math.max(4, b[3] - b[1]);
    const hs = Math.max(3, Math.min(6, Math.min(w, h) * 0.01));
    html += `<rect x="${b[0]}" y="${b[1]}" width="${rw}" height="${rh}" fill="#38bdf8" fill-opacity="0.13" stroke="#38bdf8" stroke-width="1.8" pointer-events="none" />`;
    const corners = [
      [b[0], b[1]],
      [b[0] + rw, b[1]],
      [b[0], b[1] + rh],
      [b[0] + rw, b[1] + rh],
    ];
    for (const [cx, cy] of corners) {
      html += `<rect x="${cx - hs / 2}" y="${cy - hs / 2}" width="${hs}" height="${hs}" fill="#fff" stroke="#0284c7" stroke-width="0.9" pointer-events="none" />`;
    }
  }

  html += `<g id="svg-hover-layer" pointer-events="none"></g>`;
  html += `<g id="svg-marquee-layer" pointer-events="none"></g>`;
  svg.innerHTML = html;
  updateHoverLayer();
  updateMarqueeLayer();

  const clientToPt = (ev) => {
    const rect = svg.getBoundingClientRect();
    return [
      disp[0] + ((ev.clientX - rect.left) / Math.max(1, rect.width)) * w,
      disp[1] + ((ev.clientY - rect.top) / Math.max(1, rect.height)) * h,
    ];
  };

  svg.onmousemove = (e) => {
    if (state.toolMode === "eyedropper") {
      const [ptX, ptY] = clientToPt(e);
      updateInkLoupe(e);
      scheduleInkProbe(ptX, ptY, e.clientX, e.clientY);
      return;
    }
    if (state.toolMode !== "select" || state.marquee) return;
    const [ptX, ptY] = clientToPt(e);
    const hits = hitTestPoint(ptX, ptY);
    const nextHover = hits[0]?.id || null;
    if (nextHover !== state.hoveredId) {
      state.hoveredId = nextHover;
      svg.style.cursor = nextHover ? "pointer" : "default";
      updateHoverLayer();
    }
  };

  svg.onmouseleave = () => {
    if (state.toolMode === "eyedropper") {
      hideInkProbeHud();
    }
    if (state.hoveredId) {
      state.hoveredId = null;
      updateHoverLayer();
    }
  };

  svg.onmousedown = (e) => {
    if (e.button !== 0 || state.toolMode !== "marquee") return;
    e.preventDefault();
    const [ptX, ptY] = clientToPt(e);
    state.marquee = { startX: ptX, startY: ptY, curX: ptX, curY: ptY };
    updateMarqueeLayer();

    const onWinMove = (me) => {
      if (!state.marquee) return;
      const [nx, ny] = clientToPt(me);
      state.marquee.curX = nx;
      state.marquee.curY = ny;
      updateMarqueeLayer();
    };
    const onWinUp = (ue) => {
      window.removeEventListener("mousemove", onWinMove);
      window.removeEventListener("mouseup", onWinUp);
      if (!state.marquee) return;
      const m = state.marquee;
      state.marquee = null;
      updateMarqueeLayer();
      const box = [
        Math.min(m.startX, m.curX),
        Math.min(m.startY, m.curY),
        Math.max(m.startX, m.curX),
        Math.max(m.startY, m.curY),
      ];
      if (box[2] - box[0] < 3 && box[3] - box[1] < 3) {
        const hits = hitTestPoint(box[0], box[1]);
        if (hits.length) {
          if (ue.shiftKey) {
            const set = new Set(state.selectedIds);
            if (set.has(hits[0].id)) set.delete(hits[0].id);
            else set.add(hits[0].id);
            setSelectionIds(Array.from(set), hits.map((h) => h.id));
          } else {
            setSelectionIds([hits[0].id], hits.map((h) => h.id));
          }
        } else if (!ue.shiftKey) {
          clearElementSelection();
        }
        return;
      }
      const matched = getFilteredElements()
        .filter((el) => rectsIntersect(el.bbox_pt, box))
        .map((el) => el.id);
      if (ue.shiftKey) {
        setSelectionIds([...state.selectedIds, ...matched], []);
      } else {
        setSelectionIds(matched, []);
      }
    };
    window.addEventListener("mousemove", onWinMove);
    window.addEventListener("mouseup", onWinUp);
  };

  svg.onclick = (e) => {
    if (state.toolMode === "marquee") return;
    const [ptX, ptY] = clientToPt(e);
    const hits = hitTestPoint(ptX, ptY);
    if (hits.length) {
      const top = hits[0];
      const overlap = hits.map((h) => h.id);
      if (e.shiftKey) {
        const set = new Set(state.selectedIds);
        if (set.has(top.id)) set.delete(top.id);
        else set.add(top.id);
        setSelectionIds(Array.from(set), overlap);
      } else {
        setSelectionIds([top.id], overlap);
      }
    } else if (!e.shiftKey && state.toolMode === "select") {
      clearElementSelection();
    }
  };
}

function updateHoverLayer() {
  const layer = $("svg-hover-layer");
  if (!layer) return;
  if (!state.hoveredId || state.selectedIds.includes(state.hoveredId)) {
    layer.innerHTML = "";
    return;
  }
  const el = (state.pageElements || []).find((o) => o.id === state.hoveredId);
  if (!el) {
    layer.innerHTML = "";
    return;
  }
  const b = el.bbox_pt;
  layer.innerHTML = `<rect x="${b[0]}" y="${b[1]}" width="${Math.max(4, b[2] - b[0])}" height="${Math.max(4, b[3] - b[1])}" fill="#38bdf8" fill-opacity="0.06" stroke="#7dd3fc" stroke-width="1.2" stroke-dasharray="3 2" />`;
}

function updateMarqueeLayer() {
  const layer = $("svg-marquee-layer");
  if (!layer) return;
  if (!state.marquee) {
    layer.innerHTML = "";
    return;
  }
  const x = Math.min(state.marquee.startX, state.marquee.curX);
  const y = Math.min(state.marquee.startY, state.marquee.curY);
  const rw = Math.max(1, Math.abs(state.marquee.curX - state.marquee.startX));
  const rh = Math.max(1, Math.abs(state.marquee.curY - state.marquee.startY));
  layer.innerHTML = `<rect class="marquee-rect" x="${x}" y="${y}" width="${rw}" height="${rh}" />`;
}

