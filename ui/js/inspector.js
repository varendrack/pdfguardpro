// PrintGuard Studio — Element Editor, Live Preview & Isolated Geometry/Text/Color Edits

function cancelLiveColorPreview() {
  if (state.previewTimer) {
    clearTimeout(state.previewTimer);
    state.previewTimer = null;
  }
  if (state.previewAbort) {
    state.previewAbort.abort();
    state.previewAbort = null;
  }
  state.previewLoading = false;
}

function restoreBasePageImage() {
  cancelLiveColorPreview();
  const img = $("page-img");
  if (state.basePageImageUrl && img && state.previewActive) {
    img.src = state.basePageImageUrl;
  }
  if (state.previewObjectUrl) {
    URL.revokeObjectURL(state.previewObjectUrl);
    state.previewObjectUrl = null;
  }
  state.previewActive = false;
  updatePreviewBarUi();
}

function updatePreviewBarUi() {
  const statusEl = $("ed-preview-status");
  const resetBtn = $("btn-reset-preview");
  if (statusEl) {
    if (state.previewLoading) {
      statusEl.textContent = "Aperçu…";
      statusEl.className = "preview-pill is-loading";
    } else if (state.previewActive) {
      statusEl.textContent = "Non appliqué";
      statusEl.className = "preview-pill";
    } else {
      statusEl.textContent = "";
      statusEl.className = "preview-pill hidden";
    }
  }
  if (resetBtn) {
    resetBtn.classList.toggle("hidden", !state.previewActive);
  }
}

function scheduleLiveColorPreview(immediate = false) {
  if (!state.livePreviewEnabled || state.busy || !state.pdfPath || !state.selectedIds.length || !state.editorDraft) {
    return;
  }
  const d = state.editorDraft;
  if (!d.changeColor && d.overprintMode === "unchanged" && !d.changeStrokeWidth) {
    restoreBasePageImage();
    return;
  }
  if (d.changeColor && d.mode === "Spot" && !String(d.spotName || "").trim()) {
    return;
  }

  cancelLiveColorPreview();
  const runPreview = async () => {
    state.previewTimer = null;
    if (!state.livePreviewEnabled || state.busy || !state.pdfPath || !state.selectedIds.length || !state.editorDraft) {
      return;
    }
    const ctrl = new AbortController();
    state.previewAbort = ctrl;
    state.previewLoading = true;
    updatePreviewBarUi();

    const prof = getSelectedProfile();
    const tacLimit = prof?.rules?.max_tac_percent || 300;
    const curD = state.editorDraft;
    try {
      const res = await fetch("/api/inspector/preview-element-color", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ctrl.signal,
        body: JSON.stringify({
          path: state.pdfPath,
          page: state.currentPage,
          dpi: 130,
          tac: $("chk-tac").checked,
          tac_limit: tacLimit,
          element_ids: state.selectedIds,
          color_spec: {
            target: curD.target,
            change_color: curD.changeColor,
            mode: curD.mode,
            cmyk: curD.cmyk,
            rgb: curD.rgb,
            spot_name: String(curD.spotName || "").trim(),
            tint: curD.tint,
            alt_cmyk: curD.altCmyk,
            gray: curD.gray,
            overprint_mode: curD.overprintMode,
            ...(curD.changeStrokeWidth && Number(curD.strokeWidthPt) > 0
              ? { stroke_width_pt: Number(curD.strokeWidthPt) }
              : {}),
          },
        }),
      });
      if (ctrl.signal.aborted) return;
      if (!res.ok) {
        state.previewLoading = false;
        updatePreviewBarUi();
        return;
      }
      const blob = await res.blob();
      if (ctrl.signal.aborted) return;
      const objUrl = URL.createObjectURL(blob);
      const img = $("page-img");
      if (img) {
        const prevUrl = state.previewObjectUrl;
        state.previewObjectUrl = objUrl;
        state.previewActive = true;
        img.src = objUrl;
        if (prevUrl) URL.revokeObjectURL(prevUrl);
      } else {
        URL.revokeObjectURL(objUrl);
      }
    } catch (err) {
      if (err?.name !== "AbortError") {
        // Ignore transient preview errors while scrubbing
      }
    } finally {
      if (state.previewAbort === ctrl) {
        state.previewAbort = null;
        state.previewLoading = false;
        updatePreviewBarUi();
      }
    }
  };

  if (immediate) {
    runPreview();
  } else {
    state.previewTimer = setTimeout(runPreview, 130);
  }
}


function findSimilarClientIds(seedId, criteria) {
  const els = state.pageElements || [];
  const seed = els.find((e) => e.id === seedId);
  if (!seed) return [];
  const primaryCol = (el) => {
    if (el.type === "vector" && el.paint_kind === "stroke") return el.stroke || el.fill;
    return el.fill || el.stroke;
  };
  const colMatch = (a, b) => {
    if (!a || !b || a.mode !== b.mode) return false;
    if (a.mode === "CMYK" && a.cmyk_pct && b.cmyk_pct) {
      return [0, 1, 2, 3].every((i) => Math.abs((a.cmyk_pct[i] || 0) - (b.cmyk_pct[i] || 0)) <= 1.5);
    }
    if (a.mode === "RGB" && a.rgb_255 && b.rgb_255) {
      return [0, 1, 2].every((i) => Math.abs((a.rgb_255[i] || 0) - (b.rgb_255[i] || 0)) <= 3);
    }
    if (a.mode === "Spot") {
      return (
        String(a.spot_name || "").toLowerCase() === String(b.spot_name || "").toLowerCase() &&
        Math.abs((a.tint_pct ?? 100) - (b.tint_pct ?? 100)) <= 1.5
      );
    }
    if (a.mode === "Gray") {
      return Math.abs((a.gray_pct ?? 0) - (b.gray_pct ?? 0)) <= 1.5;
    }
    return a.label === b.label;
  };

  if (criteria === "hairline") {
    return els
      .filter((el) => el.type === "vector" && el.stroke_pt != null && Number(el.stroke_pt) > 0 && Number(el.stroke_pt) <= 0.25)
      .map((el) => el.id);
  }
  if (criteria === "font") {
    if (seed.type !== "text") return [seedId];
    return els.filter((el) => el.type === "text" && (el.font || "") === (seed.font || "")).map((el) => el.id);
  }
  const seedCol = primaryCol(seed);
  if (criteria === "colorspace") {
    const targetCs = String(seedCol?.mode || seed.colorspace || "").toLowerCase();
    return els
      .filter((el) => String(primaryCol(el)?.mode || el.colorspace || "").toLowerCase() === targetCs)
      .map((el) => el.id);
  }
  if (criteria === "color") {
    if (!seedCol) {
      return els.filter((el) => el.type === seed.type && el.colorspace === seed.colorspace).map((el) => el.id);
    }
    return els.filter((el) => colMatch(seedCol, primaryCol(el))).map((el) => el.id);
  }
  return [seedId];
}

function initEditorDraftFromSelection() {
  const selected = getSelectedElements();
  if (!selected.length) {
    state.editorDraft = null;
    return;
  }
  const primary = selected[0];
  let target = "auto";
  if (primary.type === "vector" && primary.paint_kind === "stroke") target = "stroke";
  else if (primary.type === "vector" && primary.paint_kind === "fill_stroke") target = "fill";
  else if (primary.type === "text" && primary.text_render_mode === 1) target = "stroke";
  else target = "fill";

  const colorDesc = (target === "stroke" ? primary.stroke : primary.fill) || primary.fill || primary.stroke;
  let mode = colorDesc?.mode || "CMYK";
  if (!["CMYK", "RGB", "Spot", "Gray"].includes(mode)) mode = "CMYK";

  let cmyk = [0, 0, 0, 100];
  let rgb = [0, 0, 0];
  let spotName = state.pageSpotColors[0]?.name || "CutContour";
  let tint = 100;
  let altCmyk = state.pageSpotColors[0]?.alt_cmyk_pct || [0, 100, 0, 0];
  let gray = 100;

  if (mode === "CMYK" && colorDesc?.cmyk_pct) {
    cmyk = colorDesc.cmyk_pct.map((v) => Math.round(v));
    rgb = cmykPctToRgb255(cmyk);
  } else if (mode === "RGB" && colorDesc?.rgb_255) {
    rgb = [...colorDesc.rgb_255];
    cmyk = rgb255ToCmykPct(rgb);
  } else if (mode === "Spot") {
    spotName = colorDesc?.spot_name || spotName;
    tint = Math.round(colorDesc?.tint_pct ?? 100);
    altCmyk = (colorDesc?.alt_cmyk_pct || [0, 100, 0, 0]).map((v) => Math.round(v));
    cmyk = altCmyk.map((v) => Math.round((v * tint) / 100));
    rgb = cmykPctToRgb255(cmyk);
  } else if (mode === "Gray") {
    gray = Math.round(colorDesc?.gray_pct ?? 100);
    cmyk = [0, 0, 0, gray];
    const g255 = Math.round(255 * (1 - gray / 100));
    rgb = [g255, g255, g255];
  }

  const isOp = target === "stroke" ? primary.overprint_stroke : primary.overprint_fill;
  state.editorDraft = {
    target,
    changeColor: selected.length === 1,
    mode,
    cmyk,
    rgb,
    spotName,
    tint,
    altCmyk,
    gray,
    overprintMode: selected.length > 1 ? "unchanged" : isOp ? "overprint" : "knockout",
    changeStrokeWidth: false,
    strokeWidthPt: primary.stroke_pt != null ? Number(primary.stroke_pt) : 0.5,
  };
}

function getDraftPreviewHex(draft) {
  if (!draft) return "#000000";
  if (draft.mode === "CMYK") return rgb255ToHex(cmykPctToRgb255(draft.cmyk));
  if (draft.mode === "RGB") return rgb255ToHex(draft.rgb);
  if (draft.mode === "Spot") {
    const eff = draft.altCmyk.map((v) => (v * draft.tint) / 100);
    return rgb255ToHex(cmykPctToRgb255(eff));
  }
  const g255 = Math.round(255 * (1 - draft.gray / 100));
  return rgb255ToHex([g255, g255, g255]);
}

function getDraftTacPct(draft) {
  if (!draft) return 0;
  if (draft.mode === "CMYK") return Math.round(draft.cmyk.reduce((a, b) => a + b, 0));
  if (draft.mode === "Spot") return Math.round(draft.altCmyk.reduce((a, b) => a + b, 0) * (draft.tint / 100));
  if (draft.mode === "Gray") return Math.round(draft.gray);
  return null;
}

function switchDraftMode(newMode) {
  const d = state.editorDraft;
  if (!d || d.mode === newMode) return;
  // Sync intermediate RGB & CMYK from current mode before switching
  let curRgb = d.rgb;
  let curCmyk = d.cmyk;
  if (d.mode === "CMYK") {
    curRgb = cmykPctToRgb255(d.cmyk);
  } else if (d.mode === "RGB") {
    curCmyk = rgb255ToCmykPct(d.rgb);
  } else if (d.mode === "Spot") {
    curCmyk = d.altCmyk.map((v) => Math.round((v * d.tint) / 100));
    curRgb = cmykPctToRgb255(curCmyk);
  } else if (d.mode === "Gray") {
    const g255 = Math.round(255 * (1 - d.gray / 100));
    curRgb = [g255, g255, g255];
    curCmyk = [0, 0, 0, Math.round(d.gray)];
  }
  d.rgb = curRgb;
  d.cmyk = curCmyk;
  if (newMode === "Gray") {
    const lum = (0.299 * curRgb[0] + 0.587 * curRgb[1] + 0.114 * curRgb[2]) / 255;
    d.gray = Math.round((1 - lum) * 100);
  } else if (newMode === "Spot" && !d.spotName) {
    d.spotName = state.pageSpotColors[0]?.name || "CutContour";
    d.altCmyk = state.pageSpotColors[0]?.alt_cmyk_pct || [0, 100, 0, 0];
  }
  d.mode = newMode;
  d.changeColor = true;
}

function renderSelectedObjectEditor() {
  const box = $("selected-object-box");
  if (!box) return;
  const selected = getSelectedElements();
  if (!selected.length) {
    box.innerHTML = `<div class="empty-hint">Cliquez sur un élément de la page avec l’outil Sélection (V) ou tracez une Zone (M) pour modifier sa colorimétrie, sa surimpression ou le supprimer.</div>`;
    return;
  }

  const primary = selected[0];
  const d = state.editorDraft;
  const typeLabel =
    primary.type === "text" ? "Texte" : primary.type === "vector" ? "Vecteur" : primary.is_mask ? "Masque" : "Image";

  let overlapHtml = "";
  if (state.overlappingIds.length > 1) {
    const chips = state.overlappingIds
      .map((oid) => {
        const el = (state.pageElements || []).find((x) => x.id === oid);
        if (!el) return "";
        const lbl =
          el.type === "text"
            ? `T: ${(el.text || "").slice(0, 14)}`
            : el.type === "image"
              ? `Img ${el.pixels}`
              : `Vec ${el.fill?.label || el.stroke?.label || ""}`;
        const activeCls = state.selectedIds.includes(oid) ? "active" : "";
        return `<button type="button" class="overlap-chip ${activeCls}" data-oid="${escapeHtml(oid)}">${escapeHtml(lbl)}</button>`;
      })
      .join("");
    overlapHtml = `
      <div class="overlap-box">
        <div class="overlap-label">Sous le curseur (${state.overlappingIds.length}) :</div>
        <div class="overlap-pills">${chips}</div>
      </div>`;
  }

  let propsHtml = "";
  if (selected.length > 1) {
    const counts = { text: 0, vector: 0, image: 0 };
    selected.forEach((el) => (counts[el.type] = (counts[el.type] || 0) + 1));
    const parts = [];
    if (counts.text) parts.push(`${counts.text} texte(s)`);
    if (counts.vector) parts.push(`${counts.vector} vecteur(s)`);
    if (counts.image) parts.push(`${counts.image} image(s)`);
    propsHtml = `
      <div class="obj-header-row">
        <span class="obj-type-badge">Sélection multiple (${selected.length})</span>
        <span class="muted-text">${escapeHtml(parts.join(" · "))}</span>
      </div>`;
  } else {
    const rows = [
      ["Position", `X:${primary.bbox_mm.x0} Y:${primary.bbox_mm.y0} mm`],
      ["Dimensions", `${primary.bbox_mm.width_mm} × ${primary.bbox_mm.height_mm} mm`],
    ];
    if (primary.type === "text") {
      rows.push(["Texte", primary.text]);
      rows.push(["Police / Corps", `${primary.font} · ${primary.size_pt} pt`]);
    } else if (primary.type === "vector") {
      rows.push(["Tracé", primary.paint_kind === "fill" ? "Fond seul" : primary.paint_kind === "stroke" ? "Contour seul" : "Fond + Contour"]);
      if (primary.stroke_pt != null) rows.push(["Épaisseur filet", `${primary.stroke_pt} pt`]);
    } else if (primary.type === "image") {
      rows.push(["Résolution", `${primary.effective_dpi} DPI (${primary.pixels})`]);
      rows.push(["Espace natif", primary.colorspace]);
    }
    propsHtml = `
      <div class="obj-header-row">
        <span class="obj-type-badge">${escapeHtml(typeLabel)}</span>
        <span class="muted-text">${primary.is_form ? "Form XObject" : "Flux page"}</span>
      </div>
      ${rows.map(([k, v]) => `<div class="kv"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></div>`).join("")}`;
  }

  const nativeCol = (d.target === "stroke" ? primary.stroke : primary.fill) || primary.fill || primary.stroke;
  const nativeOp = d.target === "stroke" ? primary.overprint_stroke : primary.overprint_fill;
  const nativeSummaryHtml =
    selected.length === 1
      ? `
      <div class="color-summary-bar">
        <span class="color-swatch" style="background:${escapeHtml(nativeCol?.preview_hex || "#333")}"></span>
        <div class="color-summary-text">
          <div class="color-summary-main">${escapeHtml(nativeCol?.label || primary.colorspace || "—")}</div>
          <div class="color-summary-sub">${nativeCol?.tac_pct != null ? `TAC ${nativeCol.tac_pct}%` : "Espace natif"}</div>
        </div>
        <span class="op-badge ${nativeOp ? "is-op" : "is-ko"}">${nativeOp ? "Surimpression" : "Défonce"}</span>
      </div>`
      : "";

  const isRasterImg = selected.every((el) => el.type === "image" && !el.is_mask);
  const targetSegHtml = isRasterImg
    ? ""
    : `
      <div class="editor-block-label"><span>Cible</span></div>
      <div class="seg-group" id="ed-target-seg">
        <button type="button" class="seg-btn ${d.target === "fill" ? "active" : ""}" data-val="fill">Fond</button>
        <button type="button" class="seg-btn ${d.target === "stroke" ? "active" : ""}" data-val="stroke">Contour</button>
        <button type="button" class="seg-btn ${d.target === "both" ? "active" : ""}" data-val="both">Les deux</button>
      </div>`;

  const previewHex = getDraftPreviewHex(d);
  const tacPct = getDraftTacPct(d);
  const tacBadgeHtml =
    tacPct != null
      ? `<span id="ed-tac-badge" class="tac-mini-badge ${tacPct > 300 ? "is-err" : tacPct > 270 ? "is-warn" : ""}">TAC ${tacPct}%</span>`
      : `<span id="ed-tac-badge" class="tac-mini-badge">RVB</span>`;

  let channelsHtml = "";
  if (d.mode === "CMYK") {
    const labels = [
      ["C", 0, "slider-c"],
      ["M", 1, "slider-m"],
      ["J", 2, "slider-y"],
      ["N", 3, "slider-k"],
    ];
    channelsHtml = `
      <div class="channel-list">
        ${labels
          .map(
            ([lbl, idx, cls]) => `
          <div class="channel-row">
            <span>${lbl}</span>
            <input type="range" min="0" max="100" step="1" value="${d.cmyk[idx]}" class="ed-cmyk-range ${cls}" data-ch="${idx}" />
            <input type="number" min="0" max="100" step="1" value="${d.cmyk[idx]}" class="input ed-cmyk-num" data-ch="${idx}" />
          </div>`
          )
          .join("")}
      </div>
      <div class="preset-row">
        <button type="button" class="preset-pill" data-cmyk="0,0,0,100">100% K</button>
        <button type="button" class="preset-pill" data-cmyk="0,0,0,0">Blanc</button>
        <button type="button" class="preset-pill" data-cmyk="100,0,0,0">Cyan</button>
        <button type="button" class="preset-pill" data-cmyk="0,100,0,0">Magenta</button>
        <button type="button" class="preset-pill" data-cmyk="0,0,100,0">Jaune</button>
      </div>`;
  } else if (d.mode === "RGB") {
    const labels = [
      ["R", 0, "slider-r"],
      ["V", 1, "slider-g"],
      ["B", 2, "slider-b"],
    ];
    channelsHtml = `
      <div class="channel-list">
        <div class="row-between" style="gap:8px;">
          <span class="muted-text">Sélecteur visuel</span>
          <input type="color" id="ed-rgb-picker" value="${escapeHtml(rgb255ToHex(d.rgb))}" style="width:46px;height:24px;border:none;background:transparent;cursor:pointer;" />
        </div>
        ${labels
          .map(
            ([lbl, idx, cls]) => `
          <div class="channel-row">
            <span>${lbl}</span>
            <input type="range" min="0" max="255" step="1" value="${d.rgb[idx]}" class="ed-rgb-range ${cls}" data-ch="${idx}" />
            <input type="number" min="0" max="255" step="1" value="${d.rgb[idx]}" class="input ed-rgb-num" data-ch="${idx}" />
          </div>`
          )
          .join("")}
      </div>`;
  } else if (d.mode === "Spot") {
    const docSpots = (state.pageSpotColors || []).map((s) => ({ name: s.name, alt: s.alt_cmyk_pct }));
    const mergedPresets = [...docSpots];
    for (const sp of STANDARD_SPOT_PRESETS) {
      if (!mergedPresets.some((x) => x.name === sp.name)) mergedPresets.push(sp);
    }
    const presetOpts = mergedPresets
      .map((sp) => `<option value="${escapeHtml(sp.name)}" data-alt="${escapeHtml(sp.alt.join(","))}" ${sp.name === d.spotName ? "selected" : ""}>${escapeHtml(sp.name)}</option>`)
      .join("");
    channelsHtml = `
      <div class="spot-fields">
        <label class="spot-field-label">Préréglage / Ton du document
          <select id="ed-spot-preset" class="input" style="padding:4px 6px;">${presetOpts}<option value="__custom__" ${mergedPresets.some((x) => x.name === d.spotName) ? "" : "selected"}>Personnalisé…</option></select>
        </label>
        <label class="spot-field-label">Nom du ton direct
          <input id="ed-spot-name" type="text" class="input" style="padding:4px 6px;" value="${escapeHtml(d.spotName)}" placeholder="ex. PANTONE 485 C ou CutContour" />
        </label>
        <div class="channel-row">
          <span>%</span>
          <input id="ed-spot-tint-range" type="range" min="0" max="100" step="1" value="${d.tint}" class="slider-m" />
          <input id="ed-spot-tint-num" type="number" min="0" max="100" step="1" value="${d.tint}" class="input" />
        </div>
        <div class="editor-block-label" style="margin:2px 0 0;"><span>Équivalent CMJN d'aperçu (%)</span></div>
        <div class="grid-2">
          ${["C", "M", "J", "N"]
            .map(
              (lbl, idx) => `<label style="font-size:10.5px;color:var(--muted);">${lbl} <input type="number" min="0" max="100" step="1" value="${Math.round(d.altCmyk[idx] || 0)}" class="input ed-spot-alt" data-ch="${idx}" style="padding:3px 5px;" /></label>`
            )
            .join("")}
        </div>
      </div>`;
  } else {
    channelsHtml = `
      <div class="channel-list">
        <div class="channel-row">
          <span>N%</span>
          <input id="ed-gray-range" type="range" min="0" max="100" step="1" value="${d.gray}" class="slider-k" />
          <input id="ed-gray-num" type="number" min="0" max="100" step="1" value="${d.gray}" class="input" />
        </div>
      </div>`;
  }

  const hasHairlineOnPage = (state.pageElements || []).some(
    (el) => el.type === "vector" && el.stroke_pt != null && Number(el.stroke_pt) > 0 && Number(el.stroke_pt) <= 0.25
  );
  const similarHtml = `
    <div class="editor-block-label"><span>Sélectionner similaires</span></div>
    <div class="similar-row">
      <button type="button" class="btn btn-ghost btn-compact btn-similar" data-criteria="color">Même couleur</button>
      <button type="button" class="btn btn-ghost btn-compact btn-similar" data-criteria="colorspace">Même espace</button>
      ${hasHairlineOnPage ? `<button type="button" class="btn btn-ghost btn-compact btn-similar" data-criteria="hairline">Filets fins</button>` : ""}
      ${primary.type === "text" ? `<button type="button" class="btn btn-ghost btn-compact btn-similar" data-criteria="font">Même police</button>` : ""}
    </div>`;

  const hasVectorSelected = selected.some((el) => el.type === "vector");
  const strokeEditHtml = hasVectorSelected
    ? `
    <div class="stroke-edit-row">
      <label class="toggle" style="font-size:11px;">
        <input type="checkbox" id="ed-chk-stroke-width" ${d.changeStrokeWidth ? "checked" : ""} /> Épaisseur filet
      </label>
      <div class="row-gap">
        <input type="number" id="ed-stroke-width-pt" class="box-input" style="width:68px;" min="0.05" max="72" step="0.05" value="${Number(d.strokeWidthPt || 0.5)}" ${d.changeStrokeWidth ? "" : "disabled"} />
        <span class="muted-small">pt</span>
      </div>
    </div>`
    : "";

  const textEditHtml =
    selected.length === 1 && primary.type === "text"
      ? `
    <div class="text-edit-box">
      <div class="editor-block-label" style="margin-top:0;"><span>Modifier le texte</span></div>
      <div class="text-edit-row">
        <input type="text" id="ed-text-value" class="text-edit-input" value="${escapeHtml(primary.text || "")}" />
        <button id="btn-apply-element-text" type="button" class="btn btn-secondary btn-compact" title="Remplacer ce texte">✏️</button>
      </div>
    </div>`
      : "";

  const moveAlignHtml = `
    <div class="move-grid">
      <div class="editor-block-label" style="margin-top:0;"><span>Position &amp; Alignement (mm)</span></div>
      <div class="move-delta-row">
        <label>ΔX <input type="number" id="ed-move-dx" class="box-input" step="0.5" value="0" /></label>
        <label>ΔY <input type="number" id="ed-move-dy" class="box-input" step="0.5" value="0" /></label>
        <button id="btn-move-selected" type="button" class="btn btn-secondary btn-compact">↕️ Déplacer</button>
      </div>
      <div class="nudge-row">
        <button type="button" class="btn btn-ghost btn-compact nudge-btn" data-dx="-1" data-dy="0" title="Décaler -1 mm X">← 1</button>
        <button type="button" class="btn btn-ghost btn-compact nudge-btn" data-dx="1" data-dy="0" title="Décaler +1 mm X">→ 1</button>
        <button type="button" class="btn btn-ghost btn-compact nudge-btn" data-dx="0" data-dy="-1" title="Décaler -1 mm Y (haut)">↑ 1</button>
        <button type="button" class="btn btn-ghost btn-compact nudge-btn" data-dx="0" data-dy="1" title="Décaler +1 mm Y (bas)">↓ 1</button>
      </div>
      <div class="align-row">
        <button type="button" class="btn btn-ghost btn-compact btn-align" data-align="center_h">Centrer H</button>
        <button type="button" class="btn btn-ghost btn-compact btn-align" data-align="center_v">Centrer V</button>
        <button type="button" class="btn btn-ghost btn-compact btn-align" data-align="safe_inside" title="Rentrer dans la zone sûre">Zone sûre</button>
      </div>
    </div>`;

  box.innerHTML = `
    ${propsHtml}
    ${overlapHtml}
    ${nativeSummaryHtml}
    ${similarHtml}
    ${textEditHtml}
    ${moveAlignHtml}
    <div class="editor-divider"></div>
    ${targetSegHtml}

    <div class="editor-block-label">
      <label class="toggle" style="font-size:10.5px;text-transform:uppercase;">
        <input type="checkbox" id="ed-chk-change-color" ${d.changeColor ? "checked" : ""} /> Modifier la couleur
      </label>
      <div class="row-gap">
        ${tacBadgeHtml}
        <span id="ed-live-swatch" class="color-swatch" style="width:16px;height:16px;border-radius:4px;background:${escapeHtml(previewHex)}"></span>
      </div>
    </div>

    <div id="ed-color-controls" style="${d.changeColor ? "" : "opacity:0.45;pointer-events:none;"}">
      <div class="seg-group" id="ed-mode-seg">
        <button type="button" class="seg-btn ${d.mode === "CMYK" ? "active" : ""}" data-mode="CMYK">CMJN</button>
        <button type="button" class="seg-btn ${d.mode === "RGB" ? "active" : ""}" data-mode="RGB">RVB</button>
        <button type="button" class="seg-btn ${d.mode === "Spot" ? "active" : ""}" data-mode="Spot">Ton direct</button>
        <button type="button" class="seg-btn ${d.mode === "Gray" ? "active" : ""}" data-mode="Gray">Gris</button>
      </div>
      ${channelsHtml}
    </div>

    <div class="editor-block-label"><span>Surimpression / Défonce</span></div>
    <div class="seg-group" id="ed-op-seg">
      <button type="button" class="seg-btn ${d.overprintMode === "knockout" ? "active" : ""}" data-op="knockout">Défonce</button>
      <button type="button" class="seg-btn ${d.overprintMode === "overprint" ? "active-warn" : ""}" data-op="overprint">Surimpression</button>
      <button type="button" class="seg-btn ${d.overprintMode === "unchanged" ? "active" : ""}" data-op="unchanged">Inchangé</button>
    </div>

    ${strokeEditHtml}

    <div class="preview-bar">
      <label class="toggle" style="font-size:11px;">
        <input type="checkbox" id="ed-chk-live-preview" ${state.livePreviewEnabled ? "checked" : ""} /> 👁️ Aperçu direct
      </label>
      <div class="row-gap">
        <span id="ed-preview-status" class="preview-pill hidden"></span>
        <button id="btn-reset-preview" type="button" class="btn btn-ghost btn-compact hidden" title="Réinitialiser l'aperçu">↺</button>
      </div>
    </div>

    <div class="editor-actions">
      <button id="btn-apply-element-color" type="button" class="btn btn-primary flex-1">🎨 Appliquer</button>
      <button id="btn-delete-selected" type="button" class="btn btn-danger" title="Supprimer les éléments sélectionnés (Suppr)">🗑️</button>
    </div>
  `;

  // Overlap chip click
  box.querySelectorAll(".overlap-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      setSelectionIds([btn.dataset.oid], state.overlappingIds);
    });
  });

  // Select similar buttons
  box.querySelectorAll(".btn-similar").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ids = findSimilarClientIds(primary.id, btn.dataset.criteria);
      if (ids.length) {
        setSelectionIds(ids, []);
        showToast(`${ids.length} élément(s) similaire(s) sélectionné(s).`);
      }
    });
  });

  // Stroke width isolated editing
  $("ed-chk-stroke-width")?.addEventListener("change", (e) => {
    d.changeStrokeWidth = e.target.checked;
    renderSelectedObjectEditor();
    scheduleLiveColorPreview(true);
  });
  $("ed-stroke-width-pt")?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    if (!Number.isNaN(val) && val > 0) {
      d.strokeWidthPt = val;
      d.changeStrokeWidth = true;
      scheduleLiveColorPreview(false);
    }
  });

  // Inline text edit
  $("btn-apply-element-text")?.addEventListener("click", () => {
    const val = $("ed-text-value")?.value ?? "";
    applyElementTextEdit(val);
  });
  $("ed-text-value")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      applyElementTextEdit(e.target.value);
    }
  });

  // Position & alignment controls
  $("btn-move-selected")?.addEventListener("click", () => {
    const dxMm = parseFloat($("ed-move-dx")?.value || "0") || 0;
    const dyMm = parseFloat($("ed-move-dy")?.value || "0") || 0;
    if (dxMm === 0 && dyMm === 0) {
      showToast("Saisissez un décalage ΔX ou ΔY (mm).");
      return;
    }
    moveSelectedElements({ dxMm, dyMm });
  });
  box.querySelectorAll(".nudge-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      moveSelectedElements({
        dxMm: parseFloat(btn.dataset.dx || "0") || 0,
        dyMm: parseFloat(btn.dataset.dy || "0") || 0,
      });
    });
  });
  box.querySelectorAll(".btn-align").forEach((btn) => {
    btn.addEventListener("click", () => {
      moveSelectedElements({ alignMode: btn.dataset.align });
    });
  });

  // Target seg
  box.querySelectorAll("#ed-target-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      d.target = btn.dataset.val;
      renderSelectedObjectEditor();
      scheduleLiveColorPreview(true);
    });
  });

  // Change color toggle
  $("ed-chk-change-color")?.addEventListener("change", (e) => {
    d.changeColor = e.target.checked;
    renderSelectedObjectEditor();
    scheduleLiveColorPreview(true);
  });

  // Mode seg
  box.querySelectorAll("#ed-mode-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchDraftMode(btn.dataset.mode);
      renderSelectedObjectEditor();
      scheduleLiveColorPreview(true);
    });
  });

  // Overprint seg
  box.querySelectorAll("#ed-op-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      d.overprintMode = btn.dataset.op;
      renderSelectedObjectEditor();
      scheduleLiveColorPreview(true);
    });
  });

  // Live preview toggle & reset
  $("ed-chk-live-preview")?.addEventListener("change", (e) => {
    state.livePreviewEnabled = e.target.checked;
    if (state.livePreviewEnabled) {
      scheduleLiveColorPreview(true);
    } else {
      restoreBasePageImage();
    }
  });
  $("btn-reset-preview")?.addEventListener("click", () => {
    restoreBasePageImage();
    initEditorDraftFromSelection();
    renderSelectedObjectEditor();
  });

  const refreshLivePreview = () => {
    d.changeColor = true;
    const sw = $("ed-live-swatch");
    if (sw) sw.style.background = getDraftPreviewHex(d);
    const tb = $("ed-tac-badge");
    const tp = getDraftTacPct(d);
    if (tb) {
      if (tp == null) {
        tb.textContent = "RVB";
        tb.className = "tac-mini-badge";
      } else {
        tb.textContent = `TAC ${tp}%`;
        tb.className = `tac-mini-badge ${tp > 300 ? "is-err" : tp > 270 ? "is-warn" : ""}`;
      }
    }
    scheduleLiveColorPreview(false);
  };

  // CMYK sliders & nums
  box.querySelectorAll(".ed-cmyk-range").forEach((inp) => {
    inp.addEventListener("input", () => {
      const ch = Number(inp.dataset.ch);
      const val = Math.max(0, Math.min(100, Number(inp.value) || 0));
      d.cmyk[ch] = val;
      const numInp = box.querySelector(`.ed-cmyk-num[data-ch="${ch}"]`);
      if (numInp) numInp.value = val;
      refreshLivePreview();
    });
  });
  box.querySelectorAll(".ed-cmyk-num").forEach((inp) => {
    inp.addEventListener("input", () => {
      const ch = Number(inp.dataset.ch);
      const val = Math.max(0, Math.min(100, Number(inp.value) || 0));
      d.cmyk[ch] = val;
      const rngInp = box.querySelector(`.ed-cmyk-range[data-ch="${ch}"]`);
      if (rngInp) rngInp.value = val;
      refreshLivePreview();
    });
  });
  box.querySelectorAll(".preset-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      d.cmyk = btn.dataset.cmyk.split(",").map(Number);
      d.changeColor = true;
      renderSelectedObjectEditor();
      scheduleLiveColorPreview(true);
    });
  });

  // RGB picker, sliders & nums
  $("ed-rgb-picker")?.addEventListener("input", (e) => {
    d.rgb = hexToRgb255(e.target.value);
    d.rgb.forEach((v, idx) => {
      const r = box.querySelector(`.ed-rgb-range[data-ch="${idx}"]`);
      const n = box.querySelector(`.ed-rgb-num[data-ch="${idx}"]`);
      if (r) r.value = v;
      if (n) n.value = v;
    });
    refreshLivePreview();
  });
  box.querySelectorAll(".ed-rgb-range").forEach((inp) => {
    inp.addEventListener("input", () => {
      const ch = Number(inp.dataset.ch);
      const val = Math.max(0, Math.min(255, Number(inp.value) || 0));
      d.rgb[ch] = val;
      const n = box.querySelector(`.ed-rgb-num[data-ch="${ch}"]`);
      if (n) n.value = val;
      if ($("ed-rgb-picker")) $("ed-rgb-picker").value = rgb255ToHex(d.rgb);
      refreshLivePreview();
    });
  });
  box.querySelectorAll(".ed-rgb-num").forEach((inp) => {
    inp.addEventListener("input", () => {
      const ch = Number(inp.dataset.ch);
      const val = Math.max(0, Math.min(255, Number(inp.value) || 0));
      d.rgb[ch] = val;
      const r = box.querySelector(`.ed-rgb-range[data-ch="${ch}"]`);
      if (r) r.value = val;
      if ($("ed-rgb-picker")) $("ed-rgb-picker").value = rgb255ToHex(d.rgb);
      refreshLivePreview();
    });
  });

  // Spot controls
  $("ed-spot-preset")?.addEventListener("change", (e) => {
    const opt = e.target.selectedOptions[0];
    if (e.target.value !== "__custom__" && opt) {
      d.spotName = e.target.value;
      if (opt.dataset.alt) {
        d.altCmyk = opt.dataset.alt.split(",").map(Number);
      }
      d.changeColor = true;
      renderSelectedObjectEditor();
      scheduleLiveColorPreview(true);
    }
  });
  $("ed-spot-name")?.addEventListener("input", (e) => {
    d.spotName = e.target.value;
    d.changeColor = true;
    scheduleLiveColorPreview(false);
  });
  $("ed-spot-tint-range")?.addEventListener("input", (e) => {
    d.tint = Math.max(0, Math.min(100, Number(e.target.value) || 0));
    if ($("ed-spot-tint-num")) $("ed-spot-tint-num").value = d.tint;
    refreshLivePreview();
  });
  $("ed-spot-tint-num")?.addEventListener("input", (e) => {
    d.tint = Math.max(0, Math.min(100, Number(e.target.value) || 0));
    if ($("ed-spot-tint-range")) $("ed-spot-tint-range").value = d.tint;
    refreshLivePreview();
  });
  box.querySelectorAll(".ed-spot-alt").forEach((inp) => {
    inp.addEventListener("input", () => {
      const ch = Number(inp.dataset.ch);
      d.altCmyk[ch] = Math.max(0, Math.min(100, Number(inp.value) || 0));
      refreshLivePreview();
    });
  });

  // Gray controls
  $("ed-gray-range")?.addEventListener("input", (e) => {
    d.gray = Math.max(0, Math.min(100, Number(e.target.value) || 0));
    if ($("ed-gray-num")) $("ed-gray-num").value = d.gray;
    refreshLivePreview();
  });
  $("ed-gray-num")?.addEventListener("input", (e) => {
    d.gray = Math.max(0, Math.min(100, Number(e.target.value) || 0));
    if ($("ed-gray-range")) $("ed-gray-range").value = d.gray;
    refreshLivePreview();
  });

  $("btn-apply-element-color")?.addEventListener("click", applyElementColorEdit);
  $("btn-delete-selected")?.addEventListener("click", deleteSelectedElements);
  updatePreviewBarUi();
}


function pushEditHistory() {
  if (!state.pdfPath) return;
  state.editHistory.push({ pdfPath: state.pdfPath, page: state.currentPage });
  if (state.editHistory.length > 15) {
    state.editHistory.shift();
  }
}

async function runInspectorMutation(endpoint, bodyPayload, loaderCfg, onSuccess) {
  cancelLiveColorPreview();
  const jobId = makeJobId("elem");
  state.busy = true;
  enablePdfControls(false);
  setSyncStatus("Modification…", "fixing");
  showOperationLoader({
    workflow: "fix",
    phase: "save",
    badge: loaderCfg.badge,
    title: loaderCfg.title,
    detail: loaderCfg.detail,
    indeterminate: false,
    percent: 25,
    steps: loaderCfg.steps,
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
        badge: loaderCfg.badge,
        title: ev.label || loaderCfg.title,
        detail: ev.detail || "",
        percent: Math.max(state.activeLoader?.percent || 0, Number(ev.percent || 35)),
        activeStepIndex: 0,
      });
    }
  });

  try {
    const res = await api(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...bodyPayload, job_id: jobId }),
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
    onSuccess(res);
    setSyncStatus("Corrigé", "ready");
  } catch (err) {
    hideOperationLoader();
    setSyncStatus("Erreur", "error");
    showToast(err.message);
    if (state.editHistory.length && loaderCfg.popOnError) {
      state.editHistory.pop();
    }
  } finally {
    enablePdfControls(Boolean(state.analysis));
    state.busy = false;
    updateToolbarButtonsState();
  }
}

async function applyElementColorEdit() {
  if (state.busy || !state.pdfPath || !state.selectedIds.length || !state.editorDraft) return;
  const d = state.editorDraft;
  if (!d.changeColor && d.overprintMode === "unchanged" && !d.changeStrokeWidth) {
    showToast("Activez « Modifier la couleur », « Épaisseur filet » ou Défonce / Surimpression.");
    return;
  }
  if (d.changeColor && d.mode === "Spot" && !String(d.spotName || "").trim()) {
    showToast("Saisissez un nom de ton direct.");
    return;
  }
  const prevPath = state.pdfPath;
  const selectedSnapshot = getSelectedElements().map((el) => ({ type: el.type, bbox_pt: el.bbox_pt }));
  pushEditHistory();
  await runInspectorMutation(
    "/api/inspector/edit-element-color",
    {
      path: state.pdfPath,
      page: state.currentPage,
      profile_id: $("profile-select").value,
      element_ids: state.selectedIds,
      color_spec: {
        target: d.target,
        change_color: d.changeColor,
        mode: d.mode,
        cmyk: d.cmyk,
        rgb: d.rgb,
        spot_name: String(d.spotName || "").trim(),
        tint: d.tint,
        alt_cmyk: d.altCmyk,
        gray: d.gray,
        overprint_mode: d.overprintMode,
        ...(d.changeStrokeWidth && Number(d.strokeWidthPt) > 0 ? { stroke_width_pt: Number(d.strokeWidthPt) } : {}),
      },
    },
    {
      badge: "Colorimétrie élément",
      title: `Application sur ${state.selectedIds.length} élément(s)…`,
      detail: "Mise à jour du flux PDF sans fuite d'état…",
      steps: ["Édition colorimétrique", "Re-contrôle prépresse", "Rendu de l'aperçu"],
      popOnError: true,
    },
    (res) => {
      if (res.output_path && res.output_path !== prevPath) {
        state.compareBeforePath = prevPath;
      }
      if (res.elements) {
        state.pageElements = res.elements.elements || [];
        state.pageSpotColors = res.elements.spot_colors || [];
        state.elementsCacheKey = `${res.output_path}::${state.currentPage}`;
        const nextIds = findMatchingElementIds(state.pageElements, selectedSnapshot);
        state.selectedIds = nextIds;
        initEditorDraftFromSelection();
      }
      applyAnalysis(res.analysis, state.currentPage, false);
      renderSelectedObjectEditor();
      updateToolbarButtonsState();
      showToast(`Modification appliquée sur ${res.updated_count} élément(s).`);
    }
  );
}

async function deleteSelectedElements() {
  if (state.busy || !state.pdfPath || !state.selectedIds.length) return;
  if (state.selectedIds.length > 3) {
    if (!window.confirm(`Supprimer ${state.selectedIds.length} éléments sélectionnés de la page ${state.currentPage} ?`)) {
      return;
    }
  }
  const prevPath = state.pdfPath;
  const count = state.selectedIds.length;
  pushEditHistory();
  await runInspectorMutation(
    "/api/inspector/delete-elements",
    {
      path: state.pdfPath,
      page: state.currentPage,
      profile_id: $("profile-select").value,
      element_ids: state.selectedIds,
    },
    {
      badge: "Suppression d'éléments",
      title: `Suppression de ${count} élément(s)…`,
      detail: `Page ${state.currentPage}`,
      steps: ["Nettoyage du flux PDF", "Re-contrôle prépresse", "Rendu de l'aperçu"],
      popOnError: true,
    },
    (res) => {
      if (res.output_path && res.output_path !== prevPath) {
        state.compareBeforePath = prevPath;
      }
      state.selectedIds = [];
      state.overlappingIds = [];
      state.editorDraft = null;
      if (res.elements) {
        state.pageElements = res.elements.elements || [];
        state.pageSpotColors = res.elements.spot_colors || [];
        state.elementsCacheKey = `${res.output_path}::${state.currentPage}`;
      }
      applyAnalysis(res.analysis, state.currentPage, false);
      renderSelectedObjectEditor();
      updateToolbarButtonsState();
      showToast(`${res.deleted_count} élément(s) supprimé(s) (↩️ Annuler disponible).`);
    }
  );
}

async function moveSelectedElements({ dxMm = 0, dyMm = 0, alignMode = null } = {}) {
  if (state.busy || !state.pdfPath || !state.selectedIds.length) return;
  const prevPath = state.pdfPath;
  const prof = getSelectedProfile();
  const safeMm = Number(prof?.rules?.safe_margin_mm ?? 3.0);
  const selectedSnapshot = getSelectedElements().map((el) => ({ type: el.type, bbox_pt: el.bbox_pt }));
  pushEditHistory();
  await runInspectorMutation(
    "/api/inspector/move-elements",
    {
      path: state.pdfPath,
      page: state.currentPage,
      profile_id: $("profile-select").value,
      element_ids: state.selectedIds,
      dx_mm: dxMm,
      dy_mm: dyMm,
      align_mode: alignMode,
      safe_margin_mm: safeMm,
    },
    {
      badge: "Positionnement",
      title: alignMode ? "Alignement de la sélection…" : `Déplacement (${dxMm}, ${dyMm} mm)…`,
      detail: `Page ${state.currentPage}`,
      steps: ["Mise à jour des coordonnées", "Re-contrôle prépresse", "Rendu de l'aperçu"],
      popOnError: true,
    },
    (res) => {
      if (res.output_path && res.output_path !== prevPath) {
        state.compareBeforePath = prevPath;
      }
      if (res.elements) {
        state.pageElements = res.elements.elements || [];
        state.pageSpotColors = res.elements.spot_colors || [];
        state.elementsCacheKey = `${res.output_path}::${state.currentPage}`;
        // Shift snapshot bboxes approximately by reported mm delta to re-select same elements
        const ptDeltaX = ((res.dx_mm || 0) * 72.0) / 25.4;
        const ptDeltaY = ((res.dy_mm || 0) * 72.0) / 25.4;
        const shiftedSnapshot = selectedSnapshot.map((s) => ({
          type: s.type,
          bbox_pt: [
            s.bbox_pt[0] + ptDeltaX,
            s.bbox_pt[1] + ptDeltaY,
            s.bbox_pt[2] + ptDeltaX,
            s.bbox_pt[3] + ptDeltaY,
          ],
        }));
        state.selectedIds = findMatchingElementIds(state.pageElements, shiftedSnapshot);
        initEditorDraftFromSelection();
      }
      applyAnalysis(res.analysis, state.currentPage, false);
      renderSelectedObjectEditor();
      updateToolbarButtonsState();
      showToast(`Déplacement appliqué (${res.dx_mm} mm, ${res.dy_mm} mm).`);
    }
  );
}

async function applyElementTextEdit(newText) {
  if (state.busy || !state.pdfPath || state.selectedIds.length !== 1) return;
  const trimmed = String(newText || "").trim();
  if (!trimmed) {
    showToast("Saisissez un texte de remplacement.");
    return;
  }
  const prevPath = state.pdfPath;
  const selectedSnapshot = getSelectedElements().map((el) => ({ type: el.type, bbox_pt: el.bbox_pt }));
  pushEditHistory();
  await runInspectorMutation(
    "/api/inspector/edit-element-text",
    {
      path: state.pdfPath,
      page: state.currentPage,
      profile_id: $("profile-select").value,
      element_id: state.selectedIds[0],
      new_text: String(newText),
    },
    {
      badge: "Édition texte",
      title: "Mise à jour du texte isolé…",
      detail: `Page ${state.currentPage}`,
      steps: ["Édition du texte PDF", "Re-contrôle prépresse", "Rendu de l'aperçu"],
      popOnError: true,
    },
    (res) => {
      if (res.output_path && res.output_path !== prevPath) {
        state.compareBeforePath = prevPath;
      }
      if (res.elements) {
        state.pageElements = res.elements.elements || [];
        state.pageSpotColors = res.elements.spot_colors || [];
        state.elementsCacheKey = `${res.output_path}::${state.currentPage}`;
        state.selectedIds = findMatchingElementIds(state.pageElements, selectedSnapshot);
        initEditorDraftFromSelection();
      }
      applyAnalysis(res.analysis, state.currentPage, false);
      renderSelectedObjectEditor();
      updateToolbarButtonsState();
      const modeMsg = res.font_mode === "preserved" ? "police d'origine conservée" : "police standard équivalente";
      showToast(`Texte modifié (${modeMsg}).`);
    }
  );
}

async function undoLastElementEdit() {
  if (state.busy || !state.editHistory.length) return;
  const prev = state.editHistory.pop();
  await runInspectorMutation(
    "/api/inspector/restore-pdf",
    {
      path: prev.pdfPath,
      page: prev.page || state.currentPage,
      profile_id: $("profile-select").value,
    },
    {
      badge: "Annulation",
      title: "Restauration de la version précédente…",
      detail: prev.pdfPath.split(/[\\/]/).pop(),
      steps: ["Restauration PDF", "Re-contrôle prépresse", "Rendu de l'aperçu"],
      popOnError: false,
    },
    (res) => {
      if (res.output_path === state.compareBeforePath) {
        state.compareBeforePath = null;
        setCompareEnabled(false);
      }
      state.selectedIds = [];
      state.overlappingIds = [];
      state.editorDraft = null;
      if (res.elements) {
        state.pageElements = res.elements.elements || [];
        state.pageSpotColors = res.elements.spot_colors || [];
        state.elementsCacheKey = `${res.output_path}::${prev.page || state.currentPage}`;
      }
      applyAnalysis(res.analysis, prev.page || state.currentPage, false);
      renderSelectedObjectEditor();
      updateToolbarButtonsState();
      showToast("Modification annulée.");
    }
  );
}

function updateInspectorForPage() {
  const p = state.analysis.pages.find((x) => x.page === state.currentPage);
  if (!p) return;
  const trim = p.boxes_mm.TrimBox;
  const media = p.boxes_mm.MediaBox;
  const bleed = p.bleed_margins_mm;

  $("page-boxes-summary").innerHTML = `
    <div class="kv"><span>MediaBox</span><strong>${escapeHtml(media.width_mm)} × ${escapeHtml(media.height_mm)} mm</strong></div>
    <div class="kv"><span>TrimBox</span><strong>${escapeHtml(trim.width_mm)} × ${escapeHtml(trim.height_mm)} mm</strong></div>
    <div class="kv"><span>Fond perdu</span><strong>G:${escapeHtml(bleed.left)} D:${escapeHtml(bleed.right)} H:${escapeHtml(bleed.top)} B:${escapeHtml(bleed.bottom)} mm</strong></div>
  `;
  $("box-x0").value = trim.x0;
  $("box-y0").value = trim.y0;
  $("box-w").value = trim.width_mm;
  $("box-h").value = trim.height_mm;

  // TAC Gauge
  const maxTac = Number(p.tac.max_tac_percent || 0);
  const pctWidth = Math.min(100, Math.max(0, (maxTac / 400) * 100));
  const fillEl = $("tac-bar-fill");
  fillEl.style.width = `${pctWidth}%`;
  fillEl.style.background = maxTac > 300 ? "var(--err)" : maxTac > 270 ? "var(--warn)" : "var(--ok)";
  $("tac-max-label").textContent = `${maxTac}%`;

  $("page-tac-card").innerHTML = `
    <div class="kv"><span>TAC moyen</span><strong>${escapeHtml(p.tac.mean_tac_percent)}%</strong></div>
    <div class="kv"><span>Zone > limite</span><strong>${escapeHtml(p.tac.over_limit_percent)}%</strong></div>
    <div class="kv"><span>Espaces couleur</span><strong>${escapeHtml((p.resources.colorspaces || []).join(", ") || "—")}</strong></div>
    <div class="kv"><span>Transparences</span><strong>${p.resources.has_transparency ? "Oui" : "Non"}</strong></div>
    <div class="kv"><span>Surimpression</span><strong>${p.resources.has_overprint ? "Active" : "Non"}</strong></div>
  `;
}

